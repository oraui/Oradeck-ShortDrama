"""Project only operational timestamps; never expose model reasoning contents."""
from uuid import uuid5
from models.agent_operation import AgentOperation
from models.creation_agent import AgentMessage, AgentEvent


async def direction_activity(task):
    if task.status not in {1, 2, 6}:
        return {'phase': 'completed' if task.status == 3 else 'failed'}
    operations = await AgentOperation.filter(task=task, key__startswith='model:').order_by('-id')
    children = [uuid5(task.id, row.key) for row in operations]
    message = await AgentMessage.filter(task_id__in=children, role='assistant').order_by('-id').first() if children else None
    if not message:
        return {'phase': 'queued', 'started_at': task.started_at}
    calls = (message.usage or {}).get('calls', [])
    if not calls:
        return {'phase': 'queued', 'started_at': task.started_at}
    call = calls[-1]
    last = await AgentEvent.filter(message=message).order_by('-seq').first()
    value = (last.event or {}).get('value', {}) if last else {}
    responding = value.get('kind') == 'thinking'
    phase = ('model_responding' if responding else 'waiting_model') if call['status'] == 'in_progress' else 'validating'
    return {'phase': phase, 'started_at': call.get('started_at'),
        'last_activity_at': last.created_at if last else None, 'request_count': len(calls)}
