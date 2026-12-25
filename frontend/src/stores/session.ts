import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

import { api, Unauthorized } from '../api'
import { setLayout } from '../lib/layout'
import type { Session } from '../types'

/** 会话放多久算旧：换页时超过这么久就在后台重取，角标、索引版本跟得上别人的改动。 */
const OLD_MS = 60_000

/**
 * 当前身份与可见范围。
 *
 * 注意：这里存的东西**只用来画界面**。能不能拿到某份文档，由后端每一个端点
 * 自己判断——前端把 zones 存下来只是为了少画几个必然 404 的入口。
 */
export const useSession = defineStore('session', () => {
  const session = ref<Session | null>(null)
  const ready = ref(false)
  /** 正在登出：人先走到登录页，会话随后才断。守卫平时不让登录着的人进登录页，这一趟放行。 */
  const leaving = ref(false)
  /** 上一次去取会话的时刻；0 = 还没取过。 */
  let askedAt = 0
  /** 登录、登出、过期各加一：之前发出去的重取回来时已经换了人，不收。 */
  let turn = 0
  // 会话从哪条路来的都一样：规范跟着它走
  watch(session, (s) => setLayout(s?.layout), { flush: 'sync', deep: false })

  async function load(force = false): Promise<Session | null> {
    if (ready.value && !force) return session.value
    askedAt = Date.now()
    try {
      session.value = await api.session()
    } catch (error) {
      // 连不上不等于没登录：抛出去，ready 留着 false，下一次还会再取
      if (!(error instanceof Unauthorized)) throw error
      session.value = null
    }
    ready.value = true
    return session.value
  }

  async function login(username: string, password: string) {
    adopt(await api.login(username, password))
    return session.value
  }

  async function logout() {
    await api.logout()
    clear()
  }

  function clear() {
    turn += 1
    session.value = null
    ready.value = true
  }

  /** 别处已经换到了会话（Lark 开通、改用老账号）：直接收下，不再取一遍。 */
  function adopt(payload: Session): void {
    turn += 1
    askedAt = Date.now()
    session.value = payload
    ready.value = true
  }

  /**
   * 重取会话（进审核台 / 我的贡献、审核与撤回之后，侧栏角标要跟着变）。
   * 和 load(true) 的区别：连不上就留着上一份、不抛——角标晚一点更新，不值得让一次导航或一次审核失败。
   * 401 照常清掉会话（api 层已经去跳登录页了）。
   */
  async function refresh(): Promise<void> {
    askedAt = Date.now()
    const mine = turn
    try {
      const fresh = await api.session()
      if (mine !== turn) return
      session.value = fresh
      ready.value = true
    } catch (error) {
      if (error instanceof Unauthorized && mine === turn) session.value = null
    }
  }

  /** 换页时叫一次：标签页开久了会话是旧的，在后台重取，不挡导航。 */
  function refreshIfOld(): void {
    if (session.value && askedAt && Date.now() - askedAt > OLD_MS) void refresh()
  }

  return { session, ready, leaving, load, login, logout, clear, adopt, refresh, refreshIfOld }
})
