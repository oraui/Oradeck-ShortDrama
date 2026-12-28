from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from config import settings
from models.asset import Asset
from models.asset_variant import AssetVariant
from models.chapter import Chapter
from models.config import AiModelConfig
from models.novel import Novel
from prompts.storyboard import format_storyboard_prompt
from prompts.storyboard_sheet_binding import model_image_format, sheet_binding_rules
from prompts.video_optimizer import finalize_model_prompt, validate_media_numbers
from schemas.agent_workflow import CompletePrompt
from schemas.scene import Storyboard
from services.creation_agent.video_optimizer import configured_optimizer, snapshot_optimizer
from services.storyboard.entities import generation_entities_for_assets
from services.storyboard.handler import StoryboardTaskHandler
from services.video.asset_resolver import normalize_selected_variant_ids, resolve_assets
from services.video.capabilities import capabilities_for
from services.video.content import prepare_video_content
from test.test_services.test_storyboard_handler import _shot
from test.text_task_fixtures import storyboard_execution


MODELS = [('grok_imagine_video_1_5', 'grok-video-pe'), ('muse_video', 'muse-video-pe')]


def muse_draft(action):
    return ('【参考素材职责】\n[图1] 对应人物造型，其余资产仅为文字约束。\n'
        '【人物与空间锁定】\n'+action+'人物在左、地点地标保持原位，服饰沿用已确认造型。\n'
        '【运镜路径】\n从人物侧前方沿同侧轴线慢推，保留背景视差与地标。\n'
        '【动作与运镜时间轴】\n0s-5s：'+action+'持续慢推并落在动作结果。\n'
        '【对白与口型归属】\n无台词，声音后期制作。\n'
        '【首尾接戏】\n人物、道具与环境保持位置关系，不凭空切换姿态。\n'
        '【成片约束】\n禁止字幕、Logo、水印、变脸、换衣、物品瞬移与无动机硬切。')


def single_image_caps(model):
    caps = replace(capabilities_for('minimax_h3'), max_reference_images=1,
        generation_modes=('reference',), default_generate_audio=False,
        max_reference_audios=0, supports_audio=False, supports_return_last_frame=False,
        aspect_ratios=('adaptive',) if model.startswith('grok') else ('16:9', '9:16'),
        aspect_ratios_by_mode={'reference': ('adaptive',) if model.startswith('grok') else ('16:9', '9:16')},
        default_aspect_ratio='adaptive' if model.startswith('grok') else '16:9',
        duration_min=5 if model=='muse_video' else 1,
        duration_max=10 if model=='muse_video' else 15,
        duration_choices=(5, 6, 8, 10) if model=='muse_video' else ())
    return caps.public_dict()


@pytest.mark.parametrize('model,skill', MODELS)
def test_installed_model_rules_and_numbering(model, skill):
    root = Path('prompts/skills/video-optimizers')
    optimizer = snapshot_optimizer(model, root)
    assert optimizer['mode'] == 'optimize' and optimizer['skill'] == skill
    rules = optimizer['files']['SKILL.md']
    assert '字幕' in rules and '@{资产名}' in rules and '[图1]' in rules
    assert model_image_format(model) == '[图{}]'
    assert model in sheet_binding_rules({}, 'zh')
    for media in ([], [{'type': 'image', 'label': '张三'}]):
        with pytest.raises(ValueError, match='编号'):
            validate_media_numbers('[图2] 的人物', {'submitted_media': media}, model)
    validate_media_numbers('[图1] @{张三}', {'submitted_media': [{'type': 'image', 'label': '张三'}]}, model)
    prompt = finalize_model_prompt('@{张三} 起身', model)
    assert '禁止字幕' in prompt and '后期制作' in prompt
    assert finalize_model_prompt(prompt, model) == prompt


