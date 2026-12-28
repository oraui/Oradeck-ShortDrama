"""Reuse a completed draft from the narrowly identified post-generation snapshot bug.

Never reuse by chapter ID alone: compare the exact request, schema, model and scope.
The original paid receipt remains the sole billing source for the cached model call.
"""
from uuid import UUID, uuid5

from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from models.creation_agent import AgentMessage
from services.creation_agent.skill_execution import _audit_messages
from utils.enums import AiTaskTypeEnum
import json

KEY = 'model:strict:storyboard'


def request_content(messages):
    return [[{'part_kind': part.get('part_kind'), 'content': part.get('content')}
             for part in message.get('parts', [])]
            for message in messages if message.get('kind') == 'request']


async def reuse_snapshot_failure(params, messages, contract, chosen):
    if await AgentOperation.filter(task_id=params['task_id'], key=KEY).exists():
        return False
    expected = request_content(_audit_messages(messages))
    if not expected:
        return False
    candidates = await AiTask.filter(task_type=AiTaskTypeEnum.storyboard.value, status=4).order_by('-created_at').limit(100)
    for prior in candidates:
        if not (prior.error_message or '').endswith(": 'skill_snapshot'"):
            continue
        old = prior.request_params or {}
        if any(old.get(key) != params.get(key) for key in (
            'novel_id', 'chapter_id', 'team_id', 'user_id', 'assistant_model_config_id',
            'agent_configuration', 'scene_input_versions', 'replace_versions',
        )) or old.get('output_contract') != contract:
            continue
        receipt = await AgentOperation.get_or_none(task=prior, key=KEY, state='completed')
        if not receipt or not isinstance(receipt.result, dict) or not receipt.result.get('shots'):
            continue
        source = await AgentMessage.get_or_none(task_id=uuid5(UUID(str(prior.id)), KEY), role='assistant')
        snapshot = (source.model_snapshot or {}) if source else {}
        if not source or snapshot.get('id') != chosen.id or snapshot.get('model') != chosen.model:
            continue
        if request_content(source.native_messages or []) != expected:
            continue
        await AgentOperation.get_or_create(task_id=params['task_id'], key=KEY,
            defaults={'state': 'completed', 'external': True, 'result': receipt.result})
        await AgentOperation.get_or_create(task_id=params['task_id'], key='reused:storyboard-draft',
            defaults={'state': 'completed', 'result': {'source_task_id': str(prior.id),
                'reason': 'post_generation_missing_skill_snapshot', 'shots': len(receipt.result['shots'])}})
        return True
    return False


async def restore_extracted_storyboard(task_id):
    """Restore an already-paid draft with a data-only execution that cannot call a model.

    Existing scenes are never replaced. The entire extraction input is compared
    with the recorded request before accepting the cached JSON.
    """
    from types import SimpleNamespace
    from services.creation_agent.skill_execution import current_execution
    from services.creation_agent.handler import authorize_run
    from services.storyboard.handler import StoryboardTaskHandler
    from models.scene import Scene
    prior = await AiTask.get(id=task_id, task_type=3, status=4)
    params = dict(prior.request_params)
    await authorize_run(params)
    if await Scene.filter(chapter_id=params['chapter_id']).exists():
        raise ValueError('本集已有分镜，恢复操作未覆盖任何内容')
    receipt = await AgentOperation.get(task=prior, key=KEY, state='completed')
    source = await AgentMessage.get(task_id=uuid5(prior.id, KEY), role='assistant')
    requests = request_content(source.native_messages)
    user_parts = [p['content'] for message in requests for p in message if p['part_kind'] == 'user-prompt']
    original = json.loads(user_parts[0])['task_context']['input']
    original = {k: v for k, v in original.items() if k != 'story_memory'}
    recovery_params = {**params, 'operation': 'recover_storyboard_draft', 'workflow_version': 'local-data-recovery-v1'}
    for field in ('submission_id', 'submission_hash', 'conversation_id'):
        recovery_params.pop(field, None)
    recovery_params['recovered_from_task_id'] = str(prior.id)
    task = await AiTask.create(task_type=3, status=2, stage='restoring_storyboard', request_params=recovery_params)
    run_params = {**recovery_params, 'task_id': str(task.id)}

    async def before_request():
        await authorize_run(run_params)
        if not await AiTask.filter(id=task.id, status=2).exists():
            raise ValueError('恢复已停止')

    async def read_draft(facts):
        from services.creation_agent.plan_sources import fingerprint
        if fingerprint(facts) != fingerprint(original):
            raise ValueError('当前原文、素材或设定与已完成分镜输入不同，未恢复旧结果')
        return receipt.result

    async def no_model_calls(*args, **kwargs):
        raise ValueError('仅恢复已完成分镜；运镜与优化留待用户单独发起')

    token = current_execution.set(SimpleNamespace(params=run_params, generate_strict=read_draft,
        generate=no_model_calls, before_request=before_request))
    try:
        result = await StoryboardTaskHandler().execute(run_params)
        result.update(recovered_from_task_id=str(prior.id), paid_requests=0)
        await AiTask.filter(id=task.id, status=2).update(status=3, stage='completed', progress=100, response_data=result)
        return {'task_id': str(task.id), **result}
    except Exception as error:
        await AiTask.filter(id=task.id).update(status=4, error_message=str(error))
        raise
    finally:
        current_execution.reset(token)


