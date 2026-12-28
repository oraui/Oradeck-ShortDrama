import json
from copy import deepcopy
from uuid import uuid5
from unittest.mock import AsyncMock

import pytest

from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from schemas.cinematography import EpisodeDirection
from services.creation_agent.skill_execution import SkillExecution
from services.storyboard.cinematography import episode_input, direction_report, direction_instruction
from services.storyboard.recovered_drafts import repair_direction_camera, repair_direction_boundaries, restore_direction_candidate
from test.test_services.test_cinematography import setup_episode, plan_data


async def failed_candidate():
    _, chapter, scenes = await setup_episode()
    _, _, facts, version = await episode_input(chapter.id)
    old = await AiTask.create(task_type=11, status=4, request_params={
        'operation': 'plan_cinematography', 'novel_id': chapter.novel_id, 'chapter_id': chapter.id,
        'team_id': None, 'user_id': None, 'direction_input': facts,
        'direction_version': version, 'direction_skill': 'rules'})
    child = await AiTask.create(id=uuid5(old.id, 'model:structured:EpisodeDirectionBySequence:episode-direction'),
                               task_type=7, status=4)
    data = plan_data()
    data['shots'][1]['camera_start'] = '门外俯视全景'
    payload = {**data, 'shots': {str(s['sequence']): s for s in data['shots']}}
    receipt = await AgentOperation.create(task=child, key='model-response:test:1', state='completed',
        result={'messages': [{'parts': [{'part_kind': 'text', 'content': json.dumps(payload)}]}]})
    return old, chapter, scenes, data, receipt


def reviewed_repairs(data):
    return {2: {'camera_start': data['shots'][0]['camera_end'],
                'camera_path': '从人物侧面中近景沿同侧轴线连续横移，保持高度与焦距，转焦门口。',
                'camera_end': '人物侧面与门口同框的中近景',
                'boundary_action': '承接端杯动作与横移速度，在镜内显露门口，不在接点切换机位。'}}


def test_generation_prioritizes_planned_camera_over_conflicting_source_cuts():
    plan = plan_data()['shots'][1]
    settings = {'camera_motion': True, 'state_continuity': True}
    instruction = direction_instruction(plan, settings)
    assert '替代原稿冲突的硬切、景别或焦段描述' in instruction
    assert '从上一镜尾机位继续拍摄' in instruction
    plan['transition'] = 'location_change'
    assert '从上一镜尾机位继续拍摄' not in direction_instruction(plan, settings)
    settings['camera_motion'] = False
    assert '替代原稿冲突' not in direction_instruction(plan, settings)


async def test_reviewed_camera_repair_restores_full_plan_without_model_and_keeps_evidence(monkeypatch):
    old, chapter, scenes, data, receipt = await failed_candidate()
    original_receipt = deepcopy(receipt.result)
    generate = AsyncMock(side_effect=AssertionError('Recovery must not call a model'))
    monkeypatch.setattr(SkillExecution, 'generate', generate)
    with pytest.raises(ValueError, match='首机位必须原样继承'):
        await restore_direction_candidate(old.id)
    repairs = reviewed_repairs(data)
    result = await restore_direction_candidate(old.id, camera_repairs=repairs)
    assert result['planned'] == 2 and result['paid_requests'] == 0
    report = await direction_report(chapter.id)
    assert report['task']['status'] == 3
    assert all(row['plan'] and not row['stale'] for row in report['shots'])
    assert report['shots'][1]['plan']['camera_start'] == report['shots'][0]['plan']['camera_end']
    assert report['shots'][1]['plan']['start_states'] == data['shots'][1]['start_states']
    evidence = await AgentOperation.get(task_id=result['task_id'], key='repair:episode-direction-camera')
    assert evidence.result['original'] == data
    assert evidence.result['repairs'] == {'2': repairs[2]}
    await receipt.refresh_from_db()
    assert receipt.result == original_receipt
    await old.refresh_from_db()
    assert old.status == 4
    for scene in scenes:
        await scene.refresh_from_db()
        assert scene.prompt == f'原稿 {scene.sequence} @Alex'
    generate.assert_not_awaited()


