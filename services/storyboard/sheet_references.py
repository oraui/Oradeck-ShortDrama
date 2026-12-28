"""Prepare the ordered image inputs for a single storyboard sheet."""

import asyncio
import base64
import hashlib

import cv2
import numpy as np

from services.image_inputs import resolve_reference_images
from services.oss.studio_client import open_source
from services.video.asset_resolver import normalize_selected_variant_ids, select_asset_variants
from utils.enums import ImageModelTypeEnum
from utils.image_protocol import is_cat_media_model


def limited_sheet_model(config):
    return is_cat_media_model(config) and config.image_model_type in {
        ImageModelTypeEnum.gpt_image_2_6_sunburst, ImageModelTypeEnum.gpt_image_2_6_flare,
    }


def prepare_sheet_image(source):
    """Validate local inputs and shrink oversized ones for upload, preserving the original."""
    if not source.startswith(('/media/', 'data:')):
        return source, source
    with open_source(source) as (mime, stream):
        content = stream.read()
    image = cv2.imdecode(np.frombuffer(content, np.uint8), cv2.IMREAD_UNCHANGED) if content else None
    if not mime.startswith('image/') or image is None:
        raise ValueError('故事板参考图无法解码，请检查该素材的原图')
    key = hashlib.sha256(content).hexdigest()
    if len(content) <= 8_000_000:
        return key, source
    # PNG preserves transparent artwork. Bound the uncompressed pixels first.
    scale = min(1.0, (7_000_000 / image.nbytes) ** 0.5)
    height, width = image.shape[:2]
    resized = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))), interpolation=cv2.INTER_AREA)
    ok, output = cv2.imencode('.png', resized)
    if not ok or len(output) > 8_000_000:
        raise ValueError('故事板参考图无法缩小至 8 MB 以内')
    return key, 'data:image/png;base64,' + base64.b64encode(output).decode('ascii')


def sheet_references(scene, assets, config):
    selected = normalize_selected_variant_ids((scene.metadata or {}).get('asset_variant_ids'))
    visible = (scene.prompt_params or {}).get('visible_asset_names') or []
    order = {name: i for i, name in enumerate(visible) if isinstance(name, str)}
    identities, candidates = [], []
    for asset in assets:
        for variant in select_asset_variants(asset, scene.chapter.number, selected):
            name = asset.canonical_name
            # base_traits directs a separate asset shoot and may explicitly require an empty set.
            # For a storyboard, the shot supplies the action and any text-only prop description.
            identity = {'name': name, 'variant': variant.name if variant else None}
            identities.append(identity)
            values = (variant.images or []) if variant else [asset.main_image]
            urls = (v.get('url') if isinstance(v, dict) else v for v in values)
            source = next((v.strip() for v in urls if isinstance(v, str) and v.strip()), None)
            if source:
                label = f'{name}#{variant.name}' if variant else name
                position = order.get(label, order.get(name, len(order)))
                # Respect the shot's visible cast and setting order. Animals can also be
                # registered as characters and should not automatically displace the set.
                rank = (position == len(order), asset.asset_type not in (1, 2), position, asset.asset_type, asset.id, variant is None)
                candidates.append((rank, identity, source))

    cat = is_cat_media_model(config)
    if not limited_sheet_model(config):
        sources = list(dict.fromkeys(source for _, _, source in candidates))
        indices = {source: i for i, source in enumerate(sources, 1)}
        for _, identity, source in candidates:
            identity['reference_image_index'] = indices[source]
        return resolve_reference_images(sources, cat_api=cat), identities

    images, indices, source_indices = [], {}, {}
    for _, identity, source in sorted(candidates, key=lambda entry: entry[0]):
        source, = resolve_reference_images([source], cat_api=True)
        if source in source_indices:
            identity['reference_image_index'] = source_indices[source]
            continue
        if len(images) >= 4:
            continue
        key, upload = prepare_sheet_image(source)
        if key not in indices:
            images.append(upload)
            indices[key] = len(images)
        source_indices[source] = indices[key]
        identity['reference_image_index'] = indices[key]
    return images, identities


async def sheet_edit_reference(source, config):
    references = resolve_reference_images([source], cat_api=is_cat_media_model(config))
    if limited_sheet_model(config):
        _, upload = await asyncio.to_thread(prepare_sheet_image, references[0])
        return [upload]
    return references
