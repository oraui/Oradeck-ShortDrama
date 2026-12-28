"""Episode direction, versioned independently from the user's prompt and media."""
import re
from pathlib import Path

from fastapi import HTTPException
from models.ai_task import AiTask
from models.chapter import Chapter
from models.novel import Novel
from models.scene import Scene
from schemas.cinematography import DirectionSettings
from services.creation_agent.plan_sources import fingerprint
from services.creation_agent.skill_execution import current_execution, prepare_workflow
from services.creation_objects import project_write
from utils.enums import AiTaskTypeEnum
from services.storyboard.direction_sources import visual_prompt, direction_version, planning_prompt, plan_source, plan_is_current

SKILL = Path(__file__).resolve().parents[2] / 'prompts/skills/novelvids-cinematography/SKILL.md'


def direction_skill():
    from prompts.skill_pack import read_skill
    return read_skill('novelvids-cinematography') + '\n' + read_skill('camera_techniques') + '\n' + read_skill('novelvids-cinematic-realism')


def settings_for(project):
    return DirectionSettings.model_validate(project.cinematography_settings or {}).model_dump()


def enabled(settings):
    return settings['camera_motion'] or settings['state_continuity']


def scene_input(scene):
    metadata = scene.metadata or {}
    data = dict(sequence=scene.sequence, scene_id=scene.id, description=scene.description,
        prompt=planning_prompt(scene), duration=scene.duration,
        assets=sorted([{'id': a.id, 'name': a.canonical_name, 'type': a.asset_type} for a in scene.assets], key=lambda a: a['id']),
        variants=metadata.get('asset_variant_ids') or {}, blocking=(scene.prompt_params or {}).get('blocking_map'))
    if metadata.get('direction_preferences'):
        data['direction_preferences'] = metadata['direction_preferences']
    plan = (metadata.get('cinematography') or {}).get('plan')
    if plan:
        data['direction_boundary'] = {key: plan[key] for key in ('camera_end', 'end_states', 'continuity_group')}
    return data


async def episode_input(chapter_id):
    chapter = await Chapter.get(id=chapter_id).prefetch_related('novel')
    scenes = await Scene.filter(chapter_id=chapter_id).order_by('sequence').prefetch_related('assets')
    shots = [scene_input(scene) for scene in scenes]
    facts = dict(story=chapter.production_text, settings=settings_for(chapter.novel), shots=shots)
    from services.storyboard.cinematic_realism import craft_context
    facts['cinematic_realism'] = craft_context(chapter.novel)
    return chapter, scenes, facts, direction_version(facts)


