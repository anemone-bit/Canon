<script setup lang="ts">
import { ArrowRight, ChevronRight } from 'lucide-vue-next'

import { dirLabel } from '../lib/layout'
import type { TreeFolder } from '../lib/tree'

/**
 * 目录树里的一层文件夹。递归渲染自己。
 *
 * 只有顶层（depth 0）吸顶——真实目录有四层，每层都吸顶会在窄栏里叠成一摞把可视区吃光。
 * 不配图标：缩进和箭头已经说清了层级。每个文件夹右侧给一个箭头跳到 `/dir/<path>` 的列表页。
 */
defineProps<{
  node: TreeFolder
  depth: number
  /** 展开状态由父级统一持有，键是 folder.path */
  open: Set<string>
}>()

const emit = defineEmits<{ toggle: [path: string] }>()
</script>

<template>
  <div class="level" :style="{ '--indent': `${depth * 0.95 + 0.5}rem` }">
    <template v-for="folder in node.folders" :key="folder.path">
      <div class="folderrow" :class="{ sticky: depth === 0 }">
        <button
          class="folder"
          type="button"
          :aria-expanded="open.has(folder.path)"
          :style="{ paddingLeft: 'var(--indent)' }"
          @click="emit('toggle', folder.path)"
        >
          <ChevronRight
            :size="13"
            :stroke-width="2.4"
            class="caret"
            :class="{ down: open.has(folder.path) }"
            aria-hidden="true"
          />
          <span class="name">{{ dirLabel(folder.path) }}</span>
          <span class="n">{{ folder.count }}</span>
        </button>
        <RouterLink
          class="jump"
          :to="`/dir/${folder.path}`"
          :title="`打开 ${folder.path} 的列表`"
          :aria-label="`打开 ${folder.path} 的列表`"
        >
          <ArrowRight :size="14" aria-hidden="true" />
        </RouterLink>
      </div>

      <NavTree
        v-if="open.has(folder.path)"
        :node="folder"
        :depth="depth + 1"
        :open="open"
        @toggle="emit('toggle', $event)"
      />
    </template>

    <ul v-if="node.docs.length" class="docs">
      <li v-for="d in node.docs" :key="d.basename">
        <RouterLink
          :to="`/doc/${d.basename}`"
          :title="d.title"
          :style="{ paddingLeft: 'calc(var(--indent) + 1.2rem)' }"
        >
          <span class="name">{{ d.title }}</span>
        </RouterLink>
      </li>
    </ul>
  </div>
</template>

<style scoped>
/*
 * 文件夹自己一行：左边是开合按钮，右边是跳列表页的箭头。吸顶落在这个外壳上而
 * 不是按钮上——`<button>` 里不能嵌 `<a>`，两者只能并排。
 */
.folderrow {
  display: flex;
  align-items: center;
  border-radius: var(--r);
  background: var(--bg);
}
.folderrow.sticky {
  position: sticky;
  top: var(--tools-h);
  z-index: 2;
}

.folder {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 0.4rem;
  height: 34px;
  padding-right: 0.6rem;
  border: 0;
  border-radius: var(--r);
  background: transparent;
  cursor: pointer;
  text-align: left;
  color: var(--fg-mid);
  font-size: 0.875rem;
  font-weight: 400;
}
.folder:hover:not(:disabled) {
  background: var(--hover);
  color: var(--fg);
}

.caret {
  flex: none;
  color: var(--fg-dim);
  transition: transform 0.15s ease;
}
.caret.down {
  transform: rotate(90deg);
}
.name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.n {
  flex: none;
  font-size: 0.75rem;
  color: var(--fg-dim);
  font-variant-numeric: tabular-nums;
}

/* hover 才显形，平时不打扰；叠在篇数那个位置上，不占地方。 */
.folderrow {
  position: relative;
}
.jump {
  position: absolute;
  right: 0;
  display: flex;
  align-items: center;
  height: 34px;
  padding: 0 0.4rem;
  color: var(--fg-dim);
  opacity: 0;
  border-radius: var(--r);
}
.folderrow:hover .jump,
.jump:focus-visible {
  opacity: 1;
}
.folderrow:hover .n,
.folderrow:focus-within .n {
  opacity: 0;
}
/* 触屏没有 hover：抽屉是这棵树第一次出现在手机上的地方，opacity: 0 会让箭头
   永远点不到（F7）。没有 hover 能力的输入设备直接常显。 */
@media (hover: none) {
  .jump {
    position: static;
    opacity: 1;
  }
  .folderrow .n {
    opacity: 1;
  }
}
.jump:hover {
  color: var(--accent);
}

.docs {
  list-style: none;
  margin: 0;
  padding: 0;
}
.docs a {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  height: 34px;
  padding-right: 0.6rem;
  border-radius: var(--r);
  color: var(--fg-mid);
  font-size: 0.875rem;
}
.docs a:hover {
  background: var(--hover);
  color: var(--fg);
  text-decoration: none;
}
.docs a.router-link-active {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 500;
}

/* 手机（抽屉里）：文件夹行、文件行与「进目录页」箭头都拉到 38px 高，手指点得中。 */
@media (max-width: 900px) {
  .folder,
  .jump,
  .docs a {
    height: 38px;
  }
}
</style>
