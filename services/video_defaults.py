"""Validate and apply only video parameters, preserving all prompt/asset edits."""
from fastapi import HTTPException
from models.chapter import Chapter
from models.novel import Novel
from models.scene import Scene
from schemas.video_defaults import VideoDefaults
from services.creation_objects import project_write
from services.video.capabilities import capabilities_for_config, validate_selection
from utils.messages import localized_message


async def initialize_project_defaults(data, team_id):
    """Freeze a new project's scoped channel before any storyboard is planned."""
    from controllers.config import ai_model_config_controller
    defaults = data.get('video_generation_defaults') or {}
    identifier = data.get('video_model_config_id') or defaults.get('model_config_id')
    if identifier:
        config = await ai_model_config_controller.get_active(4, identifier, team_id=team_id)
        if defaults.get('model_config_id') and defaults['model_config_id'] != config.id:
            raise HTTPException(422, '项目视频模型与视频默认参数中的模型不一致')
    else:
        config = await ai_model_config_controller.find_active_default(4, team_id=team_id)
    if config is None:
        return data
    caps = capabilities_for_config(config)
    defaults = defaults or dict(model_config_id=config.id,
        resolution=next((value for value in caps.resolutions if value.casefold() == (data.get('resolution') or '').casefold()), caps.default_resolution),
        aspect_ratio=data.get('aspect_ratio') if data.get('aspect_ratio') in caps.aspect_ratios else caps.default_aspect_ratio,
        return_last_frame=False, auto_enhancement=None)
    await validate_defaults(VideoDefaults.model_validate(defaults), team_id)
    maximum = min(data.get('shot_duration_max', 15), caps.duration_max)
    if maximum < caps.duration_min:
        raise HTTPException(422, '单分镜最长时长低于所选模型支持的最短时长')
    return {**data, 'video_model_config_id': config.id, 'video_generation_defaults': defaults,
            'resolution': defaults['resolution'], 'aspect_ratio': defaults['aspect_ratio'], 'shot_duration_max': maximum}


async def validate_defaults(settings: VideoDefaults, team_id):
    from controllers.config import ai_model_config_controller
    config = await ai_model_config_controller.get_active(4, settings.model_config_id, team_id=team_id)
    caps = capabilities_for_config(config)
    validate_selection(caps, generation_mode='reference', resolution=settings.resolution,
        aspect_ratio=settings.aspect_ratio, duration=caps.duration_min, return_last_frame=settings.return_last_frame,
        output_format=settings.output_format, generate_audio=None)
    if settings.auto_enhancement:
        from services.video_enhancement.contract import RESOLUTION_SHORT_SIDE, resolution_short_side
        if (resolution_short_side(settings.resolution) or 0) >= RESOLUTION_SHORT_SIDE[settings.auto_enhancement.resolution]:
            raise HTTPException(422, localized_message('自动高清化目标必须高于生成分辨率'))
        from services.video_enhancement.automatic import enhancement_snapshot
        await enhancement_snapshot(settings.auto_enhancement, team_id)
    if settings.auto_audio_enhancement:
        from services.seed_audio.audio_enhancement import audio_enhancement_snapshot
        await audio_enhancement_snapshot(settings.auto_audio_enhancement, team_id)
    return config


async def apply_defaults(novel_id, request, ctx):
    from auth.deps import ensure_novel_access, require_roles
    await require_roles('admin', 'creator')(ctx)
    await ensure_novel_access(novel_id, ctx)
    novel = await Novel.get(id=novel_id)
    if not await Chapter.filter(id=request.chapter_id, novel_id=novel_id).exists():
        raise HTTPException(404, localized_message('章节不存在'))
    config = await validate_defaults(request.settings, novel.team_id)
    value = request.settings.model_dump(mode='json')
    async with project_write(novel_id) as db:
        scenes = await Scene.filter(chapter_id=request.chapter_id).using_db(db).select_for_update()
        caps = capabilities_for_config(config)
        for scene in scenes:
            mode = (scene.metadata or {}).get('video_generation_mode', 'reference')
            validate_selection(caps, generation_mode=mode, resolution=value['resolution'],
                aspect_ratio=value['aspect_ratio'], duration=caps.duration_min,
                return_last_frame=value['return_last_frame'], output_format=value.get('output_format'), generate_audio=None)
        for scene in scenes:
            scene.metadata = {
                **(scene.metadata or {}),
                'video_model_config_id': value['model_config_id'],
                'video_resolution': value['resolution'],
                'video_aspect_ratio': value['aspect_ratio'],
                'video_output_format': value.get('output_format'),
                'return_last_frame': value['return_last_frame'],
                'auto_enhancement': value['auto_enhancement'],
                'auto_audio_enhancement': value.get('auto_audio_enhancement'),
            }
            await scene.save(using_db=db, update_fields=['metadata', 'updated_at'])
        if request.remember:
            await Novel.filter(id=novel_id).using_db(db).update(video_generation_defaults=value,
                video_model_config_id=value['model_config_id'])
    return {'settings': value, 'scene_count': len(scenes), 'remembered': request.remember}
