from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from config import settings
from models.asset import Asset
from schemas.cinematography import VisualAudit
from services.video.appearance_lock import lock_appearance
from services.storyboard.continuity_audit import add_design_evidence, check_presence_and_costume
from services.storyboard.cinematography import generation_direction, episode_input
from schemas.video import VideoGenerateRequest
from services.video.capabilities import capabilities_for
from test.test_services.test_cinematography import setup_episode, apply_plan, state


def test_reference_lock_removes_brown_and_blue_outfits_but_preserves_props_dialogue_and_actor_binding():
    prompt = ('subject_definitions:\n'
        '<Subject 1> is @{Alex}, whose warm-brown robes are defined by <Picture 2>.\n'
        '<Subject 2> is @{table}, a brown wooden table from <Picture 1>.\n'
        'retention_analysis:\n<Subject 1>: preserve his washed gray-blue Daoist robe.\n'
        'detailed_description:\n<Subject 1>, wearing his warm-brown robes, sits and lifts the white cup on <Subject 2>. '
        '<Subject 1> says <d>My brown robe is old.</d>\n'
        '@{Alex} says "My brown robe is old."\n')
    subjects = [{'name':'table','images':['table.png']},{'name':'Alex','images':['alex.png']}]
    text,evidence=lock_appearance(prompt,subjects,{'Alex'},['table.png','alex.png'])
    assert 'warm-brown robes' not in text and 'washed gray-blue Daoist robe' not in text
    assert 'brown wooden table' in text and 'white cup' in text and 'sits and lifts' in text
    assert '<d>My brown robe is old.</d>' in text
    assert '"My brown robe is old."' in text
    assert '@{Alex}' in text and '<Subject 1>' in text
    assert evidence['locks']==[{'name':'Alex','image_index':2}]
    assert len(evidence['corrections'])==3
    assert 'Alex服饰唯一依据为[图2]' in text
    assert 'warm-brown robes' in prompt


def test_unpictured_character_and_prop_costumes_are_never_replaced():
    prompt='<Subject 1> is @{Alex}, wearing brown robes.\n<Subject 2> is @{Bob}, wearing blue robes.\n@{Alex}穿黛青道袍，端起白色瓷杯；@{Bob}穿蓝色长袍。'
    subjects=[{'name':'Alex','images':['a']},{'name':'Bob','images':[]}]
    text,evidence=lock_appearance(prompt,subjects,{'Alex','Bob'},['a'])
    assert 'brown robes' not in text and '黛青道袍' not in text
    assert 'blue robes' in text and '蓝色长袍' in text and '白色瓷杯' in text
    assert all(item['name']=='Alex' for item in evidence['corrections'])


def test_unattributed_recap_cannot_reintroduce_an_explicit_actors_stale_costume():
    prompt = ('subject_definitions:\n<Subject 1> is @{Alex}, in a dark-blue Taoist robe from <Picture 1>.\n'
              'detailed_description:\nThe dark-blue Taoist robe and brown short tunic form layered colors.\n'
              '<Subject 2> is @{Bob}, in a brown short tunic.\n'
              '<d>The dark-blue Taoist robe.</d>\n"dark-blue Taoist robe"\n')
    text, _ = lock_appearance(prompt, [{'name': 'Alex', 'images': ['a']}], {'Alex'}, ['a'])
    assert 'The reference-matched outfit and brown short tunic form layered colors.' in text
    assert '<Subject 2> is @{Bob}, in a brown short tunic.' in text
    assert '<d>The dark-blue Taoist robe.</d>' in text
    assert '"dark-blue Taoist robe"' in text


