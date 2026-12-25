import type { Pinia } from 'pinia'
import { watch } from 'vue'

import { useAgent } from './agent'
import { useFeedback } from './feedback'
import { useNav } from './nav'
import { useSession } from './session'
import { useToast } from './toast'
import { useUi } from './ui'

/**
 * 这个人的会话结束了：把内存里跟着他走的东西都放下。
 *
 * 登出、会话过期（全局 401，问答流的 401 也走那一条）共用这一份。标签页没刷新，下一个人就在这同一份内存里
 * 登录——留下目录清单，他就能看到自己无权看的标题；留下会话，他接着问就把上一个人的提问存进了自己名下。
 * 新加的 store 要是存了跟人走的东西，也要在这里放下。
 *
 * 存在浏览器里的问答历史按人分开，过期时不动，同一个人登录回来还在；登出才清（agent.wipe）。
 */
export function forgetUser(pinia?: Pinia): void {
  letGo(pinia)
  useSession(pinia).clear()
}

/**
 * 会话自己换了人：在别的标签页里登出、换了个号登录，cookie 是共用的，这边下一次重取会话才知道。没经过登出，也没有
 * 401，走不到上面那条路，所以单独盯着。整页刷新：各页自己记着的（画出来的正文、接入球里签好的 token）只有这样才换得干净。
 */
export function forgetOnSwitch(pinia?: Pinia, reload = () => window.location.reload()): void {
  const session = useSession(pinia)
  watch(
    () => session.session?.user_id,
    (now, was) => {
      if (!now || !was) return
      letGo(pinia)
      reload()
    },
    { flush: 'sync' },
  )
}

function letGo(pinia?: Pinia): void {
  useAgent(pinia).forget()
  useNav(pinia).reset()
  useFeedback(pinia).reset()
  useUi(pinia).reset()
  useToast(pinia).clear()
}
