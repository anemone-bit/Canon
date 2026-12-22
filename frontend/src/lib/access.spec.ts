import { describe, expect, it } from 'vitest'

import { canReview, countsOf, isWriter, writebackBlocked, writebackOn } from './access'

const ON = { enabled: true, ready: true, reason: null }

describe('会话里的写回判断', () => {
  it('没有 writeback 这一段（旧后端、测试替身）一律当成关着；没有会话也一样', () => {
    expect(writebackOn({ is_admin: true })).toBe(false)
    expect(writebackOn(null)).toBe(false)
    expect(canReview({ is_admin: true })).toBe(false)
  })

  it('写权限 = admin 或 can_write_any；审核权 = 写权限且写回开着', () => {
    expect(isWriter({ is_admin: true })).toBe(true)
    expect(isWriter({ is_admin: false, can_write_any: true })).toBe(true)
    expect(isWriter({ is_admin: false })).toBe(false)
    expect(isWriter(null)).toBe(false)
    expect(canReview({ is_admin: false, can_write_any: true, writeback: ON })).toBe(true)
    expect(canReview({ is_admin: false, can_write_any: false, writeback: ON })).toBe(false)
    expect(canReview({ is_admin: false, can_write_any: true, writeback: { ...ON, enabled: false } })).toBe(false)
  })

  it('开着但没就绪：给出原因；后端没给原因也有一句话；关着或就绪时是 null', () => {
    const blocked = { enabled: true, ready: false, reason: '工作树不干净，维护请改 /srv/canon-edit' }
    expect(writebackBlocked({ is_admin: false, writeback: blocked })).toBe('工作树不干净，维护请改 /srv/canon-edit')
    expect(writebackBlocked({ is_admin: false, writeback: { ...blocked, reason: null } })).toBe('写回未就绪')
    expect(writebackBlocked({ is_admin: false, writeback: ON })).toBeNull()
    expect(writebackBlocked({ is_admin: false, writeback: { ...blocked, enabled: false } })).toBeNull()
    expect(writebackBlocked(null)).toBeNull()
  })

  it('计数缺了就是 0', () => {
    expect(countsOf(null)).toEqual({ review: 0, todo: 0, mine_unseen: 0 })
    expect(countsOf({ is_admin: false, counts: { review: 3, todo: 5, todo_claimed_by_me: 0, mine_unseen: 1 } })).toEqual({
      review: 3,
      todo: 5,
      mine_unseen: 1,
    })
  })
})