def test_registered_multiple_forms_keep_scripted_transformation_instead_of_one_costume_rule():
    ss = [{'name':'沈知微','asset_id':222,'images':['ancient']},
          {'name':'沈知微#现代','asset_id':222,'images':['modern']}]
    original = ('subject_definitions:\n<Subject 1> is @{沈知微}, with modern form @{沈知微#现代}.\n'
                '0s-4s modern; 4s-9s ancient. Same woman holds the bottle. <d>原话不变。</d>')
    text, evidence = lock_appearance(original,ss,{'沈知微'},['ancient','modern'])
    assert text.startswith(original)
    assert evidence['locks']==[{'name':'沈知微','image_index':1},{'name':'沈知微#现代','image_index':2}]
    assert '同一人物已绑定多形态：沈知微、沈知微#现代' in text
    assert '形态切换仅按本镜原有剧情、时序和动作执行' in text
    assert '连续场景保持同一套服装' not in text
    single,_ = lock_appearance(original,ss[:1],{'沈知微'},['ancient'])
    assert '连续场景保持同一套服装' in single and '已绑定多形态' not in single
    unrelated,_ = lock_appearance(original,[ss[0],{**ss[1],'asset_id':999}],{'沈知微'},['ancient','modern'])
    assert '已绑定多形态' not in unrelated
    shared, _ = lock_appearance(original, [ss[0], {**ss[1], 'images': ['ancient']}], {'沈知微'}, ['ancient'])
    assert '连续场景保持同一套服装' in shared and '已绑定多形态' not in shared


async def test_design_evidence_keeps_video_grid_and_adds_labeled_current_actor_image(tmp_path,monkeypatch):
    project,chapter,scenes=await setup_episode()
    monkeypatch.setattr(settings,'MEDIA_PATH',str(tmp_path))
    photo=np.full((180,120,3),240,dtype=np.uint8)
    cv2.imwrite(str(tmp_path/'actor.png'),photo)
    asset=await Asset.get(canonical_name='Alex')
    asset.main_image='/media/actor.png'
    await asset.save(update_fields=['main_image'])
    contact=tmp_path/'contact.jpg'
    original=np.full((600,1440,3),70,dtype=np.uint8)
    cv2.imwrite(str(contact),original)
    output,refs=await add_design_evidence(contact,scenes[0],tmp_path)
    assert refs[0]['name']=='Alex' and refs[0]['label']=='ASSET DESIGN 1'
    result=cv2.imread(str(output))
    assert result.shape==(920,1440,3)
    assert np.mean(np.abs(result[:600].astype(int)-original.astype(int)))<.1
    assert cv2.imread(str(tmp_path/'actor.png')).shape==(180,120,3)


def test_costume_mismatch_and_missing_end_actor_are_concrete_audit_failures():
    actual={**state(),'wardrobe':'暖棕长袍，白色里领','wardrobe_matches_reference':False}
    result=VisualAudit(confidence=.95,start_states=[actual],end_states=[actual],camera_observation='推进',
        boundary_observation='尾画面无Bob',uncertain=[],issues=[])
    report={'issues':[],'uncertain':[]}
    check_presence_and_costume(report,result,{'required_end_names':['Alex','Bob']},[{'name':'Alex'}],12)
    assert {item['category'] for item in report['issues']}=={'costume','presence'}
    assert any('暖棕长袍' in item['evidence'] for item in report['issues'])
    assert any('Bob' in item['evidence'] for item in report['issues'])
    result.confidence=.4
    report={'issues':[],'uncertain':[]}
    check_presence_and_costume(report,result,{'required_end_names':['Bob']},[{'name':'Alex'}],12)
    assert not report['issues'] and report['uncertain']
    result.confidence=.95
    report={'issues':[],'uncertain':[]}
    check_presence_and_costume(report,result,{},[{'name':'Alex','unavailable':True}],12)
    assert not report['issues'] and any('设定图未能载入' in item for item in report['uncertain'])


async def test_presence_instruction_is_injected_without_changing_editor_or_camera_path():
    _,chapter,scenes=await setup_episode()
    await apply_plan(chapter)
    await scenes[0].refresh_from_db()
    await scenes[0].fetch_related('chapter')
    scenes[0].metadata['video_presence_contract']={'instruction':'最后三秒显露 @{Alex} 已坐在桌后，不可只见空桌。','required_end_names':['Alex']}
    await scenes[0].save(update_fields=['metadata'])
    before=deepcopy(scenes[0].metadata['cinematography'])
    prompt,_,_,_=await generation_direction(scenes[0],VideoGenerateRequest(scene_id=scenes[0].id,model_config_id=1),
        capabilities_for('minimax_h3'),'原稿',[])
    assert '最后三秒显露 @{Alex}' in prompt and before['plan']['camera_path'] in prompt
    await scenes[0].refresh_from_db()
    assert scenes[0].prompt=='原稿 1 @Alex' and scenes[0].metadata['cinematography']==before
