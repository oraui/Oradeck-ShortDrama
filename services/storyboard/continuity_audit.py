"""Sample real media for metered visual review. Never generates or replaces videos."""
import asyncio
import re
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from pydantic_ai import BinaryContent, ImageUrl
from models.ai_task import AiTask
from models.scene import Scene
from models.video import Video
from schemas.cinematography import VisualAudit
from services.creation_agent.skill_execution import current_execution
from services.creation_objects import project_write
from services.media_processing import run_media
from services.storyboard.cinematography import selected_video


async def audit_targets(scenes, video_ids=None):
    from services.storyboard.direction_sources import current_direction_version
    targets = []
    previous = None
    for scene in scenes:
        video = await selected_video(scene)
        if video_ids:
            chosen = await Video.filter(id__in=video_ids, scene_id=scene.id, status=3).exclude(url=None).order_by('-id').first()
            if chosen:
                video = chosen
        if video and (video_ids is None or video.id in video_ids):
            metadata = video.metadata or {}
            turns = metadata.get('speech_turns')
            if turns is None:
                # Old H3 takes stored timing and owners but no words or speech
                # mode. Use today's script only if every recorded turn matches.
                from services.storyboard.speech_tracks import confirmed_speech
                owners = (metadata.get('reference_grounding') or {}).get('utterances') or []
                draft = scene.metadata or {}
                current = confirmed_speech(scene.prompt_params, draft.get('generic_video_prompt') if draft.get('video_prompt_model') else scene.prompt)
                def signature(items):
                    return [(t['speaker'], t['start'], t['end']) for t in items]
                turns = current if signature(current) == signature(owners) else []
                turns = [{k:v for k,v in turn.items() if k not in {'words', 'listeners'}} for turn in turns]
            targets.append({'scene_id': scene.id, 'video_id': video.id, 'video_url': video.url,
                'speech_turns': turns,
                'camera_source': (metadata.get('cinematography') or {}).get('camera_source'),
                'contact_cues': metadata.get('contact_cues') or [],
                'previous_video_id': previous.id if previous else None,
                'previous_video_url': previous.url if previous else None,
                'plan_version': current_direction_version(scene, video)})
        previous = video
    return targets


def dialogue_samples(turns, duration):
    """Choose a pair in the longest part of each line where no other character speaks."""
    samples = {}
    for number, turn in enumerate(turns, 1):
        if not turn.get('visible_speech') or not 0 <= turn['start'] < turn['end'] <= duration + .05:
            continue
        start, end = turn['start'], min(turn['end'], duration)
        overlaps = sorted((max(start, other['start']), min(end, other['end'])) for other in turns
                          if other['speaker'] != turn['speaker'] and other['start'] < end and start < other['end'])
        gaps = []
        cursor = start
        for left, right in overlaps:
            if left > cursor:
                gaps.append((cursor, left))
            cursor = max(cursor, right)
        if cursor < end:
            gaps.append((cursor, end))
        if gaps:
            left, right = max(gaps, key=lambda gap: gap[1] - gap[0])
            if right - left >= .12:
                middle, delta = (left + right) / 2, min(.12, (right - left) / 4)
                samples[number] = (middle - delta, middle + delta)
    return samples


def contact_samples(cues, duration):
    from prompts.storyboard import TIMELINE
    frames = []
    for i, cue in enumerate(cues, 1):
        span = TIMELINE.match(cue)
        if span and 0 <= float(span[1]) < float(span[2]) <= duration + .05:
            start, end = float(span[1]), min(duration, float(span[2]))
            frames.extend((f'CONTACT {i}', start + (end - start) * fraction) for fraction in (.2, .5, .8))
    return frames


