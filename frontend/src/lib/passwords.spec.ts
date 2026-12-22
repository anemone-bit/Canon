import { describe, expect, it } from 'vitest'

import { PASSWORD_MAX, PASSWORD_MIN, passwordProblem } from './passwords'

const OPTS = { oldPassword: 'old-pw-12345', username: 'zhangsan' }

describe('新密码口径（与后端 identity/users.password_problem 镜像）', () => {
  it('长度边界：9 不行、10 行、256 行、257 不行', () => {
    expect(passwordProblem('a'.repeat(PASSWORD_MIN - 1), OPTS)).toContain('长度')
    expect(passwordProblem('a'.repeat(PASSWORD_MIN), OPTS)).toBe('')
    expect(passwordProblem('a'.repeat(PASSWORD_MAX), OPTS)).toBe('')
    expect(passwordProblem('a'.repeat(PASSWORD_MAX + 1), OPTS)).toContain('长度')
  })

  it('不能和用户名一样（按长度 → 用户名 → 旧密码的顺序报第一条）', () => {
    expect(passwordProblem('zhangsan-2026', { ...OPTS, username: 'zhangsan-2026' })).toBe(
      '新密码不能和用户名一样',
    )
  })

  it('不能和旧密码一样', () => {
    expect(passwordProblem('same-pw-12345', { ...OPTS, oldPassword: 'same-pw-12345' })).toBe(
      '新密码不能和旧密码一样',
    )
  })

  it('空输入不算错（必填由表单管）；正常组合通过', () => {
    expect(passwordProblem('', OPTS)).toBe('')
    expect(passwordProblem('brand-new-pw-1', OPTS)).toBe('')
  })
})
