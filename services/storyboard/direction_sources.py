"""Direction depends on visual facts, never on elapsed time or generated voice bindings."""
import re
import json
from services.creation_agent.plan_sources import fingerprint
from prompts.storyboard_sheet_binding import sheet_binding_lines
from services.storyboard.sheet_history import SHEET_ID
from services.video.reference_media import reference_mention_syntax


def visual_prompt(prompt, sheet=None):
    lines = str(prompt or '').replace('\r\n', '\n').split('\n')
    marker = reference_mention_syntax('image', SHEET_ID)
    if any(marker in line for line in lines):
        # Compare only exact editor-inserted instructions. A director's own
        # blocking or camera note on the same line remains a visual edit.
        bindings = sheet_binding_lines(sheet or {}, marker)
        lines = [line for line in lines if line.strip() not in bindings]
    kept, voice = [], False
    for line in lines:
        stripped = line.strip()
        if stripped in {'【角色 / 道具 / 场景引用】', '[Character / Prop / Location references]'}:
            continue
        if re.fullmatch(r'(?:角色音色参考|Voice references)[：:]', stripped):
            voice = True
            continue
        if voice and (not stripped or re.match(r'^(?:@音频\d+|\[音频\d+\]|@Audio\d+)\s', stripped)):
            continue
        voice = False
        kept.append(line.strip())
    # The editor creates this otherwise-empty container when inserting voices.
    text = '\n'.join(kept)
    text = re.sub(r'(?:【角色 / 道具 / 场景引用】|\[Character / Prop / Location references\])\s*\n(?=\s*(?:【|\[|$))', '', text)
    return re.sub(r'\n\s*\n+', '\n', text).strip()


def visual_facts(facts):
    return {**facts, 'settings': {k: v for k, v in facts['settings'].items() if k not in {'auto_audit', 'h3_color_grade'}},
        'shots': [{**shot, 'prompt': visual_prompt(shot.get('prompt')), 'variants': shot.get('variants') or {}}
                  for shot in facts['shots']]}


def prompt_aliases(metadata):
    """Only saved, exact optimizer outputs may resolve to their confirmed story draft."""
    aliases = {}
    for version in (metadata.get('video_prompt_versions') or {}).values():
        try:
            inputs = json.loads(version['input']) if isinstance(version['input'], str) else version['input']
            generic = inputs['generic_prompt']
            if isinstance(generic, str) and isinstance(version['prompt'], str):
                sheet = metadata.get('storyboard_sheet')
                aliases[visual_prompt(version['prompt'], sheet)] = visual_prompt(generic, sheet)
        except (KeyError, ValueError, TypeError):
            continue
    return aliases


def planning_prompt(scene):
    metadata = scene.metadata or {}
    text = visual_prompt(scene.prompt, metadata.get('storyboard_sheet'))
    return prompt_aliases(metadata).get(text, text)


def shot_basis(shot):
    # Duration changes execution speed, variant/artwork changes appearance; neither
    # changes the already planned camera path or the characters' boundary poses.
    return {k: v for k, v in shot.items() if k not in {'duration', 'variants', 'direction_boundary'}}


def context_basis(facts, shot=None):
    result = {'story': facts['story'], 'motion_style': facts['settings'].get('motion_style')}
    preferred = facts['settings'].get('preferred_techniques')
    if shot and (shot.get('direction_preferences') or {}).get('techniques') is not None:
        preferred = shot['direction_preferences']['techniques']
    if preferred:
        result['preferred_techniques'] = preferred
    return result


def planning_facts(facts):
    return {**context_basis(facts), 'shots': [shot_basis(s) for s in visual_facts(facts)['shots']]}


def plan_source(shot, facts, previous=None):
    return {'version_schema': 3, 'source': fingerprint(shot_basis(shot)),
        'context_source': fingerprint(context_basis(facts, shot)),
        'previous_scene_id': previous['scene_id'] if previous else None,
        'previous_source': fingerprint(shot_basis(previous)) if previous else None,
        'previous_boundary': fingerprint(previous.get('direction_boundary')) if previous else None}


def plan_is_current(stored, shot, facts, previous=None):
    if stored.get('version_schema') != 3:
        return stored.get('version') == direction_version(facts)
    expected = plan_source(shot, facts, previous)
    keys = ['source', 'context_source']
    if (stored.get('plan') or {}).get('transition') == 'continuous':
        keys += ['previous_scene_id', 'previous_source']
        if 'previous_boundary' in stored and previous and previous.get('direction_boundary'):
            keys.append('previous_boundary')
    return all(stored.get(key) == expected[key] for key in keys)


