<script setup lang="ts">
/**
 * 角色可见范围的目录树。
 *
 * 勾父目录 = 放行整棵；取消它下面某个子目录 = 在那一层记一条 deny。
 * 每个目录挂读者层角标与文档数，hover 出「当前是哪条规则决定的」——
 * deny 的代价是排查性，所以这句话必须一眼看得到。
 *
 * 默认只列顶层：子目录逐个点开。下层有例外的父目录，复选框显示
 * 「部分」，收着也看得出里面不是一刀切。展开状态存在这棵树里：访问管理右栏换角色时只换 rules、
 * 不换这棵树，展开状态跟着留下来，对比两个角色时不必重新点开。
 *
 * 全库放行的角色不上锁：提示说的「先把下面任意一个目录勾掉」是真的——
 * 勾掉一个就由 toggle 在 `*` 下面记一条扣掉，后端的 `*` + deny 语义本来就支持。
 */
import { Folder } from 'lucide-vue-next'
import { computed, reactive } from 'vue'

import { isLocked } from '../lib/roleDraft'
import { ROOT, type Rule, type ScopeNode, buildScopeTree, isVisible, reason, toggle } from '../lib/scopes'
import type { ScopeDir } from '../types'
import ScopeTreeRow from './ScopeTreeRow.vue'

const props = defineProps<{
  dirs: ScopeDir[]
  rules: Rule[]
  /** 全库放行时整棵树都亮着；勾掉任意一个就在 `*` 下面记一条扣掉（不上锁） */
  unrestricted?: boolean
  /**
   * 哪一套规则：可写范围那棵树不画根级那一行「人人该能读」的说明——它说的是读。
   * 判定、勾选都一样（写规则的结构与判定全抄可见范围）。
   */
  kind?: 'read' | 'write'
  /**
   * 锁住的目录（只在可写范围那棵树里传）：受保护目录，连同子目录
   * 一律显示为不可写、复选框不可点——后端的写树对它们也是 writable: false。
   */
  locked?: readonly string[]
}>()
const emit = defineEmits<{ (e: 'update:rules', value: Rule[]): void }>()

/** 展开了哪些目录；没点过的都收着。 */
const open = reactive<Record<string, boolean>>({})
const tree = computed(() => buildScopeTree(props.dirs))
const rootRow = computed(() => props.dirs.find((d) => d.dir === ROOT))

function locked(path: string): boolean {
  return isLocked(path, props.locked ?? [])
}

function visible(path: string): boolean {
  if (locked(path)) return false
  return !!props.unrestricted || isVisible(path, props.rules)
}

/** 子孙里有跟自己不一样的 → "部分"状态，节点上标出来 */
function partial(node: ScopeNode): boolean {
  if (props.unrestricted) return false
  const mine = visible(node.path)
  const walk = (n: ScopeNode): boolean =>
    n.children.some((c) => visible(c.path) !== mine || walk(c))
  return walk(node)
}

function ruleAt(path: string): Rule | undefined {
  return props.rules.find((r) => r.prefix === path)
}

function flip(path: string) {
  emit('update:rules', toggle(path, props.rules))
}

function why(path: string): string {
  if (locked(path)) return '这是受保护目录：谁都写不了，勾了也没用'
  if (props.unrestricted) return '这个角色是全库放行（一条 *），新增目录也自动可见'
  return reason(path, props.rules)
}
</script>

<template>
  <div class="scopetree">
    <p v-if="unrestricted" class="hint all">
      这个角色是<strong>全库放行</strong>（一条 <code>*</code>）：新增目录自动可见。
      要改成按目录给，先把下面任意一个目录勾掉，规则就落到具体目录上。
    </p>

    <label v-if="rootRow" class="row root" :class="{ on: visible(ROOT) }" :title="why(ROOT)">
      <input type="checkbox" aria-label="根级规则文档" :checked="visible(ROOT)" @change="flip(ROOT)" />
      <span class="twist" aria-hidden="true" />
      <Folder :size="15" class="ficon" aria-hidden="true" />
      <span class="name">根级规则文档</span>
      <span v-if="rootRow.tier" class="tiertag" :data-tier="rootRow.tier">{{ rootRow.tier }}</span>
      <span class="docs">{{ rootRow.docs }} 篇</span>
      <span v-if="kind !== 'write'" class="note">不递归 · `00-*` / `AGENTS` / `README` 这些人人该能读</span>
    </label>

    <ul class="level">
      <li v-for="node in tree" :key="node.path">
        <ScopeTreeRow
          :node="node"
          :open="open"
          :is-visible="visible"
          :is-partial="partial"
          :rule-at="ruleAt"
          :why="why"
          :is-locked="locked"
          @flip="flip"
        />
      </li>
    </ul>

    <p class="hint">
      勾父目录 = 放行整棵；取消它下面的子目录 = 在那一层记一条<strong>扣掉</strong>，
      判定按<strong>匹配到的最长前缀</strong>。
    </p>
  </div>
</template>

<style scoped>
.scopetree {
  font-size: 0.875rem;
}
.level {
  list-style: none;
  margin: 0;
  padding-left: 0;
}
/* 行、折叠键占位、图标、名字、篇数的样子与子目录行共用：在 ScopeTreeRow.vue 末尾那段不 scoped 的
   样式里。这里只剩根级那一行自己的弱化说明。 */
.row.root .note {
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.hint {
  margin: 0.6rem 0 0;
  font-size: 0.8rem;
}
.hint.all {
  margin: 0 0 0.5rem;
}
/* 手机：根级那一行的说明单独占一行，不再把「根级规则文档」挤成三行。左边让出复选框、
   折叠键占位（手机上 2rem）、文件夹图标与它们之间的空隙，和名字对齐（审查实测 4.6rem 比名字靠左 8px）。 */
@media (max-width: 640px) {
  .row.root .note {
    flex-basis: 100%;
    padding: 0 0 0.35rem 5.1rem;
  }
}
</style>
