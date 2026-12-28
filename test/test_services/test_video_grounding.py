import pytest

from services.video.grounding import ground_subject_images, reference_grounding, has_numbered_images, validate_named_media, bind_text_only_props


def test_generated_voice_header_is_bound_to_final_speaking_forms_and_audio_order():
    from services.storyboard.h3_direction import bind_direction_voices
    header = ('subject_definitions:\n<Subject 1> is @{客人}.\n<Subject 2> is @{摊主}.\n'
              '<Subject 3> is @{摊主#补丁道袍}.\n'
              '<Subject 3> is the wardrobe form of <Subject 2>, the same person.\n'
              '<Audio 1> is the timbre reference for <Subject 1>.\n'
              '<Audio 2> is the timbre reference for <Subject 2>, <Subject 3>.')
    body = '\n\nsummary:\n<Subject 2> (S1) <d>闭嘴！</d>'
    prompt = header + body
    for voices, expected in [
        ([{'index': 2, 'subjects': ['摊主']}, {'index': 1, 'subjects': ['客人']}],
         ['<Audio 1> is the timbre reference for <Subject 1>.', '<Audio 2> is the timbre reference for <Subject 2>.']),
        ([{'index': 1, 'subjects': ['摊主']}, {'index': 2, 'subjects': ['摊主#补丁道袍']}],
         ['<Audio 1> is the timbre reference for <Subject 2>.', '<Audio 2> is the timbre reference for <Subject 3>.']),
        ([], []),
    ]:
        fixed = bind_direction_voices(prompt, voices)
        assert fixed.endswith(body)
        assert [line for line in fixed.splitlines() if line.startswith('<Audio')] == expected
        assert bind_direction_voices(fixed, voices) == fixed
        validate_named_media(fixed, [], [], voices)
    manual = prompt + '\nUse <Audio 2> for this entrance.'
    assert bind_direction_voices(manual, []) == manual
    with pytest.raises(ValueError, match='音色错配'):
        validate_named_media(manual, [], [], [])
from services.video.content import prepare_video_content


def subjects():
    return [{'name': name, 'images': [name + '.png']} for name in
            ['银锭', '管家', '男主', '徒弟', '锣', '木匣', '拂尘', '桌', '场景']]


def test_tail_does_not_push_location_out_of_actual_provider_content_or_reorder_voices():
    original = subjects()
    kept, omitted = ground_subject_images(original, 9, ['tail.png'],
        essential_names={'管家', '男主', '徒弟', '场景'})
    prepared = prepare_video_content(prompt='@{场景} @{男主}', subjects=kept,
        generation_mode='reference', max_reference_images=9, reference_images=['tail.png'])
    urls = [i['image_url']['url'] for i in prepared.items if i['type'] == 'image_url']
    assert '场景.png' in urls and 'tail.png' in urls and '桌.png' not in urls
    assert len(urls) == 9 and omitted == ['桌']
    assert [s['name'] for s in kept] == [s['name'] for s in original]
    assert all(s['images'] for s in original)  # No in-place mutation.
    assert '[图8]' in prepared.prompt and '[图3]' in prepared.prompt


def test_numbered_specialist_draft_is_not_silently_reindexed():
    with pytest.raises(ValueError, match='场景'):
        ground_subject_images(subjects(), 9, ['tail.png'], essential_names={'场景'}, numbered_draft=True)
    kept, _ = ground_subject_images(subjects(), 9, [], essential_names={'场景'}, numbered_draft=True)
    assert kept == subjects()


def test_too_many_required_images_and_missing_files_fail_before_submission():
    with pytest.raises(ValueError, match='超过'):
        ground_subject_images(subjects(), 3, ['tail.png'], essential_names={'男主', '管家', '场景'})
    with pytest.raises(ValueError, match='缺失'):
        ground_subject_images([{'name': '场景', 'images': []}], 9, [], essential_names={'场景'})