def repair_direction_camera(plan, repairs):
    """Apply explicitly reviewed camera edits, never infer or waive a continuity fix."""
    allowed = {'camera_start', 'camera_end', 'camera_move', 'camera_path',
               'movement_reason', 'boundary_action', 'transition_reason'}
    rows = {shot.sequence: shot.model_dump() for shot in plan.shots}
    for sequence, changes in repairs.items():
        if sequence not in rows or not changes or set(changes) - allowed:
            raise ValueError('运镜修订只能修改已有镜头的摄影描述，不能修改人物状态或转场类型')
        if not all(isinstance(value, str) and value.strip() for value in changes.values()):
            raise ValueError('运镜修订必须提供非空文字')
        if {'camera_start', 'camera_end', 'camera_move'} & changes.keys() and not {'camera_path', 'boundary_action'} <= changes.keys():
            raise ValueError('修改机位必须同时修订镜内路径和边界动作，不能只替换首尾机位来通过校验')
        rows[sequence].update(changes)
    from schemas.cinematography import EpisodeDirection
    return EpisodeDirection(movement_arc=plan.movement_arc, shots=list(rows.values()))


def repair_direction_boundaries(plan, repairs):
    """Apply reviewed entry beats with exact inherited ledgers, keeping every tail."""
    from schemas.cinematography import EpisodeDirection
    rows = [shot.model_dump() for shot in plan.shots]
    if not set(repairs) <= {row['sequence'] for row in rows[1:]}:
        raise ValueError('接点修订只能用于有上一镜的已有连续镜头')
    for previous, row in zip(rows, rows[1:]):
        changes = repairs.get(row['sequence'])
        if changes is None:
            continue
        if (row['transition'] != 'continuous' or row['continuity_group'] != previous['continuity_group']
                or set(changes) != {'start_states', 'boundary_action'}
                or not isinstance(changes['boundary_action'], str) or not changes['boundary_action'].strip()):
            raise ValueError('接点修订须保留连续段，并同时提供继承首态与镜内完整动作')
        if ({s['name'] for s in row['start_states']} != {s['name'] for s in previous['end_states']}
                or changes['start_states'] != previous['end_states']):
            raise ValueError('接点修订只接受同一组人物原样继承上一尾态，不得改人、改尾态或自造首态')
        row.update(changes)
    return EpisodeDirection(movement_arc=plan.movement_arc, shots=rows)


