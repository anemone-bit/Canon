<script setup lang="ts">
/**
 * 技能包的文件：左边目录树、右边查看器。
 *
 * 点文件才去取内容（skillFile）。带 marks 时树上给每个文件打「新增 / 改动 / 删除」，删掉的文件也列出来；
 * 带 diffAgainst 时，新增与改动的文件改成显示它在 skillDiff 里的那一段（DiffView），删除的只列名字。
 * 二进制、非 UTF-8 或过大的文件，服务端的 diff 里只有一行 `Binary files … differ`、没有 ---/+++ 头，
 * parseDiff 会把它丢掉——这样的文件在 diff 里找不到自己的段，就在这里说一句，不假装没有差异。
 * 文件内容、路径都是上传者的东西，一律按文本显示，不用 v-html。
 */
import { ref, watch } from 'vue'

import { api } from '../../api'
import { parseDiff } from '../../lib/diff'
import { fileTree, formatSize } from '../../lib/skills'
import type { TreeNode } from '../../lib/skills'
import type { SkillFile, SkillFileContent } from '../../types'
import DiffView from '../DiffView.vue'

const props = defineProps<{
  name: string
  version: string
  files: SkillFile[]
  marks?: { added: string[]; modified: string[]; removed: string[] }
  diffAgainst?: string | null
}>()

const MARK_LABEL = { added: '新增', modified: '改动', removed: '删除' } as const

interface Row {
  node: TreeNode
  depth: number
  dir: boolean
}

function flatten(nodes: TreeNode[], depth: number, out: Row[]): Row[] {
  for (const n of nodes) {
    const dir = n.children.length > 0
    out.push({ node: n, depth, dir })
    if (dir) flatten(n.children, depth + 1, out)
  }
  return out
}

const rows = ref<Row[]>([])
const selected = ref<string | null>(null)

/** 这个路径有没有标记（含 removed）。 */
function markOf(path: string): keyof typeof MARK_LABEL | undefined {
  const m = props.marks
  if (!m) return undefined
  if (m.added.includes(path)) return 'added'
  if (m.modified.includes(path)) return 'modified'
  if (m.removed.includes(path)) return 'removed'
  return undefined
}

watch(
  () => [props.files, props.marks] as const,
  () => {
    rows.value = flatten(fileTree(props.files.map((f) => f.path), props.marks), 0, [])
  },
  { immediate: true },
)

// ── 差异：整个包一次取回，按文件挑段 ──
const diffText = ref<string | null>(null)
const diffError = ref('')
const diffPaths = ref(new Set<string>())
let diffToken = 0

async function loadDiff() {
  const mine = ++diffToken
  diffText.value = null
  diffError.value = ''
  diffPaths.value = new Set()
  if (!props.diffAgainst) return
  try {
    const out = await api.skillDiff(props.name, props.version, props.diffAgainst)
    if (mine !== diffToken) return
    diffText.value = out.diff
    diffPaths.value = new Set(parseDiff(out.diff).map((f) => (f.newPath ?? f.oldPath) ?? ''))
  } catch (err) {
    if (mine === diffToken) diffError.value = err instanceof Error ? err.message : '差异加载失败'
  }
}

// ── 文件内容 ──
const content = ref<SkillFileContent | null>(null)
const loading = ref(false)
const fileError = ref('')
let fileToken = 0

/** 这个文件要看的是 diff（带 diffAgainst 且在新增 / 改动里），而不是全文。 */
function wantsDiff(path: string): boolean {
  const m = markOf(path)
  return !!props.diffAgainst && (m === 'added' || m === 'modified')
}

async function pick(path: string) {
  selected.value = path
  content.value = null
  fileError.value = ''
  const mine = ++fileToken
  if (markOf(path) === 'removed' || wantsDiff(path)) {
    loading.value = false
    return
  }
  loading.value = true
  try {
    const out = await api.skillFile(props.name, props.version, path)
    if (mine === fileToken) content.value = out
  } catch (err) {
    if (mine === fileToken) fileError.value = err instanceof Error ? err.message : '读取失败'
  } finally {
    if (mine === fileToken) loading.value = false
  }
}

