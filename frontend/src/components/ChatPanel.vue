<script setup lang="ts">
import {
  ArrowDownToLine,
  ArrowUp,
  ChevronDown,
  ChevronUp,
  CircleAlert,
  FileText,
  MessageCircle,
  Plug,
  ShieldCheck,
  Square,
} from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import ChatMessage from './ChatMessage.vue'
import { DraftHistory, ReplyCursor, isNearBottom } from '../lib/chatNav'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'

/**
 * 对话面板：/ask 页与右侧抽屉共用。
 *
 * `compact` 是抽屉里那一版：空会话的标题降成 h2（页面上已经有 h1 了）、说明卡单列、
 * 输入卡不浮起来。会话状态全在 stores/agent.ts，这里只管画和人手上的几个动作。
 */
const props = defineProps<{ docContext?: string | null; compact?: boolean }>()

const agent = useAgent()
const session = useSession()
/** 模型没配的提示：admin 能直接去「系统设置」配，别人只能请管理员。 */
const isAdmin = computed(() => !!session.session?.is_admin)
const draft = ref('')
const scroller = ref<HTMLElement | null>(null)
const box = ref<HTMLTextAreaElement | null>(null)

/** 用户是不是贴在底部。只有贴着底才跟随新内容——否则他往上翻着看会被一次次拽回去。 */
const atBottom = ref(true)
const history = new DraftHistory()

agent.load()

/**
 * 只画人和 AI 的消息。
 *
 * `role: 'tool'` 那些是**指针**，是给续聊时重跑工具用的，不是给人看的
 * ——工具轨迹已经折在 AI 气泡里了。之前它们也进了循环，每条渲染成一个空的
 * `<article>`，白白占掉一截外边距，看起来就是「怎么空隙这么大」。
 */
const visible = computed(() => agent.messages.filter((m) => m.role !== 'tool'))

/** 每条消息对应的用户问题原文：它自己（用户消息）或它前面最近的一条用户消息（回答）。「报个缺口」预填的就是它。 */
const questions = computed(() => {
  let last = ''
  return visible.value.map((m) => {
    if (m.role === 'user') last = m.content ?? ''
    return last
  })
})

const empty = computed(() => agent.messages.length === 0)
const canSend = computed(() => agent.ready && !agent.streaming && draft.value.trim().length > 0)

function toBottom(smooth = false) {
  const el = scroller.value
  if (!el) return
  el.scrollTo({ top: el.scrollHeight, behavior: smooth ? 'smooth' : 'auto' })
  atBottom.value = true
}

function onScroll() {
  const bottom = isNearBottom(scroller.value)
  if (bottom && !atBottom.value) {
    // 自己滚回底部了：游标跟着松开，下次按「上一条」从最后一条重新开始
    cursor.release()
    refreshNav()
  }
  atBottom.value = bottom
}

/**
 * 跟随：内容一变高就贴回底部（前提是用户本来就在底部）。
 *
 * 用 ResizeObserver 量**真实高度**，不去 watch「最后一条消息的正文」——那条路
 * 是错的：一旦跑过工具，messages 末尾就变成 role='tool' 的指针，它的 content
 * 永远是 undefined，watcher 从此不再触发，后面的文本增量就都不跟随了。
 * 而「变高了」这件事，无论来自文本、工具轨迹、引用卡片，都算数。
 */
const content = ref<HTMLElement | null>(null)
let observer: ResizeObserver | null = null

onMounted(() => {
  if (typeof ResizeObserver === 'undefined' || !content.value) return
  observer = new ResizeObserver(() => {
    if (atBottom.value) toBottom()
  })
  observer.observe(content.value)
})
onBeforeUnmount(() => observer?.disconnect())

// 切换会话时直接落到底部，不用等 observer
watch(
  () => agent.conversation?.id,
  () => void nextTick(() => toBottom()),
)

