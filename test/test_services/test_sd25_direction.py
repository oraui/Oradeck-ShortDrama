from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from auth.deps import AuthContext
from models.novel import Novel
from models.chapter import Chapter
from models.scene import Scene
from models.config import AiModelConfig
from schemas.scene import ScenePromptOptimization
from schemas.agent_workflow import CompletePrompt
from services.creation_agent.skill_execution import SkillExecution
from services.storyboard.prompt_optimization import submit_prompt_optimization
from services.storyboard.sd25_direction import (apply_sd25_direction, context_for_scene,
    optimization_revision, photoreal_project, validate_optimized_speech)


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_realism_is_scoped_idempotent_and_preserves_dialogue_and_continuity(language):
    original = '@{栾无咎}（音频2）：在我心里。\n【整集运镜与接戏约束】\n首机位=上镜尾\n@图片3保留站位'
    text, proof = apply_sd25_direction(original, 'seedance_2_5', 'realistic-general', language=language)
    assert original in text and text.count('在我心里。') == 1
    assert proof['photoreal']
    assert apply_sd25_direction(text, 'seedance_2_5', 'realistic-general', language=language)[0] == text
    switched, evidence = apply_sd25_direction(text, 'minimax_h3', 'realistic-general', language=language)
    assert switched == original and evidence is None
    assert apply_sd25_direction(text, 'seedance_2_5', 'anime-japanese', language=language) == (original, None)


@pytest.mark.parametrize('style,custom,expected', [
    ('realistic-general', None, True), ('xianxia-3d', None, False),
    ('anime-japanese', '真人实拍', True), ('realistic-general', '水墨画', False),
    ('realistic-general', '动漫，不是真人', False),
])
def test_explicit_custom_style_controls_realism(style, custom, expected):
    assert photoreal_project(style, custom) is expected


def test_context_uses_current_project_and_rejects_obsolete_speech_tracks():
    project=SimpleNamespace(style_key='realistic-general',custom_style_prompt=None)
    scene=SimpleNamespace(prompt_params={'dialogue':['0s-2s: @{蒯夯}：龙在哪呢？','2s-4s: @{栾无咎}：在我心里。'],
        'lighting_and_atmosphere':'窗外夕光，固定世界方向', 'grade_and_palette':'保留白衣织纹'}, metadata={})
    facts=context_for_scene(project,scene,'CG风格。龙在哪呢？在我心里。')
    assert facts['project_style']['photoreal']
    assert facts['photography'] == {'lighting_and_atmosphere':'窗外夕光，固定世界方向', 'grade_and_palette':'保留白衣织纹'}
    assert [x['speaker'] for x in facts['speech_contract']]==['蒯夯','栾无咎']
    assert context_for_scene(project,scene,'手动改了对白')['speech_contract'] is None
    validate_optimized_speech('@{蒯夯}：龙在哪呢？\n@{栾无咎}：在我心里。',{'sd25_direction':facts})
    for bad in ('@{蒯夯}：龙在哪呢？\n@{蒯夯}：在我心里。',
                '@{蒯夯}：龙在哪呢？\n@{栾无咎}：在我心里。在我心里。'):
        with pytest.raises(ValueError):validate_optimized_speech(bad,{'sd25_direction':facts})


