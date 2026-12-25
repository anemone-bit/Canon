<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { copyText } from '../lib/clipboard'
import {
  COPIED_LABEL,
  COPY_FAILED_LABEL,
  COPY_LABEL,
  codeFor,
  enhanceDocBody,
} from '../lib/docEnhance'
import { currentScheme, onSchemeChange } from '../lib/theme'

const props = defineProps<{ html: string }>()
const router = useRouter()
const host = ref<HTMLElement | null>(null)

/** 复制完按钮上的字停一会儿再换回来，和问答消息里的复制按钮一个节奏。 */
async function copyCode(button: HTMLElement) {
  const text = codeFor(button)
  if (text === null) return
  const ok = await copyText(text)
  button.textContent = ok ? COPIED_LABEL : COPY_FAILED_LABEL
  window.setTimeout(
    () => {
      button.textContent = COPY_LABEL
    },
    ok ? 1400 : 2200,
  )
}

/**
 * 正文里的点击统一在这里接。
 *
 * 站内链接由后端生成（`/doc/...`、`/dir/...`），劫下来走前端路由，免得每点一个
 * wikilink 就整页刷新；外链与 `/asset/` 一律放行。代码块的复制按钮是后加工插进来的
 * （lib/docEnhance），也委托在这里——v-html 一换内容，挂在旧按钮上的监听就跟着丢了。
 */
function intercept(event: MouseEvent) {
  if (event.defaultPrevented || event.button !== 0) return
  const target = event.target as HTMLElement | null
  const copy = target?.closest<HTMLElement>('button.code-copy')
  if (copy) {
    void copyCode(copy)
    return
  }
  if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  const anchor = target?.closest('a')
  if (!anchor) return
  const href = anchor.getAttribute('href')
  if (!href || !href.startsWith('/')) return
  if (href.startsWith('/asset/') || href.startsWith('/api/') || href.startsWith('/static/')) return
  if (anchor.hasAttribute('download') || anchor.target === '_blank') return
  event.preventDefault()
  void router.push(href)
}

/**
 * mermaid 一个人就快 1 MB，只有真出现代码块时才去下它。
 * 主题跟着深浅色走：neutral 是深色线条与字，落在深色底上几乎看不见，深色下换 mermaid 自带的 dark。
 */
async function renderMermaid() {
  const blocks = host.value?.querySelectorAll<HTMLElement>('pre.mermaid')
  if (!blocks || !blocks.length) return
  // 画之前记下源码：mermaid 画完就把块里的源码换成了 svg，切深浅色时要拿它重画。
  for (const block of blocks) block.dataset.source ??= block.textContent ?? ''
  const mermaid = (await import('mermaid')).default
  mermaid.initialize({
    startOnLoad: false,
    securityLevel: 'strict',
    theme: currentScheme() === 'dark' ? 'dark' : 'neutral',
    // 不关掉的话，写错的图会被它换成一张英文的「Syntax error」炸弹图
    suppressErrorRendering: true,
  })
  try {
    // 画过的块（带 data-processed）mermaid 自己会跳过
    await mermaid.run({ nodes: Array.from(blocks) })
  } catch {
    // 哪张没画出来看下面：它把能画的都画完才抛，抛的只是第一张的错。
  }
  for (const block of blocks) if (!block.querySelector('svg')) showSource(block)
}

/** 画不出来的图把源码放回来（mermaid 动手前先把块清空了）并说一句——比一个空洞诚实。 */
function showSource(block: HTMLElement) {
  block.textContent = block.dataset.source ?? ''
  const note = document.createElement('p')
  note.className = 'mermaid-failed'
  note.textContent = '这张图没画出来，多半是语法有误。下面是它的源码。'
  block.before(note)
}

