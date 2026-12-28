"""Let the director write the performance while the host binds the confirmed script."""
import re

from pydantic import BaseModel, Field

from prompts.video_optimizer import asset_markers
from services.storyboard.h3_contract import TAIL_LABEL


class SpokenShotDirection(BaseModel):
    summary: str = Field(min_length=1)
    camera_and_staging: str = Field(min_length=1)
    timed_action: str = Field(min_length=1)
    delivery_in_line_order: list[str]
    soundscape: str = Field(min_length=1)


DIRECTION_BRIEF = (
    "The host writes the six H3 sections, numbered references and verbatim dialogue. Return only the "
    "structured directing fields. Use ordinary character names, no media indices, markup or quoted lines. "
    "In camera_and_staging choose a motivated shot: e.g. a dolly reveal around a foreground shoulder, "
    "a lateral track with foreground parallax, a crane down to a point of contact, a deliberate hold "
    "or a rack focus triggered by a glance. Specify lens height, axis, start, trigger, path, stopping "
    "point and why the audience discovers something there. Choose a Dutch angle only where imbalance "
    "justifies it. If staging.actions is supplied, the host places those actions directly in the timeline. "
    "Keep timed_action to the closing image in that case. Otherwise describe the required action beats. "
    "Do not replay the whole scene in the summary, camera notes, line delivery or soundscape. "
    "Write one brief delivery_in_line_order entry per confirmed speech event. Name the intended listener, "
    "choose a breath, stress, interruption or release appropriate to the subtext, a specific visible "
    "facial change and the listener's silent reaction. Do not repeat any line of dialogue in these notes. "
    "For internal speech keep the actor's lips closed. "
    "Use the supplied listeners for the intended addressee. Compose their sightline before a third "
    "actor joins; a character mentioned in the words need not receive the look. For supplied contact "
    "blocking, stage the actor within reach and show the connected limb, contact point and recipient "
    "from an unobstructed angle unless the screenplay conceals this from the audience. "
    "At a speaker handoff land on the incoming face before its first syllable. Maintain the table or set "
    "axis. Place hand and prop inserts between visible lines. Respect explicit offscreen speech and overlap. "
    "Fit all cues inside the original timing. Keep the specified set, lighting, costume and practical sound."
    " In a locked ensemble shot, keep each required background actor visible relative to a fixed set landmark "
    "through the focus change. Frame the first visible speaker's mouth before the first syllable. "
    "Use the pictured costume as the wardrobe authority. Do not infer garment colours from a form name or a palette. "
    "If authored_panels are supplied, match the camera notes to their framing, positions and speaking turns."
)

_ASSET_LINE = re.compile(r'(<Subject \d+> is )(@\{([^{}]+)\})(?:, matched to <Picture \d+>(?:, <Picture \d+>)*)?\.')
_TAIL_LINE = re.compile(r'<Picture \d+> supplies the preceding end state\.')
_VOICE_LINE = re.compile(r'<Audio \d+> is the timbre reference for <Subject \d+>(?:, <Subject \d+>)*\.')


def clean_delivery_note(note, words):
    """Remove a quoted read-back from a performance note, retaining acting instructions."""
    for left, right in [('“', '”'), ('「', '」'), ('『', '』'), ('"', '"')]:
        note = note.replace(left + words + right, '')
    return re.sub(r'(?:原话|原文|台词)?[：:]?\s*' + re.escape(words) + r'\s*$', '', note).strip()


def bind_direction_voices(prompt, voices):
    """Rebuild generated timbre declarations from the attachments for this submission."""
    header, separator, body = prompt.partition('\n\nsummary:')
    if not separator or not header.startswith('subject_definitions:\n'):
        return prompt
    lines = header.splitlines()
    old = [line for line in lines if _VOICE_LINE.fullmatch(line)]
    if not old:
        return prompt
    # A separate authored reference could depend on the old numbering.
    other = '\n'.join([*(line for line in lines if line not in old), body])
    if re.search(r'<Audio\s+\d+>', other, re.I):
        return prompt
    subjects = {m[3]: m[1].removesuffix(' is ') for line in lines if (m := _ASSET_LINE.fullmatch(line))}
    if any(label not in subjects.values() for line in old for label in re.findall(r'<Subject \d+>', line)):
        return prompt
    groups = {}
    for binding in voices:
        for name in binding['subjects']:
            if name in subjects:
                groups.setdefault(binding['index'], {})[subjects[name]] = None
    declarations = [f'<Audio {index}> is the timbre reference for ' + ', '.join(labels) + '.'
                    for index, labels in sorted(groups.items())]
    first = lines.index(old[0])
    output = lines[:first] + declarations + [line for line in lines[first:] if line not in old]
    return '\n'.join(output) + separator + body


