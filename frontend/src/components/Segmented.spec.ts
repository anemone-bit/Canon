import { mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, describe, expect, it } from 'vitest'

import { tabId } from '../lib/tablist'
import Segmented from './Segmented.vue'

const options = [
  { value: 'backlinks', label: '反链', count: 27 },
  { value: 'outgoing', label: '出链', count: 3 },
  { value: 'siblings', label: '同侪', count: 0 },
]

let wrapper: VueWrapper | null = null

function mountAt(modelValue: string) {
  wrapper = mount(Segmented, {
    props: { options, modelValue, label: '关联' },
    attachTo: document.body,
  })
  return wrapper
}

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('Segmented', () => {
  it('只有选中项 aria-selected，也只有它在 Tab 序列里', () => {
    const tabs = mountAt('outgoing').findAll('[role="tab"]')
    expect(tabs.map((t) => t.attributes('aria-selected'))).toEqual(['false', 'true', 'false'])
    expect(tabs.map((t) => t.attributes('tabindex'))).toEqual(['-1', '0', '-1'])
  })

  it('计数跟在标签后面，0 也照写', () => {
    const tabs = mountAt('backlinks').findAll('[role="tab"]')
    expect(tabs.map((t) => t.text())).toEqual(['反链27', '出链3', '同侪0'])
  })

  it('点一项发出 update:modelValue', async () => {
    const w = mountAt('backlinks')
    await w.findAll('[role="tab"]')[2].trigger('click')
    expect(w.emitted('update:modelValue')).toEqual([['siblings']])
  })

  it('左右方向键切换，到头绕回', async () => {
    const w = mountAt('siblings')
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowRight' })
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowLeft' })
    expect(w.emitted('update:modelValue')).toEqual([['backlinks'], ['outgoing']])
  })

  it('方向键把焦点挪到新的那一项', async () => {
    const w = mountAt('backlinks')
    const tabs = w.findAll('[role="tab"]')
    ;(tabs[0].element as HTMLElement).focus()
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowRight' })
    expect(document.activeElement).toBe(tabs[1].element)
  })

  it('Home / End 到头尾（lib/tablist.ts 的 stepTab）', async () => {
    const w = mountAt('outgoing')
    await w.get('[role="tablist"]').trigger('keydown', { key: 'End' })
    await w.get('[role="tablist"]').trigger('keydown', { key: 'Home' })
    expect(w.emitted('update:modelValue')).toEqual([['siblings'], ['backlinks']])
  })

  it('传了 panel：每一页签带 id 与 aria-controls，id 就是 tabId(panel, 值)', () => {
    wrapper = mount(Segmented, {
      props: { options, modelValue: 'outgoing', label: '关联', panel: 'doc-related-list' },
      attachTo: document.body,
    })
    const tabs = wrapper.findAll('[role="tab"]')
    expect(tabs.map((t) => t.attributes('id'))).toEqual(options.map((o) => tabId('doc-related-list', o.value)))
    expect(tabs.map((t) => t.attributes('aria-controls'))).toEqual([
      'doc-related-list',
      'doc-related-list',
      'doc-related-list',
    ])
  })

  it('不传 panel 就不配对：没有 aria-controls，也不凭空造 id', () => {
    const tabs = mountAt('backlinks').findAll('[role="tab"]')
    expect(tabs.some((t) => t.attributes('aria-controls') !== undefined)).toBe(false)
    expect(tabs.some((t) => t.attributes('id') !== undefined)).toBe(false)
  })
})
