"""Model-directed pace, voice timeline structure and retry preservation."""
from test.agent_stream_fixtures import streaming_model
import json

import pytest

from prompts.skill_pack import ROOT, FILES, SkillSnapshot, instructions
from services.storyboard.speech_tracks import SpeechContent
from test.test_services.test_prompt_language import _shot


def snapshot(with_timing=True):
    contents = {name: (ROOT / filename).read_text(encoding='utf-8') for name, filename in FILES.items()}
    if not with_timing:
        contract = json.loads(contents['storyboard_contract'])
        contract.pop('speech_baseline', None)
        contents['storyboard_contract'] = json.dumps(contract)
    return SkillSnapshot(revision='test', contents=contents)


def shot(text, field='dialogue', end=4, start=0):
    result = _shot()
    result.duration = f'{max(4, end)}s'
    setattr(result, field, [f'{start}s-{end}s: @{{李舟}}（平静）：{text}'])
    return result


def test_retry_can_split_but_cannot_delete_reword_or_change_speaker():
    validator = SpeechContent()
    validator.validate([shot('你先回家。我们明天再见。', end=1)])
    for revised in ([shot('你先回家。', end=1.5)], [shot('你快回家。我们明天再见。')]):
        with pytest.raises(ValueError, match='完整保留'):
            validator.validate(revised)
    first, second = shot('你先回家。', end=1.5), shot('我们明天再见。', end=2)
    changed = second.model_copy(deep=True)
    changed.dialogue = [changed.dialogue[0].replace('李舟', '其他人')]
    with pytest.raises(ValueError, match='完整保留'):
        validator.validate([first, changed])
    validator.validate([first, second])


def test_malformed_entry_can_be_repaired_before_freezing_speech():
    validator = SpeechContent()
    with pytest.raises(ValueError, match='正文'):
        validator.validate([shot('')])
    validator.validate([shot('你好。', end=1)])


def test_frozen_baseline_is_visible_in_model_instructions():
    value = snapshot()
    contract = json.loads(value.read('storyboard_contract'))
    contract['speech_baseline']['characters_per_second'] = 3.2
    value.contents['storyboard_contract'] = json.dumps(contract)
    assert '"characters_per_second": 3.2' in instructions(value, 'zh', 'storyboard')
    assert '"speech_baseline"' not in instructions(snapshot(False), 'zh', 'storyboard')


@pytest.mark.asyncio
@pytest.mark.parametrize('repair', [True, False])
async def test_generation_retries_split_both_tracks_and_never_saves_deleted_speech(repair):
    from unittest.mock import AsyncMock, patch
    from pydantic_ai.messages import ModelResponse, ToolCallPart, RetryPromptPart
    from pydantic_ai.models.function import FunctionModel
    from controllers.scene import scene_controller
    from models.scene import Scene
    from services.ai_task_executor import ai_task_executor
    from test.test_services.test_skill_workflow import enabled_project

    _, chapter, _ = await enabled_project()
    old = await Scene.create(chapter=chapter, sequence=1, prompt='Keep original', duration=4)
    attempts = 0

    def candidate(text, end):
        value = _shot()
        value.actions = ['0s-4s: Rain falls.']
        value.narration = [f'0s-{end}s: 旁白：{text}']
        value.dialogue = [f'2s-{2 + end}s: 路人：{text}']
        return value.model_dump(exclude={'prompt'})

    def respond(messages, info):
        nonlocal attempts
        attempts += 1
        assert 'speech_baseline' in info.instructions
        if attempts == 1:
            shots = [candidate('你先回家。我们明天再见。', 3)]  # Overlap and the second track exceeds the shot.
        elif not repair:
            assert any(isinstance(part, RetryPromptPart) for message in messages for part in message.parts)
            shots = [candidate('你先回家。', 1.5)]
        else:
            shots = [candidate('你先回家。', 1.5), candidate('我们明天再见。', 2)]
            shots[1]['sequence'] = 2
        return ModelResponse(parts=[ToolCallPart(info.output_tools[0].name, {'shots': shots})])

    model = streaming_model(respond)
    model.client = AsyncMock()
    with patch('services.creation_agent.handler.configured_model', return_value=model):
        task = await scene_controller.generate(chapter.id, replace_existing=True)
        task.request_params['skill_snapshot'] = snapshot().model_dump()
        await task.save()
        await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert attempts == 2  # The shared budget permits one repair, never a third paid call.
    if repair:
        assert task.status == 3, task.error_message
        saved = await Scene.filter(chapter=chapter).order_by('sequence')
        assert len(saved) == 2
        for field in ('narration', 'dialogue'):
            spoken = ''.join(line.split('：', 1)[1] for scene in saved for line in scene.prompt_params[field])
            assert spoken == '你先回家。我们明天再见。'
    else:
        assert task.status == 4
        assert (await Scene.get(id=old.id)).prompt == 'Keep original'
        assert await Scene.filter(chapter=chapter).count() == 1


