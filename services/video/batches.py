"""Persist sequential video submissions using the existing task recovery worker."""

from uuid import UUID, uuid5

from fastapi import HTTPException
from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from models.scene import Scene
from models.video import Video
from schemas.video import VideoGenerateRequest, VideoReferenceMedia
from services.creation_objects import project_write
from services.creation_agent.operation_receipts import execute_step
from services.creation_agent.skill_execution import current_execution
from services.media_tasks import prepare_media_task
from services.creation_agent.submissions import submit_once
from services.creation_agent.waiting import WaitingForDependencies


async def latest_batch(chapter_id):
    for task in await AiTask.filter(task_type=4, status__in=[1, 2, 6]).order_by('-created_at'):
        if task.request_params.get('operation') == 'video_batch' and task.request_params.get('chapter_id') == chapter_id:
            return task
    return None


async def submit_batch(request, *, media_base_url='', team_id=None, user_id=None):
    ids = [item.scene_id for item in request.requests]
    scenes = await Scene.filter(id__in=ids).order_by('sequence').prefetch_related('chapter')
    if len(scenes) != len(ids) or len({s.chapter_id for s in scenes}) != 1:
        raise HTTPException(422, '连续生成必须选择同一集的不重复分镜')
    if len({item.return_last_frame for item in request.requests}) != 1:
        raise HTTPException(422, '同一批次必须使用相同的尾帧衔接设置')
    chapter_id = scenes[0].chapter_id
    from models.novel import Novel
    from services.storyboard.cinematography import settings_for
    direction_settings = settings_for(await Novel.get(id=scenes[0].chapter.novel_id))
    from services.storyboard.camera_techniques import effective_settings, shot_preferences
    params = await prepare_media_task({'operation': 'video_batch', 'novel_id': scenes[0].chapter.novel_id,
        'chapter_id': chapter_id, 'team_id': team_id, 'user_id': user_id, 'media_base_url': media_base_url,
        'direction_settings': direction_settings,
        'shot_direction_settings': {str(scene.id): effective_settings(scene, direction_settings) for scene in scenes},
        'shot_direction_preferences': {str(scene.id): shot_preferences(scene).model_dump() for scene in scenes},
        'batch_requests': [next(item for item in request.requests if item.scene_id == scene.id).model_dump(mode='json') for scene in scenes]})
    async with project_write(params['novel_id']) as connection:
        active = await latest_batch(chapter_id)
        if active:
            return active
        async def create(connection):
            return await AiTask.create(task_type=4, status=6, stage='queued', request_params=params, using_db=connection)
        return await submit_once(4, params, create)


def require_continuity(video, next_scene_id):
    metadata = video.metadata or {}
    if video.status != 3 or not video.url:
        raise ValueError(metadata.get('error') or '分镜视频未完成，后续未提交')
    if next_scene_id is None:
        return
    reference = metadata.get('last_frame_reference') or {}
    if (not metadata.get('last_frame_url') or metadata.get('last_frame_extraction_error')
        or metadata.get('last_frame_propagation_error')
        or metadata.get('last_frame_source') not in {'provider', 'ffmpeg'}
        or metadata.get('last_frame_injected_scene_id') != next_scene_id
        or reference.get('url') != metadata['last_frame_url']
        or not metadata.get('last_frame_prompt_instruction')):
        raise ValueError('上一镜头尾帧衔接未完成，后续未提交')


