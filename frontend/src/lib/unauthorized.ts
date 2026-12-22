import { START_LOCATION } from 'vue-router'
import type { Router } from 'vue-router'

/**
 * 全局 401 处理（main.ts 挂到 api 层）：会话过期时把人踢回登录页，带上 next。
 *
 * 三种情况不能再 `replace`（Lark 登录）：
 * - 第一次导航还没完成（`currentRoute` 还是起始位置）：整页打开 `/login?error=state&next=/doc/x` 时，
 *   守卫里的会话请求先回了 401，这时去 `replace` 会把登录页的查询串（error、next）整个换掉。守卫自己会处理。
 * - 已经在登录页，或当前页是匿名页（`meta.anon`）：本来就在要去的地方。
 * 会话照样清——不管走不走跳转，本地的会话都已经作废。
 */
export function handleUnauthorized(router: Router, clear: () => void): void {
  clear()
  const current = router.currentRoute.value
  if (current === START_LOCATION) return
  if (current.name === 'login' || current.meta.anon) return
  const next = current.fullPath
  void router.replace({ name: 'login', query: next === '/' ? {} : { next } })
}
