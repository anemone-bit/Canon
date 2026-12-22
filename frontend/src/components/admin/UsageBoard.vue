<script setup lang="ts">
import { MessageCircle, MousePointerClick, ShieldAlert, Users } from 'lucide-vue-next'
import { computed, ref } from 'vue'

import AsyncBlock from '../AsyncBlock.vue'
import EmptyState from '../EmptyState.vue'
import Segmented from '../Segmented.vue'
import ZoneTile from '../ZoneTile.vue'
import StatTile from '../dashboard/StatTile.vue'
import UsageTrend from './UsageTrend.vue'
import { api } from '../../api'
import { failureRate, fmtMs, sortUsers } from '../../lib/activity'
import { barHeights } from '../../lib/dashboard'
import { fmtCount } from '../../lib/home'
import { tabId } from '../../lib/tablist'
import { useAsync } from '../../lib/useAsync'
import type { UsageBoard as UsageBoardData } from '../../types'

/**
 * 「使用概况」页签：区间切换、四个数字块、每日趋势、
 * 人员表、工具排行、热门文档，数据一次从 GET /api/admin/usage?days= 拿齐。
 *
 * 换区间时旧数据留在原处（只有第一次加载才出骨架），区间切换控件不会被骨架屏换掉。
 * 「还没有统计」与「这个区间里没有调用」共用一句空态：这一页只回答「用了多少」，历史要去审计流水查。
 */
const RANGES = [
  { value: '7', label: '7 天' },
  { value: '30', label: '30 天' },
  { value: '90', label: '90 天' },
]
const PANEL = 'usage-board'

const days = ref(30)
const { data, loading, error, reload } = useAsync<UsageBoardData>(() => api.adminUsage(days.value), {
  watch: days,
})

/** 没有统计、或这个区间里一次调用都没有：只给空态。 */
const empty = computed(() => !data.value?.tracking_since || data.value.totals.calls === 0)
/** 统计开始得比区间起点晚：数字只覆盖区间的后半段，提醒一句。 */
const partial = computed(() => {
  const d = data.value
  return d?.tracking_since && d.tracking_since > d.since ? d.tracking_since : null
})

const onlyIdle = ref(false)
const users = computed(() => sortUsers(data.value?.users ?? [], onlyIdle.value))

/** 渠道分布写成一行：「网页 70 · mcp 10」，顺序跟着看板的渠道表。 */
function channelText(by: Record<string, number>): string {
  const parts = (data.value?.channels ?? []).filter((c) => (by[c] ?? 0) > 0).map((c) => `${c} ${fmtCount(by[c])}`)
  return parts.length ? parts.join(' · ') : '—'
}

/** 工具的次数条：按最大次数归一，保留一位小数。 */
const toolBars = computed(() =>
  barHeights((data.value?.tools ?? []).map((t) => t.n)).map((p) => `${Math.round(p * 10) / 10}%`),
)

const auditLink = (username: string) => `/admin/activity?tab=audit&actor=${encodeURIComponent(username)}`
</script>

