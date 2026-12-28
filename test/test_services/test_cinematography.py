from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
import subprocess

import pytest
from fastapi import HTTPException
import cv2
import numpy as np

from auth.deps import AuthContext
from models.ai_task import AiTask
from models.asset import Asset
from models.scene import Scene
from models.video import Video
from schemas.cinematography import DirectionSettings, EpisodeDirection, VisualAudit
from schemas.video import VideoGenerateRequest, VideoReferenceMedia
from services.creation_agent.skill_execution import current_execution, SkillExecution
from services.storyboard.cinematography import (episode_input, generation_direction, run_direction,
    submit_direction_task, direction_report, validate_direction, selected_video)
from services.storyboard.continuity_audit import (audit_status, audit_targets, sample_evidence, run_audit)
from test.test_services.test_skill_workflow import enabled_project


def state(posture='sitting'):
    return dict(name='Alex', posture=posture, position='桌边画面左侧', facing='向右', held_props=['杯子'], action_phase='持杯等待')


def plan_data():
    shot = dict(sequence=1, continuity_group='room', transition='continuous', transition_reason='同一房间连续动作',
        camera_move='tracking', camera_start='桌边中景', camera_end='人物侧面中近景',
        camera_path='沿桌边向右横移，保持同侧轴线和视差，以匀速延续', movement_reason='跟随视线揭示门口',
        boundary_action='人物持续端杯，镜头匀速移动穿过桌角', start_states=[state()], end_states=[state()])
    return {'movement_arc': '全程沿桌边连续跟拍，通过地标揭示空间', 'shots': [shot,
        {**deepcopy(shot), 'sequence': 2, 'camera_start': shot['camera_end']}]}


async def setup_episode(**options):
    project, chapter, _ = await enabled_project()
    project.cinematography_settings = DirectionSettings(camera_motion=True, state_continuity=True, **options).model_dump()
    await project.save(update_fields=['cinematography_settings'])
    asset = await Asset.create(novel=project, canonical_name='Alex', asset_type=1, description='黑衣人物')
    scenes = [await Scene.create(chapter=chapter, sequence=i, prompt=f'原稿 {i} @Alex', description=f'端杯 {i}', duration=6)
              for i in (1, 2)]
    for scene in scenes:
        await scene.assets.add(asset)
    return project, chapter, scenes


async def apply_plan(chapter):
    _, _, facts, version = await episode_input(chapter.id)
    task = await AiTask.create(task_type=8, status=2, request_params={})
    params = {'task_id': str(task.id), 'novel_id': chapter.novel_id, 'chapter_id': chapter.id,
              'direction_input': facts, 'direction_version': version, 'direction_skill': 'test rules'}
    generate = AsyncMock(return_value=EpisodeDirection.model_validate(plan_data()))
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        await run_direction(params)
    finally:
        current_execution.reset(token)
    return params, generate


@pytest.mark.asyncio
async def test_whole_episode_ledger_rejects_posture_prop_and_direction_jumps():
    _, chapter, _ = await setup_episode()
    _, _, facts, _ = await episode_input(chapter.id)
    good = EpisodeDirection.model_validate(plan_data())
    validate_direction(good, facts)
    for field, changed in [('posture', 'standing'), ('position', '门外'), ('held_props', []), ('facing', '向左')]:
        bad = good.model_copy(deep=True)
        setattr(bad.shots[1].start_states[0], field, changed)
        with pytest.raises(ValueError, match='与上一镜尾状态不一致'):
            validate_direction(bad, facts)
    missing = good.model_copy(deep=True)
    missing.shots.pop()
    with pytest.raises(ValueError, match='完整覆盖'):
        validate_direction(missing, facts)
    stationary = good.model_copy(deep=True)
    for shot in stationary.shots:
        shot.camera_move = 'static'
    with pytest.raises(ValueError, match='固定机位'):
        validate_direction(stationary, facts)
    abrupt = good.model_copy(deep=True)
    abrupt.shots[1].camera_start = '门外俯视全景'
    with pytest.raises(ValueError, match='首机位必须原样继承'):
        validate_direction(abrupt, facts)


