"""Preview actual asset images in the same order as the video submission builder."""
from prompts.storyboard import referenced_entities
from services.storyboard.entities import shot_variant_bindings
from services.video.asset_resolver import normalize_selected_variant_ids, resolve_assets
from services.video.content import prepare_video_content


async def storyboard_optimizer_input(chapter, shot, entities, optimizer):
    referenced = referenced_entities(shot, entities)
    capabilities = optimizer.get('model_capabilities') or {}
    subjects = await resolve_assets(shot.prompt, chapter.novel_id, chapter_number=chapter.number,
        selected_asset_ids=list(dict.fromkeys(e.asset_id for e in referenced if e.asset_id is not None)),
        selected_variant_ids=normalize_selected_variant_ids(shot_variant_bindings(shot, entities)),
        include_selected=True)
    # A sheet/blocking image does not exist until this generation has been saved.
    # Keep named asset markers for the host to bind later instead of guessing its index.
    deferred = chapter.novel.storyboard_enabled or getattr(shot, 'blocking_map', None) is not None
    prepared = prepare_video_content(prompt=shot.prompt, subjects=subjects, generation_mode='reference',
        max_reference_images=0 if deferred else capabilities.get('max_reference_images', 0))
    media = []
    for item in prepared.items[1:]:
        if item['type'] == 'image_url':
            source = item['image_url']['url']
            label = '、'.join(subject['name'] for subject in subjects if source in subject['images'])
            media.append({'type': 'image', 'label': label})
    seconds = float(str(shot.duration).removesuffix('s'))
    ratios = capabilities.get('aspect_ratios_by_mode', {}).get('reference') or capabilities.get('aspect_ratios', [])
    ratio = chapter.novel.aspect_ratio
    if ratios and ratio not in ratios:
        ratio = capabilities.get('default_aspect_ratio', ratios[0])
    return {'generic_prompt': shot.prompt, 'duration': int(seconds) if seconds.is_integer() else seconds,
        **({'optimization_revision':'muse-director-v2'} if optimizer.get('model_type')=='muse_video' else {}),
        'generation_mode': 'reference', 'aspect_ratio': ratio, 'submitted_media': media,
        'deferred_reference_binding': bool(deferred),
        'model_capabilities': capabilities,
        'reference_assets': [entity.model_dump() for entity in referenced]}
