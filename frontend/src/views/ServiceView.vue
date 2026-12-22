<script setup lang="ts">
import { Inbox, Waypoints } from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import DocBody from '../components/DocBody.vue'
import EmptyState from '../components/EmptyState.vue'
import ZoneTile from '../components/ZoneTile.vue'
import { api } from '../api'
import { demoteLeadingH1 } from '../lib/outline'
import { useAsync } from '../lib/useAsync'
import { zoneLabel } from '../lib/layout'
import type { ServiceDetail } from '../types'

/**
 * 服务页：与目录页同一套——标题区 + 档案正文 + 按 zone 分组的文档列表。
 *
 * 列表里不画依据：`docs_by_zone` 每项只有 basename / path / title，不带 provenance；
 * 本轮唯一的后端改动是检索的 terms，不为这一列再改接口。
 */
const route = useRoute()
const name = computed(() => String(route.params.name ?? ''))
const { data, loading, error, reload } = useAsync<ServiceDetail>(() => api.service(name.value), {
  watch: name,
})

const zones = computed(() => Object.entries(data.value?.docs_by_zone ?? {}))
/** 档案正文开头的 h1 降成 h2：页面的 h1 是页头的服务名。 */
const profileHtml = computed(() => demoteLeadingH1(data.value?.profile_html ?? ''))
</script>

<template>
  <AsyncBlock :loading="loading" :error="error" @retry="reload">
    <div v-if="data" class="servicepage">
      <header class="svchead">
        <div class="svctitle">
          <p class="kicker">服务</p>
          <h1>{{ data.name }}</h1>
          <ul class="meta">
            <li v-if="data.domain"><span class="tagchip mono">domain {{ data.domain }}</span></li>
            <li>
              <span v-if="data.external" class="badge badge-warn">没有服务档案</span>
              <span v-else class="badge badge-ok">有事实档案</span>
            </li>
            <li>
              <RouterLink class="button small" :to="{ name: 'graph', query: { scope: 'service', key: data.name } }">
                <Waypoints :size="14" aria-hidden="true" />服务视角关系图
              </RouterLink>
            </li>
          </ul>
        </div>
      </header>

      <section v-if="data.profile_html" class="profile">
        <DocBody :html="profileHtml" />
      </section>

      <section v-for="[zone, docs] in zones" :key="zone" class="group">
        <h2><ZoneTile :zone="zone" :size="20" />{{ zoneLabel(zone) }} <span class="count">{{ docs.length }}</span></h2>
        <ul class="doclist">
          <li v-for="d in docs" :key="d.basename">
            <RouterLink :to="`/doc/${d.basename}`">{{ d.title }}</RouterLink>
            <span class="path mono">{{ d.path }}</span>
          </li>
        </ul>
      </section>

      <EmptyState v-if="!zones.length" :icon="Inbox" title="该服务下没有你可见的文档。" />
    </div>
  </AsyncBlock>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中。 */
.servicepage {
  max-width: 1100px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，版心跟着放宽，两侧不至于空出一大片。 */
@media (min-width: 2200px) {
  .servicepage {
    max-width: 1380px;
  }
}

.svchead {
  display: flex;
  align-items: flex-start;
  gap: 1rem;
  margin-bottom: 1.6rem;
}
.svctitle {
  min-width: 0;
}
.kicker {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
  font-weight: 500;
}
.svchead h1 {
  margin: 0 0 0.55rem;
  font-size: 28px;
  overflow-wrap: anywhere;
}
.meta {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}

/* 档案是一篇嵌进来的文档：垫一块浅色底，和下面的文档列表分开。 */
.profile {
  margin-bottom: 2rem;
  padding: 1.35rem 1.6rem;
  border-radius: var(--r-lg);
  background: var(--bg-soft);
}

.group h2 {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 1.8rem 0 0.5rem;
  font-size: 1rem;
}
.doclist {
  list-style: none;
  margin: 0;
  padding: 0;
  border-top: 1px solid var(--line-soft);
}
.doclist li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.25rem 0.6rem;
  min-height: 44px;
  padding: 0.5rem 0.25rem;
  border-bottom: 1px solid var(--line-soft);
}
.doclist a {
  min-width: 0;
  font-weight: 500;
  overflow-wrap: anywhere;
}
/* 路径常常很长：允许在任意处断行，手机上不撑出横向滚动。 */
.path {
  min-width: 0;
  color: var(--fg-dim);
  font-size: 0.75rem;
  overflow-wrap: anywhere;
}
@media (max-width: 640px) {
  .profile {
    padding: 1rem;
  }
}
</style>
