"""Optimize the selected shot's text with the selected video model's installed skill."""
from pathlib import Path

from fastapi import HTTPException

from config import settings
from controllers.config import ai_model_config_controller
from models.ai_task import AiTask
from models.scene import Scene
from schemas.agent_workflow import CompletePrompt
from services.ai_task_executor import BaseTaskHandler, ai_task_executor
from services.creation_agent.plan_sources import fingerprint
from services.creation_agent.skill_execution import current_execution, prepare_workflow
from services.creation_agent.video_optimizer import (
    _default_fallback_root,
    optimizer_instructions,
    snapshot_optimizer,
)
from services.creation_objects import project_write
from utils.enums import AiTaskTypeEnum, TaskStatusEnum
from utils.messages import localized_message


async def resolve_prompt_optimizer(model_id, ctx):
    model = await ai_model_config_controller.get_active(AiTaskTypeEnum.video, model_id, team_id=ctx.team_id)
    optimizer = snapshot_optimizer(
        model.video_model_type,
        Path(settings.CREATION_AGENT_OPTIONAL_SKILLS_PATH),
        model.model or model.name,
        _default_fallback_root(),
    )
    from services.video.capabilities import capabilities_for_config
    optimizer = {**optimizer, 'model_config_id': model.id,
                 'model_capabilities': capabilities_for_config(model).public_dict()}
    return model, optimizer


async def submit_prompt_optimization(scene_id, body, ctx):
    scene = await Scene.get_or_none(id=scene_id).select_related("chapter")
    if not scene:
        raise HTTPException(404, localized_message("分镜不存在"))
    model, optimizer = await resolve_prompt_optimizer(body.model_config_id, ctx)
    if optimizer["mode"] != "optimize":
        raise HTTPException(422, localized_message("当前视频模型尚未安装提示词优化技能"))
    facts = body.model_dump(exclude={"model_config_id"}, exclude_none=True)
    if model.video_model_type == 'happywan':
        facts['optimization_revision'] = 'happywan-director-v1'
    await scene.chapter.fetch_related('novel')
    from services.storyboard.camera_techniques import effective_settings, shot_preferences
    from services.storyboard.cinematography import settings_for
    facts['camera_direction'] = {'settings': effective_settings(scene, settings_for(scene.chapter.novel)),
        'shot_preferences': shot_preferences(scene).model_dump(),
        'storyboard_rule': 'Confirmed storyboard owns in-shot framing and cuts. Keep scripted identities, positions, words and voice ownership.'}
    from services.storyboard.speech_tracks import confirmed_speech, speaker_coverage
    turns = confirmed_speech(scene.prompt_params, facts['generic_prompt'])
    if turns:
        facts['scripted_speech_turns'] = turns
        facts['speaker_coverage'] = speaker_coverage(turns)
        facts['dialogue_format'] = ('For models without a native dialogue section or <d> protocol, keep each supplied '
            'spoken line on its own line, in order: 0s-2s: @{actor}: exact words. Use the original time range, '
            'speaker and words. Keep delivery and camera directions outside the spoken text.')
    if model.video_model_type == 'minimax_h3':
        from services.storyboard.h3_contract import numbered_optimization_facts
        from services.video.capabilities import capabilities_for_config
        await scene.chapter.fetch_related('novel')
        facts = await numbered_optimization_facts(facts, capabilities_for_config(model), scene.chapter.novel, scene)
    from services.storyboard.cinematic_realism import SEEDANCE_MODELS, craft_context, optimization_revision as craft_revision
    if model.video_model_type in SEEDANCE_MODELS:
        await scene.chapter.fetch_related('novel')
        facts['cinematic_realism'] = craft_context(scene.chapter.novel, scene)
        facts['optimization_revision'] = craft_revision(scene.chapter.novel.style_key, scene.chapter.novel.custom_style_prompt)
    from services.storyboard.sd25_direction import MODELS, context_for_scene
    if model.video_model_type in MODELS:
        await scene.chapter.fetch_related('novel')
        facts['sd25_direction'] = context_for_scene(scene.chapter.novel, scene, facts['generic_prompt'])
        facts['optimization_revision'] = facts['sd25_direction']['revision']
    if model.video_model_type == 'muse_video':
        from services.storyboard.muse_contract import REVISION, validate_selection, context_for_scene
        from services.video.capabilities import capabilities_for_config
        validate_selection(facts, capabilities_for_config(model))
        if scene.duration > optimizer['model_capabilities']['duration_max']:
            raise HTTPException(422, f'本镜原时长 {scene.duration:g} 秒超过 Muse 上限，请先按动作与对白拆镜；不自动截成10秒')
        facts['optimization_revision'] = REVISION
        facts['muse_context'] = await context_for_scene(scene, facts['generic_prompt'])
    facts["selected_model_type"] = model.video_model_type
    facts['model_capabilities'] = optimizer['model_capabilities']
    facts["asset_reference_policy"] = "preserve-markers-v1"
    from services.storyboard.blocking_reference import blocking_source
    from prompts.storyboard_sheet_binding import blocking_rules
    if body.generation_mode == "reference" and blocking_source(scene.id, scene.metadata, scene.prompt_params):
        rules = blocking_rules((scene.metadata or {}).get("prompt_language", "zh"))
        facts["blocking_guidance"] = rules.get(model.video_model_type, rules["general"])["line"].replace("{image}", localized_message("空间定位图"))
    params = await prepare_workflow(dict(operation="optimize_video_prompt", novel_id=scene.chapter.novel_id,
        chapter_id=scene.chapter_id, scene_id=scene.id, team_id=ctx.team_id, user_id=ctx.user.id if ctx.user else None,
        video_optimizer=optimizer, prompt_inputs=facts))
    key = fingerprint([facts, optimizer, params["prompt_language"], params["team_id"], params["user_id"]])
    async with project_write(scene.chapter.novel_id) as db:
        await scene.refresh_from_db(using_db=db)
        data = dict(scene.prompt_params or {})
        tasks = dict(data.get("video_prompt_tasks") or {})
        prior = tasks.get(model.video_model_type, {})
        if prior.get("key") == key:
            task = await AiTask.get_or_none(id=prior["id"]).using_db(db)
            if task and task.status not in {TaskStatusEnum.cancelled, TaskStatusEnum.failed}:
                return task
        task = await ai_task_executor.submit(AiTaskTypeEnum.prompt_optimization, params, db_connection=db)
        tasks[model.video_model_type] = {"id": str(task.id), "key": key}
        scene.prompt_params = {**data, "video_prompt_tasks": tasks}
        await scene.save(update_fields=["prompt_params"], using_db=db)
        return task


