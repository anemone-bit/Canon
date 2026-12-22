import { describe, expect, it } from 'vitest'

import { dirOf, placeOf, relPath } from './docPath'

describe('路径展示', () => {
  it('dirOf 去掉文件名，根级给空串', () => {
    expect(dirOf('llm/services/account.md')).toBe('llm/services')
    expect(dirOf('README.md')).toBe('')
  })

  it('relPath 相对当前目录', () => {
    expect(relPath('llm/services/account.md', 'llm')).toBe('services/account.md')
  })

  it('relPath 在根级原样返回', () => {
    expect(relPath('llm/services/account.md', '.')).toBe('llm/services/account.md')
    expect(relPath('llm/services/account.md', '')).toBe('llm/services/account.md')
  })

  it('relPath 只在目录边界上截：llmx 不是 llm 的子目录', () => {
    expect(relPath('llmx/a.md', 'llm')).toBe('llmx/a.md')
  })

  it('检索结果的位置：顶层目录给瓦片，一级级写出来', () => {
    expect(placeOf('llm/services/account.md')).toEqual({ tile: 'llm', label: 'llm / services' })
  })

  it('根级文档写「知识库」，瓦片是 `.`', () => {
    expect(placeOf('README.md')).toEqual({ tile: '.', label: '知识库' })
  })
})
