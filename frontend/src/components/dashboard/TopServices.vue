<script setup lang="ts">
import { computed } from 'vue'

import type { NamedCount } from '../../types'

/** 首页右边「常提到的服务」：文档里点名最多的几个，点了去服务页。库里没有服务就不画。 */
const props = defineProps<{ services: NamedCount[] }>()

const rows = computed(() => props.services.slice(0, 5))
</script>

<template>
  <section v-if="rows.length">
    <h2>常提到的服务</h2>
    <RouterLink v-for="s in rows" :key="s.name" class="svc" :to="{ name: 'service', params: { name: s.name } }">
      <span class="name">{{ s.name }}</span>
      <span class="n num" :title="`${s.count} 篇文档提到`">{{ s.count }}</span>
    </RouterLink>
  </section>
</template>

<style scoped>
h2 {
  margin: 0 0 0.45rem;
  font-size: 0.9688rem;
}
.svc {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 1rem;
  padding: 8px 0;
  color: var(--fg-mid);
}
.svc:hover {
  color: var(--accent);
  text-decoration: none;
}
.name {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.n {
  color: var(--fg-dim);
  font-size: 0.8438rem;
}
</style>
