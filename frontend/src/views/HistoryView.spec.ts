import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { DocHistory, HistoryCommit } from '../types'

const docHistory = vi.hoisted(() => vi.fn())
const docHistoryDiff = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, docHistory, docHistoryDiff } }
})

import HistoryView from './HistoryView.vue'

const Blank = defineComponent({ render: () => h('div') })
const EDIT = '--- a/crm-Foo\n+++ b/crm-Foo\n@@ -1 +1 @@\n-已取消\n+已退款\n'

function commit(over: Partial<HistoryCommit> = {}): HistoryCommit {
  return {
    sha: 'aaaaaaaaaaaa1111',
    // 后端给带时区的 ISO 时间、commit 原主题（带 kb: 前缀）、只有显示名的人名
    date: '2026-09-30T10:00:00+08:00',
    subject: 'kb: 修正状态枚举说明（贡献 #42）',
    channel: 'contribution',
    author: '李四',
    reported_by: '张三',
    proposed_by: null,
    reviewed_by: '李四',
    edited_by: '李四',
    agent: 'canon-triage (deepseek-chat)',
    contribution: 42,
    proposal: null,
    draft_edited: true,
    body: '状态 3 其实是已退款',
    body_hidden: false,
    ...over,
  }
}

const HISTORY: DocHistory = {
  basename: 'crm-Foo',
  path: 'program/apis/crm/crm-Foo.md',
  commits: [
    commit(),
    commit({
      sha: 'bbbbbbbbbbbb2222',
      date: '2026-09-01T08:00:00+08:00',
      subject: 'sync from company repo',
      channel: 'external',
      author: 'henry',
      reported_by: null,
      reviewed_by: null,
      edited_by: null,
      agent: null,
      contribution: null,
      draft_edited: false,
      body: null,
      body_hidden: true,
    }),
  ],
}

let wrapper: VueWrapper | null = null

async function mountAt(path: string) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/history/:basename(.*)', name: 'history', component: Blank },
      { path: '/doc/:basename(.*)', name: 'doc', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(HistoryView, { global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}

beforeEach(() => {
  docHistory.mockReset().mockResolvedValue(HISTORY)
  docHistoryDiff.mockReset().mockImplementation(async (basename: string, sha: string) => ({
    basename,
    sha,
    path: 'program/apis/crm/crm-Foo.md',
    diff: EDIT,
  }))
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('修改历史', () => {
  it('左栏一次提交一行：渠道徽章 + 主题，时间与经手人；没给 sha 时右栏是最新那一次', async () => {
    const { wrapper } = await mountAt('/history/crm-Foo')
    expect(docHistory).toHaveBeenCalledWith('crm-Foo')
    const rows = wrapper.findAll('.mdrow')
    expect(rows.map((r) => r.get('.badge').text())).toEqual(['贡献', '外部提交'])
    expect(rows[0].get('.l3').text()).toBe('2026-09-30 10:00 · 提出 张三 · 审核 李四 · 修改 李四')
    expect(rows[1].get('.l3').text()).toBe('2026-09-01 08:00 · 作者 henry')
    expect(rows[0].attributes('aria-current')).toBe('page')
    expect(docHistoryDiff).toHaveBeenCalledWith('crm-Foo', 'aaaaaaaaaaaa1111')
    const detail = wrapper.get('.mddetail')
    expect(detail.get('h2').text()).toBe('kb: 修正状态枚举说明（贡献 #42）')
    expect(detail.text()).toContain('贡献 #42（审核人改过草稿）')
    expect(detail.text()).toContain('canon-triage (deepseek-chat)')
    expect(detail.get('.body').text()).toBe('状态 3 其实是已退款')
    expect(detail.find('.diffview tr.add').exists()).toBe(true)
    // 手机上（一栏）没给 sha 就先给列表
    expect(wrapper.get('.mdsplit').classes()).not.toContain('has-detail')
  })

  it('点另一行：地址栏记下 sha、取那一次的 diff；这次提交涉及看不见的文件时正文隐藏', async () => {
    const { wrapper, router } = await mountAt('/history/crm-Foo')
    await wrapper.findAll('.mdrow')[1].trigger('click')
    await flushPromises()
    expect(router.currentRoute.value.query.sha).toBe('bbbbbbbbbbbb2222')
    expect(docHistoryDiff).toHaveBeenLastCalledWith('crm-Foo', 'bbbbbbbbbbbb2222')
    expect(wrapper.findAll('.mdrow')[1].attributes('aria-current')).toBe('page')
    const detail = wrapper.get('.mddetail')
    expect(detail.text()).toContain('此次提交还涉及你看不到的文档，说明已隐藏。')
    expect(detail.find('.body').exists()).toBe(false)
    expect(wrapper.get('.mdsplit').classes()).toContain('has-detail')
  })

  it('地址栏里的 sha 不在这篇的历史里：说清楚，不去取 diff', async () => {
    const { wrapper } = await mountAt('/history/crm-Foo?sha=zzzz')
    expect(wrapper.get('.mddetail').text()).toContain('这次提交没有改到这篇。')
    expect(docHistoryDiff).not.toHaveBeenCalled()
  })

  it('地址栏里是 ≥ 7 位的 sha 前缀：认得出，按完整 sha 取 diff（与后端同一口径）', async () => {
    const { wrapper } = await mountAt('/history/crm-Foo?sha=bbbbbbb')
    expect(wrapper.findAll('.mdrow')[1].attributes('aria-current')).toBe('page')
    expect(docHistoryDiff).toHaveBeenCalledWith('crm-Foo', 'bbbbbbbbbbbb2222')
  })

  it('一次提交都没有：空状态；说明段链回文档', async () => {
    docHistory.mockResolvedValue({ basename: 'crm-New', path: null, commits: [] })
    const { wrapper } = await mountAt('/history/crm-New')
    expect(wrapper.get('.emptystate .title').text()).toBe('这篇还没有提交记录。')
    expect(wrapper.get('.lede a').attributes('href')).toBe('/doc/crm-New')
  })
})
