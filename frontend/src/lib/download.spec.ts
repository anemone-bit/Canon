import { describe, expect, it } from 'vitest'

import { filenameFromDisposition } from './download'

describe('从 Content-Disposition 取文件名', () => {
  it('普通 filename', () => {
    expect(filenameFromDisposition('attachment; filename="canon-2026-08-28.zip"')).toBe(
      'canon-2026-08-28.zip',
    )
  })

  it('没有引号也认', () => {
    expect(filenameFromDisposition('attachment; filename=canon.zip')).toBe('canon.zip')
  })

  it('filename* 优先，且解码中文', () => {
    const header = "attachment; filename=\"fallback.zip\"; filename*=UTF-8''%E7%9F%A5%E8%AF%86%E5%BA%93.zip"
    expect(filenameFromDisposition(header)).toBe('知识库.zip')
  })

  it('坏的百分号编码不抛，原样给回', () => {
    expect(filenameFromDisposition("attachment; filename*=UTF-8''%E4%B8")).toBe('%E4%B8')
  })

  it('没有头就是 null，由调用方兜底名字', () => {
    expect(filenameFromDisposition(null)).toBeNull()
    expect(filenameFromDisposition('attachment')).toBeNull()
  })
})
