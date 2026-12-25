<script setup lang="ts">
import { CircleCheck, TriangleAlert } from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import EmptyState from '../components/EmptyState.vue'
import GapsPanel from '../components/health/GapsPanel.vue'
import MoreRows from '../components/health/MoreRows.vue'
import SynonymsPanel from '../components/health/SynonymsPanel.vue'
import ZoneTile from '../components/ZoneTile.vue'
import { api } from '../api'
import { healthCards, healthTab } from '../lib/health'
import type { HealthKey } from '../lib/health'
import { zoneLabel } from '../lib/layout'
import { brokenTarget } from '../lib/links'
import { useLongList } from '../lib/longList'
import { stepTab } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import type { HealthPayload } from '../types'

/**
 * 库健康：五张可选中的统计卡代替文字页签，选中卡 2px 蓝框；
 * 0 条时是空状态（绿勾），不再是表格里一个「无」。每行的文档都能点开。
 *
 * 第五张「缺口」（知识缺口）：三栏的数据不在 /api/health/all 里，由 GapsPanel 自己取，
 * 算好卡上的数字再报上来；它一直挂着（v-show），所以不存在文档与用户报的缺失两份在进页面时就取、数字不必等点开
 * 页签；admin 的「搜不到的词」每次要复核最多 100 条，等第一次切到「缺口」才取（active）。
 *
 * 只画眼前这张页签的内容，长清单先画一百行：千篇的库里光「可能过时」就有七八百行。面板的外壳一直在，
 * 页签的 aria-controls 才有东西可指。
 *
 * 第六张「同义词表」：词表在根级，接口只对看得见根目录的人带 `synonyms`，有它才有这张卡和面板。
 */
const route = useRoute()
const store = useSession()
const nav = useNav()
const staleDays = computed(() => store.session?.stale_days ?? 90)
const { data, loading, error, reload } = useAsync<HealthPayload>(() => api.health())

/**
 * 首页「问题提醒」链进来带着 #broken / #orphan …：落在对应那张卡上。
 * 读 route.hash 而不是 location.hash，停在本页时再换一个锚点也跟着切。
 */
const tab = ref<HealthKey>(healthTab(route.hash) ?? 'broken')
watch(
  () => route.hash,
  (hash) => {
    const next = healthTab(hash)
    if (next) tab.value = next
  },
)

const gapCount = ref(0)
const cards = computed(() => (data.value ? healthCards(data.value, staleDays.value, gapCount.value) : []))

// 带着 #synonyms 进来、却看不见根目录（没有这张卡）：落回断链，别停在一张不存在的卡上
watch([cards, tab], ([list, key]) => {
  if (list.length && !list.some((c) => c.key === key)) tab.value = 'broken'
})

const broken = useLongList(() => data.value?.broken ?? [])
const frontmatter = useLongList(() => data.value?.frontmatter ?? [])
const stale = useLongList(() => data.value?.stale ?? [])
const orphan = useLongList(() => data.value?.orphan ?? [])

/** 库内路径 → 文档页。名字从侧栏那份清单里查（重名的不是文件名），还没到就用路径，后端也认。 */
function docHref(path: string): string {
  return `/doc/${nav.docs.find((d) => d.path === path)?.basename ?? path}`
}

function emptyTitle(key: HealthKey): string {
  return cards.value.find((c) => c.key === key)?.empty ?? ''
}

/** 左右方向键在卡片之间走（页签的键盘约定，lib/tablist.ts）。 */
function onKeydown(event: KeyboardEvent) {
  const at = cards.value.findIndex((c) => c.key === tab.value)
  const next = stepTab(cards.value.length, at, event.key)
  if (next === null) return
  event.preventDefault()
  tab.value = cards.value[next].key
  const buttons = (event.currentTarget as HTMLElement).querySelectorAll<HTMLElement>('[role="tab"]')
  buttons[next]?.focus()
}
</script>