async def test_real_catalog_family_freezes_style_and_requires_named_speaker(configured_creation_agent,monkeypatch):
    from services.ai_task_executor import ai_task_executor
    from config import settings
    monkeypatch.setattr(settings,'CREATION_AGENT_OPTIONAL_SKILLS_PATH',str(Path('prompts/skills/video-optimizers').resolve()))
    project=await Novel.create(name='写实',style_key='realistic-general')
    chapter=await Chapter.create(novel=project,number=1,name='车内',content='师父答话')
    scene=await Scene.create(chapter=chapter,sequence=4,duration=4,prompt='CG风格 @{栾无咎}：在我心里。',
        prompt_params={'dialogue':['1s-3s: @{栾无咎}：在我心里。']})
    model=await AiModelConfig.create(name='SD 2.5 满血全参特价',model='nv-43',task_type=4,
        video_model_type='seedance_2_5',api_protocol='novelvids',is_active=True,base_url='https://example.invalid',api_key='test')
    body=ScenePromptOptimization(model_config_id=model.id,generic_prompt=scene.prompt,generation_mode='reference',duration=4,aspect_ratio='9:16')
    async def generate(kind,facts,contract,**kw):
        assert facts['sd25_direction']['project_style']['photoreal']
        assert facts['cinematic_realism']['active']
        assert facts['cinematic_realism']['revision'] == 'cinematic-realism-v1'
        assert '真人影视级写实' in kw['additional_instructions']
        assert '有来源的布光与电影质感' in kw['additional_instructions']
        assert 'npx --yes skills' not in kw['additional_instructions']
        with pytest.raises(ValueError):await kw['output_validator'](CompletePrompt(prompt='@{蒯夯}：在我心里。'))
        return CompletePrompt(prompt='真人电影摄影，@{栾无咎}（闭口后开口）：在我心里。')
    mocked=AsyncMock(side_effect=generate)
    monkeypatch.setattr(SkillExecution,'generate',mocked)
    task=await submit_prompt_optimization(scene.id,body,AuthContext())
    await ai_task_executor.run(task);await task.refresh_from_db()
    assert task.status==3,task.error_message
    await scene.refresh_from_db();assert scene.prompt==body.generic_prompt
    assert task.request_params['prompt_inputs']['optimization_revision'].startswith('sd25-realism-v3:')
    project.style_key='anime-japanese';await project.save(update_fields=['style_key'])
    other=await submit_prompt_optimization(scene.id,body,AuthContext())
    assert other.id!=task.id
    assert other.request_params['prompt_inputs']['sd25_direction']['project_style']['photoreal'] is False


async def test_runtime_rules_reach_specialist_submissions_without_changing_editor(monkeypatch):
    from services.video.base import BaseVideoGenerator
    from controllers.video import video_controller
    from schemas.video import VideoGenerateRequest
    from test.test_controllers.test_video_controller import _create_scene_with_config
    scene,model=await _create_scene_with_config(prompt='旧稿CG：主角回头。',video_model_type='seedance_2_5')
    project=await Novel.get(id=(await scene.chapter).novel_id)
    project.style_key='realistic-general';await project.save(update_fields=['style_key'])
    scene.metadata={'video_prompt_model':'seedance_2_5','generic_video_prompt':scene.prompt};await scene.save()
    generator=AsyncMock(spec=BaseVideoGenerator);generator.submit.return_value='mock-no-charge'
    monkeypatch.setattr('controllers.video.get_generator',lambda _:generator)
    video=await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id,model_config_id=model.id,
        duration=6,resolution='720p',generate_audio=True))
    sent=generator.submit.call_args.kwargs['prompt']
    assert ('【SD2.5真人写实约束】' in sent or '[SD2.5 photoreal direction]' in sent) and '旧稿CG：主角回头。' in sent
    assert video.metadata['sd25_direction']['photoreal']
    await scene.refresh_from_db();assert scene.prompt=='旧稿CG：主角回头。'


def test_speaker_repetition_in_script_is_preserved_and_revision_tracks_style():
    facts={'sd25_direction':{'speech_contract':[
        {'speaker':'甲','text':'不。'},{'speaker':'乙','text':'不。'}]}}
    validate_optimized_speech('@{甲}：不。\n@{乙}：不。',facts)
    assert optimization_revision('realistic-general')!=optimization_revision('xianxia-3d')
    assert optimization_revision('realistic-general','古装真人')!=optimization_revision('realistic-general','真人都市')


def test_sd25_media_numbers_are_checked_before_generation():
    from prompts.video_optimizer import validate_media_numbers
    with pytest.raises(ValueError,match='超出'):
        validate_media_numbers('@图片2定义主角',{'submitted_media':[{'type':'image','label':'主角'}]},'seedance_2_5')