@pytest.mark.parametrize('model,skill', MODELS)
async def test_extraction_binds_every_asset_without_running_selected_optimizer(model, skill, monkeypatch):
    caps = single_image_caps(model)
    config = await AiModelConfig.create(task_type=4, name=model, model='nv-test', api_protocol='novelvids',
        video_model_type=model, scope='studio_platform', is_active=True, base_url='https://example.test/v1', api_key='test',
        processing_options={'video_capabilities': caps})
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    optimizer = configured_optimizer(config)
    novel = await Novel.create(name='专项分镜', video_model_config_id=config.id)
    chapter = await Chapter.create(novel=novel, number=1, name='渡口', content='张三在渡口拿起旧钥匙。')
    person = await Asset.create(novel=novel, asset_type=1, canonical_name='张三', main_image='https://example.test/person.png',
        description='青衣少年', source_chapters=[1])
    form = await AssetVariant.create(asset=person, name='雨衣', images=['https://example.test/coat.png'], chapter_numbers=[1])
    place = await Asset.create(novel=novel, asset_type=2, canonical_name='渡口', main_image='https://example.test/place.png',
        description='临水木栈桥', source_chapters=[], is_global=True)
    prop = await Asset.create(novel=novel, asset_type=3, canonical_name='旧钥匙', main_image='https://example.test/prop.png',
        description='铜钥匙', source_chapters=[1])
    unused = await Asset.create(novel=novel, asset_type=3, canonical_name='无关道具', source_chapters=[1])
    assets = await Asset.filter(novel=novel).prefetch_related('variants')
    entities = generation_entities_for_assets(assets, 1, {})
    shot = _shot(visual_prose='@{张三#雨衣}在@{渡口}拿起@{旧钥匙}。')
    shot.duration = '5s'
    shot.visible_asset_names = ['张三#雨衣', '渡口', '旧钥匙']
    shot.prompt = format_storyboard_prompt(shot, entities=entities)
    generic = shot.prompt
    generate_storyboard = AsyncMock(return_value=(Storyboard(shots=[shot]), {}))
    monkeypatch.setattr('services.storyboard.handler.generate_storyboard', generate_storyboard)
    params = {'novel_id': novel.id, 'chapter_id': chapter.id, 'video_optimizer': optimizer}
    async with storyboard_execution(params):
        from services.creation_agent.skill_execution import current_execution
        execution = current_execution.get()
        execution.generate = AsyncMock(side_effect=AssertionError('Extraction must not invoke an optimizer or planner'))
        await StoryboardTaskHandler().execute(execution.params)
    assert '渡口' in {entity.name for entity in generate_storyboard.await_args.kwargs['entities']}
    from models.scene import Scene
    scene = await Scene.get(chapter=chapter).prefetch_related('assets')
    assert {a.id for a in scene.assets} == {person.id, place.id, prop.id}
    assert unused.id not in {a.id for a in scene.assets}
    assert scene.metadata['asset_variant_ids'][str(person.id)] == form.id
    execution.generate.assert_not_awaited()
    assert not scene.metadata.get('video_prompt_model')
    assert not scene.metadata.get('generic_video_prompt')
    assert scene.prompt == generic
    subjects = await resolve_assets(generic, novel.id, chapter_number=1,
        selected_asset_ids=[a.id for a in scene.assets],
        selected_variant_ids=normalize_selected_variant_ids(scene.metadata['asset_variant_ids']), include_selected=True)
    prepared = prepare_video_content(prompt=scene.prompt, subjects=subjects, generation_mode='reference', max_reference_images=1)
    assert prepared.reference_image_count == 1
    assert prepared.items[1]['image_url']['url'] == 'https://example.test/coat.png'
    assert '[图2]' not in prepared.prompt and '临水木栈桥' in prepared.prompt and '铜钥匙' in prepared.prompt


