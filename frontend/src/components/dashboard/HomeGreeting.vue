<script setup lang="ts">
import { computed } from 'vue'

import { greeting, summaryLine } from '../../lib/home'
import { indexAge } from '../../lib/indexAge'
import { useSession } from '../../stores/session'

/** 首页顶上的问候：按时段问好，下面一句概况。 */
const props = defineProps<{ docs: number; services: number; ageMinutes: number | null }>()

const session = useSession()

/** 按挂载那一刻的本地时钟算一次；停在首页跨了时段也不跟着变，刷新就对了。 */
const hello = greeting(new Date())
const who = computed(() => session.session?.user_id)
const line = computed(() => summaryLine(props.docs, props.services, indexAge(props.ageMinutes)))
</script>

<template>
  <section class="hello">
    <h1>{{ hello }}<template v-if="who">，{{ who }}</template></h1>
    <p class="line">{{ line }}</p>
  </section>
</template>

<style scoped>
.hello {
  text-align: center;
}
h1 {
  margin: 0;
  font-size: 30px;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
.line {
  margin: 0.35rem 0 0;
  color: var(--fg-mid);
}

@media (max-width: 900px) {
  h1 {
    font-size: 25px;
  }
  .line {
    font-size: 0.9rem;
  }
}
</style>
