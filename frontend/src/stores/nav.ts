import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

import { api, Unauthorized } from '../api'
import type { NavDoc } from '../lib/tree'
import { useSession } from './session'

/**
 * 侧栏的文档清单。
 *
 * 一次拿全库：800 篇约 180 KB，服务端压缩（web/middleware.py）之后约 20 KB。换来的是没有展开缓存、
 * 过滤覆盖全库。它过不过时看会话里索引的建立时间：变了（自己刚删完、移完、审完，或者别人改了库）就在后台
 * 重取一次。不看 commit：库不是 git 仓库时它一直是空的。
 */
export const useNav = defineStore('nav', () => {
  const session = useSession()
  const docs = ref<NavDoc[]>([])
  const loading = ref(false)
  /** 换人就加一：上一个人的请求晚到时不收。 */
  let epoch = 0
  /** 请求的序号与已经收下的那一份：先发的后到时，不拿旧清单盖掉新的。 */
  let sent = 0
  let taken = 0

  async function fetchDocs() {
    const mine = epoch
    const order = ++sent
    const next = (await api.nav()).docs
    if (mine !== epoch || order < taken) return
    taken = order
    docs.value = next
  }

  async function load() {
    if (docs.value.length || loading.value) return
    const mine = epoch
    loading.value = true
    try {
      await fetchDocs()
    } catch (error) {
      // 会话没了会由 api 层统一踢回登录页；侧栏自己空着就行，不必再喊一次。
      if (!(error instanceof Unauthorized)) throw error
    } finally {
      if (mine === epoch) loading.value = false
    }
  }

  /** 后台重取：取到了才换，等的时候旧清单照常能用；没取到就留着旧的，不值得为此报错。 */
  async function refresh(): Promise<void> {
    try {
      await fetchDocs()
    } catch {
      /* 留着上一份 */
    }
  }

  function reset() {
    epoch += 1
    docs.value = []
    loading.value = false
  }

  watch(
    () => session.session?.index.indexed_at ?? null,
    (now, was) => {
      if (now && was) void refresh()
    },
  )

  return { docs, loading, load, refresh, reset }
})
