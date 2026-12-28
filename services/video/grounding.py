"""Bind direction to the media actually retained by the reference budget."""
from __future__ import annotations

import re

from services.video.content import limit_subject_images


def has_numbered_images(prompt):
    return bool(re.search(r'\[(?:图|图片)\d+\]|<Picture\s+\d+>|@(?:image|图片|图)\d+', prompt or '', re.I))


def bind_text_only_props(prompt, subjects, allowed_names, *, keep_markers=False):
    """Remove false picture claims for explicitly approved, unpictured props.

    The original asset remains bound to the scene. Only a named prop declaration
    whose image has actually been omitted may become text-only. Never apply to
    cast/location, unspecified props, ambiguous shared numbers or spoken words.
    """
    if not allowed_names or 'subject_definitions:' not in prompt:
        return prompt, []
    by_name = {s['name']: s for s in subjects}
    owners, declarations = {}, []
    for line in prompt.splitlines():
        match = re.match(r'\s*<Subject\s+(\d+)>\s+is\b', line)
        names = re.findall(r'@\{([^}]+)\}', line)
        if not match or not names:
            continue
        indexes = set(re.findall(r'<Picture\s+(\d+)>', line))
        name = names[0]
        for index in indexes:
            owners.setdefault(index, set()).add(name)
        if name in allowed_names and name in by_name and not by_name[name].get('images'):
            declarations.append((name, int(match[1]), indexes))
    replacements, evidence = {}, []
    for name, subject_index, indexes in declarations:
        if any(owners[index] != {name} for index in indexes):
            raise ValueError('同一参考图编号被多个资产声明，无法安全改为场景内道具；未提交生成。')
        for index in indexes:
            replacements[index] = 'the established in-scene prop design (no separate image)'
        evidence.append({'name': name, 'subject_index': subject_index,
                         'former_picture_indexes': sorted(map(int, indexes)), 'mode': 'text_only_scene_prop'})
    # Keep the character-for-character original <d> content even if the dialogue
    # happens to mention a numbered picture or an asset marker literally.
    pieces = re.split(r'(<d>.*?</d>)', prompt, flags=re.S)
    for i in range(0, len(pieces), 2):
        text = re.sub(r'<Picture\s+(\d+)>', lambda m: replacements.get(m[1], m[0]), pieces[i])
        for item in evidence if not keep_markers else []:
            # The native declaration already describes this prop in context.
            # A bare name avoids re-inserting a stale design biography later.
            text = text.replace('@{' + item['name'] + '}', item['name'])
        pieces[i] = text
    return ''.join(pieces), evidence


def validate_named_media(prompt, subjects, ordered_images, voice_bindings):
    """Check native H3 identity declarations against FINAL attachments, before charging.

    Picture numbers in saved drafts may predate a newly reserved continuity tail.
    A structurally valid number can therefore name the wrong object or person.
    Never repair this by blindly renumbering unrelated numeric prose.
    """
    if 'subject_definitions:' not in prompt:
        return
    by_name = {s['name']: s for s in subjects}
    identities = {}
    for line in prompt.splitlines():
        definition = re.match(r'\s*<Subject\s+(\d+)>\s+is\b', line)
        names = re.findall(r'@\{([^}]+)\}', line)
        if not definition or not names:
            continue
        name = names[0]
        number = int(definition[1])
        if number in identities and identities[number] != name:
            raise ValueError('专项稿同一人物编号对应多个资产，未提交生成。')
        identities[number] = name
        subject = by_name.get(name)
        # A transformation may declare the base and an explicitly selected form
        # in one Subject line. The resolver verifies the database owner; a shared
        # display-name prefix alone is not evidence that two images belong to
        # the same asset. Keep all other numbered references strictly checked.
        owned_images = set(subject.get('images', [])) if subject else set()
        if subject and subject.get('asset_id') is not None:
            for named in names[1:]:
                form = by_name.get(named)
                if form and form.get('asset_id') == subject['asset_id']:
                    owned_images.update(form.get('images', []))
        for raw in re.findall(r'<Picture\s+(\d+)>', line):
            index = int(raw)
            if not subject or not (1 <= index <= len(ordered_images)) or ordered_images[index-1] not in owned_images:
                actual = ('、'.join(s['name'] for s in subjects if ordered_images[index-1] in s.get('images', []))
                          or '额外参考图') if 1 <= index <= len(ordered_images) else '不存在的附件'
                expected = [str(i) for i, image in enumerate(ordered_images, 1) if image in owned_images]
                correct = f'；{name} 实际对应第{"、".join(expected)}张图' if expected else f'；{name} 本次没有对应图片'
                raise ValueError(f'专项稿参考图错配：{name} 写为第{index}张图，但该编号实际是「{actual}」'
                                 + correct + '。请修正专项稿中的图片引用；未提交生成。')
    if voice_bindings is None:
        return
    audio = {name: binding['index'] for binding in voice_bindings for name in binding['subjects']}
    for line in prompt.splitlines():
        definition = re.match(r'\s*<Audio\s+(\d+)>\s+is\b', line)
        targets = re.findall(r'<Subject\s+(\d+)>', line)
        if definition:
            names = [identities.get(int(target)) for target in targets]
            if not targets:
                names = re.findall(r'@\{([^}]+)\}', line)
            for name in names:
                if name and audio.get(name) != int(definition[1]):
                    raise ValueError(f'专项稿音色错配：{name} 的音频编号与实际附件不符；未提交生成。')


