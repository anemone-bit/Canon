<script setup lang="ts">
/**
 * 我的贡献 · 我发起的一份提案：只读的提案卡。
 * 审核、重推都在审核台（ProposalReview）。两个事件只是声明：父页面统一给右栏子页面挂 seen / changed，
 * 不声明的话它们会被当成原生事件落到根元素上。
 */
import AsyncBlock from '../AsyncBlock.vue'
import ProposalCard from './ProposalCard.vue'
import { api } from '../../api'
import { useAsync } from '../../lib/useAsync'
import type { Proposal } from '../../types'

const props = defineProps<{ id: number }>()
defineEmits<{ seen: [key: string]; changed: [] }>()

const { data, loading, error, reload } = useAsync<Proposal>(() => api.proposal(props.id), {
  watch: () => props.id,
})
</script>

<template>
  <div class="propdetail">
    <AsyncBlock :loading="loading && !data" :error="error" :rows="6" width="none" @retry="reload">
      <ProposalCard v-if="data" :p="data" />
    </AsyncBlock>
  </div>
</template>
