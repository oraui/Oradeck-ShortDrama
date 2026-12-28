import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from auth.deps import AuthContext
from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from models.scene import Scene
from schemas.cinematography import EpisodeDirection
from services.creation_agent.skill_execution import current_execution
from services.creation_agent.plan_sources import fingerprint
from services.storyboard.cinematography import episode_input, direction_report, submit_direction_task, generate_direction, validate_direction
from services.storyboard.direction_sources import migrate_reusable_plans
from test.test_services.test_cinematography import setup_episode, apply_plan, plan_data


def saved_version(generic, prompt):
    return {'prompt':prompt, 'input':json.dumps({'generic_prompt':generic})}


@pytest.mark.parametrize('language', ['zh', 'en'])
async def test_silent_storyboard_has_closed_mouth_performance(language):
    from services.storyboard.sheets import planned_sheet
    _, _, scenes = await setup_episode()
    scene = scenes[0]
    scene.prompt = '车内无对白，仅车轮声。'
    scene.prompt_params = {'dialogue': [], 'narration': [], 'sound_design': scene.prompt,
        'visual_prose': '两人坐在各自的长座上。', 'actions': ['0s-6s: 两人保持坐姿，安静观察车厢。']}
    await scene.fetch_related('chapter__novel')
    sheet = await planned_sheet(scene, language)
    assert ('嘴唇自然闭合' if language == 'zh' else 'lips naturally closed') in sheet['image_prompt']


async def test_confirmed_sheet_after_skill_optimization_preserves_plan_and_successor():
    from prompts.storyboard_sheet_binding import bind_blocking, sheet_binding_rules
    from services.storyboard.sheet_history import SHEET_ID, preview_sheet_metadata
    from services.storyboard.sheets import planned_sheet
    from services.video.reference_media import reference_mention_syntax
    _, chapter, scenes = await setup_episode()
    scene = scenes[0]
    scene.prompt_params = {'actions': ['Alex holds the cup'], 'visual_prose': 'Alex at the table'}
    generic = scene.prompt
    optimized = 'subject_definitions:\n@Alex\nsummary:\nAlex holds the cup.'
    scene.prompt = optimized
    scene.metadata = {'video_prompt_versions': {'minimax_h3': saved_version(generic, optimized)}}
    await scene.save()
    await apply_plan(chapter)
    await scene.refresh_from_db()
    await scene.fetch_related('chapter__novel')
    first = await planned_sheet(scene, 'zh')
    assert '三行三列九格' in first['image_prompt']
    assert plan_data()['shots'][0]['camera_path'] in first['image_prompt']
    assert plan_data()['shots'][0]['boundary_action'] in first['image_prompt']
    sheet = {'image_url': '/media/board.png'}
    scene.metadata = preview_sheet_metadata(scene.metadata, sheet)
    await scene.save(update_fields=['metadata'])
    assert not any(row['stale'] for row in (await direction_report(chapter.id))['shots'])
    marker = reference_mention_syntax('image', SHEET_ID)
    scene.prompt = bind_blocking(optimized, sheet_binding_rules(sheet, 'zh')['minimax_h3'], marker)
    scene.metadata['storyboard_sheet_excluded'] = False
    await scene.save(update_fields=['prompt', 'metadata'])
    report = await direction_report(chapter.id)
    assert all(not row['stale'] and not row['video_id'] and not row['audit'] for row in report['shots'])
    scene.prompt = scene.prompt.replace(marker, marker + ' 摄影机改为俯拍。')
    await scene.save(update_fields=['prompt'])
    assert all(row['stale'] for row in (await direction_report(chapter.id))['shots'])
    assert plan_data()['shots'][0]['camera_path'] not in (await planned_sheet(scene, 'zh'))['image_prompt']


