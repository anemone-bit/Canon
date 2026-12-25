<script setup lang="ts">
import { CloudOff, RefreshCw } from 'lucide-vue-next'

import EmptyState from './EmptyState.vue'

/**
 * 第一条路由就没走通（服务在重启、反代 502、手机网络抖了一下）时的整页。
 *
 * 这时没有会话也没有当前页面，外壳画不出来，所以由 main.ts 单独挂这一个组件，不走 App.vue。
 */
function retry() {
  window.location.reload()
}
</script>

<template>
  <main class="booterror" role="alert">
    <EmptyState :icon="CloudOff" title="连不上服务器" text="服务可能正在重启，或者网络断了。等几秒再试一次。">
      <button type="button" class="primary" @click="retry">
        <RefreshCw :size="15" aria-hidden="true" />重试
      </button>
    </EmptyState>
  </main>
</template>

<style scoped>
.booterror {
  display: grid;
  place-items: center;
  min-height: 100vh;
}
</style>
