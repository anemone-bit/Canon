/**
 * 让浏览器保存一份 blob。
 *
 * **落到哪个目录是浏览器决定的**（默认下载目录，或者「每次询问保存位置」那个
 * 设置），页面无权指定——所以这里只把文件名和条数交代清楚，剩下的靠提示告诉人
 * 去哪儿找。
 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.rel = 'noopener'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // 立刻 revoke 在部分浏览器上会掐断还没开始的下载，推迟一拍。
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

/**
 * 从 Content-Disposition 里取文件名。
 *
 * 优先 `filename*=UTF-8''...`（RFC 5987，能带中文），退回普通 `filename=`。
 */
export function filenameFromDisposition(header: string | null): string | null {
  if (!header) return null
  const extended = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(header)
  if (extended?.[1]) {
    try {
      return decodeURIComponent(extended[1].trim())
    } catch {
      return extended[1].trim()
    }
  }
  const plain = /filename\s*=\s*"?([^";]+)"?/i.exec(header)
  return plain?.[1]?.trim() || null
}
