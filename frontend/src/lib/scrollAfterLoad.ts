import type { RouteLocationNormalized, RouterScrollBehavior } from 'vue-router'

type Saved = Parameters<RouterScrollBehavior>[2]
type Position = Awaited<ReturnType<RouterScrollBehavior>>

/** 滚过去时给吸顶的顶栏让出的高度。 */
const TOP = 84
const STEP = 50
/** 内容出来之后再等这么久：还没有那一节、页面还不够高，就是真没有了。 */
const GRACE = 500
const LIMIT = 10_000
/** 会让页面滚动的键。 */
const SCROLL_KEYS = ['ArrowUp', 'ArrowDown', 'PageUp', 'PageDown', 'Home', 'End', ' ']

/** 骨架还在（AsyncBlock 带 aria-busy，个别页面只画 .skeleton）。 */
function loading(): boolean {
  return document.querySelector('#main [aria-busy="true"], #main .skeleton') !== null
}

function tallEnough(top: number): boolean {
  return document.documentElement.scrollHeight - window.innerHeight >= top
}

/**
 * 换页之后滚到哪（router 的 scrollBehavior）。
 *
 * 路由切完的那一刻页面还是骨架，正文要等接口：要去的小节还不存在，离开时的位置也因为页面太矮够不着。
 * 所以带小节、或者后退回来时，等内容出来再滚。等的时候人去了别的页面（`still` 为假）或者自己动手滚了，就不管了。
 */
export async function scrollAfterLoad(
  to: RouteLocationNormalized,
  from: RouteLocationNormalized,
  saved: Saved,
  still: () => boolean,
): Promise<Position> {
  if (!saved && !to.hash) return { top: 0 }
  if (!saved && to.path !== from.path) window.scrollTo(0, 0)

  const section = () => document.getElementById(to.hash.slice(1))
  const ready = () => (saved ? !loading() && tallEnough(saved.top) : section() !== null)

  let taken = false
  const take = () => (taken = true)
  const takeByKey = (event: KeyboardEvent) => {
    if (SCROLL_KEYS.includes(event.key)) taken = true
  }
  window.addEventListener('wheel', take, { passive: true })
  window.addEventListener('touchmove', take, { passive: true })
  window.addEventListener('keydown', takeByKey)
  try {
    let idle = 0
    for (let waited = 0; !ready() && idle < GRACE && waited < LIMIT; waited += STEP) {
      await new Promise((resolve) => setTimeout(resolve, STEP))
      if (taken || !still()) return false
      idle = loading() ? 0 : idle + STEP
    }
  } finally {
    window.removeEventListener('wheel', take)
    window.removeEventListener('touchmove', take)
    window.removeEventListener('keydown', takeByKey)
  }

  if (saved) return saved
  const el = section()
  return el ? { el, top: TOP } : false
}
