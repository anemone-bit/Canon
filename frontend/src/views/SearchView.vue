<script setup lang="ts">
import { FileSearch, Search } from 'lucide-vue-next'
import { computed, nextTick, reactive, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { LocationQueryRaw } from 'vue-router'

import EmptyState from '../components/EmptyState.vue'
import EvidenceBadge from '../components/EvidenceBadge.vue'
import HighlightText from '../components/HighlightText.vue'
import ZoneTile from '../components/ZoneTile.vue'
import { api } from '../api'
import { placeOf } from '../lib/docPath'
import { highlight, snippetParts } from '../lib/highlight'
import { fmtCount } from '../lib/home'
import { swapTerm } from '../lib/synonyms'
import { useAsync } from '../lib/useAsync'
import { zoneLabel } from '../lib/layout'
import { zoneColor } from '../lib/zoneColor'
import type { SearchHit, SearchResponse } from '../types'

const route = useRoute()
const router = useRouter()

const form = reactive({
  q: String(route.query.q ?? ''),
  service: String(route.query.service ?? ''),
  evidence: String(route.query.evidence ?? ''),
  stale_before: String(route.query.stale_before ?? ''),
  tag: String(route.query.tag ?? ''),
  zone: ([] as string[]).concat((route.query.zone as string[] | string) ?? []),
  // 只搜原词：地址里的 exact=1，开着时不按同义词表扩展
  exact: route.query.exact === '1',
})

const { data: facets } = useAsync(() => api.facets())

/** 一页几条。 */
const PAGE = 50

const params = computed(() => ({
  q: form.q,
  service: form.service,
  evidence: form.evidence,
  stale_before: form.stale_before,
  zone: form.zone,
  tag: form.tag,
  limit: PAGE,
  ...(form.exact ? { exact: 1 } : {}),
}))

// ── 续页：接在第一页后面 ──
const extra = shallowRef<SearchHit[]>([])
/** 已经要过多少条，也就是下一页的 offset。按要过的算、不按显示的算：去重之后显示的会少几条。 */
const taken = ref(PAGE)
/** 续页带回来的最新总数；没翻过页就用第一页的。 */
const latestTotal = ref<number | null>(null)
const loadingMore = ref(false)
const moreError = ref('')
/** 眼前这份结果是按什么条件搜的。续页照它来，不看表单——框里可能改了字还没提交。 */
let asked: Record<string, unknown> = {}
/** 每重搜一次 +1：上一次检索的续页晚到时，认得出自己过期了。 */
let round = 0

const {
  data: results,
  loading,
  error,
} = useAsync<SearchResponse | null>(
  async () => {
    round += 1
    asked = params.value
    extra.value = []
    taken.value = PAGE
    latestTotal.value = null
    loadingMore.value = false
    moreError.value = ''
    return form.q.trim() || form.tag ? await api.search(asked) : null
  },
  { watch: () => route.fullPath },
)

const total = computed(() => latestTotal.value ?? results.value?.total ?? results.value?.count ?? 0)
/** 下一页还有几条；老后端没有 total，不知道还有没有，就不给按钮。 */
const nextCount = computed(() =>
  results.value?.total === undefined ? 0 : Math.min(PAGE, Math.max(0, total.value - taken.value)),
)

/** 已经取到的全部结果。翻页之间库可能变了、同一篇落进两页：先到的留着。 */
const found = computed(() => {
  const seen = new Set<string>()
  return [...(results.value?.results ?? []), ...extra.value].filter(
    (h) => !seen.has(h.basename) && seen.add(h.basename),
  )
})

const listEl = ref<HTMLOListElement | null>(null)
const moreButton = ref<HTMLButtonElement | null>(null)

async function loadMore() {
  if (loadingMore.value) return
  const mine = round
  const shown = found.value.length
  loadingMore.value = true
  moreError.value = ''
  try {
    const page = await api.search({ ...asked, offset: taken.value })
    if (mine !== round) return
    extra.value = [...extra.value, ...page.results]
    latestTotal.value = page.total ?? total.value
    // 后面其实没有了（两页之间删掉了几篇）：别留一颗点了没反应的按钮
    taken.value = page.results.length ? taken.value + PAGE : total.value
    // 焦点跟到新加的第一条：按钮已经被推到几十条以后了。人已经去别处了（在搜索框里打字）就不抢。
    const at = document.activeElement
    if (at && at !== document.body && at !== moreButton.value) return
    await nextTick()
    listEl.value?.querySelectorAll<HTMLElement>('.hit-title')[shown]?.focus({ preventScroll: true })
  } catch (err) {
    if (mine === round) moreError.value = err instanceof Error && err.message ? err.message : '加载失败'
  } finally {
    if (mine === round) loadingMore.value = false
  }
}

/**
 * 每条结果要画的东西一次算好：在哪个目录、标题分段、片段分段。
 * `terms` 缺了（老后端、测试桩）就当没有要高亮的词——不报错，只是不标。
 */
const hits = computed(() => {
  const terms = results.value?.terms ?? []
  return found.value.map((h) => ({
    hit: h,
    place: placeOf(h.provenance.path),
    title: highlight(h.title, terms),
    snippet: snippetParts(h.snippet ?? '', terms),
  }))
})

/** 筛选条件即 URL：这样一条检索能直接贴给同事。 */
function apply() {
  const query: LocationQueryRaw = {}
  if (form.q.trim()) query.q = form.q.trim()
  if (form.service) query.service = form.service
  if (form.evidence) query.evidence = form.evidence
  if (form.stale_before) query.stale_before = form.stale_before
  if (form.zone.length) query.zone = form.zone
  if (form.tag) query.tag = form.tag
  if (form.exact) query.exact = '1'
  void router.push({ name: 'search', query })
}

/** 当前地址去掉 exact：同义词换词重搜与「恢复同义词扩展」都从这里出发，其余筛选原样带着。 */
function queryWithoutExact(): LocationQueryRaw {
  const query: LocationQueryRaw = { ...route.query }
  delete query.exact
  return query
}

/**
 * 点一个同义词：把查询里的原词换成它重搜。同义词命中排在字面命中后面，常在好几页以后，换个词一步就能看到。
 * 换的是这次结果对应的查询，不是搜索框里的字——框里改了还没提交时，提示行说的仍是上一次的查询。
 */
function swapLink(term: string, synonym: string) {
  const searched = results.value?.query || String(route.query.q ?? '')
  return { name: 'search', query: { ...queryWithoutExact(), q: swapTerm(searched.trim(), term, synonym) } }
}

function toggleZone(zone: string) {
  const at = form.zone.indexOf(zone)
  if (at === -1) form.zone.push(zone)
  else form.zone.splice(at, 1)
  apply()
}

function reset() {
  form.service = ''
  form.evidence = ''
  form.stale_before = ''
  form.tag = ''
  form.zone = []
  apply()
}

const active = computed(
  () =>
    Boolean(form.service || form.evidence || form.stale_before || form.tag || form.zone.length),
)

// 顶栏发起的检索、页面里的链接（换同义词、只搜原词）会改 query，同步回表单。
// flush: 'sync'：上面取结果的 watch 先订阅了路由，默认时机下它先跑、拿旧表单去搜；同步改表单才赶得上。
watch(
  () => route.query,
  (query) => {
    form.q = String(query.q ?? '')
    form.service = String(query.service ?? '')
    form.evidence = String(query.evidence ?? '')
    form.stale_before = String(query.stale_before ?? '')
    form.tag = String(query.tag ?? '')
    form.zone = ([] as string[]).concat((query.zone as string[] | string) ?? [])
    form.exact = query.exact === '1'
  },
  { flush: 'sync' },
)
</script>

<template>
  <div class="searchpage">
    <h1>检索</h1>

    <form class="bigsearch" role="search" @submit.prevent="apply">
      <Search :size="20" class="bigicon" aria-hidden="true" />
      <input
        v-model="form.q"
        type="search"
        placeholder="全文…"
        aria-label="关键词"
        @keydown.enter.prevent="apply"
      />
      <button type="submit" class="soft">检索</button>
    </form>

    <div class="filters">
      <select v-model="form.service" class="filter" aria-label="服务" @change="apply">
        <option value="">全部服务</option>
        <option v-for="s in facets?.services ?? []" :key="s" :value="s">{{ s }}</option>
      </select>
      <select v-model="form.evidence" class="filter" aria-label="依据" @change="apply">
        <option value="">全部依据</option>
        <option v-for="e in facets?.evidence ?? []" :key="e" :value="e">{{ e }}</option>
      </select>
      <label class="filter datefilter">
        核对早于
        <input v-model="form.stale_before" type="date" @change="apply" />
      </label>
      <button v-if="active" type="button" class="ghost small" @click="reset">清空筛选</button>
    </div>

    <ul v-if="facets?.zones?.length" class="zones">
      <li v-for="z in facets.zones" :key="z">
        <button
          type="button"
          class="zonetoggle"
          :aria-pressed="form.zone.includes(z)"
          @click="toggleZone(z)"
        >
          <span class="dot" :style="{ background: zoneColor(z) }" aria-hidden="true" />{{ zoneLabel(z) }}
        </button>
      </li>
    </ul>

    <p v-if="form.tag" class="notice">
      标签：<strong>{{ form.tag }}</strong>
      <RouterLink :to="{ name: 'search', query: form.q ? { q: form.q } : {} }">清除</RouterLink>
    </p>

    <div v-if="error" class="notice notice-bad">{{ (error as Error).message }}</div>

    <template v-if="form.q.trim() || form.tag">
      <div v-if="loading" class="loading">
        <div v-for="i in 5" :key="i" class="skeleton" :style="{ width: `${90 - i * 6}%`, height: '3rem' }" />
      </div>

      <template v-else-if="results">
        <p class="resultcount">{{ fmtCount(total) }} 条结果</p>
        <!-- 扩展了什么、多找到几篇。零命中时后端也照样报出试过的同义词，所以这一行不跟着结果走 -->
        <p v-if="form.exact" class="notice">
          正在只搜原词 · <RouterLink :to="{ name: 'search', query: queryWithoutExact() }">恢复同义词扩展</RouterLink>
        </p>
        <p v-else-if="results.expanded?.length" class="notice">
          已按同义词扩展：<template v-for="(e, i) in results.expanded" :key="e.term">
            <template v-if="i">；</template>{{ e.term }} →
            <template v-for="(s, j) in e.synonyms" :key="s">
              <template v-if="j">、</template><RouterLink :to="swapLink(e.term, s)">{{ s }}</RouterLink>
            </template>
          </template>（多找到 {{ results.synonym_count ?? 0 }} 篇） ·
          <RouterLink :to="{ name: 'search', query: { ...route.query, exact: '1' } }">只搜原词</RouterLink>
        </p>
        <!-- 降级了就说出来，别让人以为是全词精确命中 -->
        <p v-if="results.match === 'subset'" class="notice">
          没有同时包含全部检索词的文档，以下结果已忽略：<strong>{{ results.dropped.join('、') }}</strong>
        </p>
        <p v-else-if="results.match === 'any'" class="notice">已放宽到任一命中（OR）。</p>

        <ol ref="listEl" class="hits">
          <li v-for="v in hits" :key="v.hit.basename" class="hit" :class="{ stale: v.hit.provenance.stale }">
            <p class="hit-place">
              <ZoneTile :zone="v.place.tile" :size="16" />
              <span>{{ v.place.label }}</span>
            </p>
            <RouterLink class="hit-title" :to="`/doc/${v.hit.basename}`">
              <HighlightText :segments="v.title" />
            </RouterLink>
            <p class="hit-snippet">
              <template v-for="(part, i) in v.snippet" :key="i">
                <code v-if="part.code"><HighlightText :segments="part.segments" /></code>
                <HighlightText v-else :segments="part.segments" />
              </template>
            </p>
            <div class="hit-meta">
              <EvidenceBadge :provenance="v.hit.provenance" />
              <RouterLink v-if="v.hit.service" class="tagchip" :to="`/service/${v.hit.service}`">{{ v.hit.service }}</RouterLink>
              <span v-if="v.hit.provenance.updated" class="num">核对于 {{ v.hit.provenance.updated }}</span>
              <span v-if="v.hit.provenance.stale" class="warn-text">可能过时，引用前先核实</span>
              <span v-if="v.hit.via_synonym" class="tagchip">同义词命中</span>
            </div>
          </li>
        </ol>
        <div v-if="nextCount" class="morerow">
          <p v-if="moreError" class="notice notice-bad" role="alert">{{ moreError }}</p>
          <!-- 等的时候不用 disabled：焦点会掉到 <body> -->
          <button
            ref="moreButton"
            type="button"
            :aria-busy="loadingMore"
            :aria-disabled="loadingMore"
            @click="loadMore"
          >
            {{ loadingMore ? '加载中…' : `再看 ${nextCount} 条` }}
          </button>
          <span class="shown">已显示 {{ fmtCount(hits.length) }} 条</span>
        </div>

        <!-- 只搜原词的零命中不代表库里没有：同义词也许找得到（上面那一行有「恢复同义词扩展」） -->
        <EmptyState
          v-if="!results.results.length"
          :icon="FileSearch"
          title="无结果"
          :text="
            form.exact
              ? '只搜原词时没有找到。换个叫法，或恢复同义词扩展再搜。'
              : '已放宽到任一命中仍没有——库里确实没有这些词，本站不做模糊猜测。'
          "
        />
      </template>
    </template>

    <EmptyState
      v-else
      :icon="Search"
      title="输入关键词开始检索"
      text="支持中文分词，可按服务、依据、核对日期收窄。"
    />
  </div>
</template>

<style scoped>
/* 检索结果 ≤ 1010px，结果不包卡片，宽屏上居中。 */
.searchpage {
  max-width: 1010px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，结果列跟着放宽，两侧不至于空出一大片。 */
@media (min-width: 2200px) {
  .searchpage {
    max-width: 1260px;
  }
}

/* 大搜索框和首页的一个样子：边框与聚焦光环画在外层，里面的输入框把全局样式卸干净。 */
.bigsearch {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  height: 56px;
  margin: 0.6rem 0 1rem;
  padding: 0 8px 0 1.25rem;
  border: 1px solid var(--line);
  border-radius: var(--pill);
  background: var(--surface);
  box-shadow: var(--shadow-lift);
}
.bigsearch:focus-within {
  border-color: var(--pop);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--pop) 20%, transparent);
}
.bigicon {
  flex: none;
  color: var(--fg-dim);
}
.bigsearch input,
.bigsearch input:hover,
.bigsearch input:focus {
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  font-size: 1.05rem;
}
.bigsearch .soft {
  flex: none;
  height: 40px;
  padding: 0 1.3rem;
  border-radius: var(--pill);
}

