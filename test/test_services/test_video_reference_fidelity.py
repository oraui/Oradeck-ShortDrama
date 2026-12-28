from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from controllers.video import video_controller
from models.asset import Asset
from models.scene import Scene
from models.video import Video
from models.ai_task import AiTask
from schemas.video import VideoGenerateRequest, VideoOut
from schemas.ai_task import AiTaskOut
from services.video.capabilities import capabilities_for
from test.test_services.test_video_prompt_budget import grok_config
from test.test_services.test_skill_workflow import enabled_project
from utils.messages import public_generation_error


async def scene_and_config(monkeypatch, model_type):
    _, chapter, _ = await enabled_project()
    config = await grok_config()
    config.video_model_type = model_type
    if model_type == 'minimax_h3':
        config.processing_options = {'video_capabilities': capabilities_for('minimax_h3', 'novelvids').public_dict()}
    await config.save()
    names = ['场景', '管家', '银锭', '拂尘', '白衣主角', '徒弟', '铜锣', '木匣']
    scene = await Scene.create(chapter=chapter, sequence=1, duration=6,
        prompt='；'.join('@{' + name + '}' for name in names), metadata={'video_prompt_model': model_type, 'prompt_language': 'zh'})
    for index, name in enumerate(names):
        asset = await Asset.create(novel_id=chapter.novel_id, canonical_name=name, asset_type=1,
            main_image=f'https://cdn.example.test/design-{index}.png', description=f'{name}旧外观文字')
        await scene.assets.add(asset)
    monkeypatch.setattr('controllers.config.ai_model_config_controller.get_active', AsyncMock(return_value=config))
    send = AsyncMock(return_value={'id':'mock-submitted-video'})
    monkeypatch.setattr('services.video.unified.UnifiedVideoGenerator._request', send)
    # This test covers binding order; platform media transfer has its own tests.
    monkeypatch.setattr('services.video.public_media.PublicMediaResolver.resolve', AsyncMock(side_effect=lambda source: source))
    return scene, config, names, send


async def test_minimax_submission_preserves_all_eight_actual_asset_images_and_binding_order(monkeypatch):
    scene, config, names, send = await scene_and_config(monkeypatch, 'minimax_h3')
    video = await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id, model_config_id=config.id,
        duration=6, generate_audio=False))
    assert send.call_args is not None, video.metadata.get('error')
    payload = send.call_args.kwargs['payload']
    assert video.external_task_id == 'mock-submitted-video'
    assert [ref['url'] for ref in payload['references']] == [f'https://cdn.example.test/design-{i}.png' for i in range(8)]
    assert [row['assets'] for row in video.metadata['reference_asset_manifest']] == [[name] for name in names]
    assert video.metadata['input_image_count'] == 8
    for i in range(1,9):
        assert f'@image{i}' in payload['prompt']
    assert '覆盖旧文字中的冲突外观' in payload['prompt'] and '禁止卡通化或Q版化' in payload['prompt']
    await scene.refresh_from_db()
    assert '参考图保真' not in scene.prompt


async def test_grok_does_not_silently_drop_character_images_and_submit_only_the_first_scene_image(monkeypatch):
    scene, config, _, send = await scene_and_config(monkeypatch, 'grok_imagine_video_1_5')
    with pytest.raises(HTTPException) as error:
        await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id, model_config_id=config.id,
            duration=6, generate_audio=False))
    assert error.value.status_code == 422 and '多份独立素材' in error.value.detail
    assert 'MiniMax H3' in error.value.detail
    send.assert_not_awaited()
    assert await Video.all().count() == 0


async def test_direction_failure_is_preserved_in_both_video_and_task_public_schemas():
    _, chapter, _ = await enabled_project()
    scene = await Scene.create(chapter=chapter, sequence=1, prompt='原分镜')
    message = '运镜方案需要更新：第 2 镜的画面提示词、时长已改变。请在「运镜与接戏」核对并更新规划'
    video = await Video.create(scene=scene, model_type=1, status=4, metadata={'error':message})
    task = await AiTask.create(task_type=4, status=4, error_message=message)
    assert VideoOut.model_validate(video).metadata['error'] == message
    assert AiTaskOut.model_validate(task).model_dump(mode='json')['error_message'] == message
    review = '平台提交结果待核对 Request id: real-123（PlatformSubmissionReview）'
    assert public_generation_error(review) == review