def extract_samples(path, directory, prefix, turns=(), contacts=()):
    from services.video.reference_media import _probe
    from services.video.last_frame import last_frame_service
    probe = _probe(path)
    duration = float(probe.get('format', {}).get('duration') or 0)
    if duration <= 0:
        raise ValueError('无法读取成片时长')
    times = [(prefix, duration * fraction) for fraction in (0, .25, .5, .75)]
    for number, pair in dialogue_samples(turns, duration).items():
        times.extend((f'LINE {number}', seconds) for seconds in pair)
    times.extend(contact_samples(contacts, duration))
    files = []
    for index, (label, seconds) in enumerate(times):
        out = directory / f'{prefix}-{index}.jpg'
        result = run_media(['ffmpeg', '-y', '-ss', str(seconds), '-i', str(path), '-an', '-vf',
            'scale=640:640:force_original_aspect_ratio=decrease', '-frames:v', '1', str(out)],
            capture_output=True, timeout=90)
        if result.returncode or not out.is_file():
            raise ValueError('成片采样失败，请检查 FFmpeg 和视频文件')
        files.append((out, f'{label} {seconds:.2f}s'))
    tail = directory / f'{prefix}-tail.png'
    last_frame_service._extract_with_ffmpeg(path, tail)
    files.append((tail, f'{prefix} END {duration:.2f}s'))
    return files, duration


