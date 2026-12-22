<script setup lang="ts">
import { stepTab, tabId } from '../lib/tablist'

/**
 * 下划线页签（访问管理用）：选中项 2px 蓝色下边线、字用强调色，计数用 chip。
 *
 * 语义与 Segmented 一样是一组 tablist：选中项在 Tab 序列里，其余靠左右方向键到达
 * （lib/tablist.ts）。与 Segmented 同一套配对：传了 `panel`，每一页签带 `id = tabId(panel, 值)` 与
 * `aria-controls`，面板由调用方画。样子不同，不做成 Segmented 的变体（A-9）。
 */
const props = defineProps<{
  options: { value: string; label: string; count?: number }[]
  modelValue: string
  /** 整组的 aria-label */
  label: string
  /** 被控制的那块面板的 id；不传就不配对 */
  panel?: string
}>()

const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

function onKeydown(event: KeyboardEvent) {
  const at = props.options.findIndex((o) => o.value === props.modelValue)
  const next = stepTab(props.options.length, at, event.key)
  if (next === null) return
  event.preventDefault()
  emit('update:modelValue', props.options[next].value)
  const tabs = (event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="tab"]')
  tabs[next]?.focus()
}
</script>

<template>
  <div class="utabs" role="tablist" :aria-label="label" @keydown="onKeydown">
    <button
      v-for="o in options"
      :id="panel ? tabId(panel, o.value) : undefined"
      :key="o.value"
      type="button"
      role="tab"
      class="utab"
      :aria-selected="o.value === modelValue"
      :aria-controls="panel"
      :tabindex="o.value === modelValue ? 0 : -1"
      @click="emit('update:modelValue', o.value)"
    >
      {{ o.label }}<span v-if="o.count !== undefined" class="n num">{{ o.count }}</span>
    </button>
  </div>
</template>

<style scoped>
.utabs {
  display: flex;
  gap: 1.4rem;
  margin: 0 0 1.4rem;
  border-bottom: 1px solid var(--line);
}
/* 下边线压在容器的分隔线上（margin-bottom: -1px），选中与否高度不变。 */
.utab {
  gap: 0.45rem;
  height: 40px;
  margin-bottom: -1px;
  padding: 0;
  border: 0;
  border-bottom: 2px solid transparent;
  border-radius: 0;
  background: none;
  color: var(--fg-dim);
  font-size: 0.9rem;
  font-weight: 500;
}
.utab:hover:not(:disabled) {
  background: none;
  color: var(--fg);
}
.utab[aria-selected='true'] {
  border-bottom-color: var(--accent);
  color: var(--accent);
  font-weight: 500;
}
.n {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 0.45rem;
  border-radius: var(--r);
  background: var(--bg-sunken);
  color: var(--fg-mid);
  font-size: 0.72rem;
  font-weight: 500;
}
</style>
