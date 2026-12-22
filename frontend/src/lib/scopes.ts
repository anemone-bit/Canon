/**
 * 目录级可见范围的前端判定（与后端 core/scopes.py 同一套规则）。
 *
 * 规则是 `(prefix, allow)`，判定某个目录时取**匹配到的最长前缀**，按它的 allow 定；
 * 一条都匹配不到就是不可见（默认拒绝）。
 */

export const ALL = '*'
export const ROOT = '.'

export interface Rule {
  prefix: string
  allow: boolean
}

export function matches(prefix: string, dir: string): boolean {
  if (prefix === ALL) return true
  if (prefix === ROOT) return dir === ROOT
  if (dir === ROOT) return false
  return dir === prefix || dir.startsWith(`${prefix}/`)
}

export function specificity(prefix: string): number {
  if (prefix === ALL) return 0
  if (prefix === ROOT) return 1
  return prefix.split('/').length + 1
}

/** 返回决定这个目录的那条规则；没有任何规则命中时返回 null。 */
export function deciding(dir: string, rules: Rule[]): Rule | null {
  let best: Rule | null = null
  let score = -1
  for (const rule of rules) {
    if (!matches(rule.prefix, dir)) continue
    const s = specificity(rule.prefix)
    if (s > score) {
      score = s
      best = rule
    }
  }
  return best
}

export function isVisible(dir: string, rules: Rule[]): boolean {
  return deciding(dir, rules)?.allow ?? false
}

/** 一句话说清是哪条规则决定的，给界面上的 hover 用。 */
export function reason(dir: string, rules: Rule[]): string {
  const rule = deciding(dir, rules)
  if (!rule) return '没有任何规则命中，默认不可见'
  const verb = rule.allow ? '放行' : '扣掉'
  if (rule.prefix === dir) return `${verb}（规则就写在这个目录上）`
  if (rule.prefix === ALL) return `${verb}（继承自全库）`
  return `${verb}（继承自 ${rule.prefix}）`
}

/**
 * 点一下某个目录：可见就在它上面加一条 deny，不可见就加一条 allow。
 *
 * 同时清掉这个目录上原有的同名规则，避免同一前缀留下两条互相矛盾的行。
 */
export function toggle(dir: string, rules: Rule[]): Rule[] {
  const visible = isVisible(dir, rules)
  const rest = rules.filter((r) => r.prefix !== dir)
  const inheritedNow = isVisible(dir, rest)
  // 去掉本层规则之后如果继承来的结果已经是想要的，那就不必留规则——规则越少越好读
  if (inheritedNow === !visible) return rest
  return [...rest, { prefix: dir, allow: !visible }]
}


// ── 目录树 ────────────────────────────────────────────────

export interface ScopeNode {
  name: string
  /** 完整目录路径，就是规则里的前缀 */
  path: string
  docs: number
  tier: string
  children: ScopeNode[]
  /** 含子孙的文档数 */
  total: number
}

/** 把后端给的「一个目录一行」拍平结构还原成树；根级那一行单独处理，不进树。 */
export function buildScopeTree(dirs: { dir: string; docs: number; tier: string }[]): ScopeNode[] {
  const roots: ScopeNode[] = []
  const byPath = new Map<string, ScopeNode>()

  const ensure = (path: string, tier: string): ScopeNode => {
    const hit = byPath.get(path)
    if (hit) return hit
    const parts = path.split('/')
    const node: ScopeNode = {
      name: parts[parts.length - 1],
      path,
      docs: 0,
      tier,
      children: [],
      total: 0,
    }
    byPath.set(path, node)
    if (parts.length === 1) roots.push(node)
    else ensure(parts.slice(0, -1).join('/'), tier).children.push(node)
    return node
  }

  for (const item of dirs) {
    if (item.dir === ROOT) continue
    const node = ensure(item.dir, item.tier)
    node.docs = item.docs
    node.tier = item.tier
  }

  const finish = (nodes: ScopeNode[]): number => {
    nodes.sort((a, b) => a.name.localeCompare(b.name))
    let sum = 0
    for (const n of nodes) {
      n.total = n.docs + finish(n.children)
      sum += n.total
    }
    return sum
  }
  finish(roots)
  return roots
}