def validate_direction(plan, facts, *, predecessor=None):
    expected = [s['sequence'] for s in facts['shots']]
    if [s.sequence for s in plan.shots] != expected:
        actual = [s.sequence for s in plan.shots]
        raise ValueError(f'运镜方案必须完整覆盖本集每一个分镜：应有 {len(expected)} 镜，实际 {len(actual)} 镜；'
                         f'缺少编号 {sorted(set(expected) - set(actual))}，不得把分镜合并成剧情段落')
    if len(plan.shots) > 1 and facts['settings']['camera_motion'] and all(s.camera_move == 'static' for s in plan.shots) and not any(s.techniques for s in plan.shots):
        raise ValueError('运镜已开启，整集不能全部使用固定机位；请设计有叙事动机的摄影机运动')
    known = {a['name'] for shot in facts['shots'] for a in shot.get('assets', [])}
    known.update(a['name'] for a in facts.get('known_assets', []))
    sources = {shot['sequence']: '\n'.join(str(shot.get(k) or '') for k in ('description', 'prompt')) for shot in facts['shots']}
    previous = predecessor
    anonymous_ends = set()
    for shot in plan.shots:
        source = next(s for s in facts['shots'] if s['sequence'] == shot.sequence)
        requested = (source.get('direction_preferences') or {}).get('techniques')
        camera_enabled = (source.get('direction_preferences') or {}).get('camera_motion')
        camera_enabled = facts['settings']['camera_motion'] if camera_enabled is None else camera_enabled
        if camera_enabled and requested and not set(requested).issubset(shot.techniques):
            raise ValueError(f'第 {shot.sequence} 镜未落实已指定的镜头技巧，请在 techniques 和路径中逐项规划')
        starts = {s.name: s for s in shot.start_states}
        ends = {s.name: s for s in shot.end_states}
        if len(starts) != len(shot.start_states) or len(ends) != len(shot.end_states):
            raise ValueError('人物状态不能重复')
        for name in (set(starts) | set(ends)) - known:
            fragment = re.split(r'[（(]', name, maxsplit=1)[0].strip()
            states = [s for s in [starts.get(name), ends.get(name)] if s is not None]
            inherited_fragment = (previous and shot.transition == 'continuous'
                and previous.continuity_group == shot.continuity_group and name in anonymous_ends)
            hand_source = re.search(r'(?:一只手|手部|前臂|手腕|双手|手执笔|手持笔|执笔|握笔|握墨笔)|\b(?:hand|forearm|wrist)\b', sources[shot.sequence], re.I)
            anonymous_label = re.match(r'^(?:握|执|持|拿|一只|手部|前臂|手腕|双手|匿名|身份)', fragment)
            anonymous_hand = (len(fragment) >= 2 and fragment.endswith(('的手', '手部', '前臂', '手腕', '双手', '只手'))
                and (fragment in sources[shot.sequence] or (hand_source and anonymous_label) or inherited_fragment)
                and all(s.posture == 'unknown' for s in states))
            if not anonymous_hand:
                raise ValueError(f'第 {shot.sequence} 镜存在未绑定人物「{name}」。只有原文明确出现、身份不可确认的手部特写可使用临时标签')
        if not shot.camera_path.strip() or not shot.boundary_action.strip():
            raise ValueError('每镜必须给出运镜路径和具体的动作衔接')
        if shot.transition != 'continuous' and not shot.transition_reason.strip():
            raise ValueError('时空变化或插入必须说明故事依据')
        if previous and shot.transition == 'continuous':
            if previous.continuity_group != shot.continuity_group:
                raise ValueError('连续动作必须处在同一时空段')
            if facts['settings']['camera_motion'] and previous.camera_end != shot.camera_start:
                raise ValueError(f'第 {shot.sequence} 镜首机位必须原样继承上一镜尾机位，再在镜内移动；不能在接点瞬间切换机位')
            prior = {s.name: s for s in previous.end_states}
            for name in starts.keys() & prior.keys():
                a, b = prior[name], starts[name]
                for key in ('posture', 'position', 'facing', 'held_props', 'action_phase'):
                    av, bv = getattr(a, key), getattr(b, key)
                    if av != 'unknown' and bv != 'unknown' and av != bv:
                        raise ValueError(f'第 {shot.sequence} 镜 {name} 的 {key} 与上一镜尾状态不一致；请把变化动作安排在镜内')
        anonymous_ends = set(ends) - known
        previous = shot