async def test_plan_created_with_bound_sheet_is_rebased_from_recorded_inputs():
    from prompts.storyboard_sheet_binding import sheet_binding_rules
    from services.storyboard.direction_sources import plan_source
    from services.storyboard.sheet_history import SHEET_ID
    from services.video.reference_media import reference_mention_syntax
    _, chapter, _ = await setup_episode()
    await apply_plan(chapter)
    _, scenes, facts, _ = await episode_input(chapter.id)
    marker = reference_mention_syntax('image', SHEET_ID)
    facts['shots'][0]['prompt'] += '\n' + sheet_binding_rules({}, 'zh')['general']['line'].replace('{image}', marker)
    owner = await AiTask.create(task_type=11, status=3, request_params={'chapter_id': chapter.id,
        'direction_version': 'bound-version', 'direction_input': facts})
    for i, scene in enumerate(scenes):
        scene.metadata['cinematography'].update(**plan_source(facts['shots'][i], facts, facts['shots'][i-1] if i else None),
            version='bound-version', task_id=str(owner.id))
        await scene.save(update_fields=['metadata'])
    assert await migrate_reusable_plans(chapter.id) == 2
    assert not any(row['stale'] for row in (await direction_report(chapter.id))['shots'])
    assert await migrate_reusable_plans(chapter.id) == 0


async def test_model_switch_duration_audio_variant_and_resolution_reuse_without_new_task(monkeypatch):
    project, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, _, original = await episode_input(chapter.id)
    owner = rows[0].metadata['cinematography']['task_id']
    await AiTask.filter(id=owner).update(status=3)
    for row in rows:
        generic = row.prompt
        row.prompt = 'subject_definitions: @Alex wears black\nsummary: fully rewritten model syntax'
        row.duration = 14
        row.metadata = {**row.metadata, 'video_prompt_model':'minimax_h3', 'generic_video_prompt':generic,
            'video_prompt_versions':{'minimax_h3':saved_version(generic,row.prompt)},
            'video_resolution':'1080p','video_aspect_ratio':'9:16','asset_variant_ids':{'1':12}}
        await row.save(update_fields=['prompt','duration','metadata'])
    project.cinematography_settings.update(auto_audit=True, camera_motion=False)
    await project.save(update_fields=['cinematography_settings'])
    assert (await episode_input(chapter.id))[3] == original
    assert all(not row['stale'] for row in (await direction_report(chapter.id))['shots'])
    create = AsyncMock()
    monkeypatch.setattr('services.ai_task_executor.ai_task_executor.submit',create)
    task = await submit_direction_task(chapter.id,'plan',AuthContext())
    assert str(task.id)==owner
    create.assert_not_awaited()


async def test_real_visual_edit_is_not_hidden_by_generic_metadata_and_only_marks_local_dependency():
    _, chapter, scenes = await setup_episode()
    third = await Scene.create(chapter=chapter, sequence=3,prompt='third unrelated shot',duration=6)
    # Three-shot ledger with a location change at shot 3.
    from services.storyboard.cinematography import run_direction
    data=plan_data()
    data['shots'].append({**deepcopy(data['shots'][1]),'sequence':3,'transition':'location_change','continuity_group':'other'})
    _, _, facts, version=await episode_input(chapter.id)
    task=await AiTask.create(task_type=11,status=2)
    token=current_execution.set(SimpleNamespace(generate=AsyncMock(return_value=EpisodeDirection.model_validate(data))))
    try:
        await run_direction({'task_id':str(task.id),'chapter_id':chapter.id,'novel_id':chapter.novel_id,
            'direction_input':facts,'direction_version':version,'direction_skill':'rules'})
    finally:current_execution.reset(token)
    await scenes[0].refresh_from_db()
    old=scenes[0].prompt
    scenes[0].metadata.update(generic_video_prompt=old,video_prompt_versions={'grok':saved_version(old,old)})
    scenes[0].prompt+='\n人物起身走到门口。'
    await scenes[0].save(update_fields=['prompt','metadata'])
    report=await direction_report(chapter.id)
    assert [row['stale'] for row in report['shots']]==[True,True,False]
    await third.refresh_from_db()
    assert third.prompt=='third unrelated shot'


