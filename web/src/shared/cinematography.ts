import type { AiTask } from '@/types'
import techniqueCatalog from '../../../prompts/skills/novelvids-cinematography/references/techniques.json'

export interface DirectionSettings {
  camera_motion: boolean
  state_continuity: boolean
  auto_audit: boolean
  motion_style: 'motivated' | 'tracking' | 'dolly' | 'orbit' | 'reveal'
  h3_color_grade?: 'script' | 'neutral' | 'cool' | 'warm'
  preferred_techniques?: string[]
}
export interface CameraTechnique {
  id: string; name: string; english: string; category: string; intent: string; execution: string; continuity: string
}
export const cameraTechniques: CameraTechnique[] = techniqueCatalog.techniques
export interface ShotDirectionPreferences {
  camera_motion: boolean | null; state_continuity: boolean | null; techniques: string[] | null; notes: string
}
export interface ShotDirectionUpdate {
  source_version: string; preferences: ShotDirectionPreferences; plan?: ShotDirection | null
}
export interface CharacterState {
  name: string; posture: string; position: string; facing: string; held_props: string[]; action_phase: string
  wardrobe?: string; wardrobe_matches_reference?: boolean | null
}
export interface ShotDirection {
  sequence: number; continuity_group: string; transition: string; transition_reason: string
  camera_move: string; camera_start: string; camera_end: string; camera_path: string; movement_reason: string
  techniques?: string[]
  boundary_action: string; start_states: CharacterState[]; end_states: CharacterState[]
}
export interface DirectionRow {
  storyboard_confirmed?: boolean
  scene_id: number; sequence: number; plan: ShotDirection | null; stale: boolean; stale_reason?: string | null; movement_arc?: string
  video_id: number | null; audit_task_id?: string | null; audit_error?: string | null
  presence_contract?: {instruction: string; required_end_names: string[]}
  appearance_locks?: {name: string; asset_id: number}[]
  preferences?: ShotDirectionPreferences; settings?: DirectionSettings; edit_version?: string; origin?: string
  task?: AiTask | null
  audit: null | {
    status: string; confidence: number; start_states: CharacterState[]; end_states: CharacterState[]
    camera_observation: string; boundary_observation: string; uncertain: string[]; contact_sheet: string
    speech_observations?: {turn: number; start: number; end: number; expected: string; observed: string | null; evidence: string}[]
    issues: {severity: string; at_seconds: number; category: string; evidence: string; suggestion: string}[]
    freeze_candidates: {start: number; end: number}[]; scan_error?: string
  }
}
export interface DirectionReport {
  settings: DirectionSettings; shots: DirectionRow[]; task: AiTask | null
  techniques?: CameraTechnique[]
  activity?: {phase: string; started_at?: string | null; last_activity_at?: string | null; request_count?: number} | null
}
export const defaultDirectionSettings = (): DirectionSettings => ({camera_motion: false, state_continuity: false, auto_audit: false, motion_style: 'motivated', h3_color_grade: 'script', preferred_techniques: []})
export const postureLabels: Record<string, string> = {sitting: '坐着', standing: '站立', walking: '行走', running: '奔跑', lying: '躺卧', crouching: '蹲着', kneeling: '跪着', unknown: '无法确认'}
export const moveLabels: Record<string, string> = {tracking: '跟拍', dolly_in: '推进', dolly_out: '拉远', truck: '横移', pan: '摇镜', tilt: '俯仰', orbit: '环绕', crane: '升降', reveal: '移动揭示', static: '固定机位'}
export const auditLabels: Record<string, string> = {pass: '采样检查通过', issues: '发现接戏问题', unknown: '需要人工确认', stale: '检查依据已变化'}
