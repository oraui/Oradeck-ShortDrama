from prompts.video import (
    inject_last_frame_continuity_prompt,
    render_last_frame_continuity_instruction,
    strip_editor_voice_reference_header,
    strip_last_frame_continuity_prompt,
)


def test_尾帧首帧指令注入幂等且替换旧引用():
    first_mention = "@{参考图片:%2Fmedia%2Flast-frame-1.png}"
    second_mention = "@{参考图片:%2Fmedia%2Flast-frame-2.png}"
    original = "【镜头描述】\n人物从门外进入"

    first = inject_last_frame_continuity_prompt(original, first_mention)
    assert first.startswith(f'【首帧衔接】\n首帧参考：{first_mention}')
    assert inject_last_frame_continuity_prompt(first, first_mention) == first

    replaced = inject_last_frame_continuity_prompt(first, second_mention)
    assert second_mention in replaced
    assert first_mention not in replaced
    assert replaced.endswith(original)
    assert render_last_frame_continuity_instruction(second_mention) in replaced


def test_existing_bilingual_continuity_sections_can_be_replaced_without_templates():
    for heading in ("【首帧衔接】", "[First-frame continuity]"):
        original = heading + "\nOld reference.\n\nSaved prompt."
        result = inject_last_frame_continuity_prompt(original, "new-reference")
        assert result.endswith("Saved prompt.")
        assert "Old reference." not in result


def test_legacy_json_is_rendered_only_for_submission_and_uses_the_task_language():
    import json
    from prompts.video import normalize_last_frame_continuity_prompt
    mention = '@{参考图片:uploads%2Fframe.png}'
    saved = json.dumps({'first_frame_reference': mention}) + '\n\nOriginal dialogue and action.'
    for language, label in [('zh', '首帧参考：'), ('en', 'First-frame reference: ')]:
        result = normalize_last_frame_continuity_prompt(saved, language)
        assert label + mention in result
        assert 'first_frame_reference' not in result
        assert result.endswith('Original dialogue and action.')
        assert normalize_last_frame_continuity_prompt(result, language) == result
    assert saved.startswith('{"first_frame_reference":')


def test_only_stale_editor_voice_header_is_removed_not_native_speech_or_manual_cues():
    body = ('subject_definitions:\n<Audio 1> is the voice for <Subject 1> (S1).\n'
            'summary:\nActor speaks: <d>[Chinese] 原话不变。</d>\n'
            'Manual audio cue: @audio2.\n')
    header = ('【角色 / 道具 / 场景引用】\n角色音色参考：\n'
              '@音频1 对应角色 @{甲}；音色样本。\n'
              '@音频2 对应角色 @{乙}；音色样本。\n'
              '@音频3 对应角色 @{丙}；音色样本。\n\n')
    result = strip_editor_voice_reference_header(header + body)
    assert result.endswith(body)
    assert '@音频3' not in result and '角色音色参考' not in result
    assert strip_editor_voice_reference_header(result) == result
    assert strip_editor_voice_reference_header(body) == body
    assert strip_editor_voice_reference_header('Voice references:\r\n@audio3 stale binding\r\n'+body)==body


def test_strip_last_frame_continuity_prompt_removes_zh_en_and_legacy_prefixes():
    for prefix in (
        "【首帧衔接】\n首帧参考：@{参考图片:%2Fmedia%2Ftail.png}\n\n",
        "[First-frame continuity]\nFirst-frame reference: @{参考图片:%2Fmedia%2Ftail.png}\n\n",
        '{"first_frame_reference": "@{参考图片:old}"}\n\n',
    ):
        assert strip_last_frame_continuity_prompt(prefix + "镜头正文动作") == "镜头正文动作"
    assert strip_last_frame_continuity_prompt("纯镜头正文") == "纯镜头正文"
