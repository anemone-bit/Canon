<script setup lang="ts">
import { computed } from 'vue'

import AsyncBlock from '../components/AsyncBlock.vue'
import BoardSearch from '../components/dashboard/BoardSearch.vue'
import HomeGreeting from '../components/dashboard/HomeGreeting.vue'
import IssueAlerts from '../components/dashboard/IssueAlerts.vue'
import RecentDocs from '../components/dashboard/RecentDocs.vue'
import TopServices from '../components/dashboard/TopServices.vue'
import ZoneGrid from '../components/dashboard/ZoneGrid.vue'
import { api } from '../api'
import { useAsync } from '../lib/useAsync'
import type { HomePayload } from '../types'

/** 首页：居中一列。问候与搜索 → 分区入口 → 最近更新 | 需要处理、常提到的服务。 */
const { data, loading, error, reload } = useAsync<HomePayload>(() => api.home())

/** 常用标签就是标签分布里的前几名；「其他」是聚合桶，不是一个标签。 */
const topTags = computed(() =>
  (data.value?.tag_dist.tags ?? []).map((t) => t.name).filter((name) => name !== '其他'),
)
</script>

<template>
  <AsyncBlock :loading="loading" :error="error" width="860px" @retry="reload">
    <div v-if="data" class="home">
      <HomeGreeting
        :docs="data.overview.docs"
        :services="data.overview.services"
        :age-minutes="data.index.age_minutes"
      />
      <BoardSearch class="find" :tags="topTags" />
      <ZoneGrid class="zones" :zones="data.zones" />
      <div class="two">
        <RecentDocs :docs="data.recent" />
        <div class="aside">
          <IssueAlerts
            :broken="data.broken_count"
            :orphan="data.orphan_count"
            :frontmatter="data.frontmatter_count"
            :stale="data.stale_count"
            :stale-days="data.stale_days"
          />
          <TopServices :services="data.entities.service" />
        </div>
      </div>
    </div>
  </AsyncBlock>
</template>

<style scoped>
.home {
  max-width: 860px;
  margin: 0 auto;
  padding-top: clamp(1.5rem, 7vh, 4.5rem);
}
.find {
  margin-top: 1.75rem;
}
.zones {
  margin-top: 3.25rem;
}
.two {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 230px;
  gap: 2.25rem 4rem;
  margin-top: 2.9rem;
  padding: 0 4px;
}
.aside {
  display: flex;
  flex-direction: column;
  gap: 1.9rem;
}

/* 超宽屏：整列放宽一点，不然两边空得太多。 */
@media (min-width: 2200px) {
  .home {
    max-width: 1040px;
  }
}
@media (max-width: 900px) {
  .home {
    padding-top: 1rem;
  }
  .zones {
    margin-top: 2.2rem;
  }
  .two {
    grid-template-columns: minmax(0, 1fr);
    margin-top: 2.2rem;
  }
}
</style>
