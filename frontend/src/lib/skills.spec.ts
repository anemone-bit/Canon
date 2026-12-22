import { describe, expect, it } from 'vitest'

import type { SkillInstallState } from '../types'
import {
  SKILL_STATUS_LABEL,
  UPLOAD_SKIP_DIRS,
  actionLabel,
  composePrompt,
  connectDefault,
  fileTree,
  filterSkills,
  folderPayload,
  needsCanonWarning,
  skillsBadge,
} from './skills'

const state = (over: Partial<SkillInstallState> = {}): SkillInstallState => ({
  installed: null,
  skipped: null,
  action: 'none',
  target: null,
  withdrawn_note: null,
  changes_since: [],
  ...over,
})

describe('connectDefault', () => {
  it('近期没接过才默认勾上「顺带接入」', () => {
    expect(connectDefault(false)).toBe(true)
    expect(connectDefault(true)).toBe(false)
  })
})

describe('composePrompt', () => {
  it('没有接入段：安装提示词原样', () => {
    expect(composePrompt(null, 'INSTALL')).toBe('INSTALL')
    expect(composePrompt('', 'INSTALL')).toBe('INSTALL')
  })

  it('有接入段：先接入、再装技能，两部分按顺序', () => {
    const text = composePrompt('CONNECT', 'INSTALL')
    expect(text).toBe(
      '下面两部分请按顺序做：先做第一部分（接入 canon），再做第二部分（装技能）。\n\n' +
        '# 第一部分：接入 canon\n\nCONNECT\n\n# 第二部分：装技能\n\nINSTALL',
    )
    expect(text.indexOf('第一部分：')).toBeLessThan(text.indexOf('第二部分：'))
  })
})

describe('actionLabel：七种情形', () => {
  it('update：你装的 → 最新', () => {
    expect(actionLabel(state({ installed: '1.0.0', action: 'update', target: '1.1.0' }), '1.1.0')).toBe(
      '你装的 1.0.0 → 最新 1.1.0',
    )
  })

  it('update 而装的那版已被撤回：仍是升级提示（撤回原因由详情页另说）', () => {
    const s = state({ installed: '1.0.0', action: 'update', target: '1.1.0', withdrawn_note: '有 bug' })
    expect(actionLabel(s, '1.1.0')).toBe('你装的 1.0.0 → 最新 1.1.0')
  })

  it('跳过了最新版（action none，skipped 在，latest 比装的大）：标「已跳过」', () => {
    const s = state({ installed: '1.0.0', skipped: '1.1.0', action: 'none' })
    expect(actionLabel(s, '1.1.0')).toBe('你装的 1.0.0 → 最新 1.1.0（已跳过）')
    // 版本号按数字比，不按字典序：1.10.0 > 1.9.0
    expect(actionLabel(state({ installed: '1.9.0', skipped: '1.10.0' }), '1.10.0')).toBe(
      '你装的 1.9.0 → 最新 1.10.0（已跳过）',
    )
  })

  it('跳过过、但已经装到最新：什么都不说', () => {
    expect(actionLabel(state({ installed: '1.1.0', skipped: '1.1.0' }), '1.1.0')).toBeNull()
  })

  it('rollback：已撤回，建议回到 target', () => {
    const s = state({ installed: '1.1.0', action: 'rollback', target: '1.0.0', withdrawn_note: '有 bug' })
    expect(actionLabel(s, '1.0.0')).toBe('你装的 1.1.0 已撤回，建议回到 1.0.0')
  })

  it('withdrawn：只告知', () => {
    expect(actionLabel(state({ installed: '1.1.0', action: 'withdrawn' }), null)).toBe('你装的 1.1.0 已撤回')
  })

  it('unlisted：未上架', () => {
    expect(actionLabel(state({ installed: 'x', action: 'unlisted', target: '1.0.0' }), '1.0.0')).toBe(
      '你装的 x 未上架',
    )
  })

  it('archived：已下架', () => {
    expect(actionLabel(state({ installed: '1.0.0', action: 'archived' }), '1.0.0')).toBe('已下架')
  })

  it('install / 没装过 / 未跳过的 none / unknown：没有标签', () => {
    expect(actionLabel(state({ action: 'install', target: '1.0.0' }), '1.0.0')).toBeNull()
    expect(actionLabel(state({ installed: '1.0.0' }), '1.0.0')).toBeNull()
    expect(actionLabel(state({ action: 'unknown' }), null)).toBeNull()
  })
})

describe('skillsBadge', () => {
  const sess = (is_admin: boolean, updates: number, pending_review: number) => ({
    is_admin,
    skills: { enabled: true, updates, pending_review },
  })

  it('admin：可更新 + 待审，读屏说两半', () => {
    expect(skillsBadge(sess(true, 2, 1))).toEqual({ count: 3, hint: '2 个技能可更新、1 个待审' })
  })

  it('非 admin：不算待审（即便字段里有数）', () => {
    expect(skillsBadge(sess(false, 2, 1))).toEqual({ count: 2, hint: '2 个技能可更新' })
  })

  it('为 0 的那半句不说', () => {
    expect(skillsBadge(sess(true, 0, 4))).toEqual({ count: 4, hint: '4 个待审' })
    expect(skillsBadge(sess(true, 3, 0))).toEqual({ count: 3, hint: '3 个技能可更新' })
  })

  it('全 0、没有会话、没有技能字段：0 与空说法', () => {
    expect(skillsBadge(sess(true, 0, 0))).toEqual({ count: 0, hint: '' })
    expect(skillsBadge(null)).toEqual({ count: 0, hint: '' })
    expect(skillsBadge({ is_admin: true })).toEqual({ count: 0, hint: '' })
  })
})