// ── 上一条 / 下一条回复 ──────────────────────────────────────

const cursor = new ReplyCursor()
const replies = computed(() => agent.messages.filter((m) => m.role === 'assistant').length)
// 游标是个普通对象，Vue 追不到它的内部状态；按钮的禁用与否镜像到两个 ref 上。
const canPrev = ref(false)
const canNext = ref(false)

function refreshNav() {
  cursor.sync(replies.value)
  canPrev.value = cursor.canPrev
  canNext.value = cursor.canNext
}
watch(replies, refreshNav, { immediate: true })

function replyEls(): HTMLElement[] {
  const el = scroller.value
  return el ? [...el.querySelectorAll<HTMLElement>('.msg.assistant')] : []
}

function goto(target: number | 'bottom' | null) {
  if (target === null) return
  if (target === 'bottom') {
    toBottom(true)
    refreshNav()
    return
  }
  const node = replyEls()[target]
  if (node && scroller.value) {
    scroller.value.scrollTo({ top: Math.max(0, node.offsetTop - 12), behavior: 'smooth' })
  }
  refreshNav()
}

function prevReply() {
  goto(cursor.prev())
}

function nextReply() {
  goto(cursor.next())
}

// ── 发送 ────────────────────────────────────────────────────

async function submit() {
  const text = draft.value
  if (!text.trim() || agent.streaming || !agent.accepts(text)) return
  draft.value = ''
  history.reset()
  toBottom()
  await agent.send(text, props.docContext ?? undefined)
}

/** 发送与停止**同一个位置**：能发就是发送，生成中就是停止。 */
function primary() {
  if (agent.streaming) agent.stop()
  else void submit()
}

/**
 * 回车发送，Shift+Enter 换行；上下键翻自己发过的。
 *
 * 上下键只在**光标在首行/末行**时才拦——不然多行编辑时按 ↑ 想上移一行，
 * 输入框却整段被换掉，那比没这功能还糟。
 */
function onKeydown(event: KeyboardEvent) {
  // 输入法组字时的键一律不管：Chrome 标 isComposing；Safari 用回车上屏候选词的那一下 isComposing 已是
  // false、keyCode 是 229——从前这一下直接把半截话发了出去（与 token 备注框 C34 同一个坑）。
  if (event.isComposing || event.keyCode === 229) return
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    void submit()
    return
  }
  if (event.key === 'Escape' && history.browsing) {
    event.preventDefault()
    draft.value = history.down() ?? draft.value
    history.reset()
    return
  }
  const el = box.value
  if (!el || (event.key !== 'ArrowUp' && event.key !== 'ArrowDown')) return

  const before = draft.value.slice(0, el.selectionStart ?? 0)
  const after = draft.value.slice(el.selectionEnd ?? 0)
  if (event.key === 'ArrowUp' && !before.includes('\n')) {
    history.load(agent.messages.filter((m) => m.role === 'user').map((m) => m.content ?? ''))
    const found = history.up(draft.value)
    if (found !== null) {
      event.preventDefault()
      draft.value = found
      void nextTick(() => el.setSelectionRange(found.length, found.length))
    }
  } else if (event.key === 'ArrowDown' && !after.includes('\n')) {
    const found = history.down()
    if (found !== null) {
      event.preventDefault()
      draft.value = found
      void nextTick(() => el.setSelectionRange(found.length, found.length))
    }
  }
}

onBeforeUnmount(() => history.reset())
</script>

