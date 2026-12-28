"""Exercise the real model boundary after strict storyboard extraction, without paid calls."""
import json
from pathlib import Path

import httpx
import pytest
from openai import AsyncOpenAI

from controllers.scene import scene_controller
from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from models.chapter import Chapter
from models.novel import Novel
from models.scene import Scene
from schemas.cinematography import DirectionSettings
from services.ai_task_executor import ai_task_executor
from services.creation_agent.video_optimizer import snapshot_optimizer
from test.agent_stream_fixtures import completion_stream_response
from test.test_services.test_prompt_language import _shot
from test.test_services.test_strict_text_tasks import strict_model


def provider(monkeypatch, *, shot_count=1, incomplete_direction=False, before_direction=None):
    shot = _shot().model_dump(exclude={'prompt', 'sequence', 'reference_only_types'})
    shot.update(duration=4, visible_asset_names=[], actions=[{'start': 0, 'end': 4, 'text': '开门'}],
                visual_prose='木屋门开了。', dialogue=[], narration=[], blocking_map=None)
    direction = {'movement_arc': '跟随开门动作揭示空间', 'shots': [dict(sequence=1,
        continuity_group='room', transition='continuous', transition_reason='同一场景',
        camera_move='tracking', camera_start='门内中景', camera_end='门侧中景',
        camera_path='匀速跟随开门动作横移，保持轴线与背景视差', movement_reason='揭示门外空间',
        boundary_action='跟随开门动作持续移动', start_states=[], end_states=[])]}
    requests = []

    async def respond(request):
        body = json.loads(request.content)
        requests.append(body)
        fmt = body.get('response_format', {})
        if fmt.get('type') == 'json_schema' and fmt['json_schema']['name'] == 'storyboard':
            value = {'shots': [shot for _ in range(shot_count)]}
        elif 'episode-direction' in json.dumps(body, ensure_ascii=False):
            if before_direction:
                await before_direction()
            value = {**direction, 'shots': {'1': direction['shots'][0]}}
            if incomplete_direction:
                value = {**direction, 'shots': {str(i): {**direction['shots'][0], 'sequence': i} for i in range(1, 6)}}
        else:
            value = {'prompt': '摄影机随木门打开匀速横移，持续揭示门外空间，不生成字幕。'}
        return completion_stream_response({'id': 'fixture', 'created': 1, 'model': 'strict-model',
            'object': 'chat.completion', 'choices': [{'index': 0, 'message': {
                'role': 'assistant', 'content': json.dumps(value, ensure_ascii=False)}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 30, 'completion_tokens': 20, 'total_tokens': 50}})

    monkeypatch.setattr('services.creation_agent.handler.AsyncOpenAI', lambda **kwargs: AsyncOpenAI(
        **kwargs, http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond))))
    return requests


async def project_with_direction(strict_model, enabled=True):
    strict_model.supports_tool_calls = True
    await strict_model.save(update_fields=['supports_tool_calls'])
    project = await Novel.create(name='完整分镜流程', cinematography_settings=DirectionSettings(
        camera_motion=enabled, state_continuity=enabled).model_dump())
    chapter = await Chapter.create(novel=project, number=1, name='开门', content='老周打开木门。')
    return project, chapter


@pytest.mark.asyncio
@pytest.mark.parametrize(('direction', 'optimize'), [(True, False), (False, True), (True, True)])
async def test_extraction_stops_after_saving_even_with_enabled_direction_and_optimizer(strict_model, monkeypatch, direction, optimize):
    _, chapter = await project_with_direction(strict_model, direction)
    requests = provider(monkeypatch)
    task = await scene_controller.generate(chapter.id)
    assert task.request_params['skill_snapshot']['contents']['structured']
    if optimize:
        optimizer = snapshot_optimizer('grok_imagine_video_1_5', Path('prompts/skills/video-optimizers'))
        assert optimizer['mode'] == 'optimize'
        task.request_params = {**task.request_params, 'video_optimizer': optimizer}
        await task.save(update_fields=['request_params'])
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3, task.error_message
    assert len(requests) == 1
    assert not requests[0].get('tools')
    scene = await Scene.get(chapter=chapter)
    assert not scene.metadata.get('cinematography')
    assert not scene.metadata.get('video_prompt_model')
    assert not scene.metadata.get('storyboard_finishing')
    assert task.response_data['post_processing'] == 'manual'
    assert task.response_data['optimized_scene_ids'] == []
    assert not task.response_data['warnings']
    assert not await AiTask.filter(task_type__in=[4, 11]).exists()