describe('filterSkills', () => {
  const items = [
    { name: 'my-kb', description: '知识库读写' },
    { name: 'my-tester', description: 'Verify Beta API' },
    { name: 'tracker', description: '管 Tracker 工单' },
  ]

  it('名字或说明包含，大小写不敏感', () => {
    expect(filterSkills(items, 'MY').map((i) => i.name)).toEqual(['my-kb', 'my-tester'])
    expect(filterSkills(items, 'beta api').map((i) => i.name)).toEqual(['my-tester'])
    expect(filterSkills(items, '知识库').map((i) => i.name)).toEqual(['my-kb'])
  })

  it('空串或只有空白：全部', () => {
    expect(filterSkills(items, '')).toHaveLength(3)
    expect(filterSkills(items, '  ')).toHaveLength(3)
  })

  it('没有命中：空数组', () => {
    expect(filterSkills(items, 'zzz')).toEqual([])
  })
})

describe('needsCanonWarning', () => {
  it('选中的里有要用 canon 的、又没勾「顺带接入」才提示', () => {
    expect(needsCanonWarning([{ needs_canon: true }, { needs_canon: false }], false)).toBe(true)
    expect(needsCanonWarning([{ needs_canon: true }], true)).toBe(false)
    expect(needsCanonWarning([{ needs_canon: false }], false)).toBe(false)
    expect(needsCanonWarning([], false)).toBe(false)
  })
})

describe('folderPayload', () => {
  const f = (path: string) => ({ path, file: new File(['x'], path.split('/').pop() ?? path) })

  it('常量与约定一致', () => {
    expect(UPLOAD_SKIP_DIRS).toEqual(['.git', '.venv', 'node_modules', '__pycache__', '.pytest_cache'])
  })

  it('任一段路径在跳过名单里就不传：.venv/x、a/node_modules/b；其余保留并数出跳过了几个', () => {
    const out = folderPayload([
      f('SKILL.md'),
      f('.venv/x'),
      f('a/node_modules/b'),
      f('scripts/run.py'),
      f('scripts/__pycache__/run.pyc'),
      f('.git/HEAD'),
    ])
    expect(out.kept.map((k) => k.path)).toEqual(['SKILL.md', 'scripts/run.py'])
    expect(out.skipped).toBe(4)
  })

  it('目录名不分大小写：Node_Modules、.VENV、.Git 也跳过', () => {
    const out = folderPayload([f('Node_Modules/a.js'), f('x/.VENV/y'), f('.Git/HEAD'), f('SKILL.md')])
    expect(out.kept.map((k) => k.path)).toEqual(['SKILL.md'])
    expect(out.skipped).toBe(3)
  })

  it('名字只是带着这几个词、不是整段相等的，不算', () => {
    const out = folderPayload([f('my.venv/a'), f('node_modules_notes.md')])
    expect(out.kept).toHaveLength(2)
    expect(out.skipped).toBe(0)
  })
})

describe('fileTree', () => {
  it('嵌套成树：目录在前、文件在后，各自按名字排；path 是从根起的完整路径', () => {
    const tree = fileTree(['SKILL.md', 'scripts/run.py', 'scripts/lib/util.py', 'references/a.md'])
    expect(tree.map((n) => n.name)).toEqual(['references', 'scripts', 'SKILL.md'])
    const scripts = tree[1]
    expect(scripts.path).toBe('scripts')
    expect(scripts.children.map((n) => [n.name, n.path])).toEqual([
      ['lib', 'scripts/lib'],
      ['run.py', 'scripts/run.py'],
    ])
    expect(scripts.children[0].children.map((n) => n.path)).toEqual(['scripts/lib/util.py'])
    expect(tree[2].children).toEqual([])
  })

  it('标记只落在文件上；removed 的文件不在新版里，也要画出来', () => {
    const tree = fileTree(['SKILL.md', 'scripts/run.py', 'scripts/new.py'], {
      added: ['scripts/new.py'],
      modified: ['SKILL.md'],
      removed: ['scripts/old.py'],
    })
    const scripts = tree.find((n) => n.name === 'scripts')!
    expect(scripts.mark).toBeUndefined()
    expect(scripts.children.map((n) => [n.name, n.mark])).toEqual([
      ['new.py', 'added'],
      ['old.py', 'removed'],
      ['run.py', undefined],
    ])
    expect(tree.find((n) => n.name === 'SKILL.md')!.mark).toBe('modified')
  })

  it('没有标记参数、空列表：不抛', () => {
    expect(fileTree([])).toEqual([])
    expect(fileTree(['a.md'])[0].mark).toBeUndefined()
  })
})

describe('SKILL_STATUS_LABEL', () => {
  it('每个状态都有中文说法：yanked 是 admin 撤回已上架的，withdrawn 是上传者撤回待审的', () => {
    expect(SKILL_STATUS_LABEL).toEqual({
      draft: '草稿',
      pending: '待审',
      listed: '已上架',
      rejected: '被驳回',
      withdrawn: '已撤回待审',
      yanked: '已撤回',
      expired: '已作废',
    })
  })
})
