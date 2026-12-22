<script setup lang="ts">
import { computed } from 'vue'

import { zoneLabel, zoneLink } from '../../lib/layout'
import { zoneIcon } from '../../lib/zoneIcon'
import { useNav } from '../../stores/nav'

/**
 * 首页的分区入口：一格一个分区，图标 + 名字 + 篇数，下面一行带几篇的标题，
 * 不用点进去就知道里面大概是什么。标题取自目录树已经拉好的那份清单，不另发请求。
 * 放在根目录的几篇（README 之类）不单独占一格；整个库都平铺在根目录时例外，那是唯一的入口。
 */
const props = defineProps<{ zones: { zone: string; count: number }[] }>()

const nav = useNav()

const tiles = computed(() =>
  (props.zones.length > 1 ? props.zones.filter((z) => z.zone !== '.') : props.zones).map((z) => ({
    ...z,
    label: zoneLabel(z.zone),
    icon: zoneIcon(z.zone),
    peek: nav.docs
      .filter((d) => d.zone === z.zone)
      .slice(0, 3)
      .map((d) => d.title)
      .join('、'),
  })),
)
</script>

<template>
  <nav class="zones" aria-label="分区">
    <RouterLink v-for="z in tiles" :key="z.zone" class="zone" :to="zoneLink(z.zone)">
      <component :is="z.icon" :size="21" :stroke-width="1.6" class="ic" aria-hidden="true" />
      <span class="words">
        <span class="name">{{ z.label }}</span>
        <span v-if="z.peek" class="peek">{{ z.peek }}</span>
      </span>
      <span class="n num">{{ z.count }}</span>
    </RouterLink>
  </nav>
</template>

<style scoped>
.zones {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.zone {
  display: flex;
  align-items: center;
  gap: 14px;
  min-width: 0;
  padding: 17px 18px;
  border-radius: var(--r-lg);
  background: var(--bg-soft);
  color: var(--fg);
  transition: background 0.14s ease;
}
.zone:hover {
  background: var(--accent-soft);
  color: var(--accent);
  text-decoration: none;
}
.ic {
  flex: none;
  color: var(--pop);
}
.words {
  flex: 1;
  min-width: 0;
}
.name,
.peek {
  display: block;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.name {
  font-weight: 500;
  line-height: 1.5;
}
.peek {
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.zone:hover .peek,
.zone:hover .n {
  color: var(--fg-mid);
}
.n {
  flex: none;
  color: var(--fg-dim);
  font-size: 0.9063rem;
}

@media (max-width: 1080px) {
  .zones {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
@media (max-width: 620px) {
  .zones {
    grid-template-columns: minmax(0, 1fr);
    gap: 10px;
  }
  .zone {
    padding: 14px 16px;
  }
}
</style>