@pytest.mark.parametrize('repairs', [
    {2: {'camera_start': '只替换首机位'}},
    {2: {'transition': 'cutaway'}},
    {2: {'start_states': []}},
    {99: {'camera_path': '不存在的镜头'}},
    {2: {'camera_path': ''}},
])
def test_camera_repair_cannot_bypass_continuity_or_silently_ignore_changes(repairs):
    plan = EpisodeDirection.model_validate(plan_data())
    before = plan.model_dump()
    with pytest.raises(ValueError):
        repair_direction_camera(plan, repairs)
    assert plan.model_dump() == before


async def test_stale_source_blocks_reviewed_recovery_without_creating_task():
    old, _, scenes, data, _ = await failed_candidate()
    scenes[0].prompt += ' 人物起身出门。'
    await scenes[0].save(update_fields=['prompt'])
    count = await AiTask.all().count()
    with pytest.raises(ValueError, match='分镜或设定已改变'):
        await restore_direction_candidate(old.id, camera_repairs=reviewed_repairs(data))
    assert await AiTask.all().count() == count
    await scenes[0].refresh_from_db()
    assert not (scenes[0].metadata or {}).get('cinematography')


async def test_inconsistent_camera_repair_still_fails_before_writing():
    old, _, scenes, data, _ = await failed_candidate()
    repairs = reviewed_repairs(data)
    repairs[2]['camera_start'] = '仍然是门外机位'
    count = await AiTask.all().count()
    with pytest.raises(ValueError, match='首机位必须原样继承'):
        await restore_direction_candidate(old.id, camera_repairs=repairs)
    assert await AiTask.all().count() == count
    await scenes[1].refresh_from_db()
    assert not (scenes[1].metadata or {}).get('cinematography')


async def test_reviewed_entry_action_restores_boundary_without_changing_tail_or_original_receipt(monkeypatch):
    old, chapter, _, data, receipt = await failed_candidate()
    data['shots'][1]['start_states'][0]['posture'] = 'walking'
    payload = {**data, 'shots': {str(s['sequence']): s for s in data['shots']}}
    receipt.result = {'messages': [{'parts': [{'part_kind': 'text', 'content': json.dumps(payload)}]}]}
    await receipt.save(update_fields=['result'])
    generate = AsyncMock(side_effect=AssertionError('No new request'))
    monkeypatch.setattr(SkillExecution, 'generate', generate)
    repairs = {2: {'start_states': deepcopy(data['shots'][0]['end_states']),
        'boundary_action': '从上一镜持杯坐稳的状态开始；本镜内前倾起身、脚踩实，再持杯迈步，结尾回到桌边坐稳。'}}
    result = await restore_direction_candidate(old.id, camera_repairs=reviewed_repairs(data), boundary_repairs=repairs)
    report = await direction_report(chapter.id)
    assert report['task']['status'] == 3 and result['paid_requests'] == 0
    assert report['shots'][1]['plan']['start_states'] == data['shots'][0]['end_states']
    assert report['shots'][1]['plan']['end_states'] == data['shots'][1]['end_states']
    assert '前倾起身' in report['shots'][1]['plan']['boundary_action']
    assert await AgentOperation.filter(task_id=result['task_id'], key='repair:episode-direction-boundary').exists()
    await receipt.refresh_from_db()
    assert receipt.result['messages'][0]['parts'][0]['content'] == json.dumps(payload)
    generate.assert_not_awaited()


def test_boundary_repair_requires_exact_inheritance_and_an_explicit_entry_action():
    plan = EpisodeDirection.model_validate(plan_data())
    for changes in ({'start_states': plan.shots[0].end_states},
                    {'start_states': [], 'boundary_action': '跳过接点'},
                    {'start_states': [dict(name='别人')], 'boundary_action': '换人'}):
        with pytest.raises(ValueError):
            repair_direction_boundaries(plan, {2: changes})
