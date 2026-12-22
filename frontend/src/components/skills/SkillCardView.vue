<script setup lang="ts">
/**
 * 技能的安装卡：同事装之前该知道的——要不要 canon、依赖什么、装完做哪几步、
 * 怎么自检、哪些要自己动手、建议一起装谁。卡片是上传者填的，这里一律按文本显示，不用 v-html。
 */
import type { SkillCard } from '../../types'

defineProps<{ card: SkillCard }>()
</script>

<template>
  <dl class="cardview">
    <template v-if="card.changes">
      <dt>这一版改了什么</dt>
      <dd class="prewrap">{{ card.changes }}</dd>
    </template>

    <dt>需要 canon</dt>
    <dd>{{ card.needs_canon ? '需要 canon（没接入的先接入，再装它）' : '不需要 canon' }}</dd>

    <dt>依赖</dt>
    <dd v-if="card.requires.length">
      <ul class="plain">
        <li v-for="(r, i) in card.requires" :key="i">{{ r }}</li>
      </ul>
    </dd>
    <dd v-else class="none">无</dd>

    <dt>装后步骤</dt>
    <dd v-if="card.setup" class="prewrap" data-testid="card-setup">{{ card.setup }}</dd>
    <dd v-else class="none">无</dd>

    <dt>自检</dt>
    <dd v-if="card.check"><code class="mono">{{ card.check }}</code></dd>
    <dd v-else class="none">无</dd>

    <dt>要你自己做的</dt>
    <dd v-if="card.user_todo.length">
      <ul class="plain">
        <li v-for="(t, i) in card.user_todo" :key="i">{{ t }}</li>
      </ul>
    </dd>
    <dd v-else class="none">无</dd>

    <dt>建议同时装</dt>
    <dd v-if="card.recommends.length" class="recs">
      <RouterLink v-for="r in card.recommends" :key="r" class="tagchip" :to="`/skills/${encodeURIComponent(r)}`">{{ r }}</RouterLink>
    </dd>
    <dd v-else class="none">无</dd>
  </dl>
</template>

<style scoped>
.cardview {
  display: grid;
  grid-template-columns: 9rem minmax(0, 1fr);
  gap: 0.7rem 1.2rem;
  margin: 0;
  padding: 1rem 1.2rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
dt {
  color: var(--fg-dim);
  font-size: 0.85rem;
  font-weight: 500;
}
dd {
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
.prewrap {
  white-space: pre-wrap;
}
.none {
  color: var(--fg-dim);
}
.plain {
  margin: 0;
  padding-left: 1.1rem;
}
.recs {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
}
@media (max-width: 700px) {
  .cardview {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.2rem;
  }
  dd {
    margin-bottom: 0.6rem;
  }
}
</style>
