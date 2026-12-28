"""Compile confirmed placement instances and support into compact directing facts."""
import re
from collections import Counter

from schemas.scene import BlockingMap

HEADING = '【已确认场面布局】'
EN_HEADING = '[Confirmed scene staging]'
SECTION = re.compile(r'(?m)^(?:【已确认场面布局】|\[Confirmed scene staging\])\r?\n[^\r\n]*(?:\r?\n){0,2}')


def staging_context(params):
    raw = (params or {}).get('blocking_map')
    if not raw:
        return None
    plan = BlockingMap.model_validate(raw)
    people = [asset.model_dump(exclude_none=True) for asset in plan.assets if asset.kind == 'person' and asset.visible is not False]
    props = [asset.model_dump(exclude_none=True) for asset in plan.assets if asset.kind == 'prop']
    if not people and not any(asset.get('support') for asset in props):
        return None
    counts = dict(Counter(person.get('asset_name') or person['name'] for person in people))
    return {'orientation': plan.orientation, 'people': people, 'counts': counts, 'props': props,
        'anchors': [asset.model_dump(exclude_none=True) for asset in plan.assets if asset.kind == 'anchor'],
        'cameras': [camera.model_dump(exclude_none=True) for camera in plan.cameras],
        'rule': 'Confirmed world placement takes precedence over contradictory shoulder-level/framing prose. '
                'Each named person instance is one body; multiple reference views are the same person. '
                'Establish foreground and background people before tightening framing. '
                'Keep each prop at its named support/elevation; hidden props remain hidden. '
                'Preserve exact story, speech and within-shot actions.'}


def apply_staging_rules(prompt, params, *, language='zh'):
    body = SECTION.sub('', prompt or '').rstrip()
    context = staging_context(params)
    if not context:
        return body, None
    english = language == 'en'
    parts = []
    counts = '、'.join(f'{name}={count}' for name, count in context['counts'].items())
    parts.append(('Actual on-set bodies, not reference views: ' if english else '实体人数（不按参考图视角增加演员）：') + counts)
    parts.append(('Coordinates are floor-plan x/y, not image coordinates. ' if english else '坐标为场地平面x/y，不是画面位置。') + context['orientation'])
    for person in context['people']:
        parts.append(f"{person['name']}({person['x']},{person['y']})"
            + (f"→({person['end']['x']},{person['end']['y']})" if person.get('end') else '')
            + '：' + '；'.join(str(person.get(key) or '') for key in ('posture', 'facing')).strip('；'))
    for prop in context['props']:
        text = f"{prop['name']}({prop['x']},{prop['y']})"
        if prop.get('support'):
            text += (' supported by ' if english else '由') + prop['support'] + ('' if english else '承重')
        if prop.get('elevation_cm') is not None:
            text += ('; bottom elevation ' if english else '；底面离地') + f"{prop['elevation_cm']:g}cm"
        if prop.get('visible') is False:
            text += '; ' + ('hidden, do not show' if english else '容器内不可见，不展示')
        parts.append(text)
    for anchor in context['anchors']:
        if anchor.get('facing'):
            parts.append(f"{anchor['name']}({anchor['x']},{anchor['y']})：{anchor['facing']}")
    parts.append('Keep the full cast, support surfaces and background table visible in the establishing frame; do not tighten away required people or move a prop to shoulder level. Never render this plan, labels or reference panels.' if english else
        '先用完整场面建立前景人物、后排桌边人群和道具接触面；不为脸部特写挤掉背景人物，不把桌上道具抬到肩部。定位图、文字标签和参考拼图不进入成片。')
    return body + '\n\n' + (EN_HEADING if english else HEADING) + '\n' + ' '.join(parts), {'counts': context['counts'], 'support_count': sum(bool(prop.get('support')) for prop in context['props'])}
