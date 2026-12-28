<script setup lang="ts">
import { computed, onBeforeUnmount, watch, ref } from 'vue'
import { api, mediaUrl, sleep } from '@/api'
import { tr } from '@/i18n'
import { GalleryHorizontalEnd, X } from 'lucide-vue-next'
import AppButton from './AppButton.vue'
import ImageModelSelect from './ImageModelSelect.vue'
import StoryboardSheetHistory from './StoryboardSheetHistory.vue'
import ImageLightbox from './ImageLightbox.vue'
import type { Scene } from '@/types'
const props = withDefaults(defineProps<{ scene: Scene; enabled: boolean; canUse?: boolean; referenceMode?: boolean; beforeGenerate?: () => Promise<void> }>(), {referenceMode: true})
const emit = defineEmits<{ updated: [scene: Scene]; use: []; submitted: [taskId: string] }>()
const historyOpen = ref(false)
const previewOpen = ref(false)
const busy = ref(false)
const submitting = ref(false)
const error = ref('')
const generateButton = ref<InstanceType<typeof AppButton> | null>(null)

function dismissError() {
  error.value = ''
  generateButton.value?.$el.focus()
}

const imageModelId = ref('')
const failed = ref(false)
const failedEditTaskId = ref('')
const unapplied = ref(false)
let controller: AbortController | null = null
const sheet = computed(() => props.scene.metadata?.storyboard_sheet as {image_url?: string; previous_image_url?: string; task_id?: string; status?: string} | undefined)
const image = computed(() => sheet.value?.image_url || sheet.value?.previous_image_url)
async function follow(taskId: string) {
  if (busy.value) return
  const current = new AbortController()
  controller?.abort()
  controller = current
  busy.value = true
  error.value = ''
  unapplied.value = false
  failedEditTaskId.value = ''
  try {
    for (;;) {
      const task = (await api.task(taskId, current.signal)).data
      if (!imageModelId.value && task.request_params?.model_config_id) imageModelId.value = String(task.request_params.model_config_id)
      if ([3, 4, 5].includes(task.status)) {
        if (task.status !== 3) {
          failed.value = true
          if (task.request_params?.operation === 'storyboard_sheet_edit') failedEditTaskId.value = task.id
          const detail = (task.error_message || '').trim()
          const isReviewDeadEnd = task.stage === 'needs_review' || /核对|(?:manual|pending|needs) review/i.test(detail)
          throw new Error(detail && !isReviewDeadEnd ? detail : tr('故事版未完成，可重新生成。'))
        }
        failed.value = false
        if (task.response_data?.saved) {
          const scene = (await api.scene(props.scene.id)).data
          if (!current.signal.aborted) emit('updated', scene)
        } else {
          unapplied.value = true
        }
        break
      }
      await sleep(1500, current.signal)
      if (current.signal.aborted) return
    }
  } catch (caught) {
    if (!current.signal.aborted) { failed.value = true; error.value = (caught as Error).message }
  } finally {
    if (controller === current) busy.value = false
  }
}
async function generate() {
  if (busy.value || submitting.value || !imageModelId.value) return
  const restart = failed.value
  const retryEdit = failedEditTaskId.value
  submitting.value = true
  error.value = ''
  failed.value = false
  try {
    await props.beforeGenerate?.()
    if (restart && retryEdit) {
      await api.retryTask(retryEdit)
      emit('submitted', retryEdit)
      await follow(retryEdit)
      return
    }
    const task = (await (restart
      ? api.generateStoryboardSheet(props.scene.id, Number(imageModelId.value), true)
      : api.generateStoryboardSheet(props.scene.id, Number(imageModelId.value)))).data
    emit('submitted', task.id)
    await follow(task.id)
  } catch (caught) { failed.value = true; error.value = (caught as Error).message }
  finally { submitting.value = false }
}
watch([() => props.scene.id, () => sheet.value?.task_id, () => sheet.value?.status], () => {
  const data = sheet.value
  if (data?.status === 'completed') {
    controller?.abort(); busy.value = false; failed.value = false; unapplied.value = false; failedEditTaskId.value = ''; error.value = ''
  }
  if (data?.task_id && data.status !== 'completed') void follow(data.task_id)
}, {immediate: true})
onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <div class="sheet-actions">
    <ImageModelSelect v-if="enabled" v-model="imageModelId" :label="tr('线稿生图模型')"
      :empty-label="tr('请选择生图模型')" :disabled="busy || submitting || Boolean(failedEditTaskId)" />
    <AppButton v-if="enabled" ref="generateButton" variant="secondary" size="sm" :aria-label="failed ? tr('重置并重试') : image ? tr('重新生成故事版') : tr('生成故事版')" :title="failed ? tr('重置并重试') : image ? tr('重新生成故事版') : tr('生成故事版')" :loading="busy || submitting" :disabled="busy || submitting || !imageModelId" @click="generate">
      <GalleryHorizontalEnd v-if="!busy && !submitting" :size="15" />{{ busy || submitting ? tr('生成中') : failed ? tr('重置并重试') : image ? tr('重新生成故事版') : tr('生成故事版') }}
    </AppButton>
    <AppButton v-if="image && canUse && referenceMode !== false" variant="secondary" size="sm" :disabled="busy || submitting" @click="emit('use')">{{ tr('确认用于本镜视频') }}</AppButton>
    <template v-if="image && (enabled || canUse)">
      <button type="button" class="sheet-preview" :aria-label="tr('放大故事版')" @click="previewOpen = true"><img :src="mediaUrl(image)" :alt="tr('故事版预览')" /></button>
      <span role="status">{{ referenceMode === false ? tr('首尾帧模式不使用故事版参考') : canUse ? tr('待确认 · 本镜未引用') : tr('已确认 · 镜内机位和切镜按故事版') }}</span>
      <ImageLightbox :open="previewOpen" :src="mediaUrl(image)" :alt="tr('故事版预览')" @close="previewOpen = false" />
    </template>
    <span v-if="unapplied" role="status">{{ tr('新版线稿已存入历史') }}</span>
    <AppButton :variant="unapplied ? 'secondary' : 'ghost'" size="sm" aria-haspopup="dialog" @click="historyOpen = true">{{ tr('线稿历史与对比') }}</AppButton>
    <StoryboardSheetHistory :open="historyOpen" :scene="scene" @close="historyOpen = false" @updated="emit('updated', $event)" />
    <div v-if="error && enabled" class="sheet-error">
      <span role="alert">{{ error }}</span>
      <AppButton variant="ghost" size="xs" icon-only :aria-label="tr('关闭通知')" @click.stop="dismissError">
        <X :size="15" aria-hidden="true" />
      </AppButton>
    </div>
  </div>
</template>

<style scoped>
.sheet-actions { display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 6px; min-width: 0; max-width: 100%; }
.sheet-error {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 6px;
  box-sizing: border-box;
  flex: 1 0 100%;
  max-width: 100%;
  padding: 4px 5px 4px 10px;
  border-radius: 8px;
  font-size: 11px;
  line-height: 1.5;
  color: var(--app-danger, var(--creation-danger, #dc2626));
  background: color-mix(in srgb, var(--app-danger, var(--creation-danger, #dc2626)) 8%, var(--app-surface));
  border: 1px solid color-mix(in srgb, var(--app-danger, var(--creation-danger, #dc2626)) 24%, var(--app-border));
  overflow-wrap: anywhere;
  word-break: break-word;
}
.sheet-error > span { min-width: 0; padding-block: 5px; }
.sheet-error .app-button { color: inherit; }
@media (pointer: coarse) {
  .sheet-error .app-button { min-width: 44px; min-height: 44px; }
}
.sheet-preview { padding:0; border:0; background:transparent; cursor:zoom-in; }
.sheet-preview img { display:block; width:72px; height:64px; object-fit:contain; }
.sheet-actions [role="status"] { font-size:12px; }
</style>
