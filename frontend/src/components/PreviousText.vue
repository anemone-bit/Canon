<script setup lang="ts">
/**
 * 「你刚才的版本」：文档在你动手之后被改过，编辑器里换成了最新的，你写的那份只读留在旁边，
 * 要的段落自己复制回去——绝不自动合并，字也不能丢。编辑页与审核台共用。
 */
defineProps<{ text: string }>()
</script>

<template>
  <details class="previous" open>
    <summary>你刚才的版本（只读，要的段落复制回编辑器）</summary>
    <textarea readonly rows="8" aria-label="你刚才的版本" :value="text" />
  </details>
</template>

<style scoped>
.previous summary {
  color: var(--fg-mid);
  font-size: 0.84rem;
  cursor: pointer;
}
.previous textarea {
  width: 100%;
  margin-top: 0.4rem;
  font-family: var(--mono);
  font-size: 0.84rem;
}
</style>