def bind_direction_images(prompt, subjects, ordered_images, tail_index):
    """Rebuild only our generated reference declarations; free-form numbered prose needs review."""
    header, separator, rest = prompt.partition('\n\nsummary:')
    if not separator or not header.startswith('subject_definitions:\n') or '<Picture ' in rest:
        return prompt
    lines = header.splitlines()
    if not any(_ASSET_LINE.fullmatch(line) for line in lines):
        return prompt
    if any('<Picture ' in line and not (_ASSET_LINE.fullmatch(line) or _TAIL_LINE.fullmatch(line)) for line in lines):
        return prompt
    by_name = {subject['name']: subject['images'] for subject in subjects}
    numbers = {url: i for i, url in enumerate(ordered_images, 1)}
    output = []
    for line in lines:
        match = _ASSET_LINE.fullmatch(line)
        if match and match[3] in by_name:
            pictures = ', '.join(f'<Picture {numbers[url]}>' for url in by_name[match[3]])
            line = match[1] + match[2] + (', matched to ' + pictures if pictures else '') + '.'
        if not _TAIL_LINE.fullmatch(line):
            output.append(line)
    if tail_index:
        output.append(f'<Picture {tail_index}> supplies the preceding end state.')
    return '\n'.join(output) + separator + rest


def render_spoken_direction(direction, facts):
    events = facts['h3_delivery']['speech']
    notes = direction.delivery_in_line_order
    if len(notes) != len(events) or any(not note.strip() for note in notes):
        raise ValueError(f'请按原顺序填写 {len(events)} 条表演提示，每句一条。')
    prose = '\n'.join([direction.summary, direction.camera_and_staging, direction.timed_action, *notes, direction.soundscape])
    if re.search(r'</?d>|<(?:Picture|Audio|Subject|Video)\s+\d+>', prose, re.I):
        raise ValueError('表演字段只写调度，素材与对白编号由程序填写。')
    generic = facts['generic_prompt']
    markers = sorted(asset_markers(generic), key=generic.index)
    subjects = {m[2:-1]: f'<Subject {i}>' for i, m in enumerate(markers, 1)}
    images = [m['label'] for m in facts['submitted_media'] if m['type'] == 'image']
    audios = [m['label'] for m in facts['submitted_media'] if m['type'] == 'audio']
    image_ids = {name: [i for i, label in enumerate(images, 1)
                        if name in [part.replace(' · ', '#') for part in label.split('、')]] for name in subjects}
    speaking_names = {e['speaker'] for e in events}
    definitions = []
    for name in subjects:
        base, _, form = name.partition('#')
        if (form and base in subjects and image_ids[name] and image_ids[name] == image_ids[base]
                and sum(n.startswith(base + '#') for n in subjects) == 1
                and name not in speaking_names
                and all(base in a.split('、') for a in audios if name in a.split('、'))):
            subjects[name] = subjects[base]
            definitions.append(f'@{{{name}}} 是 {subjects[base]} 在本镜的同一身造型。')
            continue
        subject = subjects[name]
        pictures = [f'<Picture {i}>' for i in image_ids[name]]
        definitions.append(f'{subject} is @{{{name}}}' + (', matched to ' + ', '.join(pictures) if pictures else '') + '.')
        if '#' in name and name.partition('#')[0] in subjects:
            definitions.append(f'{subject} is the wardrobe form of {subjects[name.partition("#")[0]]}, the same person.')
    for i, label in enumerate(images, 1):
        if label == TAIL_LABEL:
            definitions.append(f'<Picture {i}> supplies the preceding end state.')
    for i, label in enumerate(audios, 1):
        actors = list(dict.fromkeys(subjects[name] for name in label.split('、') if name in subjects))
        if actors:
            definitions.append(f'<Audio {i}> is the timbre reference for ' + ', '.join(actors) + '.')
    from prompts.storyboard import TIMELINE
    actions = (facts['h3_delivery'].get('staging') or {}).get('actions') or []
    timed_actions = [(TIMELINE.match(action), action) for action in actions if isinstance(action, str)]
    ordered = bool(timed_actions) and len(timed_actions) == len(actions) and all(m for m, _ in timed_actions)
    cues = [(float(m[1]), action) for m, action in timed_actions] if ordered else []
    native_lines = []
    for e, note in zip(events, notes):
        note = clean_delivery_note(note, e['words'])
        if e.get('listeners'):
            note = '听者=' + '、'.join(e['listeners']) + '。' + note
        subject = subjects.get(e['speaker'])
        if not subject:
            matches = [s for name, s in subjects.items() if name.partition('#')[0] == e['speaker'].partition('#')[0]]
            if len(matches) == 1:
                subject = matches[0]
        utterance = f'{subject + " " if subject else ""}(S{e["voice_id"]}) <d>{e["words"]}</d>'
        native_lines.append(utterance)
        cues.append((e['start'], f'{e["start"]:g}s–{e["end"]:g}s. {note} {utterance}'))
    timeline = '\n'.join(line for _, line in sorted(cues, key=lambda item: item[0]))
    panels = facts['h3_delivery'].get('authored_panels')
    if panels:
        lines = []
        for panel in panels:
            turn = panel.get('turn')
            span = f'{panel["at"]:g}s'
            if turn:
                span += f'–{events[turn - 1]["end"]:g}s'
            lines.append(f'{span}. {panel["image"]}' + (' ' + native_lines[turn - 1] if turn else ''))
        timeline = '\n'.join(lines)
    elif not ordered:
        timeline = direction.timed_action + '\n' + timeline
    else:
        timeline += '\n' + direction.timed_action
    return ('subject_definitions:\n' + '\n'.join(definitions) + '\n\nsummary:\n' + direction.summary
            + '\n\nretention_analysis:\n' + direction.camera_and_staging + '\n\ndetailed_description:\n'
            + timeline + '\n\noverall_soundscape:\n'
            + direction.soundscape + '\n\nnon_diegetic_music:\nN/A')
