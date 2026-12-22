<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AgentDrawer from './AgentDrawer.vue'
import AppRail from './AppRail.vue'
import AppSidebar from './AppSidebar.vue'
import ConnectFab from './ConnectFab.vue'
import LarkReturn from './LarkReturn.vue'
import NavSidebar from './NavSidebar.vue'
import ToastHost from './ToastHost.vue'
import TopBar from './TopBar.vue'
import { restoreFocus, trapTab } from '../lib/focusTrap'
import { useUi } from '../stores/ui'

/**
 * 应用外壳：浅底上左边一条图标栏（AppRail），右边一张白纸，所有页面都在纸上。
 *
 * 纸不是单独的滚动容器：整页照旧由窗口滚动，纸的四条圆角边是一层固定在视口上的框（.shell::before）
 * 盖出来的。这样吸顶、锚点、后退时恢复滚动位置都还是浏览器自己那一套。
 * 目录树是纸上左边的一栏，只在读文档的几页出现（路由的 meta.tree），能收起来，收放会记住。
 * ≤900px 时图标栏和目录树都不占位，改由顶栏汉堡打开的抽屉承载。
 */
const ui = useUi()
const route = useRoute()

const hasTree = computed(() => route.meta.tree === true)
const treeShown = computed(() => hasTree.value && ui.treeOpen)

// 铺满页（/ask、/graph）：路由带 meta.bleed 的页面，桌面上内容区不留内边距，页面自己贴着
// 顶栏与纸的底边排。
const bleed = computed(() => route.meta.bleed === true)

/**
 * 「跳到正文」：从前每一页都要先 Tab 过导航与目录树二三十项才到正文。
 * 不走 `href="#main"` 的哈希导航——路由会把它当成一次跳转，库健康页还会拿 #main 去认页签；
 * 直接把焦点交给内容区，下一次 Tab 就从正文第一项开始。
 */
const mainEl = ref<HTMLElement | null>(null)
function toMain() {
  const el = mainEl.value
  if (!el) return
  // 只在这一下挂 tabindex=-1、失焦就摘：常驻的话，鼠标点正文里任何不可聚焦的地方都会把焦点给 <main>，
  // 下一次 Tab 从正文第一项重来、整页跳回顶部。
  el.setAttribute('tabindex', '-1')
  el.focus()
  el.addEventListener('blur', () => el.removeAttribute('tabindex'), { once: true })
}

// 抽屉关掉：任何一次导航都该关——不管是换路由还是同页面改 query。
watch(
  () => route.fullPath,
  () => ui.closeNavDrawer(),
)

function onKeydown(event: KeyboardEvent) {
  if (!ui.navDrawerOpen) return
  if (event.key === 'Escape') {
    // 抽屉里的目录过滤框用输入法打字时，Esc 是取消组字，不是关抽屉
    if (event.isComposing || event.keyCode === 229) return
    ui.closeNavDrawer()
    return
  }
  // 挂在 window 上而不是抽屉上：点了抽屉里不可聚焦的地方，焦点落到 <body>，抽屉上收不到这一下 Tab。
  if (drawerEl.value) trapTab(event, drawerEl.value)
}

// 抽屉里点了链接就该关（F6a）：停在当前路由上点同一个导航项不会改 fullPath，
// 上面那个 watch(route.fullPath) 压根不会触发，抽屉留在原地挡住页面。这里不认
// 路由变化，只认「点的是不是一个 <a>」——冒泡到侧栏根节点上一次性兜底，不用在
// 每个导航项上分别挂处理。
function onDrawerClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  if (target?.closest('a')) ui.closeNavDrawer()
}

/**
 * 导航抽屉的焦点：它是 aria-modal 的对话框——打开时焦点进「关闭导航」、
 * Tab 在抽屉里绕圈，关上时还给打开它的汉堡键。从前焦点留在外面，Tab 走进被遮罩盖住的正文，
 * Esc 关掉后掉到 <body>。关上时焦点已经去了别处（抽屉里点了链接、新页面拿走了焦点）就不抢；
 * 打开它的那颗键不在了，用顶栏的汉堡键兜底。
 */
const drawerEl = ref<HTMLElement | null>(null)
let drawerOpener: HTMLElement | null = null

watch(
  () => ui.navDrawerOpen,
  async (open) => {
    if (open) {
      drawerOpener = document.activeElement instanceof HTMLElement ? document.activeElement : null
      await nextTick()
      drawerEl.value?.querySelector<HTMLElement>('[aria-label="关闭导航"]')?.focus()
      return
    }
    const back = drawerOpener
    drawerOpener = null
    await nextTick()
    if (document.activeElement === null || document.activeElement === document.body) {
      restoreFocus([back, document.querySelector<HTMLElement>('.topbar .menu')])
    }
  },
)

