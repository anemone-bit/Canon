<script setup lang="ts">
/**
 * 右下角那个「接入」球。
 *
 * 它解决的是一件很具体的事：把知识库接进 Claude Code / Codex，原本要跑三步
 * ——去 /tokens 签一枚、抄下明文、再自己拼一条 `claude mcp add`。三步里有两步
 * 能抄错。这里压成一步：点一下，剪贴板里就是一段能直接粘给 agent 执行的提示词。
 *
 * **明文取不回来**，所以按钮不能「用你已有的那枚」——它认准一个固定名字的槽位
 * 反复轮换（后端 `/api/tokens/quickstart`）。额度永远只占一格，但上一次复制出去
 * 的配置会失效。这句话必须写在按钮旁边，不能藏起来。
 *
 * 样子：46px 的蓝色圆球，弹出层 372px、锚在球正上方。
 * 球的尺寸与离边距离是 base.css 里的 --fab-size / --fab-gap；会一直贴在视口右下角的
 * 东西（文档页吸顶的右栏、问答页的输入卡）读 --fab-clear 给它让出这一角。
 *
 * 键盘：球在 DOM 里排在面板前面，Tab 从球直接走进面板；面板一打开，焦点落在
 * 「复制接入提示词」；Esc、面板里的「收起」收起并把焦点还给球，点面板外面也收起。球的名字常驻
 * 「连接到你的 AI 工具」，开没开由 aria-expanded 说——从前展开后球也叫「收起」，和面板里那颗撞名。
 *
 * 允许写入：有写权限的人面板里多一个勾选框。固定槽位只有一个，
 * 勾选变了再复制就重签一枚（旧的随即失效）；缓存只认上一次签的那枚与它可不可写。
 *
 * 手机（≤900px）：球不浮在页面上——滚动途中它压住列表行、页签、wikilink 和发送键；
 * 入口挪进导航抽屉底部（SidebarFooter 的插头键，带 data-connect-toggle），面板贴底铺满宽。开关状态
 * 因此放在 stores/ui.ts（connectOpen），两个入口开的是同一个面板、同一份缓存的明文。
 */
import { Copy, Plug, X } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, toRef, watch } from 'vue'

import { ApiError, api } from '../api'
import { isWriter } from '../lib/access'
import { copyText } from '../lib/clipboard'
import { connectPrompt } from '../lib/connectPrompt'
import { restoreFocus } from '../lib/focusTrap'
import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { useUi } from '../stores/ui'
import CopyFallback from './CopyFallback.vue'

const store = useSession()
const toast = useToast()
const ui = useUi()

const open = computed(() => ui.connectOpen)
const busy = ref(false)
const failed = ref('')
/**
 * 这一次页面生命周期里已经发过的明文。连点两下不该换两次 token。
 * 带着它可不可写：勾选变了就得重签（槽位只有一个，重签会让上一枚失效）。
 */
const cached = ref<{ secret: string; write: boolean; skillInstall: string | null } | null>(null)
const done = ref(false)
/** 复制不了时摆出来让人手动复制的整段提示词。token 已经签出来了，别处看不到它的明文。 */
const manual = ref('')

const agent = useAgent()
const viewer = computed(() => store.session)
const canWrite = computed(() => isWriter(viewer.value))
// 与技能页「顺带接入」共用一份（stores/ui.ts）：槽位只有一个，两处的可写选择不能各算各的
const allowWrite = toRef(ui, 'connectAllowWrite')
// 勾选一变，上一份复制出去的就不是现在要的了：按钮回到「复制接入提示词」。
watch(allowWrite, () => {
  done.value = false
  manual.value = ''
})

const ball = ref<HTMLButtonElement | null>(null)
const copyBtn = ref<HTMLButtonElement | null>(null)
/** 球和面板共同的根：Esc 只在焦点落在这里面（或没落在任何地方）时才归接入面板管。 */
const rootEl = ref<HTMLElement | null>(null)

async function copyPrompt() {
  if (busy.value) return
  busy.value = true
  failed.value = ''
  manual.value = ''
  try {
    const want = canWrite.value && allowWrite.value
    let got = cached.value
    if (!got || got.write !== want) {
      const out = await api.quickstartToken(want)
      got = { secret: out.secret, write: want, skillInstall: out.skill_install ?? null }
      cached.value = got
    }
    const text = connectPrompt({
      origin: location.origin,
      token: got.secret,
      user: viewer.value?.user_id ?? undefined,
      canWrite: got.write,
      skillInstall: got.skillInstall,
    })
    if (!(await copyText(text))) {
      done.value = false
      failed.value = '浏览器不让写剪贴板，请手动复制下面这段。'
      manual.value = text
      return
    }
    done.value = true
    // 弹出层自己已经换成完成态（「再复制一次」），这条提示 5 秒后自己消失就够了：Toast 在顶栏
    // 下方正中，常驻的话会一直压着那一条上能点的控件，比如关系图的视图工具条。
    toast.push('接入提示词已复制。粘给 Claude Code 或 Codex 执行即可。', 'ok')
  } catch (error) {
    failed.value = error instanceof ApiError ? error.message : '签发失败，请稍后重试。'
  } finally {
    busy.value = false
  }
}