/** 切深浅色（侧栏外观开关，或跟随系统时系统切了）：画好的图换回源码，按新主题重画。 */
async function redrawMermaid() {
  const drawn = host.value?.querySelectorAll<HTMLElement>('pre.mermaid[data-source]')
  if (!drawn || !drawn.length) return
  host.value?.querySelectorAll('.mermaid-failed').forEach((note) => note.remove())
  for (const block of drawn) {
    block.removeAttribute('data-processed')
    block.textContent = block.dataset.source ?? ''
  }
  await renderMermaid()
}
let stopScheme: (() => void) | null = null

/** 一遍画完再画下一遍：还没画完就切深浅色，两遍抢同一块，会在画好的图上留一句「没画出来」。 */
let drawing: Promise<void> = Promise.resolve()
function inTurn(draw: () => Promise<void>): Promise<void> {
  return (drawing = drawing.then(draw, draw))
}

async function afterRender() {
  if (host.value) enhanceDocBody(host.value)
  await inTurn(renderMermaid)
}

onMounted(async () => {
  stopScheme = onSchemeChange(() => void inTurn(redrawMermaid))
  await nextTick()
  await afterRender()
})
onBeforeUnmount(() => stopScheme?.())
watch(
  () => props.html,
  async () => {
    await nextTick()
    await afterRender()
  },
)
</script>

<template>
  <!-- eslint-disable-next-line vue/no-v-html -- HTML 由后端 markdown-it 生成（html 选项关着、不出原始标签）：知识库文档来自知识库，技能区的 SKILL.md 是上传者写的、后端渲染时图片只出 alt 文字 -->
  <div ref="host" class="doc-body" @click="intercept" v-html="html" />
</template>

<style>
/* 正文样式必须是非 scoped：v-html 插进来的节点带不上 scope 属性。 */

/* 阅读排版：16px / 1.9、最宽 800px，约 50 个汉字一行。 */
.doc-body {
  max-width: 800px;
  font-size: 16px;
  line-height: 1.9;
  /* 正文里偶尔有一长串没有空格的中英混排（如「（法币/othercard/usdt/...）」），
     默认 overflow-wrap: normal 不会在里面断行，手机宽度下会把整页撑出横向滚动。 */
  overflow-wrap: break-word;
}
/* base.css 宽屏整体放大一档，正文跟着放一档。 */
@media (min-width: 1500px) {
  .doc-body {
    font-size: 17px;
  }
}
/* 超宽屏（≥2200px）再放大一档，正文跟着放宽，一行的字数差不多。 */
@media (min-width: 2200px) {
  .doc-body {
    max-width: 1000px;
    font-size: 19px;
  }
}

.doc-body :is(h1, h2, h3, h4) {
  line-height: 1.35;
  /* 顶栏是吸顶的：点大纲跳过来，标题别被它压住。 */
  scroll-margin-top: calc(var(--top-offset) + 1rem);
}
.doc-body h1 {
  font-size: 1.6em;
  margin: 2.2em 0 0.6em;
}
/* h2 去掉了下划线：分节靠字号与留白，不靠横线。 */
.doc-body h2 {
  font-size: 1.28em;
  margin: 2.1em 0 0.5em;
}
.doc-body h3 {
  font-size: 1.1em;
  margin: 1.7em 0 0.4em;
}
.doc-body h4 {
  font-size: 1em;
  margin: 1.4em 0 0.4em;
  color: var(--fg-mid);
}
.doc-body :is(h1, h2, h3, h4):first-child {
  margin-top: 0;
}
.doc-body p {
  margin: 0.8em 0;
}
.doc-body ul,
.doc-body ol {
  padding-left: 1.4em;
}
.doc-body li {
  margin: 0.25em 0;
}

.doc-body img.embed {
  max-width: 100%;
  border-radius: 14px;
}

