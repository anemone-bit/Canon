<script setup lang="ts">
import { ChevronDown, Pencil, Plus, Trash2 } from 'lucide-vue-next'
import { computed, nextTick, ref } from 'vue'

import AskDialog from '../components/AskDialog.vue'
import ChatPanel from '../components/ChatPanel.vue'
import { restoreFocus } from '../lib/focusTrap'
import { useAgent } from '../stores/agent'

/**
 * 问答页：左边 260px 的会话历史，右边对话面板占满剩下的地方。
 *
 * 桌面上整页贴着顶栏和视口底边铺开（路由带 meta.bleed，AppShell 清掉内容区内边距），
 * 页面本身不滚：历史栏与对话各自滚，输入卡一直在屏幕底部。会话状态在
 * stores/agent.ts，和右侧抽屉共用——抽屉里点「展开」来到这里是接着聊。
 */

const dialog = ref<InstanceType<typeof AskDialog> | null>(null)

const agent = useAgent()
agent.load()

const current = computed(() => agent.conversation?.id ?? '')

/** 手机上历史默认收起；桌面上历史常开，这个开关不起作用（折叠键也不显示）。 */
const historyOpen = ref(false)

/** 在历史里选了一段：手机上顺手把历史收起，对话别被展开的列表推到下面（桌面上这个开关不起作用）。 */
function choose(id: string) {
  // 手机上历史一收起，刚点的那行就 display: none，焦点会掉到 body：还给折叠键（桌面上那行还看得见，焦点不动）。
  const picked = document.activeElement as HTMLElement | null
  agent.select(id)
  historyOpen.value = false
  void nextTick(() => restoreFocus([picked, histoggle.value]))
}

/**
 * 对话框开着的那一行：它的两颗按钮保持露出。
 *
 * 对话框一开，焦点被拿走，这一行不再 :focus-within（鼠标点的，模态遮罩一盖也不再 :hover）；
 * 按钮要是跟着藏起来，取消 / Esc 时原生 <dialog> 没处还焦点，焦点就掉到 <body> 上了。
 */
const pendingId = ref<string | null>(null)

const listEl = ref<HTMLElement | null>(null)
const newchatBtn = ref<HTMLButtonElement | null>(null)
const histoggle = ref<HTMLButtonElement | null>(null)

/**
 * 删掉的那一行没了，焦点别掉到 <body>：落到顶上来的那一行（删的是最后一行就落到
 * 上一行），一行不剩就落到「新会话」。不然键盘用户删完一段，下一次 Tab 要从侧栏重新走起。
 */
async function refocusAfterRemoval(index: number) {
  await nextTick()
  const picks = listEl.value?.querySelectorAll<HTMLButtonElement>('.pick') ?? []
  const next = picks.length ? picks[Math.min(index, picks.length - 1)] : newchatBtn.value
  next?.focus()
}

