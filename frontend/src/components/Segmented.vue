<script setup lang="ts">
import { stepTab, tabId } from '../lib/tablist'

/**
 * 分段控件：几个互斥视图之间切换，比如文档页右栏的反链 / 出链 / 同侪。
 *
 * 语义上是一组页签（tablist）：选中项在 Tab 序列里，其余靠左右方向键与 Home / End 到达
 * （lib/tablist.ts 的 stepTab）——这是读屏器与键盘用户对页签的预期。被控制的内容由调用方自己画：
 * 传了 `panel`（面板的 id），每一页签就带 `id = tabId(panel, 值)` 与 `aria-controls`，调用方在面板上写
 * `role="tabpanel"` 与 `:aria-labelledby="tabId(panel, 当前值)"`；不传就不配对。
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
  <div class="seg" role="tablist" :aria-label="label" @keydown="onKeydown">
    <button
      v-for="o in options"
      :id="panel ? tabId(panel, o.value) : undefined"
      :key="o.value"
      type="button"
      role="tab"
      class="segbtn"
      :aria-selected="o.value === modelValue"
      :aria-controls="panel"
      :tabindex="o.value === modelValue ? 0 : -1"
      @click="emit('update:modelValue', o.value)"
    >{{ o.label }}<span v-if="o.count !== undefined" class="n">{{ o.count }}</span></button>
  </div>
</template>

<style scoped>
.seg {
  display: inline-flex;
  gap: 2px;
  padding: 3px;
  border-radius: 12px;
  background: var(--bg-sunken);
}
.segbtn {
  height: 28px;
  padding: 0 0.8rem;
  border: 0;
  border-radius: 9px;
  background: transparent;
  color: var(--fg-mid);
  font-size: 0.8rem;
  font-weight: 500;
}
.segbtn:not([aria-selected='true']):hover {
  background: transparent;
  color: var(--fg);
}
/* 选中项浮成一格，字用强调色。 */
.segbtn[aria-selected='true'] {
  background: var(--seg-on);
  color: var(--accent);
}
.n {
  margin-left: 0.3rem;
  color: var(--fg-dim);
  font-size: 0.75rem;
  font-variant-numeric: tabular-nums;
}

/* 手机：28px 高手指点不准，拉到 32。 */
@media (max-width: 900px) {
  .segbtn {
    height: 32px;
  }
}
</style>
