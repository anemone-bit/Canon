import { describe, expect, it } from 'vitest'

import type { ContributionItem, HistoryCommit, Proposal } from '../types'
import {
  STATE_ACTIONS,
  TYPE_LABEL,
  TYPE_ORDER,
  actorLabel,
  buttonsFor,
  channelBadge,
  commitOf,
  doneText,
  eventLabel,
  eventNote,
  gateReportOf,
  isOpenStatus,
  peopleLine,
  problemsOf,
  proposalKindBadge,
  proposalStatusBadge,
  queueRows,
  statusBadge,
  targetLabel,
  reporterLine,
  triageBadge,
  when,
} from './contributions'

describe('状态、分诊、类型的文案', () => {
  it('六种状态各有中文与色调；认不出的原样显示', () => {
    expect(['pending', 'todo', 'landed', 'fixed', 'rejected', 'withdrawn'].map(statusBadge)).toEqual([
      { label: '待审核', tone: 'info' },
      { label: '待修复', tone: 'warn' },
      { label: '已落库', tone: 'ok' },
      { label: '已修复', tone: 'ok' },
      { label: '已驳回', tone: 'bad' },
      { label: '已撤回', tone: 'unknown' },
    ])
    expect(statusBadge('archived')).toEqual({ label: 'archived', tone: 'unknown' })
  })

  it('分诊徽章：做完的看路线；排队、运行中都叫「预处理中」；失败、跳过各有一句；没跑过不画', () => {
    expect(triageBadge({ status: 'done', route: 'text' })).toEqual({ label: '纯文字', tone: 'ok' })
    expect(triageBadge({ status: 'done', route: 'verify' })).toEqual({ label: '需核实', tone: 'warn' })
    expect(triageBadge({ status: 'done', route: 'reject_suggested' })).toEqual({ label: '建议驳回', tone: 'bad' })
    expect(triageBadge({ status: 'done', route: 'duplicate' })).toEqual({ label: '重复', tone: 'unknown' })
    expect(triageBadge({ status: 'queued', route: null })).toEqual({ label: '预处理中', tone: 'info' })
    expect(triageBadge({ status: 'running', route: null })?.label).toBe('预处理中')
    expect(triageBadge({ status: 'failed', route: null })).toEqual({ label: '预处理失败', tone: 'bad' })
    expect(triageBadge({ status: 'skipped', route: null })).toEqual({ label: '未预处理', tone: 'unknown' })
    expect(triageBadge({ status: 'none', route: null })).toBeNull()
    expect(triageBadge(null)).toBeNull()
  })

  it('类型按固定顺序：内容有误 / 已过时 / 缺了什么 / 其他', () => {
    expect(TYPE_ORDER.map((t) => TYPE_LABEL[t])).toEqual(['内容有误', '已过时', '缺了什么', '其他'])
  })

  it('时间线：事件、经手人认得的翻成中文，认不出的原样；备注只认非空的 note', () => {
    expect(eventLabel('submit')).toBe('提交')
    expect(eventLabel('expire')).toBe('认领到期，自动释放')
    expect(eventLabel('something_new')).toBe('something_new')
    expect([actorLabel('canon-triage'), actorLabel('system'), actorLabel('lisi')]).toEqual(['预处理', '系统', 'lisi'])
    expect(eventNote({ detail: { note: '  核实过了 ' } })).toBe('核实过了')
    expect(eventNote({ detail: { note: '' } })).toBeNull()
    expect(eventNote({ detail: {} })).toBeNull()
  })

  it('机器人署名 bot:<名称>（前缀不分大小写）写成「机器人 · 名称」；普通用户名原样；光有前缀没有名字时也原样', () => {
    expect(actorLabel('bot:客服助手')).toBe('机器人 · 客服助手')
    expect(actorLabel('Bot:x')).toBe('机器人 · x')
    expect(actorLabel('BOT:Y z')).toBe('机器人 · Y z')
    expect(actorLabel('henry')).toBe('henry')
    expect(actorLabel('robot:x')).toBe('robot:x')
    expect(actorLabel('bot:')).toBe('bot:')
  })

  it('报告人一行：非机器人贡献没有；有姓名写姓名；没姓名写 reporter_id 末 4 位；两样都没有写「未知」', () => {
    expect(reporterLine({ bot_id: 3, reporter_id: 'ou_abcdef3f9a', reporter_name: '张三' })).toBe('报告人：张三（Lark）')
    expect(reporterLine({ bot_id: 3, reporter_id: 'ou_abcdef3f9a', reporter_name: null })).toBe('报告人：…3f9a（Lark）')
    expect(reporterLine({ bot_id: 3, reporter_id: 'ou_abcdef3f9a' })).toBe('报告人：…3f9a（Lark）')
    expect(reporterLine({ bot_id: 3, reporter_id: 'ou_abcdef3f9a', reporter_name: '' })).toBe('报告人：…3f9a（Lark）')
    expect(reporterLine({ bot_id: 3, reporter_id: null, reporter_name: null })).toBe('报告人：未知（Lark）')
    expect(reporterLine({ bot_id: 3 })).toBe('报告人：未知（Lark）')
    expect(reporterLine({ bot_id: null })).toBeNull()
    expect(reporterLine({})).toBeNull()
    // 没有 bot_id 就不是机器人代提的：哪怕手上有姓名也不画
    expect(reporterLine({ bot_id: null, reporter_id: 'ou_x', reporter_name: '张三' })).toBeNull()
  })

  it('提案：删除红、移动黄；状态沿用 provenance 的那套', () => {
    expect(proposalKindBadge('delete')).toEqual({ label: '删除', tone: 'bad' })
    expect(proposalKindBadge('move')).toEqual({ label: '移动 / 改名', tone: 'warn' })
    expect(proposalStatusBadge('pending')).toEqual({ label: '待审核', tone: 'unknown' })
    expect(proposalStatusBadge('merged')).toEqual({ label: '已落库', tone: 'ok' })
  })

  it('修改历史的渠道：七种各有名字，认不出的原样', () => {
    expect(
      ['direct', 'contribution', 'proposal', 'admin', 'maintenance', 'external', 'merge'].map((c) => channelBadge(c).label),
    ).toEqual(['直改', '贡献', '提案', '管理员直改', '维护', '外部提交', '同步合并'])
    expect(channelBadge('bridge')).toEqual({ label: 'bridge', tone: 'unknown' })
  })

  it('杂项：未关闭 = 待审核或待修复；目标那一格；时间到分钟', () => {
    expect(['pending', 'todo', 'landed', 'rejected'].map(isOpenStatus)).toEqual([true, true, false, false])
    expect(targetLabel('crm-Foo', 'program/apis/crm')).toBe('crm-Foo')
    expect(targetLabel(null, 'program/apis/crm')).toBe('挂在 program/apis/crm')
    expect(targetLabel(null, '.')).toBe('挂在 根目录')
    expect(when('2026-09-30T10:05:33')).toBe('2026-09-30 10:05')
    expect(when(null)).toBe('')
  })
})

