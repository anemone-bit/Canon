<script setup lang="ts">
import { computed } from 'vue'

import { evidenceInUse } from '../lib/layout'
import { badgeFor } from '../lib/provenance'
import type { Provenance } from '../types'

/**
 * evidence 徽章。
 *
 * 完整形态（默认）：彩色胶囊。文档页与检索结果用它——那两处是「决定要不要引用」的地方。
 * 紧凑形态（`compact`）：色点 + 档名，给目录表这类一屏几十行的地方：「未写
 * 依据」的灰胶囊连排 30 次，信息量为零、噪音很大。三档照样颜色、文字都不同；提示挂在
 * title 上，读屏器另读一份隐藏文字——收紧的是样子，不是提示。
 */
const props = defineProps<{ provenance: Pick<Provenance, 'evidence' | 'verified'>; showHint?: boolean; compact?: boolean }>()
const badge = computed(() => badgeFor(props.provenance))
/** 整个库都不写依据：「未写依据」挂满一屏没有意义，不画。 */
const shown = computed(() => badge.value.level !== 'unknown' || evidenceInUse())
</script>

<template>
  <template v-if="!shown" />
  <span v-else-if="compact" class="evd" :class="`evd-${badge.level}`" :title="badge.hint">
    <span class="dot" aria-hidden="true" />{{ badge.label }}<span class="sr-only">（{{ badge.hint }}）</span>
  </span>
  <template v-else>
    <span class="badge" :class="`badge-${badge.level}`" :title="badge.hint">{{ badge.label }}</span>
    <span v-if="showHint" class="hint hintline">{{ badge.hint }}</span>
  </template>
</template>

<style scoped>
.hintline {
  margin-left: 0.45rem;
}

.evd {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
  white-space: nowrap;
  /* 撑起定位上下文：里面 .sr-only 是 position:absolute，没有它就会一路找到更外层的
     定位祖先，把隐藏的读屏文字甩到视口外、撑出目录表所在页面的横向滚动。 */
  position: relative;
}
.dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: color-mix(in srgb, var(--fg-dim) 55%, transparent);
}
.evd-ok .dot {
  background: var(--ok);
}
.evd-warn .dot {
  background: var(--warn);
}
</style>
