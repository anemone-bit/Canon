<script setup lang="ts">
import { Hourglass, TriangleAlert } from 'lucide-vue-next'
import { computed } from 'vue'

import { staleNote } from '../lib/provenance'
import type { Provenance } from '../types'

/** commit 全长 40 字符；只显示前 10 位，完整值挂 title。 */
function shortSha(sha: string | null): string | null {
  return sha ? sha.slice(0, 10) : null
}

/**
 * frontmatter 的值不一定是字符串。
 *
 * `repo` 经常是一串服务名的数组——直接丢进模板会被渲染成一整列 JSON。
 * 这里压成一行，放不下的靠 CSS 省略，完整值挂在 title 上。
 */
function show(value: unknown): string {
  if (value === null || value === undefined || value === '') return ''
  if (Array.isArray(value)) return value.map((v) => show(v)).filter(Boolean).join(' · ')
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

const props = defineProps<{
  provenance: Provenance
  frontmatter: Record<string, unknown>
  staleDays: number
}>()

interface Field {
  /** frontmatter 里的键名，挂在 title 上：看到缺了什么，就知道去补哪个字段。 */
  key: string
  label: string
  value: string | null
  full?: string | null
  mono?: boolean
}

/**
 * 这篇是照着哪份代码写的、什么时候核对的：标题下面一行小字，**不折叠**；要当心的事（过时、没核实）另起
 * 一块黄底说清楚。依据本身已经在上一行里，这里不重复。
 *
 * 只列写了的。什么都没写的文档（普通的 markdown）整块不出现——一排「未填」不是信息。
 * 例外是核对日期：规范要求写、却没写（`stale` 且没有日期），得说出来。
 */
const declared = computed<Field[]>(() =>
  [
    { key: 'repo', label: '代码仓库', value: show(props.frontmatter.repo) },
    { key: 'branch', label: '分支', value: show(props.frontmatter.branch) },
    { key: 'version', label: '版本', value: show(props.frontmatter.version) },
    { key: 'baseline_date', label: '基线日期', value: props.provenance.baseline_date },
    {
      key: 'updated',
      label: '核对日期',
      value: props.provenance.updated || (props.provenance.stale ? '缺失' : null),
    },
  ].filter((f) => f.value),
)

const fields = computed<Field[]>(() => {
  const sha = props.provenance.commit_sha
  if (!declared.value.length || !sha) return declared.value
  return [
    ...declared.value,
    { key: 'commit', label: '提交', value: shortSha(sha), full: sha, mono: true },
  ]
})

const visible = computed(() => declared.value.length > 0 || Boolean(props.provenance.evidence))

/** staleNote 的句子本身已经以「引用前先核实。」收尾，模板里不再追加一遍。 */
const note = computed(() => staleNote(props.provenance, props.staleDays))
</script>

<template>
  <section v-if="visible" class="baseline" :class="{ stale: provenance.stale }" aria-label="文档信息">
    <dl v-if="fields.length" class="props">
      <div v-for="f in fields" :key="f.key" class="prop">
        <dt :title="f.key">{{ f.label }}</dt>
        <dd :class="{ mono: f.mono }" :title="f.full ?? f.value ?? undefined">{{ f.value }}</dd>
      </div>
    </dl>

    <p v-if="note" class="callout">
      <Hourglass :size="15" aria-hidden="true" /><span>{{ note }}</span>
    </p>
    <p v-if="provenance.evidence && !provenance.verified" class="callout">
      <TriangleAlert :size="15" aria-hidden="true" />
      <span>这篇没有标为已核实，<strong>引用前先核对原始依据</strong>。</span>
    </p>
  </section>
</template>

<style scoped>
.baseline {
  margin: -1.1rem 0 2rem;
}
.props {
  display: flex;
  flex-wrap: wrap;
  gap: 0.2rem 1.15rem;
  margin: 0;
  font-size: 0.875rem;
}
.prop {
  display: flex;
  align-items: baseline;
  gap: 0.4rem;
  min-width: 0;
}
.prop dt {
  flex: none;
  color: var(--fg-dim);
}
/* repo 常是一串服务名：放得下就整段看见，太长夹成 3 行，完整值在 title 里。 */
.prop dd {
  margin: 0;
  min-width: 0;
  color: var(--fg-mid);
  overflow-wrap: anywhere;
  display: -webkit-box;
  -webkit-box-orient: vertical;
  -webkit-line-clamp: 3;
  line-clamp: 3;
  overflow: hidden;
}

.callout {
  display: flex;
  align-items: flex-start;
  gap: 0.6rem;
  margin: 1rem 0 0;
  padding: 0.75rem 1.1rem;
  border-radius: 14px;
  background: var(--warn-bg);
  color: var(--warn);
  font-size: 0.9rem;
}
.callout + .callout {
  margin-top: 0.6rem;
}
.callout svg {
  flex: none;
  margin-top: 0.3rem;
}
.callout strong {
  font-weight: 500;
}
</style>
