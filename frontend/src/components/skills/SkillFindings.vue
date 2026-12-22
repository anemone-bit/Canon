<script setup lang="ts">
/**
 * 一个版本的预检结果：凭据扫描命中（标红，文件:行、规则、打码后的值）与被剥掉的文件
 * （默认展开）。两样都只给负责人与 admin；传 null（看不到）就什么都不画。命中的原文服务端已打码，这里也只按文本显示。
 */
import type { SkillFinding, SkillStripped } from '../../types'

defineProps<{ findings: SkillFinding[] | null; stripped: SkillStripped[] | null }>()
</script>

<template>
  <div class="findings">
    <section v-if="findings" aria-label="扫描命中">
      <h3>扫描命中 <span class="num count" :class="{ bad: findings.length > 0 }">{{ findings.length }}</span></h3>
      <p v-if="!findings.length" class="none">扫描没有命中。</p>
      <ul v-else class="list">
        <li v-for="(f, i) in findings" :key="i" class="finding bad">
          <span class="where mono">{{ f.path }}:{{ f.line }}</span>
          <span class="rule">{{ f.rule }}</span>
          <code class="mono masked">{{ f.masked }}</code>
        </li>
      </ul>
    </section>

    <details v-if="stripped" class="stripped" open>
      <summary>剥离的文件 <span class="num count">{{ stripped.length }}</span></summary>
      <p v-if="!stripped.length" class="none">没有剥离任何文件。</p>
      <ul v-else class="list">
        <li v-for="(s, i) in stripped" :key="i" class="strip">
          <span class="where mono">{{ s.path }}</span>
          <span class="reason">{{ s.reason }}</span>
        </li>
      </ul>
    </details>
  </div>
</template>

<style scoped>
.findings {
  display: grid;
  gap: 1rem;
}
h3,
summary {
  margin: 0 0 0.4rem;
  font-size: 0.95rem;
  font-weight: 500;
}
summary {
  cursor: pointer;
}
.count {
  margin-left: 0.3rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.count.bad {
  color: var(--bad);
}
.none {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.875rem;
}
.list {
  display: grid;
  gap: 0.3rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.list li {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.2rem 0.8rem;
  padding: 0.4rem 0.7rem;
  border-radius: var(--r);
  background: var(--bg-soft);
  font-size: 0.85rem;
}
.finding.bad {
  background: var(--bad-bg);
  color: var(--bad);
}
.where {
  overflow-wrap: anywhere;
}
.rule,
.reason {
  color: var(--fg-mid);
}
.finding.bad .rule {
  color: var(--bad);
  font-weight: 500;
}
.masked {
  overflow-wrap: anywhere;
}
</style>