@pytest.mark.asyncio
async def test_visible_rise_within_shot_and_story_time_jump_are_valid():
    _, chapter, _ = await setup_episode()
    _, _, facts, _ = await episode_input(chapter.id)
    data = plan_data()
    data['shots'][0]['end_states'][0]['posture'] = 'standing'
    data['shots'][0]['boundary_action'] = '前倾放稳双脚，扶桌起身，重心稳定后持杯站立，持续横移'
    data['shots'][1]['start_states'][0]['posture'] = 'standing'
    validate_direction(EpisodeDirection.model_validate(data), facts)
    data = plan_data()
    data['shots'][1].update(transition='time_jump', transition_reason='原文第二天', continuity_group='next-day')
    data['shots'][1]['start_states'][0]['posture'] = 'standing'
    validate_direction(EpisodeDirection.model_validate(data), facts)


@pytest.mark.asyncio
async def test_anonymous_hand_from_script_can_continue_without_inventing_registered_identity():
    _, chapter, _ = await setup_episode()
    _, _, facts, _ = await episode_input(chapter.id)
    facts['shots'][0]['prompt'] = '一只握墨笔的手进入画面，不出现完整人物。'
    facts['shots'][1]['prompt'] = '镜头继续缓推，墨痕逐渐充满画面。'
    data = plan_data()
    for shot in data['shots']:
        for value in shot['start_states'] + shot['end_states']:
            value.update(name='握墨笔的手（人物未完整入画）', posture='unknown')
    validate_direction(EpisodeDirection.model_validate(data), facts)
    bad = EpisodeDirection.model_validate(data)
    bad.shots[0].start_states[0].posture = 'standing'
    with pytest.raises(ValueError, match='未绑定人物'):
        validate_direction(bad, facts)
    facts['shots'][0]['prompt'] = '空无一人的桌面。'
    with pytest.raises(ValueError, match='未绑定人物'):
        validate_direction(EpisodeDirection.model_validate(data), facts)


@pytest.mark.asyncio
async def test_completed_direction_candidate_can_be_saved_without_paid_retry():
    from uuid import uuid5
    import json
    from models.agent_operation import AgentOperation
    from services.storyboard.recovered_drafts import restore_direction_candidate
    _, chapter, scenes = await setup_episode()
    _, _, facts, version = await episode_input(chapter.id)
    old = await AiTask.create(task_type=11, status=4, request_params={'operation': 'plan_cinematography',
        'novel_id': chapter.novel_id, 'chapter_id': chapter.id, 'team_id': None, 'user_id': None,
        'direction_input': facts, 'direction_version': version, 'direction_skill': 'rules'})
    child = await AiTask.create(id=uuid5(old.id, 'model:structured:EpisodeDirectionBySequence:episode-direction'), task_type=7, status=4)
    data = plan_data()
    payload = {**data, 'shots': {str(s['sequence']): s for s in data['shots']}}
    await AgentOperation.create(task=child, key='model-response:test:1', state='completed', result={'messages': [
        {'parts': [{'part_kind': 'text', 'content': json.dumps(payload)}]}]})
    result = await restore_direction_candidate(old.id)
    assert result['planned'] == 2 and result['paid_requests'] == 0
    assert all(row['plan'] and not row['stale'] for row in (await direction_report(chapter.id))['shots'])
    await scenes[0].refresh_from_db()
    assert scenes[0].prompt == '原稿 1 @Alex'


