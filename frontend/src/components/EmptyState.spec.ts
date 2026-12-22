import { mount } from '@vue/test-utils'
import { Inbox } from 'lucide-vue-next'
import { describe, expect, it } from 'vitest'
import { h } from 'vue'

import EmptyState from './EmptyState.vue'

describe('EmptyState', () => {
  it('标题、说明、插槽里的按钮都画出来；默认是灰色那一档', () => {
    const w = mount(EmptyState, {
      props: { icon: Inbox, title: '还没有提案。', text: '有人提交时会排在这里。' },
      slots: { default: () => h('button', '提交补充') },
    })
    expect(w.get('.title').text()).toBe('还没有提案。')
    expect(w.get('.text').text()).toBe('有人提交时会排在这里。')
    expect(w.get('.actions button').text()).toBe('提交补充')
    expect(w.classes()).toContain('tone-plain')
  })

  it('tone 只换瓦片的颜色档：ok 是好消息、accent 是等着你来', () => {
    expect(mount(EmptyState, { props: { icon: Inbox, title: '没有断链', tone: 'ok' } }).classes()).toContain(
      'tone-ok',
    )
    expect(
      mount(EmptyState, { props: { icon: Inbox, title: '还没有提案。', tone: 'accent' } }).classes(),
    ).toContain('tone-accent')
  })

  it('没给说明、没给按钮就不画那两行', () => {
    const w = mount(EmptyState, { props: { icon: Inbox, title: '还没有文件。' } })
    expect(w.find('.text').exists()).toBe(false)
    expect(w.find('.actions').exists()).toBe(false)
  })
})
