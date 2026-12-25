<script setup lang="ts">
import {
  CircleAlert,
  List,
  RefreshCw,
  Scan,
  SlidersHorizontal,
  Waypoints,
  ZoomIn,
  ZoomOut,
} from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import EmptyState from '../components/EmptyState.vue'
import ForceGraph from '../components/ForceGraph.vue'
import Segmented from '../components/Segmented.vue'
import { NotFound, api } from '../api'
import { degrees, graphLegend } from '../lib/graphLegend'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { zoneLabel } from '../lib/layout'
import { zoneColor } from '../lib/zoneColor'
import type { GraphPayload } from '../types'

/**
 * 关系图：整页画布，控件全部浮在画布上。
 *
 * 左上看哪张图（全局 / 服务 / 局部 + 对象 + 按服务归属连线）；右上计数与纯文本清单；
 * 左下图例；右下缩放三键 +「布局」面板。内容区不留白靠路由的 meta.bleed（AppShell 只在桌面
 * 清掉内边距）。
 */
const route = useRoute()
const router = useRouter()

const scope = computed(() => String(route.query.scope ?? 'global'))
const key = computed(() => String(route.query.key ?? ''))
const form = ref({ scope: scope.value, key: key.value })

/**
 * 连线依据。
 *
 * 很多文档一条链接都没有，只看链接的话它们就是一圈孤点。
 * 打开这个就按 service 归属额外连一层——每个服务一个枢纽节点，不是两两相连。
 */
const serviceHubs = computed(() => route.query.hubs === '1')

function toggleHubs() {
  void router.push({
    name: 'graph',
    query: { ...route.query, hubs: serviceHubs.value ? undefined : '1' },
  })
}

const title = computed(() => {
  if (scope.value === 'service' && key.value) return `服务视角：${key.value}`
  if (scope.value === 'local' && key.value) return `局部图：${key.value}`
  return '全局图'
})

const { data, loading, error, reload } = useAsync<GraphPayload>(
  () => {
    if (scope.value === 'service' && key.value) return api.graphService(key.value)
    if (scope.value === 'local' && key.value) return api.graphLocal(key.value)
    return api.graphGlobal(serviceHubs.value)
  },
  { watch: () => route.fullPath },
)

/** 图例只列这张图上真出现的颜色：服务、有连线的 zone、没有链接的文档（lib/graphLegend.ts）。 */
const legend = computed(() =>
  data.value ? graphLegend(data.value.elements.nodes, data.value.elements.edges) : [],
)

/** 一条链接都没有的文档超过三分之一，才提醒可以改按服务归属连线。 */
const loners = computed(() => {
  if (!data.value || scope.value !== 'global' || serviceHubs.value) return 0
  const { nodes, edges } = data.value.elements
  const deg = degrees(edges)
  const n = nodes.filter((node) => !deg.get(node.data.id)).length
  return n * 3 > nodes.length ? n : 0
})

const message = computed(() =>
  error.value instanceof Error && error.value.message ? error.value.message : '加载失败',
)
/** 对象不存在：重试也还是不存在，不给「重试」。 */
const missing = computed(() => error.value instanceof NotFound)

const fallbackOpen = ref(false)

/** 三个视图的名字沿用原来下拉框的三个选项。 */
const SCOPES = [
  { value: 'global', label: '全局图' },
  { value: 'service', label: '服务视角' },
  { value: 'local', label: '局部图' },
]

/**
 * 画布那块是视图分段控制的面板，被**当前看着的**那张图的页签标注——分段是手动激活的
 * （方向键只改表单），停在别的页签上时画布还是原来那张。地址里写了认不出的 scope，看的是全局图。
 */
const shownScope = computed(() => (SCOPES.some((s) => s.value === scope.value) ? scope.value : 'global'))

