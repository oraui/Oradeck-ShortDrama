"""Independent shot direction, with optimistic edits and inherited boundary evidence."""
from fastapi import HTTPException

from models.ai_task import AiTask
from models.scene import Scene
from schemas.cinematography import EpisodeDirection, ShotDirection
from services.creation_agent.plan_sources import fingerprint
from services.creation_objects import project_write
from services.storyboard.camera_techniques import effective_settings, shot_preferences
from services.storyboard.direction_sources import plan_is_current, plan_source
from utils.enums import AiTaskTypeEnum


def edit_version(scene, facts, index):
    return fingerprint([facts['shots'][index], facts['settings'], scene.metadata.get('cinematography'),
        facts['shots'][index - 1] if index else None])


async def shot_context(scene_id):
    from services.storyboard.cinematography import episode_input
    scene = await Scene.get_or_none(id=scene_id)
    if scene is None:
        raise HTTPException(404, '分镜不存在')
    chapter, scenes, facts, version = await episode_input(scene.chapter_id)
    index = next(i for i, row in enumerate(scenes) if row.id == scene_id)
    return chapter, scenes, facts, version, index


def predecessor_for(scenes, facts, index):
    if not index:
        return None
    previous = scenes[index - 1]
    stored = (previous.metadata or {}).get('cinematography') or {}
    if stored.get('plan') and plan_is_current(stored, facts['shots'][index - 1], facts,
            facts['shots'][index - 2] if index > 1 else None):
        return ShotDirection.model_validate(stored['plan'])
    return None


def single_facts(scene, facts, index):
    return {**facts, 'settings': effective_settings(scene, facts['settings']),
        'shots': [facts['shots'][index]], 'neighboring_script': facts['shots'][max(0, index - 1):index + 2],
        'known_assets': [asset for shot in facts['shots'] for asset in shot.get('assets', [])]}


def unconfirm_previous_board(metadata):
    from services.storyboard.sheet_history import preview_sheet_metadata
    from uuid import uuid4
    sheet = metadata.get('storyboard_sheet')
    return preview_sheet_metadata(metadata, {**sheet, 'revision': str(uuid4())}) if sheet else metadata


async def retain_successor_boundary(scenes, facts, index):
    """Record the existing boundary for legacy plans before an isolated edit."""
    if index + 1 >= len(scenes):
        return
    successor = scenes[index + 1]
    stored = (successor.metadata or {}).get('cinematography') or {}
    if stored.get('plan', {}).get('transition') == 'continuous' and 'previous_boundary' not in stored:
        successor.metadata = {**successor.metadata, 'cinematography': {
            **stored, 'previous_boundary': fingerprint(facts['shots'][index].get('direction_boundary'))}}
        await successor.save(update_fields=['metadata'])


async def save_shot_direction(scene_id, body):
    from services.storyboard.cinematography import scene_input, validate_direction
    chapter, _, _, _, _ = await shot_context(scene_id)
    async with project_write(chapter.novel_id):
        _, scenes, facts, version, index = await shot_context(scene_id)
        scene = scenes[index]
        if edit_version(scene, facts, index) != body.source_version:
            raise HTTPException(409, '本镜或相邻接点已被修改，请刷新方案后重新保存')
        preferences = body.preferences.model_dump(exclude_defaults=True)
        prior = (scene.metadata or {}).get('cinematography') or {}
        changed = preferences != (scene.metadata or {}).get('direction_preferences', {})
        metadata = {**scene.metadata, 'direction_preferences': preferences}
        scene.metadata = metadata
        facts['shots'][index] = scene_input(scene)
        if body.plan is not None:
            plan = body.plan.model_copy(deep=True)
            if plan.sequence != scene.sequence:
                raise HTTPException(422, '只能修改当前分镜的方案')
            if body.preferences.techniques:
                plan.techniques = list(dict.fromkeys(body.preferences.techniques))
            scoped = single_facts(scene, facts, index)
            validate_direction(EpisodeDirection(movement_arc='本镜手动方案', shots=[plan]), scoped,
                predecessor=predecessor_for(scenes, facts, index))
            changed = changed or plan.model_dump() != prior.get('plan')
            await retain_successor_boundary(scenes, facts, index)
            metadata['cinematography'] = {
                'version': fingerprint([version, plan.model_dump()]), **plan_source(facts['shots'][index], facts, facts['shots'][index-1] if index else None),
                'origin': 'manual', 'plan': plan.model_dump(), 'movement_arc': prior.get('movement_arc', '')}
        if changed:
            metadata = unconfirm_previous_board(metadata)
        scene.metadata = metadata
        await scene.save(update_fields=['metadata', 'updated_at'])