@pytest.mark.parametrize('real_edit',[False,True])
async def test_legacy_model_plan_migrates_using_verified_draft_receipts_only(real_edit):
    _,chapter,scenes=await setup_episode()
    await apply_plan(chapter)
    _,rows,facts,_=await episode_input(chapter.id)
    old='old-model-dependent-hash'
    owner=await AiTask.create(task_type=11,status=3,request_params={'operation':'plan_cinematography',
        'chapter_id':chapter.id,'direction_input':facts,'direction_version':old})
    for row in rows:
        generic=row.prompt
        row.metadata['cinematography'].update(version=old,version_schema=2,task_id=str(owner.id))
        row.prompt='alternate model output @Alex'
        row.duration=15
        row.metadata['video_prompt_versions']={'minimax_h3':saved_version(generic,row.prompt)}
        row.metadata['generic_video_prompt']=generic
        if real_edit and row.id==scenes[0].id:row.prompt+=' now standing'
        await row.save(update_fields=['prompt','duration','metadata'])
    count=await migrate_reusable_plans(chapter.id)
    assert count==(0 if real_edit else 2)
    report=await direction_report(chapter.id)
    assert all(row['stale']==real_edit for row in report['shots'])
    if not real_edit:
        assert await migrate_reusable_plans(chapter.id)==0
        await scenes[0].refresh_from_db()
        assert scenes[0].metadata['cinematography']['version_schema']==3


async def test_business_validation_is_local_and_preserves_concrete_reason_without_model_retry():
    _,chapter,_=await setup_episode()
    _,_,facts,_=await episode_input(chapter.id)
    bad=EpisodeDirection.model_validate(plan_data())
    bad.shots[1].start_states[0].posture='standing'
    generate=AsyncMock(return_value=bad)
    token=current_execution.set(SimpleNamespace(generate=generate))
    try:
        with pytest.raises(ValueError,match='第 2 镜 Alex 的 posture') as error:
            await generate_direction(facts)
    finally:current_execution.reset(token)
    assert '完整候选已保留' in str(error.value) and 'maximum retries' not in str(error.value)
    generate.assert_awaited_once()
    assert 'output_validator' not in generate.call_args.kwargs
    assert generate.call_args.kwargs['output_retries']==0


async def test_script_hand_description_can_be_paraphrased_but_cannot_invent_full_person():
    _,chapter,_=await setup_episode()
    _,_,facts,_=await episode_input(chapter.id)
    facts['shots'][0]['description']='一只手执笔将名字逐一涂去。'
    facts['shots'][0]['prompt']='A hand holding a brush paints over names.'
    data=plan_data()
    for shot in data['shots']:
        for state in shot['start_states']+shot['end_states']:
            state.update(name='握墨笔的手（身份不明）',posture='unknown')
    validate_direction(EpisodeDirection.model_validate(data),facts)
    data['shots'][0]['start_states'][0]['posture']='standing'
    with pytest.raises(ValueError,match='未绑定人物'):
        validate_direction(EpisodeDirection.model_validate(data),facts)


def test_only_confirmed_current_sheet_owns_camera_and_keeps_actor_state():
    from prompts.storyboard_sheet_binding import remove_sheet_binding, sheet_binding_rules
    from services.storyboard.sheet_history import SHEET_ID, confirmed_sheet_url
    from services.storyboard.cinematography import direction_instruction
    from services.video.reference_media import reference_mention_syntax
    marker = reference_mention_syntax('image', SHEET_ID)
    ref = {'type': 'image', 'mention_url': SHEET_ID, 'url': '/media/a.png'}
    meta = {'storyboard_sheet': {'image_url': ref['url']}, 'video_reference_media': [ref]}
    assert confirmed_sheet_url(meta) == ref['url']
    assert not confirmed_sheet_url({**meta, 'storyboard_sheet_excluded': True})
    assert not confirmed_sheet_url({**meta, 'storyboard_sheet': {'image_url': '/media/b.png'}})
    plan = plan_data()['shots'][0]
    text = direction_instruction(plan, {'camera_motion':True, 'state_continuity':True}, confirmed_camera=True)
    assert '首态' in text and plan['boundary_action'] in text and '路径=' not in text
    rule = sheet_binding_rules({}, 'zh')['general']
    assert '已确认故事板决定' in rule['line']
    old = rule['legacy_lines'][0].replace('{image}', marker)
    assert remove_sheet_binding('台词原文。'+old, {}, marker) == '台词原文。'


async def confirm_board(scene):
    from schemas.video import VideoReferenceMedia
    from services.storyboard.sheet_history import SHEET_ID
    reference = VideoReferenceMedia(type='image', mention_url=SHEET_ID, url='/media/confirmed-board.png')
    scene.metadata = {**(scene.metadata or {}), 'storyboard_sheet': {'image_url': reference.url},
        'storyboard_sheet_excluded': False, 'video_reference_media': [reference.model_dump()]}
    await scene.save(update_fields=['metadata'])
    await scene.fetch_related('chapter')
    return reference