class VideoBatchHandler:
    async def execute(self, params):
        sequential = params.get('direction_settings', {}).get('state_continuity') or any(
            value.get('state_continuity') for value in params.get('shot_direction_settings', {}).values())
        if not sequential and not any(item.get('return_last_frame') for item in params['batch_requests']):
            return await self.execute_independent(params)
        from services.creation_agent.video_jobs import submit_video
        execution = current_execution.get()
        requests = params['batch_requests']
        videos = []
        for index, raw in enumerate(requests):
            if execution:
                await execution.before_request()
            else:
                from services.media_tasks import check_media_task
                await check_media_task(params)
            req = VideoGenerateRequest.model_validate(raw)
            request_id = uuid5(UUID(params['task_id']), f'video:{req.scene_id}')
            key = 'submit:' + str(request_id)
            receipt = await AgentOperation.get_or_none(task_id=params['task_id'], key=key, state='completed')
            if receipt is None:
                if 'direction_settings' in params:
                    from models.novel import Novel
                    from services.storyboard.cinematography import settings_for
                    if settings_for(await Novel.get(id=params['novel_id'])) != params['direction_settings']:
                        raise ValueError('运镜或接戏开关已改变，队列已停止；请按新设置重新提交')
                scene = await Scene.get(id=req.scene_id)
                if str(scene.id) in params.get('shot_direction_preferences', {}):
                    from services.storyboard.camera_techniques import shot_preferences
                    if shot_preferences(scene).model_dump() != params['shot_direction_preferences'][str(scene.id)]:
                        raise ValueError('本镜运镜或接戏选择已改变，队列已停止，请按新设置重新提交')
                scene_meta = scene.metadata if isinstance(scene.metadata, dict) else {}
                references = list(req.reference_media)
                if req.generation_mode == 'keyframes':
                    stored_tail = scene_meta.get('previous_scene_last_frame_reference')
                    if isinstance(stored_tail, dict) and isinstance(stored_tail.get('url'), str) and stored_tail['url']:
                        if scene_meta.get('first_frame_source') != 'manual':
                            req = req.model_copy(update={'first_frame_url': stored_tail['url']})
                for item in scene_meta.get('video_reference_media', []):
                    if not isinstance(item, dict) or item.get('source') != 'previous_scene_last_frame':
                        continue
                    reference = VideoReferenceMedia.model_validate({k:v for k,v in item.items() if k in VideoReferenceMedia.model_fields})
                    if req.generation_mode == 'keyframes':
                        if scene_meta.get('first_frame_source') != 'manual':
                            req = req.model_copy(update={'first_frame_url': reference.url})
                        continue
                    if not any((value.mention_url or value.url) == (reference.mention_url or reference.url) for value in references):
                        references.append(reference)
                req = req.model_copy(update={'request_id': request_id, 'reference_media': references})
                async def submit():
                    video = await submit_video(req, media_base_url=params.get('media_base_url', ''),
                        team_id=params.get('team_id'), user_id=params.get('user_id'))
                    return {'video_id': video.id, 'task_id': video.metadata['agent_run_id']}
                result = await execute_step(params['task_id'], key, submit, atomic=True)
            else:
                result = receipt.result
            video = await Video.get(id=result['video_id'])
            videos.append(video.id)
            await AiTask.filter(id=params['task_id']).update(progress=round(index / len(requests) * 100),
                response_data={'video_ids': videos, 'completed_count': index, 'total': len(requests)})
            if video.status in {1, 2, 6}:
                raise WaitingForDependencies()
            if video.status != 3 or not video.url:
                raise ValueError('上一镜生成失败，接戏队列已停止；已有视频仍保留')
            if params.get('direction_settings', {}).get('auto_audit'):
                from services.storyboard.continuity_audit import queue_auto_audit
                task = await queue_auto_audit(video)
                if not task:
                    raise ValueError('成片检查未能排队，请在运镜面板查看原因')
                if task.status in {1, 2, 6}:
                    raise WaitingForDependencies()
                await video.refresh_from_db()
                audit = (video.metadata or {}).get('continuity_audit') or {}
                if task.status != 3 or audit.get('status') != 'pass':
                    raise ValueError('上一镜成片检查存在问题或无法确认，接戏队列已停止；请查看运镜面板的证据与建议')
            settings = params.get('shot_direction_settings', {}).get(str(req.scene_id), params.get('direction_settings', {}))
            if raw.get('return_last_frame') and not settings.get('state_continuity'):
                require_continuity(video, requests[index + 1]['scene_id'] if index + 1 < len(requests) else None)
        await AiTask.filter(id=params['task_id']).update(progress=100)
        return {'video_ids': videos, 'completed_count': len(requests), 'total': len(requests)}

    async def execute_independent(self, params):
        from services.creation_agent.video_jobs import submit_video
        from services.media_tasks import check_media_task
        videos, failures = [], []
        for raw in params['batch_requests']:
            await check_media_task(params)
            req = VideoGenerateRequest.model_validate(raw)
            identifier = uuid5(UUID(params['task_id']), f'video:{req.scene_id}')
            req = req.model_copy(update={'request_id': identifier})

            async def submit():
                try:
                    video = await submit_video(req, media_base_url=params.get('media_base_url', ''),
                        team_id=params.get('team_id'), user_id=params.get('user_id'))
                    return {'video_id': video.id, 'task_id': video.metadata['agent_run_id']}
                except (HTTPException, ValueError) as error:
                    return {'scene_id': req.scene_id, 'error': str(getattr(error, 'detail', error))}

            receipt = await execute_step(params['task_id'], 'submit:' + str(identifier), submit, atomic=True)
            if receipt.get('error'):
                failures.append(receipt)
            else:
                videos.append(await Video.get(id=receipt['video_id']))
        finished = [video for video in videos if video.status in {3, 4, 5}]
        result = {'video_ids': [video.id for video in videos], 'total': len(params['batch_requests']),
            'completed_count': sum(video.status == 3 for video in videos),
            'failed_count': len(failures) + sum(video.status in {4, 5} for video in videos), 'errors': failures}
        await AiTask.filter(id=params['task_id']).update(response_data=result,
            progress=round((len(finished) + len(failures)) / result['total'] * 100))
        if len(finished) != len(videos):
            raise WaitingForDependencies()
        return result