function toggle() {
  if (ui.connectOpen) ui.closeConnect()
  else ui.openConnect()
}

/**
 * 收起并把焦点还回去：桌面上还给球；手机上球不显示（display: none），还给顶栏的汉堡键——
 * 面板是从它打开的抽屉里点开的。
 */
function closeAndRefocus() {
  ui.closeConnect()
  void nextTick(() => restoreFocus([ball.value, document.querySelector<HTMLElement>('.topbar .menu')]))
}

// 打开（不管是从哪个入口）：焦点落到「复制接入提示词」。
watch(open, async (now) => {
  if (!now) return
  await nextTick()
  copyBtn.value?.focus()
})

// 问答抽屉一开，接入面板就收：球和面板随 v-if 一起让位，留着开关状态只会让后面的 Esc 误认。
watch(
  () => agent.drawerOpen,
  (opened) => {
    if (opened) ui.closeConnect()
  },
)

/**
 * 面板是非模态的，焦点可以离开（比如 Shift+Tab 回到 /ask 的输入框）。Esc 只在它确实是给面板的时候才收：
 * 别的层（问答抽屉、输入框里退出历史浏览）已经处理过的不收，输入法组字中的不收，焦点在别处的不收、
 * 也不把焦点抢回球上。
 */
function onDocumentKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || !ui.connectOpen) return
  if (event.defaultPrevented || event.isComposing || event.keyCode === 229) return
  const at = document.activeElement
  if (at && at !== document.body && !rootEl.value?.contains(at)) return
  event.preventDefault()
  closeAndRefocus()
}

/** 点面板外面收起。球、抽屉里的插头键（data-connect-toggle）都不算「外面」——不然刚打开就被这里关掉。 */
function onDocumentClick(event: MouseEvent) {
  if (!ui.connectOpen) return
  // 按派发时的路径判断，不看 event.target 现在还在不在 DOM 里：点球上的图标时，Vue 的刷新会在文档级监听
  // 之前把图标换成 X，target 已被摘掉，closest 找不到祖先，会把这一下当成「外面」当场收起。
  const inside = event
    .composedPath()
    .some((node) => node instanceof Element && node.matches('.fab-root, [data-connect-toggle]'))
  if (inside) return
  ui.closeConnect()
}

onMounted(() => {
  document.addEventListener('keydown', onDocumentKeydown)
  document.addEventListener('click', onDocumentClick)
})
onBeforeUnmount(() => {
  document.removeEventListener('keydown', onDocumentKeydown)
  document.removeEventListener('click', onDocumentClick)
})
</script>

<template>
  <!-- 抽屉开着时让位：两个都是 fixed 且 z-index 40，球会压在发送按钮上 -->
  <div v-if="viewer && !agent.drawerOpen" ref="rootEl" class="fab-root">
    <!-- 球在前、面板在后：Tab 从球直接走进面板；视觉上面板仍在球上方（column-reverse）。 -->
    <button
      ref="ball"
      class="ball"
      type="button"
      :class="{ active: open }"
      :aria-expanded="open"
      :aria-controls="open ? 'connect-panel' : undefined"
      aria-label="连接到你的 AI 工具"
      :title="open ? '收起' : '连接到你的 AI 工具'"
      @click="toggle"
    >
      <X v-if="open" :size="18" aria-hidden="true" />
      <Plug v-else :size="20" aria-hidden="true" />
    </button>

    <transition name="pop">
      <section v-if="open" id="connect-panel" class="connect" role="dialog" aria-label="连接到你的 AI 工具">
        <header>
          <span class="plugtile" aria-hidden="true"><Plug :size="16" /></span>
          <h2>连接 Canon 到你的 AI 工具</h2>
          <button class="ghost icon" type="button" aria-label="收起" title="收起" @click="closeAndRefocus">
            <X :size="16" aria-hidden="true" />
          </button>
        </header>

        <p class="body">
          复制接入提示词，在 Claude Code 或 Codex 中执行即可开始查知识库：检索、按小节取正文、服务档案、
          接口契约、库表结构、关系导航，还能反馈问题；有写权限的可以直接改。可见范围与你现在看到的完全一致。
        </p>

        <label v-if="canWrite" class="writeopt">
          <input v-model="allowWrite" type="checkbox" />
          <span>
            允许写入
            <span class="hint">让 agent 能直接改你有写权限的目录。勾选变了再复制会换一枚新的，上一份随即失效。</span>
          </span>
        </label>

        <button ref="copyBtn" class="primary copybtn" type="button" :disabled="busy" @click="copyPrompt">
          <Copy :size="16" aria-hidden="true" />
          {{ busy ? '签发中…' : done ? '再复制一次' : '复制接入提示词' }}
        </button>

        <p v-if="failed" class="notice notice-bad small-note">{{ failed }}</p>
        <CopyFallback v-if="manual" :text="manual" label="接入提示词" />
        <p v-if="!failed" class="foot">
          会用一枚名为「一键接入」的 token，<strong>每次页面刷新后再点都会换新的</strong>，
          上一份配置随即失效。它绑你的账号、只占 1 枚额度，随时可以在
          <RouterLink to="/tokens" @click="ui.closeConnect()">token 页</RouterLink>吊销。
        </p>
      </section>
    </transition>
  </div>
