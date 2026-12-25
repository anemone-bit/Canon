<script setup lang="ts">
import { Link2, List, MessageCircle, MessageSquareWarning, Waypoints, X } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import BaselineCard from '../components/BaselineCard.vue'
import DocBody from '../components/DocBody.vue'
import EvidenceBadge from '../components/EvidenceBadge.vue'
import Segmented from '../components/Segmented.vue'
import ContributeDialog from '../components/contrib/ContributeDialog.vue'
import { api } from '../api'
import { writebackOn } from '../lib/access'
import { dirOf } from '../lib/docPath'
import { restoreFocus, trapTab } from '../lib/focusTrap'
import { evidenceInUse, zoneLabel, zoneLink } from '../lib/layout'
import { brokenTarget } from '../lib/links'
import { outlineFor, plainHeading } from '../lib/outline'
import { clipList } from '../lib/related'
import { activeSection, scrollToShow } from '../lib/scrollspy'
import { pickFrom } from '../lib/selection'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useAgent } from '../stores/agent'
import { type Prefill, useFeedback } from '../stores/feedback'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import type { DocDetail, DocSummary, RelatedDocs } from '../types'

const route = useRoute()
const router = useRouter()
const store = useSession()
const agent = useAgent()
const basename = computed(() => String(route.params.basename ?? ''))
const staleDays = computed(() => store.session?.stale_days ?? 90)

const { data: doc, loading, error, reload } = useAsync<DocDetail>(() => api.doc(basename.value), {
  watch: basename,
})
// useAsync 的 watch 已经会跟着 basename 重拉，这里不必再挂一个 watch。
const { data: related } = useAsync<RelatedDocs>(() => api.related(basename.value), {
  watch: basename,
})

/** 本篇的断链随文档一起来——正文里标红了，底部还要能一眼数清有几处。 */
const docBroken = computed(() => doc.value?.broken_links ?? [])

/** 正文第一行常常就是与标题重复的 H1，去掉它，别在页面上写两遍。 */
const stripped = computed(() => {
  const html = doc.value?.html ?? ''
  const title = (doc.value?.title ?? '').trim()
  const match = /^\s*<h1[^>]*>([\s\S]*?)<\/h1>/.exec(html)
  if (!match || match[1].replace(/<[^>]+>/g, '').trim() !== title) {
    return { html, droppedH1: false }
  }
  return { html: html.slice(match[0].length), droppedH1: true }
})

const bodyHtml = computed(() => stripped.value.html)

// 那个 H1 的锚点已经不在正文里了，大纲上也别再留一条点不动的。
const outline = computed(() => {
  const all = doc.value?.sections ?? []
  const rest = stripped.value.droppedH1 && all[0]?.level === 1 ? all.slice(1) : all
  return outlineFor(rest)
})

/**
 * 问答的出处链接，# 后面是标题原文；正文里的 id 是后端压过标点、空格的那个。不在这里照算一遍压法，
 * 拿原文到本篇的小节里对，对上了就把地址换成真正的锚点，路由会接着滚过去。
 */
watch([doc, () => route.hash], () => {
  const want = route.hash.slice(1)
  const sections = doc.value?.sections ?? []
  if (loading.value || !want || sections.some((s) => s.anchor === want)) return
  const hit = sections.find((s) => plainHeading(s.heading) === plainHeading(want))
  if (hit) void router.replace({ query: route.query, hash: `#${hit.anchor}` })
})

// ── 划词反馈 ──
// 正文里选中一段：桌面上在选区下方浮一颗「反馈这段」，点了打开反馈对话框并预填引文与小节；
// 手机上不浮（系统的选区菜单占着那块地方），走「⋯」→「反馈问题」，10 秒内的选区照样预填（stores/feedback）。
// 键盘用户也走「⋯」：浮钮跟着选区走，不是一个稳定的 Tab 落点，菜单里那一项才是常规入口。

