"""Project-scoped Seedance 2.5 direction; no model calls or scene mutations."""
import re

from prompts.styles import video_project_style_suffix

REVISION = 'sd25-realism-v3'
MODELS = {'seedance_2_5'}
REALISTIC = {'realistic-general', 'realistic-cinematic', 'realistic-urban'}


def speech_text(text):
    """Layout whitespace is not spoken content; keep every word and punctuation."""
    return re.sub(r'\s+', ' ', text).strip()


def optimization_revision(style_key, custom_style_prompt=None):
    # Same small UTF-8-independent hash as the browser (iterate UTF-16 units).
    data = f'{style_key or ""}\n{custom_style_prompt or ""}'.encode('utf-16-le')
    value = 2166136261
    for i in range(0, len(data), 2):
        value = ((value ^ int.from_bytes(data[i:i+2], 'little')) * 16777619) & 0xffffffff
    return f'{REVISION}:{value:08x}'


def photoreal_project(style_key, custom_style_prompt=None):
    custom = (custom_style_prompt or '').strip()
    if custom:
        # An explicit custom style overrides a preset; do not silently convert anime.
        return bool(re.search(r'真人|实拍|photoreal|live[ -]action', custom, re.I)) and not bool(
            re.search(r'非真人|不是实拍|not\s+(?:live[ -]action|photoreal)|动漫|二次元|卡通|anime|cartoon', custom, re.I))
    return style_key in REALISTIC


def context_for_scene(project, scene, generic):
    speech = []
    from services.storyboard.speech_tracks import spoken_parts
    from prompts.storyboard import TIMELINE
    from services.storyboard.spatial_direction import staging_context
    try:
        for kind in ('dialogue', 'narration'):
            for line in (scene.prompt_params or {}).get(kind, []):
                start, name, words = spoken_parts(line)
                if speech_text(words) not in speech_text(generic):
                    raise ValueError('Current text differs from saved speech track')
                speech.append({'kind': kind, 'speaker': name, 'text': words.strip(),
                               'start': start, 'end': float(TIMELINE.match(line)[2])})
    except (ValueError, TypeError, KeyError, AttributeError):
        speech = None  # Never apply obsolete timed dialogue to a manual rewrite.
    if speech:
        speech.sort(key=lambda item: item['start'])
    return {'revision': optimization_revision(project.style_key, project.custom_style_prompt),
        'project_style': {'key': project.style_key,
            'instruction': video_project_style_suffix(project.style_key, project.custom_style_prompt),
            'photoreal': photoreal_project(project.style_key, project.custom_style_prompt),
            'priority': 'Current project style supersedes old rendering-style prose only; preserve exact story, speech, identity and clothing.'},
        'speech_contract': speech,
        'blocking': (scene.prompt_params or {}).get('blocking_map'),
        'staging': staging_context(scene.prompt_params),
        'photography': {key: (scene.prompt_params or {}).get(key) for key in (
            'time_setting', 'format_and_look', 'lenses_and_filtration', 'lighting_and_atmosphere', 'grade_and_palette')
            if (scene.prompt_params or {}).get(key)},
        'direction_plan': ((scene.metadata or {}).get('cinematography') or {}).get('plan'),
        'rule': 'Use confirmed speech and space facts when current; do not claim an unseen image has been inspected. '
                'Write each exact spoken line once with its named actor and own voice. Preserve addressee and key reactions. '
                'For photoreal projects remove contradictory CG/3D-rendering style prose from the optimized output, not from dialogue.'}