@pytest.mark.asyncio
async def test_live_activity_projects_phase_and_timestamp_without_reasoning_text():
    from uuid import uuid5
    from models.agent_operation import AgentOperation
    from models.creation_agent import AgentConversation, AgentMessage, AgentEvent
    from services.storyboard.direction_activity import direction_activity
    project, _, _ = await setup_episode()
    task = await AiTask.create(task_type=11, status=2)
    key = 'model:structured:EpisodeDirectionBySequence:episode-direction'
    await AgentOperation.create(task=task, key=key, state='running')
    child = await AiTask.create(id=uuid5(task.id, key), task_type=7, status=2)
    conversation = await AgentConversation.create(novel=project)
    message = await AgentMessage.create(task=child, conversation=conversation, request_id=child.id,
        request_hash='fixture', role='assistant', usage={'calls': [{'status': 'in_progress', 'started_at': '2026-11-27T12:00:00Z'}]})
    await AgentEvent.create(message=message, seq=0, event={'value': {'kind': 'thinking', 'detail_delta': 'private reasoning fixture'}})
    activity = await direction_activity(task)
    assert activity['phase'] == 'model_responding' and activity['last_activity_at']
    assert 'private reasoning' not in str(activity)


@pytest.mark.asyncio
async def test_planning_saves_only_metadata_and_replay_does_not_overwrite_user_text():
    _, chapter, scenes = await setup_episode()
    params, generate = await apply_plan(chapter)
    report = await direction_report(chapter.id)
    assert len(report['shots']) == 2 and not any(s['stale'] for s in report['shots'])
    for i, scene in enumerate(scenes, 1):
        await scene.refresh_from_db()
        assert scene.prompt == f'原稿 {i} @Alex'
        assert len(await scene.assets.all()) == 1
    scenes[0].prompt = '用户新修改'
    await scenes[0].save(update_fields=['prompt'])
    # Whole-episode dependencies, not just the changed shot, become stale.
    assert all(s['stale'] for s in (await direction_report(chapter.id))['shots'])


@pytest.mark.asyncio
async def test_changed_source_during_model_call_refuses_to_save():
    _, chapter, scenes = await setup_episode()
    _, _, facts, version = await episode_input(chapter.id)
    task = await AiTask.create(task_type=8, status=2)
    async def generate(*args, **kwargs):
        scenes[0].prompt = '编辑中新稿'
        await scenes[0].save(update_fields=['prompt'])
        return EpisodeDirection.model_validate(plan_data())
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        with pytest.raises(ValueError, match='旧方案未写入'):
            await run_direction(dict(task_id=str(task.id), novel_id=chapter.novel_id, chapter_id=chapter.id,
                direction_input=facts, direction_version=version, direction_skill='rules'))
    finally:
        current_execution.reset(token)
    await scenes[0].refresh_from_db()
    assert scenes[0].prompt == '编辑中新稿' and not (scenes[0].metadata or {}).get('cinematography')


@pytest.mark.asyncio
async def test_one_image_models_reserve_actual_tail_without_vendor_return_flag(monkeypatch):
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    prior = await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/real.mp4',
        metadata={'last_frame_url': '/media/requested-keyframe-not-actual.png'})
    extract = AsyncMock(return_value='/media/actual-tail.png')
    monkeypatch.setattr('services.video.last_frame.last_frame_service.extract_and_store', extract)
    _, rows, _, _ = await episode_input(chapter.id)
    await rows[1].fetch_related('chapter')
    reference = VideoReferenceMedia(type='image', url='/media/layout.png', mention_url='layout', name='布局图')
    req = VideoGenerateRequest(scene_id=rows[1].id, model_config_id=1)
    from services.video.reference_media import reference_mention_syntax
    prompt, refs, evidence, first = await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=1),
        '原稿 ' + reference_mention_syntax('image', 'layout'), [reference])
    assert req.return_last_frame is False and first is None
    assert len(refs) == 1 and refs[0].url == '/media/actual-tail.png'
    assert '上一镜实际尾帧' in prompt and '不生成字幕' in prompt and 'layout' not in prompt
    assert evidence['previous_video_id'] == prior.id and evidence['omitted_reference_names'] == ['布局图']
    extract.assert_awaited_once()
    await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=1), '原稿', [])
    extract.assert_awaited_once()


