<script setup lang="ts">
import { MessageCircle, Search } from 'lucide-vue-next'
import { ref } from 'vue'
import { useRouter } from 'vue-router'

import { useAgent } from '../../stores/agent'

/**
 * 首页正中的搜索框 + 下面一行常用标签。
 *
 * 回车是检索；右边的「问答」把同一句话拿去问：打开问答抽屉，框里有字就直接发出去
 * （问答没配好时只打开抽屉，由它说明原因）。
 */
defineProps<{ tags: string[] }>()

const router = useRouter()
const agent = useAgent()
const text = ref('')

/** `#` 开头按标签过滤，其余按全文检索。空串什么都不做。 */
function submit() {
  const v = text.value.trim()
  if (!v) return
  if (v.startsWith('#')) {
    router.push({ name: 'search', query: { tag: v.slice(1) } })
  } else {
    router.push({ name: 'search', query: { q: v } })
  }
}

function ask() {
  const v = text.value.trim()
  if (!agent.accepts(v)) return
  agent.drawerOpen = true
  if (!v || !agent.ready || agent.streaming) return
  agent.start()
  text.value = ''
  void agent.send(v)
}
</script>

<template>
  <section class="search">
    <form class="bigsearch" role="search" @submit.prevent="submit">
      <button type="submit" class="ghost icon go" aria-label="搜索" title="搜索">
        <Search :size="19" :stroke-width="1.8" aria-hidden="true" />
      </button>
      <input v-model="text" type="search" placeholder="搜标题、内容、服务，# 开头搜标签" aria-label="全局搜索" />
      <button type="button" class="soft ask" @click="ask">
        <MessageCircle :size="16" :stroke-width="1.8" aria-hidden="true" />问答
      </button>
    </form>
    <nav v-if="tags.length" class="tagrow" aria-label="常用标签">
      <RouterLink v-for="t in tags" :key="t" :to="{ name: 'search', query: { tag: t } }">{{ t }}</RouterLink>
    </nav>
  </section>
</template>

<style scoped>
.search {
  max-width: 620px;
  margin: 0 auto;
}
.bigsearch {
  display: flex;
  align-items: center;
  gap: 0.35rem;
  height: 56px;
  padding: 0 8px 0 12px;
  border: 1px solid var(--line);
  border-radius: var(--pill);
  background: var(--surface);
  box-shadow: var(--shadow-lift);
  transition: border-color 0.13s ease, box-shadow 0.13s ease;
}
/* 聚焦光环画在整个框上：输入框自己没有边。 */
.bigsearch:focus-within {
  border-color: var(--pop);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--pop) 20%, transparent);
}
.go {
  border-radius: 50%;
  color: var(--fg-dim);
}
.go:hover:not(:disabled) {
  background: none;
  color: var(--accent);
}
.bigsearch input,
.bigsearch input:hover,
.bigsearch input:focus {
  flex: 1;
  min-width: 0;
  height: 100%;
  padding: 0;
  border: 0;
  background: none;
  box-shadow: none;
  font-size: 1rem;
}
.ask {
  flex: none;
  height: 40px;
  padding: 0 1.1rem;
  border-radius: var(--pill);
}

.tagrow {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 0.1rem 1.15rem;
  margin-top: 0.9rem;
}
.tagrow a {
  color: var(--fg-dim);
  font-size: 0.9rem;
  line-height: 1.9;
}
.tagrow a:hover {
  color: var(--accent);
  text-decoration: none;
}

@media (max-width: 900px) {
  .bigsearch {
    height: 52px;
    padding: 0 6px 0 4px;
  }
  .tagrow a {
    line-height: 32px;
  }
}
</style>
