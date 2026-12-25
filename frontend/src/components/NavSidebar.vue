<script setup lang="ts">
import { ChevronsDownUp, ChevronsUpDown } from 'lucide-vue-next'
import { computed, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import NavTree from './NavTree.vue'
import { useNav } from '../stores/nav'
import { buildTree, filterTree } from '../lib/tree'
import type { TreeFolder } from '../lib/tree'

const nav = useNav()
const route = useRoute()

/**
 * 文件夹的开合状态，键是目录的完整相对路径。
 *
 * 从前这个键要带 `zone::` 前缀，防止两个 zone 里同名的 `account/` 一起开合。
 * 现在树只有一棵、路径天然唯一，前缀没了。
 */
const openFolders = ref<Set<string>>(new Set())
const filter = ref('')

const needle = computed(() => filter.value.trim().toLowerCase())

const tree = computed(() => buildTree(nav.docs))
const shown = computed(() => (needle.value ? filterTree(tree.value, needle.value) : tree.value))

/**
 * `set` 拿到的是模板里自动解包过的 Set（Vue 对 `<script setup>` 里的 ref 在模板
 * 表达式里一律解包，包括作为函数实参传递的场合），不是 Ref 本身。所以这里直接
 * 在原地增删——`ref(new Set())` 的 `.value` 是 Vue 包过的 reactive Set，
 * add/delete 一样能触发响应式更新，不需要再手动克隆重建。
 */
function toggle(set: Set<string>, path: string) {
  if (set.has(path)) set.delete(path)
  else set.add(path)
}

function setAll(node: TreeFolder | null, set: Set<string>, on: boolean) {
  if (!node) return
  const walk = (n: TreeFolder) => {
    for (const f of n.folders) {
      if (on) set.add(f.path)
      else set.delete(f.path)
      walk(f)
    }
  }
  walk(node)
}

function collapseAll() {
  openFolders.value = new Set()
}

/** 当前页面在哪个目录：目录页看路径，文档页到清单里反查。 */
const here = computed(() => {
  const path = typeof route.params.path === 'string' ? route.params.path : null
  const basename = typeof route.params.basename === 'string' ? route.params.basename : null
  const hit = basename ? nav.docs.find((d) => d.basename === basename) : undefined
  return path ?? hit?.dir ?? null
})

/**
 * 跟着当前页面把沿途目录摊开。
 *
 * 全量文档在手，`/doc/:basename` 也能反查到它的 `dir`，一路开到底。
 */
function follow() {
  const dir = here.value
  if (!dir || dir === '.') return
  const next = new Set(openFolders.value)
  const parts = dir.split('/')
  for (let i = 1; i <= parts.length; i += 1) next.add(parts.slice(0, i).join('/'))
  openFolders.value = next
}

onMounted(async () => {
  await nav.load()
  follow()
})
watch(() => route.fullPath, follow)
// 清单到了、或者正看着的这篇被移走了。别处的增减不算：自己收起来的目录不该又被摊开。
watch(here, follow)

/** 过滤命中时把沿途的文件夹自动摊开，否则还得一层层点下去才看得到。 */
watch(needle, (key) => {
  if (!key) return
  setAll(shown.value, openFolders.value, true)
})
</script>

<template>
  <section class="treepanel" aria-label="知识库目录">
    <div class="tools">
      <input v-model="filter" type="search" placeholder="过滤目录" aria-label="过滤" />
      <button
        v-if="tree.folders.length > 1 && !needle && !openFolders.size"
        type="button"
        class="ghost icon"
        title="全部展开"
        aria-label="全部展开"
        @click="setAll(tree, openFolders, true)"
      >
        <ChevronsUpDown :size="15" aria-hidden="true" />
      </button>
      <button
        v-if="openFolders.size"
        type="button"
        class="ghost icon"
        title="全部收起"
        aria-label="全部收起"
        @click="collapseAll"
      >
        <ChevronsDownUp :size="15" aria-hidden="true" />
      </button>
    </div>

    <div v-if="nav.loading && !nav.docs.length" class="loading">
      <div v-for="i in 7" :key="i" class="skeleton" :style="{ width: `${88 - i * 5}%` }" />
    </div>

    <NavTree
      v-if="shown"
      :node="shown"
      :depth="0"
      :open="openFolders"
      @toggle="(p: string) => toggle(openFolders, p)"
    />
    <p v-if="!shown && !nav.loading" class="hint indent">
      没有匹配的文档
      <template v-if="needle">
        ·
        <RouterLink :to="{ name: 'search', query: { q: filter } }">
          去全库检索「{{ filter }}」
        </RouterLink>
      </template>
    </p>
  </section>
</template>

<style scoped>
/*
 * 目录树面板：自己滚动。桌面上是纸左边的一栏，手机上在导航抽屉里。
 * 过滤框吸顶，滚到哪儿都能改条件；顶层文件夹行吸在过滤框下面（NavTree 里用 --tools-h）。
 */
.treepanel {
  --tools-h: 66px;

  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 0 14px 1.5rem;
  font-size: 0.875rem;
  scrollbar-color: transparent transparent;
  /* 键盘 Tab 到树里时，被滚进视野的那一行别贴着滚动盒子的边：上面让出吸顶的过滤框与顶层文件夹行，
     下面留一点，焦点环不被裁。 */
  scroll-padding: calc(var(--tools-h) + 40px) 0 8px;
}
.treepanel:hover {
  scrollbar-color: var(--line-strong) transparent;
}

.tools {
  position: sticky;
  top: 0;
  z-index: 5;
  display: flex;
  align-items: center;
  gap: 2px;
  height: var(--tools-h);
  background: var(--bg);
}
.tools input {
  flex: 1;
  min-width: 0;
  height: 34px;
  padding: 0 0.9rem;
  border-color: transparent;
  border-radius: var(--pill);
  background: var(--bg-soft);
  font-size: 0.8438rem;
}
.tools .icon {
  width: 30px;
  height: 30px;
  color: var(--fg-dim);
}

.loading {
  padding: 0.4rem 0.3rem;
}

.indent {
  padding-left: 0.5rem;
}

/* 手机（抽屉里）：过滤框与展开 / 收起键拉到手指点得中的高度。 */
@media (max-width: 900px) {
  .tools input {
    height: 40px;
  }
  .tools .icon {
    width: 40px;
    height: 40px;
  }
}
</style>
