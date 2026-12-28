"""Budget the rendered provider request, never truncate the user's saved draft."""
from copy import deepcopy
from unittest.mock import AsyncMock

import httpx
import pytest

from models.config import AiModelConfig
from models.video import Video
from schemas.video import VideoGenerateRequest
from services.video import get_generator
from services.video.base import VideoProviderError
from services.video.capabilities import capabilities_for, capabilities_for_config
from services.video.content import prepare_video_content
from services.storyboard.cinematography import direction_instruction, generation_direction, episode_input
from test.test_services.test_cinematography import setup_episode, apply_plan, plan_data, state


async def grok_config(**overrides):
    raw = capabilities_for('minimax_h3', 'novelvids').public_dict()
    raw.update(supports_audio=False, max_reference_images=1, max_reference_videos=0, max_reference_audios=0,
        default_generate_audio=False)
    raw.update(overrides)
    return await AiModelConfig.create(task_type=4, name='Grok', scope='studio_platform',
        base_url='https://video.example.test', api_key='test-only', api_protocol='novelvids',
        video_model_type='grok_imagine_video_1_5', model='grok-video', is_active=True,
        processing_options={'video_capabilities': raw})


async def test_channel_budget_survives_old_catalog_and_respects_stricter_catalog():
    config = await grok_config()
    assert capabilities_for_config(config).public_dict()['max_prompt_characters'] == 4000
    config.processing_options['video_capabilities']['max_prompt_characters'] = 3500
    assert capabilities_for_config(config).max_prompt_characters == 3500
    config.processing_options['video_capabilities']['max_prompt_characters'] = 8000
    assert capabilities_for_config(config).max_prompt_characters == 4000


async def test_rendered_grok_request_deduplicates_identity_without_losing_story_or_state(monkeypatch):
    config = await grok_config()
    shot = plan_data()['shots'][0]
    # Many mentions of the same text-only identity formerly expanded its biography each time.
    story = ('@{Alex}握着杯子沿桌边行走，看向门口，摄影机匀速跟随。' * 60 +
        '他说：“我会在这里等你。”禁止字幕、标题、Logo、水印。')
    source = ('角色音色参考：\n@音频1 对应角色 @{Alex}；该音频仅用于参考音色。\n\n' + story)
    instruction = direction_instruction(shot, dict(camera_motion=True, state_continuity=True))
    prompt = source + '\n' + instruction
    description = '黑色长衣、灰发、额头浅疤、左手戴银戒，保持年龄与身份。外衣有暗纹，腰带深褐色，布料磨损自然，左侧鬓发较白、下颌短须修剪整齐。'
    subjects = [dict(name='Alex', description=description, images=[])]
    captured = []
    client_type = httpx.AsyncClient

    def handle(request):
        import json
        captured.append(json.loads(request.content))
        return httpx.Response(200, json={'id': 'mock-video-1', 'status': 'queued'})

    monkeypatch.setattr('services.video.unified.httpx.AsyncClient',
        lambda **kw: client_type(**{**kw, 'transport': httpx.MockTransport(handle)}))
    await get_generator(config).submit(prompt, subjects=subjects, duration=6)
    text = captured[0]['prompt']
    assert len(text) <= 4000
    assert text.count(description) == 1
    assert text.count('Alex握着杯子') == 60
    for required in ['我会在这里等你。', '禁止字幕', 'tracking', '同侧轴线', '态=坐', '桌边画面左侧', '持=杯子', '人物持续端杯']:
        assert required in text
    assert '角色音色参考' not in text and '@audio1' not in text
    assert prompt == source + '\n' + instruction and subjects[0]['description'] == description
    legacy = prepare_video_content(prompt=prompt, subjects=subjects, generation_mode='reference', max_reference_images=1)
    assert len(legacy.prompt) > 4000


