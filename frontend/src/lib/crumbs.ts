import { dirLabel } from './layout'
import type { NavDoc } from './tree'

export interface Crumb {
  label: string
  /** 没有就是当前页 / 没有去处，画成不可点的文字 */
  to?: string
}

const TITLES: Record<string, string> = {
  home: '首页',
  search: '检索',
  ask: '问答',
  graph: '关系图',
  health: '库健康',
  tokens: 'MCP token',
  contributions: '我的贡献',
  review: '审核台',
  users: '访问管理',
  activity: '使用与审计',
  settings: '系统设置',
  propose: '编辑',
  skills: '技能',
  notfound: '不存在',
}

function param(params: Record<string, unknown>, key: string): string {
  const value = params[key]
  if (typeof value === 'string') return value
  if (Array.isArray(value)) return value.join('/')
  return ''
}

function dirCrumbs(dir: string): Crumb[] {
  if (!dir || dir === '.') return []
  const parts = dir.split('/').filter(Boolean)
  return parts.map((_, i) => {
    const path = parts.slice(0, i + 1).join('/')
    return { label: dirLabel(path), to: `/dir/${path}` }
  })
}

/**
 * 顶栏面包屑。
 *
 * 文档页顺着它的 `dir` 一级级给到 `/dir/<前缀>`。
 * 找不到文档（侧栏清单还没加载完，或者这篇看不到）时退回 basename，不猜目录。
 */
export function crumbsFor(
  name: string | null | undefined,
  params: Record<string, unknown>,
  docs: NavDoc[],
): Crumb[] {
  const home: Crumb = { label: '知识库', to: '/' }

  if (name === 'doc') {
    const basename = param(params, 'basename')
    const doc = docs.find((d) => d.basename === basename)
    if (!doc) return [home, { label: basename }]
    return [home, ...dirCrumbs(doc.dir), { label: doc.title }]
  }

  if (name === 'dir') {
    const parts = dirCrumbs(param(params, 'path'))
    const current = parts.pop()
    return [home, ...parts, ...(current ? [{ label: current.label }] : [])]
  }

  // 审核台的详情：上一级可点回列表。
  if (name === 'review-contribution') return [{ label: '审核台', to: '/review' }, { label: `贡献 #${param(params, 'id')}` }]
  if (name === 'review-proposal') return [{ label: '审核台', to: '/review' }, { label: `提案 #${param(params, 'id')}` }]

  // 我的贡献的详情：上一级可点回列表。
  if (name === 'contribution') return [{ label: '我的贡献', to: '/contributions' }, { label: `#${param(params, 'id')}` }]
  if (name === 'my-proposal') {
    return [{ label: '我的贡献', to: '/contributions' }, { label: `提案 #${param(params, 'id')}` }]
  }

  // 修改历史：跟文档页一样顺着目录给，文档标题链回文档。
  if (name === 'history') {
    const basename = param(params, 'basename')
    const doc = docs.find((d) => d.basename === basename)
    return [
      home,
      ...(doc ? dirCrumbs(doc.dir) : []),
      { label: doc?.title ?? basename, to: `/doc/${basename}` },
      { label: '修改历史' },
    ]
  }

  if (name === 'service') return [{ label: '服务' }, { label: param(params, 'name') }]

  return [{ label: (name && TITLES[name]) || '知识库' }]
}