def test_final_identity_binding_uses_retained_indexes_and_separates_os_from_speech():
    ss = [{'name': '男主', 'images': ['master']}, {'name': '管家', 'images': ['steward']}]
    voices = [{'index': 2, 'subjects': ['男主']}, {'index': 1, 'subjects': ['管家']}]
    params = {'dialogue': ['0s-2s: @{管家}（客气）：请。'],
              'narration': ['2s-4s: @{男主}（内心OS）：怎么办？']}
    text, evidence = reference_grounding(ss, ['master', 'steward'], voices, params,
                                        '请。怎么办？', generate_audio=True)
    assert evidence['timings_applied']
    assert '管家=[图2]' in text and '男主=[图1]' in text
    assert '管家=音色[音频1]' in text and '男主=音色[音频2]' in text
    assert '0s-2s：管家；现场对白' in text and '2s-4s：男主；内心OS' in text
    assert '请。' not in text and '怎么办？' not in text
    silent, evidence = reference_grounding(ss, ['master', 'steward'], [], params, '', generate_audio=False)
    assert '音色' not in silent and '现场对白' not in silent
    assert not evidence['timings_applied']


def test_manually_changed_words_never_inherit_old_speech_schedule():
    text, evidence = reference_grounding([], [], [], {'dialogue': ['0s-2s: @{甲}：旧句。']},
                                        '新句。', generate_audio=True)
    assert not evidence['timings_applied'] and '0s-2s' not in text


def test_question_answer_binds_native_subject_picture_voice_and_preserves_set_geometry():
    ss = [{'name': '栾无咎', 'images': ['hero']}, {'name': '蒯夯', 'images': ['apprentice']},
          {'name': '车厢', 'images': ['set']}, {'name': '车帘', 'images': ['curtain']}]
    voices = [{'index': 2, 'subjects': ['栾无咎']}, {'index': 1, 'subjects': ['蒯夯']}]
    prompt = ('subject_definitions:\n<Subject 7> is @{栾无咎} from <Picture 1>.\n'
              '<Subject 3> is @{蒯夯} from <Picture 2>.\n龙在哪呢？在我心里。')
    params = {'dialogue': ['9.2s-10.8s: @{蒯夯}：龙在哪呢？', '10.8s-12.5s: @{栾无咎}：在我心里。']}
    text, evidence = reference_grounding(ss, ['hero', 'apprentice', 'set', 'curtain'], voices,
        params, prompt, generate_audio=True, location_names={'车厢'})
    assert evidence['timings_applied']
    answer = next(line for line in text.splitlines() if line.startswith('10.8s-12.5s'))
    assert '音色[音频2]' in answer and '栾无咎/<Subject 7>/[图1]' in answer
    assert '发言前先让此人的脸与嘴可见' in answer and '听者闭口接收' in answer
    assert '车厢为空间结构依据' in text and '车帘为空间结构依据' not in text
    assert '不能增删开口' in text
    assert '龙在哪呢？' not in text and '在我心里。' not in text


def test_offscreen_voice_does_not_force_speaker_into_frame_and_numbers_are_preserved():
    text, evidence = reference_grounding([], [], [], {'dialogue': ['0s-2s: @{管家}（画外）：请进。']},
        '请进。', generate_audio=True)
    assert evidence['timings_applied'] and '不因此强行入画' in text and '只有此人的嘴' not in text
    assert all(has_numbered_images(p) for p in ('[图8]', '[图片8]', '<Picture 2>', '@image3', '@图片1'))
    assert not has_numbered_images('@{男主}在第2镜走到桌前')


