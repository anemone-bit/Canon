<script setup lang="ts">
import { computed, watchEffect } from 'vue'
import { useRoute } from 'vue-router'

import AppShell from './components/AppShell.vue'
import { layoutName } from './lib/layout'

const route = useRoute()
// 登录页自己就是一整屏，不套外壳。
const bare = computed(() => route.meta.anon === true)

// 浏览器标签页跟着库名走（canon.toml 的 name），没起名就是 Canon。
watchEffect(() => {
  document.title = layoutName() || 'Canon'
})
</script>

<template>
  <RouterView v-if="bare" />
  <AppShell v-else>
    <RouterView v-slot="{ Component }">
      <component :is="Component" />
    </RouterView>
  </AppShell>
</template>
