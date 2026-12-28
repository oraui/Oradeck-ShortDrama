"""One camera vocabulary for the skill, planning, UI and generation."""
import json

from prompts.skill_pack import read_skill
from schemas.cinematography import DirectionSettings, ShotDirectionPreferences


def technique_catalog():
    return json.loads(read_skill('camera_techniques'))['techniques']


def technique_instruction(ids):
    selected = set(ids or [])
    return '\n'.join(f'{item["name"]}（{item["english"]}）：{item["execution"]} {item["continuity"]}'
        for item in technique_catalog() if item['id'] in selected)


def shot_preferences(scene):
    return ShotDirectionPreferences.model_validate((scene.metadata or {}).get('direction_preferences') or {})


def effective_settings(scene, project_settings):
    preferences = shot_preferences(scene)
    result = dict(project_settings)
    for key in ('camera_motion', 'state_continuity'):
        value = getattr(preferences, key)
        if value is not None:
            result[key] = value
    if preferences.techniques is not None:
        result['preferred_techniques'] = preferences.techniques
    if preferences.camera_motion is None and (preferences.techniques or preferences.notes.strip()):
        result['camera_motion'] = True
    return DirectionSettings.model_validate(result).model_dump()
