<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { drag } from 'd3-drag'
import {
  forceCenter,
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
} from 'd3-force'
import type { Simulation, SimulationLinkDatum, SimulationNodeDatum } from 'd3-force'
import { select } from 'd3-selection'
import { zoom, zoomIdentity } from 'd3-zoom'
import type { ZoomTransform } from 'd3-zoom'

import { labelCandidates, placeBoxes } from '../lib/graphLabels'
import { nodeFill } from '../lib/graphLegend'
import { onSchemeChange } from '../lib/theme'
import type { GraphEdge, GraphNode } from '../types'

/**
 * 力导向关系图，画在 canvas 上。
 *
 * 为什么不是 cytoscape 的 cose：那是**一次性**布局，跑完就冻住，拖一个节点
 * 周围什么都不会发生。这里用 d3-force 常驻模拟，拖动时把 alpha 顶起来，
 * 邻居会跟着动——就是 Obsidian 关系图的手感。
 *
 * 800 个节点用 DOM/SVG 画会卡；canvas 每帧重绘反而稳。
 *
 * 控件（斥力、连线长度、标签开关、缩放键）不在这里：关系图页把它们浮在画布上，
 * 这里只收受控的 props，并暴露 fit / zoomIn / zoomOut 给那几颗键。
 */
const props = withDefaults(
  defineProps<{
    nodes: GraphNode[]
    edges: GraphEdge[]
    height?: string
    /** Obsidian 那两个旋钮：斥力和连线长度。 */
    repel?: number
    linkDistance?: number
    /** 画不画标签 */
    labels?: boolean
  }>(),
  // 默认值在 800 个节点的图上调过——太小整张图会缩成一坨黑球，标签也就没地方摆了。
  { repel: 700, linkDistance: 90, labels: true },
)

const emit = defineEmits<{ navigate: [href: string] }>()

interface SimNode extends SimulationNodeDatum {
  id: string
  label: string
  kind: string
  zone: string | null
  href: string | null
  focus: boolean
  degree: number
  radius: number
  color: string
  /** 截断后的标签与它的像素宽。量字很贵，一个节点只量一次；数据一换节点对象就重建，缓存跟着作废。 */
  text?: string
  textW?: number
}

interface SimLink extends SimulationLinkDatum<SimNode> {
  kind: string
}

const wrap = ref<HTMLElement | null>(null)
const canvas = ref<HTMLCanvasElement | null>(null)

let sim: Simulation<SimNode, SimLink> | null = null
let simNodes: SimNode[] = []
let simLinks: SimLink[] = []
let neighbours = new Map<string, Set<string>>()
let byDegree: SimNode[] = []
let transform: ZoomTransform = zoomIdentity
let hovered: SimNode | null = null
let dragging = false
let frame = 0
let observer: ResizeObserver | null = null
/** 上一次量到的画布尺寸：拉窗口时用它算视图中心该挪多少。0 表示还没量过。 */
let lastW = 0
let lastH = 0

const LABEL_FONT_PX = 12
const LABEL_MAX_PX = 120

function css(name: string, fallback: string): string {
  const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim()
  return value || fallback
}

let palette = { fg: '#1b2733', dim: '#5c6b79', bg: '#ffffff' }
function readPalette() {
  // bg 要和画布真实的底色一致：标签光晕、服务节点描边都拿它「挖」出一圈底色。
  // 整页画布底是 --bg，首页缩略图放在卡片里、底是 --bg-soft。
  palette = {
    fg: css('--fg', '#1b2733'),
    dim: css('--fg-dim', '#5c6b79'),
    bg: css('--bg', '#ffffff'),
  }
}

// 切深浅色（侧栏外观开关，或跟随系统时系统切了）时重读一遍颜色。卸载时要摘掉——从前只挂不摘，
// 每进一次关系图就多挂一个。
let stopScheme: (() => void) | null = null
function onScheme() {
  readPalette()
  schedule()
}

// ── 数据 ────────────────────────────────────────────────

