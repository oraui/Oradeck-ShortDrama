"""Shared directing rules reach generic drafts, optimizers and every provider."""
from unittest.mock import AsyncMock

import pytest

from prompts.skill_pack import SkillSnapshot, instructions, snapshot_skills
from prompts.storyboard import format_storyboard_prompt
from prompts.video_optimizer import render_optimizer_instructions
from prompts.video_performance import apply_performance_rules, render_performance_rules
from services.storyboard.validation import validate_skill_storyboard_timing
from services.video.base import BaseVideoGenerator
from test.test_services.test_prompt_language import _shot


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_shared_rules_are_in_new_generic_drafts_and_frozen_creative_instructions(language):
    shot = _shot()
    shot.dialogue = ['0s-2s: @{李舟}（哽咽）：我会回来。']
    before = shot.model_dump()
    text = format_storyboard_prompt(shot, language)
    assert render_performance_rules(language) in text
    assert '我会回来。' in text
    assert shot.model_dump() == before
    frozen = SkillSnapshot.model_validate(snapshot_skills())
    for skill in ('storyboard', 'video'):
        contract = instructions(frozen, language, skill)
        assert ('queued line reading' if language == 'en' else '不是逐人排队念稿') in contract
        assert ('smooth rack focus' if language == 'en' else '连续移焦') in contract
        assert ('initial state -> concrete stimulus' if language == 'en' else '起始情绪→具体刺激') in contract
        assert ('foreground shoulder' if language == 'en' else '前景肩背') in contract


def test_shared_optimizer_contract_overrides_rigid_turn_taking_without_losing_model_syntax():
    text = render_optimizer_instructions('example', {'SKILL.md': 'Reference format uses <Subject N>.'})
    assert 'takes precedence over mechanical turn-taking' in text
    assert 'Only story- or user-required interruptions' in text
    assert 'Consistent mixing must not flatten emotion' in text
    assert 'focus does not transfer voice ownership' in text
    assert 'Reference format uses <Subject N>.' in text
    assert 'intended listener' in text and 'neutral expression' in text
    assert 'Mentioning a third person never redirects' in text
    assert 'An audio-disabled channel changes sound delivery, never the scene' in text
    assert 'natural articulation and reciprocal listening' in text


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_runtime_rule_is_idempotent_and_switches_audio_mode_without_touching_content(language):
    original = 'detailed_description:\n<Subject 2> (S1) says <d>[Chinese] 我会回来。</d> <Picture 6>\n'
    audible = apply_performance_rules(original, language, generate_audio=True)
    assert apply_performance_rules(audible, language, generate_audio=True) == audible
    silent = apply_performance_rules(audible, language, generate_audio=False)
    assert original.rstrip() in silent
    assert silent.count('我会回来。') == 1 and silent.count('<Picture 6>') == 1
    assert ('本次不请求生成声轨' if language == 'zh' else 'No generated audio track is requested') in silent
    assert ('说话者仍按原句正常张口' if language == 'zh' else 'speakers visibly articulate their exact lines') in silent
    assert ('无忽高忽低' if language == 'zh' else 'no gain jumps') not in silent
    assert ('OS闭口仍有眼神和呼吸反应' if language == 'zh' else 'Closed-mouth OS still permits') in silent
    assert ('前景肩背不等于听话人' if language == 'zh' else 'foreground shoulders are not automatically addressees') in silent
    switched = apply_performance_rules(silent, 'en' if language == 'zh' else 'zh', generate_audio=True)
    assert switched.count('[Shared performance and focus]') + switched.count('【通用表演与焦点】') == 1


def dialogue(lines, narration=()):
    shot = _shot()
    shot.dialogue = lines
    shot.narration = list(narration)
    return shot


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_silent_shot_replaces_dialogue_performance_rules_in_draft_and_submission(language):
    shot = dialogue([])
    shot.sound_design = '车轮声，无对白、旁白或内心OS。'
    draft = format_storyboard_prompt(shot, language)
    rules = render_performance_rules(language, speech_expected=False)
    assert rules in draft
    normal = apply_performance_rules('车内静默。', language, generate_audio=False)
    silent = apply_performance_rules(normal, language, generate_audio=False, speech_expected=False)
    assert rules in silent
    assert render_performance_rules(language, generate_audio=False) not in silent
    assert apply_performance_rules(silent, language, speech_expected=False) == silent


