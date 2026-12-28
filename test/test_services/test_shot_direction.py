from copy import deepcopy
from types import SimpleNamespace
from typing import get_args
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from models.ai_task import AiTask
from models.scene import Scene
from schemas.cinematography import DirectionSettings, EpisodeDirection, ShotDirection, ShotDirectionUpdate, TechniqueId
from services.creation_agent.skill_execution import current_execution
from services.storyboard.camera_techniques import effective_settings, technique_catalog
from services.storyboard.cinematography import direction_report, episode_input, generation_direction, run_direction
from services.storyboard.shot_direction import edit_version, save_shot_direction, shot_context, single_facts
from test.test_services.test_cinematography import setup_episode, apply_plan, plan_data


def test_fixed_dialogue_does_not_instruct_cuts_or_switch_camera_to_speaker():
    from services.storyboard.cinematography import direction_instruction
    plan = plan_data()['shots'][0]
    plan.update(camera_move='static', techniques=['rack_focus', 'expression_closeup'],
        camera_path='固定双人构图，焦点从甲平滑移至乙。', boundary_action='本镜结束后切到下一场。')
    text = direction_instruction(plan, {'camera_motion': True, 'state_continuity': True})
    assert 'One continuous locked-off shot' in text
    assert '不改变画面或人物位置' in text
    assert '机位路径须在开口前落到发言人' not in text
    assert '切回时保持' not in text
    assert '不切镜补特写' in text


def test_explicit_internal_cut_is_not_treated_as_fixed_take():
    from services.storyboard.cinematography import direction_instruction
    plan = plan_data()['shots'][0]
    plan.update(camera_move='static', techniques=[], camera_path='先固定双人景，随后切到甲的特写。')
    text = direction_instruction(plan, {'camera_motion': True, 'state_continuity': True})
    assert 'One continuous locked-off shot' not in text


@pytest.mark.parametrize('camera_source', ['plan', 'storyboard', 'disabled'])
def test_steadicam_submission_contract_keeps_shot_boundary_outside_continuous_take(camera_source):
    from services.storyboard.cinematography import direction_instruction
    plan = plan_data()['shots'][0]
    plan.update(techniques=['steadicam', 'birds_eye'], transition='cutaway',
        camera_path='0-3s同速侧跟，3-7s连续升高至俯拍，保持同一车马和道路地标。')
    text = direction_instruction(plan, {'camera_motion': camera_source != 'disabled', 'state_continuity': True},
        confirmed_camera=camera_source == 'storyboard')
    if camera_source == 'plan':
        assert 'One uninterrupted continuous take for the entire clip' in text
        assert '不在本次视频末尾提前生成下一镜' in text
        assert plan['camera_path'] in text
        assert '按本镜规划执行长镜头或分切' not in text
    else:
        assert 'One uninterrupted continuous take' not in text


async def test_steadicam_plan_reaches_generation_without_storyboard():
    from schemas.video import VideoGenerateRequest
    from services.video.capabilities import capabilities_for
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, facts, _, index = await shot_context(scenes[0].id)
    plan = ShotDirection.model_validate(rows[index].metadata['cinematography']['plan'])
    plan.techniques = ['steadicam', 'birds_eye']
    plan.camera_path = '0-3s从Alex侧后跟拍，3-6s连续升高至高位俯拍，Alex与桌边地标持续可追踪。'
    await save_shot_direction(rows[index].id, ShotDirectionUpdate(preferences={}, plan=plan,
        source_version=edit_version(rows[index], facts, index)))
    scene = await Scene.get(id=scenes[0].id).prefetch_related('chapter')
    text, references, evidence, _ = await generation_direction(scene,
        VideoGenerateRequest(scene_id=scene.id, model_config_id=1), capabilities_for('minimax_h3'), scene.prompt, [])
    assert not references
    assert 'One uninterrupted continuous take for the entire clip' in text
    assert plan.camera_path in text
    assert evidence['plan']['techniques'] == ['steadicam', 'birds_eye']