/* 表格：只有行与行之间的细线；太宽时在 .tablescroll 里横着滚（外壳与「整列是数」的 class 由 lib/docEnhance 加）。 */
.doc-body .tablescroll {
  margin: 1.2rem 0;
  overflow-x: auto;
}
.doc-body table {
  border-collapse: collapse;
  width: 100%;
  font-size: 0.9375em;
  line-height: 1.7;
}
.doc-body th,
.doc-body td {
  border-bottom: 1px solid var(--line);
  padding: 0.65rem 1rem 0.65rem 0;
  text-align: left;
  vertical-align: top;
}
.doc-body th {
  color: var(--fg-dim);
  font-size: 0.93em;
  font-weight: 500;
  white-space: nowrap;
}
/* 字段名从中间断开没法认：表格里的代码不折行，放不下就整张表横着滚。 */
.doc-body td code {
  overflow-wrap: normal;
  word-break: normal;
}
.doc-body :is(th, td).num {
  text-align: right;
  font-variant-numeric: tabular-nums;
}

/* 代码块：浅蓝底，不描边，顶上一条放语言标签与复制按钮（外壳由 lib/docEnhance 包）。 */
.doc-body pre {
  background: var(--code-bg);
  border-radius: 14px;
  padding: 1.1rem 1.35rem;
  overflow-x: auto;
  color: var(--fg-mid);
  font-size: 0.845em;
  line-height: 1.8;
}
.doc-body .codeblock {
  margin: 1.2rem 0;
  border-radius: 14px;
  background: var(--code-bg);
}
.doc-body .codeblock pre {
  margin: 0;
  border-radius: 0 0 14px 14px;
  background: transparent;
  padding: 0.1rem 1.35rem 1.1rem;
}
.doc-body .codebar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  min-height: 32px;
  padding: 0.45rem 0.6rem 0 1.35rem;
}
.doc-body .codelang {
  font-family: var(--mono);
  font-size: 0.72rem;
  color: var(--fg-dim);
}
.doc-body .code-copy {
  height: 26px;
  padding: 0 0.6rem;
  border-color: transparent;
  background: transparent;
  color: var(--fg-dim);
  font-size: 0.75rem;
}
.doc-body .code-copy:hover:not(:disabled) {
  background: var(--hover);
  color: var(--fg);
}
.doc-body pre.mermaid {
  text-align: center;
  background: var(--bg-soft);
}
.doc-body .mermaid-failed {
  margin-bottom: 0.4rem;
  color: var(--fg-dim);
  font-size: 0.88rem;
}
.doc-body .mermaid-failed + pre.mermaid {
  margin-top: 0;
  text-align: left;
}

/* 引用块（文档开头的摘要多半是它）：一块浅色底。 */
.doc-body blockquote {
  margin: 1.2rem 0;
  padding: 0.85rem 1.25rem;
  border-radius: 14px;
  background: var(--bg-soft);
  color: var(--fg-mid);
}
.doc-body blockquote > :first-child {
  margin-top: 0;
}
.doc-body blockquote > :last-child {
  margin-bottom: 0;
}

/* 站内链接：字重高一档就够认，不垫底、不加图标。断链不走这里，见下。 */
.doc-body a.wikilink {
  color: var(--link);
  font-weight: 500;
}

/* 断链标红且不可点——让问题可见，而不是掩盖。 */
.doc-body .link-broken {
  color: var(--bad);
  background: var(--bad-bg);
  border-radius: var(--r-sm);
  padding: 0.08em 0.4em;
  cursor: not-allowed;
  font-size: 0.95em;
}

/* 受限角色看不见的目标：中性灰、不可点。不标红——那是权限，不是文档坏了。 */
.doc-body .link-restricted {
  color: var(--fg-dim);
  border-bottom: 1px dotted var(--fg-dim);
  cursor: not-allowed;
}

/* 「待确认」小节整节垫黄底。 */
.doc-body .unverified {
  background: var(--warn-bg);
  border-radius: 14px;
  padding: 0.4rem 1.25rem 0.9rem;
  margin: 1.4rem 0;
  color: var(--fg-mid);
}
.doc-body .unverified-note {
  font-weight: 500;
  color: var(--warn);
  margin: 0.7rem 0 0;
  font-size: 0.88rem;
}
</style>