function build() {
  const degree = new Map<string, number>()
  neighbours = new Map()
  for (const e of props.edges) {
    const { source, target } = e.data
    degree.set(source, (degree.get(source) ?? 0) + 1)
    degree.set(target, (degree.get(target) ?? 0) + 1)
    if (!neighbours.has(source)) neighbours.set(source, new Set())
    if (!neighbours.has(target)) neighbours.set(target, new Set())
    neighbours.get(source)!.add(target)
    neighbours.get(target)!.add(source)
  }

  // 保留上一轮的位置：切换视图时不必从头炸开一次。
  const previous = new Map(simNodes.map((n) => [n.id, n]))

  simNodes = props.nodes.map((n) => {
    const deg = degree.get(n.data.id) ?? 0
    const old = previous.get(n.data.id)
    return {
      id: n.data.id,
      label: n.data.label,
      kind: n.data.kind,
      zone: n.data.zone,
      href: n.data.href,
      focus: Boolean(n.data.focus),
      degree: deg,
      // 度数越高画得越大，一眼能看出枢纽在哪；开方是为了别让个别节点吞掉整张图。
      radius: (n.data.focus ? 8 : 4.5) + Math.sqrt(deg) * 1.6,
      color: nodeFill(n.data.kind, n.data.zone, deg, Boolean(n.data.focus)),
      x: old?.x,
      y: old?.y,
    }
  })

  const index = new Map(simNodes.map((n) => [n.id, n]))
  simLinks = props.edges
    .filter((e) => index.has(e.data.source) && index.has(e.data.target))
    .map((e) => ({ source: e.data.source, target: e.data.target, kind: e.data.kind }))

  byDegree = [...simNodes].sort(
    (a, b) => Number(b.focus) - Number(a.focus) || b.degree - a.degree,
  )
}

function makeSimulation() {
  sim?.stop()
  sim = forceSimulation<SimNode, SimLink>(simNodes)
    .force(
      'link',
      // 不写死 strength：d3 默认按端点度数自适应（1/min(deg)），枢纽才散得开。
      forceLink<SimNode, SimLink>(simLinks).id((d) => d.id).distance(props.linkDistance),
    )
    // 孤立节点不该和枢纽用同样的斥力：它们没有连线拉着，
    // 会一路飘到很远，把整张图的尺度撑爆，核心反而缩成一个看不清的小点。
    // 所以给它们弱斥力 + 强向心力，聚成核心外围的一圈。
    .force(
      'charge',
      forceManyBody<SimNode>()
        .strength((d) => -props.repel * (d.degree ? 1 : 0.18))
        .distanceMax(520)
        .theta(0.9),
    )
    .force('collide', forceCollide<SimNode>((d) => d.radius + 7).iterations(1))
    .force('center', forceCenter(0, 0).strength(0.03))
    .force('x', forceX<SimNode>(0).strength((d) => (d.degree ? 0.02 : 0.09)))
    .force('y', forceY<SimNode>(0).strength((d) => (d.degree ? 0.02 : 0.09)))
    .alphaDecay(0.018)
    .velocityDecay(0.3)

  sim.on('tick', schedule)
  // 先闷头跑几十帧，省得开场是一团从原点炸开的烟花。
  for (let i = 0; i < 70; i += 1) sim.tick()
  fit()
}

// ── 绘制 ────────────────────────────────────────────────

function schedule() {
  if (frame) return
  frame = requestAnimationFrame(() => {
    frame = 0
    draw()
  })
}

function sizeCanvas() {
  const el = canvas.value
  const box = wrap.value
  if (!el || !box) return
  const dpr = window.devicePixelRatio || 1
  const w = box.clientWidth
  const h = box.clientHeight
  el.width = Math.round(w * dpr)
  el.height = Math.round(h * dpr)
  el.style.width = `${w}px`
  el.style.height = `${h}px`
  // 画布变宽 / 变窄（拉窗口）：把视图平移半个差值，视图中心留在画布中心，
  // 缩放倍数不动——从前图整个偏到一边。不重新 fit：人自己缩放、拖过的视图不丢。
  // 第一次量（lastW 为 0）不挪：那时的视图由 fit 定。
  if (lastW && lastH && (w !== lastW || h !== lastH)) {
    select(el).call(zoomBehavior.translateBy, (w - lastW) / 2 / transform.k, (h - lastH) / 2 / transform.k)
  }
  lastW = w
  lastH = h
  schedule()
}