describe('状态机允许的按钮', () => {
  type Shape = Parameters<typeof buttonsFor>[0]
  const pending: Shape = {
    status: 'pending',
    actions: ['adopt', 'todo', 'reject', 'retriage', 'withdraw'],
    draft_diff: '--- a/x\n+++ b/x\n',
    draft_stale: false,
    target_exists: true,
    target_basename: 'crm-Foo',
  }
  const labels = (c: Shape, where: 'review' | 'mine' = 'review') => buttonsFor(c, where).map((b) => b.label)

  it('待审核、有草稿：审核台给五个，按这个顺序；「撤回」只在我的贡献里', () => {
    expect(labels(pending)).toEqual(['采纳并落库', '编辑后采纳', '转入待修复', '重新预处理', '驳回'])
    expect(labels(pending, 'mine')).toEqual(['撤回'])
  })

  it('没有草稿、草稿过期：不能直接采纳，只能编辑后采纳', () => {
    expect(labels({ ...pending, draft_diff: null })).toEqual(['编辑后采纳', '转入待修复', '重新预处理', '驳回'])
    expect(labels({ ...pending, draft_stale: true })).toEqual(['编辑后采纳', '转入待修复', '重新预处理', '驳回'])
  })

  it('目标文档已不存在：采纳、编辑都不画，只剩转待修复 / 重新预处理 / 驳回', () => {
    expect(labels({ ...pending, target_exists: false })).toEqual(['转入待修复', '重新预处理', '驳回'])
  })

  it('后端多给了状态机里没有的动作也不画：「已落库」上不出现撤回、采纳', () => {
    const landed: Shape = { ...pending, status: 'landed', actions: ['adopt', 'withdraw', 'reopen'] }
    expect(labels(landed)).toEqual([])
    expect(labels(landed, 'mine')).toEqual(['重新打开'])
    expect(STATE_ACTIONS.withdrawn).toEqual([])
  })

  it('后端没给的不画：审自己提交的贡献时没有 adopt / reject（不能自审）', () => {
    expect(labels({ ...pending, actions: ['withdraw'] })).toEqual([])
  })

  it('待修复：我来改 / 认领 / 释放认领 / 判定无需修改；「缺了什么」没有目标文档时不能网页修复', () => {
    const todo: Shape = { ...pending, status: 'todo', actions: ['claim', 'fix', 'release', 'close'], draft_diff: null }
    expect(labels(todo)).toEqual(['认领', '我来改', '释放认领', '判定无需修改'])
    expect(labels({ ...todo, target_basename: null })).toEqual(['认领', '释放认领', '判定无需修改'])
  })

  it('驳回、判定无需修改、重新打开必须写理由；危险的标 danger', () => {
    const all = [
      ...buttonsFor(pending, 'review'),
      ...buttonsFor({ ...pending, status: 'todo', actions: ['close'] }, 'review'),
      ...buttonsFor({ ...pending, status: 'rejected', actions: ['reopen'] }, 'mine'),
    ]
    expect(all.filter((b) => b.needsNote).map((b) => b.action)).toEqual(['reject', 'close', 'reopen'])
    expect(all.filter((b) => b.kind === 'danger').map((b) => b.action)).toEqual(['reject', 'close'])
    expect(all.find((b) => b.action === 'adopt')?.kind).toBe('primary')
  })

  it('每个动作完成后有一句话', () => {
    expect(doneText('adopt')).toBe('已采纳并落库')
    expect(doneText('reopen')).toBe('已重新打开，会重新预处理')
  })
})