def apply_sd25_direction(prompt, model_type, style_key, custom_style_prompt=None, *, language='zh'):
    heading = '【SD2.5真人写实约束】' if language != 'en' else '[SD2.5 photoreal direction]'
    cleaned = re.sub(r'(?m)^(?:【SD2.5真人写实约束】|\[SD2.5 photoreal direction\])\r?\n[^\r\n]*(?:\r?\n){0,2}', '', prompt).rstrip()
    active = model_type in MODELS and photoreal_project(style_key, custom_style_prompt)
    if not active:
        return cleaned, None
    text = (
        '当前项目采用真人实拍电影摄影质感，覆盖旧稿中冲突的CG/三维动画渲染措辞；原剧情、原台词和角色身份不变。'
        '参考图锁五官骨相、年龄、体型、发型与服装全部层次/配色/饰边，不换脸、不美颜换装。'
        '皮肤按景别呈现细微毛孔、绒毛、唇纹与肤色变化，保留自然不对称，柔和油脂高光与可信受光；不蜡皮、塑料光泽或过锐。'
        '眼睑包覆眼球、泪线与场景光源反光自然，目光落到真实对象；头发有根部与细碎发，牙齿只按发音自然露出。'
        '表情按刺激→察觉→处理→反应发展，以眼神、下颌、呼吸和重心的适量细节表现，不空脸或夸张挤眉。'
        '固定脚位与坐站跪高度，区分躯干/脸/视线及真实听者；闲置物件明确由桌面/地面支撑并有接触阴影，拿取先抓牢承重再离开支撑，交接接稳后才松手，不悬空、穿模、滑步或复制人物。'
        '短答句仍由原说话者以本人音色和嘴型完成，听者不跟读；OS闭口仍有心理反应。'
        '服装、道具归属与门窗、立柱、顶梁全程连续，遮挡/移焦不重建场景；光源、曝光、白平衡、透视和运动模糊一致。'
        '布光来自剧本现场可解释的固定光源及环境反弹，方向绑定场景地标而非镜头左右，不随人脸转向自动美颜补光；自然肤色与浅色衣物保留明暗和织纹。'
        '景深和明暗服务剧情所需人数、背景群众与道具承重点，不为电影感虚化删人或把匣底桌面压黑；连续段的光向与色彩保持一致。'
        '仅一条有动机主运镜，重要眼神/口型可读，听者保持自然反应；参考图提供设计，成片不出现白底拼图、字幕或标注。'
        if language != 'en' else
        'Current project is photoreal live-action cinema; this supersedes conflicting legacy CG/3D-rendering prose only, preserving story and exact dialogue. '
        'Lock reference identity, facial bone structure, age, proportions, hair and every costume layer/color/trim. No recasting or beauty-filter redesign. '
        'Scale pores, peach fuzz, lip lines, skin-tone variation and natural asymmetry to shot distance; plausible soft skin highlights, no wax/plastic or sharpening halos. '
        'Real eyelid contact, moist tear line and scene-light catchlights; eyes target the intended person. Rooted hair/flyaways and naturally visible speaking teeth. '
        'Act stimulus -> recognition -> processing -> response through a few motivated eye/jaw/breath/weight cues, not blank faces or grimaces. '
        'Keep feet, torso/head/eye directions, seated/standing/kneeling heights and intended listeners consistent. Resting objects contact a named table/floor with contact shadows; grip and bear weight before lifting, receive securely before releasing a handoff. No hovering, sliding, intersections or duplicate actors. '
        'Each short answer keeps its named speaker, own voice and lips; listeners do not mouth it, OS has closed lips with emotional reaction. '
        'Preserve wardrobe, prop ownership, window frames, roof beams and posts through occlusion/refocus. Lighting, exposure, white balance, perspective and motion blur remain coherent. '
        'Motivate light from fixed scene sources and environmental bounce, tied to world landmarks rather than frame left/right; no face-tracking beauty fill. Preserve natural skin and light-costume texture. '
        'Depth of field and contrast must keep required cast, background workers and prop support surfaces readable; do not erase them for a cinematic look. Maintain world-light direction and palette across continuous shots. '
        'One motivated main camera path, readable key eyes/lips and natural listener reactions. Render one complete shot, never design-sheet panels, subtitles or labels.'
    )
    return cleaned + '\n\n' + heading + '\n' + text, {'revision': REVISION, 'style_key': style_key, 'photoreal': True}


def validate_optimized_speech(prompt, facts, *, model_label='SD2.5 专项稿'):
    """Require explicit named original speech lines, not inferred model intent."""
    contract = (facts.get('sd25_direction') or {}).get('speech_contract')
    if not contract:
        return
    # Identical scripted repetitions are valid; a paraphrase/summary must not add more.
    from collections import Counter
    expected = Counter(speech_text(item['text']) for item in contract)
    # Map normalized text back to the real line for named-speaker validation.
    tokens = list(re.finditer(r'\s+|\S', prompt))
    positions = [token.start() for token in tokens]
    normalized = ''.join(' ' if token[0].isspace() else token[0] for token in tokens)
    # Consume longer lines first so “不。” inside “我不。” is not counted twice.
    matches = list(re.finditer('|'.join(re.escape(words) for words in sorted(expected, key=len, reverse=True)), normalized))
    actual = Counter(match[0] for match in matches)
    for words, count in expected.items():
        if actual[words] != count:
            raise ValueError(model_label + '必须逐字保留原台词并仅在执行段出现一次，不能漏句、改写或重复：' + words)
    for item, match in zip(contract, matches):
        words = speech_text(item['text'])
        at = positions[match.start()]
        if match[0] != words:
            raise ValueError(model_label + '须保持原人声顺序')
        line_start = prompt.rfind('\n', 0, at) + 1
        prefix = prompt[line_start:at]
        actors = [name for name in re.findall(r'@\{([^{}]+)\}', prefix) if ':' not in name]
        named = [(prefix.find(row['speaker']), row['speaker']) for row in contract if row['speaker'] in prefix]
        first_speaker = actors[0] if actors else min(named)[1] if named else None
        if first_speaker is None or first_speaker.partition('#')[0] != item['speaker'].partition('#')[0]:
            raise ValueError(model_label + '每句台词同一行必须明确原说话者，不用“他/她/上一个人”代替：' + item['speaker'])
