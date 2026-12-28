"""Represent continuous boundaries once, then expand them for the saved ledger."""
from copy import deepcopy

from pydantic import Field, create_model

from schemas.cinematography import CharacterState, EpisodeDirection, ShotDirection


def direction_contract(sequences):
    fields = {key: (field.annotation, deepcopy(field)) for key, field in ShotDirection.model_fields.items()
              if key not in {'camera_start', 'start_states'}}
    draft = create_model('ShotDirectionDraft', **fields,
        independent_camera_start=(str | None, Field(description='首镜或非连续转场填写起始机位；同段连续镜填 null，由宿主继承上一镜 camera_end')),
        independent_start_states=(list[CharacterState] | None, Field(description='首镜或非连续转场填写首帧状态；同段连续镜填 null，由宿主继承上一镜全部 end_states。转头、迈步、说话等新变化只写在本镜 boundary_action 内')))
    rows = create_model('DirectionBySequence', **{str(n): (draft, ...) for n in sequences})
    return create_model('EpisodeDirectionBySequence', movement_arc=(str, ...), shots=(rows, ...))


def decode_direction(result, sequences, bindings, *, predecessor=None, locked_plans=None):
    # Legacy receipts already state both sides explicitly: continue validating them.
    if isinstance(result, EpisodeDirection):
        if locked_plans:
            result = result.model_copy(update={'shots': [ShotDirection.model_validate(locked_plans[str(shot.sequence)])
                if str(shot.sequence) in locked_plans else shot for shot in result.shots]})
        return result
    data = result.model_dump()
    shots = []
    for sequence in sequences:
        locked = (locked_plans or {}).get(str(sequence))
        if locked:
            shots.append(ShotDirection.model_validate(locked))
            continue
        row = dict(data['shots'][str(sequence)])
        camera = row.pop('independent_camera_start')
        states = row.pop('independent_start_states')
        previous = shots[-1] if shots else predecessor
        if previous and row['transition'] == 'continuous':
            if row['continuity_group'] != previous.continuity_group:
                raise ValueError('连续动作必须处在同一时空段')
            if camera is not None or states is not None:
                raise ValueError(f'第 {sequence} 镜为连续接戏，独立首机位和首状态必须填 null；变化放在本镜动作中')
            camera = previous.camera_end
            states = [state.model_dump() for state in previous.end_states]
        if camera is None or states is None:
            raise ValueError(f'第 {sequence} 镜缺少首镜或非连续转场的独立起点')
        mapping = bindings.get(sequence, {})
        for state in [*states, *row['end_states']]:
            state['name'] = mapping.get(state['name'], state['name'])
        shots.append(ShotDirection(**row, camera_start=camera, start_states=states))
    return EpisodeDirection(movement_arc=data['movement_arc'], shots=shots)
