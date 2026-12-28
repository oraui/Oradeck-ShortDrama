"""Shared live-action craft for Seedance, scoped by the confirmed project style."""
import json
import re

from prompts.skill_pack import read_skill

SEEDANCE_MODELS = frozenset({'seedance_2', 'seedance_2_fast', 'seedance_2_mini', 'seedance_2_5', 'seedance_2_5_flash'})
HEADINGS = {'zh': '【真人电影摄影】', 'en': '[Live-action cinematography]'}
_SECTION = re.compile(r'(?m)^(?:【真人电影摄影】|\[Live-action cinematography\])\r?\n[^\r\n]*(?:\r?\n){0,2}')
PHOTOGRAPHY_FIELDS = ('time_setting', 'format_and_look', 'lenses_and_filtration', 'lighting_and_atmosphere', 'grade_and_palette', 'camera_movement')


def optimization_revision(style_key, custom_style_prompt=None):
    from services.storyboard.sd25_direction import optimization_revision as sd25_revision
    style_hash = sd25_revision(style_key, custom_style_prompt).rsplit(':', 1)[1]
    return json.loads(read_skill('cinematic_realism_runtime'))['revision'] + ':' + style_hash


def craft_context(project, scene=None):
    from services.storyboard.sd25_direction import photoreal_project
    active = photoreal_project(project.style_key, project.custom_style_prompt)
    params = (scene.prompt_params or {}) if scene else {}
    return {'revision': json.loads(read_skill('cinematic_realism_runtime'))['revision'], 'active': active,
        'project_style_key': project.style_key,
        'custom_style_prompt': project.custom_style_prompt,
        'photography': {key: params[key] for key in PHOTOGRAPHY_FIELDS if params.get(key)},
        'rule': 'Apply live-action craft only when active. Preserve confirmed story, timing, identity and wardrobe. '
                'Use existing photography fields for source/direction/bounce, exposure/palette, and '
                'focus subject -> dramatic trigger -> smooth transition -> destination/hold. '
                'Choose depth of field for each shot, never a universal lens or aperture. '
                'Current explicit shot intent takes priority over contradictory old photography fields. '
                'Do not promise actual cinema quality, model-weight training or unsupported delivery parameters.'}


def apply_cinematic_realism(prompt, model_type, style_key, custom_style_prompt=None, *, language='zh'):
    from services.storyboard.sd25_direction import photoreal_project
    body = _SECTION.sub('', prompt or '').rstrip()
    if model_type not in SEEDANCE_MODELS or not photoreal_project(style_key, custom_style_prompt):
        return body, None
    contract = json.loads(read_skill('cinematic_realism_runtime'))
    lang = 'en' if language == 'en' else 'zh'
    return (body + ('\n\n' if body else '') + HEADINGS[lang] + '\n' + contract['runtime'][lang],
        {'revision': contract['revision'], 'style_key': style_key, 'photoreal': True})