@pytest.mark.parametrize('model,skill', MODELS)
async def test_one_click_optimizer_receives_capabilities_and_keeps_identity(model, skill, configured_creation_agent, monkeypatch):
    from auth.deps import AuthContext
    from schemas.scene import ChapterPromptOptimization
    from services.ai_task_executor import ai_task_executor
    from services.creation_agent.skill_execution import SkillExecution
    from services.storyboard.prompt_batch import submit_batch
    from models.scene import Scene
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    novel = await Novel.create(name='一键优化')
    chapter = await Chapter.create(novel=novel, number=1, name='桥边', content='正文')
    scene = await Scene.create(chapter=chapter, sequence=1, prompt='@{张三}站在@{渡口}。')
    config = await AiModelConfig.create(task_type=4, name=model, model='nv-test', api_protocol='novelvids',
        video_model_type=model, scope='studio_platform', is_active=True, base_url='https://example.test/v1', api_key='test',
        processing_options={'video_capabilities': single_image_caps(model)})
    generate = AsyncMock(return_value=CompletePrompt(prompt=muse_draft(scene.prompt) if model=='muse_video'
        else '[图1] @{张三}站在@{渡口}。'))
    monkeypatch.setattr(SkillExecution, 'generate', generate)
    task = await submit_batch(chapter.id, ChapterPromptOptimization(shots=[dict(scene_id=scene.id,
        model_config_id=config.id, expected_prompt=scene.prompt, generic_prompt=scene.prompt,
        duration=5, aspect_ratio='adaptive' if model.startswith('grok') else '16:9', generation_mode='reference',
        submitted_media=[{'type': 'image', 'label': '张三'}])]), AuthContext())
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3 and task.response_data['saved_scene_ids'] == [scene.id], task.error_message
    await scene.refresh_from_db()
    assert scene.metadata['video_prompt_model'] == model and '禁止字幕' in scene.prompt
    facts = generate.await_args.args[1]
    assert facts['model_capabilities']['max_reference_images'] == 1
    assert facts['submitted_media'] == [{'type': 'image', 'label': '张三'}]
    assert skill in generate.await_args.kwargs['additional_instructions']


async def test_storyboard_admission_freezes_muse_rules_and_discrete_durations(configured_creation_agent, monkeypatch):
    from services.creation_agent.strict_text import prepare_text_workflow
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    config = await AiModelConfig.create(task_type=4, name='Muse Video', model='nv-test', video_model_type='muse_video',
        api_protocol='novelvids', scope='studio_platform', is_active=True, api_key='test', base_url='https://example.test/v1',
        processing_options={'video_capabilities': single_image_caps('muse_video')})
    novel = await Novel.create(name='Muse 分镜', video_model_config_id=config.id)
    chapter = await Chapter.create(novel=novel, number=1, name='第一集', content='正文')
    params = await prepare_text_workflow({'novel_id': novel.id, 'chapter_id': chapter.id,
        'shot_duration_range': [5, 8]}, 'storyboard')
    assert params['video_optimizer']['skill'] == 'muse-video-pe'
    assert params['output_contract']['schema']['properties']['shots']['items']['properties']['duration']['enum'] == [5, 6, 8]


async def test_unbuilt_storyboard_sheet_keeps_image_bindings_deferred(monkeypatch):
    from services.storyboard.optimizer_inputs import storyboard_optimizer_input
    novel = await Novel.create(name='规划图', storyboard_enabled=True)
    chapter = await Chapter.create(novel=novel, number=1, name='第一集', content='正文')
    asset = await Asset.create(novel=novel, asset_type=1, canonical_name='张三', main_image='https://example.test/a.png')
    assets = await Asset.filter(id=asset.id).prefetch_related('variants')
    entities = generation_entities_for_assets(assets, 1, {})
    shot = _shot()
    shot.prompt = format_storyboard_prompt(shot, entities=entities)
    facts = await storyboard_optimizer_input(chapter, shot, entities, {'model_capabilities': single_image_caps('muse_video')})
    assert facts['deferred_reference_binding'] and not facts['submitted_media']
    assert '@{张三}' in facts['generic_prompt']