@pytest.mark.asyncio
async def test_manual_optimization_then_manual_planning_are_separate_model_requests(strict_model, monkeypatch):
    from auth.deps import AuthContext
    from schemas.scene import ChapterPromptOptimization
    from services.storyboard.prompt_batch import submit_batch
    from services.storyboard.cinematography import submit_direction_task
    from test.test_services.test_video_prompt_budget import grok_config
    monkeypatch.setattr('config.settings.CREATION_AGENT_OPTIONAL_SKILLS_PATH',
        str(Path('prompts/skills/video-optimizers').resolve()))
    project, chapter = await project_with_direction(strict_model)
    config = await grok_config()
    project.video_model_config_id = config.id
    await project.save(update_fields=['video_model_config_id'])
    requests = provider(monkeypatch)
    task = await scene_controller.generate(chapter.id)
    await ai_task_executor.run(task)
    scene = await Scene.get(chapter=chapter)
    generic = scene.prompt
    assert len(requests) == 1 and not scene.metadata.get('video_prompt_model')
    batch = await submit_batch(chapter.id, ChapterPromptOptimization(shots=[dict(
        scene_id=scene.id, model_config_id=config.id, expected_prompt=generic, generic_prompt=generic,
        duration=4, aspect_ratio='16:9', generation_mode='reference', submitted_media=[])]), AuthContext())
    assert len(requests) == 1
    await ai_task_executor.run(batch)
    await batch.refresh_from_db()
    assert batch.response_data['saved_scene_ids'] == [scene.id], batch.response_data
    await scene.refresh_from_db()
    assert len(requests) == 2 and scene.metadata['video_prompt_model'] == 'grok_imagine_video_1_5'
    assert not scene.metadata.get('cinematography')
    plan = await submit_direction_task(chapter.id, 'plan', AuthContext())
    assert len(requests) == 2
    await ai_task_executor.run(plan)
    await plan.refresh_from_db()
    assert plan.status == 3, plan.error_message
    await scene.refresh_from_db()
    assert len(requests) == 3 and scene.metadata['cinematography']['plan']
    assert scene.metadata['generic_video_prompt'] == generic
    assert not await AiTask.filter(task_type=4).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('change_story', [False, True])
async def test_retry_reuses_paid_draft_only_when_original_request_is_unchanged(strict_model, monkeypatch, change_story):
    _, chapter = await project_with_direction(strict_model)
    requests = provider(monkeypatch)
    old = await scene_controller.generate(chapter.id)
    # Reproduce the exact old admission bug; extraction must complete before the auxiliary step fails.
    from unittest.mock import AsyncMock
    with monkeypatch.context() as legacy:
        legacy.setattr('services.storyboard.handler.StoryboardTaskHandler._save_scenes', AsyncMock(side_effect=KeyError('skill_snapshot')))
        await ai_task_executor.run(old)
    await old.refresh_from_db()
    assert old.status == 4 and old.error_message.endswith(": 'skill_snapshot'")
    assert len(requests) == 1
    assert not await Scene.filter(chapter=chapter).exists()
    assert await AgentOperation.filter(task=old, key='model:strict:storyboard', state='completed').exists()
    if change_story:
        chapter.content = '老周打开木门，看到院内下起了雪。'
        await chapter.save(update_fields=['content'])
    retry = await scene_controller.generate(chapter.id)
    await ai_task_executor.run(retry)
    await retry.refresh_from_db()
    assert retry.status == 3, retry.error_message
    reuse = await AgentOperation.get_or_none(task=retry, key='reused:storyboard-draft')
    assert bool(reuse) is not change_story
    if reuse:
        assert reuse.result['source_task_id'] == str(old.id)
        from uuid import UUID, uuid5
        from models.usage_record import ModelUsageRecord
        cached_child = uuid5(UUID(str(retry.id)), 'model:strict:storyboard')
        assert not await ModelUsageRecord.filter(ai_task_id=cached_child).exists()
    strict_requests = [r for r in requests if r.get('response_format', {}).get('json_schema', {}).get('name') == 'storyboard']
    assert len(strict_requests) == (2 if change_story else 1)
    assert await Scene.filter(chapter=chapter).count() == 1