function when(ts: number): string {
  const d = new Date(ts)
  const today = new Date()
  const sameDay = d.toDateString() === today.toDateString()
  return sameDay
    ? d.toTimeString().slice(0, 5)
    : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`
}

async function rename(id: string, title: string) {
  pendingId.value = id
  try {
    const next = await dialog.value?.ask({
      title: '会话改名',
      input: title,
      placeholder: '留空则用首问的前 30 字',
      confirmLabel: '保存',
    })
    if (typeof next === 'string') agent.rename(id, next)
  } finally {
    // 原生 <dialog> 在 close() 里同步还焦点，这时 pendingId 还在、按钮还露着；之后才撤
    pendingId.value = null
  }
}

async function remove(id: string, title: string) {
  pendingId.value = id
  try {
    const ok = await dialog.value?.ask({
      title: `删除「${title}」`,
      message: '历史只存在这台浏览器里，服务端没有副本——删了就找不回来了。',
      confirmLabel: '删除',
      danger: true,
    })
    if (ok) {
      // 下标在确认之后再算：对话框开着时流式保存可能已把历史重排
      const index = agent.history.findIndex((c) => c.id === id)
      agent.remove(id)
      await refocusAfterRemoval(index)
    }
  } finally {
    pendingId.value = null
  }
}

async function clearAll() {
  const ok = await dialog.value?.ask({
    title: '清空全部历史',
    message: `${agent.history.length} 段会话会被抹掉。只影响这台浏览器上你自己的会话，别人的和服务端都不受影响。`,
    confirmLabel: '全部清空',
    danger: true,
  })
  if (ok) {
    agent.clearAll()
    // 「清空全部」这颗按钮随 v-if 一起没了，焦点落到「新会话」
    await nextTick()
    newchatBtn.value?.focus()
  }
}
</script>

<template>
  <section class="ask">
    <!-- 有对话时对话面板里没有 h1（空会话时它的「问问知识库」就是 h1）：给读屏器留一个。 -->
    <h1 v-if="agent.messages.length" class="sr-only">问答</h1>
    <aside class="history" aria-label="会话历史">
      <div class="histhead">
        <button ref="newchatBtn" type="button" class="newchat" @click="agent.start()">
          <Plus :size="16" aria-hidden="true" />新会话
        </button>
        <!-- 手机上历史默认收起：展开的历史块占掉首屏三百来像素，对话被挤到下面。
             桌面上不显示，历史常开。 -->
        <button
          ref="histoggle"
          type="button"
          class="histoggle"
          :aria-expanded="historyOpen"
          aria-controls="ask-history"
          @click="historyOpen = !historyOpen"
        >
          历史<span class="count">{{ agent.history.length }}</span>
          <ChevronDown :size="16" class="chev" :class="{ up: historyOpen }" aria-hidden="true" />
        </button>
      </div>

      <div id="ask-history" class="histbody" :class="{ open: historyOpen }">
        <p class="section-label">历史</p>

        <ul v-if="agent.history.length" ref="listEl" class="list">
          <li
            v-for="c in agent.history"
            :key="c.id"
            :class="{ on: c.id === current, pending: c.id === pendingId }"
          >
            <button
              type="button"
              class="pick"
              :title="c.title"
              :aria-current="c.id === current ? 'true' : undefined"
              @click="choose(c.id)"
            >
              <span class="title">{{ c.title }}</span>
              <span class="when num">{{ when(c.updated_at) }}</span>
            </button>
            <span class="acts">
              <button type="button" class="ghost icon" aria-label="改名" title="改名" @click="rename(c.id, c.title)">
                <Pencil :size="14" aria-hidden="true" />
              </button>
              <button type="button" class="ghost icon del" aria-label="删除" title="删除" @click="remove(c.id, c.title)">
                <Trash2 :size="14" aria-hidden="true" />
              </button>
            </span>
          </li>
        </ul>
        <p v-else class="none">还没有会话。</p>

        <footer>
          <button v-if="agent.history.length" type="button" class="ghost small" @click="clearAll">
            清空全部
          </button>
          <p class="hint">
            历史只存在这台浏览器里，服务端没有副本。换台电脑、换个浏览器、清了站点数据就没了。
          </p>
        </footer>
      </div>
    </aside>

    <div class="chatcol">
      <ChatPanel />
    </div>

    <AskDialog ref="dialog" />
  </section>
</template>

<style scoped>
/* 整页铺满：桌面上路由带 meta.bleed，AppShell 把内容区内边距清零；这里只管
   「高度正好是顶栏以下的一屏」，历史栏与对话贴着顶栏和视口底边。不用负外边距去抵
   别人的内边距——那等于猜 AppShell 的尺寸。 */
.ask {
  display: grid;
  grid-template-columns: 260px minmax(0, 1fr);
  height: var(--page-h);
}

.history {
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
  min-height: 0;
  padding: 1.1rem 0.85rem 1rem;
  border-right: 1px solid var(--line);
}
/* 顶上一行：「新会话」+ 手机上才显示的「历史」折叠键。 */
.histhead {
  display: flex;
  gap: 0.5rem;
}
.newchat {
  flex: 1;
  min-width: 0;
  justify-content: flex-start;
}
.histoggle {
  display: none;
}
/* 历史列表与说明：桌面上吃掉栏里剩下的高度，列表自己滚、说明贴底（和从前一样）。 */
.histbody {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 0.6rem;
}
.history .section-label {
  margin: 0.5rem 0.25rem 0;
}

.list {
  flex: 1;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 1px;
  margin: 0;
  padding: 0;
  overflow-y: auto;
  list-style: none;
}
.list li {
  display: flex;
  align-items: center;
  border-radius: var(--r);
}
.list li:hover {
  background: var(--hover);
}
/* 当前那段：和目录里的当前项同一个样子。 */
.list li.on {
  background: var(--nav-on);
}
.list li.on .title {
  font-weight: 500;
}
.pick {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: baseline;
  justify-content: flex-start;
  gap: 0.5rem;
  padding: 0.45rem 0.55rem;
  border: 0;
  border-radius: var(--r);
  background: none;
  color: var(--fg);
  font-size: 0.875rem;
  font-weight: 400;
  text-align: left;
}
/* 行本身已经有悬停底色，按钮别再叠一层。 */
.pick:hover:not(:disabled) {
  background: none;
}
/* 焦点环往里收：.list 是滚动容器，全局那条往外扩 2px 的焦点环左边和上边会被它裁掉。 */
.pick:focus-visible,
.acts button:focus-visible {
  outline-offset: -2px;
}
.title {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.when {
  flex: none;
  color: var(--fg-dim);
  font-size: 0.75rem;
}

/* 改名、删除：平时不占位，把宽度全让给标题（260px 的栏里，一直占着的两颗按钮会把标题
   挤到只剩七八个字）；鼠标移上来、或键盘焦点落进这一行才露出来，顶掉时间的位置。
   收起用 max-width: 0 + overflow: hidden，不用 display: none——藏着的按钮也还能被 Tab 到：
   从前 Shift+Tab 倒着走，焦点先到的正是这两颗，它们 display: none 就被跳过。
   露出认 :has(:focus-visible) 而不是 :focus-within：鼠标点过标题的行，焦点留在那儿，
   从前两颗按钮就一直露着、时间一直藏着。对话框开着的那一行（.pending）也露着：
   焦点被对话框拿走后按钮要是藏了，取消时焦点就没处可还。按钮本身是 base.css 的 button.icon。 */
.acts {
  display: flex;
  gap: 1px;
  max-width: 0;
  overflow: hidden;
}
.list li:hover .acts,
.list li:has(:focus-visible) .acts,
.list li.pending .acts {
  max-width: none;
  overflow: visible;
  padding-right: 0.2rem;
}
.list li:hover .when,
.list li:has(:focus-visible) .when,
.list li.pending .when {
  display: none;
}
.acts .del:hover:not(:disabled) {
  color: var(--bad);
}

.none {
  margin: 0;
  padding: 0.35rem 0.75rem;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}

.history footer {
  margin-top: auto;
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.35rem;
  padding: 0.5rem 0.25rem 0;
}
.history footer .hint {
  margin: 0;
  font-size: 0.75rem;
  line-height: 1.65;
}

.chatcol {
  min-width: 0;
  min-height: 0;
}

/* 超宽屏（≥2200px）：历史栏跟文档页超宽屏的右栏一样放到 300px（消息列与输入卡
   的 1200 在 ChatPanel 里）。 */
@media (min-width: 2200px) {
  .ask {
    grid-template-columns: 300px minmax(0, 1fr);
  }
}

/* 900px 以上的触屏平板：同样是桌面版式，却没有悬停，按钮露不出来——常驻，顶掉时间，
   和悬停时一个样子。 */
@media (hover: none) and (min-width: 901px) {
  .acts {
    max-width: none;
    overflow: visible;
    padding-right: 0.2rem;
  }
  .when {
    display: none;
  }
}

/* 手机（≤900px）：AppShell 的 .bleed 不生效，内容区的边距都在；顶上一行「新会话」+「历史 N」，
   历史默认收起；对话区高 = 顶栏以下一屏减去内容区上下留白（滚到底时正好铺满顶栏以下，C22：从前
   减 2.5rem，滚到底时顶端压进顶栏 24px），它自己滚、输入卡留在它底部。 */
@media (max-width: 900px) {
  .ask {
    display: block;
    height: auto;
  }
  .history {
    padding: 0 0 0.9rem;
    border-right: 0;
    border-bottom: 1px solid var(--line);
  }
  .histoggle {
    display: inline-flex;
    flex: none;
    gap: 0.35rem;
  }
  .histoggle .chev {
    transition: transform 0.15s ease;
  }
  .histoggle .chev.up {
    transform: rotate(180deg);
  }
  .histbody:not(.open) {
    display: none;
  }
  /* 折叠键上已经写着「历史」，展开后不再重复一个小标题。 */
  .history .section-label {
    display: none;
  }
  .list {
    max-height: 12rem;
  }
  /* 手机上没有悬停：两颗按钮常驻（整栏铺满，放得下，时间也留着）。 */
  .acts {
    max-width: none;
    overflow: visible;
  }
  .chatcol {
    height: calc(var(--page-h) - 4rem);
    min-height: 26rem;
    padding-top: 0.5rem;
  }
}
</style>
