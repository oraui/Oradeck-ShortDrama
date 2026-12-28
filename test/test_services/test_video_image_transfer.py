import base64
from hashlib import sha256
from unittest.mock import AsyncMock

import cv2
import numpy as np
import pytest

from config import settings
from services.video import get_generator
from services.video.base import VideoProviderError
from services.video.image_transfer import prepare_grok_image
from test.test_services.test_video_prompt_budget import grok_config


def large_image(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    image = np.zeros((1440, 2560, 3), dtype=np.uint8)
    image[:720, :1280] = (20, 30, 220)
    image[:720, 1280:] = (20, 220, 30)
    image[720:, :1280] = (220, 20, 30)
    image[720:, 1280:] = (120, 130, 140)
    cv2.circle(image, (1280, 720), 120, (250, 250, 250), thickness=8)
    path = tmp_path / 'original.png'
    assert cv2.imwrite(str(path), image, [cv2.IMWRITE_PNG_COMPRESSION, 0])
    assert path.stat().st_size > 2 * 1024 * 1024
    return path


def test_large_local_image_uses_complete_smaller_copy_and_never_changes_source(tmp_path, monkeypatch):
    path = large_image(tmp_path, monkeypatch)
    before = sha256(path.read_bytes()).hexdigest()
    result = prepare_grok_image('/media/original.png', ('png', 'jpg'))
    decoded = cv2.imdecode(np.frombuffer(base64.b64decode(result.source.partition(',')[2]), np.uint8), cv2.IMREAD_COLOR)
    assert decoded.shape == (1152, 2048, 3)
    assert result.upload_bytes < 2 * 1024 * 1024 and result.upload_bytes < result.original_bytes / 4
    assert result.original_bytes == path.stat().st_size
    for y, x, expected in [(0,0,(20,30,220)),(0,-1,(20,220,30)),(-1,0,(220,20,30)),(-1,-1,(120,130,140))]:
        assert np.max(np.abs(decoded[y,x].astype(int) - expected)) <= 3
    assert sha256(path.read_bytes()).hexdigest() == before
    assert prepare_grok_image(result.source, ('jpg',)) is None
    assert prepare_grok_image('https://example.test/original.png', ('jpg',)) is None
    assert prepare_grok_image('/media/original.png', ('png',)) is None


def test_large_transparent_source_is_not_flattened(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    image = np.zeros((900,900,4), dtype=np.uint8)
    image[:450,:,3] = 255
    path = tmp_path / 'transparent.png'
    cv2.imwrite(str(path), image, [cv2.IMWRITE_PNG_COMPRESSION, 0])
    assert path.stat().st_size > 2 * 1024 * 1024
    assert prepare_grok_image('/media/transparent.png', ('jpg','png')) is None


async def test_wire_uses_uploaded_copy_with_unchanged_prompt_and_reference_number(tmp_path, monkeypatch):
    path = large_image(tmp_path, monkeypatch)
    before = path.read_bytes()
    config = await grok_config()
    generator = get_generator(config)
    upload = AsyncMock(return_value='https://cat-media.invalid/studio-temporary/v1/1/' + 'a'*32 + '.jpg')
    send = AsyncMock(return_value={'id':'mock-video'})
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve', upload)
    monkeypatch.setattr(generator, '_request', send)
    await generator.submit('继承[图1]完整画面，坐着端杯，不生成字幕。', duration=6, reference_images=['/media/original.png'])
    assert upload.call_args.args[0].startswith('data:image/jpeg;base64,')
    payload = send.call_args.kwargs['payload']
    assert payload['prompt'] == '继承@image1完整画面，坐着端杯，不生成字幕。'
    assert payload['references'][0]['url'].endswith('.jpg')
    assert 'base64' not in str(payload)
    assert generator.image_transfers[0]['image_index'] == 1
    assert generator.image_transfers[0]['original_bytes'] == len(before)
    assert path.read_bytes() == before


async def test_broken_large_image_stops_before_upload_and_video_request(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, 'MEDIA_PATH', str(tmp_path))
    (tmp_path / 'broken.png').write_bytes(b'broken' * (500 * 1024))
    config = await grok_config()
    generator = get_generator(config)
    send = AsyncMock()
    upload = AsyncMock()
    monkeypatch.setattr(generator, '_request', send)
    monkeypatch.setattr('services.video.unified.PublicMediaResolver.resolve', upload)
    with pytest.raises(VideoProviderError, match='无法完整解码'):
        await generator.submit('参考[图1]', duration=6, reference_images=['/media/broken.png'])
    send.assert_not_awaited()
    upload.assert_not_awaited()
