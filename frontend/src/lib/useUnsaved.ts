import { computed, onScopeDispose, watch } from 'vue'
import type { Ref } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate } from 'vue-router'
import type { RouteLocationNormalized } from 'vue-router'

import { type Draft, dropDraft, dropDrafts, findDraft, saveDraft } from './draft'
import type AskDialog from '../components/AskDialog.vue'
import { useSession } from '../stores/session'

/** 编辑器此刻的样子。 */
export interface Editing extends Omit<Draft, 'saved_at'> {
  /** 正文和载入时的不一样 */
  changed: boolean
}

interface Options {
  /** 现在在改的这一份；没载入完、还没决定要不要恢复时是 null */
  current: () => Editing | null
  /** 正在提交 */
  busy: () => boolean
  /** 组件原地换地址时，算不算离开了这一份 */
  leaves: (to: RouteLocationNormalized, from: RouteLocationNormalized) => boolean
  dialog: Ref<InstanceType<typeof AskDialog> | null>
}

/** 停笔这么久就留一次底。 */
const PAUSE_MS = 400

/**
 * 编辑器没保存的字不丢：停笔就留底（lib/draft.ts），站内走开先问一句，关标签页由浏览器问。
 * 编辑页与审核台的编辑器共用。
 *
 * 两种走开不问，底稿照留：正在提交（人已经点了保存），会话没了（登录过期，正被送去登录页——问了也留不下）。
 * 登出会清掉底稿，正在提交也问，说的是找不回来。
 */
export function useUnsaved(options: Options) {
  const session = useSession()
  // 记下打开编辑器的人：登录过期之后会话是空的，那时才最需要知道这是谁写的
  const user = session.session?.user_id ?? ''
  const { current, dialog } = options

  let timer: ReturnType<typeof setTimeout> | undefined
  /** 这个编辑器给哪一份留过底。 */
  let stored = ''

  const dirty = computed(() => {
    const now = current()
    return now !== null && (now.changed || now.previous !== null)
  })

  /** 留底。返回回来时还找不找得到。 */
  function keep(): boolean {
    clearTimeout(timer)
    const now = current()
    if (!now) return true
    const { changed, ...draft } = now
    // 留过的底被别处清掉了：人登出了。不再写回去。
    if (stored === draft.what && !findDraft(user, draft.what)) return true
    if (changed) {
      const ok = user !== '' && saveDraft(user, draft)
      if (ok) stored = draft.what
      return ok
    }
    // 旧版本上改的那一份还在它自己的键下，这里没有新的要存
    if (draft.previous !== null) return findDraft(user, draft.what) !== null
    // 改了又改回去
    dropDraft(user, draft.what, draft.base)
    if (stored === draft.what) stored = ''
    return true
  }

  /** 保存成功了，或者人说不要了。 */
  function drop(what: string): void {
    dropDrafts(user, what)
    if (stored === what) stored = ''
  }

  async function mayLeave(): Promise<boolean> {
    // 登出也先留底：没登出成，字还在
    const kept = keep() && !session.leaving
    if (!dirty.value || (kept && (options.busy() || !session.session))) return true
    // 写权限被收走，表单连着对话框都收起了：没处可问，拦着人就哪儿也去不了
    if (!dialog.value) return true
    const answer = await dialog.value.ask({
      title: '改动还没保存',
      message: kept
        ? '在这个标签页里再回到这里，还能接着改；关掉标签页或登出就没了。'
        : '离开就找不回来了。',
      confirmLabel: '离开',
      cancelLabel: '留下',
      danger: !kept,
    })
    return answer === true
  }

  onBeforeRouteLeave(mayLeave)
  onBeforeRouteUpdate((to, from) => (options.leaves(to, from) ? mayLeave() : true))

  function onUnload(event: BeforeUnloadEvent) {
    keep()
    event.preventDefault()
    // 旧一点的浏览器只认这个
    event.returnValue = true
  }

  watch(current, () => {
    clearTimeout(timer)
    timer = setTimeout(keep, PAUSE_MS)
  })
  // 只在真有改动时挂：挂着它，浏览器就不能把这一页整个留住（前进后退会慢）
  watch(dirty, (on) => {
    if (on) window.addEventListener('beforeunload', onUnload)
    else window.removeEventListener('beforeunload', onUnload)
  })
  onScopeDispose(() => {
    clearTimeout(timer)
    window.removeEventListener('beforeunload', onUnload)
  })

  return { find: (what: string) => (user ? findDraft(user, what) : null), drop }
}