<template>
  <div class="chat" :class="{ compact, hasnav: replies > 0 }">
    <div class="viewport">
      <div ref="scroller" class="stream" @scroll.passive="onScroll">
        <div ref="content" class="content" :class="{ blank: empty }">
          <!-- 空会话：大瓦片 + 「问问知识库」+ 两张说明卡 -->
          <section v-if="empty" class="hello">
            <span class="hero" aria-hidden="true">
              <MessageCircle :size="compact ? 21 : 27" :stroke-width="1.6" />
            </span>
            <component :is="compact ? 'h2' : 'h1'" class="hello-title">问问知识库</component>
            <template v-if="agent.ready">
              <p class="lede">问一句试试。</p>
              <div class="tips">
                <div class="tip">
                  <p class="tip-title">
                    <ShieldCheck :size="16" class="ok" aria-hidden="true" />只基于知识库里已有的内容
                  </p>
                  <p>而且只包含你看得到的那部分——每条事实都给出处，检索不到就说检索不到，不会拿常识去补。</p>
                </div>
                <div class="tip">
                  <p class="tip-title">
                    <Plug :size="16" class="acc" aria-hidden="true" />要读代码、跑命令、动手改？
                  </p>
                  <p>
                    要结合库外的文档，或者让 agent 去读代码、跑命令、动手改东西，那超出这里的范围：
                    把知识库<b>作为 MCP 接进</b> Claude Code / Codex，在那边它既看得到这个库，
                    也够得着你本地的项目。<RouterLink to="/tokens">去签一枚 token</RouterLink><span
                      class="fabhint"
                    >，或者点右下角的「一键接入」球，把整段接入提示词复制走</span>。
                  </p>
                </div>
              </div>
            </template>
          </section>

          <!-- 模型没配：空会话时跟在标题下面，有旧历史时顶在最上面，消息照常画 -->
          <div v-if="!agent.ready" class="notice has-icon notready" role="note">
            <CircleAlert :size="16" aria-hidden="true" />
            <span>
              <b>服务端没有配置模型。</b>
              检索、阅读都不受影响，只是问答发不出去——<template v-if="isAdmin"
                >到<RouterLink to="/admin/settings">系统设置</RouterLink>里配置模型。</template
              ><template v-else>请管理员在「系统设置」里配置模型。</template>
            </span>
          </div>

          <ChatMessage v-for="(message, i) in visible" :key="i" :message="message" :question="questions[i]" />
        </div>
      </div>

      <!--
        三个按钮**常驻**，用禁用态表达能不能点。
        之前「回到底部」是按需出现的，它一冒出来就把上面两个顶走——连点两下
        「上一条」，第二下就落到了别的按钮上。位置固定比少画一个按钮重要。
      -->
      <nav v-if="replies" class="nav" aria-label="在回复间跳转">
        <button type="button" title="上一条回复" aria-label="上一条回复" :disabled="!canPrev" @click="prevReply">
          <ChevronUp :size="16" aria-hidden="true" />
        </button>
        <button type="button" title="下一条回复" aria-label="下一条回复" :disabled="!canNext" @click="nextReply">
          <ChevronDown :size="16" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="bottom"
          title="回到底部"
          aria-label="回到底部"
          :disabled="atBottom"
          @click="toBottom(true)"
        >
          <ArrowDownToLine :size="15" aria-hidden="true" />
        </button>
      </nav>
    </div>

    <form class="composer" @submit.prevent="primary">
      <!-- 输入卡：/ask 上浮起来（浮层阴影），抽屉里只描边。焦点画在整张卡上。 -->
      <div class="inputcard">
        <textarea
          ref="box"
          v-model="draft"
          rows="2"
          aria-label="问题"
          :disabled="!agent.ready"
          :placeholder="
            docContext
              ? `就「${docContext}」问点什么…`
              : '问点什么…（Enter 发送，Shift+Enter 换行，↑ 翻上一条）'
          "
          @keydown="onKeydown"
        />
        <div class="actions">
          <span v-if="docContext" class="ctx" :title="`已带上当前文档：${docContext}`">
            <FileText :size="12" aria-hidden="true" /><span class="ctxname">带着 {{ docContext }}</span>
          </span>
          <span v-if="agent.streaming" class="live" aria-live="polite">正在回答<i /><i /><i /></span>
          <button
            type="submit"
            class="send"
            :class="{ stop: agent.streaming }"
            :disabled="!agent.streaming && !canSend"
            :aria-label="agent.streaming ? '停止' : '发送'"
            :title="agent.streaming ? '停止' : '发送'"
          >
            <Square v-if="agent.streaming" :size="13" fill="currentColor" aria-hidden="true" />
            <ArrowUp v-else :size="18" :stroke-width="2.2" aria-hidden="true" />
          </button>
        </div>
      </div>

      <!--
        常驻一行，刻意做得很淡。放在这里而不是顶部横幅：顶上一条天天见的提示
        等于没有提示（索引落后那条就是这么被挪到页脚的）；而这句话的用处恰恰
        是在人「问了一句发现不够用」的那一刻，输入框边上最容易被想起来。
      -->
      <p class="scope">
        只基于库内已有知识作答。要接库外资料、或让 agent 动手，请走
        <RouterLink to="/tokens">MCP</RouterLink>。
      </p>
    </form>
  </div>