function apply() {
  // 全局图不需要对象：地址里不带 key（表单里填过的对象留着，切回去还在）。
  const global = form.value.scope === 'global'
  void router.push({
    name: 'graph',
    query: {
      scope: form.value.scope,
      key: global ? undefined : form.value.key || undefined,
      hubs: serviceHubs.value ? '1' : undefined,
    },
  })
}

/**
 * 分段本身只改表单：Segmented 的方向键一按就选中，从「服务视角 / 局部图」经过「全局图」时
 * 不能立刻切成 800 个节点的全局图、也不能清掉已经填好的对象。服务视角 / 局部图要先填
 * 对象，等人点「切换」或回车——不然一点分段就拿空对象去请求。
 */
function pickScope(next: string) {
  form.value.scope = next
}

/**
 * 用鼠标点了分段（click 从按钮冒泡到分段的根上；方向键不触发 click）：点的是「全局图」就一点
 * 生效。已经在全局图上就什么都不做——再推一次地址等于 800 个节点重拉、重排，缩放也丢了。
 */
function onScopeClick() {
  if (form.value.scope === 'global' && scope.value !== 'global') apply()
}

watch([scope, key], () => {
  form.value = { scope: scope.value, key: key.value }
})

// ── 浮在画布上的控件 ──────────────────────────────
const graph = ref<InstanceType<typeof ForceGraph> | null>(null)
// Obsidian 那两个旋钮与标签开关。初值与 ForceGraph 的默认值一致。
const repel = ref(700)
const linkDistance = ref(90)
const showLabels = ref(true)
/**
 * 「布局」面板：宽屏默认展开，右下角「布局设置」收起 / 展开。手机与矮屏（高 ≤ 700px）默认
 * 收起：展开的面板在 1440×600 上压住右上的计数卡，在手机上把画布挤出一屏。
 * 挂载时判一次；jsdom 没有 matchMedia，当宽屏。
 */
function roomy(): boolean {
  if (typeof window.matchMedia !== 'function') return true
  return !window.matchMedia('(max-width: 900px), (max-height: 700px)').matches
}
const layoutOpen = ref(roomy())
</script>

