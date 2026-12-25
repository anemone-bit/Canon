import { defineStore } from 'pinia'
import { ref } from 'vue'

export type Tone = 'ok' | 'warn' | 'bad'

export interface Toast {
  id: number
  text: string
  tone: Tone
  /** 需要人看清楚的（比如「文件存到哪儿了」）不自动消失。 */
  sticky: boolean
}

let seq = 0

export const useToast = defineStore('toast', () => {
  const items = ref<Toast[]>([])

  function push(text: string, tone: Tone = 'ok', sticky = false) {
    const id = ++seq
    items.value = [...items.value, { id, text, tone, sticky }]
    if (!sticky) setTimeout(() => dismiss(id), 5000)
    return id
  }

  function dismiss(id: number) {
    items.value = items.value.filter((t) => t.id !== id)
  }

  function clear() {
    items.value = []
  }

  return { items, push, dismiss, clear }
})
