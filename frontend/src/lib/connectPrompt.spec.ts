import { describe, expect, it } from 'vitest'

import { connectPrompt, mcpEndpoint } from './connectPrompt'

describe('MCP endpoint', () => {
  it('带尾斜杠——Starlette 的 Mount 不匹配裸 /mcp', () => {
    expect(mcpEndpoint('http://127.0.0.1:8765')).toBe('http://127.0.0.1:8765/mcp/')
  })

  it('origin 自带尾斜杠也不会拼出两条', () => {
    expect(mcpEndpoint('https://canon.example.com/')).toBe('https://canon.example.com/mcp/')
  })
})

describe('接入提示词', () => {
  const text = connectPrompt({
    origin: 'http://127.0.0.1:8765',
    token: 'tok-abc123',
    user: 'petra',
  })

  it('两种客户端各给一份，token 都填好', () => {
    expect(text).toContain('claude mcp add --transport http canon http://127.0.0.1:8765/mcp/')
    expect(text).toContain('"Authorization": "Bearer tok-abc123"')
    expect(text).toContain('--header "Authorization: Bearer tok-abc123"')
  })

  it('装完先自检，否则错了也不知道', () => {
    expect(text).toContain('get_index')
    expect(text).toContain('没接上')
  })

  it('把几条反直觉的用法约定带上', () => {
    expect(text).toContain('别用全文搜找这两类')
    expect(text).toContain('get_doc(basename, section=…)')
    expect(text).toContain('provenance')
    expect(text).toContain('不要编')
  })

  it('说清「先看目录再取正文」这一趟怎么走', () => {
    expect(text).toContain('body_omitted')
    expect(text).toContain('outline')
    expect(text).toContain('bytes')
  })

  it('署上是谁的 token，回头认得出来', () => {
    expect(text).toContain('`petra`')
  })

  it('没有用户名也拼得出通顺的句子', () => {
    const anon = connectPrompt({ origin: 'http://x', token: 't' })
    expect(anon).toContain('它绑的是我的账号')
    expect(anon).not.toContain('undefined')
  })

  it('不再提私有区——那四个工具已经不在了', () => {
    expect(text).not.toContain('私有区')
    expect(text).not.toContain('_private_file')
  })
})

describe('接入提示词', () => {
  const base = { origin: 'http://127.0.0.1:8765', token: 'tok-abc123', user: 'petra' }

  it('没给 skillInstall：没有装 skill 那一步，编号从「接入」开始', () => {
    const text = connectPrompt(base)
    expect(text).not.toContain('装配套技能')
    expect(text).not.toContain('git clone')
    expect(text).toContain('## 1. 接入')
    expect(text).toContain('## 2. 接完先自检')
  })

  it('自检先 whoami，再 get_index', () => {
    const text = connectPrompt(base)
    expect(text.indexOf('whoami')).toBeGreaterThan(-1)
    expect(text.indexOf('whoami')).toBeLessThan(text.indexOf('get_index'))
  })

  it('写库的口径：先 whoami；有写权限 write_kb、没有 submit_contribution、删除移动 propose_edit；不再说「补东西用 propose_edit」', () => {
    const text = connectPrompt(base)
    expect(text).toContain('write_kb')
    expect(text).toContain('submit_contribution')
    expect(text).toContain('propose_edit')
    expect(text).toContain('replacements')
    expect(text).not.toContain('它进的是待审队列')
  })

  it('只读 token：说清改不了库、要写库去签可写的；可写 token：说清能直接改库', () => {
    expect(connectPrompt(base)).toContain('要写库请到网页 /tokens 签一枚勾了「允许写入」的 token')
    const rw = connectPrompt({ ...base, canWrite: true })
    expect(rw).toContain('这枚 token **可写**')
    expect(rw).not.toContain('要写库请到网页')
  })
})

describe('接入提示词：配套技能', () => {
  const base = { origin: 'http://127.0.0.1:8765', token: 'tok-abc123', user: 'petra' }
  const install = '请安装 my-notes：\n\n    下载地址 http://127.0.0.1:8765/api/skills/dl/xyz\n\n装完告诉我版本。'

  it('skillInstall 非空：没有 git clone，那一节排在「接完先自检」与「关于这枚 token」之后，正文是原文', () => {
    const text = connectPrompt({ ...base, skillInstall: install })
    expect(text).toContain('装配套技能')
    expect(text).toContain(install)
    expect(text).not.toContain('git clone')
    const title = text.indexOf('装配套技能')
    expect(title).toBeGreaterThan(text.indexOf('接完先自检'))
    expect(title).toBeGreaterThan(text.indexOf('关于这枚 token'))
    expect(text).toContain('## 1. 接入')
  })

  it('skillInstall 为空：没有装 skill 的段落', () => {
    const text = connectPrompt({ ...base, skillInstall: null })
    expect(text).not.toContain('装配套技能')
    expect(text).not.toContain('git clone')
    expect(text).toContain('## 1. 接入')
  })
})
