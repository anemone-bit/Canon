<script setup lang="ts">
/**
 * 按文件分组的闸门报告：每个文件一个路径小标题 + GateList
 * 。只有一个文件、或者路径是空串（提案那种平铺的一串，由
 * lib/contributions 的 gateReportOf 包成的一组）时不画小标题。外面套不套卡片由调用方决定。
 */
import GateList from '../GateList.vue'
import type { GateFileReport } from '../../types'

defineProps<{ report: GateFileReport[] }>()
</script>

<template>
  <div class="gatereport">
    <section v-for="(f, i) in report" :key="`${i}-${f.path}`" class="gfile">
      <h4 v-if="f.path && report.length > 1" class="gpath mono">{{ f.path }}</h4>
      <GateList :gates="f.results" />
    </section>
  </div>
</template>

<style scoped>
.gatereport {
  display: grid;
  gap: 0.7rem;
}
.gpath {
  margin: 0 0 0.3rem;
  color: var(--fg-mid);
  font-size: 0.8rem;
  font-weight: 500;
  overflow-wrap: anywhere;
}
</style>
