"""Validate the saved prompt against structured output before any chapter writes."""

import json
import re

from collections.abc import Sequence
from services.storyboard.speech_tracks import spoken_parts
from prompts.labels import prompt_label
from prompts.skill_pack import SkillSnapshot
from prompts.storyboard import visible_storyboard_assets, TIMELINE, normalized_storyboard_reference_fields, format_storyboard_prompt, split_storyboard_voice_track
from schemas.scene import SoraScenePromptConfig, SceneEntity
from utils.messages import localized_message


CONTENT_FIELDS = (
    "visual_style", "format_and_look", "lenses_and_filtration", "lighting_and_atmosphere",
    "grade_and_palette", "camera_movement", "time_setting", "environment", "spatial_relationships",
    "visual_prose", "actions", "narration", "dialogue", "sound_design", "transition",
    "effect_restrictions", "allowed_effects",
)


def validate_storyboard_duration(shot: SoraScenePromptConfig, duration_range: Sequence[int] | None) -> None:
    if duration_range is None:
        return
    minimum, maximum = duration_range
    if not minimum <= float(shot.duration.removesuffix("s")) <= maximum:
        raise ValueError(localized_message(
            "第 {p0} 个镜头时长为 {p1}，当前视频模型要求每镜 {p2}–{p3} 秒。请将过长内容拆成连续镜头，保留动作和台词。",
            p0=shot.sequence, p1=shot.duration, p2=minimum, p3=maximum,
        ))


def validate_skill_storyboard_timing(shot: SoraScenePromptConfig) -> None:
    for name in CONTENT_FIELDS:
        value = getattr(shot, name)
        if isinstance(value, str) and not value.strip() or name == "actions" and not value:
            raise ValueError(localized_message("分镜结构化内容不能为空：{p0}", p0=name))
    duration = float(shot.duration.removesuffix("s"))
    voices = []
    for name in ("actions", "narration", "dialogue"):
        for line in getattr(shot, name):
            match = TIMELINE.match(line)
            if not match or not 0 <= float(match[1]) < float(match[2]) <= duration + .001:
                hint = (
                    f'（当前镜头时长 {duration:g}s；actions 格式示例："0s-{min(3, int(duration)) or 1}s: @{{角色名}}具体动作"；'
                    f'dialogue/narration 格式示例："0s-{min(2, int(duration)) or 1}s: 说话者（语气）：台词正文"，无台词传 []）'
                )
                raise ValueError(localized_message("分镜时间轴缺失或超出镜头时长：{p0}", p0=f"{name} {hint}"))
            if name != "actions":
                _, speaker, text = spoken_parts(line)
                if "@{" in text:
                    raise ValueError(localized_message("台词或旁白正文不能包含素材引用，请保留原文内容"))
                prefix, _ = split_storyboard_voice_track(line)
                cue = re.search(r'[（(]([^）)]*)[）)]\s*[:：]\s*$', prefix)
                delivery = cue[1] if cue else ''
                marked = bool(re.search(r'抢话|抢答|插话|打断|叠话|\boverlap(?:ping)?\b|\binterrupt(?:ion|ing)?\b|\binterject(?:ion|ing)?\b', delivery, re.I))
                negated = bool(re.search(r'禁止|不得|不许|无意|(?:不|无)(?:抢话|抢答|插话|打断|叠话)|\b(?:no|without)\s+(?:overlap|interrupt|interject)', delivery, re.I))
                voices.append((float(match[1]), float(match[2]), name, speaker, marked and not negated))
    from prompts.video_performance import performance_contract
    maximum = performance_contract()['max_dialogue_overlap_seconds']
    voices.sort(key=lambda item: item[0])
    for index, current in enumerate(voices):
        # Check every live voice, not only the preceding list item: nested
        # intervals must not hide OS, self-overlap or a third concurrent voice.
        active = [prior for prior in voices[:index] if prior[1] > current[0] + .001]
        if not active:
            continue
        allowed = (current[2] == 'dialogue' and current[4] and len(active) == 1
                   and active[0][2] == 'dialogue'
                   and active[0][3].partition('#')[0] != current[3].partition('#')[0]
                   and min(active[0][1], current[1]) - current[0] <= maximum + .001)
        if not allowed:
            raise ValueError(localized_message("分镜人声时间重叠：仅明确标注的两人短插话可重叠，旁白、内心OS和同人声音不得相叠"))