<template>
  <div class="usage">
    <div class="toolbar-row">
      <Segmented
        :options="RANGES"
        :model-value="String(days)"
        label="统计区间"
        :panel="PANEL"
        @update:model-value="(v: string) => (days = Number(v))"
      />
      <span v-if="data" class="rangehint num">{{ data.since }} 至 {{ data.until }}</span>
    </div>

    <div :id="PANEL" role="tabpanel" :aria-labelledby="tabId(PANEL, String(days))" :aria-busy="loading">
      <AsyncBlock :loading="loading && !data" :error="error" width="none" @retry="reload">
        <template v-if="data">
          <EmptyState
            v-if="empty"
            :icon="MousePointerClick"
            title="还没有可看的使用数据"
            text="使用统计从本版本上线那一刻开始累积，没有历史。审计流水有全部历史，可以到『审计流水』页签查。"
          />

          <template v-else>
            <p v-if="partial" class="hint partial">统计从 {{ partial }} 才开始，更早的没有记录，下面的数字只覆盖这之后的天数。</p>

            <section class="stats" aria-label="概览">
              <StatTile label="活跃人数" :value="data.totals.active_users" :icon="Users" />
              <StatTile label="总调用次数" :value="data.totals.calls" :icon="MousePointerClick" />
              <!-- StatTile 的 value 是数字，装不下「1.9%」：这一块自己画，样子与 StatTile 的静态格一样。 -->
              <div class="stat">
                <span class="top"><ZoneTile :icon="ShieldAlert" :size="30" /></span>
                <span class="num">{{ failureRate(data.totals) }}</span>
                <span class="label">被拒与出错占比</span>
                <span class="sub">被拒 {{ fmtCount(data.totals.refused) }} · 出错 {{ fmtCount(data.totals.failed) }}</span>
              </div>
              <StatTile label="问答次数" :value="data.totals.asks" :icon="MessageCircle" />
            </section>

            <section class="board-card trendcard">
              <header class="board-head"><h2>每日调用</h2></header>
              <UsageTrend :daily="data.daily" :channels="data.channels" />
            </section>

            <section class="board-card flush people">
              <header class="board-head">
                <h2>人员</h2>
                <label class="checkchip idle" :class="{ on: onlyIdle }">
                  <input v-model="onlyIdle" type="checkbox" />只看没用过的
                </label>
              </header>
              <p v-if="!users.length" class="empty none">
                {{ onlyIdle ? '每个人都用过，没有「没用过」的账号。' : '还没有账号。' }}
              </p>
              <div v-else class="tablewrap">
                <table class="table users">
                  <thead>
                    <tr>
                      <th>用户</th>
                      <th>角色</th>
                      <th>最近活跃</th>
                      <th>调用次数</th>
                      <th>渠道</th>
                      <th>MCP token</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="u in users" :key="u.username" :class="{ off: u.status !== 'active' }">
                      <td>
                        <span class="who">
                          <RouterLink class="uname" :to="auditLink(u.username)" title="看 TA 的审计流水">{{ u.username }}</RouterLink>
                          <span v-if="u.display_name && u.display_name !== u.username" class="sub">{{ u.display_name }}</span>
                          <span v-if="u.status !== 'active'" class="badge badge-unknown">已停用</span>
                        </span>
                      </td>
                      <td>
                        <span class="rolechips">
                          <span v-for="r in u.roles" :key="r" class="tagchip">{{ r }}</span>
                          <span v-if="!u.roles.length" class="dim">无角色</span>
                        </span>
                      </td>
                      <td class="num">
                        <template v-if="u.last_active">{{ u.last_active }}</template>
                        <span v-else class="dim">没用过</span>
                      </td>
                      <td class="num">{{ fmtCount(u.calls) }}</td>
                      <td class="chs dim">{{ channelText(u.by_channel) }}</td>
                      <td class="num">{{ u.tokens }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <section class="board-card flush tools">
              <header class="board-head"><h2>工具排行</h2></header>
              <p v-if="!data.tools.length" class="empty none">这段时间没有工具调用记录。</p>
              <div v-else class="tablewrap">
                <table class="table">
                  <thead>
                    <tr>
                      <th>工具</th>
                      <th>次数</th>
                      <th>被拒</th>
                      <th>出错</th>
                      <th>平均耗时</th>
                    </tr>
                  </thead>
                  <tbody>
                    <tr v-for="(t, i) in data.tools" :key="`${t.channel}/${t.what}`">
                      <td>
                        <span class="tagchip">{{ t.channel }}</span>
                        <span class="what mono">{{ t.what }}</span>
                      </td>
                      <td class="cnt">
                        <span class="bar" aria-hidden="true"><i :style="{ width: toolBars[i] }" /></span>
                        <span class="num">{{ fmtCount(t.n) }}</span>
                      </td>
                      <td class="num" :class="{ warn: t.refused > 0 }">{{ fmtCount(t.refused) }}</td>
                      <td class="num" :class="{ bad: t.failed > 0 }">{{ fmtCount(t.failed) }}</td>
                      <td class="num">{{ fmtMs(t.avg_ms) }}</td>
                    </tr>
                  </tbody>
                </table>
              </div>
            </section>

            <section class="board-card flush docs">
              <header class="board-head"><h2>热门文档</h2></header>
              <p v-if="!data.docs.length" class="empty none">这段时间没有文档被读过（或读过的你都看不到）。</p>
              <ol v-else class="rows">
                <li v-for="d in data.docs" :key="d.basename">
                  <RouterLink class="title" :to="`/doc/${d.basename}`">{{ d.title || d.basename }}</RouterLink>
                  <span class="dir mono">{{ d.dir }}</span>
                  <span class="n num">{{ fmtCount(d.n) }} 次</span>
                </li>
              </ol>
            </section>
          </template>
        </template>
      </AsyncBlock>
    </div>
  </div>
</template>

<style scoped>
.toolbar-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem 1rem;
  margin: 0 0 1.1rem;
}
.rangehint {
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.partial {
  margin: 0 0 0.8rem;
}
/* 各块之间的间距：不含 AsyncBlock 骨架，卡片自己带上边距。 */
.stats,
.board-card {
  margin-bottom: 1.1rem;
}

/* ── 数字块：与首页统计条同款（一整条细线框，格间 1px 分隔线；HomeView .stats） ── */
.stats {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 12px;
}
/* 占比那一块：StatTile 静态格的外观（StatTile 的样式是 scoped，借不过来，这里照抄）。 */
.stat {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  min-width: 0;
  padding: 1.1rem 1.25rem;
  border-radius: var(--r-lg);
  background: var(--bg-soft);
  color: var(--fg);
}
.stat .top {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 0.85rem;
}
.stat .num {
  font-size: 26px;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
  font-variant-numeric: tabular-nums;
}
.stat .label {
  margin-top: 0.25rem;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.stat .sub {
  margin-top: 0.1rem;
  color: var(--fg-dim);
  font-size: 0.75rem;
}

/* ── 表格放进卡片：卡片是外框，表格自己的边框与圆角去掉；首尾列与卡头对齐 ── */
.people .tablewrap,
.tools .tablewrap {
  border-radius: 0;
}
.people .table,
.tools .table {
  border: 0;
  border-radius: 0;
}
.table :is(th, td):first-child {
  padding-left: 1.25rem;
}
.table :is(th, td):last-child {
  padding-right: 1.25rem;
}
.none {
  margin: 0;
  padding: 0.4rem 1.25rem 0.9rem;
  font-size: 0.875rem;
}

/* ── 人员 ── */
.idle {
  height: 28px;
  font-weight: 500;
}
.who {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.1rem 0.6rem;
}
.uname {
  font-weight: 500;
}
.sub {
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.users tr.off .uname {
  color: var(--fg-dim);
}
.rolechips {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}
.rolechips .tagchip {
  height: 1.5rem;
}
.chs {
  font-size: 0.82rem;
}
/* 窄屏表格横向滚动：日期、渠道、工具名不拆成两行。 */
.users td.num,
.users td.chs,
.tools td {
  white-space: nowrap;
}

/* ── 工具排行 ── */
.what {
  margin-left: 0.5rem;
}
.cnt {
  white-space: nowrap;
}
.bar {
  display: inline-block;
  width: 7rem;
  height: 6px;
  margin-right: 0.6rem;
  border-radius: 3px;
  background: var(--bg-sunken);
  vertical-align: middle;
  overflow: hidden;
}
.bar > i {
  display: block;
  height: 100%;
  border-radius: 3px;
  background: var(--accent);
}
/* 被拒 / 出错大于 0 才上色：--warn、--bad 落在卡片底色上的对比度在 tokens.spec 里有人把关。 */
.warn {
  color: var(--warn);
  font-weight: 500;
}
.bad {
  color: var(--bad);
  font-weight: 500;
}

/* ── 热门文档 ── */
.rows {
  margin: 0;
  padding: 0;
  list-style: none;
}
.rows li {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto 4.5rem;
  align-items: center;
  column-gap: 0.9rem;
  padding: 0.55rem 1.25rem;
  border-top: 1px solid var(--line-soft);
}
.rows .title {
  overflow: hidden;
  font-weight: 500;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rows .dir {
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.rows .n {
  color: var(--fg-mid);
  font-size: 0.82rem;
  text-align: right;
}

@media (max-width: 900px) {
  .stats {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .stat {
    padding: 0.8rem 0.95rem;
  }
  .stat .top {
    margin-bottom: 0.5rem;
  }
  .stat .num {
    font-size: 20px;
  }
  /* 窄屏：目录路径掉到标题下面整行，不丢。 */
  .rows li {
    grid-template-columns: minmax(0, 1fr) 4rem;
  }
  .rows .dir {
    grid-column: 1 / -1;
    grid-row: 2;
  }
  .bar {
    width: 4rem;
  }
}
</style>
