<script setup lang="ts">
/**
 * 一条贡献的原文：引文（带所在小节）、说明、建议的写法、依据。审核台、我的贡献共用。
 *
 * 全是用户写的字：一律按字面显示（不用 v-html），保留换行。引文对不上当前版本不拒收，
 * 这里标一句「引文在当前版本里没找到」——多半是文档在那之后改过。
 */
import type { ContributionDetail } from '../../types'

defineProps<{
  c: Pick<ContributionDetail, 'quote' | 'quote_section' | 'quote_found' | 'description' | 'suggestion' | 'evidence_refs'>
}>()
</script>

<template>
  <section class="cbody" aria-label="贡献原文">
    <figure v-if="c.quote" class="quote">
      <figcaption>
        <span class="lbl">引文</span><span v-if="c.quote_section" class="sec"> · {{ c.quote_section }}</span>
      </figcaption>
      <blockquote>{{ c.quote }}</blockquote>
      <p v-if="c.quote_found === false" class="notice notice-warn">引文在当前版本里没找到</p>
    </figure>
    <div class="field">
      <span class="lbl">说明</span>
      <p class="desc">{{ c.description }}</p>
    </div>
    <div v-if="c.suggestion" class="field">
      <span class="lbl">建议的写法</span>
      <p class="sugg">{{ c.suggestion }}</p>
    </div>
    <div v-if="c.evidence_refs.length" class="field">
      <span class="lbl">依据</span>
      <ul class="refs">
        <li v-for="(e, i) in c.evidence_refs" :key="i"><code>{{ e.kind }}: {{ e.value }}</code></li>
      </ul>
    </div>
  </section>
</template>

<style scoped>
.cbody {
  display: grid;
  gap: 0.75rem;
}
.lbl {
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.sec {
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.quote {
  margin: 0;
}
.quote figcaption {
  margin-bottom: 0.3rem;
}
.quote blockquote {
  margin: 0;
  padding: 0.55rem 0.8rem;
  border-radius: var(--r);
  background: var(--bg-sunken);
  color: var(--fg-mid);
  font-size: 0.88rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.quote .notice {
  margin: 0.4rem 0 0;
}
.field {
  display: grid;
  gap: 0.2rem;
}
.desc,
.sugg {
  margin: 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.refs {
  display: grid;
  gap: 0.2rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
</style>
