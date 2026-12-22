<script setup lang="ts">
import { CircleCheck, CircleX, TriangleAlert } from 'lucide-vue-next'
import type { Component } from 'vue'

import type { GateResult } from '../types'

/**
 * 六道闸门的结果列表：提交补充被拦下时用它，知识库写回的审核台也用它。
 *
 * ✓ ⚠ ✗ 字符换成 lucide 图标，图标只给眼睛看；过没过由读屏文字「通过 / 提醒 / 拦下」
 * 说出来，不只靠颜色。文字一律正文色，只有图标带语义色——它该放在白底上，不再嵌进红底的
 * 出错条里（绿字落在红底上读不清）。
 *
 * 根就是一个没有外边距、没有边框的列表：放进卡片、放进 details、和上下拉开多少，由调用方
 * 在外面包一层自己决定——往根上挂调用方的类，父子两份 scoped 规则会打架。
 */
defineProps<{ gates: GateResult[] }>()

type Tone = 'ok' | 'warn' | 'bad'

function tone(g: GateResult): Tone {
  return g.ok ? 'ok' : g.level === 'warn' ? 'warn' : 'bad'
}

const ICON: Record<Tone, Component> = { ok: CircleCheck, warn: TriangleAlert, bad: CircleX }
const WORD: Record<Tone, string> = { ok: '通过', warn: '提醒', bad: '拦下' }
</script>

<template>
  <ul class="gates">
    <li v-for="g in gates" :key="g.gate" :class="tone(g)">
      <component :is="ICON[tone(g)]" :size="15" class="gicon" aria-hidden="true" />
      <span><span class="sr-only">{{ WORD[tone(g)] }}：</span><strong>{{ g.gate }}</strong> — {{ g.message }}</span>
    </li>
  </ul>
</template>

<style scoped>
.gates {
  display: grid;
  gap: 0.3rem;
  margin: 0;
  padding: 0;
  list-style: none;
  font-size: 0.86rem;
}
.gates li {
  display: flex;
  align-items: flex-start;
  gap: 0.45rem;
  color: var(--fg);
}
.gicon {
  flex: none;
  margin-top: 0.2rem;
}
.ok .gicon {
  color: var(--ok);
}
.warn .gicon {
  color: var(--warn);
}
.bad .gicon {
  color: var(--bad);
}
</style>