@pytest.mark.parametrize('length', [4000, 4001])
async def test_final_limit_boundary_is_checked_before_upload_or_generation(monkeypatch, length, tmp_path):
    from config import settings
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    (tmp_path / 'reference.png').write_bytes(b'test image supplied by mocked resolver')
    config = await grok_config()
    generator = get_generator(config)
    send = AsyncMock(return_value={'id': 'mock-video'})
    upload = AsyncMock(return_value='https://cdn.example.test/ref.png')
    monkeypatch.setattr(generator, '_request', send)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve', upload)
    if length == 4000:
        await generator.submit('文' * length, duration=6, reference_images=['/media/reference.png'])
        assert len(send.call_args.kwargs['payload']['prompt']) == 4000
        upload.assert_awaited_once()
    else:
        with pytest.raises(VideoProviderError, match='4001.*4000.*超出 1') as error:
            await generator.submit('文' * length, duration=6, reference_images=['/media/reference.png'])
        assert not error.value.submission_uncertain
        assert '未提交生成' in str(error.value)
        send.assert_not_awaited()
        upload.assert_not_awaited()


async def test_budget_accounts_for_asset_expansion_and_wire_reference_tokens(monkeypatch):
    config = await grok_config()
    generator = get_generator(config)
    send = AsyncMock(return_value={'id': 'mock-video'})
    monkeypatch.setattr(generator, '_request', send)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve', AsyncMock())
    # Source itself fits; mandatory identity text makes the actual wire request too long.
    with pytest.raises(VideoProviderError, match='资产设定与运镜接戏约束'):
        await generator.submit('文' * 3950 + '@{Alex}', duration=6,
            subjects=[dict(name='Alex', description='灰发黑衣' * 60, images=[])])
    send.assert_not_awaited()
    await generator.submit('@{Alex}跟着[图1]走。', duration=6,
        subjects=[dict(name='Alex', description='此图已有设定', images=['https://cdn.example.test/a.png'])])
    assert send.call_args.kwargs['payload']['prompt'] == '@image1跟着@image1走。'


async def test_actual_tail_becomes_opening_ledger_without_duplicate_state_dump():
    _, chapter, scenes = await setup_episode(auto_audit=True)
    await apply_plan(chapter)
    await scenes[1].refresh_from_db()
    await scenes[1].fetch_related('chapter')
    _, _, _, version = await episode_input(chapter.id)
    observed = state()
    observed['action_phase'] = '实际尾画面：左手端杯，右手搭在桌角'
    video = await Video.create(scene=scenes[0], model_type=1, status=3, url='/media/completed.mp4', metadata={
        'last_frame_url': '/media/actual-tail.png', 'last_frame_source': 'ffmpeg',
        'continuity_audit': {'status': 'pass', 'plan_version': version, 'video_url': '/media/completed.mp4', 'end_states': [observed]}})
    before = deepcopy(scenes[1].metadata)
    text, references, evidence, _ = await generation_direction(scenes[1],
        VideoGenerateRequest(scene_id=scenes[1].id, model_config_id=1),
        capabilities_for('minimax_h3'), '原故事与对白', [])
    assert text.count(observed['action_phase']) == 1
    assert '上一镜实际尾态优先' in text and '动作=持杯等待' in text
    assert '位=桌边画面左侧' in text and '持=杯子' in text
    assert references[0].url == '/media/actual-tail.png'
    assert evidence['previous_video_id'] == video.id
    await scenes[1].refresh_from_db()
    assert scenes[1].metadata == before


def test_compact_ledger_keeps_newcomers_and_explicit_empty_props():
    shot = plan_data()['shots'][0]
    shot['end_states'][0]['held_props'] = []
    shot['end_states'].append({**state('standing'), 'name': 'Newcomer'})
    original = deepcopy(shot)
    text = direction_instruction(shot, dict(camera_motion=True, state_continuity=True))
    assert '持=无' in text and 'Newcomer：态=站' in text
    assert '向=向右' in text and '动作=持杯等待' in text
    assert shot == original
