<script setup lang="ts">
import { ChevronRight, SearchX } from 'lucide-vue-next'
import { computed, reactive, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AsyncBlock from '../AsyncBlock.vue'
import EmptyState from '../EmptyState.vue'
import { api } from '../../api'
import {
  appendPage,
  auditParams,
  detailSummary,
  detailValue,
  filtersFromQuery,
  filtersToQuery,
  fmtTs,
} from '../../lib/activity'
import type { AuditFilters } from '../../lib/activity'
import { fmtCount } from '../../lib/home'
import { useAsync } from '../../lib/useAsync'
import { useToast } from '../../stores/toast'
import type { AuditFacets, AuditRow } from '../../types'

/**
 * 「审计流水」页签：顶上一行筛选（人、分组 → 动作、起止日期、
 * 关键字），下面是四列的表，点一行展开 detail 的全部键值，底部「更早的」续页。
 *
 * 地址栏就是筛选：进来时从 ?actor=&group=… 读，改了筛选就重查并 router.replace 写回（链接可以转发）；别处导航
 * 过来改了地址栏（人员表点人名）就跟着变。写回地址栏自己触发的那一轮「地址栏变了」认得出来、不重查。
 * 续页按 id 倒序用 before 游标，不用 offset——流水一直在长，offset 会漏行、重行（后端同口径）。
 */
const route = useRoute()
const router = useRouter()
const toast = useToast()
/** 记下本页的路径：路由离开本页时 route.query 会先变成别页的，那一轮不是给我们的。 */
const here = route.path

const filters = reactive<AuditFilters>(filtersFromQuery(route.query))

// ── facets：下拉的来源，也给页头的总数与最早日期 ──
const { data: facets } = useAsync<AuditFacets>(() => api.adminAuditFacets())

const metaText = computed(() => {
  const f = facets.value
  if (!f) return ''
  return f.earliest ? `共 ${fmtCount(f.total)} 条，最早 ${f.earliest.slice(0, 10)}` : `共 ${fmtCount(f.total)} 条`
})

/** 地址栏里的人 / 动作 facets 里没有（已删的账号、老版本写的动作）：下拉里补上那一项，选中态不丢。 */
const actorOptions = computed(() => {
  const actors = facets.value?.actors ?? []
  return filters.actor && !actors.includes(filters.actor) ? [...actors, filters.actor] : actors
})
const groupOptions = computed(() => (facets.value?.groups ?? []).map((g) => g.group))
const actionOptions = computed(() => {
  const groups = facets.value?.groups ?? []
  const pool = filters.group ? groups.filter((g) => g.group === filters.group) : groups
  const list = pool.flatMap((g) => g.actions)
  if (filters.action && !list.some((a) => a.action === filters.action)) {
    list.push({ action: filters.action, label: filters.action })
  }
  return list
})

/** 换分组时，已选的动作不在新分组里就清掉——两个字段一起改，只触发一次重查。 */
const group = computed({
  get: () => filters.group,
  set: (g: string) => {
    filters.group = g
    const inGroup = facets.value?.groups.find((x) => x.group === g)?.actions ?? []
    if (g && filters.action && !inGroup.some((a) => a.action === filters.action)) filters.action = ''
  },
})

// 地址栏里手写了个词表里没有的分组：丢掉它（后端会 422），落回「全部分组」。
watch(facets, (f) => {
  if (f && filters.group && !f.groups.some((g) => g.group === filters.group)) filters.group = ''
})

const anyFilter = computed(() => Object.keys(filtersToQuery(filters)).length > 0)
function clearFilters() {
  Object.assign(filters, filtersFromQuery({}))
}

// ── 数据：第一页与续页 ──
const rows = shallowRef<AuditRow[]>([])
const nextBefore = ref<number | null>(null)
const defaultedSince = ref<string | null>(null)
const loading = ref(false)
const loadingMore = ref(false)
const error = ref<unknown>(null)
const expanded = ref(new Set<number>())
/** 每次重查 +1：晚到的旧响应（第一页或续页）认得出自己过期了，不覆盖新结果。 */
let token = 0

function errorText(err: unknown): string {
  return err instanceof Error && err.message ? err.message : '加载失败'
}

async function load() {
  const mine = ++token
  loading.value = true
  loadingMore.value = false
  error.value = null
  try {
    const page = await api.adminAudit(auditParams(filters))
    if (mine !== token) return
    rows.value = page.rows
    nextBefore.value = page.next_before
    defaultedSince.value = page.defaulted_since
    expanded.value = new Set()
  } catch (err) {
    if (mine !== token) return
    error.value = err
    rows.value = []
    nextBefore.value = null
  } finally {
    if (mine === token) loading.value = false
  }
}

async function loadMore() {
  if (nextBefore.value === null || loadingMore.value) return
  const mine = token
  loadingMore.value = true
  try {
    const page = await api.adminAudit(auditParams(filters, nextBefore.value))
    if (mine !== token) return
    rows.value = appendPage(rows.value, page.rows)
    nextBefore.value = page.next_before
  } catch (err) {
    // 已经显示的行与「更早的」按钮都留着，报一条原因，可以再点。
    if (mine === token) toast.push(errorText(err), 'bad')
  } finally {
    if (mine === token) loadingMore.value = false
  }
}

function toggle(id: number) {
  const next = new Set(expanded.value)
  if (!next.delete(id)) next.add(id)
  expanded.value = next
}

// ── 地址栏 ⇄ 筛选 ──
function sameQuery(a: Record<string, unknown>, b: Record<string, unknown>): boolean {
  const keys = Object.keys(a)
  return keys.length === Object.keys(b).length && keys.every((k) => a[k] === b[k])
}

/**
 * 审计页签现在是不是当前页签。本组件在 AdminActivityView 里 v-show 常驻：切到使用概况后它还挂着，
 * 但地址栏归使用概况管——这时它既不能照地址栏改自己的筛选（后退、点侧栏链接都会让 query 变成 {}），
 * 也不能把 tab=audit 写回去，否则会把人从使用概况拽回审计流水。
 */
const onAuditTab = () => route.path === here && route.query.tab === 'audit'

/** 筛选写回地址栏。用 router.replace：每改一次不往历史里堆一条；已经一样就不动；审计页签不在前台就不写。 */
function writeUrl() {
  if (!onAuditTab()) return
  const query = { tab: 'audit', ...filtersToQuery(filters) }
  if (sameQuery(query, route.query)) return
  void router.replace({ path: route.path, query })
}

watch(filters, () => {
  writeUrl()
  void load()
})

watch(
  () => route.query,
  (q) => {
    // 只在审计页签在前台时才认地址栏；切回审计页签（?tab=audit&…）那一轮 query 变了，会在这里把筛选对上。
    if (!onAuditTab()) return
    const next = filtersFromQuery(q)
    if ((Object.keys(next) as (keyof AuditFilters)[]).every((k) => next[k] === filters[k])) return
    Object.assign(filters, next)
  },
)

void load()
</script>

<template>
  <div class="auditlog">
    <p v-if="metaText" class="auditmeta">{{ metaText }}</p>

    <div class="toolbar filters" role="group" aria-label="筛选条件">
      <select v-model="filters.actor" aria-label="人">
        <option value="">全部人</option>
        <option v-for="a in actorOptions" :key="a" :value="a">{{ a }}</option>
      </select>
      <select v-model="group" aria-label="分组">
        <option value="">全部分组</option>
        <option v-for="g in groupOptions" :key="g" :value="g">{{ g }}</option>
      </select>
      <select v-model="filters.action" aria-label="动作">
        <option value="">全部动作</option>
        <option v-for="a in actionOptions" :key="a.action" :value="a.action">{{ a.label }}</option>
      </select>
      <span class="dates">
        <input v-model="filters.since" type="date" aria-label="起始日期" />
        <span class="dim" aria-hidden="true">至</span>
        <input v-model="filters.until" type="date" aria-label="截止日期" />
      </span>
      <!-- .lazy：回车或离开输入框才查。关键字是不走索引的子串扫描，不能每敲一个字查一次。 -->
      <input
        v-model.lazy="filters.q"
        class="q"
        type="text"
        aria-label="关键字"
        placeholder="在详情里找，回车查询"
        autocomplete="off"
      />
      <button v-if="anyFilter" type="button" class="small ghost" @click="clearFilters">清除筛选</button>
    </div>

    <AsyncBlock :loading="loading" :error="error" width="none" :rows="6" @retry="load">
      <p v-if="defaultedSince" class="notice defaulted">只按关键字查时默认看最近 30 天（自 {{ defaultedSince }}）</p>

      <EmptyState
        v-if="!rows.length"
        :icon="SearchX"
        title="没有符合条件的记录"
        text="换个筛选条件，或把日期范围放宽些。"
      />
      <template v-else>
        <div class="tablewrap">
          <table class="table audit">
            <thead>
              <tr>
                <th>时间</th>
                <th>人</th>
                <th>动作</th>
                <th>摘要</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="r in rows" :key="r.id">
                <tr class="auditrow" :class="{ open: expanded.has(r.id) }" :data-id="r.id" @click="toggle(r.id)">
                  <td class="ts num">
                    <button
                      type="button"
                      class="rowbtn"
                      :aria-expanded="expanded.has(r.id)"
                      :aria-controls="`audit-detail-${r.id}`"
                    >
                      <ChevronRight class="chev" :size="14" aria-hidden="true" />{{ fmtTs(r.ts) }}
                    </button>
                  </td>
                  <td>{{ r.actor }}</td>
                  <td>
                    <span class="act" :title="r.action">{{ r.label }}</span>
                  </td>
                  <td class="sum dim">{{ detailSummary(r.detail) }}</td>
                </tr>
                <tr v-if="expanded.has(r.id)" :id="`audit-detail-${r.id}`" class="detailrow">
                  <td colspan="4">
                    <dl v-if="Object.keys(r.detail).length">
                      <div v-for="(v, k) in r.detail" :key="k">
                        <dt>{{ k }}</dt>
                        <dd>{{ detailValue(v) }}</dd>
                      </div>
                    </dl>
                    <p v-else class="dim none">没有更多内容。</p>
                    <p class="ids mono">#{{ r.id }} · {{ r.action }} · {{ r.group }} · {{ r.ts }}</p>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <div v-if="nextBefore !== null" class="morerow">
          <button type="button" class="more" :disabled="loadingMore" :aria-busy="loadingMore" @click="loadMore">
            更早的
          </button>
        </div>
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.auditmeta {
  margin: 0 0 0.7rem;
  color: var(--fg-dim);
  font-size: 0.875rem;
}

/* ── 筛选条：全站 .toolbar（细线卡片、可换行）；下拉与关键字框定个合适的宽度 ── */
.filters {
  margin-bottom: 1rem;
}
.filters select {
  max-width: 12rem;
}
.dates {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}
.q {
  flex: 1 1 12rem;
  min-width: 0;
}

.defaulted {
  margin-bottom: 0.8rem;
}

/* ── 表 ── */
.auditrow {
  cursor: pointer;
}
.rowbtn {
  gap: 0.3rem;
  height: auto;
  padding: 0;
  border: 0;
  background: none;
  color: inherit;
  font-weight: 400;
  font-variant-numeric: tabular-nums;
}
.rowbtn:hover:not(:disabled) {
  background: none;
  color: inherit;
}
.chev {
  flex: none;
  color: var(--fg-dim);
  transition: transform 0.13s ease;
}
.open .chev {
  transform: rotate(90deg);
}
.act {
  font-weight: 500;
  white-space: nowrap;
}
/* 摘要一行放不下就省略，完整内容点开看。 */
.sum {
  max-width: 28rem;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 窄屏不把四列挤成竖排的字：表有个最小宽度，放不下时外层 .tablewrap 横向滚动。 */
.table.audit {
  min-width: 38rem;
}
.table.audit td.ts {
  white-space: nowrap;
}

.table .detailrow td {
  height: auto;
  padding: 0.9rem 1.1rem 1rem 2.4rem;
  background: var(--bg-soft);
}
.detailrow dl {
  display: grid;
  grid-template-columns: max-content minmax(0, 1fr);
  gap: 0.3rem 1.2rem;
  margin: 0;
}
/* 每组键值包一层 div（合法的 dl 写法）；display: contents 让键与值直接落进上面的两列网格。 */
.detailrow dl > div {
  display: contents;
}
.detailrow dt {
  color: var(--fg-dim);
  font-family: var(--mono);
  font-size: 0.82rem;
}
.detailrow dd {
  margin: 0;
  font-size: 0.875rem;
  overflow-wrap: anywhere;
  white-space: pre-wrap;
}
.detailrow .none {
  margin: 0;
}
.detailrow .ids {
  margin: 0.7rem 0 0;
  color: var(--fg-dim);
  font-size: 0.75rem;
}

.morerow {
  display: flex;
  justify-content: center;
  margin-top: 1rem;
}

@media (max-width: 900px) {
  .sum {
    max-width: 16rem;
  }
}
</style>