@pytest.mark.asyncio
async def test_confirmed_bad_take_is_not_propagated_even_when_automatic_audit_is_off(monkeypatch):
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    bad = await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/bad.mp4',
        metadata={'continuity_rejection': {'reason': '心声被说出口且人物换位'}})
    scenes[0].metadata = {**scenes[0].metadata, 'current_video_id': bad.id}
    await scenes[0].save(update_fields=['metadata'])
    extract = AsyncMock()
    monkeypatch.setattr('services.video.last_frame.last_frame_service.extract_and_store', extract)
    _, rows, _, _ = await episode_input(chapter.id)
    await rows[1].fetch_related('chapter')
    req = VideoGenerateRequest(scene_id=rows[1].id, model_config_id=1)
    with pytest.raises(HTTPException, match='不能继续把错误尾帧传下去'):
        await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=9), '原稿', [])
    extract.assert_not_called()
    await bad.refresh_from_db()
    assert bad.url == '/media/bad.mp4' and bad.status == 3


@pytest.mark.asyncio
async def test_selected_pending_take_never_falls_back_to_old_completed_video():
    _, _, scenes = await setup_episode()
    await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/old.mp4')
    pending = await Video.create(scene=scenes[0], status=2, model_type=1)
    scenes[0].metadata = {'current_video_id': pending.id}
    await scenes[0].save(update_fields=['metadata'])
    assert await selected_video(scenes[0]) is None


@pytest.mark.asyncio
async def test_missing_predecessor_or_stale_plan_blocks_before_provider_request():
    _, chapter, _ = await setup_episode()
    await apply_plan(chapter)
    _, rows, _, _ = await episode_input(chapter.id)
    await rows[1].fetch_related('chapter')
    req = VideoGenerateRequest(scene_id=rows[1].id, model_config_id=1)
    with pytest.raises(HTTPException, match='先完成上一镜'):
        await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=1), '原稿', [])
    rows[0].duration = 7
    await rows[0].save(update_fields=['duration'])
    with pytest.raises(HTTPException, match='先完成上一镜'):
        await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=1), '原稿', [])
    rows[0].prompt += '\n人物从桌边走到门口。'
    await rows[0].save(update_fields=['prompt'])
    with pytest.raises(HTTPException, match='需要更新'):
        await generation_direction(rows[1], req, SimpleNamespace(max_reference_images=1), '原稿', [])


@pytest.mark.asyncio
async def test_all_switches_off_preserves_original_generation():
    project, chapter, scenes = await setup_episode()
    project.cinematography_settings = DirectionSettings().model_dump()
    await project.save(update_fields=['cinematography_settings'])
    await scenes[1].fetch_related('chapter')
    req = VideoGenerateRequest(scene_id=scenes[1].id, model_config_id=1)
    assert await generation_direction(scenes[1], req, SimpleNamespace(), '原稿', []) == ('原稿', [], None, None)


@pytest.mark.asyncio
async def test_episode_first_shot_never_loads_a_previous_episode_tail(monkeypatch):
    _, chapter, _ = await setup_episode()
    await apply_plan(chapter)
    _, rows, _, _ = await episode_input(chapter.id)
    await rows[0].fetch_related('chapter')
    previous = AsyncMock(side_effect=AssertionError('First shot has no predecessor'))
    monkeypatch.setattr('services.storyboard.cinematography.selected_video', previous)
    req = VideoGenerateRequest(scene_id=rows[0].id, model_config_id=1)
    _, refs, evidence, first = await generation_direction(rows[0], req, SimpleNamespace(max_reference_images=9), '原稿', [])
    assert refs == [] and first is None and 'previous_video_id' not in evidence
    previous.assert_not_awaited()


