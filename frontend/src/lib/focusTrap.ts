/**
 * 浮层的焦点：导航抽屉、文档页手机弹层、接入面板共用，别在组件里各写一份。
 *
 * 导航抽屉打开后焦点留在外面，Tab 走进被遮罩盖住的正文；关上以后焦点掉到 <body>，
 * 键盘用户下一次 Tab 要从侧栏第一项重来。模态的浮层用 trapTab 困住焦点，所有浮层关上时用
 * restoreFocus 把焦点还给打开它的那颗键（那颗键没了就用后备）。
 */

const FOCUSABLE = [
  'a[href]',
  'button:not([disabled])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  'summary',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

/** 还在页面上、没被 [hidden] / [inert] 藏起来、也不是 display: none。jsdom 没有 checkVisibility，那里当看得见。 */
function isShown(el: HTMLElement): boolean {
  if (!el.isConnected || el.closest('[hidden], [inert]')) return false
  const check = (el as HTMLElement & { checkVisibility?: (options?: object) => boolean }).checkVisibility
  return typeof check === 'function' ? check.call(el, { visibilityProperty: true }) : true
}

/** root 里按文档顺序、能 Tab 到的元素。 */
export function focusables(root: HTMLElement): HTMLElement[] {
  // 自带可聚焦的（a[href]、button…）写了 tabindex=-1 也不在 Tab 序列里：分段控件没选中的页签、菜单项
  return [...root.querySelectorAll<HTMLElement>(FOCUSABLE)].filter(
    (el) => Number(el.getAttribute('tabindex') ?? 0) >= 0 && isShown(el),
  )
}

/**
 * Tab / Shift+Tab 在 root 里绕圈：焦点在最后一个上按 Tab 回到第一个，在第一个上按 Shift+Tab 到最后一个；
 * 焦点不在 root 里（点了遮罩之类）时拉回头一个 / 最后一个。拦下了返回 true；中间的交给浏览器。
 */
export function trapTab(event: KeyboardEvent, root: HTMLElement): boolean {
  if (event.key !== 'Tab') return false
  const items = focusables(root)
  if (!items.length) {
    event.preventDefault()
    return true
  }
  const first = items[0]
  const last = items[items.length - 1]
  const active = document.activeElement
  const inside = active instanceof HTMLElement && root.contains(active)
  if (event.shiftKey && (!inside || active === first)) {
    event.preventDefault()
    last.focus()
    return true
  }
  if (!event.shiftKey && (!inside || active === last)) {
    event.preventDefault()
    first.focus()
    return true
  }
  return false
}

/**
 * 把焦点给第一个还在页面上、看得见的候选（打开浮层的那颗键；它没了就用后备），返回它；一个都没有给 null。
 * `<body>` 不算：iOS 上点按不会聚焦按钮，这时记下的「打开它的键」常常就是 body，后备的汉堡键得轮得到。
 */
export function restoreFocus(candidates: Array<HTMLElement | null | undefined>): HTMLElement | null {
  for (const el of candidates) {
    if (el && el !== document.body && isShown(el)) {
      el.focus()
      return el
    }
  }
  return null
}