const feedback = useFeedback()
const nav = useNav()
const wbOn = computed(() => writebackOn(store.session))
const bodyEl = ref<HTMLElement | null>(null)
const pick = ref<(Prefill & { top: number; left: number }) | null>(null)
const docDir = computed(() => (doc.value ? dirOf(doc.value.provenance.path) || '.' : '.'))
/** 「缺了什么」挂在哪个目录的候选：侧栏清单里看得见的目录。 */
const visibleDirs = computed(() => [...new Set(nav.docs.map((d) => d.dir || '.'))].sort())

/** 浮钮约 110px 宽：贴着选区左下角，别出视口右边。 */
const PICK_W = 120

function readSelection() {
  if (!wbOn.value) {
    pick.value = null
    return
  }
  const sel = window.getSelection()
  const got = pickFrom(sel, bodyEl.value)
  if (!got || !sel) {
    pick.value = null
    return
  }
  feedback.noteSelection(basename.value, got)
  // jsdom 没有 Range.getBoundingClientRect：可选调用兜住，测试里浮钮落在 0, 0
  const rect = sel.getRangeAt(0).getBoundingClientRect?.()
  pick.value = {
    ...got,
    top: rect ? Math.round(rect.bottom + 8) : 0,
    left: rect ? Math.round(Math.min(Math.max(rect.left, 8), window.innerWidth - PICK_W)) : 0,
  }
}

/**
 * 拖选时 selectionchange 一秒几十次，pickFrom 每次都要取全文、比对全部标题：合并到下一帧只算一次。
 * vitest 的 jsdom 开着 pretendToBeVisual，有 requestAnimationFrame；万一没有就退到 16ms 的定时器。
 */
const nextFrame: (cb: () => void) => number =
  typeof window.requestAnimationFrame === 'function'
    ? (cb) => window.requestAnimationFrame(() => cb())
    : (cb) => window.setTimeout(cb, 16)
const cancelFrame: (id: number) => void =
  typeof window.cancelAnimationFrame === 'function'
    ? (id) => window.cancelAnimationFrame(id)
    : (id) => window.clearTimeout(id)
let pickFrame: number | null = null

function onSelectionChange() {
  if (pickFrame !== null) return
  pickFrame = nextFrame(() => {
    pickFrame = null
    readSelection()
  })
}

function onPickScroll() {
  if (pick.value) readSelection()
}

function onPickKey(event: KeyboardEvent) {
  if (event.key === 'Escape' && pick.value) pick.value = null
}

function askPick() {
  const p = pick.value
  if (!p) return
  feedback.ask(basename.value, { quote: p.quote, section: p.section, truncated: p.truncated })
  pick.value = null
}

watch(
  [basename, wbOn],
  ([b, on]) => {
    if (on && b) void feedback.load(b)
  },
  { immediate: true },
)

// ── 右栏「关联」：反链 / 出链 / 同侪三选一，每栏默认 7 条 ──

type RelTab = 'backlinks' | 'outgoing' | 'siblings'
const tab = ref<RelTab>('backlinks')
const expanded = ref(false)

const tabs = computed(() => [
  { value: 'backlinks', label: '反链', count: related.value?.backlinks.length ?? 0 },
  { value: 'outgoing', label: '出链', count: related.value?.outgoing.length ?? 0 },
  { value: 'siblings', label: '同侪', count: related.value?.siblings.length ?? 0 },
])
const relList = computed<DocSummary[]>(() => related.value?.[tab.value] ?? [])
const clipped = computed(() => clipList(relList.value, expanded.value))

function selectTab(value: string) {
  tab.value = value as RelTab
  expanded.value = false
}

// ── 手机（≤900px）：右栏收起，底部一条「大纲 / 反链 N / 问这篇」，大纲与关联从底部弹出 ──
// 弹层就是右栏本身（挂上 .sheet、只显示点开的那一块），不另复制一份大纲与关联列表。它是模态的：
// 焦点进弹层头部的「关闭」、Tab 在里面绕圈，Esc、「关闭」、点遮罩都收起，焦点还给打开它的那颗键。

type Sheet = 'outline' | 'related'
const sheet = ref<Sheet | null>(null)
const railEl = ref<HTMLElement | null>(null)
let sheetOpener: HTMLElement | null = null

