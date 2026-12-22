<script setup lang="ts">
/**
 * 一份提案的详情：编号、动作、状态、落点、理由、依据、审核意见、闸门、改动。
 * 审核台右栏（ProposalReview 在下面加审核键）与我的贡献右栏（MyProposalDetail，只读）共用。
 *
 * 「已通过，但没落成盘」「审核意见」两句沿用原审核台（ProposalsView）的原话。闸门报告提案这边是平铺的一串，
 * 用 gateReportOf 包成一组交给 GateReport。
 */
import { computed } from 'vue'

import DiffView from '../DiffView.vue'
import GateReport from './GateReport.vue'
import { gateReportOf, proposalKindBadge, proposalStatusBadge, when } from '../../lib/contributions'
import type { Proposal } from '../../types'

const props = defineProps<{ p: Proposal }>()

const kind = computed(() => proposalKindBadge(props.p.kind))
const status = computed(() => proposalStatusBadge(props.p.status))
const gates = computed(() => gateReportOf(props.p.gate_report))
</script>

<template>
  <article class="pcard">
    <header class="phead">
      <h2 class="ptitle">
        <span class="idtag num">提案 #{{ p.id }}</span>
        <span class="badge" :class="`badge-${kind.tone}`">{{ kind.label }}</span>
        <span class="badge" :class="`badge-${status.tone}`">{{ status.label }}</span>
      </h2>
      <p class="target mono">{{ p.target ?? '' }}<template v-if="p.target_path"> → {{ p.target_path }}</template></p>
      <p class="meta">
        {{ p.author }}<template v-if="p.author_kind === 'agent'">（agent {{ p.agent_name || '未具名' }}）</template>
        · {{ when(p.created_at) }}
        <template v-if="p.commit_sha"> · 已落库 <code>{{ p.commit_sha.slice(0, 10) }}</code></template>
      </p>
    </header>

    <p v-if="p.publish_error" class="notice notice-warn">已通过，但没落成盘：{{ p.publish_error }}</p>
    <p v-if="p.rewrite_links" class="notice">改名时一起改写指向它的链接（同一个 commit）。</p>

    <div class="field">
      <span class="lbl">理由</span>
      <p class="rationale">{{ p.rationale }}</p>
    </div>
    <div v-if="p.evidence_refs.length" class="field">
      <span class="lbl">依据</span>
      <ul class="refs">
        <li v-for="(e, i) in p.evidence_refs" :key="i"><code>{{ e.kind }}: {{ e.value }}</code></li>
      </ul>
    </div>
    <p v-if="p.review_note" class="notice review"><strong>审核意见：</strong>{{ p.review_note }}（{{ p.reviewed_by }}）</p>

    <section v-if="gates.length" class="block">
      <h3 class="lbl">闸门</h3>
      <GateReport :report="gates" />
    </section>
    <section class="block">
      <h3 class="lbl">改动</h3>
      <DiffView :diff="p.diff" />
    </section>
  </article>
</template>

<style scoped>
.pcard {
  display: grid;
  gap: 0.85rem;
}
.ptitle {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
  margin: 0;
  font-size: 1.06rem;
}
.idtag {
  color: var(--fg-dim);
  font-family: var(--mono);
}
.target {
  margin: 0.3rem 0 0;
  overflow-wrap: anywhere;
}
.meta {
  margin: 0.2rem 0 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.notice {
  margin: 0;
}
.field {
  display: grid;
  gap: 0.2rem;
}
.lbl {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.rationale {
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
.block {
  display: grid;
  gap: 0.4rem;
}
</style>
