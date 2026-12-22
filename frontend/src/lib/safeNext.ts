/**
 * 登录后要跳回的地址。
 *
 * 只接受**站内相对路径**。`//evil.example/x` 也以 `/` 开头，但它是协议相对
 * URL——放行它就是一个开放重定向。同理挡掉 `/\evil` 这种被某些浏览器
 * 当作 `//` 处理的写法。
 */
export function safeNext(raw: unknown): string {
  if (typeof raw !== 'string' || !raw) return '/'
  if (!raw.startsWith('/')) return '/'
  if (raw.startsWith('//') || raw.startsWith('/\\')) return '/'
  return raw
}
