<script setup lang="ts">
import { ChevronRight, Menu, MessageCircle, PanelLeft, Search } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import DocActions from './DocActions.vue'
import { crumbsFor } from '../lib/crumbs'
import { useAgent } from '../stores/agent'
import { useNav } from '../stores/nav'
import { useUi } from '../stores/ui'

/**
 * 纸顶上的一行：面包屑、文档页的几颗图标键、搜索框、问答入口；读文档的几页左边多一颗收放目录树的键。
 * 首页自己有大搜索框和问答键，桌面上不画这一行。窄屏左侧换成汉堡键开导航抽屉。
 */
const agent = useAgent()
const nav = useNav()
const ui = useUi()
const router = useRouter()
const route = useRoute()

const q = ref(String(route.query.q ?? ''))

const crumbs = computed(() =>
  crumbsFor(typeof route.name === 'string' ? route.name : null, route.params, nav.docs),
)

/** 检索页自己有一个大搜索框，顶栏再放一个就是两个。 */
const showSearch = computed(() => route.name !== 'search')

const hasTree = computed(() => route.meta.tree === true)
const treeLabel = computed(() => (ui.treeOpen ? '收起目录' : '展开目录'))

/** 文档页右上角多两个图标按钮：看局部关系图、「⋯」。 */
const docBasename = computed(() =>
  route.name === 'doc' ? String(route.params.basename ?? '') : null,
)

function submit() {
  const text = q.value.trim()
  if (!text) return
  void router.push({ name: 'search', query: { q: text } })
}
</script>

<template>
  <header class="topbar" :class="{ home: route.name === 'home' }">
    <button type="button" class="ghost icon menu" aria-label="打开导航" @click="ui.openNavDrawer()">
      <Menu :size="20" aria-hidden="true" />
    </button>

    <button
      v-if="hasTree"
      type="button"
      class="ghost icon treebtn"
      :aria-label="treeLabel"
      :title="treeLabel"
      aria-controls="doctree"
      :aria-expanded="ui.treeOpen"
      @click="ui.toggleTree()"
    >
      <PanelLeft :size="18" :stroke-width="1.6" aria-hidden="true" />
    </button>

    <nav class="crumbs" :class="{ solo: crumbs.length === 1 }" aria-label="面包屑">
      <template v-for="(c, i) in crumbs" :key="`${i}-${c.label}`">
        <ChevronRight v-if="i > 0" :size="13" class="sep" aria-hidden="true" />
        <RouterLink v-if="c.to" :to="c.to" class="crumb">{{ c.label }}</RouterLink>
        <span
          v-else
          class="crumb"
          :class="{ current: i === crumbs.length - 1 }"
          :aria-current="i === crumbs.length - 1 ? 'page' : undefined"
        >
          {{ c.label }}
        </span>
      </template>
    </nav>

    <DocActions v-if="docBasename" :basename="docBasename" />

    <form v-if="showSearch" class="quicksearch" role="search" @submit.prevent="submit">
      <Search :size="16" aria-hidden="true" />
      <input v-model="q" type="search" placeholder="搜索" aria-label="检索" />
    </form>
    <RouterLink v-if="showSearch" to="/search" class="button ghost icon searchicon" aria-label="检索">
      <Search :size="20" aria-hidden="true" />
    </RouterLink>

    <button
      type="button"
      class="ghost ask"
      title="问答（右侧抽屉）"
      :aria-pressed="agent.drawerOpen"
      @click="agent.drawerOpen = !agent.drawerOpen"
    >
      <MessageCircle :size="17" :stroke-width="1.8" aria-hidden="true" />
      <span class="asklabel">问答</span>
    </button>
  </header>
</template>

<style scoped>
/* 顶栏没有底线：底下垫一小段渐隐，内容滚到这里是淡出去的。 */
.topbar {
  position: sticky;
  top: var(--sheet-gap);
  z-index: 30;
  display: flex;
  align-items: center;
  gap: 0.6rem;
  height: var(--topbar-h);
  padding: 0 1.25rem 0 3rem;
  border-radius: var(--r-sheet) var(--r-sheet) 0 0;
  background: var(--bg);
}
.topbar::after {
  content: '';
  position: absolute;
  inset: 100% 0 auto;
  height: 14px;
  background: linear-gradient(var(--bg), transparent);
  pointer-events: none;
}
.treebtn {
  margin-left: -1.9rem;
}

.menu,
.searchicon {
  display: none;
}

.crumbs {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  flex: 1;
  min-width: 0;
  overflow: hidden;
  font-size: 0.86rem;
}
.crumb {
  color: var(--fg-dim);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 16rem;
}
a.crumb:hover {
  color: var(--fg);
  text-decoration: none;
}
/* .crumbs 为了省略号是 overflow: hidden：往外扩的焦点环会被裁掉左、上、下三边，往里收。 */
.crumb:focus-visible {
  outline-offset: -2px;
}
.crumb.current {
  color: var(--fg-mid);
}
.sep {
  flex: none;
  color: var(--fg-dim);
}

.quicksearch {
  display: flex;
  align-items: center;
  gap: 0.55rem;
  flex: none;
  width: 220px;
  height: 38px;
  padding: 0 1rem;
  border-radius: var(--pill);
  background: var(--bg-soft);
  color: var(--fg-dim);
}
.quicksearch:focus-within {
  box-shadow: 0 0 0 2px color-mix(in srgb, var(--accent) 45%, transparent);
}
/* 聚焦光环画在外层 form 上，里面的输入框要把全局样式卸干净。 */
.quicksearch input,
.quicksearch input:hover,
.quicksearch input:focus {
  flex: 1;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  box-shadow: none;
  font-size: 0.86rem;
}

.ask {
  flex: none;
  height: 38px;
  border-radius: var(--pill);
  color: var(--fg-mid);
}
.ask:hover:not(:disabled),
.ask[aria-pressed='true'],
.ask[aria-pressed='true']:hover:not(:disabled) {
  background: var(--accent-soft);
  color: var(--accent);
}

/* 只有一级时就是页面标题，下面马上又写一遍：桌面上不画（手机上顶栏要靠它说这是哪一页）。 */
@media (min-width: 901px) {
  .topbar.home {
    display: none;
  }
  .crumbs.solo {
    visibility: hidden;
  }
}

@media (max-width: 900px) {
  .topbar {
    gap: 0.25rem;
    padding: 0 0.4rem;
    border-radius: 0;
  }
  .treebtn {
    display: none;
  }
  /*
   * 触控区 44×44。
   *
   * `.searchicon` 是 `.button.icon`（base.css，2 个类选择器）撞了同样 2 个选择器
   * 权重的 `.searchicon[data-v-xxx]`——打平后谁赢看两段 <style> 谁在文档里靠后，
   * 而这取决于模块执行顺序（TopBar 在 main.ts 里比 base.css 先执行，它的
   * <style> 反而排在 base.css 前面），构建工具换个版本顺序就可能倒过来。
   * 加 `.topbar` 前缀多算一层类选择器，稳定压过 base.css，不用赌顺序。
   */
  .topbar .menu,
  .topbar .searchicon {
    display: inline-flex;
    width: 44px;
    height: 44px;
  }
  .crumb:not(.current),
  .sep {
    display: none;
  }
  .quicksearch {
    display: none;
  }
  .ask {
    width: 44px;
    height: 44px;
    padding: 0;
  }
  .asklabel {
    display: none;
  }
}
</style>
