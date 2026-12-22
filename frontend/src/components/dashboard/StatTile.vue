<script setup lang="ts">
import type { Component } from 'vue'

import ZoneTile from '../ZoneTile.vue'
import { fmtCount } from '../../lib/home'

/** 统计条里的一格：图标 + 数字 + 名称。 */
defineProps<{ label: string; value: number; icon: Component }>()
</script>

<template>
  <div class="stat">
    <span class="top"><ZoneTile :icon="icon" :size="30" /></span>
    <span class="num">{{ fmtCount(value) }}</span>
    <span class="label">{{ label }}</span>
  </div>
</template>

<style scoped>
.stat {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 1.1rem 1.25rem;
  border-radius: var(--r-lg);
  background: var(--bg-soft);
}
.top {
  display: flex;
  margin-bottom: 0.85rem;
}
.num {
  font-size: 26px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}
.label {
  margin-top: 0.25rem;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}

@media (max-width: 900px) {
  .stat {
    padding: 0.8rem 0.95rem;
  }
  .top {
    margin-bottom: 0.5rem;
  }
  .num {
    font-size: 20px;
  }
}
</style>
