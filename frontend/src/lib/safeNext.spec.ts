import { describe, expect, it } from 'vitest'

import { safeNext } from './safeNext'

describe('登录后的回跳地址', () => {
  it('站内相对路径原样保留', () => {
    expect(safeNext('/health')).toBe('/health')
    expect(safeNext('/doc/crm-库表结构?x=1#p2')).toBe('/doc/crm-库表结构?x=1#p2')
  })

  it('协议相对 URL 是开放重定向，挡掉', () => {
    expect(safeNext('//evil.example/x')).toBe('/')
    expect(safeNext('/\\evil.example/x')).toBe('/')
  })

  it('绝对 URL 一律不认', () => {
    expect(safeNext('https://evil.example')).toBe('/')
    expect(safeNext('javascript:alert(1)')).toBe('/')
  })

  it('空的、不是字符串的，都回首页', () => {
    expect(safeNext('')).toBe('/')
    expect(safeNext(undefined)).toBe('/')
    expect(safeNext(['/a', '/b'])).toBe('/')
  })
})