async def generate_direction(facts, *, skill=None, predecessor=None):
    execution = current_execution.get()
    from services.storyboard.direction_identities import direction_name_bindings, canonical_direction_names
    from services.storyboard.direction_contract import direction_contract, decode_direction
    name_bindings = await direction_name_bindings(facts)
    sequences = [shot['sequence'] for shot in facts['shots']]
    # Required JSON keys bind output to existing shot IDs, rather than letting the
    # model condense a 17-shot episode into five narrative beats.
    contract = direction_contract(sequences)
    # Decode first, then validate locally. Putting business validation inside the
    # model retry validator hid the useful failure behind "maximum retries (0)".
    try:
        result = await execution.generate('structured', {**facts, 'segment': 'episode-direction',
            'previous_confirmed_direction': predecessor.model_dump() if predecessor else None,
            'single_shot_rule': '只返回 required_sequences。若提供 previous_confirmed_direction，目标镜 continuous 时继承其尾态；邻镜资料仅作接戏参考，不输出邻镜方案。',
            'character_form_owners': name_bindings,
            'character_identity_rule': '人物状态的name使用资产主名；已登记形态属于同一人物，不得当成额外演员。服饰变化仍须按分镜原文在镜内完成，不能因此跳过坐站、移动或道具衔接。',
            'boundary_protocol': 'inherited-boundary-v1',
            'boundary_rule': '首镜及非连续转场填写 independent_camera_start 和 independent_start_states。'
            '同一连续段后续镜的这两个字段必须填 null，宿主原样继承上一镜 camera_end/end_states，不需要重复描述。'
            '因此本镜开始的转头、迈步、听说转换属于本镜内部动作，不是接点首状态。'
            'camera_path/boundary_action 必须从上一镜真实尾态开始展开，写明后续动作过程；不得把尚未发生的动作当作已经完成。',
            'camera_continuity_rule': '运镜开启时，原分镜中的硬切、景别和焦段仅作为待重排的摄影建议，不能覆盖连续接戏要求。'
            '先确定时空段；同段 continuous 镜头由宿主继承上一镜 camera_end 为 camera_start，输出独立起点字段为 null，再从该实际起点设计路径、终点和边界动作。'
            '明确要求长镜头时用真实移动、转向或移焦；其他覆盖方式可在镜内台词间隙按同侧正反打或动作匹配剪辑，'
            '保持接点机位、轴线和手中道具。写明景别、俯仰/倾斜角的叙事对象，区分机位角度、摄影机运动和剪辑。'
            '不得为通过校验把 continuous 改成 cutaway/time_jump/location_change，只有原文明确时空变化或真实插入才可使用。',
            'required_sequences': sequences, 'output_rule': 'shots 必须是按实际分镜编号索引的对象，所有键均必填。'
            '逐镜规划，不得合并成剧情段落、只写前几镜或重新从1编号。'}, contract,
            additional_instructions=skill or direction_skill(), output_retries=0,
            native_output_schema=True,
            activity_label='规划整集运镜路径、人物首尾状态与动作承接')
    except Exception as error:
        if 'for output validation' in str(error):
            raise ValueError('运镜模型返回格式不符合逐镜方案要求，返回记录已保留；没有自动重复请求整集。') from None
        raise
    plan = canonical_direction_names(decode_direction(result, sequences, name_bindings, predecessor=predecessor,
        locked_plans=facts.get('locked_plans')), name_bindings)
    try:
        validate_direction(plan, facts, predecessor=predecessor)
    except ValueError as error:
        raise ValueError('运镜方案校验未通过：' + str(error) + '。完整候选已保留，无需重复整集生成。') from None
    return plan


async def direction_tasks(chapter_id):
    # Both finished and active tasks remain recoverable in the frontend after refresh.
    result = {}
    for task in await AiTask.filter(task_type=AiTaskTypeEnum.prompt_optimization.value).order_by('-created_at').limit(200):
        if task.request_params.get('chapter_id') == chapter_id and task.request_params.get('operation') in {'plan_cinematography', 'audit_cinematography'}:
            result.setdefault(task.request_params.get('scene_id'), task)
    return result


async def latest_task(chapter_id, scene_id=None):
    return (await direction_tasks(chapter_id)).get(scene_id)