<template>
  <div class="graphpage">
    <!-- 面包屑与左上的分段已经说明在看哪张图；标题只留给读屏器，保住页面大纲。 -->
    <h1 class="sr-only">{{ title }}</h1>

    <!-- 视图分段的面板：骨架、出错、画布、空状态都在这一块里。 -->
    <div id="graph-stage" class="canvasbox" role="tabpanel" :aria-labelledby="tabId('graph-stage', shownScope)">
      <div v-if="loading" class="skeleton stagebox" />
      <div v-else-if="error" class="stagebox center">
        <div class="notice notice-bad has-icon" role="alert">
          <CircleAlert :size="16" aria-hidden="true" /><span>{{ message }}</span>
        </div>
        <button v-if="!missing" type="button" @click="reload">
          <RefreshCw :size="15" aria-hidden="true" />重试
        </button>
      </div>
      <ForceGraph
        v-else-if="data && data.elements.nodes.length"
        ref="graph"
        :key="`${scope}:${key}:${serviceHubs}`"
        class="canvasfill"
        height="100%"
        :nodes="data.elements.nodes"
        :edges="data.elements.edges"
        :repel="repel"
        :link-distance="linkDistance"
        :labels="showLabels"
        @navigate="(href: string) => router.push(href)"
      />
      <div v-else-if="data" class="stagebox center">
        <EmptyState :icon="Waypoints" title="这张图上没有你可见的节点。" />
      </div>
    </div>

    <!-- 左上：看哪张图 -->
    <div class="float tl">
      <form class="pop bar" @submit.prevent="apply">
        <Segmented
          :options="SCOPES"
          :model-value="form.scope"
          label="视图"
          panel="graph-stage"
          @update:model-value="pickScope"
          @click="onScopeClick"
        />
        <input
          v-model="form.key"
          type="text"
          placeholder="服务名 或 文档 basename"
          aria-label="对象"
          :disabled="form.scope === 'global'"
        />
        <button type="submit" class="primary small">切换</button>
        <label v-if="scope === 'global'" class="hubs">
          <input type="checkbox" :checked="serviceHubs" @change="toggleHubs" />
          按服务归属连线
        </label>
      </form>
      <p v-if="loners" class="hint under">{{ loners }} 篇文档没有链接，勾上「按服务归属连线」能看出它们属于谁</p>
    </div>

    <!-- 右上：这张图有多大；纯文本清单（给读屏器与想逐条看的人） -->
    <div class="float tr">
      <div v-if="data" class="pop stats">
        <p class="counts num">
          <strong>{{ data.counts.nodes }}</strong> 个节点 · <strong>{{ data.counts.edges }}</strong> 条边
          <span v-if="data.truncated" class="badge badge-warn">文档太多，只画了一部分</span>
        </p>
        <p class="hint">只画你看得到的文档；跨到不可见节点的边已丢弃，不留占位。</p>
      </div>
      <details
        class="pop fallback"
        :open="fallbackOpen"
        @toggle="fallbackOpen = ($event.target as HTMLDetailsElement).open"
      >
        <summary><List :size="15" aria-hidden="true" />节点与边清单（纯文本）</summary>
        <div v-if="fallbackOpen" class="lists">
          <h3>节点</h3>
          <ul>
            <li v-for="n in data?.elements.nodes ?? []" :key="n.data.id">
              <span class="dot" :style="{ background: zoneColor(n.data.zone) }" />
              <RouterLink v-if="n.data.href" :to="n.data.href">{{ n.data.label }}</RouterLink>
              <span v-else>{{ n.data.label }}</span>
              <span class="count">
                {{ n.data.kind }}<template v-if="n.data.zone"> · {{ zoneLabel(n.data.zone) }}</template>
              </span>
            </li>
            <li v-if="!data?.elements.nodes.length" class="empty">无</li>
          </ul>
          <h3>边</h3>
          <ul>
            <li v-for="e in data?.elements.edges ?? []" :key="e.data.id">
              <code>{{ e.data.source }}</code> → <code>{{ e.data.target }}</code>
              <span class="count">
                {{ e.data.kind
                }}<template v-if="e.data.derivation">（{{ e.data.derivation }}）</template>
              </span>
            </li>
            <li v-if="!data?.elements.edges.length" class="empty">无</li>
          </ul>
        </div>
      </details>
    </div>

    <!-- 左下：图例 -->
    <section v-if="legend.length" class="float bl pop legend" aria-label="图例">
      <p class="section-label">图例</p>
      <ul>
        <li v-for="z in legend" :key="z.label">
          <span class="dot" :style="{ background: z.color }" />{{ z.label }}
        </li>
      </ul>
    </section>

    <!-- 右下：布局面板 + 缩放键 -->
    <div class="float br">
      <!-- v-show 不是 v-if：收起时面板还在，「布局设置」的 aria-controls 才指得到它。 -->
      <section v-show="layoutOpen" id="graph-layout" class="pop layout" aria-label="布局">
        <p class="section-label">布局</p>
        <label>
          斥力
          <input v-model.number="repel" type="range" min="60" max="1600" step="20" />
        </label>
        <label>
          连线长度
          <input v-model.number="linkDistance" type="range" min="16" max="180" step="4" />
        </label>
        <label class="check">
          <input v-model="showLabels" type="checkbox" />
          显示标签（只标枢纽节点）
        </label>
        <p class="hint tips">
          滚轮缩放 · 拖空白平移 · 拖节点会带动邻居 · <kbd>Shift</kbd>+拖放开后钉住 ·
          点节点跳转 · 悬停只亮出它的邻居
        </p>
      </section>
      <div class="pop zoomkeys" role="group" aria-label="缩放">
        <button
          type="button"
          class="ghost icon"
          aria-label="放大"
          title="放大"
          :disabled="!graph"
          @click="graph?.zoomIn()"
        >
          <ZoomIn :size="17" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="ghost icon"
          aria-label="缩小"
          title="缩小"
          :disabled="!graph"
          @click="graph?.zoomOut()"
        >
          <ZoomOut :size="17" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="ghost icon"
          aria-label="适应视图"
          title="适应视图"
          :disabled="!graph"
          @click="graph?.fit()"
        >
          <Scan :size="17" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="ghost icon"
          aria-label="布局设置"
          title="布局设置"
          aria-controls="graph-layout"
          :aria-expanded="layoutOpen"
          @click="layoutOpen = !layoutOpen"
        >
          <SlidersHorizontal :size="17" aria-hidden="true" />
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 整页画布：画布铺满内容区（路由 meta.bleed，桌面上 AppShell 去掉了内容区留白），
   控件全部浮在上面。 */
