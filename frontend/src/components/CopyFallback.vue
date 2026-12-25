<script setup lang="ts">
import { onMounted, ref } from 'vue'

/**
 * 浏览器不让写剪贴板时的退路：整段放进只读文本框，一出现就选中，按复制键就能带走；再点一下也是全选。
 *
 * 只在文字没有第二份的时候用（提示词里带着刚签出来的 token，槽位一轮换，上一份配置就作废了）。
 */
defineProps<{ text: string; label: string }>()

const field = ref<HTMLTextAreaElement | null>(null)
onMounted(() => field.value?.focus())

function selectAll() {
  field.value?.select()
}
</script>

<template>
  <textarea
    ref="field"
    class="copyfallback mono"
    readonly
    rows="6"
    :value="text"
    :aria-label="label"
    @focus="selectAll"
    @click="selectAll"
  />
</template>

<style scoped>
.copyfallback {
  display: block;
  width: 100%;
  font-size: 0.75rem;
}
</style>