</template>

<style scoped>
.chat {
  display: flex;
  flex-direction: column;
  min-height: 0;
  height: 100%;
}

/* 导航按钮浮在滚动区右下角，所以外面要有个定位参照。 */
.viewport {
  position: relative;
  flex: 1;
  min-height: 0;
  display: flex;
}

/* /ask 上左右内边距取 --fab-clear：输入卡与消息列在窄一些的宽度下也停在接入球左边。 */
.stream {
  position: relative; /* 让 .msg 的 offsetTop 相对它算，跳转才准 */
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  padding: 2rem var(--fab-clear) 1rem;
}
.compact .stream {
  padding: 1.25rem 1.1rem 0.75rem;
}
/* 有回复时右下角浮着「在回复间跳转」那张小卡（右 0.6rem、宽 2rem）：抽屉里消息列右边给它让出位置，
   不再压住正文右缘。/ask 桌面上两侧本来就留着 --fab-clear，够放。 */
.compact.hasnav .stream {
  padding-right: 3rem;
}
/* 回复跳转小卡为了圆角是 overflow: hidden：里面三颗键往外扩的焦点环会被裁掉（有对话的 /ask），
   往里收。 */
.nav button:focus-visible {
  outline-offset: -2px;
}

/* ResizeObserver 量的是这一层的高度（滚动容器自己的高度是不变的）。
   /ask 上消息列限 720px 居中（设计稿的对话列宽；≥1500 / ≥2200 两档见文件末尾）；抽屉里铺满。 */
.content {
  display: flow-root;
  max-width: 720px;
  margin: 0 auto;
}
.compact .content {
  max-width: none;
}
/* 空会话：标题与说明卡在滚动区里上下居中。 */
.content.blank {
  display: flex;
  flex-direction: column;
  justify-content: center;
  gap: 1.25rem;
  min-height: 100%;
}

.hello {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.9rem;
  text-align: center;
}
.hero {
  display: inline-grid;
  place-items: center;
  width: 60px;
  height: 60px;
  border-radius: 18px;
  background: var(--accent-soft);
  color: var(--accent);
}
.compact .hero {
  width: 44px;
  height: 44px;
  border-radius: 14px;
}
.hello-title {
  margin: 0.2rem 0 0;
  font-size: 1.75rem;
  line-height: 1.2;
}
.compact .hello-title {
  font-size: 1.25rem;
}
.lede {
  margin: -0.35rem 0 0.3rem;
  font-size: 0.95rem;
}
/* 两张说明卡：放得下就并排，一张窄过 15rem 就自己换成单列——901–1100 宽时对话列只剩
   三百来像素，硬排两列每张卡只有一百多像素宽。min() 防容器本身窄过 15rem 时撑破。 */
