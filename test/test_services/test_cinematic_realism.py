from types import SimpleNamespace
from unittest.mock import AsyncMock
import json

import pytest

from prompts.skill_pack import SkillSnapshot, instructions, snapshot_skills, use_skill_snapshot
from services.storyboard.cinematic_realism import (SEEDANCE_MODELS, apply_cinematic_realism,
    craft_context, optimization_revision)


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_craft_is_scoped_replaceable_and_preserves_actual_focus_and_dialogue(language):
    original = '@{甲}：我知道。\n50mm，焦点从甲的眼睛随开门声转至门口乙，乙不接管甲的话。'
    for model in SEEDANCE_MODELS:
        text, evidence = apply_cinematic_realism(original, model, 'realistic-cinematic', language=language)
        assert text.startswith(original) and text.count('我知道。') == 1
        assert evidence['revision'] == 'cinematic-realism-v1'
        assert apply_cinematic_realism(text, model, 'realistic-cinematic', language=language)[0] == text
        assert apply_cinematic_realism(text, model, 'anime-japanese', language=language) == (original, None)
        assert apply_cinematic_realism(text, 'minimax_h3', 'realistic-cinematic', language=language) == (original, None)
        assert apply_cinematic_realism(text, model, 'realistic-cinematic', '水墨风格', language=language) == (original, None)


def test_craft_snapshots_are_immutable_and_do_not_change_unrelated_skills():
    snapshot = snapshot_skills()
    data = json.loads(snapshot['contents']['cinematic_realism_runtime'])
    data['runtime']['zh'] = '本次冻结的摄影指导'
    snapshot['contents']['cinematic_realism_runtime'] = json.dumps(data, ensure_ascii=False)
    with use_skill_snapshot(snapshot):
        text, _ = apply_cinematic_realism('原话', 'seedance_2_5', 'realistic-general')
        assert text.endswith('本次冻结的摄影指导')
    current = SkillSnapshot.model_validate(snapshot_skills())
    rules = current.read('novelvids-cinematic-realism')
    for skill in ['assets', 'image', 'storyboard', 'video']:
        assert rules in instructions(current, 'zh', skill)
    assert rules not in instructions(current, 'zh', 'screenplay')


def test_context_exposes_existing_shot_photography_without_inventing_focus_or_lens():
    project = SimpleNamespace(style_key='realistic-general', custom_style_prompt=None)
    scene = SimpleNamespace(prompt_params={'lenses_and_filtration':'50mm，中近景，持焦在眼睛',
        'lighting_and_atmosphere':'窗光从门的对侧进入', 'dialogue':['不改台词']})
    context = craft_context(project, scene)
    assert context['active'] and context['photography'] == {
        'lenses_and_filtration':'50mm，中近景，持焦在眼睛', 'lighting_and_atmosphere':'窗光从门的对侧进入'}
    assert craft_context(project)['photography'] == {}
    assert optimization_revision('realistic-general') == 'cinematic-realism-v1:c346c75c'
    assert optimization_revision('realistic-general','真人古装🙂') == 'cinematic-realism-v1:7482af59'


@pytest.mark.parametrize('model_type', sorted(SEEDANCE_MODELS))
async def test_craft_reaches_outbound_seedance_without_changing_delivery_or_saved_scene(monkeypatch, model_type):
    from controllers.video import video_controller
    from models.novel import Novel
    from services.video.base import BaseVideoGenerator
    from schemas.video import VideoGenerateRequest
    from test.test_controllers.test_video_controller import _create_scene_with_config
    scene, model = await _create_scene_with_config(prompt='甲对乙：我知道。50mm，持焦在甲眼睛。',video_model_type=model_type)
    project = await Novel.get(id=(await scene.chapter).novel_id)
    project.style_key = 'realistic-general'
    await project.save(update_fields=['style_key'])
    generator = AsyncMock(spec=BaseVideoGenerator)
    generator.submit.return_value = 'mock-local-no-provider'
    monkeypatch.setattr('controllers.video.get_generator',lambda _:generator)
    video = await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id,model_config_id=model.id,
        duration=6,resolution='720p',aspect_ratio='9:16',generate_audio=False))
    sent = generator.submit.call_args.kwargs
    assert '50mm' in sent['prompt'] and sent['prompt'].count('我知道。') == 1
    assert video.metadata['cinematic_realism']['revision'] == 'cinematic-realism-v1'
    assert (sent['duration'],sent['resolution'],sent['aspect_ratio'],sent['generate_audio']) == (6,'720p','9:16',False)
    await scene.refresh_from_db()
    assert scene.prompt == '甲对乙：我知道。50mm，持焦在甲眼睛。'


async def test_full_seedance_stale_craft_cache_is_not_reused(configured_creation_agent, monkeypatch):
    from auth.deps import AuthContext
    from models.novel import Novel
    from models.chapter import Chapter
    from models.scene import Scene
    from models.config import AiModelConfig
    from schemas.scene import ChapterPromptOptimization
    from services.storyboard.prompt_batch import submit_batch
    from config import settings
    from pathlib import Path
    monkeypatch.setattr(settings,'CREATION_AGENT_OPTIONAL_SKILLS_PATH',str(Path('prompts/skills/video-optimizers').resolve()))
    project=await Novel.create(name='重拍',style_key='realistic-general')
    chapter=await Chapter.create(novel=project,number=1,name='门口',content='甲听见敲门。')
    scene=await Scene.create(chapter=chapter,sequence=1,prompt='甲听见敲门。',duration=6)
    model=await AiModelConfig.create(name='SD2.5',model='mock',task_type=4,video_model_type='seedance_2_5',
        api_protocol='novelvids',is_active=True,base_url='https://example.invalid',api_key='test')
    body=ChapterPromptOptimization(shots=[dict(scene_id=scene.id,expected_prompt=scene.prompt,generic_prompt=scene.prompt,
        model_config_id=model.id,duration=6,aspect_ratio='9:16',generation_mode='reference',submitted_media=[],
        cached_prompt='旧CG风格',optimization_revision='sd25-realism-v2:c346c75c')])
    task=await submit_batch(chapter.id,body,AuthContext())
    saved=task.request_params['prompt_batch_shots'][0]
    assert saved['cached_prompt'] is None
    assert saved['cinematic_realism']['active']
    assert saved['optimization_revision']=='sd25-realism-v3:c346c75c'