async function openSheet(which: Sheet) {
  sheetOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
  sheet.value = which
  await nextTick()
  railEl.value?.querySelector<HTMLElement>('.sheethead button')?.focus()
}

function closeSheet() {
  if (!sheet.value) return
  const which = sheet.value
  sheet.value = null
  const back = sheetOpener
  sheetOpener = null
  // iOS / macOS Safari 点按不聚焦按钮，记下的打开者常是 <body>：后备先是对应的操作栏键，再是汉堡键。
  void nextTick(() =>
    restoreFocus([
      back,
      document.querySelector<HTMLElement>(`.docbar [data-sheet="${which}"]`),
      document.querySelector<HTMLElement>('.topbar .menu'),
    ]),
  )
}

/** 操作栏上的「反链 N」：页签切回反链再弹。 */
function openRelated() {
  selectTab('backlinks')
  void openSheet('related')
}

/**
 * 弹层开着时挂在 document 上，不挂在右栏上：点了弹层里不可聚焦的地方（标题、列表空白），焦点落到
 * <body>，挂在右栏上的监听就收不到这一下 Esc / Tab——Esc 关不掉、Tab 走回被遮罩盖住的正文。
 */
function onSheetKeydown(event: KeyboardEvent) {
  if (!sheet.value || !railEl.value) return
  if (event.key === 'Escape') {
    if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return
    event.preventDefault()
    closeSheet()
    return
  }
  trapTab(event, railEl.value)
}
watch(sheet, (now) => {
  if (now) document.addEventListener('keydown', onSheetKeydown)
  else document.removeEventListener('keydown', onSheetKeydown)
})

/**
 * 弹层里点了大纲的一节：锚点照常跳（浏览器处理 #锚点），弹层收起。焦点不还给「大纲」键：片段导航自己
 * 会把焦点挪走（顺序导航的起点落到那一节），这里还了也会被它盖掉；下一次 Tab 从那一节接着走，比回到底栏顺。
 */
function onOutlinePick() {
  if (!sheet.value) return
  sheet.value = null
  sheetOpener = null
}

function isPhone(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 900px)').matches
}

/** 元信息行的「N 条反链」：桌面上是锚点、跳到右栏；手机上右栏藏着跳不过去，改开关联弹层。 */
function onBacklinkChip(event: MouseEvent) {
  selectTab('backlinks')
  if (!isPhone()) return
  event.preventDefault()
  void openSheet('related')
}

/** 「问这篇」：问答抽屉照旧就这一篇提问；焦点进出由 AgentDrawer 自己管。 */
function askThis() {
  agent.drawerOpen = true
}

// 换了一篇文档：回到反链、收起「查看全部」、关掉手机弹层、收起划词浮钮与别篇的反馈对话框。
watch(basename, () => {
  selectTab('backlinks')
  sheet.value = null
  sheetOpener = null
  pick.value = null
  if (feedback.request && feedback.request.basename !== basename.value) feedback.close()
})

// ── 大纲的当前节：滚动联动 ──

/** 判定线：顶栏 56px 往下一点，和路由 hash 滚动的 top: 70 对齐。 */
const SPY_LINE = 90
const active = ref<string | null>(null)
let frame = 0

function measure() {
  frame = 0
  const heads = outline.value.map((s) => ({
    anchor: s.anchor,
    top: document.getElementById(s.anchor)?.getBoundingClientRect().top ?? Infinity,
  }))
  const room = document.documentElement.scrollHeight - window.innerHeight
  // 页面本来就不够一屏时不算「滚到底」，否则短文档永远高亮最后一节。
  const atBottom = room > 2 && window.scrollY >= room - 2
  active.value = activeSection(heads, SPY_LINE, atBottom)
}

function onScroll() {
  if (!frame) frame = requestAnimationFrame(measure)
}

/**
 * 当前节变了：它要是在右栏（吸顶、自己滚）的可视范围外，右栏自己滚过去，页面不动。
 * 右栏不滚的宽度（≤1180px 排在正文下面，盒子没有溢出）与手机弹层打开时不管。
 */