async def submit_direction_task(chapter_id, action, ctx, *, video_ids=None):
    from services.ai_task_executor import ai_task_executor
    from services.creation_agent.submissions import previous_submission
    chapter, scenes, facts, version = await episode_input(chapter_id)
    if not scenes:
        raise HTTPException(422, '请先生成分镜')
    if action == 'plan' and not enabled(facts['settings']):
        raise HTTPException(422, '请先开启运镜或人物状态接戏')
    if action == 'plan' and all((row.metadata or {}).get('cinematography', {}).get('plan')
        and plan_is_current(row.metadata['cinematography'], facts['shots'][i], facts, facts['shots'][i-1] if i else None)
        for i, row in enumerate(scenes)):
        owner = (scenes[0].metadata or {})['cinematography'].get('task_id')
        existing = await AiTask.get_or_none(id=owner, status=3) if owner else None
        if existing:
            return existing
    operation = 'plan_cinematography' if action == 'plan' else 'audit_cinematography'
    if action == 'plan':
        facts['locked_plans'] = {str(row.sequence): row.metadata['cinematography']['plan']
            for i, row in enumerate(scenes) if (row.metadata or {}).get('cinematography', {}).get('origin') == 'manual'
            and plan_is_current(row.metadata['cinematography'], facts['shots'][i], facts, facts['shots'][i-1] if i else None)}
    params = await prepare_workflow(dict(operation=operation, novel_id=chapter.novel_id, chapter_id=chapter_id,
        team_id=ctx.team_id, user_id=ctx.user.id if ctx.user else None,
        direction_input=facts, direction_version=version, direction_skill=direction_skill(),
        plan_revisions={str(row.id): fingerprint((row.metadata or {}).get('cinematography')) for row in scenes}))
    if action == 'audit':
        from services.storyboard.continuity_audit import audit_targets
        params['audit_targets'] = await audit_targets(scenes, video_ids)
        if not params['audit_targets']:
            raise HTTPException(422, '本集还没有可检查的已完成视频')
    async with project_write(chapter.novel_id) as db:
        prior = await previous_submission(AiTaskTypeEnum.prompt_optimization.value, params, db)
        if prior:
            return prior
        for task in await AiTask.filter(task_type=AiTaskTypeEnum.prompt_optimization.value, status__in=[1, 2, 6]).using_db(db):
            p = task.request_params
            if p.get('chapter_id') == chapter_id and not p.get('scene_id') and p.get('operation') == operation and p.get('audit_targets') == params.get('audit_targets'):
                return task
        return await ai_task_executor.submit(AiTaskTypeEnum.prompt_optimization, params, db_connection=db)


async def run_direction(params):
    if params.get('scene_id'):
        from services.storyboard.shot_direction import run_shot_direction
        return await run_shot_direction(params)
    from services.creation_agent.operation_receipts import execute_step
    from models.agent_operation import AgentOperation
    await AgentOperation.get_or_create(task_id=params['task_id'], key='source:episode-direction',
        defaults={'state': 'completed', 'result': {'version': params['direction_version'], 'input': params['direction_input']}})
    plan = await generate_direction(params['direction_input'], skill=params['direction_skill'])
    async def save():
        async with project_write(params['novel_id']):
            _, scenes, facts, version = await episode_input(params['chapter_id'])
            if version != params['direction_version']:
                raise ValueError('分镜、素材或运镜开关已改变，旧方案未写入，请重新规划')
            for scene in scenes:
                expected = (params.get('plan_revisions') or {}).get(str(scene.id))
                if expected and expected != fingerprint((scene.metadata or {}).get('cinematography')):
                    raise ValueError('规划期间单镜方案已修改，整集候选已保留，未覆盖单镜调整')
            for shot, direction in zip(facts['shots'], plan.shots, strict=True):
                shot['direction_boundary'] = {key: direction.model_dump()[key] for key in ('camera_end', 'end_states', 'continuity_group')}
            for index, (scene, direction) in enumerate(zip(scenes, plan.shots, strict=True)):
                metadata = dict(scene.metadata or {})
                if str(scene.sequence) in (params['direction_input'].get('locked_plans') or {}):
                    continue
                from services.storyboard.shot_direction import unconfirm_previous_board
                if (metadata.get('cinematography') or {}).get('plan') != direction.model_dump():
                    metadata = unconfirm_previous_board(metadata)
                finishing = metadata.get('storyboard_finishing') or {}
                if finishing.get('direction_pending'):
                    metadata['storyboard_finishing'] = {**finishing, 'direction_pending': False,
                        'warnings': [w for w in finishing.get('warnings', []) if '运镜方案' not in w]}
                scene.metadata = {**metadata, 'cinematography': {
                    'version': version, **plan_source(facts['shots'][index], facts, facts['shots'][index-1] if index else None),
                    'movement_arc': plan.movement_arc, 'plan': direction.model_dump(), 'task_id': params['task_id']}}
                await scene.save(update_fields=['metadata'])
            return {'planned': len(scenes), 'total': len(scenes)}
    return await execute_step(params['task_id'], 'save:episode-direction', save, atomic=True)


