import { ref } from 'vue'

import { OFFLINE_MESSAGE } from '../api'
import { useToast } from '../stores/toast'
import { filenameFromDisposition, saveBlob } from './download'

/**
 * 导出全库 zip。
 *
 * 不用 `<a href download>`：那样点下去毫无反馈，大库要跑好几秒，人会以为没反应
 * 又点一次。这里自己取，取完再交给浏览器保存，并明说文件名与条数——**存到哪个
 * 目录是浏览器的设置，页面管不着**，所以提示里把这句话讲清楚。
 *
 * `exporting` 放在模块级：桌面的「我的」和手机的抽屉各有一颗按钮，共享同一个「正在导出」。
 */
const exporting = ref(false)

export function useExport() {
  const toast = useToast()

  async function exportZip() {
    if (exporting.value) return
    exporting.value = true
    try {
      const response = await fetch('/api/export', { credentials: 'same-origin' })
      if (!response.ok) throw new Error(`导出失败（${response.status}）`)
      const name =
        filenameFromDisposition(response.headers.get('content-disposition')) ?? 'canon.zip'
      const count = response.headers.get('x-canon-doc-count')
      saveBlob(await response.blob(), name)
      toast.push(
        `已导出${count ? ` ${count} 篇` : ''}：${name}。文件在浏览器的默认下载目录（或你设置的「每次询问保存位置」）。`,
        'ok',
      )
    } catch (error) {
      // 连不上服务器时 fetch 抛 TypeError（浏览器写英文「Failed to fetch」），换成中文。
      const text =
        error instanceof TypeError ? OFFLINE_MESSAGE : error instanceof Error ? error.message : '导出失败'
      toast.push(text, 'bad')
    } finally {
      exporting.value = false
    }
  }

  return { exporting, exportZip }
}
