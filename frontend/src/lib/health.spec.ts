import { describe, expect, it } from 'vitest'

import type { HealthPayload } from '../types'
import { healthCards, healthTab } from './health'

const data: HealthPayload = {
  broken: [],
  frontmatter: [{ path: 'llm/a.md', zone: 'llm', reason: 'YAML 解析失败' }],
  stale: [],
  orphan: [
    { path: 'program/apis/x.md', zone: 'program/apis', title: 'x', outgoing: 2 },
    { path: 'program/apis/y.md', zone: 'program/apis', title: 'y', outgoing: 0 },
  ],
}

describe('healthTab：地址栏的锚点落在哪张卡（首页「问题提醒」深链）', () => {
  it('认得的五个锚点', () => {
    expect(healthTab('#broken')).toBe('broken')
    expect(healthTab('#frontmatter')).toBe('frontmatter')
    expect(healthTab('#stale')).toBe('stale')
    expect(healthTab('#orphan')).toBe('orphan')
    expect(healthTab('#gaps')).toBe('gaps')
  })

  it('第六张「同义词表」的锚点也认得', () => {
    expect(healthTab('#synonyms')).toBe('synonyms')
  })

  it('没有锚点、认不出的锚点都是 null（调用方落回断链）', () => {
    expect(healthTab('')).toBeNull()
    expect(healthTab('#nope')).toBeNull()
    expect(healthTab('#Broken')).toBeNull()
  })
})

describe('healthCards：五张统计卡（第五张「缺口」见知识缺口）', () => {
  it('顺序与名称沿用原来的四个页签，后面接「缺口」；陈旧天数跟着后端走', () => {
    expect(healthCards(data, 60).map((c) => c.label)).toEqual([
      '断链',
      'frontmatter 问题',
      '可能过时',
      '孤立页面',
      '缺口',
    ])
    expect(healthCards(data, 60).map((c) => c.key)).toEqual(['broken', 'frontmatter', 'stale', 'orphan', 'gaps'])
  })

  it('说明沿用首页「问题提醒」的四句：两处说的是同一件事；缺口卡自己一句', () => {
    expect(healthCards(data, 60).map((c) => c.hint)).toEqual([
      '指向不存在的文档',
      '缺失或 YAML 解析失败',
      '超过 60 天没有核对',
      '没有别的文档指向它',
      '大家在找、库里还没有',
    ])
  })

  it('条数就是各列表的长度，缺口卡的数字由调用方给（没给是 0）；每张卡都有自己的空状态标题', () => {
    const cards = healthCards(data, 90)
    expect(cards.map((c) => c.count)).toEqual([0, 1, 0, 2, 0])
    expect(healthCards(data, 90, 7).map((c) => c.count)).toEqual([0, 1, 0, 2, 7])
    expect(cards.map((c) => c.empty)).toEqual([
      '没有断链',
      '没有 frontmatter 问题',
      '没有超过 90 天没核对的文档',
      '没有孤立页面',
      '没有缺口',
    ])
  })
})

describe('healthCards：第六张「同义词表」', () => {
  const synonyms = {
    path: '00-检索同义词表.md',
    basename: '00-检索同义词表',
    exists: true,
    groups: 3,
    terms: 9,
    issues: [
      { table: 1, row: 2, term: '提现', problem: '已在第 1 张表第 1 行的等价词里，这里忽略' },
      { table: 1, row: 4, term: '', problem: '这一行没有可用的等价词，整行忽略' },
    ],
  }

  it('接口带 synonyms（看得见根目录）：追加第六张，数字是问题条数', () => {
    const cards = healthCards({ ...data, synonyms }, 90)
    expect(cards).toHaveLength(6)
    expect(cards[5]).toMatchObject({
      key: 'synonyms',
      label: '同义词表',
      hint: '搜索时互相带上的叫法',
      count: 2,
      empty: '词表没有问题',
    })
  })

  it('不带 synonyms（看不见根目录）：还是原来五张', () => {
    expect(healthCards(data, 90).map((c) => c.key)).toEqual(['broken', 'frontmatter', 'stale', 'orphan', 'gaps'])
  })
})
