<script setup lang="ts">
/**
 * 预处理卡：分诊结论、把握、模型、一句话复述、定位到的原文、理由。
 *
 * 理由引用了查看人看不见的文档时，后端只给 reasoning_hidden，这里说一句已隐藏——
 * 分诊结论与草稿照常显示（草稿只改目标文档本身，审核人一定看得见）。没跑（skipped）、在跑（queued /
 * running）、跑挂了（failed）各有一句，审核人知道下一步能做什么。理由里的 [[basename#小节]]
 * 按字面显示，不做成链接——它是模型写的字。
 */
import { computed } from 'vue'

import { CONFIDENCE_LABEL, triageBadge } from '../../lib/contributions'
import type { TriageStatus, TriageView } from '../../types'

const props = defineProps<{ t: TriageView | null; triageStatus: TriageStatus }>()

const badge = computed(() => triageBadge({ status: props.triageStatus, route: props.t?.route ?? null }))
</script>

<template>
  <section class="triage" aria-label="预处理">
    <header class="thead">
      <h3 class="lbl">预处理</h3>
      <span v-if="badge" class="badge" :class="`badge-${badge.tone}`">{{ badge.label }}</span>
      <span v-if="t?.confidence" class="tagchip">{{ CONFIDENCE_LABEL[t.confidence] }}</span>
      <span v-if="t?.model" class="model mono">{{ t.model }}</span>
    </header>

    <p v-if="triageStatus === 'skipped'" class="hint">没开预处理，这条没跑：可以直接转入待修复，或者自己动手改。</p>
    <p v-else-if="triageStatus === 'queued' || triageStatus === 'running'" class="hint">
      正在排队预处理，好了会出现分诊结论与草稿。
    </p>
    <p v-else-if="triageStatus === 'failed'" class="notice notice-bad">
      预处理失败：{{ t?.error || '原因不明' }}。可以重新预处理，也可以直接转入待修复或自己动手改。
    </p>

    <template v-if="t && triageStatus === 'done'">
      <p v-if="t.summary" class="summary">{{ t.summary }}</p>
      <figure v-if="t.located" class="located">
        <figcaption>定位到 {{ t.located.basename }}<template v-if="t.located.section"> · {{ t.located.section }}</template></figcaption>
        <!-- 模型摘的片段在文档里逐字找不到时后端给空串：不画空引用块，说一句 -->
        <blockquote v-if="t.located.excerpt">{{ t.located.excerpt }}</blockquote>
        <p v-else class="noexcerpt">预处理摘的片段在这篇里逐字找不到，不展示。</p>
      </figure>
      <p v-if="t.reasoning_hidden" class="notice">理由引用了你看不到的文档，已隐藏；分诊结论与草稿照常显示。</p>
      <p v-else-if="t.reasoning" class="reasoning">{{ t.reasoning }}</p>
      <p v-if="t.duplicate_of" class="dup">
        和 <RouterLink :to="`/review/c/${t.duplicate_of}`">贡献 #{{ t.duplicate_of }}</RouterLink> 说的是同一件事。
      </p>
      <p v-if="t.suggested_location" class="loc">
        建议落点：<code>{{ t.suggested_location.directory }}/{{ t.suggested_location.filename }}</code>
      </p>
    </template>
  </section>
</template>

<style scoped>
.triage {
  display: grid;
  gap: 0.5rem;
  padding: 0.8rem 0.95rem;
  border-radius: var(--r-card);
  background: var(--bg-soft);
}
.thead {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}
.lbl {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.model {
  color: var(--fg-dim);
  font-size: 0.75rem;
}
.hint,
.notice,
.summary,
.reasoning,
.dup,
.loc {
  margin: 0;
}
.summary {
  font-weight: 500;
}
.reasoning {
  color: var(--fg-mid);
  font-size: 0.88rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.located {
  margin: 0;
}
.located figcaption {
  margin-bottom: 0.25rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.located blockquote {
  margin: 0;
  padding: 0.45rem 0.7rem;
  border-radius: var(--r);
  background: var(--surface);
  color: var(--fg-mid);
  font-size: 0.86rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.noexcerpt {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.84rem;
}
.dup,
.loc {
  color: var(--fg-mid);
  font-size: 0.86rem;
}
</style>
