<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { api } from '@/api'
import type { CameraTechnique, DirectionReport, DirectionRow, ShotDirection, ShotDirectionPreferences } from '@/shared/cinematography'
import { moveLabels, postureLabels } from '@/shared/cinematography'
import AppButton from './AppButton.vue'
import CameraTechniquePicker from './CameraTechniquePicker.vue'

const props = defineProps<{ sceneId: number; row?: DirectionRow; techniques: CameraTechnique[]; disabled?: boolean; beforeRun?: () => Promise<boolean> }>()
const emit = defineEmits<{ report: [value: DirectionReport]; refresh: [] }>()
const preferences = ref<ShotDirectionPreferences>({camera_motion: null, state_continuity: null, techniques: null, notes: ''})
const plan = ref<ShotDirection | null>(null)
const editingPlan = ref(false)
const version = ref('')
const saved = ref('')
const busy = ref(false)
const error = ref('')
const message = ref('')
const planning = computed(() => Boolean(props.row?.task && [1, 2, 6].includes(props.row.task.status)))
const dirty = computed(() => saved.value !== JSON.stringify(preferences.value))
const changedExternally = computed(() => Boolean(version.value && props.row?.edit_version !== version.value))
const locked = computed(() => props.disabled || busy.value || planning.value || !props.row)
const triState = (value: boolean | null) => value === null ? 'inherit' : value ? 'on' : 'off'
const parseState = (value: string) => value === 'inherit' ? null : value === 'on'

function reload() {
  const row = props.row
  if (!row) return
  preferences.value = JSON.parse(JSON.stringify(row.preferences || {camera_motion: null, state_continuity: null, techniques: null, notes: ''}))
  plan.value = row.plan ? JSON.parse(JSON.stringify(row.plan)) : null
  version.value = row.edit_version || ''
  saved.value = JSON.stringify(preferences.value)
  editingPlan.value = false
  error.value = ''
}
watch(() => props.row?.edit_version, () => { if (!version.value || (!dirty.value && !editingPlan.value)) reload() }, {immediate: true})

function selectTechniques(ids: string[]) {
  preferences.value.techniques = ids
  preferences.value.camera_motion = true
}
function startEditing() {
  if (!plan.value && props.row) {
    const states = (props.row.appearance_locks || []).map(item => ({name: item.name, posture: 'unknown', position: 'unknown', facing: 'unknown', held_props: [], action_phase: 'unknown'}))
    plan.value = {sequence: props.row.sequence, continuity_group: `scene-${props.sceneId}`, transition: 'location_change', transition_reason: '', camera_move: 'static',
      techniques: preferences.value.techniques || [], camera_start: '', camera_end: '', camera_path: '', movement_reason: '', boundary_action: '', start_states: states, end_states: structuredClone(states)}
  }
  editingPlan.value = true
}
async function save(includePlan = false): Promise<boolean> {
  if (locked.value) return false
  busy.value = true
  error.value = ''; message.value = ''
  try {
    if (props.beforeRun && !await props.beforeRun()) throw new Error('请先保存分镜修改')
    const data = (await api.saveShotDirection(props.sceneId, {source_version: version.value, preferences: preferences.value, ...(includePlan ? {plan: plan.value} : {})})).data
    saved.value = JSON.stringify(preferences.value)
    editingPlan.value = false
    emit('report', data)
    const row = data.shots.find(item => item.scene_id === props.sceneId)
    version.value = row?.edit_version || ''
    plan.value = row?.plan ? structuredClone(row.plan) : null
    message.value = includePlan ? '本镜手动方案已保存，生成时生效' : '本镜选择已保存，点击「规划本镜」落实路径与接点'
    return true
  } catch (e) { error.value = (e as Error).message; return false }
  finally { busy.value = false }
}
async function run() {
  if (editingPlan.value) { error.value = '请先保存或取消手动方案'; return }
  if (!await save()) return
  busy.value = true
  try {
    await api.planShotDirection(props.sceneId)
    message.value = '已提交本镜规划，可在此查看结果'
    emit('refresh')
  } catch (e) { error.value = (e as Error).message }
  finally { busy.value = false }
}
</script>

