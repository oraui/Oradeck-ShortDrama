"""Muse admission, durable optimization and final request checks; no live paid calls."""
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from auth.deps import AuthContext
from models.ai_task import AiTask
from models.chapter import Chapter
from models.config import AiModelConfig
from models.novel import Novel
from models.scene import Scene
from schemas.scene import ChapterPromptOptimization, ScenePromptOptimization
from services.ai_task_executor import ai_task_executor
from services.storyboard.muse_contract import REVISION, speech_contract, validate_prompt, validate_selection, validate_wire
from services.storyboard.prompt_optimization import submit_prompt_optimization
from services.video import get_generator
from services.video.base import VideoProviderError
from services.video.capabilities import capabilities_for, capabilities_for_config
from test.test_services.test_strict_text_tasks import strict_model, mock_model


async def muse_model():
    caps = capabilities_for('minimax_h3', 'novelvids').public_dict()
    caps.update(resolutions=['720p'], aspect_ratios=['16:9', '9:16'],
        aspect_ratios_by_mode={'reference': ['16:9', '9:16']}, generation_modes=['reference'],
        duration_min=5, duration_max=10, duration_choices=[5, 6, 8, 10], supports_auto_duration=False,
        supports_audio=False, default_generate_audio=False, max_reference_images=1,
        max_reference_videos=0, max_reference_audios=0, supports_return_last_frame=False,
        reference_image_max_size_mb=8, reference_image_formats=['png', 'jpg', 'jpeg', 'webp'],
        default_resolution='720p', default_aspect_ratio='16:9', supports_temporary_file_upload=True)
    return await AiModelConfig.create(name='Muse', model='test-muse', video_model_type='muse_video',
        task_type=4, scope='studio_platform', base_url='https://video.invalid/v1', api_key='test',
        api_protocol='novelvids', is_active=True, processing_options={'video_capabilities': caps})


def muse_prompt():
    return '''【参考素材职责】
无实际图片；@{蒯夯}与@{栾无咎}仅按文字设定，不能保证图像身份锁定。
【人物与空间锁定】
卦摊木桌为固定地标。蒯夯位于桌左站立，栾无咎位于桌右坐着，衣服沿用本集已确认造型，不凭空换装。铜锣在桌脚，围观人群保持背景。
【运镜路径】
从左侧双人中景沿桌边缓慢横移，保持同侧轴线与背景视差；蒯夯问完后小幅摇摄并移焦给原位栾无咎，两人始终存在。
【动作与运镜时间轴】
0s-4s：蒯夯面向师父开口询问，栾无咎闭口听，摄影机沿桌边匀速横移。
4s-8s：蒯夯闭口，焦点交给坐在桌右的栾无咎，再由栾无咎回答；落幅仍保留蒯夯衣袖与桌脚铜锣。
【对白与口型归属】
@{蒯夯}：师父，天意还管桌子翻不翻？
@{栾无咎}：闭嘴。把锣捡回来，别让人看笑话。
每句仅当前说话者动口，听者闭口。音轨后期制作。
【首尾接戏】
首尾蒯夯在桌左站立、栾无咎在桌右坐着，铜锣仍在桌脚；末尾保留运动惯性，下一镜从相同位置继续，不能凭空起身。
【成片约束】
保持项目原画风和服饰，不生成字幕、标题、Logo、水印与UI叠字；不把对白与时间码画进视频，不出现人物消失、道具瞬移或无动机硬切。'''


def facts():
    tracks={'dialogue': ['0s-4s: 蒯夯：师父，天意还管桌子翻不翻？',
        '4s-8s: 栾无咎：闭嘴。把锣捡回来，别让人看笑话。']}
    return dict(generic_prompt='@{蒯夯}向@{栾无咎}问话。', duration=8,
        aspect_ratio='16:9', generation_mode='reference', submitted_media=[],
        muse_context={'speech_contract': speech_contract(tracks)})