<template>
  <div class="healthpage">
    <h1>库健康</h1>
    <p class="lede">需要有人看一眼的文档，点开就能看到是哪里。</p>

    <AsyncBlock :loading="loading" :error="error" @retry="reload">
      <template v-if="data">
        <p v-if="data.layout_error" class="notice has-icon" role="alert">
          <TriangleAlert :size="16" aria-hidden="true" />
          <span><code>canon.toml</code> 没有生效，还在用上一版：{{ data.layout_error }}</span>
        </p>
        <div
          class="healthcards"
          :class="{ six: cards.length === 6 }"
          role="tablist"
          aria-label="问题类型"
          @keydown="onKeydown"
        >
          <button
            v-for="c in cards"
            :id="`htab-${c.key}`"
            :key="c.key"
            type="button"
            role="tab"
            class="statcard"
            :class="{ on: tab === c.key, warn: c.count > 0 }"
            :aria-selected="tab === c.key"
            :aria-controls="c.key"
            :tabindex="tab === c.key ? 0 : -1"
            @click="tab = c.key"
          >
            <span class="top">
              <span class="stile" aria-hidden="true"><component :is="c.icon" :size="18" /></span>
              <span class="n num">{{ c.count }}</span>
            </span>
            <span class="label">{{ c.label }}</span>
            <span class="sub">{{ c.hint }}</span>
          </button>
        </div>

        <section v-show="tab === 'broken'" id="broken" role="tabpanel" aria-labelledby="htab-broken">
          <template v-if="tab === 'broken'">
            <div v-if="data.broken.length" class="tablewrap">
              <table class="table">
                <thead>
                  <tr><th>来源</th><th>行</th><th>目标</th></tr>
                </thead>
                <tbody>
                  <tr v-for="(b, i) in broken.rows" :key="`${b.src_path}-${b.line}-${i}`">
                    <td><RouterLink :to="docHref(b.src_path)"><code>{{ b.src_path }}</code></RouterLink></td>
                    <td class="num">{{ b.line }}</td>
                    <td><code class="bad">{{ brokenTarget(b.target, b.form) }}</code></td>
                  </tr>
                </tbody>
              </table>
            </div>
            <EmptyState v-else class="emptycard" :icon="CircleCheck" tone="ok" :title="emptyTitle('broken')" />
            <MoreRows v-if="broken.rest" :rest="broken.rest" @more="broken.more" />
          </template>
        </section>

        <section
          v-show="tab === 'frontmatter'"
          id="frontmatter"
          role="tabpanel"
          aria-labelledby="htab-frontmatter"
        >
          <template v-if="tab === 'frontmatter'">
            <div v-if="data.frontmatter.length" class="tablewrap">
              <table class="table">
                <thead>
                  <tr><th>文档</th><th>分区</th><th>原因</th></tr>
                </thead>
                <tbody>
                  <tr v-for="f in frontmatter.rows" :key="f.path">
                    <td>
                      <!-- 没收进索引的，站上没有它的页面 -->
                      <code v-if="f.indexed === false">{{ f.path }}</code>
                      <RouterLink v-else :to="docHref(f.path)"><code>{{ f.path }}</code></RouterLink>
                    </td>
                    <td><span class="zonecell"><ZoneTile :zone="f.zone" :size="16" />{{ zoneLabel(f.zone) }}</span></td>
                    <td>{{ f.reason }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <EmptyState
              v-else
              class="emptycard"
              :icon="CircleCheck"
              tone="ok"
              :title="emptyTitle('frontmatter')"
            />
            <MoreRows v-if="frontmatter.rest" :rest="frontmatter.rest" @more="frontmatter.more" />
          </template>
        </section>

        <section v-show="tab === 'stale'" id="stale" role="tabpanel" aria-labelledby="htab-stale">
          <template v-if="tab === 'stale'">
            <div v-if="data.stale.length" class="tablewrap">
              <table class="table">
                <thead>
                  <tr><th>文档</th><th>分区</th><th>更新</th><th>天数</th></tr>
                </thead>
                <tbody>
                  <tr v-for="s in stale.rows" :key="s.path" class="row-stale">
                    <td><RouterLink :to="docHref(s.path)"><code>{{ s.path }}</code></RouterLink></td>
                    <td><span class="zonecell"><ZoneTile :zone="s.zone" :size="16" />{{ zoneLabel(s.zone) }}</span></td>
                    <td class="num nowrap">{{ s.updated || '缺失' }}</td>
                    <td class="num">{{ s.days_stale ?? '—' }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <EmptyState v-else class="emptycard" :icon="CircleCheck" tone="ok" :title="emptyTitle('stale')" />
            <MoreRows v-if="stale.rest" :rest="stale.rest" @more="stale.more" />
          </template>
        </section>

        <section v-show="tab === 'orphan'" id="orphan" role="tabpanel" aria-labelledby="htab-orphan">
          <template v-if="tab === 'orphan'">
            <p class="lede">
              <strong>没有任何文档链得到它</strong>，读者只能靠搜索碰上。从相关的文档里加一个链接就好。
              各目录的 <code>README</code>、<code>index</code>、<code>00-</code> 开头的说明与根级文档是天然入口，不算在内。
            </p>
            <div v-if="data.orphan.length" class="tablewrap">
              <table class="table">
                <thead>
                  <tr><th>文档</th><th>分区</th><th>标题</th><th>出链</th></tr>
                </thead>
                <tbody>
                  <tr v-for="o in orphan.rows" :key="o.path">
                    <td><RouterLink :to="docHref(o.path)"><code>{{ o.path }}</code></RouterLink></td>
                    <td><span class="zonecell"><ZoneTile :zone="o.zone" :size="16" />{{ zoneLabel(o.zone) }}</span></td>
                    <td>{{ o.title }}</td>
                    <td class="num">{{ o.outgoing }}</td>
                  </tr>
                </tbody>
              </table>
            </div>
            <EmptyState v-else class="emptycard" :icon="CircleCheck" tone="ok" :title="emptyTitle('orphan')" />
            <MoreRows v-if="orphan.rest" :rest="orphan.rest" @more="orphan.more" />
          </template>
        </section>

        <GapsPanel
          v-show="tab === 'gaps'"
          :active="tab === 'gaps'"
          id="gaps"
          role="tabpanel"
          aria-labelledby="htab-gaps"
          @count="gapCount = $event"
        />

        <SynonymsPanel
          v-if="data.synonyms"
          v-show="tab === 'synonyms'"
          id="synonyms"
          role="tabpanel"
          aria-labelledby="htab-synonyms"
          :overview="data.synonyms"
          :empty="emptyTitle('synonyms')"
        />
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中（与阅读页一致）。 */
.healthpage {
  max-width: 1100px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，版心跟着放宽，和目录页同一档。 */
@media (min-width: 2200px) {
  .healthpage {
    max-width: 1380px;
  }
}

/* 类名不叫 .cards：全站 base.css 里有一条 .cards（自适应网格，带 max-width: 62rem），重名会把这排卡压窄。
   五张卡：放得下才并排五个。视口 1400 以下内容区不到一千像素，「frontmatter 问题」
   这张卡会被挤得换行；所以默认三列（三 + 二），≥1400px 才五列，≤640px 两列。 */
.healthcards {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 0.75rem;
  margin: 0 0 1.4rem;
}
@media (min-width: 1400px) {
  .healthcards {
    grid-template-columns: repeat(5, minmax(0, 1fr));
  }
  /* 六张（看得见根目录的人多一张「同义词表」）：六列又挤得换行，五列会排成 5 + 1，这里留在三列（3 + 3）。 */
  .healthcards.six {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
/* 卡片本身是一颗 tab 按钮：把全站 button 的横排、不换行、灰底悬停都卸掉。 */
.statcard {
  display: flex;
  flex-direction: column;
  align-items: stretch;
  justify-content: flex-start;
  gap: 0.2rem;
  padding: 1rem 1.1rem;
  border: 0;
  border-radius: var(--r-lg);
  background: var(--bg-soft);
  color: var(--fg);
  font-weight: 400;
  text-align: left;
  white-space: normal;
}
.statcard:hover:not(:disabled) {
  background: var(--accent-soft);
}
/* 选中卡一圈蓝框：用内阴影画、不用 outline——outline
   留给键盘焦点：从前选中框占着 outline、特异度又比全站的 :focus-visible 高，方向键切卡时焦点永远
   在选中卡上，看起来什么都没变。 */
.statcard.on {
  box-shadow: inset 0 0 0 1.5px var(--accent);
}
.statcard:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 0.55rem;
}
/* = 0 绿图标、正文色计数；> 0 黄图标、黄计数。 */
.stile {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 34px;
  height: 34px;
  border-radius: var(--r-tile);
  background: var(--ok-bg);
  color: var(--ok);
}
.statcard.warn .stile {
  background: var(--warn-bg);
  color: var(--warn);
}
.n {
  font-size: 1.6rem;
  font-weight: 600;
  line-height: 1.1;
  letter-spacing: -0.02em;
  color: var(--fg);
}
.statcard.warn .n {
  color: var(--warn);
}
.label {
  font-size: 0.92rem;
  font-weight: 500;
}
.sub {
  color: var(--fg-dim);
  font-size: 0.8rem;
}

.zonecell {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  white-space: nowrap;
}
.bad {
  color: var(--bad);
}

@media (max-width: 640px) {
  .healthcards {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