function truncate(ctx: CanvasRenderingContext2D, text: string): string {
  if (ctx.measureText(text).width <= LABEL_MAX_PX) return text
  let cut = text
  while (cut.length > 1 && ctx.measureText(`${cut}…`).width > LABEL_MAX_PX) {
    cut = cut.slice(0, -1)
  }
  return `${cut}…`
}

function draw() {
  const el = canvas.value
  const ctx = el?.getContext('2d')
  if (!el || !ctx) return
  const dpr = window.devicePixelRatio || 1
  const w = el.width / dpr
  const h = el.height / dpr

  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, w, h)

  const lit = hovered ? neighbours.get(hovered.id) ?? new Set<string>() : null
  const isLit = (n: SimNode) => !lit || n === hovered || lit.has(n.id)

  // ── 连线（世界坐标） ──
  ctx.save()
  ctx.translate(transform.x, transform.y)
  ctx.scale(transform.k, transform.k)
  ctx.lineWidth = 1 / transform.k

  for (const link of simLinks) {
    const a = link.source as SimNode
    const b = link.target as SimNode
    if (a.x === undefined || b.x === undefined) continue
    const on = !lit || (isLit(a) && isLit(b) && (a === hovered || b === hovered))
    // 边退到背景里（透明度 .2 上下）；悬停时连着它的那几条才亮出来。
    ctx.strokeStyle = palette.dim
    ctx.globalAlpha = lit ? (on ? 0.75 : 0.05) : 0.2
    ctx.beginPath()
    ctx.moveTo(a.x!, a.y!)
    ctx.lineTo(b.x!, b.y!)
    ctx.stroke()
  }

  for (const n of simNodes) {
    if (n.x === undefined) continue
    ctx.globalAlpha = isLit(n) ? 1 : 0.12
    ctx.fillStyle = n.color
    ctx.beginPath()
    // 缩得很小时半径会小于一个像素，圆点就消失了——给它一个屏幕尺寸下限。
    ctx.arc(n.x!, n.y!, Math.max(n.radius, 1.6 / transform.k), 0, Math.PI * 2)
    ctx.fill()
    if (n === hovered || n.focus) {
      ctx.strokeStyle = palette.fg
      ctx.lineWidth = 2 / transform.k
      ctx.stroke()
      ctx.lineWidth = 1 / transform.k
    } else if (n.kind === 'service') {
      // 服务节点描一圈 2px 画布底色：一团文档里一眼认得出哪几个是服务。
      ctx.strokeStyle = palette.bg
      ctx.lineWidth = 2 / transform.k
      ctx.stroke()
      ctx.lineWidth = 1 / transform.k
    }
  }
  ctx.restore()
  ctx.globalAlpha = 1

  if (!props.labels) return

  // ── 标签（屏幕坐标，字号恒定） ──
  //
  // 挑谁画、按什么先后由 lib/graphLabels.ts 决定：平时只标视野里的枢纽，悬停只标它和邻居，
  // 放大后放开；摆的时候撞上已经摆下的就跳过。字外面描一圈画布底色当「光晕」，压在连线上
  // 也读得清。从前是每帧给 800 个节点逐个量字、逐个占格子，现在只量候选、而且每个节点只量一次。
  ctx.font = `600 ${LABEL_FONT_PX}px ${css('--sans', 'system-ui, sans-serif')}`
  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  ctx.lineJoin = 'round'
  ctx.lineWidth = 3
  ctx.strokeStyle = palette.bg
  ctx.fillStyle = palette.fg

  const sx = (n: SimNode) => n.x! * transform.k + transform.x
  const sy = (n: SimNode) => n.y! * transform.k + transform.y
  const inView = (n: SimNode) => {
    if (n.x === undefined) return false
    const x = sx(n)
    const y = sy(n)
    return x >= -LABEL_MAX_PX && x <= w + LABEL_MAX_PX && y >= -20 && y <= h + 20
  }
  const picked = labelCandidates(byDegree, inView, {
    hovered: hovered?.id ?? null,
    neighbours: lit,
    k: transform.k,
  })

  const boxes = picked.map((n) => {
    if (n.text === undefined) {
      n.text = truncate(ctx, n.label)
      n.textW = ctx.measureText(n.text).width
    }
    const half = (n.textW ?? 0) / 2 + 2
    const x = sx(n)
    const top = sy(n) + n.radius * transform.k + 2
    return { x0: x - half, y0: top, x1: x + half, y1: top + LABEL_FONT_PX + 2 }
  })
  for (const i of placeBoxes(boxes)) {
    const n = picked[i]
    const x = sx(n)
    ctx.strokeText(n.text!, x, boxes[i].y0)
    ctx.fillText(n.text!, x, boxes[i].y0)
  }
}