def test_complete_muse_prompt_preserves_named_turns_and_timing():
    validate_prompt(muse_prompt(), facts())
    mention = muse_prompt().replace('师父，天意还管桌子翻不翻？', '师父，等30秒。')
    inputs = facts()
    inputs['muse_context']['speech_contract'][0]['text'] = '师父，等30秒。'
    validate_prompt(mention, inputs)


@pytest.mark.parametrize(('old', 'new', 'message'), [
    ('4s-8s', '5s-8s', '空档'), ('4s-8s', '3s-8s', '重叠'),
    ('4s-8s', '4s-13s', '超时'), ('4s-8s', '4s-7s', '实际时长'),
    ('【首尾接戏】', '【旧接戏】', '缺少'), ('无实际图片', '<Subject 1>', '占位'),
    ('无实际图片', 'TODO', '占位'), ('无实际图片', '@音频1', '占位'),
    ('无实际图片', '@{镜头时长:13s}', '占位'),
    ('无实际图片', '@{角色名}', '占位'),
    ('无实际图片', '[图2]', '编号'),
    ('@{蒯夯}：师父', '@{栾无咎}：师父', '说话者'),
    ('@{栾无咎}：闭嘴。', '@{栾无咎}：别吵。', '说话者'),
])
def test_muse_rejects_failed_optimization_before_saving(old, new, message):
    with pytest.raises(ValueError, match=message):
        validate_prompt(muse_prompt().replace(old, new), facts())


@pytest.mark.parametrize('change', [dict(duration=13), dict(duration=7), dict(generation_mode='keyframes'),
    dict(submitted_media=[{'type':'image'}]*2), dict(submitted_media=[{'type':'audio'}]),
    dict(submitted_media=[{'type':'video'}])])
async def test_muse_capability_admission(change):
    config = await muse_model()
    with pytest.raises(HTTPException) as error:
        validate_selection(facts() | change, capabilities_for_config(config))
    assert error.value.status_code == 422


async def episode(duration=8):
    novel = await Novel.create(name='Muse真实边界')
    chapter = await Chapter.create(novel=novel, number=2, name='卦摊', content='师徒在卦摊说话。')
    scene = await Scene.create(chapter=chapter, sequence=1, duration=duration,
        prompt=facts()['generic_prompt'], prompt_params={'dialogue': [
            '0s-4s: 蒯夯：师父，天意还管桌子翻不翻？',
            '4s-8s: 栾无咎：闭嘴。把锣捡回来，别让人看笑话。']})
    return chapter, scene