def test_reference_only_channel_keeps_current_performance_and_validates_speaker_order():
    from services.storyboard.h3_contract import confirmed_speech, validate_speech
    lines = ['0s-1s: @{乙}：等我。', '1s-2s: @{甲}：好！']
    params = {'dialogue': lines}
    base = '\n'.join(lines)
    events = confirmed_speech(params, base)
    assert not confirmed_speech(params, base.replace('@{乙}', '@{甲}'))
    prompt = ('subject_definitions:\n<Subject 1> is @{甲}.\n<Subject 2> is @{乙}.\n'
              '<Subject 2> (S1) <d>[Chinese] 等我。</d>\n<Subject 1> (S2) <d>[Chinese] 好！</d>')
    validate_speech(prompt, events)
    with pytest.raises(ValueError, match='首次发言顺序'):
        validate_speech(prompt + '\n<Audio 1> is the timbre of <Subject 1> (S1).', events)
    for bad in (prompt.replace('好！', '好的。'), prompt.replace('<Subject 2> (S1)', '<Subject 1> (S1)'),
                prompt.replace('(S2)', '(S1)'), prompt + '<d>好！</d>'):
        with pytest.raises(ValueError):
            validate_speech(bad, events)
    voices = [{'index': 2, 'subjects': ['乙']}]
    text, receipt = reference_grounding([], [], voices, params, prompt, generate_audio=False,
        bind_performance=True, speech_source=base)
    assert receipt['timings_applied'] and '乙=音色[音频2]' in text and '乙/<Subject 2>' in text
    with pytest.raises(ValueError, match='音色错配'):
        validate_named_media(prompt + '\n<Audio 1> is the timbre for @{乙}.', [], [], voices)


def test_speaker_binding_does_not_erase_scripted_interjection_overlap():
    text, evidence = reference_grounding([], [], [], {'dialogue': [
        '0s-3s: @{甲}：听我说完。', '2s-4s: @{乙}（插话）：等等！']},
        '听我说完。等等！', generate_audio=True)
    assert evidence['timings_applied'] and '重叠时段分别保持各自声源与口型' in text
    assert '本句结束才交给下一位' not in text


def test_native_identity_numbers_must_match_final_images_and_own_voice():
    ss = [{'name': '男主', 'images': ['master']}, {'name': '管家', 'images': ['steward']}]
    prompt = ('subject_definitions:\n<Subject 1> is @{男主} from <Picture 1>.\n'
              '<Subject 2> is @{管家} from <Picture 2>.\n'
              '<Audio 1> is the timbre of <Subject 2>.\n<Audio 2> is the timbre of <Subject 1>.')
    voices = [{'index': 1, 'subjects': ['管家']}, {'index': 2, 'subjects': ['男主']}]
    validate_named_media(prompt, ss, ['master', 'steward'], voices)
    with pytest.raises(ValueError, match='参考图错配'):
        validate_named_media(prompt, ss, ['steward', 'master'], voices)
    with pytest.raises(ValueError, match='音色错配'):
        validate_named_media(prompt, ss, ['master', 'steward'], list(reversed([
            {'index': 2, 'subjects': ['管家']}, {'index': 1, 'subjects': ['男主']} ])))
    validate_named_media(prompt, ss, ['master', 'steward'], None)  # Silent channel.


def test_same_number_still_in_range_cannot_silently_become_a_continuity_tail():
    prompt = 'subject_definitions:\n<Subject 9> is @{桌子} from <Picture 9>.'
    ss = [{'name': '桌子', 'images': []}]
    with pytest.raises(ValueError, match='桌子.*第9张'):
        validate_named_media(prompt, ss, [str(i) for i in range(8)] + ['tail'], [])


def test_first_shot_self_correction_is_rejected_with_actual_asset_not_tail_speculation():
    from prompts.video_optimizer import validate_media_numbers
    names = ['车帘', '蒯夯', '栾无咎', '干粮袋', '面饼', '北行马车车厢']
    ss = [{'name': name, 'images': [f'{i}.png']} for i, name in enumerate(names)]
    images = [s['images'][0] for s in ss]
    facts = {'submitted_media': [{'type': 'image', 'label': name} for name in names]}
    bad = 'subject_definitions:\n<Subject 3> is @{蒯夯}, referenced from <Picture 6>? No—from <Picture 2>.'
    with pytest.raises(ValueError, match='参考图错配') as error:
        validate_named_media(bad, ss, images, [])
    assert '北行马车车厢' in str(error.value) and '实际对应第2张图' in str(error.value)
    assert '尾帧' not in str(error.value)
    with pytest.raises(ValueError, match='自我纠正'):
        validate_media_numbers(bad, facts, 'minimax_h3')
    good = bad.replace('<Picture 6>? No—from <Picture 2>', '<Picture 2>')
    validate_media_numbers(good, facts, 'minimax_h3')
    validate_named_media(good, ss, images, [])


