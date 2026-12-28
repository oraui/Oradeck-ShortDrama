from types import SimpleNamespace
import pytest

from models.ai_task import AiTask
from models.agent_operation import AgentOperation
from models.scene import Scene
from controllers.scene import scene_controller
from schemas.scene import ScenePatch
from schemas.video import VideoGenerateRequest
from services.creation_agent.plan_sources import fingerprint
from services.storyboard.cinematography import episode_input, generation_direction, direction_report
from services.storyboard.direction_sources import direction_version, visual_prompt, migrate_direction_sources
from test.test_services.test_cinematography import setup_episode, apply_plan, plan_data

VOICE = ('【角色 / 道具 / 场景引用】\n角色音色参考：\n'
         '@音频1 对应角色 @{Alex}；该音频仅用于参考对应角色的音色、音域、语速和说话质感；不得复述样本原话，实际台词内容严格按本镜头提示词生成。\n\n')


def test_visual_prompt_ignores_only_voice_bindings_and_formatting():
    text = '【参考素材职责】\n参考 @Alex。\n\n【画面与运动】\n人物坐着等候。'
    assert visual_prompt(VOICE + text) == visual_prompt(text)
    role = '【角色 / 道具 / 场景引用】\n角色参考：@{Alex}\n\n【镜头描述】\n人物坐着。'
    with_voice = role.replace('角色参考：@{Alex}', '角色参考：@{Alex}\n' + VOICE.split('\n', 1)[1].strip())
    assert visual_prompt(with_voice) == visual_prompt(role)
    assert visual_prompt(text.replace('坐着', '站着')) != visual_prompt(text)


@pytest.mark.asyncio
async def test_voice_save_and_audit_toggle_do_not_expire_visual_plan_but_posture_edit_does():
    project, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    _, _, _, before = await episode_input(chapter.id)
    scenes[0].prompt = VOICE + scenes[0].prompt
    await scenes[0].save(update_fields=['prompt'])
    project.cinematography_settings['auto_audit'] = True
    await project.save(update_fields=['cinematography_settings'])
    _, rows, _, after = await episode_input(chapter.id)
    assert before == after
    assert not any(row['stale'] for row in (await direction_report(chapter.id))['shots'])
    await rows[0].fetch_related('chapter')
    req = VideoGenerateRequest(scene_id=rows[0].id, model_config_id=1)
    result = await generation_direction(rows[0], req, SimpleNamespace(max_reference_images=1), '原稿', [])
    assert result[2]['version'] == after
    rows[0].prompt += '\n人物从坐姿起身站立。'
    await rows[0].save(update_fields=['prompt'])
    assert any(row['stale'] for row in (await direction_report(chapter.id))['shots'])


@pytest.mark.asyncio
async def test_old_editor_save_cannot_overwrite_backend_direction_or_finishing():
    _, chapter, scenes = await setup_episode()
    await apply_plan(chapter)
    await scenes[0].refresh_from_db()
    current = scenes[0].metadata['cinematography']
    scenes[0].metadata['storyboard_finishing'] = {'direction_pending': False, 'warnings': []}
    await scenes[0].save(update_fields=['metadata'])
    updated = await scene_controller.patch(scenes[0].id, ScenePatch(prompt=VOICE + scenes[0].prompt,
        expected_prompt=scenes[0].prompt, metadata={'cinematography': {'version': 'old-page'},
            'storyboard_finishing': {'direction_pending': True}, 'video_resolution': '720p'}))
    assert updated.metadata['cinematography'] == current
    assert updated.metadata['storyboard_finishing']['direction_pending'] is False
    assert updated.metadata['video_resolution'] == '720p'
    assert not any(row['stale'] for row in (await direction_report(chapter.id))['shots'])


@pytest.mark.asyncio
@pytest.mark.parametrize('real_change', [False, True])
async def test_legacy_plan_is_migrated_only_with_proven_equivalent_visual_inputs(real_change):
    _, chapter, scenes = await setup_episode()
    _, rows, facts, _ = await episode_input(chapter.id)
    legacy = fingerprint(facts)
    old = await AiTask.create(task_type=11, status=3, request_params={'chapter_id': chapter.id,
        'operation': 'plan_cinematography', 'direction_input': facts, 'direction_version': legacy})
    data = plan_data()
    await AgentOperation.create(task=old, key='model:structured:EpisodeDirectionBySequence:episode-direction', state='completed',
        result={**data, 'shots': {str(s['sequence']): s for s in data['shots']}})
    for row, plan in zip(rows, data['shots']):
        row.metadata = {'cinematography': {'version': legacy, 'task_id': 'stale-editor', 'plan': plan}}
        await row.save(update_fields=['metadata'])
    scenes[0].prompt = VOICE + scenes[0].prompt + ('\n人物起身站立。' if real_change else '')
    await scenes[0].save(update_fields=['prompt'])
    migrated = await migrate_direction_sources(chapter.id)
    assert migrated == (0 if real_change else 2)
    report = await direction_report(chapter.id)
    assert all(row['stale'] == real_change for row in report['shots'])
    if not real_change:
        await scenes[0].refresh_from_db()
        assert scenes[0].metadata['cinematography']['task_id'] == str(old.id)
        assert scenes[0].metadata['cinematography']['version_schema'] == 2
