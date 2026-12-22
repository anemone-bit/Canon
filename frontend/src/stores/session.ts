import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

import { api, Unauthorized } from '../api'
import { setLayout } from '../lib/layout'
import type { Session } from '../types'

/**
 * 当前身份与可见范围。
 *
 * 注意：这里存的东西**只用来画界面**。能不能拿到某份文档，由后端每一个端点
 * 自己判断——前端把 zones 存下来只是为了少画几个必然 404 的入口。
 */
export const useSession = defineStore('session', () => {
  const session = ref<Session | null>(null)
  const ready = ref(false)
  // 会话从哪条路来的都一样：规范跟着它走
  watch(session, (s) => setLayout(s?.layout), { flush: 'sync', deep: false })

  async function load(force = false): Promise<Session | null> {
    if (ready.value && !force) return session.value
    try {
      session.value = await api.session()
    } catch (error) {
      if (!(error instanceof Unauthorized)) throw error
      session.value = null
    } finally {
      ready.value = true
    }
    return session.value
  }

  async function login(username: string, password: string) {
    session.value = await api.login(username, password)
    ready.value = true
    return session.value
  }

  async function logout() {
    await api.logout()
    session.value = null
    ready.value = true
  }

  function clear() {
    session.value = null
    ready.value = true
  }

  /** 别处已经换到了会话（Lark 开通、改用老账号）：直接收下，不再取一遍。 */
  function adopt(payload: Session): void {
    session.value = payload
    ready.value = true
  }

  /**
   * 重取会话（进审核台 / 我的贡献、审核与撤回之后，侧栏角标要跟着变）。
   * 和 load(true) 的区别：连不上就留着上一份、不抛——角标晚一点更新，不值得让一次导航或一次审核失败。
   * 401 照常清掉会话（api 层已经去跳登录页了）。
   */
  async function refresh(): Promise<void> {
    try {
      session.value = await api.session()
      ready.value = true
    } catch (error) {
      if (error instanceof Unauthorized) session.value = null
    }
  }

  return { session, ready, load, login, logout, clear, adopt, refresh }
})
