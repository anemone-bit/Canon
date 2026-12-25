<script setup lang="ts">
/**
 * 审核台：左栏下划线页签「待审核 N / 待修复 N / 已处理」+ 条目列表，
 * 右栏是子路由（/review/c/:id 一条贡献、/review/p/:id 一份提案）。
 *
 * 待审核 = 我能审的贡献 + 我能审的删除 / 移动提案，按时间合在一张列表里；admin 另合进「已通过·待推送」的提案
 * （`scope=all&status=approved_pending_push`：push 失败停在这里，只有 admin 能重推，留给审核台的「重推」；
 *）。待修复 = 我能修的。已处理 = 处理过的贡献；admin 另合进处理过的提案（已落库 / 已拒绝 / 有冲突 / 已通过，
 * 取 `scope=all` 再滤掉待审与待推送，旧审核台的状态筛选翻得到它们）。页签记在 ?tab= 里；N 取会话计数
 * ，与侧栏角标是同一个数。右栏动作成功后（changed）列表重拉。
 *
 * admin 在页头多一条写回状态（就绪与原因、未推送、预处理排队 / 失败、上次同步）——「admin 写回
 * 状态页」就落在这里；右栏动作成功后它也重取。状态条里另有一行「Lark 通知」（* 通知机器人 ✓ / ✗、待发、失败与最近一条失败原因、最近成功时间、「发测试消息」；老后端没有 notify 块就不画）。admin 另有「＋ 新建文档」（原审核台工具条上的那个入口，
 *）。写回开着但没就绪时，页头给所有人一条原因：采纳、修复、通过都会被后端拒绝。
 */
