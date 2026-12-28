from pathlib import Path

import pytest
from fastapi import HTTPException

from config import settings
from controllers.config import ai_model_config_controller
from controllers.novel import novel_controller
from models.chapter import Chapter
from models.config import AiModelConfig
from models.novel import Novel
from models.scene import Scene
from schemas.novel import NovelCreate
from services.creation_agent.video_optimizer import project_optimizer
from services.storyboard.h3_contract import allocate_images, optimization_facts, reserve_tail, REVISION
from services.video.capabilities import capabilities_for_config


async def video_model(**overrides):
    values = dict(name='MiniMax H3 标准渠道', model='nv-51', task_type=4, task_types=[4],
        video_model_type='minimax_h3', api_protocol='novelvids', is_active=True,
        base_url='https://example.invalid', api_key='test')
    return await AiModelConfig.create(**(values | overrides))


@pytest.mark.asyncio
async def test_new_project_freezes_preferred_channel_not_most_recent_model(monkeypatch):
    monkeypatch.setattr(settings, 'DEFAULT_VIDEO_MODEL', 'nv-51')
    h3 = await video_model()
    other = await video_model(model='nv-43', name='Seedance', video_model_type='seedance_2_5')
    project = await novel_controller.create(NovelCreate(name='新片', shot_duration_max=30,
        resolution='720p', aspect_ratio='9:16', content='剧本'))
    caps = capabilities_for_config(h3)
    assert project.video_model_config_id == h3.id
    assert project.shot_duration_max == 15
    assert project.resolution == caps.default_resolution
    assert project.aspect_ratio == '9:16'
    assert project.video_generation_defaults['model_config_id'] == h3.id
    models = await ai_model_config_controller.list_active_video_models()
    assert models[0]['config_id'] == h3.id
    explicit = await novel_controller.create(NovelCreate(name='用户自选', video_model_config_id=other.id, shot_duration_max=30))
    assert explicit.video_model_config_id == other.id and explicit.shot_duration_max == 30
    await h3.delete()
    assert (await ai_model_config_controller.find_active_default(4)).id == other.id


@pytest.mark.asyncio
async def test_scoped_candidates_keep_team_model_priority(monkeypatch):
    from auth.models import Team
    monkeypatch.setattr(settings, 'DEFAULT_VIDEO_MODEL', 'nv-51')
    await video_model()
    team = await Team.create(name='制作组', model_config_source='custom')
    custom = await video_model(team_id=team.id, model='custom-h3', name='团队 H3')
    assert (await ai_model_config_controller.find_active_default(4, team_id=team.id)).id == custom.id


@pytest.mark.asyncio
async def test_project_optimizer_inherits_default_if_no_project_selection(monkeypatch):
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    h3 = await video_model()
    project = await Novel.create(name='未选模型')
    optimizer = await project_optimizer(project.id)
    assert optimizer['model_config_id'] == h3.id
    assert optimizer['skill'] == 'h3-prompt-writing' and optimizer['mode'] == 'optimize'
    assert optimizer['model_capabilities']['duration_max'] == 15


def test_reference_budget_preserves_cast_location_and_tail_before_props():
    subjects = [dict(asset_id=i, name=str(i), images=[f'{i}.png']) for i in range(1, 10)]
    # Prop 2 occurs before cast/location; it must not displace those identities.
    result = allocate_images(subjects, 9, ['tail.png'], {2, 8, 9})
    assert len({im for s in result for im in s['images']} | {'tail.png'}) == 9
    assert all(result[i-1]['images'] for i in [1, 3, 4, 5, 6, 7])
    assert result[8]['images'] == [] and len(result) == 9
    # Secondary images do not take another actor's primary slot.
    result = allocate_images([dict(asset_id=1, name='甲', images=['a', 'a2']),
        dict(asset_id=2, name='乙', images=['b'])], 3, ['tail'], set())
    assert [s['images'] for s in result] == [['a'], ['b']]
    with pytest.raises(ValueError, match='拆镜'):
        allocate_images(subjects, 9, ['tail.png'], set())


def test_reference_budget_counts_shared_urls_once():
    result = allocate_images([dict(asset_id=1, images=['shared']), dict(asset_id=2, images=['shared'])],
        2, ['shared'], set(), reserved=1)
    assert all(s['images'] == ['shared'] for s in result)


