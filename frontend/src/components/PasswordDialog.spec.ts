import { flushPromises, mount } from '@vue/test-utils'
import { nextTick } from 'vue'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const changeMyPassword = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, changeMyPassword } }
})

import { ApiError } from '../api'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import PasswordDialog from './PasswordDialog.vue'

// jsdom 没实现 <dialog> 的模态行为，只补两个方法（同 AskDialog / ContributeDialog 的 stub）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const GOOD = { old: 'old-pw-12345', next: 'brand-new-pw-1', again: 'brand-new-pw-1' }

function mountDialog() {
  // 焦点断言需要真的在 document 里：jsdom 里不在文档树的元素 focus() 不会动 activeElement
  const host = document.createElement('div')
  document.body.appendChild(host)
  const w = mount(PasswordDialog, { attachTo: host })
  ;(w.vm as unknown as { open: () => void }).open()
  return w
}

afterEach(() => {
  document.body.innerHTML = ''
})

beforeEach(() => {
  setActivePinia(createPinia())
  changeMyPassword.mockReset()
  useSession().session = {
    user_id: 'zhangsan-2026',
    roles: ['dev'],
    scopes: [],
    is_admin: false,
    can_write_any: false,
    counts: { review: 0, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 },
  } as never
})

const fill = async (w: VueWrapper, { old, next, again }: typeof GOOD) => {
  await w.findAll('input')[0].setValue(old)
  await w.findAll('input')[1].setValue(next)
  await w.findAll('input')[2].setValue(again)
}

describe('PasswordDialog：自助修改密码', () => {
  it('打开即模态；三框默认遮明文，一颗键统管显示', async () => {
    const w = mountDialog()
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(true)
    expect(w.findAll('input').length).toBe(3)
    expect(w.findAll('input[type="password"]').length).toBe(3)
    await w.get('.eye').trigger('click')
    expect(w.findAll('input[type="text"]').length).toBe(3)
    expect(w.get('.eye').attributes('aria-pressed')).toBe('true')
  })

  it('校验矩阵：短密码 / 两次不一样 / 和用户名一样 → 就地说明、提交禁用', async () => {
    const w = mountDialog()
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()

    await fill(w, { ...GOOD, next: 'short', again: 'short' })
    expect(w.text()).toContain('长度')
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()

    await fill(w, { ...GOOD, again: 'different-pw-99' })
    expect(w.text()).toContain('两次输入的新密码不一样')

    await fill(w, { ...GOOD, next: 'zhangsan-2026', again: 'zhangsan-2026' })
    expect(w.text()).toContain('用户名'), '新密码等于用户名要拦'
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeDefined()
  })

  it('合规才可提交；成功关框、toast 带踢掉的设备数与 token 自查提醒', async () => {
    changeMyPassword.mockResolvedValue({ ok: true, sessions_revoked: 2 })
    const w = mountDialog()
    await fill(w, GOOD)
    expect(w.get('button[type="submit"]').attributes('disabled')).toBeUndefined()
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(changeMyPassword).toHaveBeenCalledWith(GOOD.old, GOOD.next)
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(false)
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([
      ['密码已修改，其他 2 台设备已退出。如怀疑泄露，请到 token 页吊销你的 token', 'ok'],
    ])
  })

  it('成功且没有其他设备：toast 不带「设备已退出」半句', async () => {
    changeMyPassword.mockResolvedValue({ ok: true, sessions_revoked: 0 })
    const w = mountDialog()
    await fill(w, GOOD)
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(useToast().items[0]?.text).toBe('密码已修改。如怀疑泄露，请到 token 页吊销你的 token')
  })

  it('403 旧密码不对：清旧密码框、焦点进去，新密码留着不用重敲', async () => {
    changeMyPassword.mockRejectedValue(new ApiError(403, '旧密码不对', { reason: '旧密码不对' }))
    const w = mountDialog()
    await fill(w, GOOD)
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(w.text()).toContain('旧密码不对')
    expect((w.findAll('input')[0].element as HTMLInputElement).value).toBe('')
    expect((w.findAll('input')[1].element as HTMLInputElement).value).toBe(GOOD.next)
    expect(document.activeElement?.id).toBe('pw-old')
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(true) // 对话框不关，改完再关
  })

  it('429 限流与 422 规则：原话就地显示，输入不清', async () => {
    changeMyPassword.mockRejectedValue(
      new ApiError(429, '旧密码试错太多次了，10 分钟后再试', {
        reason: '旧密码试错太多次了，10 分钟后再试',
      }),
    )
    const w = mountDialog()
    await fill(w, GOOD)
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(w.text()).toContain('10 分钟后再试')
    expect((w.findAll('input')[0].element as HTMLInputElement).value).toBe(GOOD.old)
  })

  it('取消关框；再次打开是干净的', async () => {
    changeMyPassword.mockResolvedValue({ ok: true, sessions_revoked: 0 })
    const w = mountDialog()
    await fill(w, GOOD)
    const cancel = w.findAll('button').find((b) => b.text() === '取消')!
    await cancel.trigger('click')
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(false)
    ;(w.vm as unknown as { open: () => void }).open()
    await nextTick()
    expect(w.findAll('input').every((i) => (i.element as HTMLInputElement).value === '')).toBe(true)
  })
})
