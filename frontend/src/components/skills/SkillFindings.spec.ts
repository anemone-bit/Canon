import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import SkillFindings from './SkillFindings.vue'

const finding = { path: 'scripts/run.py', line: 12, rule: 'api-key', masked: 'sk-****9f' }
const stripped = { path: '.env', reason: '凭据文件' }

describe('SkillFindings：扫描命中与剥离清单', () => {
  it('扫描命中标红：文件:行、规则、打码值', () => {
    const w = mount(SkillFindings, { props: { findings: [finding], stripped: [] } })
    const row = w.get('.finding')
    expect(row.classes()).toContain('bad')
    expect(row.text()).toContain('scripts/run.py:12')
    expect(row.text()).toContain('api-key')
    expect(row.text()).toContain('sk-****9f')
  })

  it('剥离清单默认展开：路径与原因', () => {
    const w = mount(SkillFindings, { props: { findings: [], stripped: [stripped] } })
    const box = w.get('details.stripped')
    expect(box.attributes('open')).toBeDefined()
    expect(box.text()).toContain('.env')
    expect(box.text()).toContain('凭据文件')
  })

  it('没有命中：说一句「没有命中」；没有剥离：说「没有剥离」', () => {
    const w = mount(SkillFindings, { props: { findings: [], stripped: [] } })
    expect(w.text()).toContain('扫描没有命中')
    expect(w.text()).toContain('没有剥离任何文件')
    expect(w.find('.finding').exists()).toBe(false)
  })

  it('null（没有权限看）什么都不画', () => {
    const w = mount(SkillFindings, { props: { findings: null, stripped: null } })
    expect(w.text()).toBe('')
  })

  it('字面显示，不变成元素', () => {
    const w = mount(SkillFindings, {
      props: { findings: [{ ...finding, masked: '<b>x</b>' }], stripped: [{ path: '<i>p</i>', reason: '<u>r</u>' }] },
    })
    expect(w.find('b').exists() || w.find('i').exists() || w.find('u').exists()).toBe(false)
    expect(w.text()).toContain('<b>x</b>')
  })
})
