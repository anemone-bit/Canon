import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'

import DiffView from './DiffView.vue'

const EDIT = '--- a/crm-Foo\n+++ b/crm-Foo\n@@ -1,3 +1,3 @@\n 第一行\n-状态 3 是已取消\n+状态 3 是已退款\n 第三行\n'

describe('DiffView（审核台、修改历史、我的贡献共用）', () => {
  it('一行一格：旧行号、新行号、正文；行的种类挂在 class 上', () => {
    const w = mount(DiffView, { props: { diff: EDIT } })
    const rows = w.findAll('tbody tr')
    expect(rows.map((r) => r.classes()[0])).toEqual(['hunk', 'ctx', 'del', 'add', 'ctx'])
    const del = rows[2].findAll('td')
    expect([del[0].text(), del[1].text()]).toEqual(['2', ''])
    expect(rows[3].findAll('td')[1].text()).toBe('2')
  })

  it('增删行不只靠颜色：行首有 + / - 记号，读屏另念「新增 / 删除」', () => {
    const rows = mount(DiffView, { props: { diff: EDIT } }).findAll('tbody tr')
    expect(rows[2].get('.mark').text()).toBe('-')
    expect(rows[2].get('.sr-only').text()).toBe('删除：')
    expect(rows[3].get('.mark').text()).toBe('+')
    expect(rows[3].get('.sr-only').text()).toBe('新增：')
    expect(rows[1].find('.sr-only').exists()).toBe(false)
  })

  it('文件头：路径与增删计数；改名写成「旧 → 新」，没有行就不画表', () => {
    const w = mount(DiffView, { props: { diff: EDIT } })
    expect(w.get('.dhead .path').text()).toBe('crm-Foo')
    expect(w.get('.dhead .badge-ok').text()).toBe('+1')
    expect(w.get('.dhead .badge-bad').text()).toBe('−1')
    const moved = mount(DiffView, { props: { diff: 'rename from a.md\nrename to b.md\n' } })
    expect(moved.get('.dhead .path').text()).toBe('a.md → b.md')
    expect(moved.find('table').exists()).toBe(false)
  })

  it('没有差异：一句「没有差异。」', () => {
    expect(mount(DiffView, { props: { diff: '' } }).get('.none').text()).toBe('没有差异。')
  })

  it('only：多文件的 diff 只画路径对得上的那一个（技能包的文件查看器用）', () => {
    const two = EDIT + '--- /dev/null\n+++ b/other.md\n@@ -0,0 +1 @@\n+新\n'
    const w = mount(DiffView, { props: { diff: two, only: 'other.md' } })
    expect(w.findAll('.dfile')).toHaveLength(1)
    expect(w.get('.dhead .path').text()).toBe('other.md')
    expect(mount(DiffView, { props: { diff: two } }).findAll('.dfile')).toHaveLength(2)
  })

  it('正文里像 HTML 的字按字面显示，不变成元素', () => {
    const w = mount(DiffView, { props: { diff: '--- a/x\n+++ b/x\n@@ -0,0 +1 @@\n+<b>粗</b><img src=x>\n' } })
    expect(w.find('td b').exists()).toBe(false)
    expect(w.find('td img').exists()).toBe(false)
    expect(w.get('tr.add .code').text()).toContain('<b>粗</b><img src=x>')
  })
})
