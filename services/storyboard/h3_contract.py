"""H3 planning and attachment budget shared by extraction, optimization and delivery."""
import re

from fastapi import HTTPException

from services.storyboard.speech_tracks import confirmed_speech

REVISION = 'h3-channel-v1'
TAIL_LABEL = '上一镜实际尾帧'


def validate_speech(prompt, events, *, require_labels=True):
    if not events:
        return
    tags = list(re.finditer(r'<d>\s*(?:\[[^\]\n]+\]\s*)?(.*?)</d>', prompt, re.S))
    if [tag[1].strip() for tag in tags] != [event['words'] for event in events]:
        raise ValueError('H3 对白与当前人声时间轴不符，请按原顺序逐字写入每句台词一次。')
    actors = {m[1]: m[2] for m in re.finditer(
        r'(?m)^\s*<Subject\s+(\d+)>\s+is\b[^\n]*?@\{([^}]+)\}', prompt)}
    voice_ids = {event['speaker'].partition('#')[0]: event['voice_id'] for event in events}
    for line in prompt.splitlines():
        if not re.match(r'^\s*<Audio\s+\d+>\s+is\b', line):
            continue
        for subject, name, sid in re.findall(r'(?:<Subject\s+(\d+)>|@\{([^}]+)\})\s*\(S(\d+)\)', line):
            expected = voice_ids.get((actors.get(subject, '') if subject else name).partition('#')[0])
            if expected is not None and int(sid) != expected:
                raise ValueError(f'H3 音色声明中的说话人编号与首次发言顺序不符，应为 (S{expected})。')
    for event, tag in zip(events, tags):
        # A directly adjacent label names the source, even if the preceding
        # direction mentions several listeners. Never infer ownership by proximity.
        label = re.search(r'(?:<Subject\s+(\d+)>\s*)?\(S(\d+)\)\s*[:,：]?\s*$', prompt[:tag.start()])
        if not label and not require_labels:  # Legacy full-prose H3 drafts.
            continue
        actor = event['speaker'].partition('#')[0]
        pictured = any(name.partition('#')[0] == actor for name in actors.values())
        if (not label or int(label[2]) != event['voice_id']
                or (label[1] or pictured) and actors.get(label[1], '').partition('#')[0] != actor):
            raise ValueError(f'H3 台词归属不符：请将 {event["speaker"]} 的人物编号和 (S{event["voice_id"]}) 紧贴该句 <d>。')


def bind_utterances(prompt, events, voices, *, inline_blocking=False):
    """Bind the actual submitted voice beside each native line, including legacy prose drafts."""
    if not events:
        return prompt, []
    validate_speech(prompt, events, require_labels=False)
    actors = re.findall(r'(?m)^\s*(<Subject\s+\d+>)\s+is\b[^\n]*?@\{([^}]+)\}', prompt)
    by_voice = {name: v['index'] for v in voices for name in v['subjects']}
    receipt = []
    pieces = []
    cursor = 0
    for event, tag in zip(events, re.finditer(r'<d>.*?</d>', prompt, re.S)):
        name = event['speaker']
        base = name.partition('#')[0]
        exact = [subject for subject, actor in actors if actor == name]
        candidates = exact or [subject for subject, actor in actors if actor.partition('#')[0] == base]
        prefix = prompt[cursor:tag.start()]
        label = re.search(r'(?:(<Subject\s+\d+>)\s*)?\(S\d+\)\s*[:,：]?\s*$', prefix)
        subject = label[1] if label and label[1] else None
        if (subject and subject not in candidates) or (not subject and len(candidates) > 1):
            raise ValueError(f'H3 无法唯一绑定「{name}」的台词与角色形态，请核对人物编号。')
        subject = subject or next(iter(candidates), None)
        indices = {i for actor, i in by_voice.items() if actor.partition('#')[0] == base}
        index = by_voice.get(name)
        if index is None and len(indices) == 1:
            index = next(iter(indices))
        sid = f'(S{event["voice_id"]})'
        binding = ' '.join(part for part in (subject, sid) if part)
        voice = f'Voice of {name}: <Audio {index}> (timbre only). ' if index else f'Voice of {name}, own delivery. '
        if inline_blocking:
            target = '、'.join(event.get('listeners') or [])
            mode = ('本人开口，听者闭口' if event['visible_speech'] else '画外声，画内人不做口型')
            voice = (f'{name}对{target}说，' if target else f'{name}，') + mode + '。' + voice
        pieces.extend([prefix[:label.start()] if label else prefix, voice, binding, ' ', tag[0]])
        receipt.append(dict(speaker=name, subject=subject, voice_id=event['voice_id'],
                            audio_index=index, start=event['start'], end=event['end']))
        cursor = tag.end()
    pieces.append(prompt[cursor:])
    return ''.join(pieces), receipt