@pytest.mark.asyncio
async def test_seventeen_shots_complete_without_starting_episode_direction(strict_model, monkeypatch):
    _, chapter = await project_with_direction(strict_model)
    requests = provider(monkeypatch, shot_count=17, incomplete_direction=True)
    task = await scene_controller.generate(chapter.id)
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3, task.error_message
    assert task.response_data['post_processing'] == 'manual'
    assert not task.response_data['direction_pending'] and not task.response_data['warnings']
    assert len(task.response_data['scene_ids']) == 17
    assert len(requests) == 1
    assert await Scene.filter(chapter=chapter).count() == 17


@pytest.mark.asyncio
async def test_restore_paid_extraction_uses_no_model_and_never_replaces_existing_scenes(strict_model, monkeypatch):
    from unittest.mock import AsyncMock
    from services.storyboard.recovered_drafts import restore_extracted_storyboard
    _, chapter = await project_with_direction(strict_model)
    requests = provider(monkeypatch)
    old = await scene_controller.generate(chapter.id)
    with monkeypatch.context() as legacy:
        legacy.setattr('services.storyboard.handler.StoryboardTaskHandler._save_scenes', AsyncMock(side_effect=KeyError('skill_snapshot')))
        await ai_task_executor.run(old)
    before = len(requests)
    restored = await restore_extracted_storyboard(old.id)
    assert restored['paid_requests'] == 0 and len(requests) == before
    assert restored['scenes_created'] == 1 and restored['post_processing'] == 'manual'
    assert not restored['direction_pending'] and not restored['warnings']
    assert await Scene.filter(chapter=chapter).count() == 1
    with pytest.raises(ValueError, match='已有分镜'):
        await restore_extracted_storyboard(old.id)


@pytest.mark.asyncio
async def test_completion_never_overwrites_a_user_edit_after_persistence(strict_model, monkeypatch):
    _, chapter = await project_with_direction(strict_model)
    requests = provider(monkeypatch)
    from services.storyboard.handler import StoryboardTaskHandler
    save = StoryboardTaskHandler._save_scenes
    async def save_then_edit(self, *args, **kwargs):
        rows = await save(self, *args, **kwargs)
        scene = rows[0]
        scene.prompt = '用户自己保存的新提示词'
        await scene.save(update_fields=['prompt'])
        return rows
    monkeypatch.setattr(StoryboardTaskHandler, '_save_scenes', save_then_edit)
    task = await scene_controller.generate(chapter.id)
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3 and task.response_data['post_processing'] == 'manual'
    assert len(requests) == 1
    assert (await Scene.get(chapter=chapter)).prompt == '用户自己保存的新提示词'


@pytest.mark.asyncio
async def test_platform_audit_uploads_contact_sheet_and_sends_media_reference(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from pydantic_ai import ImageUrl
    from services.storyboard.continuity_audit import vision_input
    contact = tmp_path / 'contact.jpg'
    contact.write_bytes(b'synthetic-jpeg')
    config = SimpleNamespace(api_protocol='novelvids', model='nv-test', base_url='https://api.example.invalid/v1', api_key='nv_synthetic')
    monkeypatch.setattr('services.creation_agent.skill_execution.require_workflow_model', AsyncMock(return_value=(config, None)))
    reference = 'https://cat-media.invalid/studio-temporary/v1/1/' + 'a' * 32 + '.jpg'
    upload = AsyncMock(return_value=reference)
    client_factory = Mock(return_value=SimpleNamespace(resolve_for_generation=upload))
    monkeypatch.setattr('services.oss.studio_client.studio_client', client_factory)
    media = await vision_input(SimpleNamespace(params={'team_id': 9}), contact)
    assert isinstance(media, ImageUrl) and media.url == reference and not media.force_download
    upload.assert_awaited_once_with(contact)
    client_factory.assert_called_once_with(9, base_url=config.base_url, api_key=config.api_key)


@pytest.mark.asyncio
async def test_nonplatform_audit_keeps_binary_input(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from pydantic_ai import BinaryContent
    from services.storyboard.continuity_audit import vision_input
    contact = tmp_path / 'contact.jpg'
    contact.write_bytes(b'synthetic-jpeg')
    config = SimpleNamespace(api_protocol='openai_compatible', model='vision', api_key='synthetic')
    monkeypatch.setattr('services.creation_agent.skill_execution.require_workflow_model', AsyncMock(return_value=(config, None)))
    media = await vision_input(SimpleNamespace(params={}), contact)
    assert isinstance(media, BinaryContent) and media.data == b'synthetic-jpeg'
