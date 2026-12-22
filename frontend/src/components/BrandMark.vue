<script setup lang="ts">
/** 天蓝圆角方块里一笔线条「C」。图标栏、登录页、favicon 用的是同一个形状。 */
withDefaults(defineProps<{ size?: number }>(), { size: 30 })
</script>

<template>
  <span class="mark" :style="{ width: `${size}px`, height: `${size}px` }" aria-hidden="true">
    <svg
      :width="Math.round(size * 0.6)"
      :height="Math.round(size * 0.6)"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      stroke-width="2.4"
      stroke-linecap="round"
      stroke-linejoin="round"
    >
      <path d="M17 8.2a6.3 6.3 0 1 0 0 7.6" />
    </svg>
  </span>
</template>

<style scoped>
.mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  border-radius: 30%;
  background: var(--pop);
  color: #fff;
}
</style>