def reserve_tail(project, scene=None, *, sequence=None):
    settings = getattr(project, 'cinematography_settings', None) or {}
    if scene:
        from services.storyboard.camera_techniques import effective_settings
        settings = effective_settings(scene, settings)
    number = sequence if sequence is not None else scene.sequence
    plan = (((scene.metadata or {}).get('cinematography') or {}).get('plan') or {}) if scene else {}
    return bool(settings.get('state_continuity') and number > 1
                and plan.get('transition', 'continuous') == 'continuous')


def allocate_images(subjects, max_images, references, prop_ids, *, reserved=0):
    """Keep the original order, protect each cast/location, then fit prop images.

    All subjects remain bound, including text-only props. Optional additional
    angles never displace a person's or location's primary image.
    """
    selected = set(references)
    budget = max_images - reserved
    required = {s['images'][0] for s in subjects
                if s.get('images') and s.get('asset_id') not in prop_ids}
    if len(selected | required) > budget:
        raise ValueError('人物、场景与接戏参考图超过模型图片上限，请减少同镜人物或拆镜；未提交生成。')
    selected.update(required)
    # One primary design per prop before spending slots on secondary angles.
    for images in ([s['images'][:1] for s in subjects if s.get('images')],
                   [s.get('images', [])[1:] for s in subjects]):
        for group in images:
            for image in group:
                if len(selected) < budget:
                    selected.add(image)
    return [{**s, 'images': [im for im in s.get('images', []) if im in selected]} for s in subjects]


