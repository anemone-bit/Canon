import { ref, shallowRef, watch } from 'vue'
import type { Ref, WatchSource } from 'vue'

/**
 * 「拉一份数据」这件事在每个视图里都长一样，收在这里。
 *
 * 刻意用 shallowRef 存 data：知识库的 payload 里嵌着几百条记录，
 * 深响应式代理它们纯属浪费。
 */
export function useAsync<T>(
  fetcher: () => Promise<T>,
  options: { watch?: WatchSource | WatchSource[]; immediate?: boolean } = {},
): {
  data: Ref<T | null>
  loading: Ref<boolean>
  error: Ref<unknown>
  reload: () => Promise<void>
} {
  const data = shallowRef<T | null>(null)
  const loading = ref(false)
  const error = ref<unknown>(null)
  let token = 0

  async function reload() {
    const mine = ++token
    loading.value = true
    error.value = null
    try {
      const result = await fetcher()
      // 竞态：慢的那个请求回来时别覆盖新的结果。
      if (mine === token) data.value = result
    } catch (err) {
      if (mine === token) {
        error.value = err
        data.value = null
      }
    } finally {
      if (mine === token) loading.value = false
    }
  }

  if (options.watch) {
    watch(options.watch as WatchSource, () => void reload(), { immediate: options.immediate ?? true })
  } else if (options.immediate ?? true) {
    void reload()
  }

  return { data, loading, error, reload }
}
