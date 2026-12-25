import type { Router } from 'vue-router'

/**
 * 升级之后，没刷新的旧标签页。
 *
 * 视图都是带内容 hash 的懒加载分块，升级会把旧产物换掉：旧标签页点一个还没进过的页面，分块是 404，
 * 导航就停在原地、什么都不说。这里整页加载要去的那个地址，新的 index.html 会带上新的分块名。
 *
 * 只管导航这一路：图、对话框这些页面里的懒加载失败不刷新，免得冲掉手上没存的东西。
 */
const KEY = 'canon.reloaded'

/** 动态 import 失败时 Chrome / Firefox、Safari 的说法，最后一种是 Vite 说分块的样式没加载到。 */
const CHUNK_ERROR = /dynamically imported module|module script failed|preload CSS/i

const STUCK = '这一页没加载出来。检查网络后刷新重试。'

/** 记下「为这个地址刷过了」。已经刷过、或者记不住（sessionStorage 不给用），都返回 false——不能来回刷。 */
function firstTime(path: string): boolean {
  try {
    if (sessionStorage.getItem(KEY) === path) return false
    sessionStorage.setItem(KEY, path)
    return true
  } catch {
    return false
  }
}

export function reloadOnStaleChunk(
  router: Router,
  tell: (text: string) => void,
  go: (url: string) => void = (url) => window.location.assign(url),
): void {
  router.onError((error, to) => {
    if (!(error instanceof Error) || !CHUNK_ERROR.test(error.message)) {
      // 挂了 onError，路由自己就不再往控制台写了
      console.error(error)
      return
    }
    // 断网时整页加载只会换来浏览器的错误页，手上这一页也没了
    if (navigator.onLine !== false && firstTime(to.fullPath)) go(to.fullPath)
    else tell(STUCK)
  })
  router.afterEach((_to, _from, failure) => {
    if (failure) return
    try {
      sessionStorage.removeItem(KEY)
    } catch {
      /* 本来就没记住 */
    }
  })
}