def make_contact_sheet(samples, destination):
    cell_w, cell_h = 480, 300
    canvas = np.full((cell_h * ((len(samples) + 2) // 3), cell_w * 3, 3), (39, 24, 17), dtype=np.uint8)
    for index, (path, label) in enumerate(samples):
        frame = cv2.imread(str(path))
        if frame is None:
            raise ValueError('无法解码采样画面')
        height, width = frame.shape[:2]
        scale = min((cell_w - 12) / width, (cell_h - 34) / height)
        frame = cv2.resize(frame, (max(1, int(width * scale)), max(1, int(height * scale))))
        height, width = frame.shape[:2]
        x, y = (index % 3) * cell_w, (index // 3) * cell_h
        left, top = x + (cell_w - width) // 2, y + 28 + (cell_h - 34 - height) // 2
        canvas[top:top + height, left:left + width] = frame
        cv2.putText(canvas, label, (x + 10, y + 19), cv2.FONT_HERSHEY_SIMPLEX, .5, (255, 255, 255), 1, cv2.LINE_AA)
    if not cv2.imwrite(str(destination), canvas, [cv2.IMWRITE_JPEG_QUALITY, 88]):
        raise ValueError('无法保存采样联系表')


def freeze_intervals(path, directory, duration):
    out = directory / 'freeze-null.bin'
    result = run_media(['ffmpeg', '-y', '-i', str(path), '-an', '-vf', 'freezedetect=n=-50dB:d=0.7',
        '-f', 'null', str(out)], capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=120)
    if result.returncode:
        return [], '静帧扫描失败，不能判断卡顿'
    events = re.findall(r'freeze_(start|end):\s*([0-9.]+)', result.stderr or '')
    spans, start = [], None
    for kind, raw in events:
        if kind == 'start':
            start = float(raw)
        elif start is not None:
            spans.append({'start': start, 'end': float(raw)})
            start = None
    if start is not None:
        spans.append({'start': start, 'end': duration})
    return spans, None


async def sample_evidence(target, directory):
    from config import settings
    from services.oss import oss
    from services.video.source import materialize_video_source
    current = await materialize_video_source(target['video_url'], directory / 'current.mp4',
        media_root=Path(settings.MEDIA_PATH), oss_provider=oss)
    samples, duration = await asyncio.to_thread(extract_samples, current, directory, 'CURRENT',
        target.get('speech_turns') or [], target.get('contact_cues') or [])
    if target.get('previous_video_url'):
        from services.video.last_frame import last_frame_service
        previous = await materialize_video_source(target['previous_video_url'], directory / 'previous.mp4',
            media_root=Path(settings.MEDIA_PATH), oss_provider=oss)
        tail = directory / 'previous-tail.png'
        await asyncio.to_thread(last_frame_service._extract_with_ffmpeg, previous, tail)
        samples.insert(0, (tail, 'PREVIOUS END'))
    contact = directory / 'contact.jpg'
    await asyncio.to_thread(make_contact_sheet, samples, contact)
    freezes, error = await asyncio.to_thread(freeze_intervals, current, directory, duration)
    return contact, duration, freezes, error


async def store_contact(path, target, task_id, team_id):
    from config import settings
    from services.oss import oss, make_upload_key
    import shutil
    name = f'continuity-audits/{target["video_id"]}-{task_id}.jpg'
    if oss.enabled:
        key = make_upload_key(team_id, name)
        await oss.put_file(key, path, 'image/jpeg')
        return key
    destination = Path(settings.MEDIA_PATH) / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    await asyncio.to_thread(shutil.copyfile, path, destination)
    return '/media/' + name


def audit_status(result):
    if result.issues:
        return 'issues'
    if result.confidence < .8 or result.uncertain or any(s.posture == 'unknown' for s in result.start_states + result.end_states):
        return 'unknown'
    return 'pass'


def check_speaking_faces(report, turns, observations, samples):
    report['speech_observations'] = []
    for index, turn in enumerate(turns, 1):
        if not turn.get('visible_speech'):
            continue
        matches = [item for item in observations if item.turn == index]
        expected = turn['speaker']
        observed = matches[0].visible_articulating_actor if index in samples and len(matches) == 1 else None
        report['speech_observations'].append({'turn': index, 'start': turn['start'], 'end': turn['end'],
            'expected': expected, 'observed': observed, 'evidence': matches[0].evidence if index in samples and len(matches) == 1 else ''})
        if not observed:
            report['uncertain'].append(f'{turn["start"]:g}–{turn["end"]:g}s {expected}的现场对白：采样未能确认发言口型。')
            continue
        if observed.partition('#')[0] != expected.partition('#')[0]:
            report['issues'].append({'at_seconds': turn['start'], 'category':'speaker','severity':'error',
                'evidence':f'剧本发言人是{expected}，采样中疑似开口的是{observed}。{matches[0].evidence}',
                'suggestion':f'回看此句声画；在首字前交代{expected}的脸，让听者收声。'})


async def add_design_evidence(contact, scene, directory):
    """Keep video samples intact and add labeled, current character designs below."""
    from services.video.asset_resolver import resolve_assets, normalize_selected_variant_ids
    from services.oss.studio_client import open_source
    await scene.fetch_related('chapter')
    await scene.fetch_related('assets')
    actors = [asset for asset in scene.assets if asset.asset_type == 1]
    subjects = await resolve_assets('', scene.chapter.novel_id, chapter_number=scene.chapter.number,
        selected_asset_ids=[asset.id for asset in actors], include_selected=True,
        selected_variant_ids=normalize_selected_variant_ids((scene.metadata or {}).get('asset_variant_ids')))
    canvas = cv2.imread(str(contact))
    if canvas is None:
        raise ValueError('无法读取成片采样图')
    panels, references = [], []
    for subject in subjects:
        source = next(iter(subject.get('images') or []), None)
        if not isinstance(source, str):
            continue
        if not source.startswith(('data:', '/media/')):
            references.append({'name':subject['name'], 'unavailable':True,
                'rule':'Design could not be loaded for this check; do not claim costume verification.'})
            continue
        with open_source(source) as (_, stream):
            frame = cv2.imdecode(np.frombuffer(stream.read(), dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            continue
        panel = np.full((320, 480, 3), (39, 24, 17), dtype=np.uint8)
        scale = min(468 / frame.shape[1], 280 / frame.shape[0])
        frame = cv2.resize(frame, (max(1,round(frame.shape[1]*scale)),max(1,round(frame.shape[0]*scale))))
        h,w=frame.shape[:2]
        panel[32:32+h,(480-w)//2:(480-w)//2+w]=frame
        label = f'ASSET DESIGN {len(references)+1}'
        cv2.putText(panel,label,(8,21),cv2.FONT_HERSHEY_SIMPLEX,.55,(255,255,255),1,cv2.LINE_AA)
        references.append({'label':label, 'name':subject['name'], 'rule':'Only this design controls costume; not a video observation.'})
        panels.append(panel)
    if not panels:
        return contact, references
    cols = 3
    width = max(canvas.shape[1], cols*480)
    combined=np.full((canvas.shape[0]+320*((len(panels)+cols-1)//cols),width,3),(39,24,17),dtype=np.uint8)
    combined[:canvas.shape[0],:canvas.shape[1]]=canvas
    for i,panel in enumerate(panels):
        y=canvas.shape[0]+320*(i//cols);x=480*(i%cols)
        combined[y:y+320,x:x+480]=panel
    out=directory/'contact-with-designs.jpg'
    cv2.imwrite(str(out),combined,[cv2.IMWRITE_JPEG_QUALITY,90])
    return out,references


def check_presence_and_costume(report, result, presence, references, duration):
    end_seen={s.name for s in result.end_states}
    missing=set(presence.get('required_end_names') or [])-end_seen
    for name in sorted(missing):
        if result.confidence >= .8:
            report['issues'].append({'severity':'error','at_seconds':duration,'category':'presence',
                'evidence':f'本镜要求尾画面出现 {name}，末帧观察中未确认其出现。',
                'suggestion':'保留镜头推进，在接近目的位置时显露该人物及指定姿态，不能只生成空场景或路人。'})
        else:
            report['uncertain'].append(f'尾画面要求出现 {name}，采样无法确认。')
    names={item['name'] for item in references}
    unavailable={item['name'] for item in references if item.get('unavailable')}
    for endpoint,states,at in [('start',result.start_states,0),('end',result.end_states,duration)]:
        for state in states:
            if state.name not in names:
                continue
            if state.name in unavailable:
                report['uncertain'].append(f'{state.name} 的角色设定图未能载入，本次不能确认服饰一致。')
                continue
            if state.wardrobe_matches_reference is False and result.confidence >= .8:
                report['issues'].append({'severity':'error','at_seconds':at,'category':'costume',
                    'evidence':f'{state.name} {endpoint}：实图观察服饰「{state.wardrobe}」与当前角色设定不符。',
                    'suggestion':'按同一角色或所选形态图保持服装配色、饰边、材质和发型；移除旧提示词的冲突外观。'})
            elif state.wardrobe_matches_reference is None or state.wardrobe=='unknown':
                report['uncertain'].append(f'{state.name} {endpoint} 的服饰无法与角色设定图可靠比对。')


async def vision_input(execution, contact):
    """Cat API rejects inline binary even below 1 MiB; use its existing direct-upload contract."""
    from services.creation_agent.skill_execution import require_workflow_model
    from services.billing.platform import is_platform_model
    from services.oss.studio_client import studio_client
    chosen, _ = await require_workflow_model(execution.params)
    if is_platform_model(chosen):
        client = studio_client(execution.params.get('team_id'), base_url=chosen.base_url, api_key=chosen.api_key)
        if client is None:
            raise ValueError('当前平台未配置成片检查图片直传，请检查平台素材上传配置')
        reference = await client.resolve_for_generation(contact)
        return ImageUrl(url=reference, media_type='image/jpeg', force_download=False)
    return BinaryContent(data=contact.read_bytes(), media_type='image/jpeg')


async def check_target(params, target):
    execution = current_execution.get()
    scene = await Scene.get(id=target['scene_id'])
    plan = ((scene.metadata or {}).get('cinematography') or {}).get('plan')
    if target.get('camera_source') == 'confirmed_storyboard':
        video = await Video.get(id=target['video_id'], scene_id=scene.id)
        plan = ((video.metadata or {}).get('cinematography') or {}).get('plan')
    with TemporaryDirectory(prefix='novelvids-continuity-') as temp:
        contact, duration, freezes, scan_error = await sample_evidence(target, Path(temp))
        contact, designs = await add_design_evidence(contact, scene, Path(temp))
        presence = (scene.metadata or {}).get('video_presence_contract') or {}
        audit_plan = plan
        if plan and target.get('camera_source') == 'confirmed_storyboard':
            audit_plan = {key: value for key, value in plan.items() if not key.startswith('camera_')}
            audit_plan['camera_source'] = 'User-confirmed storyboard. Assess actual continuity. Camera notes in the written plan do not determine angle or cuts.'
        result = await execution.generate('structured', {
            'segment': f'audit:{target["video_id"]}', 'video_id': target['video_id'], 'duration': duration,
            'planned_not_observed': audit_plan, 'story': scene.description, 'freeze_candidates': freezes,
            'scripted_turns_not_observed': target.get('speech_turns') or [],
            'scripted_contacts_not_observed': target.get('contact_cues') or [],
            'design_references_not_video_frames': designs, 'required_visible_end': presence.get('required_end_names', []),
            'labels': 'Reading order left to right: PREVIOUS END (if present), CURRENT 0, 25%, 50%, 75%, END. '
                      'LINE N pairs show two nearby frames inside the Nth scripted turn. For each visible speech turn '
                      'return one speaking_faces observation. Compare lip/jaw changes and design identity, include '
                      'concrete visual evidence. If obscured, still, a cut, ambiguous, or multiple mouths move, use null. '
                      'Never identify a voice, verify words, or infer speech from a smile, framing or the script alone. '
                      'Where listeners are named, inspect eyelines and blocking in context; distinguish the intended '
                      'addressee from someone merely mentioned or briefly glanced at. Report visible misdirection. '
                      'For each CONTACT N sequence trace the limb from the actor to the recipient and describe the '
                      'actual reaction. Wrong owner or target is an issue; if occluded, record uncertainty. '
                      'CURRENT and LINE are the current shot. Distinguish observed states from planned values. '
                      'ASSET DESIGN images below are reference designs, never video frames. Compare actual costumes to the matched design. '
                      'No previous frame means the boundary cannot be verified. Sparse samples cannot prove frame-perfect fluidity.'},
            VisualAudit, additional_instructions=params['direction_skill'],
            media=[await vision_input(execution, contact)],
            activity_label=f'检查第 {scene.sequence} 镜实际姿态、运镜和首尾接戏')
        contact_ref = await store_contact(contact, target, params['task_id'], params.get('team_id'))
    report = {**result.model_dump(), 'status': audit_status(result),
        'video_url': target['video_url'], 'video_id': target['video_id'], 'plan_version': target['plan_version'],
        'previous_video_id': target.get('previous_video_id'), 'previous_video_url': target.get('previous_video_url'),
        'contact_sheet': contact_ref, 'freeze_candidates': freezes, 'scan_error': scan_error,
        'design_reference_count': sum(not item.get('unavailable') for item in designs),
        'task_id': params['task_id']}
    turns = target.get('speech_turns') or []
    samples = dialogue_samples(turns, duration)
    report['sample_count'] = ((6 if target.get('previous_video_url') else 5) + 2 * len(samples)
                              + len(contact_samples(target.get('contact_cues') or [], duration)))
    check_speaking_faces(report, turns, result.speaking_faces, samples)
    check_presence_and_costume(report, result, presence, designs, duration)
    if plan:
        expected = {s['name'] for s in plan['start_states'] + plan['end_states']}
        seen = {s.name for s in result.start_states + result.end_states}
        if expected - seen:
            report['uncertain'].append('部分计划人物无法在采样中确认：' + '、'.join(sorted(expected - seen)))
        if plan['transition'] == 'continuous' and scene.sequence > 1 and not target.get('previous_video_url'):
            report['uncertain'].append('上一镜尚无已完成视频，不能核验接点')
        if result.confidence >= .8:
            for endpoint, observed, at in [('start', result.start_states, 0), ('end', result.end_states, duration)]:
                planned = {s['name']: s for s in plan[endpoint + '_states']}
                for actual in observed:
                    goal = planned.get(actual.name)
                    if goal and goal['posture'] != 'unknown' and actual.posture != 'unknown' and goal['posture'] != actual.posture:
                        report['issues'].append({'severity': 'error', 'at_seconds': at, 'category': 'posture',
                            'evidence': f'{actual.name} {endpoint}：计划 {goal["posture"]}，实际观察 {actual.posture}',
                            'suggestion': '回看采样证据，保持此镜与前后镜姿态一致；需要坐站变化时在镜内安排完整起身或坐下动作。'})
    if report['issues']:
        report['status'] = 'issues'
    if report['uncertain'] and report['status'] == 'pass':
        report['status'] = 'unknown'
    if freezes or scan_error:
        if report['status'] == 'pass':
            report['status'] = 'unknown'
    async with project_write(params['novel_id']):
        video = await Video.get(id=target['video_id'], scene_id=target['scene_id'])
        await scene.refresh_from_db()
        from services.storyboard.direction_sources import current_direction_version
        if video.url != target['video_url'] or current_direction_version(scene, video) != target['plan_version']:
            raise ValueError('视频或方案已更换，旧检查未应用')
        video.metadata = {**(video.metadata or {}), 'continuity_audit': report, 'continuity_audit_error': None}
        await video.save(update_fields=['metadata'])
    return {'video_id': target['video_id'], 'status': report['status']}


async def run_audit(params):
    from services.creation_agent.operation_receipts import execute_step
    results, errors = [], []
    for index, target in enumerate(params['audit_targets']):
        await current_execution.get().before_request()
        try:
            async def work():
                return await check_target(params, target)
            result = await execute_step(params['task_id'], f'audit:save:{target["video_id"]}', work)
            results.append(result)
        except Exception as error:
            from utils.messages import public_generation_error
            message = public_generation_error(str(error))
            errors.append({'video_id': target['video_id'], 'message': message})
            async with project_write(params['novel_id']):
                video = await Video.get(id=target['video_id'])
                video.metadata = {**(video.metadata or {}), 'continuity_audit_error': message}
                await video.save(update_fields=['metadata'])
        progress = {'completed': len(results), 'errors': errors, 'total': len(params['audit_targets']), 'results': results}
        await AiTask.filter(id=params['task_id']).update(response_data=progress,
            progress=round((index + 1) / len(params['audit_targets']) * 100))
    return progress


async def queue_auto_audit(video):
    """Called only for new takes explicitly admitted with auto audit enabled."""
    if video.status != 3 or not video.url or not (video.metadata or {}).get('cinematography', {}).get('settings', {}).get('auto_audit'):
        return None
    if (video.metadata or {}).get('continuity_audit_task_id'):
        return await AiTask.get_or_none(id=video.metadata['continuity_audit_task_id'])
    from types import SimpleNamespace
    from services.storyboard.cinematography import submit_direction_task
    scene = await Scene.get(id=video.scene_id).prefetch_related('chapter')
    metadata = video.metadata or {}
    user = SimpleNamespace(id=metadata['user_id']) if metadata.get('user_id') else None
    ctx = SimpleNamespace(team_id=metadata.get('team_id'), user=user)
    try:
        task = await submit_direction_task(scene.chapter_id, 'audit', ctx, video_ids=[video.id])
        async with project_write(scene.chapter.novel_id):
            await video.refresh_from_db()
            video.metadata = {**(video.metadata or {}), 'continuity_audit_task_id': str(task.id)}
            await video.save(update_fields=['metadata'])
        return task
    except Exception as error:
        from utils.messages import public_generation_error
        async with project_write(scene.chapter.novel_id):
            await video.refresh_from_db()
            video.metadata = {**(video.metadata or {}), 'continuity_audit_error': public_generation_error(str(error))}
            await video.save(update_fields=['metadata'])
        return None
