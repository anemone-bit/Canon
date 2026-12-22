import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const saveBlob = vi.hoisted(() => vi.fn())

vi.mock('./download', async () => {
  const actual = await vi.importActual<typeof import('./download')>('./download')
  return { ...actual, saveBlob }
})

import { useToast } from '../stores/toast'
import { useExport } from './useExport'

function zipReply(): Response {
  return new Response('PK', {
    status: 200,
    headers: {
      'content-disposition': "attachment; filename*=UTF-8''canon-2026-09-24.zip",
      'x-canon-doc-count': '821',
    },
  })
}

beforeEach(() => {
  setActivePinia(createPinia())
  saveBlob.mockReset()
  vi.unstubAllGlobals()
})

describe('导出全库 zip', () => {
  it('成功：交给浏览器保存，并把文件名、篇数、去哪儿找说清楚', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(zipReply()))
    await useExport().exportZip()

    expect(saveBlob).toHaveBeenCalledWith(expect.anything(), 'canon-2026-09-24.zip')
    const [toast] = useToast().items
    expect(toast.tone).toBe('ok')
    expect(toast.text).toContain('821 篇')
    expect(toast.text).toContain('canon-2026-09-24.zip')
    // 顶部居中的提示不该常驻：会盖住关系图工具条与问答页的新会话键；下载条已经显示了文件。
    expect(toast.sticky).toBe(false)
  })

  it('连不上服务器（fetch 抛 TypeError）：提示那句中文，不是浏览器的英文「Failed to fetch」', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await useExport().exportZip()

    expect(saveBlob).not.toHaveBeenCalled()
    expect(useToast().items[0]).toMatchObject({ tone: 'bad', text: '连不上服务器，检查网络后重试。' })
  })

  it('服务端报错：给错误提示，不保存', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('', { status: 500 })))
    await useExport().exportZip()

    expect(saveBlob).not.toHaveBeenCalled()
    expect(useToast().items[0]).toMatchObject({ tone: 'bad', text: '导出失败（500）' })
  })

  it('一个入口正在导出时，另一个入口再点不会再发请求', async () => {
    let release: (r: Response) => void = () => {}
    const fetcher = vi.fn(() => new Promise<Response>((resolve) => (release = resolve)))
    vi.stubGlobal('fetch', fetcher)

    const sidebar = useExport()
    const home = useExport()
    const first = sidebar.exportZip()
    await home.exportZip()

    expect(fetcher).toHaveBeenCalledTimes(1)
    expect(home.exporting.value).toBe(true)

    release(zipReply())
    await first
    expect(sidebar.exporting.value).toBe(false)
    expect(home.exporting.value).toBe(false)
  })
})
