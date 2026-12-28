from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from schemas.cinematography import EpisodeDirection
from services.storyboard.direction_contract import direction_contract, decode_direction
from services.storyboard.cinematography import generate_direction, validate_direction, episode_input
from services.creation_agent.skill_execution import current_execution
from test.test_services.test_cinematography import setup_episode, plan_data


def draft_data():
    data = plan_data()
    shots = {}
    for index, shot in enumerate(data['shots']):
        camera = shot.pop('camera_start')
        states = shot.pop('start_states')
        shot.update(independent_camera_start=camera if index == 0 else None,
                    independent_start_states=states if index == 0 else None)
        shots[str(shot['sequence'])] = shot
    return {**data, 'shots': shots}


async def test_continuous_boundary_is_inherited_once_and_actions_remain_inside_shot():
    _, chapter, _ = await setup_episode()
    _, _, facts, _ = await episode_input(chapter.id)
    data = draft_data()
    data['shots']['2']['end_states'][0]['posture'] = 'standing'
    data['shots']['2']['boundary_action'] = '从上镜持杯坐姿开始，脚踩实、前倾起身，再持杯站稳。'
    contract = direction_contract([1, 2])
    result = contract.model_validate(data)
    execution = AsyncMock(return_value=result)
    token = current_execution.set(SimpleNamespace(generate=execution))
    try:
        plan = await generate_direction(facts)
    finally:
        current_execution.reset(token)
    assert plan.shots[1].start_states == plan.shots[0].end_states
    assert plan.shots[1].camera_start == plan.shots[0].camera_end
    assert plan.shots[1].start_states[0].posture == 'sitting'
    assert plan.shots[1].end_states[0].posture == 'standing'
    assert '前倾起身' in plan.shots[1].boundary_action
    validate_direction(plan, facts)
    assert execution.call_args.args[1]['boundary_protocol'] == 'inherited-boundary-v1'


def test_independent_transitions_keep_their_own_start_and_group_changes_are_not_silently_joined():
    data = draft_data()
    row = data['shots']['2']
    row.update(transition='time_jump', transition_reason='原文第二天', continuity_group='next-day',
        independent_camera_start='新房间', independent_start_states=[{**plan_data()['shots'][1]['start_states'][0], 'posture': 'standing'}])
    plan = decode_direction(direction_contract([1, 2]).model_validate(data), [1, 2], {})
    assert plan.shots[1].camera_start == '新房间'
    assert plan.shots[1].start_states[0].posture == 'standing'
    row.update(transition='continuous', independent_camera_start=None, independent_start_states=None)
    with pytest.raises(ValueError, match='同一时空段'):
        decode_direction(direction_contract([1, 2]).model_validate(data), [1, 2], {})


async def test_legacy_candidate_with_actual_posture_jump_still_fails_validation():
    _, chapter, _ = await setup_episode()
    _, _, facts, _ = await episode_input(chapter.id)
    old = EpisodeDirection.model_validate(plan_data())
    old.shots[1].start_states[0].posture = 'standing'
    assert decode_direction(old, [1, 2], {}) is old
    with pytest.raises(ValueError, match='posture'):
        validate_direction(old, facts)
