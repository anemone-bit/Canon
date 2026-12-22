/**
 * 复制到剪贴板。
 *
 * 不能只用 `navigator.clipboard`：它要求安全上下文（https 或 localhost），
 * 而自己部署的站点常常只有 `http://`——
 * 那里 `navigator.clipboard` 直接是 undefined。所以留着 execCommand 那条老路
 * 兜底，它已废弃但在 http 下仍然能用，而且这正是它唯一还有价值的场景。
 */

export async function copyText(text: string): Promise<boolean> {
  if (!text) return false
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
      return true
    }
  } catch {
    // 权限被拒、或者页面不在前台——落到下面那条路再试一次
  }
  return legacyCopy(text)
}

function legacyCopy(text: string): boolean {
  if (typeof document === 'undefined') return false
  const area = document.createElement('textarea')
  area.value = text
  // 不能用 display:none / visibility:hidden——那样选不中，execCommand 会失败。
  // 挪到视口外是唯一既看不见又选得中的做法。
  area.style.position = 'fixed'
  area.style.top = '-1000px'
  area.style.opacity = '0'
  area.setAttribute('readonly', '')
  document.body.appendChild(area)
  try {
    area.select()
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    area.remove()
  }
}