<template>
  <details class="shot-direction-editor">
    <summary>单镜选择、独立规划与手动编辑</summary>
    <fieldset :disabled="locked">
      <legend class="sr-only">当前分镜的运镜与接戏设置</legend>
      <div class="switches">
        <label>本镜运镜<select :value="triState(preferences.camera_motion)" @change="preferences.camera_motion = parseState(($event.target as HTMLSelectElement).value)"><option value="inherit">继承整集设置</option><option value="on">本镜开启</option><option value="off">本镜关闭</option></select></label>
        <label>本镜人物接戏<select :value="triState(preferences.state_continuity)" @change="preferences.state_continuity = parseState(($event.target as HTMLSelectElement).value)"><option value="inherit">继承整集设置</option><option value="on">本镜开启</option><option value="off">本镜关闭</option></select></label>
      </div>
      <label class="inherit"><input type="checkbox" :checked="preferences.techniques === null" @change="preferences.techniques = ($event.target as HTMLInputElement).checked ? null : []" />继承整集镜头偏好</label>
      <CameraTechniquePicker v-if="preferences.techniques !== null" :items="techniques" :selected="preferences.techniques" :disabled="locked" @update:selected="selectTechniques" />
      <label class="field">本镜导演要求<textarea v-model="preferences.notes" rows="3" maxlength="4000" placeholder="例如从蒯夯右肩看向白袍栾无咎，问句结束后移焦车轮旁的温肃。" /></label>
      <div class="actions">
        <AppButton size="sm" variant="secondary" :loading="busy" :disabled="editingPlan" @click="save()">保存本镜选择</AppButton>
        <AppButton size="sm" variant="secondary" @click="run">规划本镜运镜与接戏</AppButton>
        <AppButton size="sm" variant="ghost" @click="startEditing">{{ plan ? '手动编辑本镜方案' : '手动建立本镜方案' }}</AppButton>
      </div>
      <p>本镜规划使用助手模型计费。手动保存直接生效；整集规划会保留有效的手动方案。本镜生成与故事板使用这些设置。</p>
      <section v-if="editingPlan && plan" class="manual">
        <div class="switches">
          <label>主运动<select v-model="plan.camera_move"><option v-for="(label, key) in moveLabels" :key="key" :value="key">{{ label }}</option></select></label>
          <label>镜间关系<select v-model="plan.transition"><option value="continuous">连续接戏</option><option value="time_jump">剧情时间跳转</option><option value="location_change">剧情换地点</option><option value="cutaway">插入镜头</option></select></label>
          <label>连续段标识<input v-model="plan.continuity_group" required /></label>
        </div>
        <label class="field">转场剧情依据<input v-model="plan.transition_reason" /></label>
        <label class="field">首机位<textarea v-model="plan.camera_start" rows="2" /></label>
        <label class="field">尾机位<textarea v-model="plan.camera_end" rows="2" /></label>
        <label class="field">镜内路径、切点与焦点<textarea v-model="plan.camera_path" rows="4" /></label>
        <label class="field">叙事动机<input v-model="plan.movement_reason" /></label>
        <label class="field">接点动作<textarea v-model="plan.boundary_action" rows="3" /></label>
        <details v-for="endpoint in (['start_states', 'end_states'] as const)" :key="endpoint">
          <summary>{{ endpoint === 'start_states' ? '编辑人物首状态' : '编辑人物尾状态' }}</summary>
          <fieldset v-for="state in plan[endpoint]" :key="state.name" class="character">
            <legend>{{ state.name }}</legend>
            <label>姿态<select v-model="state.posture"><option v-for="(label, key) in postureLabels" :key="key" :value="key">{{ label }}</option></select></label>
            <label>脚位与地标<input v-model="state.position" /></label><label>面向与视线<input v-model="state.facing" /></label>
            <label>手持道具<input :value="state.held_props.join('、')" @input="state.held_props = ($event.target as HTMLInputElement).value.split(/[、,，]/).map(value => value.trim()).filter(Boolean)" /></label>
            <label>动作阶段<input v-model="state.action_phase" /></label>
          </fieldset>
        </details>
        <div class="actions"><AppButton size="sm" @click="save(true)">保存本镜手动方案</AppButton><AppButton size="sm" variant="ghost" @click="reload">取消手动编辑</AppButton></div>
      </section>
    </fieldset>
    <p v-if="planning" role="status">正在规划第 {{ row?.sequence }} 镜，结果完成后自动更新。</p>
    <p v-if="row?.task?.status === 4" role="alert">{{ row.task.error_message }}</p>
    <p v-if="changedExternally" role="alert">本镜或接点已更新。<button type="button" @click="reload">重新载入当前方案</button></p>
    <p v-if="message" role="status">{{ message }}</p><p v-if="error" role="alert">{{ error }}</p>
  </details>
</template>

<style scoped>
.shot-direction-editor { border-top: 1px solid var(--app-border); margin-top: 12px; padding: 8px 0; }
summary { min-height: 44px; cursor: pointer; align-content: center; font-weight: 600; }
fieldset { border: 0; padding: 0; margin: 0; min-width: 0; }
.switches, .actions { display: flex; flex-wrap: wrap; gap: 10px; margin: 10px 0; }
.switches > label, .field, .character label { display: grid; gap: 6px; flex: 1 1 180px; }
.field { margin: 10px 0; }
input, select, textarea { min-height: 40px; padding: 8px; border: 1px solid var(--app-border); border-radius: 7px; background: var(--app-surface); color: var(--app-text-primary); font: inherit; width: 100%; box-sizing: border-box; }
textarea { resize: vertical; line-height: 1.65; }
input:focus-visible, select:focus-visible, textarea:focus-visible, summary:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 2px; }
.inherit { min-height: 44px; display: flex; align-items: center; gap: 8px; }
input[type=checkbox] { width: 16px; min-height: 16px; accent-color: var(--app-accent); }
.character { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 8px; border: 1px solid var(--app-border); border-radius: 8px; padding: 10px; margin: 10px 0; }
p { line-height: 1.7; margin: 8px 0; } [role=alert] { color: var(--creation-danger); }
.manual { margin-top: 14px; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }
@media(max-width:640px) { .character { grid-template-columns: 1fr; } .actions > button { min-height: 44px; flex: 1 1 150px; } }
</style>