def shipped_snapshot():
    from prompts.skill_pack import snapshot_skills
    return SkillSnapshot.model_validate(snapshot_skills())


def timed_shot(number, name, text, end, cue='平静', field='dialogue'):
    candidate = shot(text, field, end=end)
    candidate.sequence = number
    setattr(candidate, field, [f'0s-{end}s: @{{{name}}}（{cue}）：{text}'])
    return candidate


@pytest.mark.parametrize("legacy_rates", [False, True])
def test_performance_tempo_alone_never_requests_a_repair_or_blocks_compilation(legacy_rates):
    from services.storyboard.candidates import StoryboardCandidateValidator
    from services.storyboard.validation import prepare_skill_storyboard
    from schemas.agent_workflow import StructuredSkillStoryboard

    text = '今天这件事我一定要问清楚。'
    shots = [timed_shot(1, '张正元', text, 3.5),
             timed_shot(2, '张正元', text, 1.2, '争执中抢话'),
             timed_shot(3, '张正元', '嘘，呵，呼，嘶，吹，嘻。', 9, '耐心教他念'),
             timed_shot(4, '张正元', text, 3.5)]
    snap = shipped_snapshot()
    if legacy_rates:
        contract = json.loads(snap.read('storyboard_contract'))
        contract.pop('speech_baseline')
        contract['speech_timing'] = {'characters_per_second': [2.5, 4.5], 'words_per_second': [1.5, 2.7],
                                     'pause_seconds': 0.2, 'slack_seconds': 0.5}
        snap.contents['storyboard_contract'] = json.dumps(contract)
    validator = StoryboardCandidateValidator(StructuredSkillStoryboard, snap, 'zh', [1, 30], {})
    raw = [s.model_dump(exclude={'prompt'}) for s in shots]
    board, checkpoint = validator.merge(validator.draft_type(shots=raw))
    assert board is not None and checkpoint['pending'] == {}
    ready = prepare_skill_storyboard(board, snap, 'zh', [], 'cinematic')
    assert [s.dialogue for s in ready.shots] == [s.dialogue for s in shots]


def test_turns_keep_aba_order_across_repaired_shots():
    validator = SpeechContent()
    turns = [timed_shot(i, actor, words, 2) for i, (actor, words) in enumerate(
        [('甲', '走。'), ('乙', '好。'), ('甲', '等我。')], 1)]
    validator.validate(turns)
    with pytest.raises(ValueError, match='台词顺序'):
        validator.validate([turns[0], turns[2], turns[1]])


def test_screenplay_locks_repeated_lines_and_accepts_same_actor_split():
    from services.storyboard.speech_tracks import ScreenplayDialogue
    from types import SimpleNamespace
    contract = ScreenplayDialogue('小卫：走。等我。\n李舟：好。\n阿卫：好。', [
        {'name': '阿卫', 'aliases': ['小卫']}, {'name': '李舟'}])
    def line(actor, words):
        return SimpleNamespace(dialogue=[f'0s-1s: @{{{actor}}}：{words}'], narration=[])
    shots = [line('阿卫', '走。'), line('阿卫', '等我。'), line('李舟', '好。'), line('阿卫', '好。')]
    contract.check_episode(shots)
    for wrong in (shots[:-1], [*shots[:2], shots[3], shots[2]], [line('李舟', '走。等我。'), *shots[2:]]):
        with pytest.raises(ValueError):
            contract.check_episode(wrong)
    ScreenplayDialogue('The traveller waits.', []).check_episode(shots)


