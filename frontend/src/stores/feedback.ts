import { defineStore } from 'pinia'
import { ref } from 'vue'

import { NotFound, api } from '../api'
import type { DocContributions, OpenContribution } from '../types'

/**
 * 文档页的「反馈问题」：对话框为哪篇开着、预填什么、这篇尚未
 * 关闭的贡献。
 *
 * 放在 store 里是因为入口不在一处：「⋯」菜单在顶栏（TopBar → DocActions），划词的小按钮与对话框在
 * 文档页（DocView）。两边读同一份「这篇有几条没关的」，提交后一起更新。
 *
 * 手机上选中文字会弹系统菜单，浮钮放不下，入口走「⋯」；可点「⋯」那一下常常先把选区清掉了，所以文档页
 * 把最近一次选区记在这里，「⋯」→「反馈问题」时 10 秒内的那一段还能预填。引文在对话框里可以移除，
 * 预填错了也不要紧。
 */
export const FRESH_MS = 10_000

export interface Prefill {
  quote: string
  section: string
  truncated?: boolean
}

export const useFeedback = defineStore('feedback', () => {
  /** 对话框正为哪篇打开；null = 关着 */
  const request = ref<{ basename: string; prefill: Prefill | null } | null>(null)
  const last = ref<{ basename: string; prefill: Prefill; at: number } | null>(null)
  const docs = ref<Record<string, DocContributions>>({})

  function noteSelection(basename: string, prefill: Prefill, now = Date.now()) {
    last.value = { basename, prefill, at: now }
  }

  /** prefill 不传：用这篇 10 秒内记下的那段选区（「⋯」菜单走这条）；传 null：明确不预填。 */
  function ask(basename: string, prefill?: Prefill | null, now = Date.now()) {
    let use: Prefill | null = prefill ?? null
    const fresh = last.value
    if (prefill === undefined && fresh && fresh.basename === basename && now - fresh.at <= FRESH_MS) {
      use = fresh.prefill
    }
    request.value = { basename, prefill: use }
  }

  function close() {
    request.value = null
    last.value = null
  }

  function reset() {
    close()
    docs.value = {}
  }

  async function load(basename: string): Promise<void> {
    try {
      const out = await api.docContributions(basename)
      docs.value = { ...docs.value, [basename]: out }
    } catch (error) {
      // 写回关着（整组 404）或这篇看不到：当成没有。别的错误（网关抖了一下）留着上一份，
      // 不打扰正在读文档的人。
      if (error instanceof NotFound) docs.value = { ...docs.value, [basename]: { basename, items: [] } }
    }
  }

  function openFor(basename: string): OpenContribution[] {
    return docs.value[basename]?.items ?? []
  }

  function canWriteFor(basename: string): boolean | undefined {
    return docs.value[basename]?.can_write
  }

  return { request, docs, noteSelection, ask, close, reset, load, openFor, canWriteFor }
})
