import { defineStore } from 'pinia'
import { ref } from 'vue'

import { api, Unauthorized } from '../api'
import type { NavDoc } from '../lib/tree'

/**
 * 侧栏的文档清单。
 *
 * 一次拿全库：800 篇约 180 KB，gzip 后约 20 KB（压不压由部署方在反代上定）。换来的是
 * 没有展开缓存、没有失效时机、过滤覆盖全库。
 */
export const useNav = defineStore('nav', () => {
  const docs = ref<NavDoc[]>([])
  const loading = ref(false)

  async function load() {
    if (docs.value.length || loading.value) return
    loading.value = true
    try {
      docs.value = (await api.nav()).docs
    } catch (error) {
      // 会话没了会由 api 层统一踢回登录页；侧栏自己空着就行，不必再喊一次。
      if (!(error instanceof Unauthorized)) throw error
    } finally {
      loading.value = false
    }
  }

  function reset() {
    docs.value = []
  }

  return { docs, loading, load, reset }
})