@pytest.mark.parametrize('text_api', ['chat_completions', 'responses'])
@pytest.mark.parametrize('single_shot', [False, True])
async def test_direction_request_requires_every_strict_schema_property(monkeypatch, text_api, single_shot):
    from auth.deps import AuthContext
    from models.config import AiModelConfig
    from services.ai_task_executor import ai_task_executor
    from services.storyboard.cinematography import submit_direction_task
    from services.storyboard.shot_direction import submit_shot_direction
    from test.test_services.test_strict_text_tasks import mock_model

    _, chapter, scenes = await setup_episode()
    model = await AiModelConfig.get(name='assistant')
    model.text_api = text_api
    await model.save()
    data = plan_data()
    shots = data['shots'][:1] if single_shot else data['shots']
    drafts = {}
    for index, shot in enumerate(shots):
        draft = {key: value for key, value in shot.items() if key not in {'camera_start', 'start_states'}}
        draft.update(techniques=['over_shoulder'],
            independent_camera_start=shot['camera_start'] if index == 0 else None,
            independent_start_states=shot['start_states'] if index == 0 else None)
        drafts[str(shot['sequence'])] = draft
    requests = mock_model(monkeypatch, {'movement_arc': data['movement_arc'], 'shots': drafts})
    task = (await submit_shot_direction(scenes[0].id, AuthContext()) if single_shot
        else await submit_direction_task(chapter.id, 'plan', AuthContext()))
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3, task.error_message
    assert len(requests) == 1
    output = (requests[0]['text']['format'] if text_api == 'responses'
        else requests[0]['response_format']['json_schema'])
    assert output['strict'] is True
    schema = output['schema']

    def check_objects(value):
        if isinstance(value, dict):
            if value.get('type') == 'object':
                assert value.get('additionalProperties') is False
                assert set(value.get('required', [])) == set(value.get('properties', {}))
            for child in value.values():
                check_objects(child)
        elif isinstance(value, list):
            for child in value:
                check_objects(child)

    check_objects(schema)
    assert 'techniques' in schema['$defs']['ShotDirectionDraft']['required']
    assert ShotDirection.model_validate(plan_data()['shots'][0]).techniques == []
    report = await direction_report(chapter.id)
    assert report['shots'][0]['plan']['techniques'] == ['over_shoulder']
    assert bool(report['shots'][1]['plan']) is not single_shot


def test_camera_catalog_covers_all_18_and_snapshot_skill_reads_it():
    from prompts.skill_pack import snapshot_skills, use_skill_snapshot
    from services.storyboard.cinematography import direction_skill
    items = technique_catalog()
    assert len(items) == 18 and {item['id'] for item in items} == set(get_args(TechniqueId))
    with use_skill_snapshot(snapshot_skills()):
        assert all(item['name'] in direction_skill() for item in items)
    scene = SimpleNamespace(metadata={'direction_preferences': {'techniques': ['over_shoulder']}})
    assert effective_settings(scene, DirectionSettings().model_dump())['camera_motion'] is True
    scene.metadata['direction_preferences']['camera_motion'] = False
    assert effective_settings(scene, DirectionSettings().model_dump())['camera_motion'] is False


async def test_manual_shot_without_episode_plan_drives_video_and_board(monkeypatch):
    project, chapter, scenes = await setup_episode()
    project.cinematography_settings = DirectionSettings().model_dump()
    await project.save()
    scenes[0].prompt_params = {'actions': ['Alex holds a cup'], 'visual_prose': 'Alex at the table'}
    await scenes[0].save()
    chapter, rows, facts, version, index = await shot_context(scenes[0].id)
    plan = plan_data()['shots'][0]
    plan['techniques'] = ['over_shoulder', 'rack_focus']
    body = ShotDirectionUpdate(preferences={'camera_motion': True, 'techniques': plan['techniques']},
        source_version=edit_version(rows[index], facts, index), plan=plan)
    await save_shot_direction(rows[0].id, body)
    report = await direction_report(chapter.id)
    assert report['shots'][0]['plan']['techniques'] == plan['techniques']
    assert report['shots'][0]['settings']['camera_motion'] and not report['shots'][0]['stale']
    assert report['shots'][1]['plan'] is None
    scene = await Scene.get(id=rows[0].id).prefetch_related('chapter__novel')
    from schemas.video import VideoGenerateRequest
    result, _, evidence, _ = await generation_direction(scene,
        VideoGenerateRequest(scene_id=scene.id, model_config_id=1), SimpleNamespace(max_reference_images=9), '原话保持。', [])
    assert result.startswith('原话保持。') and 'Over-the-shoulder' in result and 'Rack focus' in result
    assert evidence['plan']['techniques'] == plan['techniques']
    from services.storyboard.sheets import planned_sheet
    board = await planned_sheet(scene, 'zh')
    assert 'Over-the-shoulder' in board['image_prompt'] and 'Rack focus' in board['image_prompt']