/* 筛选统一成带下拉箭头的次按钮（箭头是 base.css 里 select 的通用样式）。 */
.filters {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin-bottom: 0.8rem;
}
.filter {
  max-width: 100%;
  height: 34px;
  border: 1px solid transparent;
  border-radius: var(--pill);
  background-color: var(--bg-soft);
  color: var(--fg-mid);
  font-size: 0.875rem;
}
select.filter {
  padding: 0 2rem 0 1rem;
}
.datefilter {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  padding: 0 0.6rem 0 1rem;
  color: var(--fg-mid);
}
.datefilter:focus-within {
  border-color: var(--accent);
}
.datefilter input,
.datefilter input:hover,
.datefilter input:focus {
  height: 30px;
  padding: 0 0.25rem;
  border: 0;
  background: transparent;
  box-shadow: none;
  font-size: 0.84rem;
}

/* zone 开关带色点；颜色只认 zoneColor()。 */
.zones {
  list-style: none;
  margin: 0 0 1.4rem;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
.zonetoggle {
  gap: 0.45rem;
  height: 32px;
  padding: 0 0.8rem;
  border-color: transparent;
  border-radius: var(--pill);
  background: none;
  color: var(--fg-mid);
  font-size: 0.84rem;
}
.zonetoggle[aria-pressed='true'] {
  background: var(--accent-soft);
  color: var(--link);
}
.zones li:first-child .zonetoggle:not([aria-pressed='true']) {
  margin-left: -0.8rem;
}
.dot {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}

.resultcount {
  margin: 0 0 0.6rem;
  color: var(--fg-dim);
  font-size: 0.84rem;
}

/* 每条结果：目录位置 → 标题 17px → 片段 2–3 行 → 徽章与元信息；悬停整条变浅灰，不包卡片。 */
.hits {
  list-style: none;
  margin: 0;
  padding: 0;
}
.hit {
  margin: 0 -1rem;
  padding: 0.85rem 1rem;
  border-radius: var(--r-card);
  transition: background 0.12s ease;
}
.hit + .hit {
  margin-top: 0.15rem;
}
.hit:hover {
  background: var(--hover);
}
.hit-place {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  min-width: 0;
  margin: 0 0 0.2rem;
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.hit-place span {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.hit-title {
  display: inline-block;
  font-size: 17px;
  font-weight: 500;
  line-height: 1.4;
  overflow-wrap: anywhere;
}
.hit-snippet {
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  overflow: hidden;
  margin: 0.3rem 0 0.45rem;
  color: var(--fg-mid);
  font-size: 0.9rem;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.hit-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem 0.6rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}

.morerow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem 0.9rem;
  margin-top: 1rem;
}
.morerow .notice {
  flex: 1 0 100%;
  margin: 0;
}
.shown {
  color: var(--fg-dim);
  font-size: 0.84rem;
}

@media (max-width: 640px) {
  .bigsearch {
    height: 50px;
  }
  .hit {
    margin: 0 -0.5rem;
    padding: 0.75rem 0.5rem;
  }
  /* 筛选排成两列（「核对早于」占一整行，日期框放得下）、zone 开关只占一行横着滑——从前筛选三行加
     开关五行，首条结果落在 y≈520。开关左右抵到内容区边缘，聚焦的不贴边。 */
  .filters {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .filters .filter {
    width: 100%;
  }
  .filters .datefilter {
    grid-column: 1 / -1;
  }
  .zones {
    flex-wrap: nowrap;
    overflow-x: auto;
    margin-inline: -1rem;
    padding: 4px 1rem;
    scroll-padding-inline: 1rem;
  }
  .zones li {
    flex: none;
  }
  .zonetoggle {
    height: 32px;
  }
}
</style>