@pytest.mark.parametrize('specialized', [False, True])
async def test_silent_shot_normal_submission_has_no_voice_upload_and_no_dialogue_performance(monkeypatch, specialized):
    from controllers.video import video_controller
    from models.config import GeneralConfig
    from schemas.video import VideoGenerateRequest
    from services.video.capabilities import capabilities_for_config
    from test.test_controllers.test_video_controller import _create_scene_with_config

    await GeneralConfig.update_or_create(id=1, defaults={'prompt_language': 'zh'})
    generic = '车内两人坐着。无对白、旁白或内心OS，仅车轮和衣料声。'
    scene, config = await _create_scene_with_config(prompt=generic,
        video_model_type='minimax_h3', api_protocol='novelvids')
    scene.prompt_params = {'dialogue': [], 'narration': []}
    if specialized:
        scene.prompt = 'subject_definitions:\nsummary:\nTwo seated passengers. No dialogue, narration or voiceover.'
        scene.metadata = {'video_prompt_model': 'minimax_h3', 'generic_video_prompt': generic}
    await scene.save()
    generator = AsyncMock(spec=BaseVideoGenerator)
    generator.submit.return_value = 'mock-silent-shot'
    monkeypatch.setattr('controllers.video.get_generator', lambda config: generator)
    upload = AsyncMock()
    monkeypatch.setattr('services.video.voice_references._provider_audio_url', upload)
    caps = capabilities_for_config(config)
    await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id,
        model_config_id=config.id, resolution=caps.default_resolution, aspect_ratio='9:16', generate_audio=False))
    sent = generator.submit.call_args.kwargs
    assert render_performance_rules('zh', speech_expected=False) in sent['prompt']
    assert sent['reference_audios'] == []
    upload.assert_not_awaited()


@pytest.mark.parametrize('language', ['zh', 'en'])
@pytest.mark.parametrize('newline', ['\n', '\r\n'])
def test_refresh_rules_preserves_directly_appended_tail_and_camera_ledgers(language, newline):
    original = '<Subject 2> says <d>原话。</d> <Picture 3>'
    legacy = apply_performance_rules(original,language,generate_audio=True)
    suffix = '\n@{参考图:novelvids:continuity-tail}为上一镜尾帧\n\n【整集运镜与接戏约束】\n首机位=男方肩背\n尾机位=女主右前侧'
    text = apply_performance_rules((legacy+suffix).replace('\n',newline), language, generate_audio=False)
    assert text.count('【通用表演与焦点】')+text.count('[Shared performance and focus]')==1
    assert original in text
    assert suffix.replace('\n',newline).strip() in text
    assert ('本次不请求生成声轨' if language=='zh' else 'No generated audio track is requested') in text
    assert apply_performance_rules(text,language,generate_audio=False)==text


async def platform_profile(config):
    """Silent catalog-only models are supplied by the platform, not native enums."""
    from services.video.capabilities import capabilities_for
    if config.video_model_type not in ('grok_imagine_video_1_5', 'muse_video'):
        return
    raw = capabilities_for('minimax_h3', 'novelvids').public_dict()
    raw.update(supports_audio=False, default_generate_audio=False, max_reference_images=1,
               max_reference_audios=0, max_reference_videos=0)
    config.scope = 'studio_platform'
    config.processing_options = {'video_capabilities': raw}
    await config.save()


@pytest.mark.parametrize('cue', ['抢话', '插话', '打断', '叠话', 'overlapping', 'interruption', 'interjection'])
def test_explicit_brief_interjection_can_overlap_without_rewriting_words(cue):
    shot = dialogue(['0s-2.3s: @{李舟}（认真）：你先听我说完。', f'2s-4s: @{{阿青}}（{cue}）：可我已经知道了。'])
    before = shot.model_dump()
    validate_skill_storyboard_timing(shot)
    assert shot.model_dump() == before


