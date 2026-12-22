import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import SourceEditor from './SourceEditor.vue'

const mountWith = (modelValue: string) =>
  mount(SourceEditor, { props: { modelValue, label: '全文（含 frontmatter）', required: true } })

describe('SourceEditor：textarea 叠着色镜像', () => {
  it('行号与行一一对应，结尾的空行也有行号', () => {
    const w = mountWith('---\ntitle: a\n---\n正文\n')
    expect(w.findAll('.no').map((n) => n.text())).toEqual(['1', '2', '3', '4', '5'])
  })

  it('frontmatter 那几行整行打底；键名、wikilink 各有颜色', () => {
    const w = mountWith("---\nsources: '[[crm]]'\n---\n见 [[account]]")
    const rows = w.findAll('.ln')
    expect(rows.map((r) => r.classes().includes('fm'))).toEqual([true, true, true, false])
    expect(rows[1].get('.key').text()).toBe('sources')
    expect(w.findAll('.link').map((l) => l.text())).toEqual(['[[crm]]', '[[account]]'])
  })

  it('像 HTML 的正文按字面显示，不会变成元素', () => {
    const w = mountWith('<script>alert(1)</script><b>粗</b>')
    expect(w.find('.mirror script').exists()).toBe(false)
    expect(w.find('.mirror b').exists()).toBe(false)
    expect(w.get('.mirror').text()).toContain('<script>alert(1)</script><b>粗</b>')
  })

  it('输入往外发 update:modelValue；textarea 带读屏名与 required', async () => {
    const w = mountWith('a')
    const area = w.get('textarea')
    expect(area.attributes('aria-label')).toBe('全文（含 frontmatter）')
    expect(area.attributes('required')).toBeDefined()
    expect((area.element as HTMLTextAreaElement).value).toBe('a')
    await area.setValue('ab')
    expect(w.emitted('update:modelValue')).toEqual([['ab']])
  })

  it('标题栏写着这是什么', () => {
    expect(mountWith('').get('.edhead').text()).toBe('全文（含 frontmatter）')
  })

  it('零宽空格只垫在空行里：有字的行（含行尾空格）一字不多，软换行不会多折出一行', () => {
    const w = mountWith('a\n\nb ')
    expect(w.findAll('.ln .code').map((c) => c.element.textContent)).toEqual(['a', '\u200b', 'b '])
  })

  it('没声明成 prop 的属性：class 留在根上，disabled / id / aria-describedby 落到 textarea 上（宿主锁住编辑器、挂说明用）', () => {
    const w = mount(SourceEditor, {
      props: { modelValue: 'a', label: '全文' },
      attrs: { class: 'host-cls', disabled: true, id: 'ed', 'aria-describedby': 'ed-help' },
    })
    expect(w.classes()).toEqual(expect.arrayContaining(['editor', 'host-cls']))
    expect(w.attributes('id')).toBeUndefined()
    const area = w.get('textarea')
    expect(area.attributes('id')).toBe('ed')
    expect(area.attributes('aria-describedby')).toBe('ed-help')
    expect(area.attributes('disabled')).toBeDefined()
    expect(area.attributes('class')).toBeUndefined()
  })
})