async def test_confirmed_board_generates_without_plan_and_reports_camera_source():
    from schemas.video import VideoGenerateRequest
    from services.storyboard.cinematography import generation_direction
    from services.storyboard.direction_sources import storyboard_direction_version
    _, chapter, scenes = await setup_episode()
    scene = scenes[0]
    reference = await confirm_board(scene)
    prompt, refs, evidence, first = await generation_direction(scene,
        VideoGenerateRequest(scene_id=scene.id, model_config_id=1), SimpleNamespace(max_reference_images=4),
        'Alex says the original line.', [reference], confirmed_camera=True)
    assert prompt.startswith('Alex says the original line.')
    assert '已确认故事板决定' in prompt and '发言人、原句、声源' in prompt
    assert refs == [reference] and first is None
    assert evidence['plan'] is None and evidence['basis'] == 'storyboard'
    assert evidence['version'] == storyboard_direction_version(scene)
    report = await direction_report(chapter.id)
    assert report['shots'][0]['storyboard_confirmed'] is True
    assert report['shots'][1]['storyboard_confirmed'] is False


async def test_board_without_plan_requires_then_uses_actual_predecessor_tail():
    from fastapi import HTTPException
    from models.video import Video
    from schemas.video import VideoGenerateRequest
    from services.storyboard.cinematography import generation_direction
    _, _, scenes = await setup_episode()
    scene = scenes[1]
    reference = await confirm_board(scene)
    req = VideoGenerateRequest(scene_id=scene.id, model_config_id=1)
    caps = SimpleNamespace(max_reference_images=2)
    with pytest.raises(HTTPException, match='请先完成上一镜'):
        await generation_direction(scene, req, caps, '原文台词', [reference], confirmed_camera=True)
    prior = await Video.create(scene=scenes[0], status=3, model_type=1, url='/media/prior.mp4',
        metadata={'last_frame_url': '/media/actual-tail.png', 'last_frame_source': 'provider'})
    prompt, refs, evidence, _ = await generation_direction(scene, req, caps, '原文台词', [reference], confirmed_camera=True)
    assert [ref.url for ref in refs] == ['/media/actual-tail.png', reference.url]
    assert evidence['previous_video_id'] == prior.id and '上一镜实际尾帧' in prompt
    with pytest.raises(HTTPException, match='可同时接收两张参考图'):
        await generation_direction(scene, req, SimpleNamespace(max_reference_images=1), '原文台词', [reference], confirmed_camera=True)


@pytest.mark.parametrize('confirmed', [False, True])
async def test_preview_board_cannot_bypass_missing_direction_plan(confirmed):
    from fastapi import HTTPException
    from schemas.video import VideoGenerateRequest
    from services.storyboard.cinematography import generation_direction
    _, _, scenes = await setup_episode()
    scene = scenes[0]
    reference = await confirm_board(scene)
    scene.metadata['storyboard_sheet_excluded'] = True
    await scene.save(update_fields=['metadata'])
    with pytest.raises(HTTPException, match='请先在当前分镜'):
        await generation_direction(scene, VideoGenerateRequest(scene_id=scene.id, model_config_id=1),
            SimpleNamespace(max_reference_images=4), '原稿', [reference], confirmed_camera=confirmed)


async def test_stale_plan_does_not_override_confirmed_board():
    from schemas.video import VideoGenerateRequest
    from services.storyboard.cinematography import generation_direction
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    scene = scenes[0]
    await scene.refresh_from_db()
    scene.prompt = 'Alex waits at the door and says his original line.'
    await scene.save(update_fields=['prompt'])
    reference = await confirm_board(scene)
    prompt, _, evidence, _ = await generation_direction(scene,
        VideoGenerateRequest(scene_id=scene.id, model_config_id=1), SimpleNamespace(max_reference_images=4),
        scene.prompt, [reference], confirmed_camera=True)
    assert evidence['plan'] is None and evidence['camera_source'] == 'confirmed_storyboard'
    assert plan_data()['shots'][0]['camera_path'] not in prompt
    assert plan_data()['shots'][0]['boundary_action'] not in prompt


