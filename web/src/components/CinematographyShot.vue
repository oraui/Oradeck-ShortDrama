<script setup lang="ts">
import { computed } from 'vue'
import { mediaUrl } from '@/api'
import { auditLabels, cameraTechniques, moveLabels, postureLabels, type DirectionRow, type CharacterState, type CameraTechnique, type DirectionReport } from '@/shared/cinematography'
import ShotDirectionEditor from './ShotDirectionEditor.vue'
const props = defineProps<{ row?: DirectionRow; sceneId?: number; techniques?: CameraTechnique[]; disabled?: boolean; beforeRun?: () => Promise<boolean> }>()
const emit = defineEmits<{ report: [value: DirectionReport]; refresh: [] }>()
const techniqueNames = computed(() => (props.row?.plan?.techniques || []).map(id =>
  (props.techniques?.length ? props.techniques : cameraTechniques).find(item => item.id === id)?.name || id).join(' · '))
function stateText(state: CharacterState) {
  return `${state.name}：${postureLabels[state.posture] || state.posture} · ${state.position} · 朝向 ${state.facing} · 手持 ${state.held_props.join('、') || '无/未见'} · ${state.action_phase}${state.wardrobe && state.wardrobe !== 'unknown' ? ` · 服饰记录 ${state.wardrobe}` : ''}`
}
</script>
<template>
  <details class="direction-shot" :class="{ 'needs-review': row?.stale || (row?.audit && row.audit.status !== 'pass') }">
    <summary><strong>运镜与接戏</strong><span>{{ row?.storyboard_confirmed ? '故事板主导' : row?.stale ? '方案需更新' : techniqueNames || (row?.plan ? moveLabels[row.plan.camera_move] || row.plan.camera_move : '尚未规划') }}</span><span v-if="row">{{ row.audit ? auditLabels[row.audit.status] || row.audit.status : row.audit_error ? '检查失败' : row.video_id ? '成片待检查' : '暂无可检查的成片' }}</span></summary>
    <ShotDirectionEditor v-if="sceneId" :scene-id="sceneId" :row="row" :techniques="techniques || []" :disabled="disabled" :before-run="beforeRun" @report="emit('report', $event)" @refresh="emit('refresh')" />
    <p v-if="row?.storyboard_confirmed">已确认故事板决定本镜构图、机位与切点，使用参考模式可直接生成视频。人物、对白与动作遵循剧本。人物接戏开启且无有效方案时，承接上一镜实际尾帧；跨时空可关闭本镜人物接戏。</p>
    <template v-if="row?.plan">
      <p v-if="row.stale" class="warning">{{ row.storyboard_confirmed ? '文字方案已变化，当前按已确认故事板生成。' : '本镜或连续接点有变，请更新方案。' }} {{ row.stale_reason || '剧情动作、人物绑定、站位或顺序已改变' }}</p>
      <h4>计划 · 尚未代表成片实现</h4>
      <p v-if="row.appearance_locks?.length"><b>外观与服饰：</b>{{ row.appearance_locks.map(item => item.name).join('、') }} 跟随当前所选角色造型图；换装请切换角色形态。成片检查会对照角色设计图检查服饰。</p>
      <p v-if="row.presence_contract"><b>必须出现的人物：</b>{{ row.presence_contract.required_end_names.join('、') }}<br />{{ row.presence_contract.instruction }}</p>
      <p><b>镜头：</b>{{ row.plan.camera_start }} → {{ row.plan.camera_end }}</p>
      <p><b>主运动</b> {{ moveLabels[row.plan.camera_move] || row.plan.camera_move }}</p>
      <p>{{ row.plan.camera_path }}</p><p><b>动机：</b>{{ row.plan.movement_reason }}</p>
      <p v-if="techniqueNames"><b>方案采用技巧</b> {{ techniqueNames }}</p>
      <p><b>接点：</b>{{ row.plan.boundary_action }}</p>
      <p><b>连续段 {{ row.plan.continuity_group }}：</b>{{ row.plan.transition_reason }}</p>
      <div class="states"><section><h4>计划首状态</h4><p v-for="state in row.plan.start_states" :key="state.name">{{ stateText(state) }}</p></section><section><h4>计划尾状态</h4><p v-for="state in row.plan.end_states" :key="state.name">{{ stateText(state) }}</p></section></div>
    </template>
    <p v-else-if="!row?.storyboard_confirmed">可确认本镜故事板后直接生成，也可展开本镜设置独立规划或手动建立方案。</p>
    <p v-if="row?.audit_error" role="alert" class="warning">{{ row.audit_error }}。可在上方重新检查；需要支持图像理解的助手模型。</p>
    <template v-if="row?.audit">
      <h4>实际采样检查 · 置信度 {{ Math.round(row.audit.confidence * 100) }}%</h4>
      <p>{{ row.audit.camera_observation }}</p><p>{{ row.audit.boundary_observation }}</p>
      <div class="states"><section><h4>观察首状态</h4><p v-for="state in row.audit.start_states" :key="state.name">{{ stateText(state) }}</p></section><section><h4>观察尾状态</h4><p v-for="state in row.audit.end_states" :key="state.name">{{ stateText(state) }}</p></section></div>
      <section v-if="row.audit.speech_observations?.length">
        <h4>逐句口型抽查</h4>
        <p v-for="turn in row.audit.speech_observations" :key="turn.turn">
          {{ turn.start }}–{{ turn.end }} 秒 · 剧本发言人 {{ turn.expected }} · 画面开口者 {{ turn.observed || '待确认' }}
          <span v-if="turn.evidence"> · {{ turn.evidence }}</span>
        </p>
        <p>抽帧只检查可见口型。实际音色和逐字发音需回听声轨。</p>
      </section>
      <p v-for="(issue, i) in row.audit.issues" :key="i" class="warning"><b>{{ issue.at_seconds.toFixed(2) }}s · {{ issue.severity === 'error' ? '问题' : '提醒' }}</b> {{ issue.evidence }}<br />建议：{{ issue.suggestion }}</p>
      <p v-for="text in row.audit.uncertain" :key="text" class="warning">待确认：{{ text }}</p>
      <p v-for="(span, i) in row.audit.freeze_candidates" :key="i" class="warning">疑似静帧 {{ span.start.toFixed(2) }}–{{ span.end.toFixed(2) }}s，可能为有意停顿，请回看视频。</p>
      <p v-if="row.audit.scan_error">{{ row.audit.scan_error }}</p>
      <a v-if="row.audit.contact_sheet" :href="mediaUrl(row.audit.contact_sheet)" target="_blank" rel="noopener"><img :src="mediaUrl(row.audit.contact_sheet)" alt="实际采样：上一镜尾帧及本镜首、中、尾画面，点击放大" loading="lazy" /></a>
      <p>采样检查不能证明逐帧流畅；检查失败或无法确认时不会自动重拍。</p>
    </template>
  </details>
</template>
<style scoped>
.direction-shot { border: 1px solid var(--app-border, #e0e4ed); border-radius: 10px; background: var(--app-surface, #fff); padding: 0 12px; font-size: 12px; color: var(--app-text-secondary, #555e70); overflow-wrap: anywhere; }
summary { min-height: 44px; cursor: pointer; align-content: center; line-height: 1.8; } summary span { margin-left: 10px; } summary strong { color: var(--app-text-primary, #283149); }
p { line-height: 1.65; margin: 9px 0; } h4 { font-size: 12px; margin: 14px 0 6px; } .warning { color: #8a440c; } .needs-review { border-color: #d8ac72; }
.states { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; } img { display: block; width: 100%; height: auto; border-radius: 6px; margin: 12px 0; }
@media (max-width: 640px) { .states { grid-template-columns: 1fr; } }
</style>
