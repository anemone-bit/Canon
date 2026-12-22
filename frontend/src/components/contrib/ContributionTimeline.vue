<script setup lang="ts">
/**
 * 一条贡献的时间线：提交、预处理完成 / 失败、审核、认领、释放、修复、重新打开、
 * 撤回，按发生顺序一条一行。事件名与经手人的中文由 lib/contributions 给，认不出的原样显示；事件上附的那句话
 * （审核备注、驳回理由）写在下面。
 */
import { actorLabel, eventLabel, eventNote, when } from '../../lib/contributions'
import type { ContributionEvent } from '../../types'

defineProps<{ events: ContributionEvent[] }>()
</script>

<template>
  <ol class="timeline" aria-label="时间线">
    <li v-for="e in events" :key="e.id">
      <span class="dot" aria-hidden="true" />
      <div class="row">
        <span class="what"><strong>{{ eventLabel(e.action) }}</strong> · {{ actorLabel(e.actor) }}</span>
        <time class="num" :datetime="e.ts">{{ when(e.ts) }}</time>
      </div>
      <p v-if="eventNote(e)" class="note">{{ eventNote(e) }}</p>
    </li>
  </ol>
</template>

<style scoped>
.timeline {
  margin: 0;
  padding: 0;
  list-style: none;
}
.timeline li {
  position: relative;
  padding: 0 0 0.8rem 1.1rem;
  border-left: 1px solid var(--line);
  margin-left: 0.3rem;
}
.timeline li:last-child {
  padding-bottom: 0;
  border-left-color: transparent;
}
.dot {
  position: absolute;
  top: 0.45rem;
  left: -4px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--fg-dim);
}
.row {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.2rem 0.6rem;
  font-size: 0.86rem;
}
.what {
  min-width: 0;
  overflow-wrap: anywhere;
}
time {
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.note {
  margin: 0.2rem 0 0;
  color: var(--fg-mid);
  font-size: 0.84rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