.graphpage {
  position: relative;
  height: var(--page-h);
  min-height: 26rem;
  overflow: hidden;
}
/* 视图分段的面板：铺满整页，画布、骨架、出错、空状态都相对它定位。 */
.canvasbox {
  position: absolute;
  inset: 0;
}
.canvasfill {
  position: absolute;
  inset: 0;
}
.stagebox {
  position: absolute;
  inset: 0;
  height: auto;
  margin: 0;
  border-radius: 0;
}
.center {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 0.8rem;
  padding: 2rem;
  background: var(--bg);
}

/* 浮层：纸面底 + 圆角 14 + 浮层阴影；不描边，深色下 --shadow-lg 自带一圈亮边。 */
.pop {
  background: var(--surface);
  border-radius: var(--r-lg);
  box-shadow: var(--shadow-lg);
}
.float {
  position: absolute;
  z-index: 2;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
/* 工具条给右上 19rem 的计数卡留出位置，放不下就自己换行，不和它叠在一起。 */
.tl {
  left: 20px;
  top: 20px;
  max-width: calc(100% - 19rem - 60px);
}
/* 纯文本清单展开时可能盖住右下的布局面板：人是自己点开的，让它在上面。 */
.tr {
  right: 20px;
  top: 20px;
  z-index: 3;
  align-items: flex-end;
}
.bl {
  left: 20px;
  bottom: 20px;
}
/* 右下角让出接入球（ConnectFab：46px，离视口右边、底边各 14px）：--fab-clear 是它占掉的
   那一角（= 74px），再加四角统一的 20px 边距，缩放键摞在球上面，互不遮挡。 */
.br {
  right: 20px;
  bottom: calc(var(--fab-clear, 74px) + 20px);
  align-items: flex-end;
}

.bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  padding: 0.55rem;
}
.bar input[type='text'] {
  width: 13.75rem;
  height: 34px;
  font-size: 0.84rem;
}
.hubs {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  padding: 0 0.35rem;
  font-size: 0.84rem;
  color: var(--fg-mid);
}
/* 这句提示浮在点阵上：垫一层半透明的纸面底，压在节点和连线上也读得清。 */
.under {
  align-self: flex-start;
  margin: 0;
  padding: 0.15rem 0.5rem;
  border-radius: var(--r-sm);
  background: color-mix(in srgb, var(--surface) 88%, transparent);
  font-size: 0.78rem;
}

.stats {
  max-width: 19rem;
  padding: 0.55rem 0.9rem;
}
.counts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.3rem 0.6rem;
  margin: 0;
  font-size: 0.84rem;
  color: var(--fg);
}
.stats .hint {
  margin: 0.3rem 0 0;
  font-size: 0.75rem;
  line-height: 1.55;
}

