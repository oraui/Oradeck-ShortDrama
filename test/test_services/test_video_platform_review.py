"""A platform review receipt is not a reason to submit and pay for another video."""
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi import HTTPException

from controllers.video import video_controller
from models.video import Video
from models.ai_task import AiTask
from models.scene import Scene
from schemas.video import VideoGenerateRequest
from services.creation_agent.video_jobs import submit_video
from services.video import get_generator
from test.test_services.test_video_prompt_budget import grok_config
from test.test_services.test_skill_workflow import enabled_project


async def test_exact_failed_null_error_review_payload_keeps_trace_and_uncertainty(monkeypatch):
    config = await grok_config()
    payload = {'id': 'canonical-receipt-123', 'object': 'video', 'model': 'nv-test', 'status': 'failed',
        'progress': 0, 'error': None, 'metadata': None, 'billing_status': 'review'}
    generator = get_generator(config)
    monkeypatch.setattr(generator, '_request', AsyncMock(return_value=payload))
    result = await generator.query('req-original-key')
    assert result['status'].value == 4
    meta = result['metadata']
    assert meta['platform_submission_review'] and meta['submission_uncertain']
    assert meta['platform_request_id'] == 'canonical-receipt-123'
    assert 'PlatformSubmissionReview' in meta['error']
    assert 'Request id: canonical-receipt-123' in meta['error']
    assert '请勿重复生成' in meta['error'] and '检查生成内容' not in meta['error']


async def test_unknown_submission_keeps_post_diagnostic_and_queries_without_second_post(monkeypatch):
    config = await grok_config()
    generator = get_generator(config)
    seen = []
    async def send(_transport, request):
        seen.append(request)
        if request.method == 'POST':
            return httpx.Response(502, json={'error': {'code': 'upstream_unavailable', 'message': '渠道提交未确认'}},
                headers={'X-Request-Id': 'receipt-post-123'})
        return httpx.Response(200, json={'id':'receipt-post-123','status':'failed','error':None,'metadata':None,'billing_status':'review'})
    with patch.object(httpx.AsyncHTTPTransport, 'handle_async_request', send):
        task_id = await generator.submit('人物沿桌边行走，不生成字幕', duration=6, platform_request_key='same-key')
        assert task_id == 'req-same-key'
        diagnostic = generator.submission_diagnostic
        assert diagnostic['submission_http_status'] == 502
        assert 'receipt-post-123' in diagnostic['submission_error']
        assert diagnostic['submission_uncertain']
        await generator.query(task_id)
        assert [request.method for request in seen] == ['POST', 'GET']


async def test_review_can_recheck_same_task_and_unlock_when_platform_confirms_rejection(monkeypatch):
    project, chapter, _ = await enabled_project()
    config = await grok_config()
    scene = await Scene.create(chapter=chapter, sequence=1, prompt='原始分镜', duration=6)
    video = await Video.create(scene=scene, model_type=1, status=4, external_task_id='req-same-key', metadata={
        'model_config_id':config.id, 'platform_submission_review':True, 'submission_uncertain':True,
        'error':'原请求待核对', 'duration':6})
    send = AsyncMock(return_value={'id':'receipt-post-123','status':'failed','billing_status':'rejected',
        'error':None, 'metadata':None})
    monkeypatch.setattr('services.video.unified.UnifiedVideoGenerator._request', send)
    assert (await video_controller.query_status(video.id)).metadata['platform_submission_review']
    send.assert_not_awaited()
    result = await video_controller.query_status(video.id, recheck=True)
    assert result.id == video.id and result.external_task_id == 'req-same-key'
    assert not result.metadata['platform_submission_review'] and not result.metadata['submission_uncertain']
    assert 'PlatformVideoFailedWithoutDetails' in result.metadata['error']
    assert 'receipt-post-123' in result.metadata['error']
    assert await Video.all().count() == 1
    await scene.refresh_from_db()
    assert scene.prompt == '原始分镜'
    send.assert_awaited_once_with('GET', task_id='req-same-key', refresh=False)


async def test_duplicate_review_generation_is_blocked_before_another_task_or_platform_call(monkeypatch):
    _, chapter, _ = await enabled_project()
    config = await grok_config()
    scene = await Scene.create(chapter=chapter, sequence=1, prompt='原始分镜', duration=6)
    await Video.create(scene=scene, model_type=1, status=4, metadata={
        'platform_submission_review':True,'model_config_id':config.id,'error':'请勿重复生成 Request id: review-123'})
    before = await AiTask.all().count()
    monkeypatch.setattr('controllers.config.ai_model_config_controller.get_active', AsyncMock(return_value=config))
    with pytest.raises(HTTPException) as rejected:
        await submit_video(VideoGenerateRequest(scene_id=scene.id, model_config_id=config.id, duration=6))
    assert rejected.value.status_code == 409 and 'review-123' in rejected.value.detail
    assert await AiTask.all().count() == before and await Video.all().count() == 1
