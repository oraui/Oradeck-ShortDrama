"""Preserve speakers and the words they say across storyboard repairs."""

import re
from collections.abc import Sequence

from prompts.storyboard import TIMELINE, split_storyboard_voice_track
from schemas.scene import SoraScenePromptConfig
from utils.messages import localized_message


def has_spoken_words(text: str) -> bool:
    return any(char.isalnum() for char in text)


_DIALOGUE_QUOTE_PAIRS = {'“': '”', '‘': '’', '「': '」', '『': '』', '"': '"', "'": "'"}
_DIALOGUE_QUOTE_MARKS = str.maketrans('', '', '“”「」『』"')


def _dialogue_words(text: str) -> str:
    """Compare spoken text independently of quotation formatting at cut boundaries."""
    words = text.strip()
    closing = _DIALOGUE_QUOTE_PAIRS.get(words[:1])
    if closing and len(words) > 1 and words.endswith(closing) and closing not in words[1:-1]:
        words = words[1:-1]
    # A quote inside a screenplay line may wrap an entire cut after splitting.
    # Ignore these marks on both sides; keep apostrophes and other punctuation.
    return words.translate(_DIALOGUE_QUOTE_MARKS).strip()


def spoken_parts(line: str) -> tuple[float, str, str]:
    match = TIMELINE.match(line)
    prefix, text = split_storyboard_voice_track(line)
    label = prefix[match.end():-1].strip() if match else ''
    speaker = re.split(r"[（(]", label, maxsplit=1)[0].strip().removeprefix("@{").removesuffix("}")
    if not match or not speaker or not has_spoken_words(text):
        raise ValueError(localized_message("人声条目必须写成 0s-2s: 说话者（语气）：完整台词正文；时间后和说话者后都需要冒号"))
    return float(match[1]), speaker, text


def confirmed_speech(params, generic):
    """Only use a track when its speaker, timing and words still match the source draft."""
    events = []
    for kind in ('dialogue', 'narration'):
        for line in (params or {}).get(kind) or []:
            if not isinstance(line, str) or line not in (generic or ''):
                return []
            try:
                start, speaker, words = spoken_parts(line)
            except ValueError:
                return []
            prefix, _ = split_storyboard_voice_track(line)
            offscreen = bool(re.search(r'画外|内心|\bO\.?S\.?\b|off[- ]?screen|voice[- ]?off', prefix, re.I))
            events.append(dict(start=start, end=float(TIMELINE.match(line)[2]), speaker=speaker,
                               words=words.strip(), kind=kind, visible_speech=kind == 'dialogue' and not offscreen))
            target = re.search(r'(?:听者|Addressee)=([^）)]+)[）)]\s*[:：]\s*$', prefix)
            if target and kind == 'dialogue':
                events[-1]['listeners'] = [name.strip().removeprefix('@{').removesuffix('}')
                                            for name in target[1].split('、')]
    events.sort(key=lambda item: item['start'])
    ids = {}
    for event in events:
        actor = event['speaker'].partition('#')[0]
        event['voice_id'] = ids.setdefault(actor, len(ids) + 1)
    return events


def confirmed_silence(params, source, active_prompt=None):
    """Explicit empty speech tracks and a silent source are different from missing tracks."""
    if not isinstance(params, dict) or any(params.get(key) != [] for key in ('dialogue', 'narration')):
        return False
    from prompts.video_performance import strip_performance_rules
    text = strip_performance_rules(str(source or ''))
    active = strip_performance_rules(str(active_prompt if active_prompt is not None else source or ''))
    silent = (r'(?:无(?:人物台词|对白|台词|人声)|没有(?:对白|台词|人声))(?=[、，。；：:,.!！\s]|$)'
              r'|\bno (?:spoken )?(?:dialogue|speech|vocalizations?)\b')
    # Keep manually added dialogue eligible for voice binding even when old tracks are empty.
    spoken = r'<d>\s*\S|@\{[^{}\n]+\}\s*(?:[（(][^\n）)]*[）)])?\s*[:：]\s*\S'
    timed_line = r'(?m)^\s*\d+(?:\.\d+)?s\s*[-–]\s*\d+(?:\.\d+)?s\s*[:：]\s*[^\n:：]+[:：]\s*\S'
    return bool(re.search(silent, text, re.I) and re.search(silent, active, re.I)
        and not re.search(spoken, active, re.I) and not re.search(timed_line, active))