watch(active, async () => {
  await nextTick()
  const box = railEl.value
  const on = box?.querySelector<HTMLElement>('.outline a.on')
  if (!box || !on || sheet.value || box.scrollHeight <= box.clientHeight) return
  const next = scrollToShow(box.scrollTop, box.clientHeight, on.offsetTop, on.offsetHeight)
  if (next !== null) box.scrollTop = next
})

watch(outline, async () => {
  await nextTick()
  measure()
})

// 弹层开着时把窗口拉宽过桌面断点（拉宽、平板旋转、分屏）也该收起（I1，同 AppShell 的 F6b）：
// 不然桌面上还留着 dialog 语义、Tab 陷阱与被让路的 Esc。不还焦点：桌面上没有「打开它的键」可还。
let desktopQuery: MediaQueryList | null = null
function onDesktopChange(event: MediaQueryListEvent) {
  if (!event.matches) return
  sheet.value = null
  sheetOpener = null
}
onMounted(() => {
  window.addEventListener('scroll', onScroll, { passive: true })
  document.addEventListener('selectionchange', onSelectionChange)
  window.addEventListener('scroll', onPickScroll, { passive: true })
  window.addEventListener('keydown', onPickKey)
  if (typeof window.matchMedia === 'function') {
    desktopQuery = window.matchMedia('(min-width: 901px)')
    desktopQuery?.addEventListener?.('change', onDesktopChange)
  }
})
onBeforeUnmount(() => {
  document.removeEventListener('selectionchange', onSelectionChange)
  if (pickFrame !== null) cancelFrame(pickFrame)
  window.removeEventListener('scroll', onPickScroll)
  window.removeEventListener('keydown', onPickKey)
  desktopQuery?.removeEventListener?.('change', onDesktopChange)
  document.removeEventListener('keydown', onSheetKeydown)
  window.removeEventListener('scroll', onScroll)
  if (frame) cancelAnimationFrame(frame)
})
</script>

