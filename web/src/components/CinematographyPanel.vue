<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Video, Route, ScanEye } from 'lucide-vue-next'
import { api } from '@/api'
import { cameraTechniques, defaultDirectionSettings, type DirectionSettings, type DirectionReport } from '@/shared/cinematography'
import AppButton from './AppButton.vue'
import CameraTechniquePicker from './CameraTechniquePicker.vue'

const props = defineProps<{ projectId: number; chapterId: number; disabled?: boolean; beforeRun?: () => Promise<boolean> }>()
const emit = defineEmits<{ report: [value: DirectionReport] }>()
const report = ref<DirectionReport | null>(null)
const settings = ref(defaultDirectionSettings())
const techniqueDraft = ref<string[] | null>(null)
const selectedTechniques = computed(() => techniqueDraft.value ?? settings.value.preferred_techniques ?? [])
const libraryOpen = ref(false)
const error = ref('')
const saving = ref(false)
const submitting = ref(false)
const loading = ref(true)
const clockNow = ref(Date.now())
const taskRunning = computed(() => Boolean(report.value?.task && [1, 2, 6].includes(report.value.task.status)))
const busy = computed(() => saving.value || submitting.value || taskRunning.value)
const canPlan = computed(() => settings.value.camera_motion || settings.value.state_continuity || Boolean(techniqueDraft.value?.length))
const taskText = computed(() => {
  const task = report.value?.task
  if (!task) return ''
  const title = task.request_params?.operation === 'plan_cinematography' ? '整集运镜规划' : '成片检查'
  if ([1, 2, 6].includes(task.status)) {
    const phase = report.value?.activity?.phase
    const phases: Record<string, string> = {queued: '正在排队等待助手模型', waiting_model: '请求已提交，等待模型返回完整方案',
      model_responding: '模型正在返回内容，尚未完成整集校验', validating: '已收到结果，正在校验与保存'}
    const count = report.value?.shots.length || 0
    const start = Date.parse(task.started_at || task.created_at)
    const elapsed = Number.isFinite(start) ? Math.max(0, Math.floor((clockNow.value - start) / 1000)) : 0
    const timing = Number.isFinite(start) ? ` · 已用时 ${Math.floor(elapsed / 60)} 分 ${elapsed % 60} 秒` : ''
    if (task.request_params?.operation === 'plan_cinematography') {
      return `${title}：${phases[phase || ''] || '请求已提交，等待完整方案'}（共 ${count} 镜）${timing}`
    }
    const data = task.response_data || {}
    return `${title}：已处理 ${Number(data.completed || 0) + (Array.isArray(data.errors) ? data.errors.length : 0)}/${data.total || count} 段${timing}`
  }
  if (task.status === 4) return `${title}失败：${task.error_message || '请检查模型配置后重试'}`
  if (task.status === 5) return `${title}已取消`
  const data = task.response_data || {}
  return task.request_params?.operation === 'plan_cinematography' ? `已规划 ${data.planned ?? 0} 镜` : `已检查 ${data.completed ?? 0}/${data.total ?? 0} 段，失败 ${Array.isArray(data.errors) ? data.errors.length : 0} 段`
})
const planned = computed(() => report.value?.shots.filter(row => row.plan && !row.stale).length || 0)
const issues = computed(() => report.value?.shots.filter(row => row.audit?.status === 'issues').length || 0)
let timer: ReturnType<typeof setTimeout> | undefined
let generation = 0
let refreshRequest = 0
async function refresh(version = generation) {
  if (!props.chapterId) return
  const request = ++refreshRequest
  try {
    const data = (await api.cinematography(props.chapterId)).data
    if (version !== generation || request !== refreshRequest) return
    report.value = data
    clockNow.value = Date.now()
    if (!saving.value) settings.value = {...defaultDirectionSettings(), ...data.settings}
    emit('report', data)
  } catch (e) { if (version === generation && request === refreshRequest) error.value = (e as Error).message }
  finally {
    if (version === generation && request === refreshRequest) {
      loading.value = false
      clearTimeout(timer)
      const runningShot = report.value?.shots.some(row => row.task && [1, 2, 6].includes(row.task.status))
      timer = setTimeout(() => { void refresh(version) }, busy.value || runningShot ? 2500 : 10000)
    }
  }
}
async function save(patch: Partial<DirectionSettings>) {
  const version = generation
  const next = {...settings.value, ...patch}
  saving.value = true
  error.value = ''
  try {
    await api.updateNovel(props.projectId, {cinematography_settings: next})
    if (version !== generation) return
    refreshRequest++
    settings.value = next
    await refresh(version)
  } catch (e) { if (version === generation) error.value = (e as Error).message }
  finally { if (version === generation) saving.value = false }
}
async function run(action: 'plan' | 'audit') {
  if (busy.value) return
  const version = generation, chapterId = props.chapterId
  submitting.value = true
  error.value = ''
  try {
    if (props.beforeRun && !await props.beforeRun()) throw new Error('请先保存或检查未保存的分镜修改')
    if (version !== generation) return
    if (action === 'plan' && techniqueDraft.value !== null) {
      const next = {...settings.value, preferred_techniques: [...techniqueDraft.value],
        camera_motion: settings.value.camera_motion || techniqueDraft.value.length > 0}
      await api.updateNovel(props.projectId, {cinematography_settings: next})
      if (version !== generation) return
      refreshRequest++
      settings.value = next
      techniqueDraft.value = null
    }
    await api.runCinematography(chapterId, action)
    await refresh(version)
  } catch (e) { if (version === generation) error.value = (e as Error).message }
  finally { if (version === generation) submitting.value = false }
}
watch(() => [props.chapterId, props.projectId], () => {
  generation++
  clearTimeout(timer)
  report.value = null
  techniqueDraft.value = null
  error.value = ''
  loading.value = true
  saving.value = false
  submitting.value = false
  void refresh()
}, {immediate: true})
onBeforeUnmount(() => { generation++; clearTimeout(timer) })
defineExpose({refresh})
</script>
<template>
  <section class="cinematography-panel" aria-label="运镜与接戏">
    <header><div><Video :size="18" aria-hidden="true" /><strong>运镜与接戏</strong><span>整集规划 → 顺序生成 → 实际画面检查</span></div><small>{{ planned }}/{{ report?.shots.length || 0 }} 镜方案有效 · {{ issues }} 镜有问题</small></header>
    <fieldset :disabled="disabled || busy || loading" class="direction-controls">
      <legend class="sr-only">运镜和连续性开关</legend>
      <label><input type="checkbox" :checked="settings.camera_motion" @change="save({camera_motion: ($event.target as HTMLInputElement).checked})" />运镜技能</label>
      <label><input type="checkbox" :checked="settings.state_continuity" @change="save({state_continuity: ($event.target as HTMLInputElement).checked})" />人物状态接戏</label>
      <label><input type="checkbox" :checked="settings.auto_audit" @change="save({auto_audit: ($event.target as HTMLInputElement).checked})" />新视频自动检查</label>
      <label>运镜偏好<select :value="settings.motion_style" @change="save({motion_style: ($event.target as HTMLSelectElement).value as DirectionSettings['motion_style']})"><option value="motivated">按剧情设计</option><option value="tracking">持续跟拍</option><option value="dolly">推进 / 拉远</option><option value="orbit">弧线环绕</option><option value="reveal">移动揭示空间</option></select></label>
      <label>MiniMax H3 项目色调<select :value="settings.h3_color_grade" @change="save({h3_color_grade: ($event.target as HTMLSelectElement).value as DirectionSettings['h3_color_grade']})"><option value="script">跟随分镜</option><option value="neutral">自然中性 · 减黄去灰</option><option value="cool">清冷 · 冷调暗部</option><option value="warm">暖光 · 自然肤色</option></select></label>
    </fieldset>
    <details class="technique-library" @toggle="libraryOpen = ($event.target as HTMLDetailsElement).open"><summary>18 种镜头技巧与整集偏好</summary>
      <p>勾选整集优先考虑的技巧，规划时按各镜剧情分配，留空时从全部 18 项中选择。每镜摘要显示实际采用的技巧，展开可看主运动与执行路径。本镜指定技巧可在下方单独设置。</p>
      <CameraTechniquePicker v-if="libraryOpen" :items="report?.techniques || cameraTechniques" :selected="selectedTechniques" :disabled="disabled || saving || submitting" @update:selected="techniqueDraft = [...$event]" />
      <p v-if="techniqueDraft !== null" role="status">技巧选择已在当前页面暂存，点击「规划本集运镜与接戏」后统一保存并开始规划。</p>
    </details>
    <p>色调用于本项目之后生成的 H3 视频，保存后即可生成，无需重新规划运镜。</p>
    <p>上方规划覆盖整集，每镜下方也可单独设置、规划和编辑。镜头技巧控制构图、角度、摄影机运动、焦点和速度；接戏记录人物首尾状态、站位、视线与道具。连续段生成时引用上一镜实际尾帧。</p>
    <p>分镜提取后不会自动优化或规划，点击整集或单镜规划按钮后才会请求助手模型。</p>
    <p>已保存方案可复用：切换视频模型、分辨率、比例、音色、自动检查或调整时长无需重规划；已保存专项稿沿用通用分镜依据。改变剧情动作、人物绑定、站位或顺序时，仅标出受影响镜头及连续接点。相同依据再次点击会复用已有方案。</p>
    <div class="direction-actions"><AppButton variant="secondary" size="sm" :loading="submitting" :disabled="disabled || busy || loading || !report?.shots.length || !canPlan" @click="run('plan')"><Route :size="16" aria-hidden="true" />规划本集运镜与接戏</AppButton><AppButton variant="secondary" size="sm" :disabled="disabled || busy || loading || !report?.shots.some(row => row.video_id)" @click="run('audit')"><ScanEye :size="16" aria-hidden="true" />检查本集成片</AppButton><AppButton variant="ghost" size="sm" :disabled="saving || submitting" @click="refresh()">刷新状态</AppButton></div>
    <p class="cost-note">规划使用助手模型；检查使用支持图像理解的助手模型，均按当前配置计费。自动检查只对之后新生成的视频生效；接戏队列在检查有问题或无法确认时停止。不会自动重拍。单图参考模型优先使用前镜尾帧，其余资产保留文字设定；生成模型仍可能不遵守约束。</p>
    <p v-if="report?.shots.some(row => row.stale && !row.storyboard_confirmed)" class="warning">方案需要更新 {{ report.shots.find(row => row.stale && !row.storyboard_confirmed)?.stale_reason || '画面内容或运镜设置已改变' }}。请核对变化后更新，已确认故事板的分镜可直接按故事板生成。</p>
    <div v-if="taskText" class="direction-progress" role="status"><progress v-if="taskRunning" aria-label="正在等待运镜任务完整结果，完成比例尚不可确定" /><span>{{ taskText }}</span></div>
    <p v-if="taskRunning && report?.task?.request_params?.operation === 'plan_cinematography'">整集方案需要完整返回并校验后才保存；等待期间不显示推测的完成百分比。方案完成后，展开每镜左侧「运镜与接戏」查看，视频生成时会自动带入。</p>
    <p v-if="report?.shots.find(row => row.movement_arc)?.movement_arc"><b>整集运动节奏：</b>{{ report.shots.find(row => row.movement_arc)?.movement_arc }}</p>
    <p v-if="error" role="alert" class="warning">{{ error }}</p>
  </section>