describe('落库结果与闸门报告', () => {
  it('commit 认 write_kb 形状的 commit 与详情形状的 commit_sha，取前 10 位；没有就是 null', () => {
    expect(commitOf({ ok: true, commit: '3f9c21a8899aabbcc' })).toBe('3f9c21a889')
    expect(commitOf({ commit_sha: 'abcdef0123456789' })).toBe('abcdef0123')
    expect(commitOf({ ok: true })).toBeNull()
    expect(commitOf(null)).toBeNull()
  })

  it('闸门报告：按文件分组的原样用；提案那种平铺的一串包成一组；从 422 的 detail 里也认得出', () => {
    const grouped = [{ path: 'llm/a.md', results: [{ gate: 'links', ok: false, level: 'error', message: '断链' }] }]
    const flat = [{ gate: 'naming', ok: false, level: 'error', message: '重名' }]
    expect(gateReportOf(grouped)).toEqual(grouped)
    expect(gateReportOf({ reason: '有闸门没过', gate_report: grouped })).toEqual(grouped)
    expect(gateReportOf(flat)).toEqual([{ path: '', results: flat }])
    expect(gateReportOf({ reason: 'x' })).toEqual([])
    expect(gateReportOf('冲突')).toEqual([])
  })

  it('errors / conflicts 逐条成一行：有路径写路径，没路径写第几项，整组只写那句话；认不出就是空的（统一的 errors 形状）', () => {
    expect(
      problemsOf({
        reason: '有 3 处不合规，整组未落库',
        code: 'rejected',
        errors: [
          { index: 1, path: 'llm/a.md', message: '第 1 条替换的 old 出现了 2 次' },
          { index: 2, path: null, message: '缺 content' },
          { index: 0, path: null, message: '整组超过 4 MB' },
        ],
        conflicts: [{ index: 1, path: 'crm/b.md', basename: 'b', expected: 'aaa', actual: 'bbb', message: '版本对不上' }],
        gate_report: [],
      }),
    ).toEqual(['llm/a.md：第 1 条替换的 old 出现了 2 次', '第 2 项：缺 content', '整组超过 4 MB', 'b：版本对不上'])
    expect(problemsOf('文档已被更新，请重新读取')).toEqual([])
    expect(problemsOf({ reason: 'x' })).toEqual([])
  })
})