def test_screenplay_punctuation_only_pauses_do_not_count_as_speech_turns():
    from services.storyboard.speech_tracks import ScreenplayDialogue
    from types import SimpleNamespace

    contract = ScreenplayDialogue(
        '甲（盯着他）：……\n乙：我查过了。\n甲：...\n乙：等等……还有一件。\n乙（内心）：「……」',
        [{'name': '甲'}, {'name': '乙'}],
    )
    shot = SimpleNamespace(dialogue=['1s-2s: @{乙}：我查过了。', '3s-4s: @{乙}：等等……还有一件。'], narration=[])
    assert contract.complete
    contract.check_episode([shot])
    with pytest.raises(ValueError, match='与剧本不符'):
        contract.check_episode([SimpleNamespace(dialogue=shot.dialogue[:1], narration=[])])
    with pytest.raises(ValueError, match='误写为甲'):
        contract.check_episode([SimpleNamespace(dialogue=[shot.dialogue[0].replace('@{乙}', '@{甲}')], narration=[])])


@pytest.mark.parametrize('action', ['', '他默默合上册子。\n'])
def test_screenplay_accepts_outer_quotes_but_checks_the_words_and_speaker(action):
    from services.storyboard.speech_tracks import ScreenplayDialogue
    from types import SimpleNamespace

    contract = ScreenplayDialogue(action + '甲：“仙主从不乱花钱，连给下人的工钱都管得极严。”\n乙：是吗？',
                                  [{'name': '甲'}, {'name': '乙'}])

    def shot(speaker, words):
        return SimpleNamespace(dialogue=[f'0s-1s: @{{{speaker}}}：{words}'], narration=[])

    line = '仙主从不乱花钱，连给下人的工钱都管得极严。'
    reply = shot('乙', '「是吗？」')
    contract.check_episode([shot('甲', line), reply])
    contract.check_episode([shot('甲', '“仙主从不乱花钱，'), shot('甲', '连给下人的工钱都管得极严。”'), reply])
    with pytest.raises(ValueError, match='误写为乙'):
        contract.check_episode([shot('乙', line), reply])
    with pytest.raises(ValueError):
        contract.check_episode([shot('甲', line.replace('极严', '很松')), reply])


@pytest.mark.parametrize('action', ['', '他放慢语速，望着镜头。\n'])
def test_screenplay_accepts_an_inline_quotation_split_into_its_own_cut(action):
    from services.storyboard.speech_tracks import ScreenplayDialogue

    prefix = '你知道吗？你的名字里藏着一句话：'
    quote = '“路漫漫其修远兮，吾将上下而求索。”'
    contract = ScreenplayDialogue(action + '圣诞老人：' + prefix + quote,
                                  [{'name': '圣诞老人'}, {'name': '孩子'}])
    first = timed_shot(1, '圣诞老人', prefix, 4)
    second = timed_shot(2, '圣诞老人', quote, 6)
    contract.check_episode([first, second])
    contract.check_episode([first, timed_shot(2, '圣诞老人', quote[1:-1], 6)])
    for wrong in ([first], [second, first], [first, timed_shot(2, '孩子', quote, 6)],
                  [first, timed_shot(2, '圣诞老人', quote.replace('上下', ''), 6)]):
        with pytest.raises(ValueError):
            contract.check_episode(wrong)


def test_screenplay_character_profile_before_body_is_not_dialogue():
    from services.storyboard.speech_tracks import ScreenplayDialogue
    from types import SimpleNamespace

    source = (
        '【人物与表演】\n'
        '圣诞老人：六十五岁上下，微胖，红白绒袍穿旧了。\n'
        '【剧本正文】\n'
        '圣诞老人（轻声）：等会儿。\n'
        '【制作注意事项】\n'
        '圣诞老人：这不是台词。'
    )
    contract = ScreenplayDialogue(source, [{'name': '圣诞老人'}])
    assert contract.lines == [('圣诞老人', 'dialogue', '等会儿。')]
    contract.check_episode([
        SimpleNamespace(dialogue=['0s-1s: @{圣诞老人}（轻声）：等会儿。'], narration=[]),
    ])


