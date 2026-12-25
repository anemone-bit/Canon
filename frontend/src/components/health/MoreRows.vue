<script setup lang="ts">
import { nextTick, ref } from 'vue'

import { fmtCount } from '../../lib/home'

/**
 * 长表格下面的「显示更多」：紧跟在表格后面放，`rest` 是还没画的条数（lib/longList.ts）。
 * 点过之后按钮被推到一百行以后、甚至没了，所以焦点交给新加的第一行，键盘接着往下走。
 */
defineProps<{ rest: number }>()
const emit = defineEmits<{ more: [] }>()

const root = ref<HTMLElement | null>(null)

async function onClick() {
  const table = root.value?.previousElementSibling
  const drawn = table?.querySelectorAll('tbody tr').length ?? 0
  emit('more')
  await nextTick()
  const row = table?.querySelectorAll<HTMLElement>('tbody tr')[drawn]
  if (!row) return
  const link = row.querySelector<HTMLElement>('a')
  if (!link) row.tabIndex = -1
  ;(link ?? row).focus({ preventScroll: true })
}
</script>

<template>
  <div ref="root" class="morerows">
    <button type="button" @click="onClick">显示更多（还有 {{ fmtCount(rest) }} 条）</button>
  </div>
</template>

<style scoped>
.morerows {
  display: flex;
  justify-content: center;
  margin-top: 0.8rem;
}
</style>
