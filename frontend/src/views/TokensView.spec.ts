import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const myTokens = vi.hoisted(() => vi.fn())
const issueMyToken = vi.hoisted(() => vi.fn())
const revokeMyToken = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, myTokens, issueMyToken, revokeMyToken } }
})

import { ApiError } from '../api'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { TokensPayload } from '../types'
import TokensView from './TokensView.vue'

function tokens(n: number, max = 5): TokensPayload {
  return {
    tokens: Array.from({ length: n }, (_, i) => ({
      hash: `h${i}`,
      short: `abcdef12345${i}`,
      name: i ? `机器${i}` : '',
      created_at: '2026-09-01T10:00:00',
      last_used: null,
      can_write: false,
    })),
    max,
    remaining: max - n,
  }
}

beforeEach(() => {
  setActivePinia(createPinia())
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [
      { prefix: '*', allow: true },
      { prefix: 'sensitive', allow: false },
    ],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
  }
  for (const fn of [myTokens, issueMyToken, revokeMyToken]) fn.mockReset()
  revokeMyToken.mockResolvedValue(undefined)
})

async function mountView() {
  const w = mount(TokensView)
  await flushPromises()
  return w
}

describe('MCP token', () => {
  it('签发卡上的额度条：在用 / 上限', async () => {
    myTokens.mockResolvedValue(tokens(2))
    const w = await mountView()
    const bar = w.get('[role="progressbar"]')
    expect(bar.attributes('aria-valuenow')).toBe('2')
    expect(bar.attributes('aria-valuemax')).toBe('5')
    expect(w.get('.qfill').attributes('style')).toContain('width: 40%')
    expect(w.get('.quota').text()).toContain('2 / 5')
  })

  it('签发：明文只出现在那一块里；签完清空备注、重拉列表', async () => {
    myTokens.mockResolvedValueOnce(tokens(0)).mockResolvedValue(tokens(1))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    const input = w.get('input[aria-label="备注"]')
    await input.setValue('claude-code')
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(issueMyToken).toHaveBeenCalledWith('claude-code', false)
    expect(w.get('.secret code').text()).toBe('canon_live_secret')
    expect((input.element as HTMLInputElement).value).toBe('')
    expect(myTokens).toHaveBeenCalledTimes(2)
  })

  it('满额：输入框与签发键都灰掉，说清楚为什么', async () => {
    myTokens.mockResolvedValue(tokens(5))
    const w = await mountView()
    expect(w.get('input[aria-label="备注"]').attributes('disabled')).toBeDefined()
    expect(w.findAll('button').find((b) => b.text() === '签发')!.attributes('disabled')).toBeDefined()
    expect(w.get('.notice-warn').text()).toContain('已经有 5 枚在用了')
  })

  it('一枚都没有：空状态（标题 + 说明），不是表格里的一行字', async () => {
    myTokens.mockResolvedValue(tokens(0))
    const w = await mountView()
    expect(w.find('table').exists()).toBe(false)
    expect(w.get('.emptystate .title').text()).toBe('还没有 token。')
    expect(w.get('.emptystate .text').text()).toBe('签一枚就能把知识库接进 MCP 客户端。')
  })

  it('吊销：调接口、提示、重拉；吊销说明在底部的 info callout 里', async () => {
    myTokens.mockResolvedValueOnce(tokens(1)).mockResolvedValue(tokens(0))
    const w = await mountView()
    await w.findAll('button').find((b) => b.text() === '吊销')!.trigger('click')
    await flushPromises()
    expect(revokeMyToken).toHaveBeenCalledWith('h0')
    expect(useToast().items.map((t) => t.text)).toEqual(['已吊销「abcdef123450」，用它的客户端会立刻掉线'])
    expect(myTokens).toHaveBeenCalledTimes(2)
    expect(w.get('.notice.has-icon').text()).toContain('当前身份 henry，可见范围 2 条规则')
  })

  it('签发之后重拉列表的那一下：不回骨架，签发卡、列表与明文块都还在', async () => {
    let finish: (v: TokensPayload) => void = () => {}
    myTokens
      .mockResolvedValueOnce(tokens(0))
      .mockImplementationOnce(() => new Promise<TokensPayload>((ok) => (finish = ok)))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    // 重拉还挂着：页面不闪成骨架
    expect(w.find('.loading').exists()).toBe(false)
    expect(w.find('.formcard').exists()).toBe(true)
    expect(w.get('.secret code').text()).toBe('canon_live_secret')
    finish(tokens(1))
    await flushPromises()
    expect(w.findAll('tbody tr')).toHaveLength(1)
    expect(w.get('.secret code').text()).toBe('canon_live_secret')
  })

  it('签发之后重拉失败：明文块还在（用户还没抄走），列表让位给出错状态', async () => {
    myTokens.mockResolvedValueOnce(tokens(0)).mockRejectedValueOnce(new Error('网络断了'))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(w.get('.secret code').text()).toBe('canon_live_secret')
    expect(w.find('tbody').exists()).toBe(false)
    expect(w.text()).toContain('网络断了')
  })
})

