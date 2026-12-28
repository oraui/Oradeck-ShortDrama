from base64 import b64decode
from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from config import settings
from services.storyboard.sheet_references import sheet_edit_reference, sheet_references


def platform(model='gpt_image_2_6_sunburst'):
    return SimpleNamespace(api_protocol='novelvids', image_model_type=model)


@pytest.mark.parametrize('model', ['gpt_image_2_6_sunburst', 'gpt_image_2_6_flare'])
def test_reference_order_and_content_deduplication(tmp_path, monkeypatch, model):
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    assets = []
    for i, name in enumerate(['carriage', 'horse', 'box', 'speaker', 'listener', 'temple']):
        ok, encoded = cv2.imencode('.png', np.full((16, 16, 3), i, np.uint8))
        assert ok
        (tmp_path / f'{i}.png').write_bytes(encoded.tobytes())
        assets.append(SimpleNamespace(id=i + 1, canonical_name=name, asset_type=1,
                                      main_image=f'/media/{i}.png', variants=[], base_traits=name))
    (tmp_path / 'robe.png').write_bytes((tmp_path / '3.png').read_bytes())
    assets[3].variants = [SimpleNamespace(id=99, name='robe', images=['/media/robe.png'], base_traits='robe')]
    scene = SimpleNamespace(chapter=SimpleNamespace(number=2), metadata={'asset_variant_ids': {'4': [None, 99]}},
                            prompt_params={'visible_asset_names': ['speaker#robe', 'speaker', 'listener', 'temple', 'carriage']})
    inputs, rows = sheet_references(scene, assets, platform(model))
    assert inputs == ['/media/robe.png', '/media/4.png', '/media/5.png', '/media/0.png']
    assert {row['reference_image_index'] for row in rows if row['name'] == 'speaker'} == {1}
    assert [row.get('reference_image_index') for row in rows if row['name'] == 'horse'] == [None]
    assert all('visual_description' not in row for row in rows)
    other_inputs, _ = sheet_references(scene, assets, platform('gpt_image_2'))
    assert len(other_inputs) == 7
    assert sheet_references(scene, [], platform()) == ([], [])
    assets[5].asset_type = 2
    scene.prompt_params['visible_asset_names'] = ['speaker#robe', 'listener', 'temple', 'carriage', 'horse']
    _, rows = sheet_references(scene, assets, platform(model))
    assert next(row for row in rows if row['name'] == 'temple')['reference_image_index'] == 3
    assert not next(row for row in rows if row['name'] == 'horse').get('reference_image_index')


@pytest.mark.asyncio
async def test_edit_shrinks_only_upload_copy(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    pixels = np.random.default_rng(37).integers(256, size=(1500, 1500, 4), dtype=np.uint8)
    ok, encoded = cv2.imencode('.png', pixels)
    assert ok and len(encoded) > 8_000_000
    original = encoded.tobytes()
    path = tmp_path / 'original.png'
    path.write_bytes(original)
    ref, = await sheet_edit_reference('/media/original.png', platform())
    assert ref.startswith('data:image/png;base64,')
    upload = b64decode(ref.split(',', 1)[1], validate=True)
    assert len(upload) <= 8_000_000
    decoded = cv2.imdecode(np.frombuffer(upload, np.uint8), cv2.IMREAD_UNCHANGED)
    assert decoded.shape[0] == decoded.shape[1] and decoded.shape[2] == 4
    assert path.read_bytes() == original


def test_authored_panels_supply_one_order_for_board_and_native_dialogue():
    import hashlib
    from prompts.skills.scripts.storyboard_sheets import prepare
    from services.storyboard.authored_panels import current_panels
    from services.storyboard.h3_direction import SpokenShotDirection, render_spoken_direction
    source = '@{徒弟}回头。'
    turns = [dict(speaker='徒弟', start=7, end=8, voice_id=1, words='师父？')]
    frames = [dict(at=i, image=f'同一现场的第{i}个瞬间。') for i in range(9)]
    frames[7]['turn'] = 1
    params = {'authored_board': {'source_hash': hashlib.sha256(source.encode()).hexdigest(), 'panels': frames}}
    assert current_panels(params, source, turns) == frames
    assert not current_panels(params, source + '改变。', turns)
    assert not current_panels(params, source, [{**turns[0], 'start': 6}])
    shot = dict(sequence=1, prompt=source, actions=['0s-9s: 同一处。'], visual_prose='摊前。',
                panel_captions=[f['image'] for f in frames])
    board = prepare({'shots': [shot]}, {'image': '九格', 'video': '参考'})[0]['image_prompt']
    direction = SpokenShotDirection(summary='同一处', camera_and_staging='同轴', timed_action='另一次表演',
                                    delivery_in_line_order=['回头。'], soundscape='街声')
    draft = render_spoken_direction(direction, {'generic_prompt': source, 'submitted_media': [],
        'h3_delivery': {'speech': turns, 'authored_panels': frames}})
    for output in (board, draft):
        assert [output.index(f['image']) for f in frames] == sorted(output.index(f['image']) for f in frames)
    assert '另一次表演' not in draft and draft.count('<d>师父？</d>') == 1