// 抽屉开着时把窗口拉宽过桌面断点也该关（F6b）：不然窄屏抽屉的遮罩会叠在桌面布局上，
// 桌面自己的图标栏已经顶上了，抽屉纯属多余。断点跟 AppShell 的 @media (max-width: 900px)
// 对齐。
let desktopQuery: MediaQueryList | null = null
function onDesktopChange(event: MediaQueryListEvent) {
  if (event.matches) ui.closeNavDrawer()
}

onMounted(() => {
  window.addEventListener('keydown', onKeydown)
  desktopQuery = window.matchMedia('(min-width: 901px)')
  desktopQuery.addEventListener('change', onDesktopChange)
})
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  desktopQuery?.removeEventListener('change', onDesktopChange)
})
</script>

<template>
  <div class="shell">
    <a class="skiplink" href="#main" @click.prevent="toMain">跳到正文</a>
    <AppRail class="apprail" />
    <div class="sheet" :class="{ withtree: treeShown }">
      <!-- 目录树用 v-show 不用 v-if：展开状态、过滤词、滚动位置都在它内部，换页时不该清零；
           它的 onMounted 又是 nav.load() 的调用点，别的页面的面包屑也要用这份清单。 -->
      <NavSidebar v-show="treeShown" id="doctree" class="treecol" />
      <div class="main">
        <TopBar />
        <main id="main" ref="mainEl" class="content" :class="{ bleed }">
          <LarkReturn />
          <slot />
        </main>
      </div>
    </div>

    <div
      v-if="ui.navDrawerOpen"
      ref="drawerEl"
      class="navdrawer"
      role="dialog"
      aria-modal="true"
      aria-label="导航"
    >
      <div class="scrim" @click="ui.closeNavDrawer()" />
      <AppSidebar
        class="drawerside"
        @close="ui.closeNavDrawer()"
        @click="onDrawerClick"
      />
    </div>

    <AgentDrawer />
    <ConnectFab />
    <ToastHost />
  </div>
</template>

<style scoped>
.shell {
  display: grid;
  grid-template-columns: var(--rail-w) minmax(0, 1fr);
  width: 100%;
  min-height: 100vh;
}
/* 纸的边框：固定在视口上的一圈底色，中间按纸的圆角挖空。内容从它底下滚过去，纸看着就一直停在原地。
   左边那一段会盖到图标栏上，所以图标栏的层级要比它高。 */
.shell::before {
  content: '';
  position: fixed;
  inset: var(--sheet-gap) var(--sheet-gap) var(--sheet-gap) var(--rail-w);
  z-index: 40;
  border-radius: var(--r-sheet);
  box-shadow: 0 0 0 40px var(--ground);
  pointer-events: none;
}

.apprail {
  position: sticky;
  top: 0;
  z-index: 41;
  height: 100vh;
}

.sheet {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  min-height: calc(100vh - 2 * var(--sheet-gap));
  margin: var(--sheet-gap) var(--sheet-gap) var(--sheet-gap) 0;
  border-radius: var(--r-sheet);
  background: var(--bg);
}
.sheet.withtree {
  grid-template-columns: var(--tree-w) minmax(0, 1fr);
}
.treecol {
  position: sticky;
  top: var(--sheet-gap);
  height: calc(100vh - 2 * var(--sheet-gap));
  border-right: 1px solid var(--line);
}

.main {
  min-width: 0;
  display: flex;
  flex-direction: column;
}

.content {
  flex: 1;
  min-width: 0;
  padding: 1.25rem 3rem 5rem;
}
/* 正文容器被「跳到正文」聚焦时不画框：它只是 Tab 序列的新起点，不是控件。 */
.content:focus {
  outline: none;
}

/* 跳到正文：平时藏在视口上方，Tab 到它才滑下来。fixed 定位不占外壳栅格的格子。 */
.skiplink {
  position: fixed;
  top: 0.5rem;
  left: 0.75rem;
  z-index: 100;
  padding: 0.45rem 0.9rem;
  border-radius: var(--r);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
  color: var(--link);
  font-weight: 500;
  transform: translateY(-200%);
}
.skiplink:focus-visible {
  transform: none;
  text-decoration: none;
}
/* 铺满页（meta.bleed）：只在桌面清掉内边距。手机上 /ask 仍是普通的堆叠页，保留
   普通页的内边距——底部那 4rem 让发送键避开右下角的接入球。 */
@media (min-width: 901px) {
  .content.bleed {
    padding: 0;
  }
}

.navdrawer {
  position: fixed;
  inset: 0;
  z-index: 60;
}
.scrim {
  position: absolute;
  inset: 0;
  background: rgb(20 38 56 / 0.32);
}
.drawerside {
  position: absolute;
  top: 0;
  bottom: 0;
  left: 0;
  width: min(300px, 86vw);
  box-shadow: var(--shadow-lg);
}

@media (max-width: 900px) {
  .shell,
  .sheet.withtree {
    grid-template-columns: minmax(0, 1fr);
  }
  .shell::before,
  .apprail,
  .treecol {
    display: none;
  }
  .sheet {
    margin: 0;
    border-radius: 0;
  }
  .content {
    padding: 0.75rem 1.15rem 4rem;
  }
}
</style>