describe('备注框里的回车', () => {
  it('输入法用回车上屏候选词时不签发；普通回车照签', async () => {
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    const input = w.get('input[aria-label="备注"]')
    await input.setValue('办公室')
    await input.trigger('keydown', { key: 'Enter', isComposing: true })
    // Safari 用回车上屏的那一下 isComposing 已是 false、keyCode 是 229
    await input.trigger('keydown', { key: 'Enter', keyCode: 229 })
    await flushPromises()
    expect(issueMyToken).not.toHaveBeenCalled()
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    expect(issueMyToken).toHaveBeenCalledWith('办公室', false)
  })

  it('按住回车的自动重复不再签第二枚：签完后的重复键会盖掉那份只出现一次的明文', async () => {
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    const input = w.get('input[aria-label="备注"]')
    await input.setValue('办公室')
    await input.trigger('keydown', { key: 'Enter' })
    await flushPromises()
    await input.setValue('又一个')
    await input.trigger('keydown', { key: 'Enter', repeat: true })
    await flushPromises()
    expect(issueMyToken).toHaveBeenCalledTimes(1)
  })
})

describe('可写 token', () => {
  it('有写权限（这里是 admin）：签发卡里有「允许写入」，默认不勾；勾了就签可写的，明文那块标「可写」，签完复位', async () => {
    myTokens.mockResolvedValueOnce(tokens(0)).mockResolvedValue(tokens(1))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    const box = w.get('label.writechip input[type="checkbox"]')
    expect((box.element as HTMLInputElement).checked).toBe(false)
    expect(w.get('.writehint').text()).toContain('write_kb')
    await box.setValue(true)
    expect(w.get('label.writechip').classes()).toContain('on')
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(issueMyToken).toHaveBeenCalledWith('', true)
    expect(w.get('.secret .badge-warn').text()).toBe('可写')
    expect((w.get('label.writechip input').element as HTMLInputElement).checked).toBe(false)
  })

  it('没有写权限：没有「允许写入」，签的一律只读', async () => {
    useSession().session = { ...useSession().session!, is_admin: false, can_write_any: false } as never
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    expect(w.find('label.writechip').exists()).toBe(false)
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(issueMyToken).toHaveBeenCalledWith('', false)
  })

  it('列表多一列「权限」：可写 / 只读', async () => {
    const list = tokens(2)
    list.tokens[0].can_write = true
    myTokens.mockResolvedValue(list)
    const w = await mountView()
    expect(w.findAll('thead th').map((t) => t.text())).toEqual(['备注', '权限', '指纹', '签发', '最后使用', ''])
    expect(w.findAll('tbody tr').map((r) => r.get('.badge').text())).toEqual(['可写', '只读'])
    expect(w.findAll('tbody tr')[0].get('.badge').classes()).toContain('badge-warn')
  })

  it('后端不让签可写的（403，detail 是字符串 NO_WRITE_GRANT）：原话进出错条，备注留着', async () => {
    const said = '你没有任何目录的写权限（或正在用只读 token），不能签可写 token'
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockRejectedValue(new ApiError(403, said, said))
    const w = await mountView()
    await w.get('input[aria-label="备注"]').setValue('写库用')
    await w.get('label.writechip input').setValue(true)
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    expect(w.get('.notice-bad').text()).toBe(said)
    expect((w.get('input[aria-label="备注"]').element as HTMLInputElement).value).toBe('写库用')
  })
})

describe('复制', () => {
  it('http 站点上没有剪贴板接口：token 和 MCP 配置都照样能复制', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    const copied: string[] = []
    document.execCommand = vi.fn(() => {
      copied.push((document.querySelector('body > textarea') as HTMLTextAreaElement).value)
      return true
    })
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    for (const b of w.findAll('.secret .row button')) await b.trigger('click')
    await flushPromises()
    expect(copied[0]).toBe('canon_live_secret')
    expect(copied[1]).toContain('Bearer canon_live_secret')
    expect(useToast().items.map((t) => t.tone)).toEqual(['ok', 'ok'])
  })

  it('真的复制不了：说清楚让人手动选，不假装成功', async () => {
    Object.defineProperty(navigator, 'clipboard', { value: undefined, configurable: true })
    document.execCommand = vi.fn(() => false)
    myTokens.mockResolvedValue(tokens(0))
    issueMyToken.mockResolvedValue({ ...tokens(1), secret: 'canon_live_secret' })
    const w = await mountView()
    await w.findAll('button').find((b) => b.text() === '签发')!.trigger('click')
    await flushPromises()
    await w.get('.secret .row button').trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['浏览器不让复制，手动选中吧', 'warn']])
  })
})