async def test_valid_plan_with_board_preserves_actor_ledger_and_uses_board_camera():
    from schemas.video import VideoGenerateRequest
    from services.storyboard.cinematography import generation_direction
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    scene = scenes[0]
    await scene.refresh_from_db()
    reference = await confirm_board(scene)
    prompt, _, evidence, _ = await generation_direction(scene,
        VideoGenerateRequest(scene_id=scene.id, model_config_id=1), SimpleNamespace(max_reference_images=4),
        '台词原文', [reference], confirmed_camera=True)
    assert evidence['plan'] and '首态' in prompt
    assert plan_data()['shots'][0]['camera_path'] not in prompt
    assert plan_data()['shots'][0]['boundary_action'] in prompt


async def test_storyboard_audit_version_tracks_board_and_script_without_a_plan():
    from models.video import Video
    from services.storyboard.continuity_audit import audit_targets
    from services.storyboard.direction_sources import storyboard_direction_version
    _, chapter, scenes = await setup_episode()
    scene = scenes[0]
    await confirm_board(scene)
    version = storyboard_direction_version(scene)
    video = await Video.create(scene=scene, status=3, model_type=1, url='/media/board-take.mp4',
        metadata={'cinematography': {'basis': 'storyboard', 'version': version, 'camera_source': 'confirmed_storyboard'},
            'continuity_audit': {'status': 'pass', 'plan_version': version, 'video_url': '/media/board-take.mp4',
                'previous_video_id': None, 'previous_video_url': None}})
    assert (await audit_targets(scenes))[0]['plan_version'] == version
    assert (await direction_report(chapter.id))['shots'][0]['audit']['status'] == 'pass'
    scene.prompt += ' Alex turns.'
    await scene.save(update_fields=['prompt'])
    assert (await direction_report(chapter.id))['shots'][0]['audit']['status'] == 'stale'
    assert (await audit_targets(scenes))[0]['plan_version'] != version


@pytest.mark.parametrize('edit_during_audit', [False, True])
async def test_board_only_audit_saves_only_for_unchanged_storyboard_source(tmp_path, monkeypatch, edit_during_audit):
    from models.video import Video
    from schemas.cinematography import VisualAudit
    from services.storyboard.continuity_audit import audit_targets, check_target
    from services.storyboard.direction_sources import storyboard_direction_version
    _, chapter, scenes = await setup_episode()
    scene = scenes[0]
    await confirm_board(scene)
    version = storyboard_direction_version(scene)
    video = await Video.create(scene=scene, status=3, model_type=1, url='/media/board-only.mp4', metadata={
        'cinematography': {'basis': 'storyboard', 'version': version, 'camera_source': 'confirmed_storyboard'}})
    target = (await audit_targets(scenes))[0]
    contact = tmp_path / 'contact.jpg'
    monkeypatch.setattr('services.storyboard.continuity_audit.sample_evidence', AsyncMock(return_value=(contact, 6, [], None)))
    monkeypatch.setattr('services.storyboard.continuity_audit.add_design_evidence', AsyncMock(return_value=(contact, [])))
    monkeypatch.setattr('services.storyboard.continuity_audit.vision_input', AsyncMock(return_value='test image'))
    monkeypatch.setattr('services.storyboard.continuity_audit.store_contact', AsyncMock(return_value='/media/contact.jpg'))
    async def generate(*args, **kwargs):
        assert args[1]['planned_not_observed'] is None
        if edit_during_audit:
            scene.prompt += ' Alex stands.'
            await scene.save(update_fields=['prompt'])
        return VisualAudit(confidence=.9, start_states=[], end_states=[], camera_observation='按故事板移动',
            boundary_observation='首镜', uncertain=[], issues=[])
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        params = {'novel_id': chapter.novel_id, 'task_id': 'test-board-audit', 'direction_skill': 'test rules'}
        if edit_during_audit:
            with pytest.raises(ValueError, match='旧检查未应用'):
                await check_target(params, target)
        else:
            assert (await check_target(params, target))['status'] == 'pass'
    finally:
        current_execution.reset(token)
    await video.refresh_from_db()
    assert bool(video.metadata.get('continuity_audit')) is not edit_during_audit
