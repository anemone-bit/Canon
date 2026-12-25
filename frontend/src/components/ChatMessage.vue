<script setup lang="ts">
import { Check, ChevronDown, Copy, FileText, MessageCircle, MessageSquareWarning, TriangleAlert } from 'lucide-vue-next'
import { computed, ref } from 'vue'

import ContributeDialog from './contrib/ContributeDialog.vue'
import EvidenceBadge from './EvidenceBadge.vue'
import { writebackOn } from '../lib/access'
import type { ChatMessage } from '../lib/chatStore'
import { groupCitations, traceSummary } from '../lib/chatView'
import { copyText } from '../lib/clipboard'
import { dirOf } from '../lib/docPath'
import { defaultGapDir, shouldNudge, visibleDirsOf } from '../lib/gaps'
import { renderMarkdown } from '../lib/markdown'
import { staleNote } from '../lib/provenance'
import type { Provenance } from '../types'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'

/**
 * 一条问答消息。
 *
 * 用户的：右对齐的浅蓝气泡，纯文本。
 * 回答：不包气泡，直接排在底上——读的东西不装盒子；左上一个 ✦ 小瓦片认出是谁在说，
 * 旁边是能展开的工具轨迹摘要；出处是编号的页面提及胶囊；复制是常驻的幽灵小按钮。
 *
 * 答完的回答下面还有「没答上来？报个缺口」（知识缺口）：点了打开不挂文档的反馈对话框，说明预填
 * `question`——这条回答对应的用户问题原文（ChatPanel 传进来）。问题原文只在用户点了「提交」之后才离开浏览器，
 * 点开对话框本身不发任何请求。没配写回就没人审，入口不画；回答还在生成中也不画。
 */
const props = defineProps<{ message: ChatMessage; question?: string }>()

const session = useSession()
const nav = useNav()
const staleDays = computed(() => session.session?.stale_days ?? 90)