async def submit_shot_direction(scene_id, ctx):
    from services.ai_task_executor import ai_task_executor
    from services.creation_agent.skill_execution import prepare_workflow
    from services.storyboard.cinematography import direction_skill, enabled
    chapter, scenes, facts, version, index = await shot_context(scene_id)
    scene = scenes[index]
    if not enabled(effective_settings(scene, facts['settings'])):
        raise HTTPException(422, '请先开启本镜运镜或人物接戏并保存')
    predecessor = predecessor_for(scenes, facts, index)
    params = await prepare_workflow(dict(operation='plan_cinematography', novel_id=chapter.novel_id,
        chapter_id=chapter.id, scene_id=scene_id, sequence=scene.sequence, team_id=ctx.team_id,
        user_id=ctx.user.id if ctx.user else None, direction_input=single_facts(scene, facts, index),
        direction_version=version, edit_version=edit_version(scene, facts, index), direction_skill=direction_skill(),
        predecessor=predecessor.model_dump() if predecessor else None))
    async with project_write(chapter.novel_id) as db:
        _, current, current_facts, _, i = await shot_context(scene_id)
        if edit_version(current[i], current_facts, i) != params['edit_version']:
            raise HTTPException(409, '本镜规划依据已改变，请刷新后重试')
        for task in await AiTask.filter(task_type=AiTaskTypeEnum.prompt_optimization, status__in=[1, 2, 6]).using_db(db):
            saved = task.request_params or {}
            if saved.get('scene_id') == scene_id and saved.get('operation') == 'plan_cinematography':
                return task
        return await ai_task_executor.submit(AiTaskTypeEnum.prompt_optimization, params, db_connection=db)


async def run_shot_direction(params):
    from services.creation_agent.operation_receipts import execute_step
    from services.storyboard.cinematography import generate_direction
    predecessor = ShotDirection.model_validate(params['predecessor']) if params.get('predecessor') else None
    result = await generate_direction(params['direction_input'], skill=params['direction_skill'], predecessor=predecessor)

    async def save():
        async with project_write(params['novel_id']):
            _, scenes, facts, version, index = await shot_context(params['scene_id'])
            scene = scenes[index]
            if edit_version(scene, facts, index) != params['edit_version']:
                raise ValueError('本镜规划期间剧情、设置或接点已改变，候选已保留，请刷新后重新规划本镜')
            metadata = unconfirm_previous_board(dict(scene.metadata or {}))
            await retain_successor_boundary(scenes, facts, index)
            metadata['cinematography'] = {
                'version': fingerprint([version, result.shots[0].model_dump()]), **plan_source(facts['shots'][index], facts, facts['shots'][index-1] if index else None),
                'origin': 'shot', 'movement_arc': result.movement_arc, 'plan': result.shots[0].model_dump(),
                'task_id': params['task_id']}
            scene.metadata = metadata
            await scene.save(update_fields=['metadata', 'updated_at'])
            return {'planned': 1, 'total': 1, 'scene_id': scene.id, 'sequence': scene.sequence}

    return await execute_step(params['task_id'], 'save:shot-direction', save, atomic=True)
