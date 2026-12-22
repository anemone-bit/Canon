<script setup lang="ts">
import type { Component } from 'vue'

/**
 * 空状态：圆形图标瓦片 + 一句标题 + 一句说明 + 可选按钮（默认插槽）。
 *
 * 替掉「虚线框里一句灰字」和「表格里一个『无』」的写法——空不是错，但要让人
 * 一眼看出「这里确实什么都没有」，而不是「页面还没加载完」。
 *
 * tone 只换图标瓦片的颜色：默认灰；`ok` 是「没有问题」这种好消息（库健康的绿勾）；
 * `accent` 是「等着你来」（审核台的收件箱，设计稿的 Review 画板）。
 */
withDefaults(
  defineProps<{ icon: Component; title: string; text?: string; tone?: 'plain' | 'ok' | 'accent' }>(),
  { tone: 'plain' },
)
</script>

<template>
  <div class="emptystate" :class="`tone-${tone}`">
    <span class="icon" aria-hidden="true"><component :is="icon" :size="22" /></span>
    <p class="title">{{ title }}</p>
    <p v-if="text" class="text">{{ text }}</p>
    <div v-if="$slots.default" class="actions"><slot /></div>
  </div>
</template>

<style scoped>
.emptystate {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 2.8rem 1.5rem;
  text-align: center;
}
.icon {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  margin-bottom: 0.9rem;
  border-radius: 50%;
  background: var(--bg-sunken);
  color: var(--fg-dim);
}
.tone-ok .icon {
  background: var(--ok-bg);
  color: var(--ok);
}
.tone-accent .icon {
  background: var(--accent-soft);
  color: var(--link);
}
.title {
  margin: 0;
  color: var(--fg);
  font-weight: 500;
}
.text {
  max-width: 32rem;
  margin: 0.35rem 0 0;
  color: var(--fg-dim);
  font-size: 0.875rem;
}
.actions {
  display: flex;
  gap: 0.5rem;
  margin-top: 1.1rem;
}
</style>
