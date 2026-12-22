<script setup lang="ts">
import { CircleAlert, RefreshCw } from 'lucide-vue-next'
import { computed } from 'vue'

import { NotFound } from '../api'
import MissingState from './MissingState.vue'

/**
 * 加载中 / 出错 / 不存在 三态的统一外壳。
 *
 * 「不存在」这句话是刻意的：后端对无权限的 zone 也返回 404（zone 硬墙），
 * 界面上**绝不能**提示「你可能没有权限」——那等于把硬墙变成存在性探测器。
 *
 * 骨架与出错态和页面同宽、同样居中：阅读页与其它各页在宽屏上都居中了，
 * 骨架还靠左的话，加载那一下内容会从左边跳到中间。默认 1100px 是列表页的宽度，
 * 超宽屏（≥2200px）跟列表页一起放到 1380（.listw）；首页这种铺满的页面传 `width="none"`。
 */
const props = withDefaults(
  defineProps<{
    loading: boolean
    error: unknown
    rows?: number
    width?: string
  }>(),
  { rows: 5, width: '1100px' },
)

defineEmits<{ retry: [] }>()

const missing = computed(() => props.error instanceof NotFound)
const message = computed(() =>
  props.error instanceof Error ? props.error.message || '加载失败' : '加载失败',
)
/** 用的是默认的列表页宽度：超宽屏那一档只管它，传了别的宽度（含 none）的页面自己说了算。 */
const listWidth = computed(() => props.width === '1100px')
</script>

<template>
  <div v-if="loading" class="loading" :class="{ listw: listWidth }" :style="{ '--w': width }" aria-busy="true">
    <div class="skeleton" style="width: 40%; height: 1.6rem" />
    <div v-for="i in rows" :key="i" class="skeleton" :style="{ width: `${92 - i * 7}%` }" />
  </div>

  <div v-else-if="error" class="state" :class="{ listw: listWidth }" :style="{ '--w': width }">
    <MissingState v-if="missing">
      没有这个东西。本站不做模糊猜测，也不提示「换个身份也许能看到」。
    </MissingState>
    <template v-else>
      <div class="notice notice-bad has-icon" role="alert">
        <CircleAlert :size="16" aria-hidden="true" /><span>{{ message }}</span>
      </div>
      <button type="button" @click="$emit('retry')">
        <RefreshCw :size="15" aria-hidden="true" />重试
      </button>
    </template>
  </div>

  <slot v-else />
</template>

<style scoped>
.loading,
.state {
  max-width: var(--w);
  margin-inline: auto;
}
/* 超宽屏（≥2200px）列表页的版心放到 1380px（目录 / 服务 / 访问管理 / 库健康同一档，3057efe）：
   默认宽度的骨架跟着放，出来的内容和骨架一样宽。 */
@media (min-width: 2200px) {
  .listw {
    max-width: 1380px;
  }
}
</style>
