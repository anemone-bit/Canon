<script setup lang="ts">
/**
 * 「上次没保存的改动还在」：回到一处留着底稿的编辑器时，恢复还是丢掉由人定，不自动塞进编辑器。
 */
import { computed } from 'vue'

const props = defineProps<{ at: number; note?: string }>()
defineEmits<{ restore: []; drop: [] }>()

const time = computed(() =>
  new Date(props.at).toLocaleString('zh-CN', { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
)
</script>

<template>
  <div class="notice notice-warn draftoffer" role="status">
    <span>上次没保存的改动还在（{{ time }}）。{{ note }}</span>
    <span class="btns">
      <button type="button" class="small" @click="$emit('restore')">恢复</button>
      <button type="button" class="ghost small" @click="$emit('drop')">丢掉</button>
    </span>
  </div>
</template>

<style scoped>
.draftoffer {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.5rem 1rem;
}
.btns {
  display: flex;
  gap: 0.5rem;
}
</style>
