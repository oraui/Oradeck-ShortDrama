"""Planned direction and observed evidence are deliberately separate contracts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


TechniqueId = Literal['whip_pan', 'through_legs', 'over_hip', 'over_shoulder', 'reverse_arc',
    'overhead', 'orbit', 'bay_orbit', 'rack_focus', 'eye_level', 'low_angle', 'slow_push',
    'close_tracking', 'expression_closeup', 'slow_motion', 'birds_eye', 'dutch_angle', 'steadicam']


class ShotDirectionPreferences(BaseModel):
    model_config = ConfigDict(extra='forbid')
    camera_motion: bool | None = None
    state_continuity: bool | None = None
    techniques: list[TechniqueId] | None = Field(default=None, description='null 继承项目偏好，空列表按剧情自动选择')
    notes: str = Field(default='', max_length=4000)


class ShotDirectionUpdate(BaseModel):
    model_config = ConfigDict(extra='forbid')
    preferences: ShotDirectionPreferences
    source_version: str
    plan: 'ShotDirection | None' = None


class DirectionSettings(BaseModel):
    model_config = ConfigDict(extra='forbid')
    camera_motion: bool = False
    state_continuity: bool = False
    auto_audit: bool = False
    motion_style: Literal['motivated', 'tracking', 'dolly', 'orbit', 'reveal'] = 'motivated'
    h3_color_grade: Literal['script', 'neutral', 'cool', 'warm'] = 'script'
    preferred_techniques: list[TechniqueId] = Field(default_factory=list)


class CharacterState(BaseModel):
    name: str
    posture: Literal['sitting', 'standing', 'walking', 'running', 'lying', 'crouching', 'kneeling', 'unknown']
    position: str = Field(description='位置、相对固定地标和画面左右；不可见时明确 unknown')
    facing: str
    held_props: list[str]
    action_phase: str = Field(description='动作正在进行的阶段，不得提前完成下一镜动作')


class ObservedCharacterState(CharacterState):
    wardrobe: str = Field(default='unknown', description='实际可见服装、颜色、饰边与发型；不可见时 unknown，不从计划推断')
    wardrobe_matches_reference: bool | None = Field(default=None, description='仅实图检查：服装是否与所给角色设计图一致；无参考或不可见时 null')


class ShotDirection(BaseModel):
    sequence: int
    continuity_group: str = Field(description='同一时空连续段标识')
    transition: Literal['continuous', 'time_jump', 'location_change', 'cutaway']
    transition_reason: str
    camera_move: Literal['tracking', 'dolly_in', 'dolly_out', 'truck', 'pan', 'tilt', 'orbit', 'crane', 'reveal', 'static']
    techniques: list[TechniqueId] = Field(default_factory=list, description='实际采用的机位、构图、运动、焦点和速度技巧；在 camera_path 写明各自的对象、时机与落点')
    camera_start: str
    camera_end: str
    camera_path: str = Field(description='一条主路径，实际位移/视差、速度、焦点、轴线、保持不变的事物')
    movement_reason: str
    boundary_action: str = Field(description='首尾动作如何承接；不得用停住摆姿势作为每镜的结尾')
    start_states: list[CharacterState]
    end_states: list[CharacterState]


class EpisodeDirection(BaseModel):
    movement_arc: str = Field(description='整集运镜节奏；能用移动和调度完成的情节避免拆成反复切换')
    shots: list[ShotDirection]


class VisualIssue(BaseModel):
    severity: Literal['warning', 'error']
    at_seconds: float = Field(ge=0)
    category: Literal['posture', 'position', 'identity', 'costume', 'presence', 'props', 'axis', 'camera', 'freeze', 'join', 'speaker', 'other']
    evidence: str
    suggestion: str


class SpeakingFaceObservation(BaseModel):
    turn: int = Field(ge=1)
    visible_articulating_actor: str | None
    evidence: str = Field(min_length=1)


class VisualAudit(BaseModel):
    confidence: float = Field(ge=0, le=1)
    start_states: list[ObservedCharacterState]
    end_states: list[ObservedCharacterState]
    camera_observation: str
    boundary_observation: str
    uncertain: list[str]
    issues: list[VisualIssue]
    speaking_faces: list[SpeakingFaceObservation] = Field(default_factory=list)