</template>
<style scoped>
.cinematography-panel { margin: 16px 0; padding: 16px 18px; border: 1px solid var(--app-border, #e0e4ed); border-radius: 12px; background: var(--app-surface, #fff); color: var(--app-text-secondary, #555e70); font-size: 12px; }
header, header > div, .direction-controls, .direction-actions, .direction-progress { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 18px; } header { justify-content: space-between; } header strong { color: var(--app-text-primary, #283149); font-size: 14px; } header small { font-size: 12px; }
.direction-controls { border: 0; padding: 8px 0 0; margin: 0; } label { display: inline-flex; gap: 7px; align-items: center; min-height: 44px; cursor: pointer; } input { accent-color: var(--app-accent, #5b5cf6); width: 16px; height: 16px; } select { min-height: 36px; padding: 6px; border: 1px solid var(--app-border, #dce1ea); border-radius: 7px; color: inherit; background: var(--app-surface, white); } p { line-height: 1.65; margin: 10px 0; } .cost-note { color: var(--app-text-muted, #646d80); }.warning { color: #8a440c; } .direction-progress { margin-top: 12px; } progress { max-width: 180px; accent-color: var(--app-accent, #5b5cf6); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }
@media (max-width: 640px) { .cinematography-panel { padding: 12px; } header > div > span { flex-basis: 100%; } .direction-actions > button { flex: 1 1 auto; min-height: 44px; } }
</style>
