<script setup lang="ts">
import { Monitor, Moon, Sun } from 'lucide-vue-next'
import { computed } from 'vue'

import { stepTab } from '../lib/tablist'
import type { ThemeChoice } from '../lib/theme'
import { useTheme } from '../stores/theme'

/**
 * 外观开关：跟随系统 / 浅色 / 深色，放在「我的」里（手机在导航抽屉底部）。
 * 三颗图标的单选组（radiogroup：选中项在 Tab 序列里，方向键换一档、立刻生效）。
 */
const theme = useTheme()

const OPTIONS: { value: ThemeChoice; label: string; icon: typeof Monitor }[] = [
  { value: 'system', label: '跟随系统', icon: Monitor },
  { value: 'light', label: '浅色', icon: Sun },
  { value: 'dark', label: '深色', icon: Moon },
]

const at = computed(() => OPTIONS.findIndex((o) => o.value === theme.choice))
/** 单选组的方向键：上下左右都走一格（WAI-ARIA radio group），Home / End 到头尾。 */
function onKeydown(event: KeyboardEvent) {
  const key = event.key === 'ArrowUp' ? 'ArrowLeft' : event.key === 'ArrowDown' ? 'ArrowRight' : event.key
  const to = stepTab(OPTIONS.length, at.value, key)
  if (to === null) return
  event.preventDefault()
  theme.set(OPTIONS[to].value)
  const radios = (event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="radio"]')
  radios[to]?.focus()
}
</script>

<template>
  <div class="themeseg" role="radiogroup" aria-label="外观" @keydown="onKeydown">
    <button
      v-for="o in OPTIONS"
      :key="o.value"
      type="button"
      role="radio"
      class="themebtn"
      :aria-checked="o.value === theme.choice"
      :aria-label="o.label"
      :title="o.label"
      :tabindex="o.value === theme.choice ? 0 : -1"
      @click="theme.set(o.value)"
    >
      <component :is="o.icon" :size="14" aria-hidden="true" />
    </button>
  </div>
</template>

<style scoped>
/* 和 Segmented 一个样子（底色凹进去、选中项浮起来），只是语义是单选组、内容是图标。 */
.themeseg {
  display: inline-flex;
  gap: 2px;
  padding: 3px;
  border-radius: var(--pill);
  background: var(--bg-sunken);
}
.themebtn {
  width: 32px;
  height: 26px;
  padding: 0;
  border: 0;
  border-radius: var(--pill);
  background: transparent;
  color: var(--fg-dim);
}
.themebtn:not([aria-checked='true']):hover {
  background: transparent;
  color: var(--fg);
}
.themebtn[aria-checked='true'] {
  background: var(--seg-on);
  color: var(--accent);
}

/* 手机（导航抽屉里）：手指要点得准，拉到 32 高。 */
@media (max-width: 900px) {
  .themebtn {
    width: 40px;
    height: 32px;
  }
}
</style>
