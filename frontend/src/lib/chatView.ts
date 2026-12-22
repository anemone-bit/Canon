import type { ChatCitation, ChatToolCall } from './chatStore'

/**
 * 问答消息（ChatMessage.vue）里要算的两样东西：出处怎么合并编号、工具轨迹折起来那行
 * 摘要怎么写。
 *
 * 拆出来是因为它们各有容易写错的边界——同一篇标了十几个小节、同一篇读了好几节、
 * 读失败的那篇不能算「读了」——挂载组件去测钉不准。
 */

export interface CiteGroup {
  /** 出处编号，从 1 起，按在回答里第一次出现的顺序 */
  n: number
  basename: string
  /** 命中的小节，去重保序；一个都没有说明引的是整篇 */
  sections: string[]
  provenance: Record<string, unknown>
}

/**
 * 引用按文档合并（原来写在 ChatMessage.vue 里，挪过来并加上编号）。
 *
 * 模型答一段长的会把同一篇的十几个小节各标一次，一条条列出来就是十几行同名的
 * 链接，把回答挤没了。这里一篇只占一条：只命中一个小节时仍然给出小节名与锚点
 * （那是有用的），命中多处就只报篇名与处数——真要逐节看，点进文档里更好找。
 */
export function groupCitations(citations: ChatCitation[] | undefined): CiteGroup[] {
  const grouped = new Map<string, CiteGroup>()
  for (const c of citations ?? []) {
    let found = grouped.get(c.basename)
    if (!found) {
      // 老记录里可能缺 provenance：给个空对象，徽章会落到「无 evidence」，不至于整条消息崩掉
      found = { n: grouped.size + 1, basename: c.basename, sections: [], provenance: c.provenance ?? {} }
      grouped.set(c.basename, found)
    }
    if (c.section && !found.sections.includes(c.section)) found.sections.push(c.section)
  }
  return [...grouped.values()]
}

/** 读正文的工具。按篇数算（参数里的 basename），同一篇读几节算一篇。 */
const READER = 'get_doc'

/**
 * 动手的工具：不是检索也不是阅读，不进这行摘要。站内 agent 现在只有只读工具，
 * propose_edit 只在 MCP 那边（src/canon/agent/toolspec.py）；列在这里是防它哪天
 * 放进站内被算成「检索」。
 */
const WRITERS = new Set(['propose_edit'])

/**
 * 工具轨迹折起来时那行摘要：「检索 2 次 · 读了 3 篇」。
 *
 * - 读了几篇：只数**读成功**的，按篇去重——读失败的那篇并没有读到，说「读了」是骗人；
 * - 检索：除了读正文和动手之外的调用都算，失败的也算——它确实去查过了。浏览器里的
 *   旧会话可能还留着已经下线的工具，它们也落在这里，不为删掉的工具另写分支；
 * - 两样都是 0（比如只提了一份提案）就退回原来的「查了 N 次」。
 */
export function traceSummary(calls: ChatToolCall[] | undefined): string {
  const list = calls ?? []
  const read = new Set<string>()
  let lookups = 0
  for (const call of list) {
    if (call.name === READER) {
      if (call.state === 'ok') read.add(String(call.args?.basename ?? ''))
    } else if (!WRITERS.has(call.name)) {
      lookups += 1
    }
  }
  const parts: string[] = []
  if (lookups) parts.push(`检索 ${lookups} 次`)
  if (read.size) parts.push(`读了 ${read.size} 篇`)
  return parts.length ? parts.join(' · ') : `查了 ${list.length} 次`
}