def ground_subject_images(subjects, max_images, references, *, essential_names, numbered_draft=False):
    """Keep original subject order (also used for voices); protect cast and location.

    A numbered specialist draft cannot be renumbered safely here. Reject a lost
    essential reference rather than silently sending a different visual contract.
    """
    essential = [s for s in subjects if s['name'].partition('#')[0] in essential_names]
    if numbered_draft:
        retained = limit_subject_images(subjects, max_images, references)
    else:
        selected = set(references)
        required = list(dict.fromkeys(s['images'][0] for s in essential if s.get('images')))
        if len(selected.union(required)) > max_images:
            raise ValueError('人物、场景与接戏参考图超过模型图片上限，请减少参考图或拆镜；未提交生成。')
        selected.update(required)
        for s in subjects:
            for image in s.get('images', []):
                if len(selected) < max_images:
                    selected.add(image)
        retained = [{**s, 'images': [im for im in s.get('images', []) if im in selected]} for s in subjects]
    missing = [s['name'] for s in retained
               if s['name'].partition('#')[0] in essential_names and not s.get('images')]
    if missing:
        raise ValueError('人物或场景参考图缺失/超限：' + '、'.join(missing) + '。请调整参考图或拆镜；未提交生成。')
    omitted = [s['name'] for s, r in zip(subjects, retained) if s.get('images') and not r.get('images')]
    return retained, omitted