def direction_version(facts):
    return fingerprint(planning_facts(facts))


def storyboard_direction_version(scene):
    from services.storyboard.sheet_history import confirmed_sheet_url, sheet_revision
    metadata = scene.metadata or {}
    return fingerprint([planning_prompt(scene), scene.prompt_params, scene.description,
        metadata.get('direction_preferences'), metadata.get('asset_variant_ids'),
        sheet_revision(scene), bool(confirmed_sheet_url(metadata))])


def current_direction_version(scene, video):
    if ((video.metadata or {}).get('cinematography') or {}).get('basis') == 'storyboard':
        return storyboard_direction_version(scene)
    return ((scene.metadata or {}).get('cinematography') or {}).get('version')


async def recorded_direction_source(chapter_id, version):
    from models.ai_task import AiTask
    from models.agent_operation import AgentOperation
    # Admission snapshots and the automatic pipeline's source receipt are both durable.
    for task in await AiTask.filter(task_type__in=[3, 11]).order_by('-created_at').limit(300):
        params = task.request_params or {}
        if params.get('chapter_id') != chapter_id:
            continue
        receipt = await AgentOperation.get_or_none(task=task, key='source:direction:' + str(version), state='completed')
        if receipt:
            return {'input': receipt.result['input'], 'task': task}
        if params.get('direction_version') == version and params.get('direction_input'):
            return {'input': params['direction_input'], 'task': task}
        source = await AgentOperation.get_or_none(task=task, key='source:episode-direction', state='completed')
        if source and source.result.get('version') == version:
            return {'input': source.result['input'], 'task': task}
    return None


async def migrate_reusable_plans(chapter_id=None):
    """Rebase legacy plans only with exact stored optimizer provenance, never an LLM guess."""
    from models.scene import Scene
    from services.creation_objects import project_write
    from services.storyboard.cinematography import episode_input
    from models.agent_operation import AgentOperation
    chapters = [chapter_id] if chapter_id else list({row.chapter_id for row in await Scene.all().only('chapter_id', 'metadata')
        if (row.metadata or {}).get('cinematography')})
    count = 0
    for identifier in chapters:
        chapter, _, _, _ = await episode_input(identifier)
        async with project_write(chapter.novel_id):
            _, rows, facts, version = await episode_input(identifier)
            sources = {}
            binding_records = {}
            aliases = {row.id: prompt_aliases(row.metadata or {}) for row in rows}
            for index, row in enumerate(rows):
                stored = (row.metadata or {}).get('cinematography') or {}
                old = stored.get('version')
                if not stored.get('plan'):
                    continue
                if stored.get('version_schema') == 3:
                    current_shot = facts['shots'][index]
                    previous = facts['shots'][index-1] if index else None
                    if plan_is_current(stored, current_shot, facts, previous):
                        continue
                    if old not in binding_records:
                        record = await recorded_direction_source(identifier, old)
                        binding_records[old] = record['input'] if record else None
                    original = binding_records[old]
                    if not original:
                        continue
                    # Plans saved with a sheet already attached used the literal
                    # binding in their hashes. Rebase only those proven inputs.
                    prior = {s['scene_id']: s for s in original['shots']}
                    updated = dict(stored)
                    for key, shot in [('source', current_shot), ('previous_source', previous)]:
                        source = prior.get(shot['scene_id']) if shot else None
                        if not source or stored.get(key) != fingerprint(shot_basis(source)):
                            continue
                        raw = source['prompt']
                        if reference_mention_syntax('image', SHEET_ID) not in raw:
                            continue
                        text = visual_prompt(raw)
                        normalized = {**source, 'prompt': aliases[shot['scene_id']].get(text, text)}
                        if shot_basis(normalized) == shot_basis(shot):
                            updated[key] = fingerprint(shot_basis(shot))
                    if updated != stored:
                        row.metadata = {**row.metadata, 'cinematography': updated}
                        await row.save(update_fields=['metadata'])
                        count += 1
                    continue
                if old not in sources:
                    record = await recorded_direction_source(identifier, old)
                    if record:
                        original = record['input']
                        normalized = {**original, 'shots': [{**s, 'prompt': aliases.get(s['scene_id'], {}).get(
                            visual_prompt(s.get('prompt')), visual_prompt(s.get('prompt')))} for s in original['shots']]}
                        sources[old] = record if direction_version(normalized) == version else None
                    else:
                        sources[old] = None
                record = sources[old]
                if not record:
                    continue
                updated = {**stored, **plan_source(facts['shots'][index], facts, facts['shots'][index-1] if index else None),
                    'version': version, 'legacy_version': old}
                row.metadata = {**row.metadata, 'cinematography': updated}
                await row.save(update_fields=['metadata'])
                await AgentOperation.get_or_create(task=record['task'], key='source:direction:' + version,
                    defaults={'state':'completed', 'result':{'input':facts}})
                count += 1
    return count