def optimization_facts(facts, caps, project, scene):
    if scene.duration > caps.duration_max or not caps.duration_min <= facts['duration'] <= caps.duration_max:
        raise HTTPException(422, f'第 {scene.sequence} 镜必须按 {caps.duration_min:g}—{caps.duration_max:g} 秒拆分动作和对白后再优化；不能直接截短原剧情')
    from services.video.capabilities import validate_selection
    validate_selection(caps, generation_mode=facts.get('generation_mode', 'reference'),
        resolution=None, aspect_ratio=facts.get('aspect_ratio'), duration=facts['duration'],
        output_format=None, generate_audio=None, return_last_frame=False)
    media = [dict(item) for item in facts.get('submitted_media', [])]
    tail = reserve_tail(project, scene) and facts.get('generation_mode', 'reference') == 'reference'
    if tail and not any(m['type'] == 'image' and m['label'] == TAIL_LABEL for m in media):
        media.append({'type': 'image', 'label': TAIL_LABEL})
    for kind, limit in (('image', caps.max_reference_images), ('video', caps.max_reference_videos),
                        ('audio', caps.max_reference_audios)):
        if sum(m['type'] == kind for m in media) > limit:
            raise HTTPException(422, f'H3 当前渠道最多接收 {limit} 份{kind}参考素材（含接戏尾帧），请先调整素材再优化')
    from services.storyboard.cinematic_realism import craft_context
    params = getattr(scene, 'prompt_params', None) or {}
    generic = facts.get('generic_prompt') or ''
    from services.storyboard.authored_panels import current_panels
    turns = confirmed_speech(params, generic)
    panels = current_panels(params, generic, turns)
    staging = {key: params[key] for key in ('spatial_relationships', 'actions', 'transition')
               if params.get(key) and all(isinstance(part, str) and part in generic for part in
               (params[key] if isinstance(params[key], list) else [params[key]]))}
    return {**facts, 'submitted_media': media, 'optimization_revision': REVISION,
            'cinematic_realism': craft_context(project, scene),
            'h3_delivery': {'duration_min': caps.duration_min, 'duration_max': caps.duration_max,
                'speech': turns, 'staging': staging, **({'authored_panels': panels} if panels else {}),
                'max_reference_images': caps.max_reference_images, 'continuity_tail_reserved': tail,
                'supports_audio_output': caps.supports_audio,
                'rules': ('Plan only the supplied shot and submitted_media in their exact attachment order. '
                    'All asset markers remain semantic bindings; a prop without a submitted image is text-only, '
                    'never claim it owns a Picture. Preserve exact words, speaker, addressee and eyeline. '
                    'Use staging.spatial_relationships as starting positions. Tie each timed action to its actor, '
                    'contact or stimulus, and visible result. Use that result as the next beat’s starting state. '
                    'End on the supplied transition. Keep listeners in place through the preceding line. '
                    'For rapid live exchanges establish screen direction first. If two mouths compete in a wide '
                    'shot, use same-side singles between turns. For a requested unbroken take use blocking and '
                    'focus instead. In each beat identify the actor, intended listener or physical target, '
                    'prop owner, hand, point of contact and what changes. Keep hands attributable in inserts. '
                    'For each confirmed speech event put <Subject N> (Sx) immediately before its <d> tag '
                    '(just (Sx) for an undeclared offscreen voice). Use voice_id in order of first speech, '
                    'independent of picture and audio attachment order. Preserve exact punctuation and line order. '
                    'Keep the active mouth readable until the line ends unless the script specifies offscreen speech. '
                    'Show normal on-set speech and listening mouths even when audio output is unavailable; '
                    'never turn live dialogue into closed-mouth narration. Keep wardrobe, fixed set geometry, '
                    'crowd presence and supported/contacting props consistent through every camera move. '
                    'The continuity tail is a state reference, not a new actor or location.')}}


async def numbered_optimization_facts(facts, caps, project, scene):
    """Use resolved image content for numbered asset slots. Keep extra uploads in editor order."""
    if facts.get('generation_mode') != 'reference':
        return optimization_facts(facts, caps, project, scene)
    from services.video.asset_resolver import normalize_selected_variant_ids, resolve_assets
    assets = await scene.assets.all()
    metadata = scene.metadata or {}
    subjects = await resolve_assets(facts['generic_prompt'], project.id, chapter_number=scene.chapter.number,
        selected_asset_ids=[asset.id for asset in assets],
        selected_variant_ids=normalize_selected_variant_ids(metadata.get('asset_variant_ids')), include_selected=True)
    names = {s['name'] for s in subjects}
    media = facts.get('submitted_media', [])
    def asset_label(item):
        return all(label.replace(' · ', '#') in names for label in item['label'].split('、'))
    extras = [item for item in media if item['type'] == 'image' and not asset_label(item) and item['label'] != TAIL_LABEL]
    if reserve_tail(project, scene):
        extras = [{'type': 'image', 'label': TAIL_LABEL}, *extras]
    props = {asset.id for asset in assets if asset.asset_type == 3}
    excluded = props.intersection(metadata.get('video_text_only_prop_ids') or [])
    subjects = [{**s, 'images': []} if s['asset_id'] in excluded else s for s in subjects]
    try:
        retained = allocate_images(subjects, caps.max_reference_images, [], props, reserved=len(extras))
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    owners = {}
    for subject in retained:
        for image in subject['images']:
            owners.setdefault(image, []).append(subject['name'])
    images = [{'type': 'image', 'label': '、'.join(labels)} for labels in owners.values()]
    return optimization_facts({**facts, 'submitted_media': [*images, *extras, *(m for m in media if m['type'] != 'image')]},
                              caps, project, scene)
