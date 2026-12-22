<script setup lang="ts">
/**
 * 文档的修改历史：左栏这篇的提交，右栏选中那一次的说明与 diff。
 *
 * 路由是 /history/:basename(.*)，不是 /doc/:basename/history——文档路由会把 /history 吞进 basename。
 * 选中哪次提交记在 ?sha= 里，刷新、转发链接都回到同一处；没给 sha 时右栏是最新那一次，手机上（一栏）
 * 没给 sha 就先给列表。只读的 git 历史，不受写回开关影响。
 *
 * 硬墙：这次提交同时改了读者看不见的文件时，后端不给正文（body_hidden），这里只说
 * 「说明已隐藏」，不猜它写了什么；diff 后端只给这一篇的。
 */
import { ArrowLeft, EyeOff, HistoryIcon } from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import DiffView from '../components/DiffView.vue'
import EmptyState from '../components/EmptyState.vue'
import { api } from '../api'
import { channelBadge, peopleLine, when } from '../lib/contributions'
import { useAsync } from '../lib/useAsync'
import type { DocHistory, HistoryCommit, HistoryDiff } from '../types'

const route = useRoute()
const basename = computed(() => String(route.params.basename ?? ''))
const wanted = computed(() => (typeof route.query.sha === 'string' && route.query.sha ? route.query.sha : null))

const { data, loading, error, reload } = useAsync<DocHistory>(() => api.docHistory(basename.value), {
  watch: basename,
})
const commits = computed<HistoryCommit[]>(() => data.value?.commits ?? [])

/**
 * 给了 sha 就认它——≥ 7 位的前缀也认，与后端同一口径；认不出是 null：这次提交没改到这篇。
 * 没给就是最新那一次。
 */
const selected = computed<HistoryCommit | null>(() => {
  const w = wanted.value
  if (!w) return commits.value[0] ?? null
  return commits.value.find((c) => c.sha === w || (w.length >= 7 && c.sha.startsWith(w))) ?? null
})

const diffKey = computed(() => (selected.value ? `${basename.value}@${selected.value.sha}` : ''))
const {
  data: diff,
  loading: diffLoading,
  error: diffError,
  reload: reloadDiff,
} = useAsync<HistoryDiff | null>(
  () => (selected.value ? api.docHistoryDiff(basename.value, selected.value.sha) : Promise.resolve(null)),
  { watch: diffKey },
)
/** 换了一次提交、新的 diff 还没回来时，别把上一次的 diff 摆在新的标题下面。 */
const diffShown = computed(() => (diff.value && diff.value.sha === selected.value?.sha ? diff.value : null))

const hasDetail = computed(() => wanted.value !== null)

function rowTo(c: HistoryCommit) {
  return { path: `/history/${basename.value}`, query: { sha: c.sha } }
}
</script>

<template>
  <div class="mdpage historypage">
    <h1>修改历史</h1>
    <p class="lede">
      <RouterLink :to="`/doc/${basename}`">{{ data?.path || basename }}</RouterLink>
      的每一次提交：谁提的、谁审的、谁改的，经的哪个 agent。
    </p>

    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <EmptyState
        v-if="data && !commits.length"
        class="emptycard"
        :icon="HistoryIcon"
        title="这篇还没有提交记录。"
        text="可能刚建好还没提交过，或者它不在 git 里。"
      />
      <div v-else-if="data" class="mdsplit" :class="{ 'has-detail': hasDetail }">
        <div class="mdside">
          <ul class="mdlist" aria-label="提交">
            <li v-for="c in commits" :key="c.sha">
              <RouterLink class="mdrow" :to="rowTo(c)" :aria-current="c.sha === selected?.sha ? 'page' : undefined">
                <span class="l1">
                  <span class="badge" :class="`badge-${channelBadge(c.channel).tone}`">{{ channelBadge(c.channel).label }}</span>
                  <span class="subj">{{ c.subject }}</span>
                </span>
                <span class="l3 num">{{ when(c.date) }} · {{ peopleLine(c) }}</span>
              </RouterLink>
            </li>
          </ul>
        </div>

        <section class="mddetail" aria-label="这次提交">
          <RouterLink class="button ghost small mdback" :to="`/history/${basename}`">
            <ArrowLeft :size="15" aria-hidden="true" />返回列表
          </RouterLink>
          <p v-if="!selected" class="notice">这次提交没有改到这篇。</p>
          <template v-else>
            <h2 class="subject">{{ selected.subject }}</h2>
            <dl class="facts">
              <div><dt>时间</dt><dd class="num">{{ when(selected.date) }}</dd></div>
              <div>
                <dt>渠道</dt>
                <dd>
                  <span class="badge" :class="`badge-${channelBadge(selected.channel).tone}`">{{ channelBadge(selected.channel).label }}</span>
                </dd>
              </div>
              <div><dt>经手</dt><dd>{{ peopleLine(selected) }}</dd></div>
              <div v-if="selected.agent"><dt>agent</dt><dd class="mono">{{ selected.agent }}</dd></div>
              <div v-if="selected.contribution">
                <dt>关联</dt>
                <dd>贡献 #{{ selected.contribution }}<template v-if="selected.draft_edited">（审核人改过草稿）</template></dd>
              </div>
              <div v-if="selected.proposal"><dt>关联</dt><dd>提案 #{{ selected.proposal }}</dd></div>
              <div><dt>commit</dt><dd class="mono">{{ selected.sha.slice(0, 10) }}</dd></div>
            </dl>
            <p v-if="selected.body_hidden" class="notice has-icon">
              <EyeOff :size="16" aria-hidden="true" /><span>此次提交还涉及你看不到的文档，说明已隐藏。</span>
            </p>
            <p v-else-if="selected.body" class="body">{{ selected.body }}</p>
            <AsyncBlock :loading="diffLoading && !diffShown" :error="diffError" :rows="6" width="none" @retry="reloadDiff">
              <DiffView v-if="diffShown" :diff="diffShown.diff" />
            </AsyncBlock>
          </template>
        </section>
      </div>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.subj {
  min-width: 0;
}
.subject {
  margin: 0 0 0.75rem;
  font-size: 1.06rem;
  overflow-wrap: anywhere;
}
.facts {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(14rem, 1fr));
  gap: 0.35rem 1.2rem;
  margin: 0 0 1rem;
  font-size: 0.86rem;
}
.facts div {
  display: flex;
  gap: 0.6rem;
  min-width: 0;
}
.facts dt {
  flex: none;
  width: 3.2rem;
  color: var(--fg-dim);
}
.facts dd {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
.body {
  margin: 0 0 1rem;
  color: var(--fg-mid);
  font-size: 0.9rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
</style>