/** 引用标记在下面已经渲染成胶囊了，正文里就别再重复一遍 `[[…]]`。 */
const body = computed(() =>
  (props.message.content ?? '').replace(/\[\[([^[\]|#]+?)(?:#([^[\]]+))?\]\]/g, (_m, name, sec) =>
    sec ? `「${name} · ${sec}」` : `「${name}」`,
  ),
)

/** 模型回答是 markdown。渲染在 `lib/markdown.ts`，那里连转义带地址白名单一起做了。 */
const html = computed(() => renderMarkdown(body.value))

/** 还在跑的那个工具。流式过程中把它显出来，别让人对着「思考中…」猜。 */
const running = computed(() => props.message.calls?.find((c) => c.state === 'start')?.name ?? null)

/** 轨迹折起来时那行：「检索 N 次 · 读了 N 篇」（口径见 lib/chatView.ts）。 */
const summary = computed(() => traceSummary(props.message.calls))

/** 出处按篇合并并编号——一篇只占一条（lib/chatView.ts）。 */
const cites = computed(() => groupCitations(props.message.citations))

const copied = ref(false)
let timer: ReturnType<typeof setTimeout> | null = null

/** 复制**原始 markdown**，不是渲染后的 HTML——粘到别处还能接着当 markdown 用。 */
async function copy() {
  const ok = await copyText(props.message.content ?? '')
  copied.value = ok
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => (copied.value = false), ok ? 1400 : 2200)
}

function prov(citation: { provenance: Record<string, unknown> }): Provenance {
  return citation.provenance as unknown as Provenance
}

function docHref(basename: string, section: string | null): string {
  const path = basename.split('/').map(encodeURIComponent).join('/')
  return section ? `/doc/${path}#${encodeURIComponent(section)}` : `/doc/${path}`
}

function citeTitle(c: { basename: string; sections: string[] }): string {
  return c.sections.length === 1 ? `${c.basename} · ${c.sections[0]}` : c.basename
}

// ── 报缺口 ──

const canReport = computed(
  () => props.message.role === 'assistant' && !props.message.pending && writebackOn(session.session),
)

/** 这一轮调过几次工具（calls 是每条回答自己的工具记录，不含续聊带回来的指针）。 */
const toolCalls = computed(() => props.message.calls?.length ?? 0)

/**
 * 浏览器侧的网络 / 传输失败（agent store 给 fallback 打的 transport 标记）：回答没写完，但不是库里缺内容。
 * 旧会话里没有这个标记，fallback 一律当服务端的降级——行为与以前一致。
 */
const transportFailed = computed(() => props.message.fallback?.transport === true)

/**
 * 四种没答好的信号任一成立，入口就亮成提示条（lib/gaps.ts 的 shouldNudge）。sources = 这条回答真有出处的篇数；
 * 「没有出处」要这一轮真去查过才算数——寒暄、反问这类压根没调工具的回答不会亮。传输失败不算降级。
 */
const nudge = computed(() =>
  shouldNudge({
    sources: cites.value.length,
    toolCalls: toolCalls.value,
    unsourced: (props.message.unsourced?.length ?? 0) > 0,
    stop: props.message.stop ?? null,
    degraded: !!props.message.fallback && !transportFailed.value,
    interrupted: transportFailed.value,
  }),
)

/**
 * 查了、一篇出处都没有、也没降级：说「没找到依据」；其余几种（没查过却有对不上的引用、步数用尽、降级……）
 * 说得含糊一点，不冤枉库——没去查的回答不能说「库里没有」。
 */
const nudgeText = computed(() =>
  toolCalls.value > 0 && cites.value.length === 0 && !props.message.fallback
    ? '这次没在库里找到依据。可以报个缺口，让维护的人知道缺了什么。'
    : '这次的回答不一定靠得住。要是库里其实缺这部分内容，可以报个缺口，让维护的人知道缺了什么。',
)

/** 这轮回答引用 / 命中的文档所在目录，一篇算一次（一篇引了好几节不算好几票）。降级时已检索到的结果也算命中。 */
function sourceDirs(): string[] {
  const paths = new Map<string, unknown>()
  for (const c of cites.value) paths.set(c.basename, c.provenance.path)
  for (const hit of (props.message.fallback?.results ?? []) as { basename?: unknown; provenance?: { path?: unknown } }[]) {
    if (typeof hit.basename === 'string' && !paths.has(hit.basename)) paths.set(hit.basename, hit.provenance?.path)
  }
  return [...paths.values()].filter((p): p is string => typeof p === 'string' && p !== '').map(dirOf)
}

const reporting = ref(false)
const gapDir = ref('.')
const dirs = computed(() => visibleDirsOf(nav.docs))
const prefill = computed(() => ({ description: props.question ?? '' }))
const NO_ITEMS: never[] = []

/** 只读侧栏已经拉好的文档清单（与文档页同一做法），点开这一下不新增任何请求；没拉到时候选目录只有根目录。 */
function openReport() {
  gapDir.value = defaultGapDir(sourceDirs(), dirs.value)
  reporting.value = true
}
</script>

<template>
  <article class="msg" :class="message.role">
    <template v-if="message.role === 'user'">
      <div class="bubble user">{{ message.content }}</div>
      <button class="copy" type="button" :title="copied ? '已复制' : '复制'" @click="copy">
        {{ copied ? '已复制' : '复制' }}
      </button>
    </template>

    <template v-else>
      <div class="head">
        <span class="spark" aria-hidden="true"><MessageCircle :size="13" /></span>
        <!-- 工具轨迹默认折叠：它是过程，不是答案 -->
        <details v-if="message.calls?.length" class="trace" :open="message.pending">
          <summary>
            <template v-if="running">正在查 <b>{{ running }}</b>…</template>
            <template v-else>{{ summary }}</template>
            <ChevronDown class="chev" :size="13" aria-hidden="true" />
          </summary>
          <ul>
            <li v-for="(call, i) in message.calls" :key="i" :class="call.state">
              <code>{{ call.name }}</code>
              <span class="args">{{ JSON.stringify(call.args) }}</span>
              <span v-if="call.state === 'error'" class="err">{{ call.detail }}</span>
            </li>
          </ul>
        </details>
      </div>

      <!-- eslint-disable-next-line vue/no-v-html -- 见 lib/markdown.ts：不认原始标签，拼进属性的值都转义 -->
      <div v-if="body" class="bubble assistant md" :class="{ streaming: message.pending }" v-html="html" />
      <div v-else-if="message.pending" class="bubble assistant thinking">
        {{ running ? `正在查 ${running}…` : '思考中…' }}
      </div>

      <!-- 少发了、压缩过都要说出来（灰字，不打扰） -->
      <p v-if="message.trimmed" class="compacted">对话太长，前面的一部分没有发给模型。</p>
      <p v-if="message.compacted" class="compacted">
        已压缩 {{ message.compacted }} 条早期工具结果——需要时模型会重新取。
      </p>

      <!-- provider 挂了：把已经检索到的给出来，并说清这是降级 -->
      <div v-if="message.fallback" class="fallback">
        <p class="notice notice-warn has-icon why">
          <TriangleAlert :size="15" aria-hidden="true" />
          <span>模型没能回答（{{ message.fallback.reason }}）。下面是已经检索到的结果——<b>这不是回答</b>。</span>
        </p>
        <ul v-if="message.fallback.results.length">
          <li v-for="(hit, i) in message.fallback.results as any[]" :key="i">
            <RouterLink :to="docHref(hit.basename, null)">{{ hit.title || hit.basename }}</RouterLink>
            <span class="snippet">{{ hit.snippet }}</span>
          </li>
        </ul>
        <p v-else class="hint">这一轮还没来得及检索到任何东西。</p>
      </div>

      <!-- 出处：只有本轮真检索到过的才会出现在这里。编号 + 页面提及胶囊；
           依据徽章用完整形态——这里是「决定要不要引用」的地方。 -->
      <ul v-if="cites.length" class="cites" aria-label="出处">
        <li v-for="c in cites" :key="c.basename">
          <RouterLink
            class="mention"
            :to="docHref(c.basename, c.sections.length === 1 ? c.sections[0] : null)"
            :title="citeTitle(c)"
          >
            <span class="n num">{{ c.n }}</span>
            <FileText :size="12" aria-hidden="true" />
            <span class="name">{{ citeTitle(c) }}</span>
          </RouterLink>
          <span v-if="c.sections.length > 1" class="sec">{{ c.sections.length }} 处</span>
          <EvidenceBadge :provenance="prov(c)" />
          <span v-if="staleNote(prov(c), staleDays)" class="stale">{{ staleNote(prov(c), staleDays) }}</span>
        </li>
      </ul>

      <p v-if="message.unsourced?.length" class="notice notice-warn has-icon unsourced">
        <TriangleAlert :size="15" aria-hidden="true" />
        <span>下面这些出处在本轮检索里找不到，已按纯文本处理，<b>不要当成引用</b>：{{ message.unsourced.join('、') }}</span>
      </p>

      <div v-if="body && !message.pending" class="acts">
        <button class="ghost small" type="button" :title="copied ? '已复制' : '复制原文（markdown）'" @click="copy">
          <Check v-if="copied" :size="14" aria-hidden="true" />
          <Copy v-else :size="14" aria-hidden="true" />
          {{ copied ? '已复制' : '复制' }}
        </button>
      </div>

      <!-- 报缺口：没答好的回答亮成提示条，其余是一个次要按钮。对话框点开才挂上，不为每条回答都备一个。 -->
      <div v-if="canReport && nudge" class="notice has-icon gapentry nudge" role="note">
        <MessageSquareWarning :size="15" aria-hidden="true" />
        <span>{{ nudgeText }}</span>
        <button class="small" type="button" @click="openReport">没答上来？报个缺口</button>
      </div>
      <div v-else-if="canReport" class="gapentry">
        <button class="ghost small" type="button" @click="openReport">没答上来？报个缺口</button>
      </div>
      <ContributeDialog
        v-if="reporting"
        open
        basename=""
        title=""
        :dir="gapDir"
        :prefill="prefill"
        :open-items="NO_ITEMS"
        :dirs="dirs"
        hint="这段会提交给审核人，可以先改；点「提交」才会发出。"
        @close="reporting = false"
      />
    </template>
  </article>
</template>

<style scoped>
.msg {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  margin-bottom: 1.6rem;
}
.msg.user {
  align-items: flex-end;
  gap: 0.2rem;
}

/* 用户消息：右对齐的浅蓝气泡，右下角收一点，像是从右边说出来的。
   纯文本才需要 pre-wrap；回答那条是 v-html，marked 在块级标签之间留的换行符
   会被 pre-wrap 一个个渲染成可见空行。 */
.bubble.user {
  max-width: 82%;
  padding: 0.6rem 0.9rem;
  border-radius: 16px 16px 4px 16px;
  background: var(--accent-soft);
  color: var(--fg);
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

/* 用户消息的复制：平时不占视觉，鼠标进这条消息、或键盘聚焦到它才显形。 */
.copy {
  padding: 0.1rem 0.35rem;
  border: 0;
  border-radius: var(--r-sm);
  background: none;
  color: var(--fg-dim);
  font-size: 0.75rem;
  opacity: 0;
  transition: opacity 0.12s;
}
.msg:hover .copy,
.copy:focus-visible {
  opacity: 1;
}
.copy:hover:not(:disabled) {
  background: var(--hover);
  color: var(--fg);
}

/* 回答的头：✦ 小瓦片 + 轨迹摘要。瓦片不跟着轨迹走——没调工具的回答也有它，一眼认出是谁在说。 */
.head {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  min-width: 0;
}
.spark {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 22px;
  height: 22px;
  border-radius: 7px;
  background: var(--accent-soft);
  color: var(--link);
}

.trace {
  flex: 1;
  min-width: 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.trace summary {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  min-height: 22px;
  border-radius: var(--r-sm);
  cursor: pointer;
  list-style: none;
}
.trace summary::-webkit-details-marker {
  display: none;
}
.trace summary:hover {
  color: var(--fg-mid);
}
.chev {
  transition: transform 0.15s;
}
.trace[open] .chev {
  transform: rotate(180deg);
}
.trace ul {
  margin: 0.35rem 0 0;
  padding-left: 1rem;
}
.trace li {
  overflow-wrap: anywhere;
}
.trace li.error {
  color: var(--warn);
}
/* 不用 opacity 弱化：压在 --fg-dim 上再打七折就掉到 4.5:1 以下了。 */
.trace .args {
  margin-left: 0.4rem;
  color: var(--fg-dim);
}
.trace .err {
  margin-left: 0.4rem;
}

/* 回答正文不包气泡（「读的东西直接排在白底上」）。类名 .bubble.assistant.md 留着：
   base.css 里行内代码的暖红只认 .bubble.md。 */
.bubble.assistant {
  min-width: 0;
  line-height: 1.75;
  overflow-wrap: break-word;
}
.thinking {
  color: var(--fg-dim);
}
/* 超宽屏（≥2200px）：气泡与回答正文跟文档正文同一档 19px——/ask 的消息列那时放到 1200，
   19px 下约 63 个汉字一行，和文档页一样。回答里的标题
   用 em，跟着一起放大。 */
@media (min-width: 2200px) {
  .bubble.assistant,
  .bubble.user {
    font-size: 19px;
  }
}

/* 正在输出：末尾一个闪烁的方块。纯 CSS，不引库。
   挂在最后一个块级子元素上——直接给 .bubble 加 ::after 会掉到表格/代码块下面
   单起一行，看着像多了个空段落。 */
.bubble.streaming > :last-child::after {
  content: '';
  display: inline-block;
  width: 0.5em;
  height: 1em;
  margin-left: 0.15em;
  vertical-align: text-bottom;
  background: var(--accent);
  opacity: 0.75;
  animation: blink 1s steps(2, start) infinite;
}
@keyframes blink {
  50% {
    opacity: 0;
  }
}
@media (prefers-reduced-motion: reduce) {
  .bubble.streaming > :last-child::after {
    animation: none;
  }
}

/* 压缩是正常的预算行为，不是警告——灰色，一行，不打扰 */
.compacted {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
}

/* 降级与对不上的出处：警示 callout（左侧图标 + 浅色底）。图标与文字排两栏
   交给 base.css 的 .notice.has-icon，这里只收紧外边距与字号。 */
.why,
.unsourced {
  margin: 0;
  font-size: 0.85rem;
  line-height: 1.6;
}
.fallback {
  display: flex;
  flex-direction: column;
  gap: 0.45rem;
  font-size: 0.85rem;
}
.fallback ul {
  margin: 0;
  padding-left: 1.1rem;
}
.fallback .snippet {
  display: block;
  color: var(--fg-dim);
}
.fallback .hint {
  margin: 0;
}

.cites {
  list-style: none;
  margin: 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
  font-size: 0.8rem;
}
.cites li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
  min-width: 0;
}
/* 页面提及胶囊：浅蓝底 + 编号 + 文件图标 + 篇名。太长就省略，title 给全名。 */
.mention {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  min-width: 0;
  max-width: 100%;
  height: 24px;
  padding: 0 0.5rem 0 0.35rem;
  border-radius: var(--r-sm);
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.8125rem;
}
.mention:hover {
  text-decoration: none;
  background: color-mix(in srgb, var(--accent) 16%, var(--surface));
}
.mention .n {
  min-width: 1ch;
  font-weight: 600;
  text-align: center;
}
.mention .name {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.cites .sec,
.stale {
  color: var(--fg-dim);
}

/* 回答下面的操作：幽灵小按钮，常驻。往左挪半个内边距，按钮里的图标和正文左缘对齐。 */
.acts {
  display: flex;
  gap: 0.25rem;
  margin-left: -0.6rem;
}
.acts button {
  color: var(--fg-mid);
}
/* 悬停时字色和用户气泡的「复制」一样变正文色：上面那条与 base.css 的
   button:hover 特异度打平，谁赢看样式表顺序，这里写明。 */
.acts button:hover:not(:disabled) {
  color: var(--fg);
}

/* 报缺口：次要按钮和复制一样往左挪半个内边距；提示条是中性的 callout（不是错误），按钮靠右。 */
.gapentry:not(.notice) {
  margin-left: -0.6rem;
}
.gapentry:not(.notice) button {
  color: var(--fg-mid);
}
.gapentry:not(.notice) button:hover:not(:disabled) {
  color: var(--fg);
}
.gapentry.nudge {
  align-items: center;
  margin: 0;
  font-size: 0.85rem;
  line-height: 1.6;
}
.gapentry.nudge > span {
  flex: 1;
  min-width: 0;
}
.gapentry.nudge > svg {
  margin-top: 0;
}
</style>

<!--
  v-html 插进来的节点带不上 scope 属性，所以回答正文的样式必须是非 scoped 的。
  刻意不复用 DocBody 的 .doc-body：那套是给整篇文档排的，标题和段落间距都比回答
  该有的大一圈；而且它写在 DocBody.vue 里，只有那个组件被加载过才存在。
  行内代码的底色、字体、暖红字都来自 base.css（code 与 .bubble.md code），这里不再重复。
-->
<style>
.bubble.md > :first-child {
  margin-top: 0;
}
.bubble.md > :last-child {
  margin-bottom: 0;
}
.bubble.md h1,
.bubble.md h2,
.bubble.md h3,
.bubble.md h4 {
  margin: 1.1em 0 0.5em;
  line-height: 1.35;
  font-weight: 600;
  letter-spacing: -0.01em;
}
/* 用 em 不用 rem：超宽屏上正文放到 19px（上面 scoped 那段），rem 的标题会比正文还小。 */
.bubble.md h1 {
  font-size: 1.2em;
}
.bubble.md h2 {
  font-size: 1.1em;
}
.bubble.md h3,
.bubble.md h4 {
  font-size: 1em;
}
.bubble.md p {
  margin: 0.55em 0;
}
.bubble.md ul,
.bubble.md ol {
  margin: 0.55em 0;
  padding-left: 1.4em;
}
.bubble.md li {
  margin: 0.25em 0;
}
/* 代码块：暖灰底、圆角 10、不描边。 */
.bubble.md pre {
  margin: 0.7em 0;
  padding: 0.75em 0.9em;
  overflow-x: auto;
  border-radius: var(--r-card);
  background: var(--code-bg);
}
/* 模型很爱用表格，而回答那一栏是窄的——让表格自己横向滚，别把整页撑宽。 */
.bubble.md table {
  display: block;
  width: max-content;
  max-width: 100%;
  overflow-x: auto;
  border-collapse: collapse;
  margin: 0.7em 0;
  font-size: 0.9em;
}
.bubble.md th,
.bubble.md td {
  border: 1px solid var(--line);
  padding: 0.35em 0.6em;
  text-align: left;
  vertical-align: top;
}
.bubble.md th {
  background: var(--bg-soft);
  font-weight: 500;
}
/* 引用块：浅灰底 callout，和文档正文的摘要同一个样子，不再用左边竖线。 */
.bubble.md blockquote {
  margin: 0.7em 0;
  padding: 0.6em 0.9em;
  border-radius: var(--r);
  background: var(--bg-sunken);
  color: var(--fg-mid);
}
.bubble.md hr {
  border: 0;
  border-top: 1px solid var(--line);
  margin: 1em 0;
}
</style>
