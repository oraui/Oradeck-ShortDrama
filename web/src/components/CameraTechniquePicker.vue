<script setup lang="ts">
import { computed, ref } from 'vue'
import type { CameraTechnique } from '@/shared/cinematography'

const props = defineProps<{ items: CameraTechnique[]; selected: string[]; disabled?: boolean }>()
const emit = defineEmits<{ 'update:selected': [value: string[]] }>()
const search = ref('')
const filtered = computed(() => {
  const query = search.value.trim().toLowerCase()
  return props.items.filter(item => `${item.name} ${item.english} ${item.intent} ${item.category}`.toLowerCase().includes(query))
})
function toggle(id: string, checked: boolean) {
  emit('update:selected', checked ? [...props.selected, id] : props.selected.filter(value => value !== id))
}
</script>

<template>
  <div class="technique-picker">
    <label class="search">查找镜头技巧<input v-model="search" type="search" placeholder="名称、用途或英文关键词" /></label>
    <p class="selection" role="status">{{ selected.length ? `已选 ${selected.length} 种` : '按剧情自动选择' }}</p>
    <fieldset :disabled="disabled">
      <legend class="sr-only">镜头技巧选择与知识</legend>
      <article v-for="item in filtered" :key="item.id" :class="{selected: selected.includes(item.id)}">
        <label class="choice"><input type="checkbox" :checked="selected.includes(item.id)" @change="toggle(item.id, ($event.target as HTMLInputElement).checked)" /><strong>{{ item.name }}</strong><small>{{ item.category }}</small></label>
        <p>{{ item.intent }}</p>
        <details><summary>执行方式与接戏要点</summary><p>{{ item.execution }}</p><p>{{ item.continuity }}</p><small>{{ item.english }}</small></details>
      </article>
    </fieldset>
    <p v-if="!filtered.length">没有匹配的镜头技巧。</p>
  </div>
</template>

<style scoped>
.technique-picker { margin: 12px 0; }
.search { display: grid; gap: 6px; max-width: 440px; }
input[type=search] { width: 100%; min-height: 40px; padding: 8px 10px; border: 1px solid var(--app-border); border-radius: 7px; background: var(--app-surface); color: var(--app-text-primary); }
fieldset { display: grid; grid-template-columns: repeat(2,minmax(0,1fr)); gap: 10px; padding: 0; border: 0; margin: 8px 0; }
article { border: 1px solid var(--app-border); border-radius: 8px; padding: 4px 12px 10px; }
article.selected { border-color: var(--app-accent); }
.choice { display: flex; align-items: center; gap: 8px; min-height: 44px; cursor: pointer; }
.choice input { width: 16px; height: 16px; accent-color: var(--app-accent); }
strong { color: var(--app-text-primary); font-weight: 600; }
small { font-size: 12px; color: var(--app-text-muted); }
.choice small { margin-left: auto; }
p { font-size: 12px; line-height: 1.7; margin: 4px 0 8px; }
summary { cursor: pointer; min-height: 36px; align-content: center; }
input:focus-visible, summary:focus-visible { outline: 2px solid var(--app-accent); outline-offset: 3px; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0,0,0,0); }
@media(max-width:640px) { fieldset { grid-template-columns: 1fr; } }
</style>
