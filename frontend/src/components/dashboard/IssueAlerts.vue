<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  broken: number
  orphan: number
  frontmatter: number
  stale: number
  staleDays: number
}>()

/**
 * 四项库健康计数，各链到库健康页对应的那一段。大于 0 的数用提醒色，是 0 的整行变淡：
 * 常亮的警告等于没有警告。每项什么意思写在 title 里。
 */
const items = computed(() =>
  [
    { anchor: 'broken', label: '断链', hint: '指向不存在的文档', n: props.broken },
    { anchor: 'orphan', label: '孤立页面', hint: '没有别的文档指向它', n: props.orphan },
    { anchor: 'frontmatter', label: 'frontmatter 问题', hint: '缺失或 YAML 解析失败', n: props.frontmatter },
    { anchor: 'stale', label: '可能过时', hint: `超过 ${props.staleDays} 天没有核对`, n: props.stale },
  ].sort((a, b) => Number(b.n > 0) - Number(a.n > 0)),
)
</script>

<template>
  <section>
    <h2>需要处理</h2>
    <RouterLink
      v-for="it in items"
      :key="it.anchor"
      class="alert"
      :class="{ quiet: it.n === 0 }"
      :to="`/health#${it.anchor}`"
      :title="it.hint"
    >
      <span>{{ it.label }}</span>
      <span class="n num">{{ it.n }}</span>
    </RouterLink>
  </section>
</template>

<style scoped>
h2 {
  margin: 0 0 0.45rem;
  font-size: 0.9688rem;
}
.alert {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 1rem;
  padding: 8px 0;
  color: var(--fg-mid);
}
.alert:hover {
  color: var(--accent);
  text-decoration: none;
}
.n {
  color: var(--warn);
  font-weight: 500;
}
.alert.quiet,
.quiet .n {
  color: var(--fg-dim);
  font-weight: 400;
}
.alert.quiet:hover {
  color: var(--accent);
}
</style>
