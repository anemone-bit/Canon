import { describe, expect, it } from 'vitest'

import { LARK_MESSAGES, larkStartHref, withParam } from './larkLogin'

describe('Lark 登录失败代码的固定文案', () => {
  it('六个代码，一字不差', () => {
    expect(LARK_MESSAGES).toEqual({
      state: '登录超时了，请再点一次',
      denied: '你取消了 Lark 授权',
      lark: '暂时连不上 Lark，稍后再试或改用密码登录',
      no_access: '这个 Lark 账号不能登录知识库，请联系管理员',
      taken: '这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑',
      already: '你已经绑定过这个 Lark 账号了',
    })
  })
})

describe('withParam（与后端 lark_login.with_param 同一套规矩）', () => {
  it('没有查询串：用 ?', () => {
    expect(withParam('/doc/account', 'lark', 'welcome')).toBe('/doc/account?lark=welcome')
  })

  it('已有 ?：用 &', () => {
    expect(withParam('/search?q=a', 'lark', 'welcome')).toBe('/search?q=a&lark=welcome')
  })

  it('以 ? 或 & 结尾：直接接上，不再加分隔符', () => {
    expect(withParam('/search?', 'lark', 'bind')).toBe('/search?lark=bind')
    expect(withParam('/search?q=a&', 'lark', 'bind')).toBe('/search?q=a&lark=bind')
  })

  it('# 片段留在最后', () => {
    expect(withParam('/doc/x#top', 'lark', 'welcome')).toBe('/doc/x?lark=welcome#top')
    expect(withParam('/doc/x?a=1#top', 'lark', 'welcome')).toBe('/doc/x?a=1&lark=welcome#top')
  })

  it('键和值按网址规矩编码（连 Python quote 会编的 !\'()* 也编）', () => {
    expect(withParam('/', 'a b', "x&y=z!'()*")).toBe('/?a%20b=x%26y%3Dz%21%27%28%29%2A')
  })
})

describe('「用 Lark 登录」的链接', () => {
  it('带上 next，整体编码', () => {
    expect(larkStartHref('/doc/account')).toBe('/api/auth/lark/start?next=%2Fdoc%2Faccount')
    expect(larkStartHref('/search?q=a&b=1#top')).toBe('/api/auth/lark/start?next=%2Fsearch%3Fq%3Da%26b%3D1%23top')
  })

  it('next 不是站内路径：回首页', () => {
    expect(larkStartHref('//evil.example/x')).toBe('/api/auth/lark/start?next=%2F')
    expect(larkStartHref('https://evil.example')).toBe('/api/auth/lark/start?next=%2F')
    expect(larkStartHref('')).toBe('/api/auth/lark/start?next=%2F')
  })
})
