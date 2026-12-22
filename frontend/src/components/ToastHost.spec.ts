import { mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it } from 'vitest'
import { nextTick } from 'vue'

import { useToast } from '../stores/toast'
import ToastHost from './ToastHost.vue'

beforeEach(() => {
  setActivePinia(createPinia())
})

describe('ToastHost', () => {
  it('每条左边一个语义色图标，档位写在类名上；文字不再整句染红', async () => {
    const w = mount(ToastHost)
    const toast = useToast()
    toast.push('已复制到剪贴板', 'ok', true)
    toast.push('浏览器不让复制，手动选中吧', 'warn', true)
    toast.push('操作失败', 'bad', true)
    await nextTick()
    const items = w.findAll('.toast')
    expect(items.map((i) => i.classes().find((c) => c.startsWith('tone-')))).toEqual([
      'tone-ok',
      'tone-warn',
      'tone-bad',
    ])
    expect(items.every((i) => i.find('svg.ticon').exists())).toBe(true)
    expect(items[2].get('.text').text()).toBe('操作失败')
  })

  it('关闭键是全站 32×32 的 x 图标按钮，不再是「✕」字符；读屏读「关闭」，点了这条就没了', async () => {
    const w = mount(ToastHost)
    useToast().push('已吊销', 'ok', true)
    await nextTick()
    const close = w.get('.toast button')
    expect(close.attributes('aria-label')).toBe('关闭')
    expect(close.classes()).toEqual(expect.arrayContaining(['ghost', 'icon']))
    expect(close.text()).toBe('')
    expect(close.find('svg').exists()).toBe(true)
    await close.trigger('click')
    expect(w.findAll('.toast')).toHaveLength(0)
  })

  it('成功与提醒走 polite 的 status，报错另走 alert、读屏马上念', async () => {
    const w = mount(ToastHost)
    const toast = useToast()
    toast.push('已吊销', 'ok', true)
    toast.push('额度快用完了', 'warn', true)
    toast.push('签发失败', 'bad', true)
    await nextTick()
    const status = w.get('.host [role="status"]')
    expect(status.attributes('aria-live')).toBe('polite')
    expect(status.findAll('.toast .text').map((t) => t.text())).toEqual(['已吊销', '额度快用完了'])
    const alert = w.get('.host [role="alert"]')
    // role=alert 自带 assertive；aria-atomic=false：来了第二条报错只念新的，不把还挂着的第一条再念一遍
    expect(alert.attributes('aria-live')).toBeUndefined()
    expect(alert.attributes('aria-atomic')).toBe('false')
    expect(status.attributes('aria-atomic')).toBe('false')
    expect(alert.findAll('.toast .text').map((t) => t.text())).toEqual(['签发失败'])
  })
})