async def direction_report(chapter_id):
    from models.video import Video
    from schemas.ai_task import AiTaskOut
    from services.oss import resolve_media_url
    from services.storyboard.direction_sources import current_direction_version
    from services.storyboard.sheet_history import confirmed_sheet_url
    _, scenes, facts, version = await episode_input(chapter_id)
    rows = []
    previous = None
    reasons = {}
    tasks = await direction_tasks(chapter_id)
    for index, scene in enumerate(scenes):
        stored = (scene.metadata or {}).get('cinematography') or {}
        stale = bool(stored) and not plan_is_current(stored, facts['shots'][index], facts, facts['shots'][index-1] if index else None)
        if stale and stored.get('version') not in reasons:
            from services.storyboard.direction_sources import changed_direction_inputs
            reasons[stored.get('version')] = await changed_direction_inputs(chapter_id, stored.get('version'), facts)
        video = await selected_video(scene)
        audit = dict((video.metadata or {}).get('continuity_audit') or {}) if video else {}
        if audit.get('contact_sheet'):
            audit['contact_sheet'] = resolve_media_url(audit['contact_sheet'])
        if audit and (audit.get('plan_version') != current_direction_version(scene, video) or audit.get('video_url') != video.url
            or stale
            or audit.get('previous_video_id') != (previous.id if previous else None)
            or audit.get('previous_video_url') != (previous.url if previous else None)):
            audit['status'] = 'stale'
        from services.storyboard.camera_techniques import effective_settings, shot_preferences
        from services.storyboard.shot_direction import edit_version
        row_task = tasks.get(scene.id)
        rows.append({'scene_id': scene.id, 'sequence': scene.sequence, 'plan': stored.get('plan'),
            'storyboard_confirmed': bool(confirmed_sheet_url(scene.metadata or {})),
            'preferences': shot_preferences(scene).model_dump(), 'settings': effective_settings(scene, facts['settings']),
            'edit_version': edit_version(scene, facts, index), 'origin': stored.get('origin'),
            'task': AiTaskOut.model_validate(row_task).model_dump(mode='json') if row_task else None,
            'presence_contract': (scene.metadata or {}).get('video_presence_contract'),
            'appearance_locks': [{'name': asset.canonical_name, 'asset_id': asset.id} for asset in scene.assets if asset.asset_type == 1],
            'movement_arc': stored.get('movement_arc'), 'stale': stale,
            'stale_reason': '；'.join(reasons.get(stored.get('version'), [])) if stale else None,
            'video_id': video.id if video else None, 'audit': audit or None,
            'audit_task_id': (video.metadata or {}).get('continuity_audit_task_id') if video else None,
            'audit_error': (video.metadata or {}).get('continuity_audit_error') if video else None})
        previous = video
    task = tasks.get(None)
    from services.storyboard.direction_activity import direction_activity
    from services.storyboard.camera_techniques import technique_catalog
    return {'settings': facts['settings'], 'techniques': technique_catalog(), 'shots': rows, 'task': AiTaskOut.model_validate(task).model_dump(mode='json') if task else None,
            'activity': await direction_activity(task) if task else None}


async def selected_video(scene):
    from models.video import Video
    selected = (scene.metadata or {}).get('current_video_id')
    if selected:
        # Never fall back to an old take while the explicitly selected take is unfinished.
        return await Video.filter(id=selected, scene_id=scene.id, status=3).exclude(url=None).first()
    return await Video.filter(scene_id=scene.id, status=3).exclude(url=None).order_by('-id').first()


def state_instruction(states):
    """Lossless compact ledger; shared fields at the end can inherit the start ledger."""
    postures = dict(sitting='坐', standing='站', walking='行走', running='跑', lying='躺',
        crouching='蹲', kneeling='跪', unknown='不可见/未知')
    labels = dict(posture='态', position='位', facing='向', held_props='持', action_phase='动作')
    return '\n'.join(state['name'] + '：' + '；'.join(
        labels[key] + '=' + (postures.get(value, value) if key == 'posture' else
            ('、'.join(value) or '无') if key == 'held_props' else str(value))
        for key, value in state.items() if key in labels and not (key == 'wardrobe' and value == 'unknown')) for state in states)