def test_transformation_can_explicitly_reference_two_resolved_forms_of_one_asset():
    ss = [{'name': '沈知微', 'asset_id': 222, 'variant_id': None, 'images': ['ancient']},
          {'name': '沈知微#现代', 'asset_id': 222, 'variant_id': 19, 'images': ['modern']},
          {'name': '产品', 'asset_id': 226, 'images': ['bottle']}]
    prompt = ('subject_definitions:\n<Subject 1> is @{沈知微}, from <Picture 1> and <Picture 2>; '
              'the modern look is <Picture 2>, referenced through @{沈知微#现代}.\n'
              '<Subject 2> is @{产品} from <Picture 3>.\n<Audio 1> is the timbre of <Subject 1>.')
    voices = [{'index': 1, 'subjects': ['沈知微', '沈知微#现代']}]
    validate_named_media(prompt, ss, ['ancient', 'modern', 'bottle', 'tail'], voices)
    with pytest.raises(ValueError, match='参考图错配'):
        validate_named_media(prompt, ss, ['ancient', 'tail', 'bottle', 'modern'], voices)
    with pytest.raises(ValueError, match='音色错配'):
        validate_named_media(prompt, ss, ['ancient', 'modern', 'bottle'], [{'index': 2, 'subjects': ['沈知微']}])
    # Missing, unmentioned, unrelated or merely similarly named forms must fail.
    with pytest.raises(ValueError, match='参考图错配'):
        validate_named_media(prompt, ss[:1] + ss[2:], ['ancient', 'modern', 'bottle'], voices)
    with pytest.raises(ValueError, match='参考图错配'):
        validate_named_media(prompt.replace('@{沈知微#现代}', '现代造型'), ss, ['ancient', 'modern', 'bottle'], voices)
    for foreign_owner in (999, None):
        foreign = [ss[0], {**ss[1], 'asset_id': foreign_owner}, ss[2]]
        with pytest.raises(ValueError, match='参考图错配'):
            validate_named_media(prompt, foreign, ['ancient', 'modern', 'bottle'], voices)
    with pytest.raises(ValueError, match='参考图错配'):
        validate_named_media(prompt.replace('referenced through @{沈知微#现代}', 'held with @{产品}'),
                             ss, ['ancient', 'bottle', 'modern'], voices)


def test_only_explicitly_approved_omitted_prop_becomes_text_only_without_touching_dialogue():
    prompt = ('subject_definitions:\n<Subject 9> is @{桌子} from <Picture 9>, with four planted legs.\n'
              'retention_analysis:\nThe table follows <Picture 9>.\n'
              '<d>[Chinese] 看图<Picture 9>和@{桌子}。</d>')
    ss = [{'name': '桌子', 'images': []}]
    assert bind_text_only_props(prompt, ss, set()) == (prompt, [])
    text, evidence = bind_text_only_props(prompt, ss, {'桌子'})
    assert evidence[0]['former_picture_indexes'] == [9]
    assert 'four planted legs' in text and '<Subject 9>' in text
    assert '@{桌子}' not in text.partition('<d>')[0]
    assert '<d>[Chinese] 看图<Picture 9>和@{桌子}。</d>' in text
    assert bind_text_only_props(text, ss, {'桌子'}) == (text, [])
    assert bind_text_only_props(prompt, [{'name':'桌子','images':['table']}], {'桌子'}) == (prompt, [])
    saved, _ = bind_text_only_props(prompt, ss, {'桌子'}, keep_markers=True)
    assert '@{桌子}' in saved.partition('<d>')[0]
    assert 'from <Picture 9>' not in saved
    submitted, receipt = bind_text_only_props(saved, ss, {'桌子'})
    assert '@{桌子}' not in submitted.partition('<d>')[0] and receipt[0]['name']=='桌子'


