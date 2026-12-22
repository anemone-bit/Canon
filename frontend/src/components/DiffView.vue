<script setup lang="ts">
/**
 * diff 渲染：审核台的草稿、修改历史、我的贡献共用。
 *
 * 一个文件一块：文件头（路径、+N −M）+ 一张三列的表（旧行号、新行号、正文）。增删行除了底色，
 * 行首还有 + / - 记号，读屏另念「新增 / 删除」——不只靠颜色。正文一律按字面显示，不用 v-html：
 * diff 里的 Markdown、HTML 都是被改的原文，不是给浏览器的。
 * 颜色只用 tokens.spec 里已有的组合：增删是 --ok / --bad 落在各自的浅底上，行号落在 --bg-soft 上。
 * 不限高：放在哪、要不要限高滚动，由调用方决定。
 */
import { FileText } from 'lucide-vue-next'
import { computed } from 'vue'

import { parseDiff } from '../lib/diff'
import type { DiffFile, DiffLineKind } from '../lib/diff'

const props = defineProps<{
  diff: string
  /** 多文件的 diff 里只画这个路径的那一个（技能包的文件查看器用）；不传画全部。 */
  only?: string
}>()

const files = computed(() => {
  const all = parseDiff(props.diff)
  return props.only === undefined ? all : all.filter((f) => (f.newPath ?? f.oldPath) === props.only)
})

const MARK: Record<DiffLineKind, string> = { add: '+', del: '-', ctx: ' ', hunk: '', note: '' }
const SAID: Partial<Record<DiffLineKind, string>> = { add: '新增：', del: '删除：' }

function title(f: DiffFile): string {
  if (f.oldPath && f.newPath && f.oldPath !== f.newPath) return `${f.oldPath} → ${f.newPath}`
  if (f.oldPath && !f.newPath) return `${f.oldPath}（删除）`
  return f.newPath ?? f.oldPath ?? ''
}
</script>

<template>
  <div class="diffview">
    <p v-if="!files.length" class="hint none">没有差异。</p>
    <section v-for="(f, i) in files" :key="i" class="dfile">
      <header v-if="title(f) || f.added || f.removed" class="dhead">
        <FileText :size="14" aria-hidden="true" />
        <span class="path mono">{{ title(f) }}</span>
        <span v-if="f.added" class="badge badge-ok num">+{{ f.added }}</span>
        <span v-if="f.removed" class="badge badge-bad num">−{{ f.removed }}</span>
      </header>
      <div v-if="f.lines.length" class="dscroll">
        <table class="dtable" :aria-label="title(f) ? `${title(f)} 的改动` : '改动'">
          <tbody>
            <tr v-for="(l, j) in f.lines" :key="j" :class="l.kind">
              <td class="no num">{{ l.old ?? '' }}</td>
              <td class="no num">{{ l.new ?? '' }}</td>
              <td class="code"><span class="mark" aria-hidden="true">{{ MARK[l.kind] }}</span><span v-if="SAID[l.kind]" class="sr-only">{{ SAID[l.kind] }}</span>{{ l.text }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>
</template>

<style scoped>
.diffview {
  display: grid;
  gap: 0.75rem;
  min-width: 0;
}
.none {
  margin: 0;
}
.dfile {
  overflow: hidden;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
.dhead {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  padding: 0.45rem 0.8rem;
  border-bottom: 1px solid var(--line);
  background: var(--bg-soft);
  color: var(--fg-mid);
  font-size: 0.8rem;
}
.dhead svg {
  flex: none;
  color: var(--fg-dim);
}
.path {
  min-width: 0;
  margin-right: auto;
  color: var(--fg);
  overflow-wrap: anywhere;
}
.dscroll {
  overflow-x: auto;
}
.dtable {
  width: 100%;
  border-collapse: collapse;
  font-family: var(--mono);
  font-size: 12.5px;
  line-height: 1.6;
}
.dtable td {
  padding: 0 0.6rem;
  vertical-align: top;
}
.no {
  width: 1%;
  min-width: 2.6rem;
  padding-right: 0.5rem;
  background: var(--bg-soft);
  color: var(--fg-dim);
  text-align: right;
  white-space: nowrap;
  user-select: none;
}
.code {
  color: var(--fg-mid);
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.mark {
  display: inline-block;
  width: 1.1em;
  user-select: none;
}
tr.add .code {
  background: var(--ok-bg);
  color: var(--ok);
}
tr.del .code {
  background: var(--bad-bg);
  color: var(--bad);
}
tr.hunk td,
tr.note td {
  background: var(--bg-sunken);
  color: var(--fg-dim);
}

@media (max-width: 900px) {
  .no {
    min-width: 2rem;
    padding: 0 0.3rem;
  }
  .dtable {
    font-size: 12px;
  }
}
</style>
