import { ArrowLeftRight, Braces, CircleDashed, Clock, FileQuestionMark, Link2Off } from 'lucide-vue-next'
import type { Component } from 'vue'

import type { HealthPayload } from '../types'

/**
 * 库健康的统计卡（第五张「缺口」见知识缺口；
 * 第六张「同义词表」，只有看得见根目录的人才有）。
 *
 * 名称沿用原来的四个页签；说明与图标沿用首页「问题提醒」（IssueAlerts.vue）——
 * 两处说的是同一件事，长得该一样。首页那四条链进来带着 #broken / #orphan …，
 * healthTab() 把锚点认回卡片。
 */

export type HealthKey = 'broken' | 'frontmatter' | 'stale' | 'orphan' | 'gaps' | 'synonyms'

export const HEALTH_KEYS: readonly HealthKey[] = ['broken', 'frontmatter', 'stale', 'orphan', 'gaps', 'synonyms']

/** 地址栏里的 `#broken` 之类 → 选中哪张卡；认不出来就 null。 */
export function healthTab(hash: string): HealthKey | null {
  const key = hash.replace(/^#/, '')
  return (HEALTH_KEYS as readonly string[]).includes(key) ? (key as HealthKey) : null
}

export interface HealthCard {
  key: HealthKey
  label: string
  hint: string
  count: number
  icon: Component
  /** 0 条时空状态的标题（代替表格里的「无」） */
  empty: string
}

/**
 * `gapCount`：「缺口」卡上的数字 = 被引用的不存在文档数 + 用户报的缺失数（admin 再加上够格的、未解决的搜不到的词数）。
 * 这三份数据不在 /api/health/all 里，由缺口页签自己取、再报上来（GapsPanel 的 count 事件）；没报之前是 0。
 *
 * `data.synonyms` 在（看得见根目录）才追加第六张「同义词表」，数字是词表的问题条数。
 */
export function healthCards(data: HealthPayload, staleDays: number, gapCount = 0): HealthCard[] {
  const cards: HealthCard[] = [
    {
      key: 'broken',
      label: '断链',
      hint: '指向不存在的文档',
      count: data.broken.length,
      icon: Link2Off,
      empty: '没有断链',
    },
    {
      key: 'frontmatter',
      label: 'frontmatter 问题',
      hint: '缺失或 YAML 解析失败',
      count: data.frontmatter.length,
      icon: Braces,
      empty: '没有 frontmatter 问题',
    },
    {
      key: 'stale',
      label: '可能过时',
      hint: `超过 ${staleDays} 天没有核对`,
      count: data.stale.length,
      icon: Clock,
      empty: `没有超过 ${staleDays} 天没核对的文档`,
    },
    {
      key: 'orphan',
      label: '孤立页面',
      hint: '没有别的文档指向它',
      count: data.orphan.length,
      icon: CircleDashed,
      empty: '没有孤立页面',
    },
    {
      key: 'gaps',
      label: '缺口',
      hint: '大家在找、库里还没有',
      count: gapCount,
      icon: FileQuestionMark,
      empty: '没有缺口',
    },
  ]
  if (data.synonyms) {
    cards.push({
      key: 'synonyms',
      label: '同义词表',
      hint: '搜索时互相带上的叫法',
      count: data.synonyms.issues.length,
      icon: ArrowLeftRight,
      empty: '词表没有问题',
    })
  }
  return cards
}