import { ArrowLeft, Inbox, ListChecks, TriangleAlert } from 'lucide-vue-next'
import { computed, onMounted, provide, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import EmptyState from '../components/EmptyState.vue'
import UnderlineTabs from '../components/UnderlineTabs.vue'
import { LIST_CHANGED } from '../components/contrib/listChanged'
import { ApiError, api } from '../api'
import { countsOf, writebackBlocked } from '../lib/access'
import { type QueueRow, actorLabel, proposalStatusBadge, queueRows, when } from '../lib/contributions'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { WritebackStatus } from '../types'

type Tab = 'review' | 'todo' | 'done'

const route = useRoute()
const router = useRouter()
const session = useSession()

const tab = computed<Tab>(() => {
  const t = route.query.tab
  return t === 'todo' || t === 'done' ? t : 'review'
})

// 要在 useAsync 之前：它的 watch 是 immediate，setup 里就同步调 fetcher，放在后面会撞 TDZ
const isAdmin = computed(() => !!session.session?.is_admin)

const { data, loading, error, reload } = useAsync<QueueRow[]>(
  async () => {
    if (tab.value === 'review') {
      const [c, p, stuck] = await Promise.all([
        api.contributions('review'),
        api.proposals('review'),
        // 通过了但没推上去的提案只有 admin 能重推（worker 把它留给审核台的「重推」）；
        // scope=review 只列待审的，不另取一份的话没有任何列表找得到它们
        isAdmin.value ? api.proposals('all', 'approved_pending_push') : Promise.resolve(null),
      ])
      const have = new Set(p.proposals.map((x) => x.id))
      return queueRows(c.items, [...p.proposals, ...(stuck?.proposals ?? []).filter((x) => !have.has(x.id))])
    }
    if (tab.value === 'done') {
      const [c, p] = await Promise.all([
        api.contributions('done'),
        // admin 另看处理过的提案；待审与待推送的在「待审核」页签里，这里不重复
        isAdmin.value ? api.proposals('all') : Promise.resolve(null),
      ])
      const settled = (p?.proposals ?? []).filter((x) => x.status !== 'pending' && x.status !== 'approved_pending_push')
      return queueRows(c.items, settled)
    }
    return queueRows((await api.contributions('todo')).items, [])
  },
  { watch: tab },
)
const rows = computed(() => data.value ?? [])

const PENDING_LABEL = proposalStatusBadge('pending').label
/** 行上要不要标状态：已处理页签每条都标结果；待审核页签只标 admin 另取的「已通过·待推送」——它等的是重推，不是审核。 */
function showStatus(r: QueueRow): boolean {
  return tab.value === 'done' || (r.kind === 'proposal' && r.status.label !== PENDING_LABEL)
}

const counts = computed(() => countsOf(session.session))
const tabs = computed(() => [
  { value: 'review', label: '待审核', count: counts.value.review },
  { value: 'todo', label: '待修复', count: counts.value.todo },
  { value: 'done', label: '已处理' },
])

function pick(value: string) {
  void router.push({ name: 'review', query: value === 'review' ? {} : { tab: value } })
}

const hasDetail = computed(() => route.name !== 'review')
const currentKey = computed(() => {
  if (route.name === 'review-contribution') return `c${String(route.params.id)}`
  if (route.name === 'review-proposal') return `p${String(route.params.id)}`
  return null
})

function rowTo(r: QueueRow) {
  return {
    path: r.kind === 'proposal' ? `/review/p/${r.id}` : `/review/c/${r.id}`,
    query: tab.value === 'review' ? {} : { tab: tab.value },
  }
}

const EMPTY: Record<Tab, { title: string; text: string }> = {
  review: { title: '没有待审的。', text: '能写的目录里有人反馈问题、发起删除或移动时，会出现在这里。' },
  todo: { title: '没有待修复的。', text: '需要核实源码的反馈转进来以后，有写权限的人在这里认领修复。' },
  done: { title: '还没有处理过的。', text: '采纳、驳回、修复过的反馈会留在这里。' },
}

const blocked = computed(() => writebackBlocked(session.session))
const wb = ref<WritebackStatus | null>(null)
const toast = useToast()

/** 「发测试消息」：往通知机器人的群发一条，结果走 toast（失败是后端的原话：Lark 报的码、连不上……）。 */
const testing = ref(false)
async function testNotify() {
  if (testing.value) return
  testing.value = true
  try {
    await api.testNotify()
    toast.push('测试消息已发到通知机器人的群', 'ok')
  } catch (err) {
    toast.push(err instanceof ApiError ? err.message : '发送失败', 'bad')
  } finally {
    testing.value = false
  }
}

async function loadWb() {
  if (!isAdmin.value) return
  try {
    wb.value = await api.adminWriteback()
  } catch {
    // 状态条只是看的：取不到就不画，不挡审核
    wb.value = null
  }
}

onMounted(loadWb)

/** 右栏动作成功：列表重拉；admin 的写回状态条也重取——采纳、通过之后「未推送」会变，不然与侧栏底部那条对不上。 */
function onChanged() {
  void reload()
  void loadWb()
}
provide(LIST_CHANGED, onChanged)
</script>

<template>
  <div class="mdpage reviewpage">
    <h1>审核台</h1>
    <p class="lede">
      能写哪个目录，就能审哪个目录的反馈与删除 / 移动提案；自己提的要由别人来审。纯文字的问题，预处理会先起草一份修改，看一眼 diff 就能采纳。
    </p>

    <section v-if="wb" class="wbstrip" aria-label="写回状态">
      <span class="badge" :class="wb.ready ? 'badge-ok' : 'badge-bad'">{{ wb.ready ? '写回就绪' : '写回未就绪' }}</span>
      <span v-if="!wb.ready && wb.reason" class="reason">{{ wb.reason }}</span>
      <span class="num">未推送 {{ wb.unpushed }}</span>
      <!-- queued 含正在跑的 -->
      <span class="num">预处理排队（含进行中）{{ wb.triage.queued }} · 失败 {{ wb.triage.failed }}</span>
      <span class="num">上次同步 {{ when(wb.last_sync_at) || '还没有' }}<template v-if="wb.last_sync_error">（{{ wb.last_sync_error }}）</template></span>
      <!-- Lark 通知：老后端没有 notify 块，整行不画 -->
      <div v-if="wb.notify" class="notifyline">
        <strong class="nlabel">Lark 通知</strong>
        <span v-if="!wb.notify.enabled" class="reason">
          未启用<template v-if="wb.notify.missing.length">（缺 {{ wb.notify.missing.join('、') }}）</template>
        </span>
        <template v-else>
          <span class="chan" :class="{ off: !wb.notify.channels.group }">
            通知机器人 {{ wb.notify.channels.group ? '✓' : '✗' }}
          </span>
          <span class="num">待发 {{ wb.notify.pending }}</span>
          <template v-if="wb.notify.failed > 0">
            <span class="badge badge-bad">失败 {{ wb.notify.failed }}</span>
            <span v-if="wb.notify.last_error" class="reason">{{ wb.notify.last_error }}</span>
          </template>
          <span v-else class="num">失败 0</span>
          <span class="num">最近成功 {{ when(wb.notify.last_sent_at) || '还没有' }}</span>
        </template>
        <button
          type="button"
          class="small"
          :disabled="testing || !wb.notify.channels.group"
          :title="wb.notify.channels.group ? undefined : '通知机器人没配'"
          @click="testNotify"
        >
          {{ testing ? '发送中…' : '发测试消息' }}
        </button>
        <RouterLink v-if="session.session?.is_admin" to="/admin/settings" class="small">设置</RouterLink>
      </div>
    </section>
    <p v-if="blocked" class="notice notice-warn has-icon blocked">
      <TriangleAlert :size="16" aria-hidden="true" /><span>写回暂停：{{ blocked }}。采纳、修复、通过要等它恢复。</span>
    </p>

    <div class="mdsplit" :class="{ 'has-detail': hasDetail }">
      <div class="mdside">
        <UnderlineTabs :options="tabs" :model-value="tab" label="审核台" panel="review-list" @update:model-value="pick" />
        <div id="review-list" role="tabpanel" :aria-labelledby="tabId('review-list', tab)">
          <AsyncBlock :loading="loading && !data" :error="error" :rows="4" width="none" @retry="reload">
            <EmptyState
              v-if="data && !rows.length"
              class="emptycard"
              :icon="tab === 'todo' ? ListChecks : Inbox"
              tone="accent"
              :title="EMPTY[tab].title"
              :text="EMPTY[tab].text"
            />
            <ul v-else-if="data" class="mdlist" aria-label="条目">
              <li v-for="r in rows" :key="r.key">
                <RouterLink class="mdrow" :to="rowTo(r)" :aria-current="r.key === currentKey ? 'page' : undefined">
                  <span class="l1">
                    <span class="badge" :class="`badge-${r.chip.tone}`">{{ r.chip.label }}</span>
                    <span v-if="r.triage" class="badge" :class="`badge-${r.triage.tone}`">{{ r.triage.label }}</span>
                    <span v-if="showStatus(r)" class="badge" :class="`badge-${r.status.tone}`">{{ r.status.label }}</span>
                    <span class="ttl">{{ r.title }}</span>
                  </span>
                  <span class="l2">{{ r.excerpt }}</span>
                  <span class="l3 num">
                    {{ r.kind === 'proposal' ? '提案' : '贡献' }} #{{ r.id }} · {{ r.kind === 'proposal' ? r.author : actorLabel(r.author) }} · {{ when(r.created_at) }}<template v-if="r.claimed_by"> · {{ tab === 'review' ? '正在采纳' : '已认领' }}：{{ r.claimed_by }}</template>
                  </span>
                </RouterLink>
              </li>
            </ul>
          </AsyncBlock>
        </div>
      </div>

      <section class="mddetail" aria-label="详情">
        <RouterLink class="button ghost small mdback" :to="{ name: 'review', query: tab === 'review' ? {} : { tab } }">
          <ArrowLeft :size="15" aria-hidden="true" />返回列表
        </RouterLink>
        <RouterView v-slot="{ Component }">
          <component :is="Component" v-if="Component" @changed="onChanged" />
          <EmptyState v-else :icon="Inbox" title="选一条开始审核。" />
        </RouterView>
      </section>
    </div>
  </div>
</template>

<style scoped>
.ttl {
  min-width: 0;
}
/* 页签在 20rem 的左栏里：间距收一点，三个页签一行放得下。 */
.mdside :deep(.utabs) {
  gap: 1rem;
  margin: 0;
}
.wbstrip {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem 1rem;
  margin: 0 0 1rem;
  padding: 0.55rem 0.85rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  color: var(--fg-mid);
  font-size: 0.84rem;
}
.reason {
  color: var(--fg);
  overflow-wrap: anywhere;
}
/* Lark 通知占写回状态条里自己的一行 */
.notifyline {
  display: flex;
  flex: 1 0 100%;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem 1rem;
  padding-top: 0.5rem;
  border-top: 1px solid var(--line-soft);
}
.nlabel {
  color: var(--fg);
  font-weight: 500;
}
.chan.off {
  color: var(--fg-dim);
}
.blocked {
  margin: 0 0 1rem;
}
</style>