async def test_manual_changes_only_target_and_marks_dependent_boundary_then_rejects_stale_edit():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, facts, _, index = await shot_context(scenes[0].id)
    successor = deepcopy(rows[1].metadata)
    plan = deepcopy(rows[0].metadata['cinematography']['plan'])
    plan['camera_end'] = '沿桌同侧绕至正面，Alex 位置不变'
    body = ShotDirectionUpdate(preferences={}, source_version=edit_version(rows[0], facts, index), plan=plan)
    await save_shot_direction(rows[0].id, body)
    await rows[1].refresh_from_db()
    assert rows[1].metadata == successor
    report = await direction_report(chapter.id)
    assert not report['shots'][0]['stale'] and report['shots'][1]['stale']
    with pytest.raises(HTTPException, match='被修改'):
        await save_shot_direction(rows[0].id, body)


async def test_single_shot_task_inherits_previous_plan_and_does_not_rewrite_it():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, facts, version, index = await shot_context(scenes[1].id)
    before = deepcopy(rows[0].metadata)
    predecessor = rows[0].metadata['cinematography']['plan']
    task = await AiTask.create(task_type=11, status=2)
    params = dict(task_id=str(task.id), scene_id=rows[1].id, novel_id=chapter.novel_id, chapter_id=chapter.id,
        direction_input=single_facts(rows[1], facts, index), direction_version=version,
        edit_version=edit_version(rows[1], facts, index), direction_skill='test skill', predecessor=predecessor)
    data = deepcopy(rows[1].metadata['cinematography']['plan'])
    data['techniques'] = ['steadicam']
    data['camera_path'] = '跟随 Alex 沿门口连续无切换移动'
    async def generate(kind, payload, contract, **kwargs):
        assert payload['required_sequences'] == [2] and len(payload['shots']) == 1
        assert payload['previous_confirmed_direction']['camera_end'] == predecessor['camera_end']
        draft = {k: v for k, v in data.items() if k not in {'camera_start', 'start_states'}}
        return contract.model_validate({'movement_arc': '本镜跟拍', 'shots': {'2': {
            **draft, 'independent_camera_start': None, 'independent_start_states': None}}})
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        result = await run_direction(params)
    finally:
        current_execution.reset(token)
    assert result['planned'] == 1
    await rows[0].refresh_from_db()
    assert rows[0].metadata == before
    report = await direction_report(chapter.id)
    assert report['shots'][1]['origin'] == 'shot'
    assert not any(row['stale'] for row in report['shots'])


async def test_single_shot_waiting_result_cannot_overwrite_manual_edit():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, facts, version, index = await shot_context(scenes[0].id)
    task = await AiTask.create(task_type=11, status=2)
    params = dict(task_id=str(task.id), scene_id=rows[0].id, novel_id=chapter.novel_id, chapter_id=chapter.id,
        direction_input=single_facts(rows[0], facts, index), direction_version=version,
        edit_version=edit_version(rows[0], facts, index), direction_skill='test skill')
    async def generate(*args, **kwargs):
        await save_shot_direction(rows[0].id, ShotDirectionUpdate(preferences={'camera_motion': False},
            source_version=params['edit_version']))
        return EpisodeDirection(movement_arc='single', shots=[ShotDirection.model_validate(plan_data()['shots'][0])])
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        with pytest.raises(ValueError, match='规划期间'):
            await run_direction(params)
    finally:
        current_execution.reset(token)
    await rows[0].refresh_from_db()
    assert rows[0].metadata['direction_preferences']['camera_motion'] is False


