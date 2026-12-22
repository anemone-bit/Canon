<script setup lang="ts">
import { Plus } from 'lucide-vue-next'
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import EvidenceBadge from '../components/EvidenceBadge.vue'
import ZoneTile from '../components/ZoneTile.vue'
import { api } from '../api'
import { canReview } from '../lib/access'
import { relPath } from '../lib/docPath'
import { dirLabel, evidenceInUse, layoutName } from '../lib/layout'
import { buildTree, findFolder } from '../lib/tree'
import { useAsync } from '../lib/useAsync'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import type { DocSummary } from '../types'

const route = useRoute()
const nav = useNav()
const session = useSession()

/** 路由里的空路径表示根级——`.` 放在 URL 路径里会被点段规则折叠掉。 */
const dir = computed(() => String(route.params.path ?? '') || '.')
const { data, loading, error, reload } = useAsync<{ dir: string; docs: DocSummary[] }>(
  () => api.dir(dir.value),
  { watch: dir },
)

const segs = computed(() => (dir.value === '.' ? [] : dir.value.split('/').filter(Boolean)))
/** 分区起了显示名就用它，其余是目录名。 */
const title = computed(() => (segs.value.length ? dirLabel(dir.value) : layoutName() || '知识库'))

/**
 * 子目录卡片从侧栏那份全库清单里算，不从本页的文档列表里拼：后者最多 200 篇，
 * 大目录下的篇数会算少。清单由侧栏负责加载，这里只读；还没到的时候先不画卡片。
 */
const children = computed(() => findFolder(buildTree(nav.docs), dir.value)?.folders ?? [])
</script>

<template>
  <AsyncBlock :loading="loading" :error="error" @retry="reload">
    <div v-if="data" class="dirpage">
      <header class="dirhead">
        <div class="dirtitle">
          <h1>{{ title }} <span class="count">{{ data.docs.length }}</span></h1>
          <!-- 上限 200 且 UI 不发 offset：分页不在本轮范围，先把这一点说明白，别让人以为看全了。 -->
          <p class="lede">含子目录，按路径排序（最多显示 200 篇）。黄底表示可能过时。</p>
        </div>
        <RouterLink
          v-if="canReview(session.session)"
          class="button small newdoc"
          :to="{ name: 'propose', query: { kind: 'create', dir: dir === '.' ? undefined : dir } }"
        >
          <Plus :size="15" aria-hidden="true" />新建文档
        </RouterLink>
      </header>

      <ul v-if="children.length" class="subdirs">
        <li v-for="f in children" :key="f.path">
          <RouterLink class="subdir" :to="`/dir/${f.path}`">
            <ZoneTile :zone="f.path" :size="20" />
            <span class="name">{{ dirLabel(f.path) }}</span>
            <span class="n">{{ f.count }} 篇</span>
          </RouterLink>
        </li>
      </ul>

      <div class="tablewrap">
        <table class="table doctable">
          <thead>
            <tr>
              <th>文档</th>
              <th>服务</th>
              <th v-if="evidenceInUse()">依据</th>
              <th class="upd">更新</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="d in data.docs" :key="d.basename" :class="{ 'row-stale': d.provenance.stale }">
              <td>
                <div class="docname">
                  <div class="stack">
                    <RouterLink :to="`/doc/${d.basename}`">{{ d.title }}</RouterLink>
                    <span class="rel mono">{{ relPath(d.provenance.path, data.dir) }}</span>
                    <!-- 手机（≤640px）上后三列藏起来，服务、依据、日期并到这一行；桌面上不显示。 -->
                    <span class="phonemeta">
                      <RouterLink v-if="d.service" class="tagchip" :to="`/service/${d.service}`">{{ d.service }}</RouterLink>
                      <EvidenceBadge :provenance="d.provenance" compact />
                      <span class="num">{{ d.changed ?? d.provenance.updated }}</span>
                    </span>
                  </div>
                </div>
              </td>
              <td>
                <RouterLink v-if="d.service" class="tagchip" :to="`/service/${d.service}`">{{ d.service }}</RouterLink>
                <span v-else class="dim">—</span>
              </td>
              <td v-if="evidenceInUse()"><EvidenceBadge :provenance="d.provenance" compact /></td>
              <td class="upd num">{{ d.changed ?? d.provenance.updated }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  </AsyncBlock>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中。 */
.dirpage {
  max-width: 1100px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，版心跟着放宽，两侧不至于空出一大片。 */
@media (min-width: 2200px) {
  .dirpage {
    max-width: 1380px;
  }
}

.dirhead {
  display: flex;
  align-items: flex-start;
  gap: 1rem;
  margin-bottom: 1.4rem;
}
.dirtitle {
  flex: 1;
  min-width: 0;
}
.dirhead .newdoc {
  flex: none;
  gap: 0.35rem;
}
.dirhead h1 {
  margin: 0.2rem 0 0.35rem;
  font-size: 28px;
  overflow-wrap: anywhere;
}
.dirhead .lede {
  margin: 0;
}

.subdirs {
  list-style: none;
  margin: 0 0 1.6rem;
  padding: 0;
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(13rem, 1fr));
  gap: 0.6rem;
}
.subdir {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  height: 52px;
  padding: 0 1rem;
  border-radius: var(--r-card);
  background: var(--bg-soft);
  color: var(--fg);
}
.subdir:hover {
  background: var(--accent-soft);
  color: var(--accent);
  text-decoration: none;
}
.subdir .name {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.subdir .n {
  flex: none;
  color: var(--fg-dim);
  font-size: 0.78rem;
  font-variant-numeric: tabular-nums;
}

/* 行高 ≥ 52、日期不折行（只落在这张表上）。 */
.doctable td {
  height: 52px;
  padding-top: 0.45rem;
  padding-bottom: 0.45rem;
  vertical-align: middle;
}
.docname {
  display: flex;
  align-items: flex-start;
  gap: 0.55rem;
  min-width: 14rem;
}
.stack {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.stack a {
  font-weight: 500;
}
.rel {
  color: var(--fg-dim);
  font-size: 0.75rem;
  overflow-wrap: anywhere;
}
.upd {
  width: 7.5rem;
  white-space: nowrap;
}

.phonemeta {
  display: none;
}
/* 手机（≤640px）：表在 348px 的框里要横滑 670px，「依据」「更新」两列在首屏外。
   后三列藏起来，并进第一格标题下面一行；table / tr / td 的 display 不动，表格语义留着。 */
@media (max-width: 640px) {
  .doctable th:not(:first-child),
  .doctable td:not(:first-child) {
    display: none;
  }
  .docname {
    min-width: 0;
  }
  .phonemeta {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 0.35rem 0.6rem;
    margin-top: 0.35rem;
    color: var(--fg-dim);
    font-size: 0.78rem;
  }
}
</style>