def validate_blocking_map(shot, snapshot, entities=(), *, required=False):
    if not required and ("blocking_guide" not in snapshot.contents or (shot.duration_split_part is None and shot.blocking_map is None)):
        return
    plan = shot.blocking_map
    if plan is None or len(plan.cameras) != max(1, len(shot.segments)):
        raise ValueError(localized_message("本镜需要空间定位图，标明人物站位及各画面的机位"))
    visible = visible_storyboard_assets(shot, [entity for entity in entities if entity.asset_type != "场景"])
    missing = set(visible) - {asset.asset_name or asset.name for asset in plan.assets}
    if missing:
        raise ValueError(localized_message("空间定位图缺少出镜资产：{p0}", p0="、".join(sorted(missing))))


def prepare_skill_storyboard(storyboard, snapshot: SkillSnapshot, language: str,
                             entities: Sequence[SceneEntity], strategy_key: str, *, scene_layouts: dict | None = None, optional_blocking=False):
    from schemas.agent_workflow import SkillStoryboard, SkillShot
    from prompts.storyboard_strategies import StoryboardStrategyPrompt

    resource = json.loads(snapshot.read("strategies"))[strategy_key]
    strategy = StoryboardStrategyPrompt(key=strategy_key, name=strategy_key, description="",
                                      prohibitions=resource["restrictions"], generation_rules=resource["rules"])
    shots = []
    layouts = dict(scene_layouts or {})
    location_ids = {layout["name"]: key for key, layout in layouts.items()}
    for shot in storyboard.shots:
        if optional_blocking and shot.blocking_map:
            try:
                validate_blocking_map(shot, snapshot, entities, required=True)
            except ValueError:
                shot = shot.model_copy(update={"blocking_map": None})
        if shot.blocking_map and shot.blocking_map.layout:
            layout = shot.blocking_map.layout.model_dump()
            same_location = location_ids.setdefault(layout["name"], layout["id"])
            if same_location != layout["id"] or layouts.setdefault(layout["id"], layout) != layout:
                raise ValueError(localized_message("同一场景形态的底图发生变化，请复用已确认的底图"))
        validate_skill_storyboard_timing(shot)
        normalized = shot.model_copy(update=normalized_storyboard_reference_fields(shot, entities))
        prompt = format_storyboard_prompt(normalized, language, entities=entities, strategy=strategy,
                                         localize_strategy=False)
        prepared = SkillShot.model_validate({**normalized.model_dump(), "prompt": prompt})
        validate_skill_storyboard_shot(prepared, snapshot, language, entities, optional_blocking=optional_blocking)
        shots.append(prepared)
    return SkillStoryboard(shots=shots)


def validate_skill_storyboard_shot(shot: SoraScenePromptConfig, snapshot: SkillSnapshot, language: str,
                                   entities: Sequence[SceneEntity] = (), *, optional_blocking=False) -> None:
    if "storyboard_contract" not in snapshot.contents:
        return
    contract = json.loads(snapshot.read("storyboard_contract"))
    if entities and shot.visible_asset_names is not None:
        unknown = set(shot.visible_asset_names) - {entity.name for entity in entities}
        if unknown:
            raise ValueError(localized_message("出镜名单含未登记的资产或形态：{p0}", p0="、".join(sorted(unknown))))
    shot = shot.model_copy(update=normalized_storyboard_reference_fields(shot, entities))
    prompt = shot.prompt or ""
    from services.storyboard.entities import shot_variant_bindings
    shot_variant_bindings(shot, entities)
    if not optional_blocking or shot.blocking_map:
        validate_blocking_map(shot, snapshot, entities)
    position = 0
    for section in contract["sections"]:
        label = prompt_label(section, language)
        index = prompt.find(label, position)
        if index < 0:
            raise ValueError(localized_message("分镜提示词缺少完整栏目：{p0}", p0=label))
        position = index + len(label)
    compact = lambda value: re.sub(r"\s+", "", value).casefold()
    text = compact(prompt)
    for name in CONTENT_FIELDS:
        values = getattr(shot, name)
        for value in values if isinstance(values, list) else [values]:
            if value.strip() and compact(value) not in text:
                raise ValueError(localized_message("分镜提示词遗漏结构化内容：{p0}", p0=name))
    expected_durations = (
        [float(segment.duration) for segment in shot.segments]
        if getattr(shot, "segments", None)
        else [float(shot.duration.removesuffix("s"))]
    )
    if any(f"@{{镜头时长:{duration:g}s}}" not in prompt for duration in expected_durations):
        raise ValueError(localized_message("分镜提示词缺少镜头时长标记"))
    validate_skill_storyboard_timing(shot)