<template>
  <AsyncBlock :loading="loading" :error="error" :rows="10" @retry="reload">
    <div v-if="doc" class="docpage">
      <article class="doc">
        <header class="dochead">
          <h1 class="doc-title">{{ doc.title }}</h1>
          <p class="doc-path mono">{{ doc.provenance.path }}</p>
          <ul class="meta">
            <li v-if="doc.provenance.evidence || evidenceInUse()"><EvidenceBadge :provenance="doc.provenance" compact /></li>
            <li v-if="doc.changed ?? doc.provenance.updated">更新于 {{ doc.changed ?? doc.provenance.updated }}</li>
            <li><RouterLink :to="zoneLink(doc.zone)">{{ zoneLabel(doc.zone) }}</RouterLink></li>
            <li v-if="doc.service">
              <RouterLink :to="`/service/${doc.service}`" title="服务">{{ doc.service }}</RouterLink>
            </li>
            <li v-if="related">
              <a href="#doc-related" @click="onBacklinkChip">{{ related.backlinks.length }} 条反链</a>
            </li>
          </ul>
        </header>

        <BaselineCard
          :provenance="doc.provenance"
          :frontmatter="doc.frontmatter"
          :stale-days="staleDays"
        />

        <!-- 划词反馈只认落在这一块里的选区：从正文拖到右栏、页头的不算。 -->
        <div ref="bodyEl" class="bodywrap">
          <DocBody :html="bodyHtml" />
        </div>

        <section v-if="docBroken.length" class="broken">
          <h2>本篇断链 {{ docBroken.length }} 处</h2>
          <ul>
            <li v-for="b in docBroken" :key="`${b.line}-${b.target}`">
              第 {{ b.line }} 行 → <code>{{ brokenTarget(b.target, b.form) }}</code>
            </li>
          </ul>
          <p class="hint">断链不会跳到猜的地方。改正链接，或补上那篇文档。</p>
        </section>
      </article>

      <!-- 手机弹层的遮罩：点了收起。 -->
      <div v-if="sheet" class="sheetscrim" aria-hidden="true" @click="closeSheet" />

      <aside
        ref="railEl"
        class="rail"
        :class="sheet ? ['sheet', `sheet-${sheet}`] : undefined"
      >
        <!-- <aside> 不许挂 dialog 角色：弹层的对话框语义放在里面这一层。 -->
        <div
          class="railbody"
          :role="sheet ? 'dialog' : undefined"
          :aria-modal="sheet ? 'true' : undefined"
          :aria-label="sheet ? (sheet === 'outline' ? '大纲' : '关联') : undefined"
        >
          <header v-if="sheet" class="sheethead">
            <h2>{{ sheet === 'outline' ? '大纲' : '关联' }}</h2>
            <button type="button" class="ghost icon" aria-label="关闭" title="关闭" @click="closeSheet">
              <X :size="18" aria-hidden="true" />
            </button>
          </header>

          <section v-if="outline.length" class="railsec outlinesec">
            <h2 class="section-label">大纲</h2>
            <ul class="outline">
              <li v-for="s in outline" :key="s.anchor + s.line" :class="`lvl-${s.level}`">
                <a
                  :href="`#${s.anchor}`"
                  :class="{ on: s.anchor === active }"
                  :aria-current="s.anchor === active ? 'location' : undefined"
                  @click="onOutlinePick"
                >{{ plainHeading(s.heading) }}</a>
              </li>
            </ul>
          </section>

          <section id="doc-related" class="railsec">
            <h2 class="section-label">关联</h2>
            <Segmented
              :options="tabs"
              :model-value="tab"
              label="关联文档"
              panel="doc-related-list"
              @update:model-value="selectTab"
            />
            <!-- 页签配对的面板：列表与「查看全部」随反链 / 出链 / 同侪换。 -->
            <div id="doc-related-list" role="tabpanel" :aria-labelledby="tabId('doc-related-list', tab)">
              <ul class="rellist">
                <li v-for="r in clipped.shown" :key="r.basename">
                  <RouterLink :to="`/doc/${r.basename}`" :title="r.title">
                    <span>{{ r.title }}</span>
                  </RouterLink>
                </li>
                <li v-if="!relList.length" class="empty">无</li>
              </ul>
              <button v-if="clipped.hidden" type="button" class="ghost small more" @click="expanded = true">
                查看全部 {{ relList.length }} 条
              </button>
            </div>
          </section>

          <RouterLink class="graphbtn" :to="{ name: 'graph', query: { scope: 'local', key: doc.basename } }">
            <Waypoints :size="15" aria-hidden="true" />看局部关系图
          </RouterLink>
        </div>
      </aside>

      <!-- 手机底部操作栏：桌面上不显示。 -->
      <nav class="docbar" aria-label="本篇">
        <button type="button" data-sheet="outline" :disabled="!outline.length" @click="openSheet('outline')">
          <List :size="17" aria-hidden="true" />大纲
        </button>
        <button type="button" data-sheet="related" @click="openRelated">
          <Link2 :size="17" aria-hidden="true" />反链 {{ related?.backlinks.length ?? 0 }}
        </button>
        <button type="button" @click="askThis">
          <MessageCircle :size="17" aria-hidden="true" />问这篇
        </button>
      </nav>

      <!-- mousedown.prevent：点它不丢选区。手机上由样式藏起来。 -->
      <button
        v-if="pick"
        type="button"
        class="primary small pickbtn"
        :style="{ top: `${pick.top}px`, left: `${pick.left}px` }"
        @mousedown.prevent
        @click="askPick"
      >
        <MessageSquareWarning :size="14" aria-hidden="true" />反馈这段
      </button>

      <ContributeDialog
        v-if="wbOn && doc"
        :open="feedback.request?.basename === doc.basename"
        :basename="doc.basename"
        :title="doc.title"
        :dir="docDir"
        :prefill="feedback.request?.prefill ?? null"
        :open-items="feedback.openFor(doc.basename)"
        :dirs="visibleDirs"
        @close="feedback.close()"
        @submitted="feedback.load(doc.basename)"
      />
    </div>
  </AsyncBlock>
</template>