.tips {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(15rem, 100%), 1fr));
  gap: 0.75rem;
  width: 100%;
  text-align: left;
}
.compact .tips {
  grid-template-columns: minmax(0, 1fr);
}
.tip {
  padding: 1rem 1.1rem;
  border-radius: var(--r-card);
  background: var(--bg-soft);
}
.tip p {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  line-height: 1.7;
}
.tip .tip-title {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin-bottom: 0.35rem;
  color: var(--fg);
  font-size: 0.875rem;
  font-weight: 500;
}
.tip .ok {
  color: var(--ok);
}
.tip .acc {
  color: var(--accent);
}
/* 手机上接入球不浮在页面上，「点右下角的球」那半句藏起来，字不改。 */
@media (max-width: 900px) {
  .fabhint {
    display: none;
  }
}

/* 没配模型的提示：callout（左侧图标 + 浅灰底）。图标与文字排两栏交给
   base.css 的 .notice.has-icon；底下 1.2rem 的外边距是 .notice 自带的。 */
.notready {
  line-height: 1.65;
  text-align: left;
}
.content.blank .notready {
  margin: 0;
}
/* 全局行内 code 的底色与 callout 底色是同一个暖灰，不换就看不出是代码。 */
.notready code {
  background: var(--surface);
}

/* 一张竖着的小卡片，三个按钮共用一个背景与描边——比三个孤零零的圆钮干净。 */
.nav {
  position: absolute;
  right: 0.6rem;
  bottom: 0.6rem;
  display: flex;
  flex-direction: column;
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--r);
  background: color-mix(in srgb, var(--surface) 92%, transparent);
  backdrop-filter: blur(6px);
  box-shadow: var(--shadow-lg);
}
.nav button {
  width: 2rem;
  height: 1.95rem;
  padding: 0;
  border: 0;
  border-radius: 0;
  background: none;
  color: var(--fg-mid);
  display: grid;
  place-items: center;
  transition:
    background 0.12s,
    color 0.12s;
}
.nav button + button {
  border-top: 1px solid var(--line);
}
.nav button:hover:not(:disabled) {
  background: var(--bg-sunken);
  color: var(--fg);
}
.nav button:disabled {
  color: var(--fg-dim);
  opacity: 0.35;
  cursor: default;
}
.nav .bottom:not(:disabled) {
  color: var(--accent);
}

.composer {
  flex: none;
  padding: 0 var(--fab-clear) 1.1rem;
}
.compact .composer {
  padding: 0.75rem 1rem 0.9rem;
  border-top: 1px solid var(--line);
}

/* 边 + 浮层阴影都要（输入卡不是真正的浮层）。 */
.inputcard {
  max-width: 720px;
  margin: 0 auto;
  padding: 0.7rem 0.7rem 0.6rem 1rem;
  border: 1px solid var(--line-strong);
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
  transition:
    border-color 0.13s ease,
    box-shadow 0.13s ease;
}
.compact .inputcard {
  max-width: none;
  padding: 0.6rem 0.6rem 0.5rem 0.85rem;
  box-shadow: none;
}
.inputcard:focus-within {
  border-color: var(--accent);
  box-shadow:
    0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent),
    var(--shadow-lg);
}
.compact .inputcard:focus-within {
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent);
}
/* textarea 自己不画框、不画焦点环：框和焦点都在外面那张卡上。
   field-sizing 让它随内容长高（支持的浏览器里），到 12rem 再滚。 */
.inputcard textarea {
  display: block;
  width: 100%;
  min-height: 3.2em;
  max-height: 12rem;
  padding: 0;
  border: 0;
  outline: none;
  background: transparent;
  box-shadow: none;
  resize: none;
  font: inherit;
  font-size: 0.95rem;
  line-height: 1.6;
  field-sizing: content;
}
/* 不支持 field-sizing 的浏览器里它不会自己长高，只有两行——把拖拽调高还给人
   （原来的输入框就是 resize: vertical）。 */
@supports not (field-sizing: content) {
  .inputcard textarea {
    resize: vertical;
  }
}