async def migrate_direction_sources(chapter_id=None):
    """Upgrade legacy fingerprints only when unchanged visual inputs can be proven."""
    from models.scene import Scene
    from models.chapter import Chapter
    from services.creation_objects import project_write
    from services.storyboard.cinematography import episode_input, scene_input
    chapters = [chapter_id] if chapter_id else list({row.chapter_id for row in await Scene.all().only('chapter_id', 'metadata')
        if (row.metadata or {}).get('cinematography')})
    migrated = 0
    for identifier in chapters:
        chapter = await Chapter.filter(id=identifier, novel__deleted_at=None).first()
        if chapter is None:
            continue
        async with project_write(chapter.novel_id):
            _, scenes, facts, current = await episode_input(identifier)
            legacy = {row.metadata['cinematography']['version'] for row in scenes
                if (row.metadata or {}).get('cinematography', {}).get('plan')
                and row.metadata['cinematography'].get('version_schema') not in {2, 3}}
            compatible = {}
            for version in legacy:
                record = await recorded_direction_source(identifier, version)
                source = record['input'] if record else None
                if source is None or direction_version(source) != current:
                    continue
                compatible[version] = record
            # Restore one complete episode plan, never a mix of different runs.
            replacement, owner = None, None
            for record in sorted(compatible.values(), key=lambda item: item['task'].created_at, reverse=True):
                replacement = await completed_direction(record['task'], record['input'])
                if replacement:
                    owner = record['task']
                    break
            for row in scenes:
                stored = (row.metadata or {}).get('cinematography') or {}
                if stored.get('version') not in compatible:
                    continue
                updated = {**stored, 'version': current, 'version_schema': 2,
                    'source': fingerprint(scene_input(row)), 'legacy_version': stored['version']}
                if replacement:
                    updated.update(plan=next(s.model_dump() for s in replacement.shots if s.sequence == row.sequence),
                        movement_arc=replacement.movement_arc, task_id=str(owner.id))
                row.metadata = {**row.metadata, 'cinematography': updated}
                await row.save(update_fields=['metadata'])
                migrated += 1
    return migrated


async def completed_direction(task, source):
    from models.agent_operation import AgentOperation
    from schemas.cinematography import EpisodeDirection
    from services.storyboard.cinematography import validate_direction
    for row in await AgentOperation.filter(task=task, key__startswith='model:structured:EpisodeDirection', state='completed'):
        data = row.result
        if not data or 'shots' not in data:
            continue
        shots = data['shots']
        try:
            plan = EpisodeDirection(movement_arc=data['movement_arc'],
                shots=[shots[str(s['sequence'])] for s in source['shots']] if isinstance(shots, dict) else shots)
            validate_direction(plan, source)
            return plan
        except (ValueError, KeyError):
            continue
    return None


async def changed_direction_inputs(chapter_id, previous_version, current_facts):
    record = await recorded_direction_source(chapter_id, previous_version)
    if not record:
        return ['规划依据与当前画面内容不一致']
    before, after = visual_facts(record['input']), visual_facts(current_facts)
    changes = []
    if before['story'] != after['story']:
        changes.append('本集剧本已修改')
    if before['settings'] != after['settings']:
        changes.append('运镜偏好或人物接戏设置已修改')
    a, b = {s['scene_id']: s for s in before['shots']}, {s['scene_id']: s for s in after['shots']}
    if a.keys() != b.keys():
        changes.append('本集分镜数量或顺序已改变')
    labels = {'prompt': '画面提示词', 'description': '分镜描述', 'duration': '时长', 'assets': '绑定素材',
              'variants': '角色形态', 'blocking': '站位图', 'sequence': '顺序', 'direction_preferences': '本镜运镜选择', 'direction_boundary': '人物尾态或尾机位'}
    for identifier in a.keys() & b.keys():
        fields = [label for key, label in labels.items() if a[identifier].get(key) != b[identifier].get(key)]
        if fields:
            changes.append(f'第 {b[identifier]["sequence"]} 镜的{"、".join(fields)}已改变')
    return changes[:5] or ['规划依据与当前画面内容不一致']
