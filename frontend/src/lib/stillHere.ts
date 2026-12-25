import { onBeforeUnmount } from 'vue'

/**
 * 动作发出去、等返回的时候，人可能已经点开了下一条、去了别的页面。右栏的组件按 id 复用，返回之后不看一眼就动
 * 界面，清掉的是下一条里刚写的字。
 *
 * ```ts
 * const visit = useStillHere(() => props.id)
 * const here = visit()          // 动作开始时
 * await api.…
 * if (here()) note.value = ''   // 还停在这一条上才动
 * ```
 */
export function useStillHere(where: () => unknown): () => () => boolean {
  let gone = false
  onBeforeUnmount(() => {
    gone = true
  })
  return () => {
    const at = where()
    return () => !gone && where() === at
  }
}
