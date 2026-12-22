<script setup lang="ts">
import { Maximize2, Plus, X } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import ChatPanel from './ChatPanel.vue'
import { restoreFocus } from '../lib/focusTrap'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'

/**
 * 右侧问答抽屉：宽 440、浮在纸上的一张卡片；头部是
 * 「问答 · 就「xx」提问」+ 展开 / 新会话 / 关闭三颗图标按钮。抽屉打开时右下角的
 * 接入球让位（ConnectFab 自己看 drawerOpen）。
 */
const agent = useAgent()
const session = useSession()
const route = useRoute()
const router = useRouter()

// ── 宽度：默认 440，还能拖左缘自己调，记住上次的选择 ──────────
const WIDTH_KEY = 'canon:drawer:width'
const DEFAULT_WIDTH = 440
const MIN_WIDTH = 360

function savedWidth(): number {
  try {
    const raw = Number(localStorage.getItem(WIDTH_KEY))
    if (Number.isFinite(raw) && raw >= MIN_WIDTH) return raw
  } catch {
    /* 隐私模式读不到就用默认 */
  }
  return DEFAULT_WIDTH
}

const width = ref(savedWidth())
const resizing = ref(false)

function clampWidth(w: number): number {
  return Math.min(Math.max(w, MIN_WIDTH), Math.round(window.innerWidth * 0.92))
}

function onDrag(event: PointerEvent) {
  // 抽屉离视口右边有一段空，宽度从它自己的右缘算起
  const right = drawerEl.value?.getBoundingClientRect().right || window.innerWidth
  width.value = clampWidth(right - event.clientX)
}

function stopDrag() {
  window.removeEventListener('pointermove', onDrag)
  window.removeEventListener('pointerup', stopDrag)
  resizing.value = false
  try {
    localStorage.setItem(WIDTH_KEY, String(width.value))
  } catch {
    /* 存不进就下次再说 */
  }
}

function startDrag(event: PointerEvent) {
  event.preventDefault()
  resizing.value = true
  window.addEventListener('pointermove', onDrag)
  window.addEventListener('pointerup', stopDrag)
}

onBeforeUnmount(stopDrag)

/**
 * 在文档页唤起时带上当前篇名。
 *
 * **只给篇名，不预先灌正文**——正文让 agent 自己按需 get_doc，这
 * 那条上下文预算控制的延续。
 */
const docContext = computed(() => {
  if (route.name !== 'doc') return null
  const raw = route.params.basename
  return Array.isArray(raw) ? raw.join('/') : String(raw ?? '') || null
})

const visible = computed(() => agent.drawerOpen && Boolean(session.session))

/**
 * 键盘：打开时焦点进抽屉的输入框（对话面板还没渲染出输入框、或者在手机上，就给「关闭」），
 * Esc 与「关闭」把它关上，焦点还给打开它的那颗键（顶栏的「问答」、文档页手机操作栏的「问这篇」）。
 * 抽屉不是模态的——旁边的文档照样能读能点——所以不困焦点，只管进出。关上时焦点已经去了别处就不抢。
 */
const drawerEl = ref<HTMLElement | null>(null)
let opener: HTMLElement | null = null

watch(visible, async (now) => {
  if (now) {
    opener = document.activeElement instanceof HTMLElement ? document.activeElement : null
    await nextTick()
    const box = drawerEl.value
    // 手机上（窄屏或触屏）不给输入框：一聚焦就弹出软键盘、盖住半屏（「问这篇」一点就弹）
    const phone =
      typeof window.matchMedia === 'function' && window.matchMedia('(max-width: 900px), (pointer: coarse)').matches
    const target =
      (phone ? null : box?.querySelector<HTMLElement>('textarea')) ??
      box?.querySelector<HTMLElement>('header [aria-label="关闭"]')
    target?.focus()
    return
  }
  const back = opener
  opener = null
  await nextTick()
  if (document.activeElement === null || document.activeElement === document.body) restoreFocus([
      back,
      document.querySelector<HTMLElement>('.topbar .ask'),
      document.querySelector<HTMLElement>('.topbar .menu'),
    ])
})

