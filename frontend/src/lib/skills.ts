/**
 * 技能区的纯函数：提示词合成、状态标签、侧栏角标、过滤、文件夹上传过滤、文件树。
 *
 * 全是没有副作用的小函数：页面（SkillsView、详情、上传、审核）与侧栏共用，单测直接覆盖。
 */
import type { Session, SkillInstallState, SkillVersionStatus } from '../types'

/**
 * 一个版本的状态，给人看的说法。withdrawn 是上传者在待审期间自己撤回的，yanked 是 admin 把已上架的版本撤下来的
 * ；expired 是过期作废的草稿，列表里不显示，这里只为类型完整。
 */
export const SKILL_STATUS_LABEL: Record<SkillVersionStatus, string> = {
  draft: '草稿',
  pending: '待审',
  listed: '已上架',
  rejected: '被驳回',
  withdrawn: '已撤回待审',
  yanked: '已撤回',
  expired: '已作废',
}

/** 「顺带接入 canon」的初值：近期（14 天内）有 token 用过就当接过了，不默认再签一枚。 */
export function connectDefault(connectedHint: boolean): boolean {
  return !connectedHint
}

/**
 * 把「接入 canon」与「装技能」两段提示词合成一份（接入球与技能列表共用同一个口径）。
 * 没有接入段时安装提示词原样；有就按顺序：先接入、再装——技能要用 canon 的，顺序反了装完也跑不起来。
 */
export function composePrompt(connect: string | null, install: string): string {
  if (!connect) return install
  return (
    '下面两部分请按顺序做：先做第一部分（接入 canon），再做第二部分（装技能）。\n\n' +
    `# 第一部分：接入 canon\n\n${connect}\n\n# 第二部分：装技能\n\n${install}`
  )
}

/** 版本号按「主.次.修订」逐段比数字（1.10.0 > 1.9.0）；段数不齐当 0，非数字当 0。 */
function compareVersions(a: string, b: string): number {
  const pa = a.split('.').map((n) => Number.parseInt(n, 10) || 0)
  const pb = b.split('.').map((n) => Number.parseInt(n, 10) || 0)
  for (let i = 0; i < Math.max(pa.length, pb.length); i++) {
    const d = (pa[i] ?? 0) - (pb[i] ?? 0)
    if (d !== 0) return d
  }
  return 0
}

/**
 * 列表与详情页上「我装的」那一句；没有要说的是 null。
 * 各情形只看后端给的 action / installed / skipped / target，不在前端重新判断该不该更新。
 */
export function actionLabel(s: SkillInstallState, latest: string | null): string | null {
  const installed = s.installed
  switch (s.action) {
    case 'update': {
      const newest = latest ?? s.target
      return installed && newest ? `你装的 ${installed} → 最新 ${newest}` : null
    }
    case 'rollback':
      return installed && s.target ? `你装的 ${installed} 已撤回，建议回到 ${s.target}` : null
    case 'withdrawn':
      return installed ? `你装的 ${installed} 已撤回` : null
    case 'unlisted':
      return installed ? `你装的 ${installed} 未上架` : null
    case 'archived':
      return '已下架'
    case 'none':
      // 用户说过「这次不更新」：后端因此给 none，但最新版确实比他装的新，页面上要让他看见这件事。
      if (s.skipped && installed && latest && compareVersions(latest, installed) > 0) {
        return `你装的 ${installed} → 最新 ${latest}（已跳过）`
      }
      return null
    default:
      return null
  }
}

/** 侧栏「技能」的角标：我的可更新数 +（admin）待审数；读屏说两半，为 0 的那半不说。 */
export function skillsBadge(s: Pick<Session, 'skills' | 'is_admin'> | null): { count: number; hint: string } {
  const updates = s?.skills?.updates ?? 0
  const pending = s?.is_admin ? (s.skills?.pending_review ?? 0) : 0
  const parts: string[] = []
  if (updates) parts.push(`${updates} 个技能可更新`)
  if (pending) parts.push(`${pending} 个待审`)
  return { count: updates + pending, hint: parts.join('、') }
}

/** 过滤框：名字或说明包含，大小写不敏感；空白当没填。 */
export function filterSkills<T extends { name: string; description: string }>(items: T[], q: string): T[] {
  const needle = q.trim().toLowerCase()
  if (!needle) return items
  return items.filter((i) => i.name.toLowerCase().includes(needle) || i.description.toLowerCase().includes(needle))
}

/** 选中的技能里有要用 canon 的、又没勾「顺带接入」：提醒一句（装了跑不起来）。 */
export function needsCanonWarning(selected: { needs_canon: boolean }[], withConnect: boolean): boolean {
  return !withConnect && selected.some((s) => s.needs_canon)
}

/** 拖文件夹上传时前端先剔掉的目录名：动辄几百 MB，服务端也不要（上限按原始字节卡，413）。 */
export const UPLOAD_SKIP_DIRS: readonly string[] = ['.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache']

/** 任一段路径在 UPLOAD_SKIP_DIRS 里就不上传；返回留下的与被跳过的个数。 */
export function folderPayload(files: { path: string; file: File }[]): {
  kept: { path: string; file: File }[]
  skipped: number
} {
  // 不分大小写：Windows / macOS 上 Node_Modules 与 node_modules 是同一个目录
  const kept = files.filter((f) => !f.path.split('/').some((seg) => UPLOAD_SKIP_DIRS.includes(seg.toLowerCase())))
  return { kept, skipped: files.length - kept.length }
}

/** 字节数给人看：B / KB / MB（文件查看器与上传预检共用）。 */
export function formatSize(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / 1024 / 1024).toFixed(1)} MB`
}

export interface TreeNode {
  name: string
  /** 从技能根起的完整路径（目录也有）。 */
  path: string
  children: TreeNode[]
  /** 只打在文件上：和上一版相比新增 / 改动 / 删除。 */
  mark?: 'added' | 'modified' | 'removed'
}

/**
 * 路径列表 → 目录树（目录在前、文件在后，各自按名字排）。
 * marks 里 removed 的文件不在新版里，也并进来画出来（审核页要看到删了什么）。
 */
export function fileTree(
  paths: string[],
  marks?: { added: string[]; modified: string[]; removed: string[] },
): TreeNode[] {
  const markOf = new Map<string, NonNullable<TreeNode['mark']>>()
  for (const p of marks?.added ?? []) markOf.set(p, 'added')
  for (const p of marks?.modified ?? []) markOf.set(p, 'modified')
  for (const p of marks?.removed ?? []) markOf.set(p, 'removed')

  const root: TreeNode = { name: '', path: '', children: [] }
  for (const full of new Set([...paths, ...(marks?.removed ?? [])])) {
    let at = root
    const segs = full.split('/')
    segs.forEach((name, i) => {
      const path = segs.slice(0, i + 1).join('/')
      let node = at.children.find((c) => c.name === name)
      if (!node) {
        node = { name, path, children: [] }
        at.children.push(node)
      }
      at = node
    })
    const mark = markOf.get(full)
    if (mark) at.mark = mark
  }

  const sort = (nodes: TreeNode[]) => {
    nodes.sort((a, b) => {
      const da = a.children.length > 0 ? 0 : 1
      const db = b.children.length > 0 ? 0 : 1
      return da - db || (a.name < b.name ? -1 : a.name > b.name ? 1 : 0)
    })
    nodes.forEach((n) => sort(n.children))
  }
  sort(root.children)
  return root.children
}