async def test_manual_plan_rejects_wrong_identity_and_inherited_state():
    _, _, scenes = await setup_episode()
    await apply_plan(scenes[0].chapter)
    _, rows, facts, _, index = await shot_context(scenes[1].id)
    plan = deepcopy(rows[1].metadata['cinematography']['plan'])
    plan['start_states'][0]['posture'] = 'standing'
    with pytest.raises(ValueError, match='与上一镜尾状态不一致'):
        await save_shot_direction(rows[1].id, ShotDirectionUpdate(preferences={}, plan=plan,
            source_version=edit_version(rows[1], facts, index)))


async def test_changed_camera_selection_unconfirms_board_without_removing_history():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    row = await Scene.get(id=scenes[0].id)
    row.metadata.update(storyboard_sheet={'image_url': '/media/old.png'},
        video_reference_media=[{'type': 'image', 'mention_url': 'novelvids:storyboard-sheet', 'url': '/media/old.png'}])
    await row.save()
    _, rows, facts, _, index = await shot_context(row.id)
    await save_shot_direction(row.id, ShotDirectionUpdate(preferences={'techniques': ['dutch_angle']},
        source_version=edit_version(rows[index], facts, index)))
    await row.refresh_from_db()
    assert row.metadata['storyboard_sheet']['image_url'] == '/media/old.png'
    assert row.metadata['storyboard_sheet_excluded'] and row.metadata['video_reference_media'] == []
    assert row.metadata['storyboard_sheet']['revision']


def test_delayed_scene_save_keeps_direction_choices_and_new_board_review_state():
    from controllers.scene import _keep_server_scene_metadata
    old = {'storyboard_sheet': {'image_url': '/media/old.png', 'revision': 'old'},
        'storyboard_sheet_excluded': False,
        'video_reference_media': [{'type': 'image', 'mention_url': 'novelvids:storyboard-sheet', 'url': '/media/old.png'}]}
    current = {**deepcopy(old), 'direction_preferences': {'techniques': ['over_shoulder']},
        'storyboard_sheet': {**old['storyboard_sheet'], 'revision': 'new'},
        'storyboard_sheet_excluded': True, 'video_reference_media': []}
    saved = _keep_server_scene_metadata(old, current)
    assert saved['direction_preferences'] == current['direction_preferences']
    assert saved['storyboard_sheet']['revision'] == 'new'
    assert saved['storyboard_sheet_excluded'] and saved['video_reference_media'] == []


async def test_episode_planning_preserves_manual_shot_and_uses_its_boundary():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, rows, facts, _, index = await shot_context(scenes[0].id)
    manual = deepcopy(rows[0].metadata['cinematography']['plan'])
    manual['camera_path'] = '沿桌边跟拍 Alex，在问句后停稳'
    await save_shot_direction(rows[0].id, ShotDirectionUpdate(preferences={}, plan=manual,
        source_version=edit_version(rows[0], facts, index)))
    await rows[0].refresh_from_db()
    before = deepcopy(rows[0].metadata)
    _, _, facts, version = await episode_input(chapter.id)
    facts['locked_plans'] = {'1': manual}
    task = await AiTask.create(task_type=11, status=2)
    data = plan_data()
    data['shots'][0]['camera_path'] = '模型试图覆盖的路径'
    data['shots'][1]['movement_reason'] = '在对方回答后显露门口'
    token = current_execution.set(SimpleNamespace(generate=AsyncMock(return_value=EpisodeDirection.model_validate(data))))
    try:
        await run_direction(dict(task_id=str(task.id), novel_id=chapter.novel_id, chapter_id=chapter.id,
            direction_input=facts, direction_version=version, direction_skill='test skill'))
    finally:
        current_execution.reset(token)
    await rows[0].refresh_from_db()
    assert rows[0].metadata == before
    report = await direction_report(chapter.id)
    assert report['shots'][1]['plan']['movement_reason'] == data['shots'][1]['movement_reason']
    assert not any(row['stale'] for row in report['shots'])