@pytest.mark.asyncio
async def test_plan_admission_freezes_rules_and_deduplicates_pending_tasks():
    _, chapter, _ = await setup_episode()
    task = await submit_direction_task(chapter.id, 'plan', AuthContext())
    again = await submit_direction_task(chapter.id, 'plan', AuthContext())
    assert task.id == again.id
    assert '坐到站' in task.request_params['direction_skill']
    from schemas.ai_task import AiTaskOut
    public = AiTaskOut.model_validate(task).model_dump()['request_params']
    assert 'direction_skill' not in public and 'direction_input' not in public


@pytest.mark.asyncio
async def test_direction_runs_through_registered_production_handler_and_public_api(client, monkeypatch):
    from services.ai_task_executor import ai_task_executor
    _, chapter, scenes = await setup_episode()
    generate = AsyncMock(return_value=EpisodeDirection.model_validate(plan_data()))
    monkeypatch.setattr(SkillExecution, 'generate', generate)
    path = f'/api/scene/chapter/{chapter.id}/cinematography'
    response = (await client.post(path + '/plan', headers={'X-Creation-Request-Id': 'b0b5fb82-43ca-4ed5-8fde-920aeae8d18c'})).json()
    assert response['code'] == 0, response
    task = await AiTask.get(id=response['data']['id'])
    assert task.task_type == 11
    duplicate = (await client.post(path + '/plan', headers={'X-Creation-Request-Id': 'b0b5fb82-43ca-4ed5-8fde-920aeae8d18c'})).json()
    assert duplicate['data']['id'] == str(task.id)
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3, task.error_message
    report = (await client.get(path)).json()['data']
    assert report['task']['id'] == str(task.id) and report['shots'][0]['plan']['camera_move'] == 'tracking'
    await scenes[0].refresh_from_db()
    assert scenes[0].prompt == '原稿 1 @Alex'


@pytest.mark.asyncio
async def test_state_batch_waits_for_actual_audit_and_stops_on_unknown_without_new_generation(monkeypatch):
    from services.video.batches import submit_batch, VideoBatchHandler
    from schemas.video import VideoBatchGenerateRequest
    from services.creation_agent.waiting import WaitingForDependencies
    _, chapter, scenes = await setup_episode(auto_audit=True)
    request = VideoBatchGenerateRequest(requests=[VideoGenerateRequest(scene_id=s.id, model_config_id=1) for s in scenes])
    task = await submit_batch(request)
    await AiTask.filter(id=task.id).update(status=2)
    child = await AiTask.create(task_type=4, status=2)
    first = await Video.create(scene=scenes[0], model_type=1, status=2, metadata={'agent_run_id': str(child.id)})
    submit = AsyncMock(return_value=first)
    monkeypatch.setattr('services.creation_agent.video_jobs.submit_video', submit)
    audit_task = await AiTask.create(task_type=11, status=2)
    monkeypatch.setattr('services.storyboard.continuity_audit.queue_auto_audit', AsyncMock(return_value=audit_task))
    token = current_execution.set(SimpleNamespace(before_request=AsyncMock()))
    params = {**task.request_params, 'task_id': str(task.id)}
    try:
        with pytest.raises(WaitingForDependencies):
            await VideoBatchHandler().execute(params)
        first.status, first.url = 3, '/media/first.mp4'
        await first.save(update_fields=['status', 'url'])
        with pytest.raises(WaitingForDependencies):
            await VideoBatchHandler().execute(params)
        audit_task.status = 3
        first.metadata = {**first.metadata, 'continuity_audit': {'status': 'unknown'}}
        await first.save(update_fields=['metadata'])
        with pytest.raises(ValueError, match='无法确认'):
            await VideoBatchHandler().execute(params)
        submit.assert_awaited_once()
    finally:
        current_execution.reset(token)


def test_visual_unknown_is_not_reported_as_pass():
    base = dict(confidence=.95, start_states=[state()], end_states=[state()], camera_observation='横移有视差',
        boundary_observation='端杯动作持续', uncertain=[], issues=[])
    assert audit_status(VisualAudit.model_validate(base)) == 'pass'
    assert audit_status(VisualAudit.model_validate({**base, 'confidence': .4})) == 'unknown'
    assert audit_status(VisualAudit.model_validate({**base, 'uncertain': ['手部遮挡']})) == 'unknown'
    assert audit_status(VisualAudit.model_validate({**base, 'start_states': [state('unknown')]})) == 'unknown'