// ── 交互 ────────────────────────────────────────────────

function nodeAt(clientX: number, clientY: number): SimNode | null {
  const el = canvas.value
  if (!el) return null
  const box = el.getBoundingClientRect()
  const [wx, wy] = transform.invert([clientX - box.left, clientY - box.top])
  let best: SimNode | null = null
  let bestDist = Infinity
  for (const n of simNodes) {
    if (n.x === undefined) continue
    const dx = n.x! - wx
    const dy = n.y! - wy
    const d2 = dx * dx + dy * dy
    // 命中范围随缩放放宽一点，缩得很小时也点得中。
    const reach = n.radius + 6 / transform.k
    if (d2 < reach * reach && d2 < bestDist) {
      best = n
      bestDist = d2
    }
  }
  return best
}

function fit() {
  const box = wrap.value
  if (!box || !simNodes.length) return
  let minX = Infinity
  let minY = Infinity
  let maxX = -Infinity
  let maxY = -Infinity
  for (const n of simNodes) {
    if (n.x === undefined) continue
    minX = Math.min(minX, n.x!)
    maxX = Math.max(maxX, n.x!)
    minY = Math.min(minY, n.y!)
    maxY = Math.max(maxY, n.y!)
  }
  if (!Number.isFinite(minX)) return
  const w = box.clientWidth
  const h = box.clientHeight
  // 局部图 / 服务视角带一个焦点：以它为中心、按离它最远的节点定倍数——焦点落在画布正中，
  // 不会被布局挤到某个角上、压在四角浮层底下；全局图没有焦点，照旧框住整张图。
  const focus = simNodes.find((n) => n.focus && n.x !== undefined)
  const cx = focus ? focus.x! : (minX + maxX) / 2
  const cy = focus ? focus.y! : (minY + maxY) / 2
  const spanX = focus ? 2 * Math.max(cx - minX, maxX - cx) : maxX - minX
  const spanY = focus ? 2 * Math.max(cy - minY, maxY - cy) : maxY - minY
  const k = Math.min(8, Math.max(0.05, 0.9 * Math.min(w / (spanX || 1), h / (spanY || 1))))
  const t = zoomIdentity.translate(w / 2, h / 2).scale(k).translate(-cx, -cy)
  if (canvas.value) select(canvas.value).call(zoomBehavior.transform, t)
  else transform = t
  schedule()
}

const zoomBehavior = zoom<HTMLCanvasElement, unknown>()
  .scaleExtent([0.05, 8])
  .filter((event: MouseEvent | WheelEvent | TouchEvent) => {
    if (event.type === 'wheel') return true
    // 起手落在节点上就是拖节点，不是拖画布。
    const point = 'touches' in event ? event.touches[0] : (event as MouseEvent)
    if (!point) return true
    return !nodeAt(point.clientX, point.clientY)
  })
  .on('zoom', (event) => {
    transform = event.transform
    schedule()
  })

const dragBehavior = drag<HTMLCanvasElement, unknown, SimNode>()
  .subject((event) => nodeAt(event.sourceEvent.clientX, event.sourceEvent.clientY) ?? undefined!)
  .on('start', (event) => {
    if (!event.subject) return
    dragging = true
    // 把 alpha 顶起来，邻居才会跟着动——这一下就是「活的」和「死的」的区别。
    sim?.alphaTarget(0.3).restart()
    event.subject.fx = event.subject.x
    event.subject.fy = event.subject.y
  })
  .on('drag', (event) => {
    if (!event.subject || !canvas.value) return
    const box = canvas.value.getBoundingClientRect()
    const [wx, wy] = transform.invert([
      event.sourceEvent.clientX - box.left,
      event.sourceEvent.clientY - box.top,
    ])
    event.subject.fx = wx
    event.subject.fy = wy
  })
  .on('end', (event) => {
    dragging = false
    if (!event.subject) return
    sim?.alphaTarget(0)
    // 松手就放开，让它重新被力场接管（按住 shift 松手则钉住）。
    if (!event.sourceEvent?.shiftKey) {
      event.subject.fx = null
      event.subject.fy = null
    }
  })