def speaker_coverage(turns):
    active = [t for t in turns if t['visible_speech']]
    if not active:
        return ''
    lines = ['【对白机位交接】同一空间、同一侧轴线。下列时段优先看清发言者的脸和嘴；'
             '听者用眼神、呼吸和姿态回应，嘴不跟读。可保持同框，用站位或移焦交接；道具插镜放在句间。']
    for t in active:
        cue = '本句由此人开口，首字前看清脸，保持到收音。'
        if any(other['speaker'] != t['speaker'] and max(other['start'], t['start']) < min(other['end'], t['end']) for other in active):
            cue = '原稿交叠时同框保留各自的嘴与声源；各人只说自己的词。'
        directed = '说给' + '、'.join(t['listeners']) + '听' if t.get('listeners') else ''
        lines.append(f'{t["start"]:g}–{t["end"]:g}s：{t["speaker"]}{directed}。{cue}')
    return '\n'.join(lines)


def contact_coverage(params, source):
    """Keep explicit contact assignments with their original time and current authored action."""
    lines = []
    for action in (params or {}).get('actions') or []:
        if not isinstance(action, str) or action not in (source or ''):
            continue
        match = TIMELINE.match(action)
        mark = re.search(r'\[(?:接触调度|Contact blocking)\].+', action)
        if match and mark:
            lines.append(action[:match.end()] + ' ' + mark[0])
    return '\n'.join(lines)


class SpeechContent:
    def __init__(self):
        self.original_speech: dict[tuple[str, str], str] | None = None
        self.turns = None

    def validate(self, shots: Sequence[SoraScenePromptConfig]) -> None:
        speech: dict[tuple[str, str], str] = {}
        turns = []
        for shot in shots:
            entries = [(spoken_parts(line), field) for field in ("narration", "dialogue") for line in getattr(shot, field)]
            for (_, speaker, text), field in sorted(entries, key=lambda item: item[0][0]):
                key = (field, speaker)
                words = re.sub(r'[\s「」『』“”"]', "", text)
                speech[key] = speech.get(key, "") + words
                if turns and turns[-1][:2] == [field, speaker]:
                    turns[-1][2] += words
                else:
                    turns.append([field, speaker, words])
        if self.original_speech is None:
            self.original_speech = speech
        elif speech != self.original_speech or self.turns is not None and turns != self.turns:
            raise ValueError(localized_message("时长修正必须完整保留首次候选的全部旁白、对白、说话者及各自台词顺序；只调整时间或拆镜，不得删减、改写、增加台词或更换说话者。"))
        self.turns = turns


