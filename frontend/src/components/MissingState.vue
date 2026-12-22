<script setup lang="ts">
import { FileSearch, House, Search } from 'lucide-vue-next'

/**
 * 「不存在」：居中一大块瓦片 +「不存在」+ 一句话 + 回首页 / 去检索。
 *
 * 404 页和 AsyncBlock 的「不存在」态共用这个样子；那句话由默认插槽各自传进来、**各自保留原文**——
 * 404 页那句解释的是「为什么看不到与不存在给同一个答案」，AsyncBlock 那句说的是「不做模糊猜测」，
 * 意思不一样，不合并。两处都绝不能提示「你可能没有权限」：后端对不可见的东西也回 404（zone 硬墙），
 * 界面上说「没权限」等于把硬墙变成存在性探测器。
 */
</script>

<template>
  <div class="missing">
    <span class="tile" aria-hidden="true"><FileSearch :size="34" :stroke-width="1.6" /></span>
    <h1>不存在</h1>
    <p class="text"><slot /></p>
    <div class="actions">
      <RouterLink class="button primary" to="/"><House :size="16" aria-hidden="true" />回首页</RouterLink>
      <RouterLink class="button" to="/search"><Search :size="16" aria-hidden="true" />去检索</RouterLink>
    </div>
  </div>
</template>

<style scoped>
.missing {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.85rem;
  /* em 不是 rem：rem 恒为 16px，超宽屏 body 放到 17px 时它也跟着宽一点。 */
  max-width: 30em;
  margin: 0 auto;
  padding: 4rem 0 2rem;
  text-align: center;
}
.tile {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 72px;
  height: 72px;
  border-radius: 22px;
  background: var(--bg-sunken);
  color: var(--fg-dim);
}
h1 {
  margin: 0.4rem 0 0;
}
.text {
  margin: 0;
  color: var(--fg-mid);
  line-height: 1.75;
}
.actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.6rem;
  margin-top: 0.4rem;
}
</style>