.actions {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  min-height: 36px;
  margin-top: 0.35rem;
}

.ctx {
  display: inline-flex;
  align-items: center;
  gap: 0.3rem;
  min-width: 0;
  max-width: 60%;
  height: 24px;
  padding: 0 0.55rem;
  border-radius: var(--r-sm);
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.78rem;
}
.ctxname {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 发送：圆形实心蓝；生成中就地换成停止，整颗变红（和确认框里的危险主按钮同一个红，
   深色下也托得住白字）。 */
.send {
  flex: none;
  width: 36px;
  height: 36px;
  margin-left: auto;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: var(--accent-solid);
  color: #fff;
}
.compact .send {
  width: 34px;
  height: 34px;
}
.send:hover:not(:disabled) {
  background: var(--accent-hover);
  color: #fff;
}
.send.stop,
.send.stop:hover:not(:disabled) {
  background: var(--bad-solid);
  color: #fff;
}

.scope {
  margin: 0.55rem 0 0;
  color: var(--fg-dim);
  font-size: 0.75rem;
  line-height: 1.5;
  text-align: center;
}
.compact .scope {
  text-align: left;
}

/* 「正在回答…」后面三个点轮流亮，说明还没断。 */
.live {
  display: inline-flex;
  align-items: center;
  gap: 0.15rem;
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.live i {
  width: 3px;
  height: 3px;
  border-radius: 50%;
  background: currentColor;
  animation: pulse 1.2s infinite;
}
.live i:nth-child(2) {
  animation-delay: 0.2s;
}
.live i:nth-child(3) {
  animation-delay: 0.4s;
}
@keyframes pulse {
  0%,
  60%,
  100% {
    opacity: 0.25;
  }
  30% {
    opacity: 1;
  }
}
@media (prefers-reduced-motion: reduce) {
  .live i {
    animation: none;
    opacity: 0.6;
  }
}

/* 901–1100 宽：对话列本来就窄（960 宽时只剩三百来像素），左边那 74px 只为了和右边对称，
   让出来给内容。右边照旧是 --fab-clear，输入卡仍停在球左边；两者左内边距相同，列与卡仍对齐。 */
@media (min-width: 901px) and (max-width: 1100px) {
  .stream,
  .composer {
    padding-left: 1.5rem;
  }
}

/* 宽屏（≥1500px）：消息列与输入卡放到 880（16px 下约 55 字，和文档正文在这一档的行长相当）；
   超宽屏（≥2200px）放到 1200，和文档页超宽屏的正文同宽，气泡字号也跟着到 19px（ChatMessage）
   ——宽屏上不留两大片空白，行长跟文档页走。
   两档同特异度，后写的 2200 盖过 1500。抽屉里（.compact）的 max-width: none 特异度更高，不受影响。 */
@media (min-width: 1500px) {
  .content,
  .inputcard {
    max-width: 880px;
  }
}
@media (min-width: 2200px) {
  .content,
  .inputcard {
    max-width: 1200px;
  }
}

/* 手机（≤900px）：左右边距交给内容区（AppShell 的 .bleed 只在桌面清内边距）；内容区底部
   4rem 的留白已经高过接入球，输入卡底下不必另让。说明卡换单列由上面的 auto-fit
   自己完成。抽屉里（.compact）的规则特异度更高，不受这里影响。 */
@media (max-width: 900px) {
  .stream {
    padding: 1rem 0 0.75rem;
  }
  .composer {
    padding: 0;
  }
  /* 回复跳转小卡的按钮手机上 40×40；消息列右边给它让出位置。写成 .chat.hasnav，
     特异度压过上面抽屉里的 .compact.hasnav。 */
  .nav button {
    width: 2.5rem;
    height: 2.5rem;
  }
  .chat.hasnav .stream {
    padding-right: 3.4rem;
  }
}
</style>
