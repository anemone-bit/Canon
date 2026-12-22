<script setup lang="ts">
import { X } from 'lucide-vue-next'

import BrandMark from './BrandMark.vue'
import NavSidebar from './NavSidebar.vue'
import SideNav from './SideNav.vue'
import SidebarFooter from './SidebarFooter.vue'
import { layoutName } from '../lib/layout'

/**
 * 手机上的导航抽屉：logo 与库名 → 全部入口 → 目录树 → 底部信息。
 * 桌面上这些分在图标栏（AppRail）和纸左边的目录树一栏里。开合归 AppShell 管。
 */
const emit = defineEmits<{ close: [] }>()
</script>

<template>
  <aside class="appside">
    <div class="brandrow">
      <RouterLink to="/" class="brand" :aria-label="`${layoutName() || 'Canon'} 首页`">
        <BrandMark :size="30" />
        <span class="bname">{{ layoutName() || 'Canon' }}</span>
      </RouterLink>
      <button type="button" class="ghost icon" aria-label="关闭导航" title="关闭导航" @click="emit('close')">
        <X :size="18" aria-hidden="true" />
      </button>
    </div>
    <SideNav part="all" />
    <NavSidebar class="tree" />
    <SidebarFooter drawer class="foot" />
  </aside>
</template>

<style scoped>
/* 高度由 AppShell 的 .drawerside 用 top / bottom 撑满；内容比屏幕高时整栏自己滚。 */
.appside {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: var(--surface);
  overflow-y: auto;
  overscroll-behavior: contain;
}
.brandrow {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  padding: 0.75rem 0.6rem 0.6rem 1.1rem;
}
.brand {
  display: flex;
  align-items: center;
  gap: 0.65rem;
  flex: 1;
  min-width: 0;
  color: var(--fg);
  font-weight: 600;
}
.brand:hover {
  text-decoration: none;
}
.bname {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.appside > .sidenav {
  padding: 0 0.6rem;
}
/* 树有个最小高度：矮到连这点都放不下时，由整栏滚动兜底。 */
.tree {
  flex: 1 0 14rem;
  margin-top: 0.75rem;
  border-top: 1px solid var(--line);
}
.foot {
  margin: 0 0.6rem 0.6rem;
}
</style>