def direction_instruction(plan, settings, observed_start_states=None, *, confirmed_camera=False):
    parts = ['【整集运镜与接戏约束】保留故事与对白；不生成字幕、标题、叠字、logo、水印。']
    if settings['camera_motion'] and not confirmed_camera:
        continuous_take = 'steadicam' in (plan.get('techniques') or [])
        # A fixed setup is not a request to cut to each speaker. Only treat a
        # cut as intentional when the camera path itself specifies one; the
        # transition/boundary fields describe the boundary between clips.
        path = plan.get('camera_path') or ''
        clauses = re.split(r'[，。；;,.\n]', path.lower())
        explicit_cut = any(any(word in clause for word in ('切镜', '硬切', '跳切', '切至', '切到', '反打', 'cut to', 'hard cut'))
            and not any(negative in clause for negative in ('禁止', '不得', '避免', '无需', '不', '无', 'no ', 'without '))
            for clause in clauses)
        fixed_take = plan.get('camera_move') == 'static' and not explicit_cut
        coverage = ('本镜全时段一镜到底。机位、景别与高度沿下述路径连续变化；保持主体、地标与动作相位可追踪。'
            '禁止镜内硬切、跳切、溶解、拼屏或切入下一场景。镜间转场说明只界定本镜边界，不在本次视频末尾提前生成下一镜。'
            'One uninterrupted continuous take for the entire clip. No cuts, montage, split screen, '
            'dissolves or insert of the following scene. Follow one continuous camera trajectory. '
            if continuous_take else
            '本镜为固定机位连续拍摄：机位、景别、构图和轴线全程保持，禁止镜内切镜、跳切、反打和插入单人特写。'
            '焦点变化只是镜头内部的光学移焦，不改变画面或人物位置；保持对话双方在同一画面可辨。'
            'One continuous locked-off shot; no cuts or shot-reverse-shot. Rack focus does not change the camera or framing. '
            if fixed_take else
            '按本镜规划执行长镜头或分切。连续运镜保持主运动清晰；指定分切时在动作或台词接点剪辑，保持轴线与物件归属。')
        parts.append(coverage +
            '以下机位和路径替代原稿冲突的硬切、景别或焦段描述；逐句发言人的站位、声源与口型优先；'
            + ('在既定连续构图内呈现发言人和听者，不能为了对话擅自切换机位或景别。' if continuous_take or fixed_take else
               '机位路径按规划呈现发言人，听者的反应和道具特写安排在气口。') +
            '剧本指定画外或插话时依原稿。'
            + ('本镜与上一镜连续接戏，从上一镜尾机位继续拍摄，构图变化必须在镜内完成，不在接点硬切。'
               if plan['transition'] == 'continuous' else '') +
            f'运镜={plan["camera_move"]}\n首机位={plan["camera_start"]}\n尾机位={plan["camera_end"]}\n路径={plan["camera_path"]}')
        from services.storyboard.camera_techniques import technique_instruction
        technique_ids = plan.get('techniques') or []
        # A close-up is a framing choice, not an effect that can coexist with
        # a locked two-shot by cutting away mid-take.
        suppress_closeup = (continuous_take or fixed_take) and 'expression_closeup' in technique_ids
        techniques = technique_instruction([item for item in technique_ids if not (suppress_closeup and item == 'expression_closeup')])
        if suppress_closeup:
            techniques += '\n表情表现：在既定连续构图中观察演员眉眼与反应；若景别不足以看清特写，不切镜补特写。'
        if techniques:
            parts.append('本镜采用的摄影技巧：\n' + techniques)
    elif settings['camera_motion'] and confirmed_camera:
        parts.append('按已确认故事板执行构图、机位、镜内运动与切点；相同机位持镜，人物脚位与动作依剧本推进。')
    if settings['state_continuity']:
        starts = {state['name']: state for state in plan['start_states']}
        if observed_start_states:
            # The previous actual tail is this shot's opening state. Do not append a
            # second, potentially contradictory ledger; keep planned newcomers too.
            starts.update({state['name']: state for state in observed_start_states})
        changes = [{'name': state['name'], **{key: value for key, value in state.items()
            if key != 'name' and (state['name'] not in starts or value != starts[state['name']].get(key))}}
            for state in plan['end_states']]
        end_names = {state['name'] for state in plan['end_states']}
        removed = [name for name in starts if name not in end_names]
        parts.append('严格执行首尾状态。坐到站、转身、移动和道具交接须在本镜发生，不能瞬变。'
            f'衔接={plan["transition"]}\n' + ('首态（上一镜实际尾态优先；不可见处不得猜测）：\n' if observed_start_states else '首态：\n') + state_instruction(list(starts.values())) +
            '\n尾态（未列出的字段沿用首态）：\n' + state_instruction([state for state in changes if len(state) > 1]) +
            (('\n尾态不再列入人物：' + '、'.join(removed)) if removed else ''))
    if settings['camera_motion'] or settings['state_continuity']:
        label = '接点人物与道具动作（机位以已确认故事板为准）=' if confirmed_camera else '边界动作='
        parts.append(label + plan['boundary_action'])
    return '\n'.join(parts)


