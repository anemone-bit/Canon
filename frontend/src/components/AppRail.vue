<script setup lang="ts">
import { UserRound } from 'lucide-vue-next'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute } from 'vue-router'

import BrandMark from './BrandMark.vue'
import SideNav from './SideNav.vue'
import SidebarFooter from './SidebarFooter.vue'
import { isWriter, writebackBlocked } from '../lib/access'
import { layoutName } from '../lib/layout'
import { navGroups } from '../lib/navItems'
import { useSession } from '../stores/session'

/**
 * 桌面左边的图标栏：logo → 常用的几个入口 → 底部「我的」。
 *
 * 不常用的都收进「我的」：MCP token、我的贡献、审核台、管理，还有外观、导出、登录方式、登出。
 * 里面有东西要看（待审、有新进展、写回停了、有提交没推出去）时，「我的」上亮一个点。
 *
 * 弹层不是模态的：点外面、按 Esc、换了页面都会关；Esc 关掉时焦点回到「我的」。
 */
const store = useSession()
const route = useRoute()

const more = computed(() => navGroups(store.session).slice(1).flatMap((g) => g.items))
const inMore = computed(() => more.value.some((i) => route.matched.some((r) => r.name === i.key)))

const unpushed = ref(0)
const hints = computed(() => [
  ...more.value.filter((i) => i.badge).map((i) => i.badgeHint ?? `${i.label} ${i.badge} 条`),
  ...(isWriter(store.session) && writebackBlocked(store.session) ? ['写回暂停'] : []),
  ...(unpushed.value ? [`${unpushed.value} 个提交未推送`] : []),
])
const label = computed(() => (hints.value.length ? `我的，${hints.value.join('、')}` : '我的'))

const open = ref(false)
const root = ref<HTMLElement | null>(null)
const trigger = ref<HTMLButtonElement | null>(null)

function close(refocus = false) {
  if (!open.value) return
  open.value = false
  if (refocus) void nextTick(() => trigger.value?.focus())
}

function onDocumentClick(event: MouseEvent) {
  if (root.value && !root.value.contains(event.target as Node)) close()
}

function onKeydown(event: KeyboardEvent) {
  if (event.key !== 'Escape' || event.defaultPrevented) return
  // 「登录方式」对话框是从这里开的：它开着时 Esc 归它
  if (document.querySelector('dialog[open]')) return
  close(true)
}

watch(
  () => route.fullPath,
  () => close(),
)

onMounted(() => {
  document.addEventListener('click', onDocumentClick)
  document.addEventListener('keydown', onKeydown)
})
onBeforeUnmount(() => {
  document.removeEventListener('click', onDocumentClick)
  document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div class="iconrail">
    <RouterLink to="/" class="brand" :aria-label="`${layoutName() || 'Canon'} 首页`" :title="layoutName() || 'Canon'">
      <BrandMark :size="34" />
    </RouterLink>

    <SideNav part="main" rail />

    <div ref="root" class="mine">
      <button
        ref="trigger"
        type="button"
        class="minebtn"
        :class="{ on: inMore || open }"
        aria-haspopup="dialog"
        :aria-expanded="open"
        :aria-label="label"
        :title="hints.length ? label : undefined"
        @click="open = !open"
      >
        <UserRound :size="20" :stroke-width="1.6" aria-hidden="true" />
        <span aria-hidden="true">我的</span>
        <span v-if="hints.length" class="ndot" aria-hidden="true" />
      </button>
      <!-- v-show 不用 v-if：底部那块要一直挂着去取写回状态，「我的」上的点才亮得起来。 -->
      <div v-show="open" class="minepop" role="dialog" aria-label="我的">
        <SideNav part="more" @click="close()" />
        <SidebarFooter @unpushed="unpushed = $event" />
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 高度与吸顶由 AppShell 的 .apprail 给。矮屏放不下时整条自己滚。 */
.iconrail {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 20px 0 14px;
  background: var(--ground);
  overflow: hidden auto;
  overscroll-behavior: contain;
  scrollbar-width: none;
}
.brand {
  flex: none;
  margin-bottom: 18px;
  border-radius: 10px;
}

.mine {
  flex: none;
  margin-top: auto;
  padding-top: 12px;
}
/* 和上面的导航项一个样子（SideNav 的图标栏形态）。 */
.minebtn {
  position: relative;
  flex-direction: column;
  gap: 3px;
  width: 64px;
  padding: 9px 0 6px;
  border: 0;
  border-radius: 14px;
  background: none;
  color: var(--fg-mid);
  font-size: 0.7813rem;
  font-weight: 400;
  line-height: 1.4;
}
.minebtn:hover:not(:disabled) {
  background: none;
  color: var(--accent);
}
.minebtn.on,
.minebtn.on:hover:not(:disabled) {
  background: var(--bg);
  color: var(--accent);
}
.ndot {
  position: absolute;
  top: 8px;
  right: 15px;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--pop);
}

.minepop {
  position: fixed;
  bottom: 16px;
  left: calc(var(--rail-w) - 4px);
  width: 272px;
  max-height: calc(100vh - 32px);
  padding: 10px;
  overflow-y: auto;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
</style>
