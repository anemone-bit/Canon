<script setup lang="ts">
/**
 * 目录树的一行。递归引用自己渲染子目录（Vue SFC 允许按文件名自引用）。
 *
 * 默认收着（`open` 里没有它就是收着的）。折叠键是 lucide 箭头（不再用 ▸ ▾ 字符），
 * 读屏读「展开 / 收起 目录名」。它嵌在 <label> 里：点它要 preventDefault，不然会顺带把这一行的勾也点掉。
 * 复选框自己带 aria-label（目录名），不然读屏会把折叠键、角标、篇数一起念成它的名字。
 * 下层有例外时复选框是「部分」态（indeterminate，读屏读 mixed）。
 * 全库放行的角色也不上锁——这一行不再需要知道它是不是全库放行。
 */
import { ChevronDown, ChevronRight, Folder } from 'lucide-vue-next'
import { nextTick } from 'vue'

import type { ScopeNode } from '../lib/scopes'

const props = defineProps<{
  node: ScopeNode
  open: Record<string, boolean>
  isVisible: (path: string) => boolean
  isPartial: (node: ScopeNode) => boolean
  ruleAt: (path: string) => { prefix: string; allow: boolean } | undefined
  why: (path: string) => string
  /** 锁住的目录（可写范围树里的受保护目录）：复选框不可点，标「受保护」 */
  isLocked?: (path: string) => boolean
}>()
const emit = defineEmits<{ (e: 'flip', path: string): void }>()

function toggleFold(event: Event) {
  event.preventDefault()
  props.open[props.node.path] = !props.open[props.node.path]
}

/**
 * 浏览器点复选框时会先清掉 indeterminate；点完它仍是「部分」时 vnode 上的值没变（true → true），
 * Vue 不会补写 DOM，框就显示成普通的「没勾」——收着的例外又被藏起来了。等新规则渲染完，手动补回来。
 */
function onChange(event: Event) {
  const box = event.target as HTMLInputElement
  emit('flip', props.node.path)
  void nextTick(() => {
    box.indeterminate = props.isPartial(props.node)
  })
}
</script>

<template>
  <label
    class="row"
    :class="{
      on: isVisible(node.path),
      denied: ruleAt(node.path) && !ruleAt(node.path)!.allow,
    }"
    :title="why(node.path)"
  >
    <input
      type="checkbox"
      :aria-label="node.name"
      :checked="isVisible(node.path)"
      :indeterminate="isPartial(node)"
      :disabled="isLocked?.(node.path)"
      @change="onChange"
    />
    <button
      v-if="node.children.length"
      type="button"
      class="twist"
      :aria-expanded="!!open[node.path]"
      :aria-label="`${open[node.path] ? '收起' : '展开'} ${node.name}`"
      @click="toggleFold"
    >
      <ChevronDown v-if="open[node.path]" :size="13" aria-hidden="true" />
      <ChevronRight v-else :size="13" aria-hidden="true" />
    </button>
    <span v-else class="twist flat" aria-hidden="true" />
    <Folder :size="15" class="ficon" aria-hidden="true" />
    <span class="name">{{ node.name }}</span>
    <span v-if="node.tier" class="tiertag" :data-tier="node.tier">{{ node.tier }}</span>
    <span class="docs">{{ node.total }} 篇</span>
    <span v-if="isLocked?.(node.path)" class="badge badge-unknown">受保护</span>
    <span
      v-else-if="ruleAt(node.path)"
      class="badge"
      :class="ruleAt(node.path)!.allow ? 'badge-info' : 'badge-warn'"
    >
      {{ ruleAt(node.path)!.allow ? '就地放行' : '就地扣掉' }}
    </span>
  </label>

  <ul v-if="node.children.length && open[node.path]" class="level">
    <li v-for="kid in node.children" :key="kid.path">
      <ScopeTreeRow
        :node="kid"
        :open="open"
        :is-visible="isVisible"
        :is-partial="isPartial"
        :rule-at="ruleAt"
        :why="why"
        :is-locked="isLocked"
        @flip="(p) => emit('flip', p)"
      />
    </li>
  </ul>
</template>

<style scoped>
/* 每下一层缩进 24px。 */
.level {
  list-style: none;
  margin: 0;
  padding-left: 1.5rem;
}
/* 折叠键：lucide 箭头的小图标键。宽高在下面共用的那段里（桌面 1.1rem、手机 2rem）。 */
.twist {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
  border: 0;
  border-radius: 4px;
  background: none;
  color: var(--fg-dim);
}
.twist:hover:not(:disabled) {
  background: var(--hover);
  color: var(--fg);
}
.row.denied > .name {
  text-decoration: line-through;
}
</style>

<!--
  目录树一行的样子：子目录行（本组件）与 ScopeTree.vue 里「根级规则文档」那一行共用（access-admin
  从前根级行把这几条抄了一份）。scoped 样式跨不过组件，所以这一段不 scoped，全部挂在
  .scopetree 下面，不外溢到别处。
-->
<style>
.scopetree .row {
  display: flex;
  /* 放不下时整段换行（篇数、角标掉到下一行），不把名字在单词中间折开。 */
  flex-wrap: wrap;
  align-items: center;
  gap: 0 0.45rem;
  min-height: 32px;
  padding: 0 0.5rem;
  border-radius: var(--r);
  cursor: pointer;
}
.scopetree .row:hover {
  background: var(--hover);
}
.scopetree .row input {
  margin: 0;
}
/* 折叠键与根级行的占位同宽，文件夹图标才对得齐。 */
.scopetree .twist {
  flex: none;
  width: 1.1rem;
  height: 1.1rem;
}
.scopetree .ficon {
  flex: none;
  color: var(--fg-dim);
}
/* break-word 而不是 anywhere：anywhere 让名字的最小宽度变成一个字，flex 先把它挤窄、在单词中间折开
   （business_documentati / on）；break-word 只在一整行都放不下这个词时才折。 */
.scopetree .name {
  min-width: 0;
  overflow-wrap: break-word;
}
.scopetree .row.on > .name {
  font-weight: 500;
}
/* 看不见的目录用弱化色，不用 opacity——半透明的字对比度说不准（A-14）。 */
.scopetree .row:not(.on) > .name {
  color: var(--fg-dim);
}
.scopetree .tiertag,
.scopetree .docs {
  flex: none;
  white-space: nowrap;
}
.scopetree .docs {
  color: var(--fg-dim);
  font-size: 0.8rem;
  font-variant-numeric: tabular-nums;
}
/* 手机：折叠键（与根级行的占位）32×32，手指点得中（原来只有 18×18）。 */
@media (max-width: 900px) {
  .scopetree .twist {
    width: 2rem;
    height: 2rem;
  }
}
</style>