@pytest.mark.parametrize('lines,narration', [
    (['0s-2.3s: @{李舟}（认真）：你先听我说完。', '2s-4s: @{阿青}（认真）：不要打断我。'], []),
    (['0s-2.3s: @{李舟}（认真）：你先听我说完。', '2s-4s: @{阿青}（不抢话）：我知道了。'], []),
    (['0s-2.3s: @{李舟}（认真）：你先听我说完。', '2s-4s: @{李舟}（插话）：我知道了。'], []),
    (['0s-2.3s: @{李舟#旧衣}（认真）：你先听我说完。', '2s-4s: @{李舟#新衣}（插话）：我知道了。'], []),
    (['0s-3.5s: @{李舟}（认真）：你先听我说完。', '2s-4s: @{阿青}（插话）：我知道了。'], []),
    (['2s-4s: @{阿青}（抢话）：我知道了。'], ['0s-2.3s: @{李舟}（内心OS）：他不能知道。']),
    (['0s-2.3s: @{李舟}（认真）：听我说。', '2s-4s: @{阿青}（插话）：什么？', '2.1s-2.8s: @{小白}（插话）：别吵。'], []),
    # The intervening short line must not hide a long, still-active narration.
    (['1s-1.5s: @{阿青}（插话）：什么？', '2s-4s: @{小白}（插话）：别吵。'], ['0s-4s: 旁白（低声）：当时谁也没有离开。']),
])
def test_accidental_overlap_os_self_overlap_and_unreadable_crowding_are_rejected(lines, narration):
    with pytest.raises(ValueError, match='重叠'):
        validate_skill_storyboard_timing(dialogue(lines, narration))


@pytest.mark.parametrize('model,protocol', [
    ('minimax_h3', 'minimax'),
    ('minimax_h3_autodl', 'autodl'),
    ('seedance_2', 'volcengine_ark'),
    ('wan_3', 'dashscope'),
    ('grok_imagine_video_1_5', 'novelvids'),
    ('muse_video', 'novelvids'),
])
@pytest.mark.parametrize('specialized', [False, True])
@pytest.mark.parametrize('language', ['zh', 'en'])
async def test_all_provider_submissions_include_shared_direction_and_preserve_saved_draft(monkeypatch, model, protocol, specialized, language):
    from controllers.video import video_controller
    from models.config import GeneralConfig
    from schemas.video import VideoGenerateRequest
    from services.video.capabilities import capabilities_for_config
    from test.test_controllers.test_video_controller import _create_scene_with_config

    original = '两人在柜台前交谈，原产品印刷诺特兰德保留。'
    await GeneralConfig.update_or_create(id=1, defaults={'prompt_language': language})
    scene, config = await _create_scene_with_config(prompt=original, video_model_type=model, api_protocol=protocol)
    await platform_profile(config)
    if specialized:
        scene.metadata = {'video_prompt_model': model, 'generic_video_prompt': original}
        await scene.save()
    caps = capabilities_for_config(config)
    generator = AsyncMock(spec=BaseVideoGenerator)
    generator.submit.return_value = 'mock-accepted-only'
    monkeypatch.setattr('controllers.video.get_generator', lambda config: generator)
    await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id, model_config_id=config.id,
        resolution=caps.default_resolution, aspect_ratio=caps.default_aspect_ratio, generate_audio=caps.supports_audio))
    sent = generator.submit.call_args.kwargs['prompt']
    assert render_performance_rules(language, generate_audio=caps.supports_audio) in sent
    assert '诺特兰德' in sent
    assert generator.submit.call_args.kwargs['generate_audio'] == caps.supports_audio
    await scene.refresh_from_db()
    assert scene.prompt == original


async def test_shared_runtime_rule_is_counted_in_final_budget_before_any_paid_request(monkeypatch):
    from controllers.video import video_controller
    from schemas.video import VideoGenerateRequest
    from services.video.unified import UnifiedVideoGenerator
    from test.test_controllers.test_video_controller import _create_scene_with_config

    scene, config = await _create_scene_with_config(prompt='文' * 3980,
        video_model_type='grok_imagine_video_1_5', api_protocol='novelvids')
    await platform_profile(config)
    generator = UnifiedVideoGenerator(config)
    send = AsyncMock(return_value={'id': 'must-not-submit'})
    monkeypatch.setattr(generator, '_request', send)
    monkeypatch.setattr('controllers.video.get_generator', lambda config: generator)
    video = await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id, model_config_id=config.id,
        resolution='768p', aspect_ratio='9:16', generate_audio=False))
    assert video.status == 4 and '4000' in video.metadata['error']
    send.assert_not_awaited()
    await scene.refresh_from_db()
    assert scene.prompt == '文' * 3980