def test_ambiguous_picture_ownership_is_never_repaired_by_guessing():
    prompt = 'subject_definitions:\n<Subject 1> is @{桌子} from <Picture 9>.\n<Subject 2> is @{人物} from <Picture 9>.'
    with pytest.raises(ValueError, match='多个资产'):
        bind_text_only_props(prompt, [{'name':'桌子','images':[]}], {'桌子'})


def test_delivered_lines_carry_each_actors_own_final_audio_even_in_legacy_prose():
    from services.storyboard.h3_contract import bind_utterances
    native = ('subject_definitions:\n<Subject 2> is @{师父#行装}.\n<Subject 4> is @{徒弟}.\n'
              '<Subject 4> turns to his master and asks: <d>[Chinese] 走吗？</d>\n'
              '<Subject 2> (S2) <d>[Chinese] 走。</d>')
    events = [dict(speaker='徒弟', voice_id=1, words='走吗？', start=0, end=1),
              dict(speaker='师父#行装', voice_id=2, words='走。', start=1, end=2)]
    prompt, receipt = bind_utterances(native, events, [
        dict(index=1, subjects=['师父#行装']), dict(index=2, subjects=['徒弟'])])
    assert '<Audio 2> (timbre only). <Subject 4> (S1) <d>[Chinese] 走吗？</d>' in prompt
    assert '<Audio 1> (timbre only). <Subject 2> (S2) <d>[Chinese] 走。</d>' in prompt
    assert [line['audio_index'] for line in receipt] == [2, 1]
    assert prompt.count('<d>') == 2
    assert bind_utterances(native, [], [])[0] == native


def test_native_subject_declarations_keep_names_on_the_wire():
    from services.video.content import prepare_video_content, render_reference_prompt
    prompt = ('subject_definitions:\n<Subject 3> is @{摊主}, matched to <Picture 2>.\n'
              '<Subject 4> is @{来客}, matched to <Picture 1>.\n摊主拢银，来客开口。')
    prepared = prepare_video_content(prompt=prompt, generation_mode='reference', max_reference_images=9,
        subjects=[{'name':'来客','images':['outside']}, {'name':'摊主','images':['behind']}])
    wire = render_reference_prompt(prepared, [], [], [])
    assert '<Subject 3> is 摊主, matched to <Picture 2>.' in wire
    assert '<Subject 4> is 来客, matched to <Picture 1>.' in wire
    assert [i['image_url']['url'] for i in prepared.items[1:]] == ['outside', 'behind']


def test_h3_generated_picture_bindings_follow_shared_content_and_actual_tail():
    from services.storyboard.h3_direction import bind_direction_images
    subjects = [{'name': '师父', 'images': ['robe']}, {'name': '师父#道袍', 'images': ['robe']},
                {'name': '管家', 'images': ['coat']}]
    prompt = ('subject_definitions:\n<Subject 1> is @{师父}, matched to <Picture 1>.\n'
              '<Subject 2> is @{师父#道袍}, matched to <Picture 2>.\n'
              '<Subject 3> is @{管家}, matched to <Picture 3>.\n'
              '<Picture 4> supplies the preceding end state.\n\nsummary:\nunchanged')
    fixed = bind_direction_images(prompt, subjects, ['robe', 'coat', 'tail'], 3)
    assert '@{师父#道袍}, matched to <Picture 1>' in fixed
    assert '@{管家}, matched to <Picture 2>' in fixed
    assert '<Picture 3> supplies the preceding end state.' in fixed
    assert 'preceding end state' not in bind_direction_images(fixed, subjects, ['robe', 'coat'], None)
    manual = prompt + '\nHold on <Picture 3>.'
    assert bind_direction_images(manual, subjects, ['robe', 'coat'], None) == manual