class PromptOptimizationHandler(BaseTaskHandler):
    async def execute(self, params):
        if params.get('operation') == 'plan_cinematography':
            from services.storyboard.cinematography import run_direction
            return await run_direction(params)
        if params.get('operation') == 'audit_cinematography':
            from services.storyboard.continuity_audit import run_audit
            return await run_audit(params)
        if params.get("operation") == "optimize_chapter_prompts":
            from services.storyboard.prompt_batch import run_batch
            return await run_batch(params)
        optimizer = params["video_optimizer"]
        from prompts.video_optimizer import (
            finalize_model_prompt, strip_skill_self_update_notice, validate_asset_markers, validate_media_numbers,
        )
        async def validate(draft):
            prompt = strip_skill_self_update_notice(draft.prompt)
            validate_asset_markers(prompt, params['prompt_inputs']['generic_prompt'])
            from services.storyboard.speech_tracks import validate_portable_dialogue
            validate_portable_dialogue(prompt, params['prompt_inputs'].get('scripted_speech_turns'), optimizer['model_type'])
            validate_media_numbers(prompt, params['prompt_inputs'], optimizer['model_type'])
            if optimizer['model_type'] == 'seedance_2_5':
                from services.storyboard.sd25_direction import validate_optimized_speech
                validate_optimized_speech(prompt, params['prompt_inputs'])
            if optimizer['model_type'] == 'muse_video':
                from services.storyboard.muse_contract import validate_prompt
                validate_prompt(prompt, params['prompt_inputs'])
        facts = params['prompt_inputs']
        if (optimizer['model_type'] == 'minimax_h3' and facts.get('generation_mode') == 'reference'
                and (facts.get('h3_delivery') or {}).get('speech')):
            from services.storyboard.h3_direction import DIRECTION_BRIEF, SpokenShotDirection, render_spoken_direction

            async def validate_direction(direction):
                await validate(CompletePrompt(prompt=render_spoken_direction(direction, facts)))

            direction = await current_execution.get().generate('video', facts, SpokenShotDirection,
                additional_instructions=optimizer_instructions(optimizer) + '\n' + DIRECTION_BRIEF,
                output_validator=validate_direction)
            draft = CompletePrompt(prompt=render_spoken_direction(direction, facts))
        else:
            draft = await current_execution.get().generate("video", facts, CompletePrompt,
                additional_instructions=optimizer_instructions(optimizer), output_validator=validate)
        await validate(draft)
        cleaned_prompt = strip_skill_self_update_notice(draft.prompt)
        if not cleaned_prompt:
            raise ValueError(localized_message("模型未返回提示词"))
        cleaned_prompt = finalize_model_prompt(cleaned_prompt, optimizer['model_type'])
        return {"scene_id": params["scene_id"], "model_type": optimizer["model_type"], "prompt": cleaned_prompt}
