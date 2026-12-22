import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import EvidenceBadge from './EvidenceBadge.vue'

const compact = (evidence: string | null, verified = false) =>
  mount(EvidenceBadge, { props: { provenance: { evidence, verified }, compact: true } })

describe('EvidenceBadge 紧凑形态', () => {
  it('三档色点不同，档名文字也不同——不只靠颜色区分', () => {
    const cases = [
      ['源码核实——看过 AccountController', true, 'evd-ok', '源码核实'],
      ['机器提取——diff 扫描', false, 'evd-warn', '机器提取'],
      [null, false, 'evd-unknown', '未写依据'],
    ] as const
    for (const [evidence, verified, cls, label] of cases) {
      const el = compact(evidence, verified).get('.evd')
      expect(el.classes()).toContain(cls)
      expect(el.text()).toContain(label)
    }
  })

  it('提示挂在 title 上，读屏器另有一份隐藏文字（徽章必须带提示）', () => {
    const el = compact('机器提取——diff 扫描').get('.evd')
    expect(el.attributes('title')).toBe('未核实，引用前先核对')
    expect(el.get('.sr-only').text()).toBe('（未核实，引用前先核对）')
  })

  it('不传 compact 还是原来的彩色胶囊', () => {
    const wrapper = mount(EvidenceBadge, { props: { provenance: { evidence: '机器提取——diff 扫描', verified: false } } })
    expect(wrapper.find('.badge.badge-warn').exists()).toBe(true)
    expect(wrapper.find('.evd').exists()).toBe(false)
  })
})