describe('队列行（审核台、我的贡献的左栏）', () => {
  const item = (over: Partial<ContributionItem>): ContributionItem => ({
    id: 57,
    type: 'error',
    status: 'pending',
    target: 'crm-Foo',
    dir: 'program/apis/crm',
    summary: '状态 3 其实是已退款',
    author: 'zhangsan',
    created_at: '2026-09-30T09:00:00',
    claimed_by: null,
    triage: { status: 'done', route: 'text', confidence: 'high' },
    ...over,
  })
  const proposal = { id: 12, kind: 'delete', target: 'crm-Old', target_path: null, rationale: '早就没人用了', author: 'lisi', created_at: '2026-09-30T10:00:00', status: 'pending' } as Proposal

  it('贡献与提案合在一起、新的在前；各有类型 / 动作 chip、状态徽章；只有贡献带分诊', () => {
    const rows = queueRows([item({}), item({ id: 51, created_at: '2026-09-29T08:00:00', target: null, type: 'missing' })], [proposal])
    expect(rows.map((r) => r.key)).toEqual(['p12', 'c57', 'c51'])
    expect(rows[0]).toMatchObject({ kind: 'proposal', title: 'crm-Old', chip: { label: '删除', tone: 'bad' }, triage: null })
    expect(rows[1]).toMatchObject({ kind: 'contribution', title: 'crm-Foo', excerpt: '状态 3 其实是已退款', triage: { label: '纯文字', tone: 'ok' } })
    expect(rows[2]).toMatchObject({ title: '挂在 program/apis/crm', chip: { label: '缺了什么', tone: 'unknown' } })
  })

  it('未读只认 author_seen === false；后端回了提案形状的条目（kind=proposal）不重复算进贡献', () => {
    const rows = queueRows(
      [item({ author_seen: false }), item({ id: 2, author_seen: true }), { ...item({ id: 3 }), kind: 'proposal' as unknown as 'contribution' }],
      [],
    )
    expect(rows.map((r) => [r.key, r.unread])).toEqual([
      ['c57', true],
      ['c2', false],
    ])
  })
})

describe('修改历史的经手人', () => {
  const c = (over: Partial<HistoryCommit>) =>
    ({ channel: 'contribution', author: '李四', reported_by: '张三', proposed_by: null, reviewed_by: '李四', edited_by: '李四', ...over }) as HistoryCommit

  it('贡献：提出 / 审核 / 修改；提案用提案人；直改只有修改人', () => {
    expect(peopleLine(c({}))).toBe('提出 张三 · 审核 李四 · 修改 李四')
    expect(peopleLine(c({ channel: 'proposal', reported_by: null, proposed_by: '王五' }))).toBe('提出 王五 · 审核 李四 · 修改 李四')
    expect(peopleLine(c({ channel: 'direct', reported_by: null, reviewed_by: null }))).toBe('修改 李四')
  })

  it('机器人代提的贡献落库后：提出人（提交里的 Reported-by 就是 bot:<名称>）写成「机器人 · 名称」', () => {
    expect(peopleLine(c({ reported_by: 'bot:客服助手' }))).toBe('提出 机器人 · 客服助手 · 审核 李四 · 修改 李四')
  })

  it('外部提交与同步合并只有 git 作者；维护写维护者', () => {
    expect(peopleLine(c({ channel: 'external', author: 'henry', edited_by: null }))).toBe('作者 henry')
    expect(peopleLine(c({ channel: 'merge', author: 'Canon Bot' }))).toBe('作者 Canon Bot')
    expect(peopleLine(c({ channel: 'maintenance', author: 'henry', edited_by: 'henry' }))).toBe('维护 henry')
  })
})