function onMove(event: MouseEvent) {
  if (dragging) return
  const hit = nodeAt(event.clientX, event.clientY)
  if (hit !== hovered) {
    hovered = hit
    if (canvas.value) canvas.value.style.cursor = hit?.href ? 'pointer' : hit ? 'grab' : 'default'
    schedule()
  }
}

function onLeave() {
  if (hovered) {
    hovered = null
    schedule()
  }
}

function onClick(event: MouseEvent) {
  const hit = nodeAt(event.clientX, event.clientY)
  if (hit?.href) emit('navigate', hit.href)
}

function reheat() {
  sim
    ?.force(
      'link',
      forceLink<SimNode, SimLink>(simLinks).id((d) => d.id).distance(props.linkDistance),
    )
    .force(
      'charge',
      forceManyBody<SimNode>()
        .strength((d) => -props.repel * (d.degree ? 1 : 0.18))
        .distanceMax(520)
        .theta(0.9),
    )
    .alpha(0.6)
    .restart()
}

/** 缩放键（关系图页右下角）：以画布中心为锚放大 / 缩小一档。 */
function zoomBy(factor: number) {
  if (canvas.value) select(canvas.value).call(zoomBehavior.scaleBy, factor)
}
function zoomIn() {
  zoomBy(1.3)
}
function zoomOut() {
  zoomBy(1 / 1.3)
}

defineExpose({ fit, zoomIn, zoomOut })

onMounted(() => {
  readPalette()
  build()
  makeSimulation()
  sizeCanvas()
  const el = canvas.value
  if (el) {
    select(el).call(dragBehavior).call(zoomBehavior)
    el.addEventListener('mousemove', onMove)
    el.addEventListener('mouseleave', onLeave)
    el.addEventListener('click', onClick)
  }
  observer = new ResizeObserver(sizeCanvas)
  if (wrap.value) observer.observe(wrap.value)
  // 网页字体（Figtree、Noto Sans SC）是异步加载的：第一帧量字时它可能还没到，缓存下来的就是
  // 后备字体的宽度。字体到了清一次缓存、重画一帧。
  void document.fonts?.ready.then(() => {
    for (const n of simNodes) n.text = undefined
    schedule()
  })
  stopScheme = onSchemeChange(onScheme)
})

onBeforeUnmount(() => {
  sim?.stop()
  observer?.disconnect()
  stopScheme?.()
  if (frame) cancelAnimationFrame(frame)
  const el = canvas.value
  if (el) {
    el.removeEventListener('mousemove', onMove)
    el.removeEventListener('mouseleave', onLeave)
    el.removeEventListener('click', onClick)
  }
})

watch(
  () => [props.nodes, props.edges],
  () => {
    hovered = null
    build()
    makeSimulation()
    schedule()
  },
)
watch(() => [props.repel, props.linkDistance], reheat)
watch(() => props.labels, schedule)
</script>

<template>
  <div class="graph">
    <div ref="wrap" class="stage" :style="{ height: height ?? '68vh' }">
      <canvas ref="canvas" />
    </div>
  </div>
</template>

<style scoped>
/* 整页画布：不描边、不圆角，底上铺 22px 点阵。点阵固定在画布上、不跟着平移——
   它只是「这是一张可以拖的纸」的暗示，不是坐标网格。 */
.stage {
  position: relative;
  overflow: hidden;
  background-color: var(--bg);
  background-image: radial-gradient(
    color-mix(in srgb, var(--fg-dim) 22%, transparent) 1px,
    transparent 1.4px
  );
  background-size: 22px 22px;
}

canvas {
  display: block;
  touch-action: none;
}
</style>