@pytest.mark.parametrize('first_heading', ['【第一段：名字的含义】', '1-2　圣诞木屋　内　夜'])
def test_screenplay_ignores_profiles_inside_a_scene_setup_section(first_heading):
    from services.storyboard.speech_tracks import ScreenplayDialogue

    source = (
        '1-1　圣诞木屋壁炉旁　内　夜\n'
        '【整体设定】\n'
        '圣诞老人：慈祥的中老年男人，穿深红色长袍。\n'
        '△ 全片固定机位。\n'
        f'{first_heading}\n'
        '圣诞老人（轻声）：我看见你的努力了。\n'
        '【制作备注】\n'
        '圣诞老人：服装颜色保持一致。'
    )
    contract = ScreenplayDialogue(source, [{'name': '圣诞老人'}])
    assert contract.lines == [('圣诞老人', 'dialogue', '我看见你的努力了。')]
    contract.check_episode([timed_shot(1, '圣诞老人', '我看见你的努力了。', 3)])
    for altered in ([], [timed_shot(1, '圣诞老人', '我看见了。', 3)]):
        with pytest.raises(ValueError, match='与剧本不符'):
            contract.check_episode(altered)


def test_overlap_and_os_are_not_evidence_of_a_stolen_line():
    from schemas.cinematography import SpeakingFaceObservation
    from services.storyboard.continuity_audit import check_speaking_faces, dialogue_samples
    from services.storyboard.speech_tracks import speaker_coverage
    def turn(name, start, end, visible=True):
        return dict(speaker=name, start=start, end=end, visible_speech=visible)
    turns = [turn('甲', 0, 2), turn('乙', 1, 1.8), turn('旁白', 2, 3, False), turn('乙', 3, 5)]
    pairs = dialogue_samples(turns, 5)
    assert set(pairs) == {1, 4} and pairs[1][1] < 1
    coverage = speaker_coverage(turns)
    assert '交叠' in coverage and '旁白' not in coverage
    report = {'issues': [], 'uncertain': []}
    check_speaking_faces(report, turns, [
        SpeakingFaceObservation(turn=n, visible_articulating_actor='乙' if n != 4 else None, evidence='样帧观察')
        for n in (1, 2, 4)], pairs)
    assert len(report['issues']) == 1 and len(report['uncertain']) == 2
    assert [t['observed'] for t in report['speech_observations']] == ['乙', None, None]


def test_other_model_preserves_each_timed_turn_once():
    from services.storyboard.speech_tracks import validate_portable_dialogue, confirmed_speech
    lines = ['0s-1s: @{甲}：好。', '1s-2s: @{乙}：好。']
    prompt = '\n'.join(lines)
    turns = confirmed_speech({'dialogue': lines}, prompt)
    validate_portable_dialogue(prompt, turns, 'another_model')
    for bad in (lines[0], prompt.replace('@{乙}', '@{甲}'), prompt.replace('1s-2s', '2s-3s'), prompt + '\n' + lines[-1]):
        with pytest.raises(ValueError):
            validate_portable_dialogue(bad, turns, 'another_model')


@pytest.mark.parametrize('language', ['zh', 'en'])
def test_directed_dialogue_and_contact_follow_the_authored_blocking(language):
    from prompts.text_tasks import render_timed_action, render_timed_speech
    from services.storyboard.speech_tracks import confirmed_speech, speaker_coverage, contact_coverage
    from services.storyboard.continuity_audit import contact_samples
    from services.storyboard.h3_direction import clean_delivery_note
    dialogue = render_timed_speech(dict(start=1, end=3, speaker='徒弟', delivery='得意',
        listeners=['客人'], text='我师父会！'), language)
    action = render_timed_action(dict(start=3, end=4, text='师父伸手。',
        contact=dict(actor='师父', target='徒弟', point='近侧大腿', camera='从桌端看清手腕和裤腿')), language)
    params = {'dialogue': [dialogue], 'actions': [action]}
    source = '\n'.join([dialogue, action])
    turns = confirmed_speech(params, source)
    assert turns[0]['words'] == '我师父会！' and turns[0]['listeners'] == ['客人']
    assert '徒弟说给客人听' in speaker_coverage(turns)
    assert '师父 → 徒弟' in contact_coverage(params, source)
    assert not contact_coverage(params, source.replace('近侧大腿', '肩'))
    assert contact_samples(contact_coverage(params, source).splitlines(), 5) == [
        ('CONTACT 1', 3.2), ('CONTACT 1', 3.5), ('CONTACT 1', 3.8)]
    assert clean_delivery_note('他望向客人说“我师父会！”随即抬头。', '我师父会！') == '他望向客人说随即抬头。'
