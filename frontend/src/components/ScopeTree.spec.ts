import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { defineComponent, h, ref } from 'vue'

import type { Rule } from '../lib/scopes'
import type { ScopeDir } from '../types'
import ScopeTree from './ScopeTree.vue'

const DIRS: ScopeDir[] = [
  { dir: '.', docs: 4, tier: 'L0' },
  { dir: 'llm', docs: 70, tier: 'L1' },
  { dir: 'llm/services', docs: 5, tier: 'L1' },
  { dir: 'sensitive', docs: 1, tier: 'L3' },
]

const names = (w: VueWrapper) => w.findAll('label.row .name').map((n) => n.text())
const row = (w: VueWrapper, name: string) =>
  w.findAll('label.row').find((l) => l.get('.name').text() === name)!
const box = (w: VueWrapper, name: string) => row(w, name).get('input').element as HTMLInputElement

describe('ScopeTree：角色的可见目录树', () => {
  it('默认只列顶层：子目录收着，折叠键是 lucide 箭头、读屏读「展开 llm」（A-4）', () => {
    const w = mount(ScopeTree, { props: { dirs: DIRS, rules: [] } })
    expect(names(w)).toEqual(['根级规则文档', 'llm', 'sensitive'])
    const fold = row(w, 'llm').get('button.twist')
    expect(fold.attributes('aria-expanded')).toBe('false')
    expect(fold.attributes('aria-label')).toBe('展开 llm')
    expect(fold.find('svg').exists()).toBe(true)
    expect(fold.text()).toBe('')
    // 复选框自己有名字：读屏不再把折叠键、角标、篇数一起念成它的名字（A-4）
    expect(row(w, 'llm').get('input').attributes('aria-label')).toBe('llm')
    expect(row(w, '根级规则文档').get('input').attributes('aria-label')).toBe('根级规则文档')
    // 根级那一行也按看不看得见换样式（A-14）：rules 为空时它看不见
    expect(row(w, '根级规则文档').classes()).not.toContain('on')
  })

  it('点折叠键展开子目录、再点收起；点它不会顺带把这一行的勾点掉', async () => {
    const w = mount(ScopeTree, { props: { dirs: DIRS, rules: [] } })
    const fold = row(w, 'llm').get('button.twist')
    await fold.trigger('click')
    expect(names(w)).toEqual(['根级规则文档', 'llm', 'services', 'sensitive'])
    expect(fold.attributes('aria-label')).toBe('收起 llm')
    expect(fold.attributes('aria-expanded')).toBe('true')
    await fold.trigger('click')
    expect(names(w)).not.toContain('services')
    expect(w.emitted('update:rules')).toBeUndefined()
  })

  it('勾掉放行目录下的一个子目录：在那一层记一条「扣掉」', async () => {
    const w = mount(ScopeTree, { props: { dirs: DIRS, rules: [{ prefix: 'llm', allow: true }] } })
    await row(w, 'llm').get('button.twist').trigger('click')
    expect(box(w, 'services').checked).toBe(true)
    await row(w, 'services').get('input').trigger('change')
    expect(w.emitted('update:rules')![0][0]).toEqual([
      { prefix: 'llm', allow: true },
      { prefix: 'llm/services', allow: false },
    ])
  })

  it('下层有例外的父目录，收着也是「部分」态——不然默认只列顶层就把例外藏起来了（Review Focus）', () => {
    const w = mount(ScopeTree, {
      props: {
        dirs: DIRS,
        rules: [
          { prefix: 'llm', allow: true },
          { prefix: 'llm/services', allow: false },
        ],
      },
    })
    expect(box(w, 'llm').indeterminate).toBe(true)
    expect(box(w, 'sensitive').indeterminate).toBe(false)
  })

  it('点了「部分」态的父目录、点完它仍是「部分」时，复选框照样显示「部分」（浏览器点击会先清掉 indeterminate）', async () => {
    const dirs: ScopeDir[] = [
      { dir: 'llm', docs: 10, tier: 'L1' },
      { dir: 'llm/a', docs: 5, tier: 'L1' },
      { dir: 'llm/a/b', docs: 3, tier: 'L1' },
    ]
    // 外面套一层替父组件拿着 rules：点击后的新规则要真的传回树里
    const Host = defineComponent({
      setup() {
        const rules = ref<Rule[]>([
          { prefix: 'llm', allow: true },
          { prefix: 'llm/a', allow: false },
          { prefix: 'llm/a/b', allow: true },
        ])
        return () =>
          h(ScopeTree, {
            dirs,
            rules: rules.value,
            'onUpdate:rules': (next: Rule[]) => {
              rules.value = next
            },
          })
      },
    })
    const w = mount(Host, { attachTo: document.body })
    const llm = box(w, 'llm')
    expect(llm.indeterminate).toBe(true)
    llm.click()
    await flushPromises()
    // 规则变成 [llm/a−, llm/a/b+]：llm 本身看不见，下面的 llm/a/b 看得见——仍是「部分」
    expect(llm.checked).toBe(false)
    expect(llm.indeterminate).toBe(true)
    w.unmount()
  })

  it('读者层角标是 .tiertag：浅灰小标签，敏感那一层标红（A-13）', () => {
    const w = mount(ScopeTree, { props: { dirs: DIRS, rules: [] } })
    expect(row(w, '根级规则文档').get('.tiertag').text()).toBe('L0')
    expect(row(w, 'llm').get('.tiertag').attributes('data-tier')).toBe('L1')
    expect(row(w, 'sensitive').get('.tiertag').attributes('data-tier')).toBe('L3')
  })

  it('全库放行：勾都亮着、不上锁；勾掉一个目录就在 * 下面记一条扣掉，提示照旧', async () => {
    const w = mount(ScopeTree, {
      props: { dirs: DIRS, rules: [{ prefix: '*', allow: true }], unrestricted: true },
    })
    const boxes = w.findAll('input[type="checkbox"]').map((b) => b.element as HTMLInputElement)
    expect(boxes).toHaveLength(3)
    expect(boxes.every((b) => b.checked && !b.disabled && !b.indeterminate)).toBe(true)
    expect(w.text()).toContain('要改成按目录给，先把下面任意一个目录勾掉')
    await row(w, 'llm').get('input').trigger('change')
    expect(w.emitted('update:rules')![0][0]).toEqual([
      { prefix: '*', allow: true },
      { prefix: 'llm', allow: false },
    ])
  })

  it('可写范围那棵树（kind=write）：根级那一行不画「人人该能读」的说明', () => {
    const write = mount(ScopeTree, { props: { dirs: DIRS, rules: [], kind: 'write' } })
    expect(row(write, '根级规则文档').find('.note').exists()).toBe(false)
    const read = mount(ScopeTree, { props: { dirs: DIRS, rules: [] } })
    expect(row(read, '根级规则文档').find('.note').exists()).toBe(true)
  })

  it('受保护目录：复选框不可点、显示为不可写、标「受保护」，hover 说清楚', () => {
    const w = mount(ScopeTree, {
      props: { dirs: DIRS, rules: [{ prefix: '*', allow: true }], kind: 'write', locked: ['sensitive'] },
    })
    const box = row(w, 'sensitive').get('input').element as HTMLInputElement
    expect(box.disabled).toBe(true)
    expect(box.checked).toBe(false)
    expect(row(w, 'sensitive').text()).toContain('受保护')
    expect(row(w, 'sensitive').attributes('title')).toContain('受保护目录')
    expect((row(w, 'llm').get('input').element as HTMLInputElement).disabled).toBe(false)
  })
})