watch(
  () => [props.name, props.version, props.diffAgainst],
  () => {
    selected.value = null
    content.value = null
    fileError.value = ''
    fileToken++
    loading.value = false
    void loadDiff()
  },
  { immediate: true },
)

</script>

<template>
  <div class="skillfiles">
    <ul class="tree" aria-label="文件">
      <li v-for="r in rows" :key="r.node.path" data-testid="node" :style="{ paddingLeft: `${0.4 + r.depth * 0.9}rem` }">
        <span v-if="r.dir" class="dirname mono">{{ r.node.name }}/</span>
        <button
          v-else
          type="button"
          class="filebtn mono"
          :data-path="r.node.path"
          :aria-current="selected === r.node.path ? 'true' : undefined"
          @click="pick(r.node.path)"
        >
          <span class="fname">{{ r.node.name }}</span>
          <span v-if="r.node.mark" class="mark" :class="`m-${r.node.mark}`">{{ MARK_LABEL[r.node.mark] }}</span>
        </button>
      </li>
    </ul>

    <div class="viewer" aria-live="polite">
      <p v-if="!selected" class="hint">点左边的文件查看。</p>
      <template v-else>
        <p class="vhead mono">{{ selected }}</p>
        <p v-if="markOf(selected) === 'removed'" class="hint">这个文件在新版里已删除，没有内容可看。</p>
        <template v-else-if="wantsDiff(selected)">
          <p v-if="diffError" class="notice notice-bad" role="alert">{{ diffError }}</p>
          <p v-else-if="diffText === null" class="hint">加载差异…</p>
          <DiffView v-else-if="diffPaths.has(selected)" :diff="diffText" :only="selected" />
          <p v-else class="hint">二进制或过大的文件，不显示差异。</p>
        </template>
        <template v-else>
          <p v-if="loading" class="hint">加载中…</p>
          <p v-else-if="fileError" class="notice notice-bad" role="alert">{{ fileError }}</p>
          <template v-else-if="content">
            <p v-if="content.too_large" class="hint">文件过大，不显示内容（{{ formatSize(content.size) }}）。</p>
            <p v-else-if="content.binary" class="hint">二进制文件，不显示内容（{{ formatSize(content.size) }}）。</p>
            <pre v-else class="code">{{ content.text }}</pre>
          </template>
        </template>
      </template>
    </div>
  </div>
</template>

<style scoped>
.skillfiles {
  display: grid;
  grid-template-columns: minmax(12rem, 18rem) minmax(0, 1fr);
  gap: 1rem;
  align-items: start;
}
.tree {
  margin: 0;
  padding: 0.4rem 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  max-height: 70vh;
  overflow: auto;
}
.tree li {
  padding-right: 0.4rem;
  font-size: 0.82rem;
}
.dirname {
  display: block;
  padding: 0.2rem 0.3rem;
  color: var(--fg-dim);
}
.filebtn {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem;
  width: 100%;
  height: auto;
  padding: 0.2rem 0.4rem;
  border: 0;
  background: none;
  text-align: left;
  font-size: inherit;
  color: var(--fg);
}
.filebtn:hover:not(:disabled) {
  background: var(--nav-on);
}
.filebtn[aria-current='true'] {
  background: var(--accent-soft);
  font-weight: 500;
}
.fname {
  min-width: 0;
  overflow-wrap: anywhere;
}
.mark {
  flex: none;
  padding: 0 0.4rem;
  border-radius: var(--r);
  font-size: 0.72rem;
  font-weight: 500;
}
.m-added {
  background: var(--ok-bg);
  color: var(--ok);
}
.m-modified {
  background: var(--warn-bg);
  color: var(--warn);
}
.m-removed {
  background: var(--bad-bg);
  color: var(--bad);
}
.viewer {
  min-width: 0;
}
.vhead {
  margin: 0 0 0.5rem;
  color: var(--fg-mid);
  font-size: 0.82rem;
  overflow-wrap: anywhere;
}
.hint {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.875rem;
}
.code {
  margin: 0;
  padding: 0.8rem 1rem;
  max-height: 70vh;
  overflow: auto;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  font-family: var(--mono);
  font-size: 12.5px;
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 900px) {
  .skillfiles {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
