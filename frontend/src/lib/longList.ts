import { ref } from 'vue'

/** 一次画多少行。 */
const CHUNK = 100

/**
 * 长清单先画一截，要看再加（按钮是 components/health/MoreRows.vue）。
 * 千篇的库里「可能过时」有七八百行，一口气全画是近万个节点。
 */
export function useLongList<T>(all: () => readonly T[]) {
  const limit = ref(CHUNK)
  return {
    get rows(): readonly T[] {
      return all().slice(0, limit.value)
    },
    /** 还没画出来的有几条 */
    get rest(): number {
      return Math.max(0, all().length - limit.value)
    },
    more() {
      limit.value += CHUNK
    },
  }
}