@pytest.mark.asyncio
async def test_optimizer_reserves_tail_and_rejects_oversized_existing_shot_before_ai():
    h3 = await video_model()
    project = await Novel.create(name='接戏', style_key='realistic-general', cinematography_settings={'state_continuity': True})
    chapter = await Chapter.create(novel=project, number=1, name='茶棚', content='')
    scene = await Scene.create(chapter=chapter, sequence=2, duration=15)
    facts = dict(duration=15, generation_mode='reference', submitted_media=[dict(type='image', label=str(i)) for i in range(8)])
    result = optimization_facts(facts, capabilities_for_config(h3), project, scene)
    assert len(result['submitted_media']) == 9 and result['submitted_media'][-1]['label'] == '上一镜实际尾帧'
    assert result['optimization_revision'] == REVISION and result['cinematic_realism']['active']
    assert result['h3_delivery']['continuity_tail_reserved']
    with pytest.raises(HTTPException, match='9'):
        optimization_facts({**facts, 'submitted_media': facts['submitted_media'] * 2}, capabilities_for_config(h3), project, scene)
    scene.duration = 30
    with pytest.raises(HTTPException, match='拆分'):
        optimization_facts(facts, capabilities_for_config(h3), project, scene)
    scene.duration = 15
    scene.metadata = {'cinematography': {'plan': {'transition': 'cut'}}}
    assert not reserve_tail(project, scene)
    assert not reserve_tail(project, sequence=1)


@pytest.mark.asyncio
async def test_all_storyboard_entrypoints_freeze_h3_duration_contract(configured_creation_agent, monkeypatch):
    from services.creation_agent.strict_text import prepare_text_workflow
    await video_model()
    project = await Novel.create(name='直接规划', shot_duration_max=30, storyboard_enabled=True,
        cinematography_settings={'state_continuity': True})
    chapter = await Chapter.create(novel=project, number=1, name='茶棚', content='', screenplay='对白正常说话')
    params = await prepare_text_workflow(dict(novel_id=project.id, chapter_id=chapter.id, shot_duration_range=[1, 30], generate_blocking_maps=True), 'storyboard')
    assert params['shot_duration_range'] == [4, 15]
    duration = params['output_contract']['schema']['properties']['shots']['items']['properties']['duration']
    assert duration['minimum'] == 4 and duration['maximum'] == 15
    assert params['reference_image_policy']['first_shot_asset_budget'] == 7
    assert params['reference_image_policy']['successor_asset_budget'] == 6


@pytest.mark.parametrize('duration', [30, 3, True, float('nan')])
def test_provider_cannot_save_out_of_contract_duration(duration):
    from services.storyboard.strict_result import storyboard_result
    with pytest.raises(ValueError, match='未截短剧情'):
        storyboard_result({'shots': [{'duration': duration}]}, 'zh', [], None, duration_range=[4, 15])


@pytest.mark.asyncio
async def test_batch_invalidates_legacy_h3_cache_and_keeps_current_cache(configured_creation_agent, monkeypatch):
    from auth.deps import AuthContext
    from schemas.scene import ChapterPromptOptimization
    from services.storyboard.prompt_batch import submit_batch
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    h3 = await video_model()
    project = await Novel.create(name='优化缓存')
    chapter = await Chapter.create(novel=project, number=1, name='茶棚', content='')
    first = await Scene.create(chapter=chapter, sequence=1, duration=10, prompt='甲对乙说原话')
    second = await Scene.create(chapter=chapter, sequence=2, duration=10, prompt='乙听甲说话')
    shots = [dict(scene_id=s.id, expected_prompt=s.prompt, generic_prompt=s.prompt, model_config_id=h3.id,
        duration=10, aspect_ratio='9:16', generation_mode='reference', submitted_media=[], cached_prompt='已优化稿',
        **({'optimization_revision': REVISION} if s == second else {})) for s in [first, second]]
    task = await submit_batch(chapter.id, ChapterPromptOptimization(shots=shots), AuthContext())
    assert task.request_params['prompt_batch_shots'][0]['cached_prompt'] is None
    assert task.request_params['prompt_batch_shots'][1]['cached_prompt'] == '已优化稿'
