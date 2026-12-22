<script setup lang="ts">
import { Ellipsis, FolderInput, HistoryIcon, MessageSquareWarning, Pencil, Trash2, Waypoints } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'

import { isWriter, writebackOn } from '../lib/access'
import { stepMenu } from '../lib/tablist'
import { useFeedback } from '../stores/feedback'
import { useSession } from '../stores/session'

/**
 * 文档页顶栏的图标按钮：看局部关系图、编辑（能写这篇的人）、「⋯」。
 *
 * 「⋯」里的菜单项：所有人「反馈问题」「修改历史」；写权限者「移动 / 改名」
 * 「删除」（提案）。写回关着时只剩「修改历史」——它是只读的 git 历史，
 * 不受开关影响，所以「⋯」一直在。「⋯」与「反馈问题」上带这篇尚未关闭的贡献数，
 * 提交前就看得到别人是不是已经提过。
 *
 * 能不能写这篇：后端在 /api/doc/{basename}/contributions 里回 can_write（文档页拉它，存在 feedback store）；
 * 没回（旧后端、还没拉到）就按「有没有任何写权限」画——画多了也只是提交时被后端拦下并说明原因。
 *
 * 菜单点外面、按 Esc、点了其中一项、换了一篇文档都会关；Esc 关掉时焦点回到「⋯」。
 */
const props = defineProps<{ basename: string }>()
const store = useSession()
const feedback = useFeedback()

const on = computed(() => writebackOn(store.session))
const openCount = computed(() => (on.value ? feedback.openFor(props.basename).length : 0))
const canWrite = computed(() => on.value && (feedback.canWriteFor(props.basename) ?? isWriter(store.session)))
const moreLabel = computed(() =>
  openCount.value ? `更多操作（本篇 ${openCount.value} 条反馈还没处理完）` : '更多操作',
)

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)

function close(refocus = false) {
  if (!open.value) return
  open.value = false
  if (refocus) void nextTick(() => trigger.value?.focus())
}

function onDocumentClick(event: MouseEvent) {
  if (root.value && !root.value.contains(event.target as Node)) close()
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') close(true)
}

const menu = ref<HTMLElement | null>(null)

function items(): HTMLElement[] {
  return [...(menu.value?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [])]
}

/** 打开时焦点落到第一项（WAI-ARIA menu），鼠标点开也一样，接着就能用方向键。 */
async function toggle() {
  open.value = !open.value
  if (!open.value) return
  await nextTick()
  items()[0]?.focus()
}

/** 上下键在菜单项之间走、两头绕回，Home / End 到头尾；Tab 离开菜单就收起（焦点照常往下走）。 */
function onMenuKeydown(event: KeyboardEvent) {
  if (event.key === 'Tab') {
    // 焦点所在的菜单项马上被移除，先还给「⋯」，Tab 才从它往下走（不靠浏览器猜）
    trigger.value?.focus()
    close()
    return
  }
  const list = items()
  const next = stepMenu(list.length, list.indexOf(document.activeElement as HTMLElement), event.key)
  if (next === null) return
  event.preventDefault()
  list[next]?.focus()
}

/** 不带引文：反馈对话框会用这篇 10 秒内记下的选区（手机上从这里进）。 */
function feedbackNow() {
  feedback.ask(props.basename)
}

watch(
  () => props.basename,
  () => close(),
)