async def generation_direction(scene, req, capabilities, prompt, references, *, team_id=None, confirmed_camera=False):
    """No paid calls here. Actual predecessor tail is normal reference media, not a vendor flag."""
    from schemas.video import VideoReferenceMedia
    from services.video.last_frame import last_frame_service
    from services.video.reference_media import reference_mention_syntax
    from services.storyboard.sheet_history import SHEET_ID, confirmed_sheet_url
    from services.storyboard.direction_sources import storyboard_direction_version, current_direction_version
    confirmed_camera = bool(confirmed_camera and req.generation_mode == 'reference'
        and confirmed_sheet_url(scene.metadata or {})
        and any(item.type == 'image' and item.mention_url == SHEET_ID for item in references))
    project = await Novel.get(id=scene.chapter.novel_id)
    from services.storyboard.camera_techniques import effective_settings
    settings = effective_settings(scene, settings_for(project))
    presence = (scene.metadata or {}).get('video_presence_contract') or {}
    if presence.get('instruction'):
        prompt += '\n【画面主体与接点】' + presence['instruction']
    if not enabled(settings):
        evidence = {'settings': settings} if settings['auto_audit'] or confirmed_camera else None
        if confirmed_camera:
            evidence['camera_source'] = 'confirmed_storyboard'
            evidence.update(basis='storyboard', version=storyboard_direction_version(scene))
        return prompt, references, evidence, req.first_frame_url
    _, scenes, current_facts, version = await episode_input(scene.chapter_id)
    stored = (scene.metadata or {}).get('cinematography') or {}
    index = next(i for i, s in enumerate(scenes) if s.id == scene.id)
    current = bool(stored.get('plan') and plan_is_current(stored, current_facts['shots'][index], current_facts, current_facts['shots'][index-1] if index else None))
    if not current and not confirmed_camera:
        if stored.get('plan'):
            from services.storyboard.direction_sources import changed_direction_inputs
            changes = await changed_direction_inputs(scene.chapter_id, stored.get('version'), current_facts)
            raise HTTPException(409, '运镜方案需要更新：' + '；'.join(changes) + '。请在「运镜与接戏」核对并更新规划')
        raise HTTPException(409, '请先在当前分镜的「运镜与接戏」规划或手动保存方案，也可在上方规划整集，再生成视频')
    plan = stored['plan'] if current else None
    observed_start_states = None
    first_frame = req.first_frame_url
    evidence = {'plan': plan, 'version': stored.get('version'), 'settings': settings}
    if confirmed_camera:
        evidence['camera_source'] = 'confirmed_storyboard'
        evidence.update(basis='storyboard', version=storyboard_direction_version(scene))
    # Without a written plan the continuity toggle requests the actual prior tail.
    # Explicit transitions in a current plan still determine scene boundaries.
    if settings['state_continuity'] and index and (not plan or plan['transition'] == 'continuous'):
        previous = await selected_video(scenes[index - 1])
        if not previous or not previous.url:
            raise HTTPException(409, '人物接戏已开启：请先完成上一镜视频，或使用整集顺序生成')
        rejected = (previous.metadata or {}).get('continuity_rejection')
        if isinstance(rejected, dict) and rejected.get('reason'):
            raise HTTPException(409, '上一镜所选版本已确认存在接戏错误，不能继续把错误尾帧传下去：'
                + rejected['reason'] + '。请先重新生成上一镜，或选择人工核对正确的版本。')
        audit = (previous.metadata or {}).get('continuity_audit') or {}
        if settings['auto_audit']:
            if not audit or audit.get('video_url') != previous.url or audit.get('plan_version') != current_direction_version(scenes[index-1], previous):
                raise HTTPException(409, '上一镜尚未完成有效的成片检查，请在运镜面板查看并重试')
            if audit['status'] != 'pass':
                raise HTTPException(409, '上一镜成片检查存在问题或无法确认，请查看证据并修正；也可关闭自动检查后人工接戏')
        previous_meta = previous.metadata or {}
        tail = previous_meta.get('last_frame_url') if previous_meta.get('last_frame_source') in {'provider', 'ffmpeg'} else None
        if not tail:
            tail = await last_frame_service.extract_and_store(previous.url, previous.id, team_id=team_id)
            async with project_write(project.id):
                await previous.refresh_from_db()
                previous.metadata = {**(previous.metadata or {}), 'last_frame_url': tail, 'last_frame_source': 'ffmpeg'}
                await previous.save(update_fields=['metadata'])
        evidence['previous_video_id'] = previous.id
        if audit and audit.get('video_url') == previous.url:
            observed_start_states = audit.get('end_states')
        if req.generation_mode == 'keyframes':
            first_frame = tail
        elif capabilities.max_reference_images:
            marker = 'novelvids:continuity-tail'
            # Reserve the limited reference budget for real boundary evidence. Keep other images as user data.
            prior_images = [r for r in references if r.type == 'image']
            if confirmed_camera:
                from services.storyboard.sheet_history import SHEET_ID
                if capabilities.max_reference_images < 2:
                    raise HTTPException(422, '本镜需要上一镜尾帧和已确认故事板，请选择可同时接收两张参考图的模型')
                prior_images.sort(key=lambda item: item.mention_url != SHEET_ID)
            dropped = prior_images[max(0, capabilities.max_reference_images - 1):]
            for item in dropped:
                for identity in {item.url, item.mention_url} - {None}:
                    prompt = prompt.replace(reference_mention_syntax('image', identity), '')
            references = [r for r in references if r not in dropped and r.mention_url != marker]
            references.insert(0, VideoReferenceMedia(type='image', url=tail, mention_url=marker, name='上一镜实际尾帧'))
            prompt += '\n' + reference_mention_syntax('image', marker) + '为上一镜实际尾帧（软约束）：继承姿态、位置、朝向、道具、光线、运动方向，持续动作，不重新摆拍。'
            evidence['omitted_reference_names'] = [r.name or r.mention_url or r.url for r in dropped]
        else:
            raise HTTPException(409, '当前模型没有图像参考能力，无法使用实际尾帧接戏，请切换支持图像参考的模型')
    if plan:
        prompt += '\n\n' + direction_instruction(plan, settings, observed_start_states, confirmed_camera=confirmed_camera)
    else:
        prompt += '\n【故事板运镜与接戏】已确认故事板决定本镜构图、机位、镜内运动和切点。剧本决定人物身份、服饰、发言人、原句、声源和动作因果。镜头转移时保持人物与台词归属。'
        if settings['state_continuity']:
            prompt += '\n人物转身、移动、坐站和道具交接按剧本在镜内完成，保持空间方位与视线连续。'
            if observed_start_states:
                prompt += '\n首态（上一镜实际尾态优先；不可见处不得猜测）：\n' + state_instruction(observed_start_states)
    from services.storyboard.camera_techniques import shot_preferences
    if shot_preferences(scene).notes.strip():
        label = '\n本镜导演要求（机位与切点遵循已确认故事板）：' if confirmed_camera else '\n本镜导演要求：'
        prompt += label + shot_preferences(scene).notes
    return prompt, references, evidence, first_frame