</template>

<style scoped>
/* 离视口右边、底边各 --fab-gap：球落在纸的右下角、内容区的右内边距里，
   压不到正文里的字和控件。球在 DOM 里排在面板前面（键盘顺序），column-reverse 让面板照旧在上。 */
.fab-root {
  position: fixed;
  right: var(--fab-gap);
  bottom: var(--fab-gap);
  z-index: 40;
  display: flex;
  flex-direction: column-reverse;
  align-items: flex-end;
  gap: 12px;
  /* 只有球和弹出层吃点击，中间那段空白不能挡住页面。 */
  pointer-events: none;
}
.fab-root > * {
  pointer-events: auto;
}

/* 球：浅蓝底、蓝色插头，常驻但不抢眼；指上去和展开时才变实心。 */
.ball {
  width: var(--fab-size);
  height: var(--fab-size);
  padding: 0;
  border: 0;
  border-radius: 50%;
  color: var(--accent);
  background: var(--accent-soft);
  transition:
    background 0.16s ease,
    color 0.16s ease;
}
.ball:hover:not(:disabled),
.ball.active,
.ball.active:hover:not(:disabled) {
  background: var(--accent-solid);
  color: #fff;
}
.ball:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 3px;
  border-radius: 50%;
}

/* 弹出层：372px、锚在球正上方、右缘与球对齐。 */
.connect {
  width: min(372px, calc(100vw - 2 * var(--fab-gap)));
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 18px 18px 16px;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
.connect header {
  display: flex;
  align-items: center;
  gap: 10px;
}
.plugtile {
  flex: none;
  display: inline-grid;
  place-items: center;
  width: 30px;
  height: 30px;
  border-radius: var(--r-tile);
  background: var(--accent-soft);
  color: var(--link);
}
.connect h2 {
  flex: 1;
  margin: 0;
  font-size: 0.94rem;
  font-weight: 600;
}

.body {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  line-height: 1.7;
}

.copybtn {
  width: 100%;
  height: 40px;
}

/* 允许写入：勾选框在左，说明在下。 */
.writeopt {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  color: var(--fg);
  font-size: 0.8125rem;
  font-weight: 500;
}
.writeopt input {
  margin-top: 0.2rem;
}
.writeopt .hint {
  display: block;
  margin-top: 0.15rem;
  font-size: 0.75rem;
  font-weight: 400;
}

.foot,
.small-note {
  margin: 0;
  font-size: 0.75rem;
  line-height: 1.65;
  color: var(--fg-dim);
}

.pop-enter-active,
.pop-leave-active {
  transition:
    opacity 0.14s ease,
    transform 0.14s ease;
}
.pop-enter-from,
.pop-leave-to {
  opacity: 0;
  transform: translateY(6px) scale(0.98);
}

@media (prefers-reduced-motion: reduce) {
  .ball,
  .pop-enter-active,
  .pop-leave-active {
    transition: none;
  }
}

/* 手机（≤900px）：球不浮在页面上，入口在导航抽屉底部；面板贴底、左右各留 0.75rem 铺满宽。 */
@media (max-width: 900px) {
  .ball {
    display: none;
  }
  .fab-root {
    left: 0.75rem;
    right: 0.75rem;
    bottom: calc(0.75rem + env(safe-area-inset-bottom, 0px));
    align-items: stretch;
  }
  .connect {
    width: 100%;
  }
}
</style>