class ScreenplayDialogue:
    """Read explicitly attributed lines. Use whole-sequence checks only for a structured script."""

    line_pattern = re.compile(r'\s*([^（(:：]+?)\s*(?:[（(]([^）)]*)[）)])?\s*[:：]\s*(\S.*?)\s*')
    direction_pattern = re.compile(r'^(?:第.{1,12}集|\d+[-－]\d+(?:\s|$)|[△▲【]|(?:出场|人物|关键道具|道具|场景|时间|地点)\s*[:：])')
    section_pattern = re.compile(r'【([^】]+)】')
    scene_heading_pattern = re.compile(r'^(?:第.{1,12}集|\d+[-－]\d+(?:\s|$))')
    non_dialogue_sections = {'整体设定', '人物设定', '人物与表演', '角色设定', '制作备注', '制作注意事项'}

    def __init__(self, text, entities):
        # Structured screenplays often place a character profile before the
        # actual screenplay body. A profile may use the same `角色：说明`
        # notation as an attributed line, but it is not dialogue and must not
        # become a verbatim speech requirement.
        source = text
        if '【剧本正文】' in source:
            source = source.split('【剧本正文】', 1)[1]
            if '【制作注意事项】' in source:
                source = source.split('【制作注意事项】', 1)[0]
        self.names = {'旁白': {'旁白'}, 'Narrator': {'旁白'}}
        self.owners = {}
        self.lines = []
        self.complete = True
        for entity in entities:
            if entity.get('asset_type', '人物') != '人物' or not entity.get('name'):
                continue
            name = entity['name']
            actor = name.partition('#')[0]
            for alias in [name, actor, *(entity.get('aliases') or [])]:
                self.names.setdefault(alias, set()).add(actor)
        in_non_dialogue_section = False
        for raw in source.splitlines():
            line = raw.strip()
            if not line:
                continue
            # Some scripts start with a numbered scene, then label the character
            # profile as a setup section instead of using a separate body marker.
            if section := self.section_pattern.fullmatch(line):
                in_non_dialogue_section = section[1].strip() in self.non_dialogue_sections
                continue
            if self.scene_heading_pattern.match(line):
                in_non_dialogue_section = False
            if in_non_dialogue_section:
                continue
            match = self.line_pattern.fullmatch(line)
            owners = self.names.get(match[1].strip()) if match else None
            if owners:
                words = match[3].strip()
                if not has_spoken_words(words):
                    continue
                self.owners.setdefault(_dialogue_words(words), set()).update(owners)
                delivery = match[2] or ''
                kind = 'narration' if owners == {'旁白'} or re.search(r'内心|心声|\bO\.?S\.?\b|inner (?:voice|monologue)', delivery, re.I) else 'dialogue'
                if len(owners) != 1:
                    self.complete = False
                else:
                    self.lines.append((next(iter(owners)), kind, words))
            elif not self.direction_pattern.match(line):
                self.complete = False

    def check_owner(self, speaker, words):
        owners = self.owners.get(_dialogue_words(words))
        name = speaker.partition('#')[0]
        if owners and not owners.intersection(self.names.get(name, {name})):
            raise ValueError(f'剧本原句「{words.strip()}」属于{"、".join(sorted(owners))}，此处误写为{speaker}。')

    def check_episode(self, shots):
        if not self.owners:
            return
        # Merge adjacent fragments from the same actor to allow a natural split across shots.
        def append(turns, key, words):
            if turns and turns[-1][0] == key:
                turns[-1][1] += words
            else:
                turns.append([key, words])

        expected, actual = [], []
        for speaker, kind, words in self.lines:
            append(expected, (speaker, kind), _dialogue_words(words))
        for shot in shots:
            entries = [(spoken_parts(line), kind) for kind in ('dialogue', 'narration') for line in getattr(shot, kind)]
            for (_, speaker, words), kind in sorted(entries, key=lambda item: item[0][0]):
                self.check_owner(speaker, words)
                name = speaker.partition('#')[0]
                aliases = self.names.get(name, {name})
                append(actual, (next(iter(aliases)) if len(aliases) == 1 else name, kind), _dialogue_words(words))
        actual = [[key, _dialogue_words(words)] for key, words in actual]
        if not self.complete:
            # A mixed-format script can also contain speech written inside action prose. Check only
            # the explicitly attributed lines, in order; let unlabelled passages keep their reading.
            position, offset = 0, 0
            for speaker, kind, words in self.lines:
                phrase = _dialogue_words(words)
                while position < len(actual):
                    key, passage = actual[position]
                    found = passage.find(phrase, offset) if key == (speaker, kind) else -1
                    if found >= 0:
                        offset = found + len(phrase)
                        break
                    position += 1
                    offset = 0
                else:
                    raise ValueError(f'分镜缺少剧本中按此顺序由{speaker}说的原话「{words}」。')
            return
        if actual != expected:
            for index in range(max(len(expected), len(actual))):
                original = expected[index] if index < len(expected) else None
                draft = actual[index] if index < len(actual) else None
                if original != draft:
                    wanted = f'{original[0][0]}（{original[0][1]}）「{original[1]}」' if original else '剧本对白已结束'
                    got = f'{draft[0][0]}（{draft[0][1]}）「{draft[1]}」' if draft else '分镜对白已结束'
                    raise ValueError(f'分镜对白第 {index + 1} 轮与剧本不符：应为{wanted}，实际为{got}。')


def validate_portable_dialogue(prompt, turns, model_type):
    """Other optimizers carry the same timed lines verbatim in their native prose sections."""
    if not turns or model_type in {'minimax_h3', 'seedance_2_5', 'muse_video'}:
        return
    if model_type == 'minimax_h3_autodl' and '<d>' in prompt:
        from services.storyboard.h3_contract import validate_speech
        validate_speech(prompt, turns)
        return
    actual = []
    speakers = {turn['speaker'] for turn in turns}
    for line in prompt.splitlines():
        if not TIMELINE.match(line):
            continue
        try:
            _, speaker, words = spoken_parts(line)
        except ValueError:
            continue
        # Native camera/action timings are allowed alongside the explicit dialogue records.
        prefix, _ = split_storyboard_voice_track(line)
        label = prefix[TIMELINE.match(line).end():].strip()
        if re.fullmatch(r'@\{[^{}]+\}\s*(?:[（(].*[）)])?\s*[:：]', label) or speaker in speakers:
            span = TIMELINE.match(line)
            actual.append((float(span[1]), float(span[2]), speaker, words.strip()))
    expected = [(t['start'], t['end'], t['speaker'], t['words']) for t in turns]
    if not actual:
        # Earlier optimizers may already have valid named dialogue without standalone time codes.
        from services.storyboard.sd25_direction import validate_optimized_speech
        validate_optimized_speech(prompt, {'sd25_direction': {'speech_contract': [
            {'speaker': t['speaker'], 'text': t['words']} for t in turns]}}, model_label='专项稿')
        return
    if actual != expected:
        raise ValueError('专项稿的发言人、顺序或原话与人声时间轴不同。请按原顺序逐行保留：'
                         + ' / '.join(f'{name}：{words}' for _, _, name, words in expected))
