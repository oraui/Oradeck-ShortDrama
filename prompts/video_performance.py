"""One shared creative contract for storyboard, optimization and final submission."""
import json
import re

from prompts.skill_pack import read_skill


HEADINGS = {'zh': '【通用表演与焦点】', 'en': '[Shared performance and focus]'}
_SECTION = re.compile(
    r'(?m)^(?:【通用表演与焦点】|\[Shared performance and focus\])\r?\n[^\r\n]*(?:\r?\n){0,2}'
)


def performance_contract() -> dict:
    return json.loads(read_skill('video_performance'))


def performance_instructions(language='en', *, contract=None) -> str:
    return (contract or performance_contract())['instructions']['en' if language == 'en' else 'zh']


def render_performance_rules(language='zh', *, generate_audio=None, speech_expected=None) -> str:
    language = 'en' if language == 'en' else 'zh'
    if speech_expected is False:
        return HEADINGS[language] + '\n' + (
            '本镜剧本无对白、旁白或内心OS。所有人物嘴唇自然闭合，以眼神、眉眼、呼吸与身体动作表演。'
            '全程不做连续说话口型，不发出词句或含混人声，不擅加哼唱、呻吟或叫喊。声音只保留剧本指定的声音。'
            '身份、服饰、姿态变化、手脚归属与道具位置随动作连续，焦点转移保持空间关系。'
            if language == 'zh' else
            'This shot has no dialogue, narration or internal voice. Keep every character\'s lips naturally closed '
            'and express emotion through eyes, brows, breathing and body action. No speech articulation, words, '
            'mumbling or invented humming, groans or shouts. Use only scripted sounds. '
            'Preserve identity, wardrobe, posture transitions, limb ownership and prop positions through action and focus changes.')
    rules = performance_contract()['runtime'][language]
    sound = 'neutral' if generate_audio is None else 'audio' if generate_audio else 'silent'
    return HEADINGS[language] + '\n' + rules['common'] + ' ' + rules[sound]


def strip_performance_rules(prompt) -> str:
    return _SECTION.sub('', prompt or '').rstrip()


def apply_performance_rules(prompt, language='zh', *, generate_audio=None, speech_expected=None) -> str:
    """Replace our compact section only; preserve words, IDs and explicit shot timing."""
    body = strip_performance_rules(prompt)
    return body + ('\n\n' if body else '') + render_performance_rules(language, generate_audio=generate_audio, speech_expected=speech_expected)
