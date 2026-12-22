<script setup lang="ts">
import { computed } from 'vue'

import { shortDate } from '../../lib/home'
import { zoneLabel } from '../../lib/layout'
import type { DocSummary } from '../../types'

/**
 * 首页「最近更新」：标题、在哪个分区、哪天改的，一行一篇。
 * 后端给 15 条，这里画 8 条；手机上再藏掉后面 2 条，不为它另发请求。
 */
const props = defineProps<{ docs: DocSummary[] }>()

const SHOWN = 8
const rows = computed(() =>
  props.docs.slice(0, SHOWN).map((d) => ({ ...d, day: d.changed ?? d.provenance.updated })),
)
</script>

<template>
  <section>
    <h2>最近更新</h2>
    <p v-if="!rows.length" class="empty none">还没有你可见的文档。</p>
    <ul v-else class="rows">
      <li v-for="d in rows" :key="d.basename">
        <RouterLink class="row" :to="`/doc/${d.basename}`" :title="d.title">
          <span class="title">{{ d.title }}</span>
          <span class="zone">{{ zoneLabel(d.zone) }}</span>
          <time class="date num" :datetime="d.day ?? undefined" :title="d.day ?? undefined">{{ shortDate(d.day) }}</time>
        </RouterLink>
      </li>
    </ul>
  </section>
</template>

<style scoped>
h2 {
  margin: 0 0 0.45rem;
  font-size: 0.9688rem;
}
.none {
  margin: 0;
  font-size: 0.9rem;
}
.rows {
  list-style: none;
  margin: 0;
  padding: 0;
}
.row {
  display: flex;
  align-items: baseline;
  gap: 14px;
  padding: 8px 0;
  color: var(--fg);
}
.row:hover {
  color: var(--accent);
  text-decoration: none;
}
.title {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.zone,
.date {
  flex: none;
  color: var(--fg-dim);
  font-size: 0.8438rem;
}
.date {
  margin-left: auto;
}

@media (max-width: 900px) {
  .rows li:nth-child(n + 7) {
    display: none;
  }
  .row {
    padding: 10px 0;
  }
}
</style>
