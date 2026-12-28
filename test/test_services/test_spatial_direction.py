import pytest

from schemas.scene import BlockingMap
from services.storyboard.spatial_direction import staging_context, apply_staging_rules


def placement():
    return {'orientation': '图上方为棚内，右为棚口', 'assets': [
        {'name': '主角', 'kind': 'person', 'x': 30, 'y': 62, 'posture': 'standing', 'facing': '面向女子'},
        {'name': '女子', 'kind': 'person', 'x': 70, 'y': 62, 'posture': 'sitting', 'facing': '面向主角'},
        {'name': '脚夫甲', 'asset_name': '脚夫们', 'kind': 'person', 'x': 35, 'y': 20, 'posture': 'sitting'},
        {'name': '脚夫乙', 'asset_name': '脚夫们', 'kind': 'person', 'x': 55, 'y': 20, 'posture': 'sitting'},
        {'name': '主桌', 'kind': 'anchor', 'x': 50, 'y': 46, 'facing': '桌面高75cm'},
        {'name': '木匣', 'kind': 'prop', 'x': 55, 'y': 46, 'support': '主桌', 'elevation_cm': 75},
        {'name': '罗盘', 'kind': 'prop', 'x': 55, 'y': 46, 'support': '木匣', 'visible': False}],
        'cameras': [{'x': 42, 'y': 94, 'target': '主桌'}]}


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_confirmed_map_counts_people_and_support_without_copying_reference_views(language):
    params = {'blocking_map': placement()}
    facts = staging_context(params)
    assert facts['counts'] == {'主角': 1, '女子': 1, '脚夫们': 2}
    prompt = '@{主角}：在我心里。'
    text, proof = apply_staging_rules(prompt, params, language=language)
    assert prompt in text and text.count('在我心里。') == 1
    assert '木匣(55,46)' in text and '75cm' in text and '主桌' in text
    assert ('容器内不可见' if language == 'zh' else 'hidden, do not show') in text
    assert proof == {'counts': facts['counts'], 'support_count': 2}
    assert apply_staging_rules(text, params, language=language)[0] == text
    assert apply_staging_rules(text, {}, language=language) == (prompt, None)


def test_support_names_and_elevation_cannot_silently_describe_a_floating_prop():
    raw = placement()
    raw['assets'][5]['support'] = '不存在的桌子'
    with pytest.raises(ValueError, match='承重来源'):
        BlockingMap.model_validate(raw)
    raw = placement()
    raw['assets'][5].pop('support')
    with pytest.raises(ValueError, match='不能悬空'):
        BlockingMap.model_validate(raw)


def test_map_without_confirmed_cast_or_support_does_not_invent_counts():
    assert staging_context({}) is None
    assert apply_staging_rules('原稿', {}) == ('原稿', None)


async def test_confirmed_cast_and_support_reach_actual_sd25_submission(monkeypatch):
    from unittest.mock import AsyncMock
    from controllers.video import video_controller
    from schemas.video import VideoGenerateRequest
    from services.video.base import BaseVideoGenerator
    from test.test_controllers.test_video_controller import _create_scene_with_config
    scene, model = await _create_scene_with_config(prompt='主角和女子交流：在我心里。', video_model_type='seedance_2_5')
    scene.prompt_params = {'blocking_map': placement()}
    await scene.save(update_fields=['prompt_params'])
    monkeypatch.setattr('services.storyboard.blocking_reference.provider_image', AsyncMock(return_value='https://cdn.example.test/map.png'))
    generator = AsyncMock(spec=BaseVideoGenerator)
    generator.submit.return_value = 'mock-no-paid-generation'
    monkeypatch.setattr('controllers.video.get_generator', lambda _: generator)
    video = await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id, model_config_id=model.id,
        duration=6, resolution='720p', generate_audio=False))
    prompt = generator.submit.call_args.kwargs['prompt']
    assert '脚夫们=2' in prompt and '75cm' in prompt and '主桌' in prompt
    assert len(generator.submit.call_args.kwargs['reference_images']) == 1
    assert video.metadata['scene_staging']['counts']['主角'] == 1
    await scene.refresh_from_db()
    assert scene.prompt == '主角和女子交流：在我心里。'
