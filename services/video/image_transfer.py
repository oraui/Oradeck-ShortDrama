"""Prepare a small upload copy for Grok without changing the user's source image."""
from dataclasses import dataclass
import base64

import cv2
import numpy as np

from services.oss.studio_client import open_source
from services.video.base import VideoProviderError


@dataclass(frozen=True)
class ImageTransfer:
    source: str
    original_bytes: int
    upload_bytes: int
    width: int
    height: int

    def evidence(self):
        return {key: getattr(self, key) for key in ('original_bytes', 'upload_bytes', 'width', 'height')}


def prepare_grok_image(source: str, formats) -> ImageTransfer | None:
    # Remote URLs remain under the existing resolver's contract. Never fetch an
    # arbitrary remote image or send a data URI through generation JSON.
    if not source.startswith(('data:', '/media/')):
        return None
    with open_source(source) as (mime, stream):
        if not mime.startswith('image/'):
            return None
        content = stream.read()
    if len(content) <= 2 * 1024 * 1024:
        return None
    try:
        image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_UNCHANGED)
    except cv2.error:
        image = None
    if image is None:
        raise VideoProviderError('参考图片无法完整解码，请检查或重新上传原图；本次未提交视频生成')
    # Preserve transparency and high-bit-depth inputs through the original path.
    # JPEG is an upload optimization, not permission to flatten or recolor art.
    if image.dtype != np.uint8 or image.ndim != 3 or image.shape[2] != 3 or not {'jpg', 'jpeg'}.intersection(formats):
        return None
    # Respect EXIF orientation for JPEG before discarding metadata on encoding.
    image = cv2.imdecode(np.frombuffer(content, dtype=np.uint8), cv2.IMREAD_COLOR)
    height, width = image.shape[:2]
    scale = min(1, 2048 / max(width, height))
    if scale < 1:
        image = cv2.resize(image, (round(width * scale), round(height * scale)), interpolation=cv2.INTER_AREA)
    for quality in (96, 93, 90, 87):
        ok, encoded = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, quality])
        if not ok:
            raise VideoProviderError('参考图片传输副本准备失败；原图保留，本次未提交视频生成')
        if len(encoded) <= 2 * 1024 * 1024:
            break
    if len(encoded) >= len(content):
        return None
    return ImageTransfer('data:image/jpeg;base64,' + base64.b64encode(encoded).decode(),
        len(content), len(encoded), image.shape[1], image.shape[0])
