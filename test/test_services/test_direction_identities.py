from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid5
import json

import pytest

from models.asset import Asset
from models.asset_variant import AssetVariant
from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from services.creation_agent.skill_execution import current_execution
from services.storyboard.cinematography import episode_input, generate_direction, validate_direction, direction_report
from services.storyboard.direction_identities import direction_name_bindings, canonical_direction_names
from services.storyboard.recovered_drafts import restore_direction_candidate
from schemas.cinematography import EpisodeDirection
from test.test_services.test_cinematography import setup_episode, plan_data


async def modern_episode():
    project, chapter, scenes = await setup_episode()
    actor = await Asset.get(novel=project, canonical_name='Alex')
    form = await AssetVariant.create(asset=actor, name='Alex（现代）', images=['https://example.test/modern.png'])
    scenes[0].metadata = {'asset_variant_ids': {str(actor.id): form.id}}
    scenes[1].metadata = {'asset_variant_ids': {str(actor.id): [None, form.id]}}
    for scene in scenes:
        await scene.save(update_fields=['metadata'])
    _, _, facts, version = await episode_input(chapter.id)
    return project, chapter, scenes, actor, form, facts, version


@pytest.mark.asyncio
async def test_selected_registered_form_normalizes_to_its_real_character_without_altering_motion():
    _, _, _, _, _, facts, _ = await modern_episode()
    original = deepcopy(facts)
    data = plan_data()
    for state in data['shots'][0]['start_states'] + data['shots'][0]['end_states']:
        state['name'] = 'Alex（现代）'
    candidate = EpisodeDirection.model_validate(data)
    bindings = await direction_name_bindings(facts)
    normalized = canonical_direction_names(candidate, bindings)
    validate_direction(normalized, facts)
    assert facts == original and candidate.shots[0].start_states[0].name == 'Alex（现代）'
    assert normalized.shots[0].start_states[0].name == 'Alex'
    for original_shot, shot in zip(candidate.shots, normalized.shots):
        assert original_shot.camera_path == shot.camera_path
        assert original_shot.start_states[0].model_dump(exclude={'name'}) == shot.start_states[0].model_dump(exclude={'name'})
    generate = AsyncMock(return_value=candidate)
    token = current_execution.set(SimpleNamespace(generate=generate))
    try:
        result = await generate_direction(facts)
    finally:
        current_execution.reset(token)
    assert result == normalized
    assert generate.call_args.args[1]['character_form_owners'][1]['Alex（现代）'] == 'Alex'
    generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_name_normalization_does_not_hide_real_position_or_posture_jumps():
    _, _, _, _, _, facts, _ = await modern_episode()
    bindings = await direction_name_bindings(facts)
    for field, value in [('position', '另一个房间'), ('posture', 'standing'), ('held_props', [])]:
        data = plan_data()
        for state in data['shots'][0]['start_states'] + data['shots'][0]['end_states']:
            state['name'] = 'Alex（现代）'
        data['shots'][1]['start_states'][0][field] = value
        normalized = canonical_direction_names(EpisodeDirection.model_validate(data), bindings)
        with pytest.raises(ValueError, match='与上一镜尾状态不一致'):
            validate_direction(normalized, facts)


@pytest.mark.asyncio
async def test_unselected_suffix_and_two_simultaneous_forms_are_not_silently_accepted():
    _, _, _, _, _, facts, _ = await modern_episode()
    data = plan_data()
    data['shots'][0]['start_states'][0]['name'] = 'Alex（未登记古代）'
    with pytest.raises(ValueError, match='未绑定人物'):
        validate_direction(canonical_direction_names(EpisodeDirection.model_validate(data), await direction_name_bindings(facts)), facts)
    data = plan_data()
    duplicate = deepcopy(data['shots'][0]['start_states'][0]);duplicate['name'] = 'Alex（现代）'
    data['shots'][0]['start_states'].append(duplicate)
    with pytest.raises(ValueError, match='人物状态不能重复'):
        validate_direction(canonical_direction_names(EpisodeDirection.model_validate(data), await direction_name_bindings(facts)), facts)


@pytest.mark.asyncio
async def test_form_id_ownership_and_ambiguous_labels_require_real_asset_bindings():
    project, _, _, actor, form, facts, _ = await modern_episode()
    other = await Asset.create(novel=project, canonical_name='Beth', asset_type=1)
    other_form = await AssetVariant.create(asset=other, name=form.name)
    altered = deepcopy(facts)
    altered['shots'][0]['variants'] = {str(actor.id): other_form.id}
    assert not (await direction_name_bindings(altered))[1]
    altered['shots'][0]['assets'].append({'id':other.id,'name':'Beth','type':1})
    altered['shots'][0]['variants'] = {str(actor.id):form.id,str(other.id):other_form.id}
    binding = (await direction_name_bindings(altered))[1]
    assert form.name not in binding
    assert binding[f'Alex#{form.name}']=='Alex' and binding[f'Beth#{form.name}']=='Beth'


@pytest.mark.asyncio
async def test_completed_failed_candidate_can_be_recovered_with_no_new_model_call(monkeypatch):
    _, chapter, _, _, _, facts, version = await modern_episode()
    prior = await AiTask.create(task_type=11, status=4, request_params={
        'operation':'plan_cinematography','novel_id':chapter.novel_id,'chapter_id':chapter.id,
        'direction_input':facts,'direction_version':version,'direction_skill':'rules', 'team_id':None,'user_id':None})
    key = 'model:structured:EpisodeDirectionBySequence:episode-direction'
    child = await AiTask.create(id=uuid5(prior.id,key),task_type=7,status=3)
    data = plan_data()
    for state in data['shots'][0]['start_states'] + data['shots'][0]['end_states']:
        state['name']='Alex（现代）'
    payload={**data,'shots':{str(s['sequence']):s for s in data['shots']}}
    await AgentOperation.create(task=child,key='model-response:identity-test:1',state='completed',result={
        'messages':[{'parts':[{'part_kind':'text','content':json.dumps(payload)}]}]})
    from services.creation_agent.skill_execution import SkillExecution
    paid = AsyncMock(side_effect=AssertionError('No new model call allowed'))
    monkeypatch.setattr(SkillExecution,'generate',paid)
    result = await restore_direction_candidate(prior.id)
    assert result['planned']==2 and result['paid_requests']==0
    paid.assert_not_called()
    report=await direction_report(chapter.id)
    assert all(r['plan'] and not r['stale'] for r in report['shots'])
    assert report['shots'][0]['plan']['start_states'][0]['name']=='Alex'