@pytest.mark.asyncio
async def test_actual_frame_sampling_and_freeze_detection(tmp_path, monkeypatch):
    from config import settings
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    source = tmp_path / 'static.mp4'
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', 'color=blue:s=160x90:r=12:d=1.5',
        '-c:v', 'libx264', str(source)], check=True, capture_output=True)
    evidence = tmp_path / 'evidence'
    evidence.mkdir()
    contact, duration, freezes, error = await sample_evidence({'video_url': '/media/static.mp4',
        'previous_video_url': '/media/static.mp4'}, evidence)
    assert duration > 1 and freezes and not error
    assert cv2.imread(str(contact)).shape[:2] == (600, 1440)


@pytest.mark.asyncio
@pytest.mark.parametrize(('observed', 'expected'), [('sitting', 'pass'), ('standing', 'issues'), ('unknown', 'unknown')])
async def test_audit_uses_binary_actual_images_and_leaves_video_untouched(tmp_path, monkeypatch, observed, expected):
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    video = await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/existing.mp4')
    _, rows, _, _ = await episode_input(chapter.id)
    targets = await audit_targets(rows)
    image = tmp_path / 'contact.jpg'
    cv2.imwrite(str(image), np.zeros((64, 64, 3), dtype=np.uint8))
    monkeypatch.setattr('services.storyboard.continuity_audit.sample_evidence', AsyncMock(return_value=(image, 6, [], None)))
    monkeypatch.setattr('services.storyboard.continuity_audit.store_contact', AsyncMock(return_value='/media/contact.jpg'))
    from pydantic_ai import BinaryContent
    monkeypatch.setattr('services.storyboard.continuity_audit.vision_input',
        AsyncMock(return_value=BinaryContent(data=image.read_bytes(), media_type='image/jpeg')))
    result = VisualAudit(confidence=.9, start_states=[state()], end_states=[state(observed)], camera_observation='实际横移',
        boundary_observation='第一镜', uncertain=[], issues=[])
    generate = AsyncMock(return_value=result)
    token = current_execution.set(SimpleNamespace(generate=generate, before_request=AsyncMock()))
    task = await AiTask.create(task_type=8, status=2)
    try:
        data = await run_audit(dict(task_id=str(task.id), chapter_id=chapter.id, novel_id=chapter.novel_id,
            audit_targets=targets, direction_skill='rules'))
    finally:
        current_execution.reset(token)
    assert data['completed'] == 1 and not data['errors']
    assert generate.call_args.kwargs['media'][0].media_type == 'image/jpeg'
    await video.refresh_from_db()
    assert video.url == '/media/existing.mp4' and video.metadata['continuity_audit']['status'] == expected
    await scenes[0].refresh_from_db()
    assert scenes[0].prompt == '原稿 1 @Alex'


@pytest.mark.asyncio
async def test_automatic_audit_only_applies_to_opted_in_new_takes(monkeypatch):
    from services.storyboard.continuity_audit import queue_auto_audit
    _, _, scenes = await setup_episode(auto_audit=True)
    old = await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/old.mp4')
    assert await queue_auto_audit(old) is None
    task = await AiTask.create(task_type=8, status=6)
    submit = AsyncMock(return_value=task)
    monkeypatch.setattr('services.storyboard.cinematography.submit_direction_task', submit)
    new = await Video.create(scene=scenes[1], status=3, model_type=1, url='/media/new.mp4',
        metadata={'cinematography': {'settings': {'auto_audit': True}}})
    assert (await queue_auto_audit(new)).id == task.id
    assert (await queue_auto_audit(new)).id == task.id
    submit.assert_awaited_once()
