<script setup lang="ts">
import { ArrowLeftRight, CircleCheck } from 'lucide-vue-next'

import EmptyState from '../EmptyState.vue'
import type { SynonymOverview } from '../../types'

/**
 * 库健康页的「同义词表」页签：一句概况与词表文档的链接，下面是写错跳过的问题清单。
 * 数据是 /api/health/all 的 `synonyms` 键——词表在根级，看得见根目录的人才有，HealthView 有它才挂这一栏。
 * `empty` 是没有问题时的空状态标题，跟卡片同一句（lib/health.ts）。
 */
defineProps<{ overview: SynonymOverview; empty: string }>()

type Issue = SynonymOverview['issues'][number]

/** 问题出在哪：整篇解析失败的那一条表、行都是 0，说「整篇」，不说「第 0 张表第 0 行」。 */
function where(issue: Issue): string {
  return issue.table === 0 ? '整篇' : `第 ${issue.table} 张表第 ${issue.row} 行`
}
</script>

<template>
  <section class="synpanel">
    <p v-if="overview.exists" class="lede">
      搜其中任何一个叫法，同组的其它叫法一起搜。词表
      <RouterLink :to="`/doc/${overview.basename}`"><code>{{ overview.path }}</code></RouterLink>：共
      {{ overview.groups }} 组、{{ overview.terms }} 个词。
    </p>
    <EmptyState
      v-else
      class="emptycard"
      :icon="ArrowLeftRight"
      title="还没有同义词表"
      :text="`词表放在知识库根级的 ${overview.path}；没有它时搜索只按字面。`"
    />

    <div v-if="overview.issues.length" class="tablewrap">
      <table class="table">
        <thead>
          <tr><th>位置</th><th>词</th><th>问题</th></tr>
        </thead>
        <tbody>
          <tr v-for="(issue, n) in overview.issues" :key="n">
            <td class="nowrap">{{ where(issue) }}</td>
            <td>{{ issue.term || '—' }}</td>
            <td>{{ issue.problem }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <EmptyState v-else-if="overview.exists" class="emptycard" :icon="CircleCheck" tone="ok" :title="empty" />
  </section>
</template>