async def test_long_source_is_not_silently_shortened_or_queued(strict_model, monkeypatch):
    monkeypatch.setattr('config.settings.CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    config = await muse_model()
    _, scene = await episode(13)
    before = await AiTask.all().count()
    body = ScenePromptOptimization(model_config_id=config.id, **{k:v for k,v in facts().items() if k!='muse_context'})
    with pytest.raises(HTTPException, match='拆镜'):
        await submit_prompt_optimization(scene.id, body, AuthContext())
    await scene.refresh_from_db()
    assert scene.duration == 13 and scene.prompt == facts()['generic_prompt']
    assert await AiTask.all().count() == before


async def test_real_mocked_one_click_uses_muse_skill_and_saves_complete_prompt(strict_model, monkeypatch):
    from services.storyboard.prompt_batch import submit_batch
    monkeypatch.setattr('config.settings.CREATION_AGENT_OPTIONAL_SKILLS_PATH', str(Path('prompts/skills/video-optimizers').resolve()))
    strict_model.supports_tool_calls = True
    await strict_model.save()
    config = await muse_model()
    chapter, scene = await episode()
    requests = mock_model(monkeypatch, {'prompt': muse_prompt()})
    data={k:v for k,v in facts().items() if k!='muse_context'}
    body=ChapterPromptOptimization(shots=[dict(scene_id=scene.id, model_config_id=config.id,
        expected_prompt=scene.prompt, cached_prompt='旧Muse缓存，不应复用', **data)])
    task=await submit_batch(chapter.id, body, AuthContext())
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    await scene.refresh_from_db()
    assert task.status == 3 and task.response_data['saved_scene_ids'] == [scene.id], task.response_data
    assert len(requests) == 1
    wire=json.dumps(requests[0], ensure_ascii=False)
    for evidence in ['Muse Video 分镜导演', 'muse_context', 'speech_contract', '运镜路径', '铜锣', '后期制作']:
        assert evidence in wire
    assert scene.prompt.startswith('【参考素材职责】') and '闭嘴。把锣捡回来' in scene.prompt
    assert scene.metadata['generic_video_prompt'] == data['generic_prompt']
    version=scene.metadata['video_prompt_versions']['muse_video']
    assert json.loads(version['input']) == data | {'optimization_revision':REVISION}
    assert not await AiTask.filter(task_type=4).exists()


@pytest.mark.parametrize('prompt', ['@image2 转向', '@audio1', '<Subject 1> TODO', '@{未解析人物}', '[图1]'])
def test_wire_rejects_unresolved_or_unsubmitted_references(prompt):
    with pytest.raises(ValueError):
        validate_wire(prompt, 1)


async def test_final_muse_wire_has_one_image_and_text_design_once(monkeypatch):
    config=await muse_model()
    generator=get_generator(config)
    send=AsyncMock(return_value={'id':'mock-only-video'})
    monkeypatch.setattr(generator, '_request', send)
    source='https://cdn.example.test/full-scene.png'
    # CAT now imports even remote inputs and sends an account-scoped media_ref.
    media_ref='https://cat-media.invalid/studio-temporary/v1/1/'+'a'*32+'.png'
    resolve=AsyncMock(return_value=media_ref)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve',resolve)
    await generator.submit('@{蒯夯}看向@{栾无咎}；@{栾无咎}闭口。参考[图1]保持空间。',
        duration=8, reference_images=[source], subjects=[
            dict(name='蒯夯', description='桌左站立的徒弟', images=[]),
            dict(name='栾无咎', description='桌右坐着的师父', images=[])])
    payload=send.call_args.kwargs['payload']
    assert payload['generate_audio'] is False
    assert payload['prompt'].count('桌右坐着的师父') == 1
    assert '@image1' in payload['prompt'] and '@{' not in payload['prompt']
    assert len(payload['references']) == 1 and payload['references'][0]['type'] == 'image'
    assert payload['references'][0]['url']==media_ref and 'base64' not in json.dumps(payload)
    resolve.assert_awaited_once_with(source)


@pytest.mark.parametrize('prompt',['人物走向@image2','@{角色名}走向庭院'])
async def test_invalid_muse_wire_stops_before_upload_or_generation(monkeypatch,prompt):
    config=await muse_model()
    generator=get_generator(config)
    send=AsyncMock()
    upload=AsyncMock()
    monkeypatch.setattr(generator, '_request', send)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve', upload)
    with pytest.raises(VideoProviderError, match='本地已拦截'):
        await generator.submit(prompt, duration=8,
            reference_images=['https://cdn.example.test/full-scene.png'])
    send.assert_not_awaited()
    upload.assert_not_awaited()


async def test_muse_does_not_drop_separate_actor_designs_in_direct_submission(monkeypatch):
    generator=get_generator(await muse_model())
    send=AsyncMock()
    monkeypatch.setattr(generator,'_request',send)
    with pytest.raises(VideoProviderError,match='一张参考图'):
        await generator.submit('@{蒯夯}看向@{栾无咎}',duration=8,subjects=[
            dict(name='蒯夯',description='弟子',images=['https://cdn.example.test/a.png']),
            dict(name='栾无咎',description='师父',images=['https://cdn.example.test/b.png'])])
    send.assert_not_awaited()


async def test_context_uses_selected_designs_and_next_description_without_claiming_uploads():
    from models.asset import Asset
    from models.asset_variant import AssetVariant
    from services.storyboard.muse_contract import context_for_scene
    chapter, scene=await episode()
    actor=await Asset.create(novel_id=chapter.novel_id, asset_type=1, canonical_name='蒯夯',
        description='旧设定', main_image='/media/old.png')
    variant=await AssetVariant.create(asset=actor, name='本集造型', chapter_numbers=[2],
        description='本集指定造型', images=['/media/current.png'])
    await scene.assets.add(actor)
    scene.metadata={'asset_variant_ids':[variant.id]}
    await scene.save()
    await Scene.create(chapter=chapter, sequence=2, duration=6, description='徒弟仍在桌左，俯身拾锣。', prompt='徒弟拾锣')
    context=await context_for_scene(scene)
    assert context['asset_designs'] == [dict(name='蒯夯', variant_name='本集造型', type='人物',
        description='本集指定造型', has_design_image=True, image_is_not_automatically_attached=True)]
    assert context['speech_contract'][0]['speaker'] == '蒯夯'
    assert '桌左' in context['next_opening']['description']
    assert context['direction_plan'] is None
    qualified=await context_for_scene(scene,'@{蒯夯#本集造型}沿桌走。')
    assert qualified['asset_designs'][0]['name']=='蒯夯#本集造型'
    assert qualified['speech_contract'][0]['binding']=='蒯夯#本集造型'


async def test_large_transparent_muse_image_is_preserved_and_rejected_before_upload(tmp_path, monkeypatch):
    import cv2
    import numpy as np
    from hashlib import sha256
    monkeypatch.setattr('config.settings.MEDIA_PATH',str(tmp_path))
    source=tmp_path/'transparent.png'
    assert cv2.imwrite(str(source),np.zeros((1500,1500,4),dtype=np.uint8),[cv2.IMWRITE_PNG_COMPRESSION,0])
    before=sha256(source.read_bytes()).hexdigest()
    assert source.stat().st_size>8*1024*1024
    generator=get_generator(await muse_model())
    send,upload=AsyncMock(),AsyncMock()
    monkeypatch.setattr(generator,'_request',send)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve',upload)
    with pytest.raises(VideoProviderError,match='超过 8 MB'):
        await generator.submit('参考[图1]完整场景',duration=8,reference_images=['/media/transparent.png'])
    assert sha256(source.read_bytes()).hexdigest()==before
    send.assert_not_awaited()
    upload.assert_not_awaited()


def test_authoritative_speech_contract_does_not_allow_invented_turns():
    data=facts()
    data['muse_context']['speech_contract_authoritative']=True
    with pytest.raises(ValueError,match='新增'):
        validate_prompt(muse_prompt().replace('每句仅当前说话者', '@{路人}：我也说一句。\n每句仅当前说话者'),data)


def test_actual_tail_replaces_the_old_sole_image_role_without_losing_asset_bindings():
    from prompts.video_optimizer import asset_markers
    from services.storyboard.muse_contract import section,use_actual_tail
    source=muse_prompt().replace('无实际图片；@{蒯夯}与@{栾无咎}仅按文字设定，不能保证图像身份锁定。',
        '[图1] 是白底角色设定图，只对应 @{蒯夯}，场景 @{卦摊} 仅文字。')
    result=use_actual_tail(source)
    roles=section(result,'参考素材职责')
    assert '上一镜实际尾帧' in roles and '白底角色设定图' not in roles
    assert '不可见的人物' in roles and asset_markers(result)==asset_markers(source)
    assert section(result,'动作与运镜时间轴')==section(source,'动作与运镜时间轴')
    assert section(result,'对白与口型归属')==section(source,'对白与口型归属')


async def test_muse_extraction_keeps_timing_rules_but_leaves_optimization_for_manual_click(strict_model, monkeypatch):
    import httpx
    from openai import AsyncOpenAI
    from controllers.scene import scene_controller
    from test.agent_stream_fixtures import completion_stream_response
    from test.test_services.test_prompt_language import _shot
    monkeypatch.setattr('config.settings.CREATION_AGENT_OPTIONAL_SKILLS_PATH',str(Path('prompts/skills/video-optimizers').resolve()))
    strict_model.supports_tool_calls=True
    await strict_model.save()
    config=await muse_model()
    project=await Novel.create(name='Muse第二集提取',video_model_config_id=config.id)
    chapter=await Chapter.create(novel=project,number=2,name='开门',content='木门被风推开，门外是庭院。')
    shot=_shot().model_dump(exclude={'prompt','sequence','reference_only_types'})
    shot.update(duration=8,visible_asset_names=[],actions=[dict(start=0,end=8,text='风吹开木门')],
        visual_prose='木门被风吹开，显露庭院。',dialogue=[],narration=[],blocking_map=None)
    requests=[]
    def respond(request):
        body=json.loads(request.content)
        requests.append(body)
        extraction=body.get('response_format',{}).get('json_schema',{}).get('name')=='storyboard'
        assert extraction, 'Extraction must not make automatic optimization requests'
        value={'shots':[shot]}
        return completion_stream_response({'id':'muse-only-mock','created':1,'model':'strict-model',
            'object':'chat.completion','choices':[{'index':0,'message':{'role':'assistant',
                'content':json.dumps(value,ensure_ascii=False)},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':30,'completion_tokens':20,'total_tokens':50}})
    monkeypatch.setattr('services.creation_agent.handler.AsyncOpenAI',lambda **kwargs:AsyncOpenAI(
        **kwargs,http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond))))
    task=await scene_controller.generate(chapter.id)
    await ai_task_executor.run(task)
    await task.refresh_from_db()
    assert task.status==3,task.error_message
    assert len(requests)==1
    extraction=json.dumps(requests[0],ensure_ascii=False)
    assert 'muse_director_requirements' in extraction and 'teleportation' in extraction
    enum=requests[0]['response_format']['json_schema']['schema']['properties']['shots']['items']['properties']['duration']['enum']
    assert enum==[5,6,8,10]
    saved=await Scene.get(chapter=chapter)
    assert saved.duration==8 and not saved.prompt.startswith('【参考素材职责】')
    assert not saved.metadata.get('video_prompt_model')
    assert not saved.metadata.get('storyboard_finishing')
    assert task.response_data['post_processing']=='manual'
    assert not await AiTask.filter(task_type=4).exists()


async def test_controller_requires_visible_actor_evidence_when_only_actual_tail_fits(monkeypatch):
    from controllers.video import video_controller
    from schemas.video import VideoGenerateRequest,VideoReferenceMedia
    from services.video.reference_media import reference_mention_syntax
    from test.test_services.test_video_reference_fidelity import scene_and_config
    scene,config,_,send=await scene_and_config(monkeypatch,'muse_video')
    config.processing_options=(await muse_model()).processing_options
    await config.save()
    original=scene.prompt
    marker='novelvids:continuity-tail'
    tail='https://cdn.example.test/actual-tail.png'
    async def direction(_scene,_req,_caps,prompt,references,**kwargs):
        return (prompt+'\n'+reference_mention_syntax('image',marker)+'为上一镜实际尾帧。',
            [VideoReferenceMedia(type='image',url=tail,mention_url=marker,name='上一镜实际尾帧')],
            {'previous_video_id':123},None)
    monkeypatch.setattr('services.storyboard.cinematography.generation_direction',direction)
    # A tail of unknown visible actors must not silently replace all eight
    # independent identity designs under the current essential-image contract.
    with pytest.raises(HTTPException,match='人物或场景参考图缺失/超限'):
        await video_controller._submit_generation(VideoGenerateRequest(scene_id=scene.id,
            model_config_id=config.id,duration=6,generate_audio=False))
    send.assert_not_awaited()
    await scene.refresh_from_db()
    assert scene.prompt==original
