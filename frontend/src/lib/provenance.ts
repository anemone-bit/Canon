/**
 * evidence 三档徽章：已核实（绿）、写了依据但没核实（黄）、没写依据（灰）。
 *
 * 哪些写法算已核实由知识库自己定（canon.toml 的 `[provenance] verified`），后端判好了给
 * `provenance.verified`，这里只管怎么画。黄的必须把「引用前先核实」说出来——这不是装饰，是提示。
 */

import type { Provenance } from '../types'

export type BadgeLevel = 'ok' | 'warn' | 'unknown'

export interface Badge {
  level: BadgeLevel
  label: string
  hint: string
}

/** evidence 字段常写成「机器提取——xxx」，分档只看破折号前那一截。 */
export function evidenceCategory(evidence: string | null | undefined): string | null {
  if (!evidence) return null
  const head = evidence.split('——')[0]?.trim()
  return head || null
}

export function badgeFor(provenance: Pick<Provenance, 'evidence' | 'verified'>): Badge {
  const category = evidenceCategory(provenance.evidence)
  if (!category) return { level: 'unknown', label: '未写依据', hint: '没有声明依据，谨慎引用' }
  return provenance.verified
    ? { level: 'ok', label: category, hint: '已核实' }
    : { level: 'warn', label: category, hint: '未核实，引用前先核对' }
}

/** 可能过时的一句话说明。返回 null 表示不必提示。 */
export function staleNote(provenance: Provenance, staleDays: number): string | null {
  if (!provenance.stale) return null
  return provenance.updated
    ? `超过 ${staleDays} 天没有核对，引用前先核实。`
    : '没写核对日期（updated），引用前先核实。'
}

export function statusTone(status: string): BadgeLevel | 'bad' {
  if (status === 'merged') return 'ok'
  if (status === 'rejected' || status === 'conflict') return 'bad'
  if (status === 'approved_pending_push') return 'warn'
  return 'unknown'
}

const STATUS_LABEL: Record<string, string> = {
  pending: '待审核',
  approved: '已通过',
  approved_pending_push: '已通过·待推送',
  merged: '已落库',
  rejected: '已拒绝',
  conflict: '有冲突',
}

export function statusLabel(status: string): string {
  return STATUS_LABEL[status] ?? status
}