<style scoped>
/* 正文 800 + 右栏 220；宽屏上两栏作为一组居中，不靠左摊开、右边空一大片。 */
.docpage {
  display: grid;
  justify-content: center;
  grid-template-columns: minmax(0, 800px) 220px;
  gap: 4.5rem;
  align-items: start;
  padding-top: 0.75rem;
}
/* 超宽屏：正文列跟 DocBody 的 1000px 对齐，右栏放到 280px。 */
@media (min-width: 2200px) {
  .docpage {
    grid-template-columns: minmax(0, 1000px) 280px;
  }
}
.doc {
  min-width: 0;
}

.doc-title {
  margin: 0;
  font-size: 30px;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.doc-path {
  margin: 0.35rem 0 0;
  color: var(--fg-dim);
  font-size: 0.8125rem;
  overflow-wrap: anywhere;
}
/* 依据、日期、分区、服务、反链：一行安静的小字，不用一排胶囊。 */
.meta {
  list-style: none;
  margin: 0.7rem 0 0;
  padding: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.2rem 1.15rem;
  color: var(--fg-dim);
  font-size: 0.875rem;
}
.meta a {
  color: inherit;
}
.meta a:hover {
  color: var(--accent);
  text-decoration: none;
}
.meta :deep(.evd) {
  font-size: inherit;
}
.dochead {
  margin-bottom: 1.6rem;
}

.broken {
  border-radius: 14px;
  padding: 0.3rem 1.25rem 1rem;
  background: var(--bad-bg);
  margin-top: 2.4rem;
}
.broken h2 {
  color: var(--bad);
  border: 0;
  font-size: 0.95rem;
}

.rail {
  position: sticky;
  top: calc(var(--top-offset) + 1.75rem);
  /* 底下让出接入球那一角（--fab-clear，P4）：吸顶的右栏滚不走，球会一直压着它最后几行。 */
  max-height: calc(var(--page-h) - 2rem - var(--fab-clear));
  overflow-y: auto;
  /* overflow-y: auto 会把 overflow-x 联动成 auto——大纲里没空格的长标题
     一撑宽就出横向滚动条。这里补一道保险，横向永远裁掉。 */
  overflow-x: hidden;
  padding-bottom: 1rem;
  font-size: 0.875rem;
}
.railsec + .railsec {
  margin-top: 1.6rem;
}
.rail h2 {
  margin: 0 0 0.5rem;
}

/* 大纲：一列安静的小字，当前节变蓝。 */
.outline {
  list-style: none;
  margin: 0;
  padding: 0;
}
.outline a {
  display: block;
  padding: 0.24rem 0;
  color: var(--fg-mid);
  line-height: 1.5;
  /* 没空格的长标题（如「（crm/activitytemplate/list/simple…」）不然会把
     sticky 的 .rail 撑宽，连带出横向滚动条。 */
  overflow-wrap: anywhere;
}
.outline a:hover {
  color: var(--accent);
  text-decoration: none;
}
.outline a.on {
  color: var(--accent);
  font-weight: 500;
}
.outline .lvl-3 a {
  padding-left: 0.85rem;
}
.outline .lvl-4 a {
  padding-left: 1.7rem;
}

/* 分段控件在右栏里铺满，三项等宽。 */
.rail :deep(.seg) {
  display: flex;
}
.rail :deep(.segbtn) {
  flex: 1;
  padding: 0;
  white-space: nowrap;
}

.rellist {
  list-style: none;
  margin: 0.55rem 0 0;
  padding: 0;
}
.rellist a {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  padding: 0.26rem 0;
  color: var(--fg-mid);
}
.rellist a:hover {
  color: var(--accent);
  text-decoration: none;
}
/* 每项单行，放不下就省略，全名在 title 里。 */
.rellist span {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.rellist .empty {
  padding: 0.26rem 0;
}
.more {
  margin: 0.3rem 0 0;
  color: var(--link);
}
.graphbtn {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  margin-top: 1.5rem;
  color: var(--fg-mid);
}
.graphbtn:hover {
  color: var(--accent);
  text-decoration: none;
}
/* 右栏是个滚动盒子（overflow-y: auto 连带 overflow-x）：全站往外扩 2px 的焦点环左右两边会被它裁掉
   ，右栏里的一律往里收。分段控件的按钮是 Segmented 的元素，要 :deep。 */
.rail a:focus-visible,
.rail button:focus-visible,
.rail :deep(.segbtn:focus-visible) {
  outline-offset: -2px;
}

/* 手机操作栏与弹层的零件：桌面上不显示。 */
.docbar,
.sheetscrim {
  display: none;
}

@media (max-width: 1180px) {
  .docpage {
    grid-template-columns: minmax(0, 1fr);
    gap: 1.5rem;
  }
  .rail {
    position: static;
    max-height: none;
    border-top: 1px solid var(--line);
    padding-top: 1.2rem;
  }
}

/* ── 手机（≤900px）：右栏收起，底部操作栏 + 从底部弹出的大纲 / 关联 ── */
@media (max-width: 900px) {
  /* 最后一行别被贴底的操作栏压住：操作栏连同离底边的 12px 约 66px，内容区自己只留了 4rem。 */
  .docpage {
    padding-bottom: 1.5rem;
  }
  .rail {
    display: none;
  }
  .docbar {
    position: fixed;
    left: 0.75rem;
    right: 0.75rem;
    bottom: calc(0.75rem + env(safe-area-inset-bottom, 0px));
    z-index: 35;
    display: flex;
    gap: 0.25rem;
    padding: 0.3rem;
    border-radius: var(--r-lg);
    background: var(--surface);
    box-shadow: var(--shadow-lg);
  }
  .docbar button {
    flex: 1;
    min-width: 0;
    height: 44px;
    border: 0;
    background: none;
    color: var(--fg-mid);
    font-size: 0.86rem;
  }
  .docbar button:hover:not(:disabled) {
    background: var(--hover);
    color: var(--fg);
  }
  .sheetscrim {
    position: fixed;
    inset: 0;
    z-index: 50;
    display: block;
    /* 与导航抽屉的遮罩同一个值（AppShell 的 .scrim）。 */
    background: rgb(20 38 56 / 0.32);
  }
  .rail.sheet {
    position: fixed;
    top: auto;
    left: 0;
    right: 0;
    bottom: 0;
    z-index: 51;
    display: block;
    max-height: 72vh;
    max-height: 72dvh;
    overflow-y: auto;
    overscroll-behavior: contain;
    padding: 0 1rem calc(1.2rem + env(safe-area-inset-bottom, 0px));
    border-top: 0;
    border-radius: var(--r-lg) var(--r-lg) 0 0;
    background: var(--surface);
    box-shadow: var(--shadow-lg);
    font-size: 0.9rem;
  }
  .rail.sheet .sheethead {
    position: sticky;
    top: 0;
    z-index: 1;
    display: flex;
    align-items: center;
    justify-content: space-between;
    margin: 0 -1rem 0.5rem;
    padding: 0.4rem 0.5rem 0.4rem 1rem;
    border-bottom: 1px solid var(--line);
    background: var(--surface);
  }
  .rail.sheet .sheethead h2 {
    margin: 0;
    font-size: 0.95rem;
  }
  /* 弹层里只放点开的那一块，小节标题由弹层头部代替。 */
  .rail.sheet .railsec > .section-label {
    display: none;
  }
  .rail.sheet-outline #doc-related,
  .rail.sheet-outline .graphbtn,
  .rail.sheet-related .outlinesec {
    display: none;
  }
  .rail.sheet .railsec + .railsec {
    margin-top: 0;
  }
  /* 手指点：大纲与关联的每一行 40px。 */
  .rail.sheet .outline a,
  .rail.sheet .rellist a {
    display: flex;
    align-items: center;
    min-height: 40px;
  }
}

@media (max-width: 640px) {
  .doc-title {
    font-size: 26px;
  }
}

/* 划词的浮钮：贴着选区、浮层阴影；手机上不浮，入口走「⋯」。 */
.pickbtn {
  position: fixed;
  z-index: 45;
  box-shadow: var(--shadow-lg);
}
@media (max-width: 900px) {
  .pickbtn {
    display: none;
  }
}
</style>
