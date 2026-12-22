import type { GapItem } from '../types'

/**
 * 知识缺口的纯逻辑：库健康页「缺口」页签与问答里的「报缺口」共用。
 *
 * 拆出来是因为这几处各有容易写错的边界——并列怎么取、目录不可见怎么落回、哪几种回答该亮提示条——
 * 挂载组件去测钉不准。
 */

/** 复核之后分两组：还缺着的，和「现在能搜到了」的（后者可以一键清掉）。组内保持后端给的顺序。 */
export function splitResolved(items: GapItem[]): { open: GapItem[]; resolved: GapItem[] } {
  const open: GapItem[] = []
  const resolved: GapItem[] = []
  for (const item of items) (item.resolved ? resolved : open).push(item)
  return { open, resolved }
}

/** 「转成贡献」时预填的说明。 */
export function gapDescription(item: GapItem): string {
  if (item.kind === 'term') {
    return `检索词「${item.text}」累计 ${item.n} 次（${item.days} 天）在库里找不到，库里可能缺这部分内容。`
  }
  return `「${item.text}」累计被搜了 ${item.n} 次（${item.days} 天）没有结果，库里可能缺这部分内容。`
}

/** 渠道串成一句：「网页、MCP、问答」。后端存的是 网页 / mcp / 问答，只有 mcp 是缩写，要大写。 */
export function channelsLabel(channels: string[]): string {
  return [...new Set(channels)].map((c) => (c.toLowerCase() === 'mcp' ? 'MCP' : c)).join('、')
}

/** 空串（根级文档的目录）与 '.' 都是根目录，统一写成 '.'。 */
function norm(dir: string): string {
  return !dir || dir === '.' ? '.' : dir
}

/**
 * 报缺口时「挂在哪个目录」的默认值：这轮回答引用 / 命中的文档所在目录里出现最多的那个（并列取先出现的）。
 * 它不在自己看得见的目录里、或者一篇都没命中，就落回根目录（由管理员分派）——不去挑第二名：
 * 第一名都看不见，说明这轮的依据本来就拿不准。
 */
export function defaultGapDir(sourceDirs: string[], visibleDirs: string[]): string {
  const counts = new Map<string, number>()
  for (const raw of sourceDirs) {
    const dir = norm(raw)
    counts.set(dir, (counts.get(dir) ?? 0) + 1)
  }
  let best = '.'
  let bestN = 0
  // Map 按插入顺序迭代；用严格大于，并列时先出现的留下
  for (const [dir, n] of counts) {
    if (n > bestN) {
      best = dir
      bestN = n
    }
  }
  if (!bestN) return '.'
  return visibleDirs.map(norm).includes(best) ? best : '.'
}

/**
 * 哪些回答把「报缺口」亮成提示条：查了却一篇出处都没有、有对不上的引用、步数用尽、降级成结果列表。
 * 其余回答入口照样在，只是以次要按钮的样子出现。
 *
 * `sources` 只是「检索到了没有」的替身（SSE 里没有检索篇数，只有被引用的出处）：寒暄、反问、不用查的回答本来
 * 就没有出处，那不是库里缺东西——所以「没有出处」要这一轮至少调过一次工具（`toolCalls` > 0）才算数；
 * 另外三条不看这个。
 *
 * `degraded` 只指服务端发的真降级。浏览器侧的传输失败不是降级：流被打断（`interrupted`）时回答没写完，
 * 「查了却没出处」只是还没来得及引用，不能当成库里缺东西——这一条不算；服务端在被打断之前明说过的信号照样算。
 */
export function shouldNudge(answer: {
  sources: number
  toolCalls: number
  unsourced: boolean
  stop: string | null
  degraded: boolean
  interrupted?: boolean
}): boolean {
  const searchedButNothing = !answer.interrupted && answer.toolCalls > 0 && answer.sources === 0
  return searchedButNothing || answer.unsourced || answer.stop === 'max_steps' || answer.degraded
}

/** 页签卡片上「搜不到的词」那一份数字：够格（n ≥ 2 或 days ≥ 2，与后端默认口径一致）且还没解决的。 */
export function qualifiedOpenCount(items: GapItem[]): number {
  return items.filter((i) => !i.resolved && (i.n >= 2 || i.days >= 2)).length
}

/** 「挂在哪个目录」的候选：侧栏文档清单里看得见的目录，根目录总在（任何人都能把缺口挂在根上）。 */
export function visibleDirsOf(docs: { dir: string }[]): string[] {
  return [...new Set(['.', ...docs.map((d) => norm(d.dir))])].sort()
}

/** 来源文档的路径 → 站内文档链接。basename 是文件名去掉 .md，与索引（indexing/indexer.py）同口径。 */
export function docLinkOfPath(path: string): string {
  const name = path.slice(path.lastIndexOf('/') + 1)
  return `/doc/${encodeURIComponent(name.endsWith('.md') ? name.slice(0, -3) : name)}`
}

/**
 * 用户报的缺失点进哪里：**先**看是不是自己提交的（进「我的贡献」，那里才有「撤回」、才会消掉自己的未读），
 * 再看能不能审（进审核台）；两样都不是（后端的可见规则下不会出现）就没有链接，只显示编号。
 * 顺序不能反：提交人只要在别的目录有写权限，`reviewer` 就是真的，先判它会把提交人送进审核台视角。
 * 非提交人能看到这条，就一定对那个目录有写权限，所以这个顺序对每一条都对。
 */
export function reportLink(item: { id: number; author: string }, me: string | null, reviewer: boolean): string | null {
  if (me !== null && item.author === me) return `/contributions/${item.id}`
  return reviewer ? `/review/c/${item.id}` : null
}