// 这篇的反馈对话框关上之后（取消、Esc、提交成功）：打开它的那颗键多半已经没了——「⋯」菜单收起了、划词浮钮移除了——
// 原生 <dialog> 关闭时想还焦点的对象不在，焦点会掉到 <body>（Global Constraints 不许）。这时交给「⋯」：它在每篇
// 文档的顶栏里都在，也是键盘用户的常规入口。焦点已经有好去处（浏览器还回去了）就不抢。
watch(
  () => feedback.request?.basename === props.basename,
  (isOpen, wasOpen) => {
    if (isOpen || !wasOpen) return
    void nextTick(() => {
      const active = document.activeElement
      if (!active || active === document.body || !active.isConnected) trigger.value?.focus()
    })
  },
)

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div ref="root" class="docactions">
    <RouterLink
      class="button ghost icon graph"
      :to="{ name: 'graph', query: { scope: 'local', key: basename } }"
      title="看局部关系图"
      aria-label="看局部关系图"
    >
      <Waypoints :size="18" aria-hidden="true" />
    </RouterLink>
    <RouterLink
      v-if="canWrite"
      class="button ghost icon"
      :to="{ name: 'propose', query: { basename, kind: 'edit' } }"
      title="编辑"
      aria-label="编辑"
    >
      <Pencil :size="17" aria-hidden="true" />
    </RouterLink>

    <button
      ref="trigger"
      type="button"
      class="ghost icon more"
      :title="moreLabel"
      :aria-label="moreLabel"
      aria-haspopup="menu"
      :aria-expanded="open"
      @click="toggle"
    >
      <Ellipsis :size="18" aria-hidden="true" />
      <span v-if="openCount" class="cnt num" aria-hidden="true">{{ openCount }}</span>
    </button>
    <!-- 菜单项 tabindex=-1：靠上下键走，不占 Tab 序列（WAI-ARIA menu）。 -->
    <div
      v-if="open"
      ref="menu"
      class="menu"
      role="menu"
      aria-label="更多操作"
      @click="close()"
      @keydown="onMenuKeydown"
    >
      <button v-if="on" type="button" role="menuitem" tabindex="-1" class="item" @click="feedbackNow">
        <MessageSquareWarning :size="15" aria-hidden="true" />反馈问题<span v-if="openCount" class="n num">{{ openCount }}</span>
      </button>
      <RouterLink role="menuitem" tabindex="-1" class="item" :to="`/history/${basename}`">
        <HistoryIcon :size="15" aria-hidden="true" />修改历史
      </RouterLink>
      <template v-if="canWrite">
        <div class="sep" role="separator" />
        <RouterLink
          role="menuitem"
          tabindex="-1"
          class="item"
          :to="{ name: 'propose', query: { basename, kind: 'move' } }"
        >
          <FolderInput :size="15" aria-hidden="true" />移动 / 改名
        </RouterLink>
        <RouterLink
          role="menuitem"
          tabindex="-1"
          class="item danger"
          :to="{ name: 'propose', query: { basename, kind: 'delete' } }"
        >
          <Trash2 :size="15" aria-hidden="true" />删除
        </RouterLink>
      </template>
    </div>
  </div>
</template>

<style scoped>
.docactions {
  position: relative;
  display: flex;
  align-items: center;
  gap: 0.15rem;
  flex: none;
}

.more {
  position: relative;
}
/* 「⋯」右上角的计数：实心蓝底白字（白字落在 --accent-solid 上，tokens.spec 的 WHITE_ON 里有）。 */
.cnt {
  position: absolute;
  top: 1px;
  right: 1px;
  min-width: 15px;
  height: 15px;
  padding: 0 3px;
  border-radius: var(--pill);
  background: var(--accent-solid);
  color: #fff;
  font-size: 0.625rem;
  font-weight: 600;
  line-height: 15px;
  text-align: center;
}

/* 浮层：白底、圆角 14、浮层阴影。 */
.menu {
  position: absolute;
  top: calc(100% + 6px);
  right: 0;
  z-index: 40;
  min-width: 11rem;
  padding: 0.3rem;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
.item {
  display: flex;
  align-items: center;
  gap: 0.55rem;
  padding: 0.45rem 0.6rem;
  border-radius: var(--r);
  color: var(--fg);
  font-size: 0.86rem;
}
/* 「反馈问题」是一颗按钮：卸掉全站 button 的描边、居中与字重，和旁边的链接项长得一样。 */
button.item {
  justify-content: flex-start;
  width: 100%;
  border: 0;
  background: none;
  font-weight: 400;
}
.item:hover,
button.item:hover:not(:disabled) {
  background: var(--hover);
  color: var(--fg);
  text-decoration: none;
}
.item svg {
  color: var(--fg-dim);
}
.item .n {
  margin-left: auto;
  padding: 0 0.4rem;
  border-radius: var(--pill);
  background: var(--bg-sunken);
  color: var(--fg-mid);
  font-size: 0.72rem;
  font-weight: 500;
}
.item.danger,
.item.danger svg {
  color: var(--bad);
}
.item.danger:hover {
  background: var(--bad-bg);
  color: var(--bad);
}
.sep {
  height: 1px;
  margin: 0.3rem 0.4rem;
  background: var(--line);
}

/* 手机上顶栏挤：关系图入口右栏底部还有一颗，这里先收起；「⋯」保留、放大到 44，菜单项 40 高。 */
@media (max-width: 900px) {
  .graph {
    display: none;
  }
  .docactions button.icon {
    width: 44px;
    height: 44px;
  }
  .item {
    min-height: 40px;
  }
}
</style>