/**
 * 抽屉里按 Esc 关掉。挂在 document 上：点了抽屉里不可聚焦的地方（回答正文、头部标题），焦点落到 <body>，
 * 挂在抽屉上就收不到。焦点在抽屉外面的控件上时不管（抽屉非模态）。输入框自己用掉的 Esc（翻历史）、
 * 输入法组字（Chrome 的 isComposing；Safari 结束组字的那一下 isComposing 已是 false、keyCode 是 229）都不关。
 */
function onKeydown(event: KeyboardEvent) {
  if (!visible.value || event.key !== 'Escape' || event.defaultPrevented) return
  if (event.isComposing || event.keyCode === 229) return
  // 上面压着模态浮层（导航抽屉 aria-modal、确认框 <dialog>）时 Esc 归它：点了浮层里不可聚焦的地方焦点在 <body>，
  // 不能当成「在抽屉里」一下关两层。问答抽屉自己是 complementary、非模态，匹配不到它。
  if (document.querySelector('dialog[open], [aria-modal="true"]')) return
  const at = document.activeElement
  if (at && at !== document.body && !drawerEl.value?.contains(at)) return
  event.preventDefault()
  agent.drawerOpen = false
}
onMounted(() => document.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => document.removeEventListener('keydown', onKeydown))

/** 抽屉与 /ask 共用同一个 store，所以「展开」是接着聊，不是新开一段。 */
function expand() {
  agent.drawerOpen = false
  void router.push({ name: 'ask' })
}
</script>

<template>
  <aside
    v-if="visible"
    ref="drawerEl"
    class="drawer"
    :class="{ resizing }"
    :style="{ width: `min(${width}px, 92vw)` }"
    role="complementary"
    aria-label="问答"
  >
    <!-- 拖这条左缘调宽窄。拖的时候把过渡关掉，跟手。 -->
    <div class="grip" title="拖动调整宽度" @pointerdown="startDrag" />
    <header>
      <div class="titles">
        <b class="title">问答</b>
        <span v-if="docContext" class="sub" :title="docContext">就「{{ docContext }}」提问</span>
      </div>
      <button type="button" class="ghost icon" aria-label="展开" title="到 /ask 全屏接着聊" @click="expand">
        <Maximize2 :size="16" aria-hidden="true" />
      </button>
      <button type="button" class="ghost icon" aria-label="新会话" title="新会话" @click="agent.start()">
        <Plus :size="17" aria-hidden="true" />
      </button>
      <button type="button" class="ghost icon" aria-label="关闭" title="关闭" @click="agent.drawerOpen = false">
        <X :size="17" aria-hidden="true" />
      </button>
    </header>
    <ChatPanel class="body" :doc-context="docContext" compact />
  </aside>
</template>

<style scoped>
/* 浮在纸上的一张卡片，从顶栏下沿开始，不盖住顶栏上的「问答」开关与文档页的几颗图标键。
   不另画边框——--shadow-lg 自带一圈 1px 细边（深色下是亮边）。 */
.drawer {
  position: fixed;
  top: var(--top-offset);
  right: calc(var(--sheet-gap) + 14px);
  bottom: calc(var(--sheet-gap) + 14px);
  z-index: 40;
  display: flex;
  flex-direction: column;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
@media (max-width: 900px) {
  .drawer {
    right: 0;
    bottom: 0;
    border-radius: 0;
  }
}
.drawer.resizing {
  user-select: none;
}

/* 左缘的拖拽热区：平时隐形，指过去亮一条 */
.grip {
  position: absolute;
  top: var(--r-lg);
  bottom: var(--r-lg);
  left: -3px;
  width: 7px;
  cursor: ew-resize;
  z-index: 1;
}
.grip:hover,
.drawer.resizing .grip {
  background: color-mix(in srgb, var(--accent) 35%, transparent);
}

header {
  flex: none;
  display: flex;
  align-items: center;
  gap: 0.6rem;
  height: 56px;
  padding: 0 0.6rem 0 1.1rem;
  border-bottom: 1px solid var(--line);
}
.titles {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  line-height: 1.25;
}
.title {
  font-size: 0.9rem;
  font-weight: 600;
}
.sub {
  overflow: hidden;
  color: var(--fg-dim);
  font-size: 0.75rem;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 对话面板吃掉头部以下的全部高度（它的根元素是 .chat）。 */
.body {
  flex: 1;
  min-height: 0;
}
</style>
