<script setup lang="ts">
/**
 * 我的贡献：我在文档页反馈的问题、我发起的删除 / 移动提案，一张列表；
 * 选中的那条在右栏（子路由 /contributions/:id、/contributions/p/:id）。
 *
 * 有更新还没看的条目带圆点；打开详情即视为已读——后端在详情接口里标，右栏子页面载入后发 seen，
 * 这里先把圆点去掉（不为一个圆点重拉整张列表），子页面另外重取会话让侧栏角标跟着变。
 * 撤回、重新打开之后（changed）整张列表重拉：状态 chip 要跟着换。
 */
import { ArrowLeft, Inbox } from 'lucide-vue-next'
import { computed, provide, reactive } from 'vue'
import { useRoute } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import EmptyState from '../components/EmptyState.vue'
import { LIST_CHANGED } from '../components/contrib/listChanged'
import { api } from '../api'
import { type QueueRow, queueRows, when } from '../lib/contributions'
import { useAsync } from '../lib/useAsync'

const route = useRoute()

const { data, loading, error, reload } = useAsync<QueueRow[]>(async () => {
  const [mine, mineProposals] = await Promise.all([api.contributions('mine'), api.proposals('mine')])
  return queueRows(mine.items, mineProposals.proposals)
})
const rows = computed(() => data.value ?? [])
provide(LIST_CHANGED, () => void reload())

/** 本页看过的条目（c<id>）：圆点当场去掉。 */
const seen = reactive(new Set<string>())

const hasDetail = computed(() => route.name !== 'contributions')
const currentKey = computed(() => {
  if (route.name === 'contribution') return `c${String(route.params.id)}`
  if (route.name === 'my-proposal') return `p${String(route.params.id)}`
  return null
})

function rowTo(r: QueueRow): string {
  return r.kind === 'proposal' ? `/contributions/p/${r.id}` : `/contributions/${r.id}`
}

function unread(r: QueueRow): boolean {
  return r.unread && !seen.has(r.key)
}

function markSeen(key: string) {
  seen.add(key)
}
</script>

<template>
  <div class="mdpage minepage">
    <h1>我的贡献</h1>
    <p class="lede">你在文档页反馈的问题、发起的删除与移动提案都在这里。有新进展的条目带圆点，点开就算看过了。</p>

    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <EmptyState
        v-if="data && !rows.length"
        class="emptycard"
        :icon="Inbox"
        title="还没有反馈。"
        text="在文档页右上角「⋯」里点「反馈问题」，或者选中一段文字直接反馈。"
      />
      <div v-else-if="data" class="mdsplit" :class="{ 'has-detail': hasDetail }">
        <div class="mdside">
          <ul class="mdlist" aria-label="我的贡献">
            <li v-for="r in rows" :key="r.key">
              <RouterLink class="mdrow" :to="rowTo(r)" :aria-current="r.key === currentKey ? 'page' : undefined">
                <span class="l1">
                  <template v-if="unread(r)">
                    <span class="unread" aria-hidden="true" /><span class="sr-only">有新进展：</span>
                  </template>
                  <span class="badge" :class="`badge-${r.status.tone}`">{{ r.status.label }}</span>
                  <span class="tagchip">{{ r.chip.label }}</span>
                  <span class="ttl">{{ r.title }}</span>
                </span>
                <span class="l2">{{ r.excerpt }}</span>
                <span class="l3 num">{{ r.kind === 'proposal' ? '提案' : '贡献' }} #{{ r.id }} · {{ when(r.created_at) }}</span>
              </RouterLink>
            </li>
          </ul>
        </div>

        <section class="mddetail" aria-label="详情">
          <RouterLink class="button ghost small mdback" to="/contributions">
            <ArrowLeft :size="15" aria-hidden="true" />返回列表
          </RouterLink>
          <RouterView v-slot="{ Component }">
            <component :is="Component" v-if="Component" @seen="markSeen" @changed="reload" />
            <EmptyState v-else :icon="Inbox" title="选一条看进度。" />
          </RouterView>
        </section>
      </div>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.ttl {
  min-width: 0;
}
</style>
