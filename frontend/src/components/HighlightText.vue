<script setup lang="ts">
import type { Segment } from '../lib/highlight'

/**
 * 把 highlight() 的分段画出来：命中的包 `<mark>`，其余原样。
 *
 * 逐段 `{{ }}` 插值、不用 v-html——标题与片段来自库内容，里面的 `<` `&` 都得按文字显示。
 */
defineProps<{ segments: Segment[] }>()
</script>

<template>
  <template v-for="(s, i) in segments" :key="i"><mark v-if="s.hit">{{ s.text }}</mark><template v-else>{{ s.text }}</template></template>
</template>
