<script setup lang="ts">
import { computed } from 'vue'
import { useRoute } from 'vue-router'

import { navAriaLabel, navGroups } from '../lib/navItems'
import { useSession } from '../stores/session'

/**
 * 导航入口。两种样子：`rail` 是桌面图标栏（图标在上、名字在下），不带就是一行一个的列表
 * （「我的」弹层、手机抽屉）。`part` 选画哪几组：常用的（main）、收进「我的」的（more）、全部（all）。
 *
 * 角标：列表里是一枚浅蓝的数（>99 写 99+），图标栏里只剩一个点；数字只给眼睛看，
 * 读屏从链接名字里听（「审核台，3 条待审」）。审核台、我的贡献是嵌套路由：打开其中一条时父入口照样是当前项。
 */
const props = withDefaults(defineProps<{ part?: 'main' | 'more' | 'all'; rail?: boolean }>(), {
  part: 'all',
  rail: false,
})

const store = useSession()
const route = useRoute()
const groups = computed(() => {
  const all = navGroups(store.session)
  if (props.part === 'all') return all
  return props.part === 'main' ? all.slice(0, 1) : all.slice(1)
})

function isOn(key: string): boolean {
  return route.matched.some((r) => r.name === key)
}
</script>

<template>
  <nav class="sidenav" :class="{ rail }" :aria-label="part === 'more' ? '个人与管理' : '主导航'">
    <div v-for="g in groups" :key="g.label || 'main'" class="group">
      <RouterLink
        v-for="item in g.items"
        :key="item.key"
        :to="item.to"
        class="item"
        :class="{ on: isOn(item.key) }"
        :title="rail ? navAriaLabel(item) : undefined"
        :aria-label="navAriaLabel(item)"
        :aria-current="isOn(item.key) ? 'page' : undefined"
      >
        <component :is="item.icon" :size="rail ? 20 : 18" :stroke-width="1.6" class="ic" aria-hidden="true" />
        <span>{{ item.label }}</span>
        <span v-if="item.badge && !rail" class="nbadge num" aria-hidden="true">{{ item.badge > 99 ? '99+' : item.badge }}</span>
        <span v-else-if="item.badge" class="ndot" aria-hidden="true" />
      </RouterLink>
    </div>
  </nav>
</template>

<style scoped>
.group {
  display: flex;
  flex-direction: column;
  gap: 1px;
}
.group + .group {
  margin-top: 0.4rem;
  padding-top: 0.4rem;
  border-top: 1px solid var(--line-soft);
}
.item {
  position: relative;
  display: flex;
  align-items: center;
  gap: 0.7rem;
  height: 38px;
  padding: 0 0.7rem;
  border-radius: var(--r);
  color: var(--fg-mid);
  font-size: 0.9063rem;
}
.item:hover {
  color: var(--accent);
  text-decoration: none;
}
.ic {
  flex: none;
}
.item.on {
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 500;
}
/* 角标：浅蓝底链接色（--link 落在 --accent-soft 上，tokens.spec 里有）。 */
.nbadge {
  margin-left: auto;
  min-width: 1.3rem;
  height: 1.3rem;
  padding: 0 0.4rem;
  border-radius: var(--pill);
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.75rem;
  font-weight: 500;
  line-height: 1.3rem;
  text-align: center;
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

/* 图标栏：图标在上、名字在下；当前项是一块和纸同色的底。 */
.rail .group {
  gap: 5px;
}
.rail .item {
  flex-direction: column;
  gap: 3px;
  width: 64px;
  height: auto;
  padding: 9px 0 6px;
  border-radius: 14px;
  font-size: 0.7813rem;
  line-height: 1.4;
}
.rail .item.on {
  background: var(--bg);
}

@media (max-width: 900px) {
  .item {
    height: 42px;
  }
}
</style>