.fallback {
  max-width: 22rem;
  font-size: 0.84rem;
}
.fallback > summary {
  display: flex;
  align-items: center;
  gap: 0.4rem;
  padding: 0.5rem 0.85rem;
  cursor: pointer;
  font-weight: 500;
  color: var(--fg-mid);
}
.lists {
  max-height: 40vh;
  overflow-y: auto;
  padding: 0 0.85rem 0.7rem;
}
.lists h3 {
  margin: 0.6rem 0 0.3rem;
  font-size: 0.8rem;
}
.lists ul {
  list-style: none;
  margin: 0;
  padding: 0;
}
.lists li {
  display: flex;
  gap: 0.5rem;
  align-items: baseline;
  min-width: 0;
  padding: 0.1rem 0;
  overflow-wrap: anywhere;
}

.legend {
  max-height: calc(100% - 7rem);
  overflow-y: auto;
  padding: 0.75rem 0.9rem;
}
.legend .section-label {
  margin: 0 0 0.4rem;
}
.legend ul {
  display: grid;
  gap: 0.3rem;
  list-style: none;
  margin: 0;
  padding: 0;
  font-size: 0.8rem;
  color: var(--fg-mid);
}
.legend li {
  display: flex;
  align-items: center;
  gap: 0.5rem;
}
.dot {
  flex: none;
  width: 9px;
  height: 9px;
  border-radius: 50%;
}

.layout {
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
  width: 15rem;
  padding: 0.85rem 1rem;
}
.layout .section-label {
  margin: 0;
}
.layout label {
  display: flex;
  flex-direction: column;
  gap: 0.25rem;
  font-size: 0.8rem;
  color: var(--fg-mid);
}
.layout input[type='range'] {
  width: 100%;
  accent-color: var(--accent-solid);
}
.layout .check {
  flex-direction: row;
  align-items: center;
  gap: 0.4rem;
}
.tips {
  margin: 0;
  font-size: 0.72rem;
  line-height: 1.6;
}
kbd {
  font-family: var(--mono);
  font-size: 0.9em;
  border: 1px solid var(--line);
  border-bottom-width: 2px;
  border-radius: 4px;
  padding: 0 0.25em;
  background: var(--bg-sunken);
}

.zoomkeys {
  display: flex;
  gap: 2px;
  padding: 4px;
}
.zoomkeys [aria-expanded='true'] {
  background: var(--hover);
  color: var(--fg);
}

/* 手机（≤900px）：.bleed 不生效，内容区留着 1.25rem 1rem 4rem 的边距。四角浮层叠在 390 宽的
   画布上会互相压住（计数卡压住工具条的输入框，布局面板压住图例和大半张画布），这里全部
   退回文档流、上下排：工具条 → 画布 → 缩放键与布局面板 → 计数卡与纯文本清单 → 图例。 */
@media (max-width: 900px) {
  .graphpage {
    display: flex;
    flex-direction: column;
    gap: 0.75rem;
    height: auto;
    min-height: 0;
    overflow: visible;
  }
  .canvasbox {
    position: relative;
    inset: auto;
    height: 62vh;
    height: 62dvh;
    min-height: 18rem;
    overflow: hidden;
    border-radius: var(--r-card);
    box-shadow: 0 0 0 1px var(--line);
  }
  .float {
    position: static;
    max-width: none;
  }
  .tl {
    order: -1;
  }
  .br {
    order: 1;
    flex-direction: column-reverse;
    align-items: stretch;
  }
  .tr {
    order: 2;
    align-items: stretch;
  }
  .bl {
    order: 3;
  }
  .bar input[type='text'] {
    flex: 1 1 10rem;
    width: auto;
  }
  .stats,
  .fallback {
    max-width: none;
  }
  .legend {
    max-height: none;
  }
  .layout {
    width: auto;
  }
  /* 两根滑杆手指拖得动：原生 range 只有 16px 高。 */
  .layout input[type='range'] {
    height: 32px;
  }
  .zoomkeys {
    align-self: flex-end;
  }
}
</style>
