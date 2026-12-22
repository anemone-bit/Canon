<script setup lang="ts">
import { CircleAlert, CircleCheck, TriangleAlert, X } from 'lucide-vue-next'
import { computed } from 'vue'
import type { Component } from 'vue'

import { useToast } from '../stores/toast'
import type { Tone } from '../stores/toast'

/**
 * 全站提示条：浮层样式 + 左侧语义色图标 + x 关闭键。
 *
 * 放在顶栏下方正中，不再贴右下角：右下角是接入球和它的弹出层（ConnectFab），
 * 「接入提示词已复制」那条提示从前正好压在弹出层上；底边也不行——/ask 上浮起的输入卡、
 * 问答抽屉的输入框都在底边，输入卡还会随内容长高，放在底边哪儿都会压住一样能点的东西。
 * 顶栏下方这一条上也有能点的东西（关系图的视图工具条、/ask 的「新会话」、窄屏的导航抽屉），
 * 这里只该放会自己消失的提示；常驻的提示不许拿去压控件。
 * 文字一律正文色，档位只看图标的颜色——整句红字读起来吃力。
 */
const toast = useToast()

const ICON: Record<Tone, Component> = { ok: CircleCheck, warn: TriangleAlert, bad: CircleAlert }

/**
 * 两道读屏通道：成功与提醒走 polite 的 status；报错另走 alert，读屏马上念——
 * 从前只有一个 status，报错也得等读屏念完手上那句。两道一直都在（live region 要先在页面上，后塞进去的
 * 内容才念得出来）。两道都写 aria-atomic="false"：status / alert 默认整道重念，还挂着一条时再来一条，
 * 前一条连同「关闭」会被再念一遍。视觉上还是顶栏下方正中的一列，报错排在最后。
 */
const lanes = computed(() => [
  { key: 'calm', role: 'status', live: 'polite' as const, items: toast.items.filter((t) => t.tone !== 'bad') },
  // role=alert 自带 assertive，不再写 aria-live（两样都写有的读屏会念两遍）
  { key: 'bad', role: 'alert', live: undefined, items: toast.items.filter((t) => t.tone === 'bad') },
])
</script>

<template>
  <div class="host">
    <div v-for="lane in lanes" :key="lane.key" class="lane" :role="lane.role" :aria-live="lane.live" aria-atomic="false">
      <div v-for="t in lane.items" :key="t.id" class="toast" :class="`tone-${t.tone}`">
        <component :is="ICON[t.tone]" :size="17" class="ticon" aria-hidden="true" />
        <span class="text">{{ t.text }}</span>
        <button type="button" class="ghost icon" aria-label="关闭" @click="toast.dismiss(t.id)">
          <X :size="15" aria-hidden="true" />
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.host {
  position: fixed;
  left: 50%;
  /* 顶栏（sticky、z-index 30）下面留一点缝；z-index 60 与导航抽屉同级，DOM 在后，压得住它。 */
  top: calc(var(--top-offset) + 0.75rem);
  z-index: 60;
  transform: translateX(-50%);
  display: flex;
  flex-direction: column;
  align-items: center;
  width: max-content;
  max-width: min(30rem, calc(100vw - 2rem));
  /* 空着的时候不挡住下面的点击。 */
  pointer-events: none;
}
.lane {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.5rem;
}
/* 两道都有提示时中间留一样的缝；空着的那一道不占地方。 */
.lane:has(.toast) + .lane:has(.toast) {
  margin-top: 0.5rem;
}

/* 浮层：纸面底 + 圆角 14 + 浮层阴影（深色下 --shadow-lg 自带一圈亮边）。 */
.toast {
  pointer-events: auto;
  display: flex;
  align-items: flex-start;
  gap: 0.6rem;
  padding: 0.65rem 0.5rem 0.65rem 0.9rem;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
  color: var(--fg);
  font-size: 0.88rem;
  line-height: 1.55;
}
.ticon {
  flex: none;
  margin-top: 0.15rem;
}
.tone-ok .ticon {
  color: var(--ok);
}
.tone-warn .ticon {
  color: var(--warn);
}
.tone-bad .ticon {
  color: var(--bad);
}
.text {
  min-width: 0;
  overflow-wrap: anywhere;
}
/* 关闭键就是全站的 32×32 图标按钮，尺寸不另改；上下各让出一点，别把单行的提示条撑高。 */
.toast .icon {
  margin: -0.3rem -0.1rem -0.3rem 0;
  color: var(--fg-dim);
}
</style>
