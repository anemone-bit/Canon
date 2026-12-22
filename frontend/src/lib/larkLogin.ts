import { safeNext } from './safeNext'

/**
 * Lark 登录失败代码的固定文案（一字不差）。
 *
 * 代码来自地址栏（`/login?error=<代码>`，已登录的人是 `?lark=<代码>`），所以取值时要挡掉
 * `constructor`、`__proto__` 这种原型上的名字（只认自己的键）——见 `larkMessage`。
 */
export const LARK_MESSAGES: Record<string, string> = {
  state: '登录超时了，请再点一次',
  denied: '你取消了 Lark 授权',
  lark: '暂时连不上 Lark，稍后再试或改用密码登录',
  no_access: '这个 Lark 账号不能登录知识库，请联系管理员',
  taken: '这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑',
  already: '你已经绑定过这个 Lark 账号了',
}

/** 地址栏里的代码 → 文案；不认识的（含非字符串、原型上的名字）返回 null，一律不显示。 */
export function larkMessage(code: unknown): string | null {
  if (typeof code !== 'string') return null
  return Object.prototype.hasOwnProperty.call(LARK_MESSAGES, code) ? LARK_MESSAGES[code] : null
}

/** 登录时顺手绑定的结果（`POST /api/session` 的一次性字段 `lark_bind`）。 */
export const LARK_BIND_BOUND = '已绑定 Lark 登录'
export const LARK_BIND_CONFLICT = '这个账号已经绑定了另一个 Lark 账号；要换绑请找管理员解绑'

/** 与 Python 的 `quote(s, safe='')` 对齐：encodeURIComponent 不编的 `!'()*` 这里也编。 */
function quote(text: string): string {
  return encodeURIComponent(text).replace(/[!'()*]/g, (ch) => '%' + ch.charCodeAt(0).toString(16).toUpperCase())
}

/**
 * 往站内路径上加一个查询参数；与后端 `lark_login.with_param` 同一套规矩：
 * 已有 `?` 用 `&`，以 `?` / `&` 结尾就直接接，`#` 片段留在最后，键和值按网址规矩编码。
 */
export function withParam(path: string, key: string, value: string): string {
  const hashAt = path.indexOf('#')
  const base = hashAt < 0 ? path : path.slice(0, hashAt)
  const fragment = hashAt < 0 ? '' : path.slice(hashAt)
  const joiner = /[?&]$/.test(base) ? '' : base.includes('?') ? '&' : '?'
  return `${base}${joiner}${quote(key)}=${quote(value)}${fragment}`
}

/** 「用 Lark 登录」的链接：整页跳转（不是 fetch），带上校验过的 next。后端起点还会再校验一次。 */
export function larkStartHref(next: string): string {
  return '/api/auth/lark/start?next=' + encodeURIComponent(safeNext(next))
}
