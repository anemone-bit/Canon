import { RouterLinkStub, mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import type { TriageView } from '../../types'
import TriageCard from './TriageCard.vue'

function triage(over: Partial<TriageView> = {}): TriageView {
  return {
    status: 'done',
    route: 'text',
    summary: '状态 3 的含义写错了',
    located: { basename: 'crm-Foo', section: '订单 > 状态', excerpt: '状态 3 是已取消' },
    reasoning: '[[crm-变更历史#2026-08]] 里写的是已退款',
    reasoning_hidden: false,
    duplicate_of: null,
    suggested_location: null,
    confidence: 'high',
    error: null,
    gate_report: [],
    warnings: [],
    model: 'deepseek-chat',
    ...over,
  }
}

const mountCard = (t: TriageView | null, triageStatus: TriageView['status']) =>
  mount(TriageCard, { props: { t, triageStatus }, global: { stubs: { RouterLink: RouterLinkStub } } })

describe('预处理卡', () => {
  it('做完了：分诊徽章、把握、模型、一句话复述、定位到的原文、理由', () => {
    const w = mountCard(triage(), 'done')
    expect(w.get('.badge').text()).toBe('纯文字')
    expect(w.get('.tagchip').text()).toBe('把握高')
    expect(w.get('.model').text()).toBe('deepseek-chat')
    expect(w.get('.summary').text()).toBe('状态 3 的含义写错了')
    expect(w.get('.located figcaption').text()).toBe('定位到 crm-Foo · 订单 > 状态')
    expect(w.get('.located blockquote').text()).toBe('状态 3 是已取消')
    expect(w.get('.reasoning').text()).toBe('[[crm-变更历史#2026-08]] 里写的是已退款')
    // 理由、复述是模型写的，引文是原文里摘的，都可能带 HTML：按字面显示、不变成元素（防将来有人改成 v-html）
    const raw = mountCard(
      triage({
        reasoning: '<img src=x onerror=alert(1)>看这里',
        summary: '<b>粗</b>',
        located: { basename: 'crm-Foo', section: null, excerpt: '<script>x()</script>' },
      }),
      'done',
    )
    expect(raw.find('.reasoning img').exists()).toBe(false)
    expect(raw.get('.reasoning').text()).toBe('<img src=x onerror=alert(1)>看这里')
    expect(raw.find('.summary b').exists()).toBe(false)
    expect(raw.find('.located script').exists()).toBe(false)
    expect(raw.get('.located blockquote').text()).toBe('<script>x()</script>')
  })

  it('定位到的片段逐字找不到（后端给空串）：照样写定位到哪篇哪节，不画空引用块，说一句', () => {
    const w = mountCard(triage({ located: { basename: 'crm-Foo', section: '订单 > 状态', excerpt: '' } }), 'done')
    expect(w.get('.located figcaption').text()).toBe('定位到 crm-Foo · 订单 > 状态')
    expect(w.find('.located blockquote').exists()).toBe(false)
    expect(w.get('.located .noexcerpt').text()).toBe('预处理摘的片段在这篇里逐字找不到，不展示。')
  })

  it('理由引用了我看不到的文档：只说一句已隐藏，分诊结论照常', () => {
    const w = mountCard(triage({ reasoning: null, reasoning_hidden: true }), 'done')
    expect(w.find('.reasoning').exists()).toBe(false)
    expect(w.get('.notice').text()).toBe('理由引用了你看不到的文档，已隐藏；分诊结论与草稿照常显示。')
    expect(w.get('.badge').text()).toBe('纯文字')
  })

  it('重复：链到那一条；建议驳回是红的', () => {
    const w = mountCard(triage({ route: 'duplicate', duplicate_of: 51 }), 'done')
    expect(w.getComponent(RouterLinkStub).props('to')).toBe('/review/c/51')
    expect(mountCard(triage({ route: 'reject_suggested' }), 'done').get('.badge').classes()).toContain('badge-bad')
  })

  it('没跑、在跑、跑挂了：各有一句，说清下一步能做什么', () => {
    expect(mountCard(null, 'skipped').get('.hint').text()).toBe('没开预处理，这条没跑：可以直接转入待修复，或者自己动手改。')
    expect(mountCard(null, 'queued').get('.badge').text()).toBe('预处理中')
    expect(mountCard(triage({ status: 'failed', route: null, error: '模型超时' }), 'failed').get('.notice-bad').text()).toBe(
      '预处理失败：模型超时。可以重新预处理，也可以直接转入待修复或自己动手改。',
    )
  })
})
