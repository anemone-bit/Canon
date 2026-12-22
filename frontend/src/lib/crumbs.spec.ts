import { describe, expect, it } from 'vitest'

import { crumbsFor } from './crumbs'
import type { NavDoc } from './tree'

const DOCS: NavDoc[] = [
  { path: 'llm/services/account.md', basename: 'account', title: 'account 服务档案（v2）', dir: 'llm/services', zone: 'llm' },
  { path: 'README.md', basename: 'README', title: '知识库首页', dir: '.', zone: '.' },
]

describe('顶栏面包屑', () => {
  it('普通页面只有一级页名', () => {
    expect(crumbsFor('home', {}, DOCS)).toEqual([{ label: '首页' }])
    expect(crumbsFor('tokens', {}, DOCS)).toEqual([{ label: 'MCP token' }])
    expect(crumbsFor('review', {}, DOCS)).toEqual([{ label: '审核台' }])
    expect(crumbsFor('activity', {}, DOCS)).toEqual([{ label: '使用与审计' }])
    expect(crumbsFor('settings', {}, DOCS)).toEqual([{ label: '系统设置' }])
    expect(crumbsFor('contributions', {}, DOCS)).toEqual([{ label: '我的贡献' }])
    expect(crumbsFor('propose', {}, DOCS)).toEqual([{ label: '编辑' }])
  })

  it('文档页顺着目录一级级给链接，最后一级是标题、不可点', () => {
    expect(crumbsFor('doc', { basename: 'account' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: 'llm', to: '/dir/llm' },
      { label: 'services', to: '/dir/llm/services' },
      { label: 'account 服务档案（v2）' },
    ])
  })

  it('根级文档没有目录层', () => {
    expect(crumbsFor('doc', { basename: 'README' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: '知识库首页' },
    ])
  })

  it('/private 已经不是一页：面包屑也不认它，退回「知识库」', () => {
    expect(crumbsFor('private', {}, DOCS)).toEqual([{ label: '知识库' }])
  })

  it('文档还没加载到（或看不到）时不猜目录，退回 basename', () => {
    expect(crumbsFor('doc', { basename: 'nope' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: 'nope' },
    ])
  })

  it('目录页：上级可点，当前目录不可点', () => {
    expect(crumbsFor('dir', { path: 'llm/services' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: 'llm', to: '/dir/llm' },
      { label: 'services' },
    ])
  })

  it('路由参数是数组时（重复段）按 / 拼回去', () => {
    expect(crumbsFor('dir', { path: ['llm', 'services'] }, DOCS).at(-1)).toEqual({ label: 'services' })
  })

  it('修改历史：知识库 / 目录 / 文档标题（链回文档）/ 修改历史；文档不在清单里时退回 basename', () => {
    expect(crumbsFor('history', { basename: 'account' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: 'llm', to: '/dir/llm' },
      { label: 'services', to: '/dir/llm/services' },
      { label: 'account 服务档案（v2）', to: '/doc/account' },
      { label: '修改历史' },
    ])
    expect(crumbsFor('history', { basename: 'nope' }, DOCS)).toEqual([
      { label: '知识库', to: '/' },
      { label: 'nope', to: '/doc/nope' },
      { label: '修改历史' },
    ])
  })

  it('我的贡献的详情：我的贡献（可点回列表）/ 编号', () => {
    expect(crumbsFor('contribution', { id: '57' }, DOCS)).toEqual([
      { label: '我的贡献', to: '/contributions' },
      { label: '#57' },
    ])
    expect(crumbsFor('my-proposal', { id: '12' }, DOCS)).toEqual([
      { label: '我的贡献', to: '/contributions' },
      { label: '提案 #12' },
    ])
  })

  it('审核台的详情：审核台（可点回列表）/ 贡献或提案的编号', () => {
    expect(crumbsFor('review-contribution', { id: '57' }, DOCS)).toEqual([
      { label: '审核台', to: '/review' },
      { label: '贡献 #57' },
    ])
    expect(crumbsFor('review-proposal', { id: '12' }, DOCS)).toEqual([
      { label: '审核台', to: '/review' },
      { label: '提案 #12' },
    ])
  })

  it('服务页', () => {
    expect(crumbsFor('service', { name: 'account' }, DOCS)).toEqual([{ label: '服务' }, { label: 'account' }])
  })

  it('不认识的路由退回「知识库」', () => {
    expect(crumbsFor('whatever', {}, DOCS)).toEqual([{ label: '知识库' }])
    expect(crumbsFor(null, {}, DOCS)).toEqual([{ label: '知识库' }])
  })
})