async def restore_direction_candidate(task_id, *, camera_repairs=None, boundary_repairs=None):
    """Revalidate a saved response, optionally with reviewed camera edits; no model calls."""
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from services.creation_agent.handler import authorize_run
    from services.creation_agent.skill_execution import current_execution
    from services.storyboard.cinematography import episode_input, validate_direction, run_direction
    from schemas.cinematography import EpisodeDirection
    from services.storyboard.direction_sources import direction_version, prompt_aliases, visual_prompt
    prior = await AiTask.get(id=task_id, task_type=11, status=4)
    params = dict(prior.request_params)
    if params.get('operation') != 'plan_cinematography':
        raise ValueError('不是运镜规划任务')
    await authorize_run(params)
    _, scenes, _, version = await episode_input(params['chapter_id'])
    aliases = {row.id: prompt_aliases(row.metadata or {}) for row in scenes}
    params['direction_input'] = {**params['direction_input'], 'shots': [{**s, 'prompt': aliases.get(s['scene_id'], {}).get(
        visual_prompt(s.get('prompt')), visual_prompt(s.get('prompt')))} for s in params['direction_input']['shots']]}
    if version != direction_version(params['direction_input']):
        raise ValueError('分镜或设定已改变，未套用旧方案')
    params['direction_version'] = version
    key = 'model:structured:EpisodeDirectionBySequence:episode-direction'
    child_id = uuid5(prior.id, key)
    response = await AgentOperation.filter(task_id=child_id, key__startswith='model-response:', state='completed').order_by('-id').first()
    if not response:
        raise ValueError('没有已完成的运镜返回结果')
    payload = json.loads(''.join(p.get('content', '') for m in response.result['messages']
        for p in m.get('parts', []) if p.get('part_kind') == 'text'))
    sequences = [s['sequence'] for s in params['direction_input']['shots']]
    from services.storyboard.direction_identities import direction_name_bindings, canonical_direction_names
    bindings = await direction_name_bindings(params['direction_input'])
    if any('independent_camera_start' in row for row in payload['shots'].values()):
        from services.storyboard.direction_contract import direction_contract, decode_direction
        plan = decode_direction(direction_contract(sequences).model_validate(payload), sequences, bindings)
    else:
        plan = EpisodeDirection(movement_arc=payload['movement_arc'], shots=[payload['shots'][str(n)] for n in sequences])
    plan = canonical_direction_names(plan, bindings)
    original = plan.model_dump()
    # Preserve the shape of historical receipts when new optional fields were absent.
    for row in original['shots']:
        if 'techniques' not in payload['shots'][str(row['sequence'])]:
            row.pop('techniques', None)
    if camera_repairs:
        plan = repair_direction_camera(plan, camera_repairs)
    if boundary_repairs:
        plan = repair_direction_boundaries(plan, boundary_repairs)
    validate_direction(plan, params['direction_input'])
    stored = {**params, 'workflow_version': 'local-data-recovery-v1', 'recovered_from_task_id': str(prior.id)}
    for field in ('submission_id', 'submission_hash', 'conversation_id'):
        stored.pop(field, None)
    task = await AiTask.create(task_type=11, status=2, stage='saving_direction', started_at=datetime.now(timezone.utc), request_params=stored)
    run_params = {**stored, 'task_id': str(task.id)}
    async def reuse(*args, **kwargs):
        return plan
    token = current_execution.set(SimpleNamespace(params=run_params, generate=reuse))
    try:
        if camera_repairs:
            await AgentOperation.create(task=task, key='repair:episode-direction-camera', state='completed',
                result={'source_task_id': str(prior.id), 'original': original,
                        'repairs': {str(k): v for k, v in camera_repairs.items()}, 'repaired': plan.model_dump()})
        if boundary_repairs:
            await AgentOperation.create(task=task, key='repair:episode-direction-boundary', state='completed',
                result={'source_task_id': str(prior.id), 'original': original,
                        'repairs': {str(k): v for k, v in boundary_repairs.items()}, 'repaired': plan.model_dump()})
        result = await run_direction(run_params)
        result.update(paid_requests=0, recovered_from_task_id=str(prior.id))
        await AiTask.filter(id=task.id, status=2).update(status=3, stage='completed', progress=100,
            response_data=result, finished_at=datetime.now(timezone.utc))
        return {'task_id': str(task.id), **result}
    except Exception as error:
        await AiTask.filter(id=task.id).update(status=4, error_message=str(error), finished_at=datetime.now(timezone.utc))
        raise
    finally:
        current_execution.reset(token)