def reference_grounding(subjects, ordered_images, voice_bindings, params, prompt, *, generate_audio,
                        bind_performance=False, speech_source=None, location_names=()):
    """Final image/voice identities and speech modes; never repeat scripted words.

    Structured timings are used only when their words still occur in the active
    draft, so a manually edited draft cannot inherit an obsolete speech schedule.
    """
    lines = ['【实际素材与声源绑定】编号以本次真实附件为准；图片编号与音频编号相互独立。'
             '场景图用于建筑、摊位、铺面和道路的布局与材质，空场设计不表示成片无人；'
             '时间和光线按本镜剧情调整，禁止另造街道或照搬多格版式。']
    for s in subjects:
        indexes = [ordered_images.index(im) + 1 for im in s.get('images', []) if im in ordered_images]
        if indexes:
            lines.append(s['name'] + '=' + '、'.join(f'[图{i}]' for i in dict.fromkeys(indexes)))
        else:
            lines.append(s['name'] + '=本次无独立图片，仅文字设定，不冒称有图。')
        if s['name'].partition('#')[0] in location_names and indexes:
            lines.append(s['name'] + '为空间结构依据：全镜始终是同一个三维空间。'
                '门窗/帘口的数量、位置、尺寸、窗框、梁柱、顶棚形状、墙板、地面与陈设固定；'
                '人物移动、换焦或摄影机移动只能改变透视与遮挡，不能增删开口或重建装饰。'
                '道具图只锁该道具材质与外观，不替换场景的建筑结构；多视图只作同一空间的设计依据。')
    audio = {name: binding['index'] for binding in voice_bindings for name in binding['subjects']}
    native_subjects = {}
    for line in prompt.splitlines():
        definition = re.match(r'\s*(<Subject\s+\d+>)\s+is\b', line)
        names = re.findall(r'@\{([^}]+)\}', line)
        if definition and names:
            native_subjects[names[0]] = definition[1]
    events = []
    if generate_audio or bind_performance:
        lines.extend(f'{name}=音色[音频{index}]，只属于该角色，禁止随视线、近景或相邻人物转移。'
                     for name, index in audio.items())
        from services.storyboard.speech_tracks import spoken_parts
        from prompts.storyboard import TIMELINE, split_storyboard_voice_track
        try:
            for field in ('dialogue', 'narration'):
                for line in params.get(field, []):
                    start, name, words = spoken_parts(line)
                    if words.strip() not in prompt or (speech_source is not None and line not in speech_source):
                        return '\n'.join(lines), {'timings_applied': False}
                    end = float(TIMELINE.match(line)[2])
                    prefix, _ = split_storyboard_voice_track(line)
                    offscreen = re.search(r'画外|off[- ]?screen|voice[- ]?off', prefix, re.I)
                    mode = ('内心OS：仅观众听，画内本人闭口，同场人听不见' if field == 'narration' and re.search(r'\bos\b|内心', prefix, re.I)
                            else '画外旁白，不驱动画内人口型' if field == 'narration'
                            else '现场画外声：仍属于此人，不因此强行入画，画内听者不代做口型' if offscreen
                            else '现场对白：只有此人的嘴对应此句；其他人自然倾听，禁止代说')
                    subject = next((s for s in subjects if s['name'] == name), None)
                    indexes = [ordered_images.index(im) + 1 for im in subject.get('images', []) if im in ordered_images] if subject else []
                    identity = name + (f'/{native_subjects[name]}' if name in native_subjects else '')
                    if indexes:
                        identity += '/' + '、'.join(f'[图{i}]' for i in dict.fromkeys(indexes))
                    visible = field == 'dialogue' and not offscreen
                    overlap = False
                    if visible:
                        for other in params.get('dialogue', []):
                            other_start, other_name, _ = spoken_parts(other)
                            other_end = float(TIMELINE.match(other)[2])
                            if other_name != name and max(start, other_start) < min(end, other_end):
                                overlap = True
                                break
                    mouth = ('；发言前先让此人的脸与嘴可见，听者闭口接收；本句结束才交给下一位，'
                             '不把听者近景当成声源、不让上一说话者接走本句'
                             if visible and not overlap else
                             '；按原稿重叠时段分别保持各自声源与口型，不转移说话人' if visible else '')
                    cue = ''
                    if bind_performance:
                        # The authored delivery after the speaker label can name a listener,
                        # gaze target or hand action. Keep it tied to this specific voice.
                        delivery = re.search(r'[（(](.+)[）)]\s*[:：]\s*$', prefix)
                        if delivery and words.strip() not in delivery[1]:
                            cue = '；本句表演=' + delivery[1]
                    events.append((start, f'{start:g}s-{end:g}s：{name}；{mode}；'
                                   + (f'音色[音频{audio[name]}]' if name in audio else '未附独立音色样本，不借用别人的样本')
                                   + f'；身份绑定={identity}' + cue + mouth))
        except (ValueError, TypeError, KeyError):
            return '\n'.join(lines), {'timings_applied': False}
        if events:
            lines.append('以下只绑定原台词时段，不增加、复述或改写任何台词；不把画外声误配给近景听者：')
            lines.extend(event for _, event in sorted(events))
    return '\n'.join(lines), {'timings_applied': bool(events)}
