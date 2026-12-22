<script setup lang="ts">
import { computed } from 'vue'
import type { Component } from 'vue'

import { zoneIcon } from '../lib/zoneIcon'

/**
 * 页面标题前、列表里的小图标：浅蓝底 + 一个线性图标，说明这是哪一类内容。
 *
 * 纯装饰：旁边总有文字写着目录名，所以整颗 aria-hidden，不给读屏器念两遍。
 * 不是分区的东西（统计卡的图标）直接传 `icon`。
 */
const props = withDefaults(
  defineProps<{ zone?: string | null; size?: 16 | 20 | 30; icon?: Component | null }>(),
  { zone: null, size: 20, icon: null },
)

const ICON_SIZE = { 16: 15, 20: 17, 30: 17 } as const

const shown = computed(() => props.icon ?? zoneIcon(props.zone))
const iconSize = computed(() => ICON_SIZE[props.size])
</script>

<template>
  <span class="tile" :class="`s${size}`" aria-hidden="true">
    <component :is="shown" :size="iconSize" :stroke-width="1.6" />
  </span>
</template>

<style scoped>
/* 小号的只留图标，不垫底：一行里已经够挤了。 */
.tile {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: var(--s);
  height: var(--s);
  color: var(--pop);
}
.s16 { --s: 16px; }
.s20 { --s: 20px; }
.s30 { --s: 30px; }
.s30 {
  border-radius: var(--r-tile);
  background: var(--accent-soft);
  color: var(--accent);
}
</style>