def test_short_reply_can_be_part_of_another_scripted_line():
    facts = {'sd25_direction': {'speech_contract': [
        {'speaker': '甲', 'text': '不。'}, {'speaker': '乙', 'text': '我不。'}]}}
    validate_optimized_speech('@{甲}：不。\n@{乙}：我不。', facts)
    with pytest.raises(ValueError, match='顺序'):
        validate_optimized_speech('@{乙}：我不。\n@{甲}：不。', facts)


def test_speech_layout_whitespace_is_not_a_missing_or_rewritten_line():
    facts = {'sd25_direction': {'speech_contract': [
        {'speaker': '栾无咎', 'text': ' 姑娘有所不知，也是……也是天机。'},
        {'speaker': '昝青', 'text': ' 天机？'}]}}
    validate_optimized_speech('@{栾无咎}对@{昝青}：姑娘有所不知，也是……也是天机。\n@{昝青}：  天机？', facts)
    validate_optimized_speech('@{栾无咎#古装}对@{昝青}：姑娘有所不知，也是……也是天机。\n@{昝青}：天机？', facts)
    with pytest.raises(ValueError, match='原说话者'):
        validate_optimized_speech('@{昝青}对@{栾无咎}：姑娘有所不知，也是……也是天机。\n@{昝青}：天机？', facts)
    with pytest.raises(ValueError, match='逐字保留'):
        validate_optimized_speech('@{栾无咎}：姑娘有所不知，也是天机。\n@{昝青}：天机？', facts)
    english = {'sd25_direction': {'speech_contract': [{'speaker': 'Alex', 'text': '  We are here.'}]}}
    validate_optimized_speech('@{Alex}: We   are here.', english)
    with pytest.raises(ValueError, match='逐字保留'):
        validate_optimized_speech('@{Alex}: Wearehere.', english)


@pytest.mark.parametrize('stale', [False, True])
async def test_batch_rejects_swapped_speaker_cache_and_rebuilds_stale_draft(configured_creation_agent, monkeypatch, stale):
    from config import settings
    from schemas.scene import ChapterPromptOptimization
    from services.storyboard.prompt_batch import submit_batch
    from services.ai_task_executor import ai_task_executor
    monkeypatch.setattr(settings, 'CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    project = await Novel.create(name='车厢', style_key='realistic-general')
    chapter = await Chapter.create(novel=project, number=3, name='答话', content='原文')
    scene = await Scene.create(chapter=chapter, sequence=4, duration=4, prompt='@{栾无咎}：在我心里。',
        prompt_params={'dialogue': ['1s-3s: @{栾无咎}：在我心里。']})
    model = await AiModelConfig.create(name='SD2.5', model='nv-43', task_type=4,
        video_model_type='seedance_2_5', api_protocol='novelvids', is_active=True, base_url='https://example.invalid', api_key='test')
    generate = AsyncMock(return_value=CompletePrompt(prompt='@{栾无咎}：在我心里。'))
    monkeypatch.setattr(SkillExecution, 'generate', generate)
    body = ChapterPromptOptimization(shots=[dict(scene_id=scene.id, expected_prompt=scene.prompt, generic_prompt=scene.prompt,
        model_config_id=model.id, duration=4, aspect_ratio='9:16', generation_mode='reference', submitted_media=[],
        cached_prompt='@{栾无咎}正在听。\n@{蒯夯}：在我心里。',
        optimization_revision='old' if stale else optimization_revision(project.style_key))])
    task = await submit_batch(chapter.id, body, AuthContext())
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status == 3, task.error_message
    if stale:
        assert task.response_data['saved_scene_ids'] == [scene.id]
        generate.assert_awaited_once()
    else:
        assert task.response_data['failed_scene_ids'] == [scene.id]
        assert '原说话者' in task.response_data['errors'][0]['message']
        generate.assert_not_awaited()
    await scene.refresh_from_db()
    assert scene.prompt == '@{栾无咎}：在我心里。'
