<script setup lang="ts">
import { computed } from 'vue'

import { channelColor, stackDaily } from '../../lib/activity'
import { weekTicks } from '../../lib/dashboard'
import { fmtCount } from '../../lib/home'
import type { UsageDay } from '../../types'

/**
 * 每日趋势：按渠道堆叠的柱子，手写 SVG（不加图表库）。
 *
 * 几何在 lib/activity.ts::stackDaily（全图一个刻度、渠道从底往上叠）。画布是固定的 600 × 170 视口、横向
 * 随容器拉伸（preserveAspectRatio="none"，只画矩形，拉伸不走样）；柱宽按天数均分、封顶，7 天时不会胖成砖。
 * 颜色按渠道固定（channelColor），段与段之间描一圈卡片底色当缝。
 *
 * 可及性：整张图是 role="img" 加总括的 aria-label；每天一组 `<title>` 给悬停，每天还有一块整列高的
 * 透明命中区，矮到几乎看不见的柱子也点得到；另附一张只给读屏器的数据表（颜色之外的第二条通路）。
 */
const props = defineProps<{ daily: UsageDay[]; channels: string[] }>()

const W = 600
const H = 170
const MAX_BAR = 30

const bars = computed(() => {
  const days = stackDaily(props.daily, props.channels, H)
  const slot = days.length ? W / days.length : W
  const barW = Math.min(slot * 0.72, MAX_BAR)
  return days.map((d, i) => ({
    ...d,
    slotX: i * slot,
    slot,
    x: i * slot + (slot - barW) / 2,
    barW,
    tip:
      d.total === 0
        ? `${d.day}：没有调用`
        : `${d.day}：${d.segments.map((s) => `${s.channel} ${s.n} 次`).join(' · ')}（共 ${d.total} 次）`,
  }))
})

const peak = computed(() => Math.max(0, ...bars.value.map((b) => b.total)))
const total = computed(() => bars.value.reduce((s, b) => s + b.total, 0))
const ticks = computed(() => weekTicks(props.daily.map((d) => ({ week: d.day }))))

/** 图例：每个渠道一项，写区间内合计；与段用同一个颜色。 */
const legend = computed(() =>
  props.channels.map((channel) => ({
    channel,
    color: channelColor(channel, props.channels),
    n: props.daily.reduce((s, d) => s + (d.by_channel[channel] ?? 0), 0),
  })),
)
</script>

<template>
  <div class="trend">
    <p class="peak num">{{ peak ? `最高 ${fmtCount(peak)} 次/天` : '' }}</p>
    <div class="plot">
      <svg
        class="chart"
        :viewBox="`0 0 ${W} ${H}`"
        preserveAspectRatio="none"
        role="img"
        :aria-label="`最近 ${daily.length} 天每日调用次数，按渠道堆叠，共 ${total} 次`"
      >
        <g v-for="b in bars" :key="b.day" class="day">
          <title>{{ b.tip }}</title>
          <rect class="hit" :x="b.slotX" y="0" :width="b.slot" :height="H" />
          <rect
            v-for="s in b.segments"
            :key="s.channel"
            class="seg"
            :x="b.x"
            :y="s.y"
            :width="b.barW"
            :height="s.h"
            :fill="channelColor(s.channel, channels)"
          />
        </g>
      </svg>
    </div>
    <div class="ticks num" aria-hidden="true">
      <span v-for="t in ticks" :key="t">{{ t }}</span>
    </div>
    <ul class="legend">
      <li v-for="l in legend" :key="l.channel">
        <i :style="{ background: l.color }" aria-hidden="true"></i>
        <span class="name">{{ l.channel }}</span>
        <span class="n num">{{ fmtCount(l.n) }} 次</span>
      </li>
    </ul>

    <table class="sr-only">
      <caption>每日调用次数，按渠道</caption>
      <thead>
        <tr>
          <th scope="col">日期</th>
          <th v-for="c in channels" :key="c" scope="col">{{ c }}</th>
        </tr>
      </thead>
      <tbody>
        <tr v-for="d in daily" :key="d.day">
          <th scope="row">{{ d.day }}</th>
          <td v-for="c in channels" :key="c">{{ d.by_channel[c] ?? 0 }}</td>
        </tr>
      </tbody>
    </table>
  </div>
</template>

<style scoped>
.peak {
  min-height: 1.2em;
  margin: 0 0 0.3rem;
  color: var(--fg-dim);
  font-size: 0.75rem;
  text-align: right;
}
/* 底线用容器的下边框画（svg 里画会被裁掉半根线）。 */
.plot {
  border-bottom: 1px solid var(--line);
}
.chart {
  display: block;
  width: 100%;
  height: 170px;
}
.seg {
  /* 段与段之间、柱与柱之间一道卡片底色的细缝（圆环图同款）。 */
  stroke: var(--surface);
  stroke-width: 1px;
  vector-effect: non-scaling-stroke;
}
.hit {
  fill: transparent;
}
.day:hover .hit {
  fill: var(--hover);
}
.ticks {
  display: flex;
  justify-content: space-between;
  margin-top: 0.4rem;
  color: var(--fg-dim);
  font-size: 0.75rem;
}
.legend {
  display: flex;
  flex-wrap: wrap;
  gap: 0.35rem 1.2rem;
  margin: 0.8rem 0 0;
  padding: 0;
  list-style: none;
  font-size: 0.8rem;
}
.legend li {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}
.legend i {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 2px;
}
.legend .name {
  color: var(--fg-mid);
}
.legend .n {
  color: var(--fg-dim);
}
</style>
