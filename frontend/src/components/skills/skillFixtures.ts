/** 技能详情页相关 spec 共用的测试数据（只被 *.spec.ts 引用，不进打包）。 */
import type { SkillCard, SkillDetail, SkillVersionRow } from '../../types'

export function card(over: Partial<SkillCard> = {}): SkillCard {
  return {
    version: '1.1.0',
    changes: '修了一个坑',
    needs_canon: true,
    requires: ['python>=3.10'],
    setup: '复制配置',
    check: 'python bin/x.py',
    user_todo: [],
    recommends: [],
    ...over,
  }
}

export function row(over: Partial<SkillVersionRow> = {}): SkillVersionRow {
  return {
    id: 1,
    version: '1.1.0',
    status: 'listed',
    changes: '修了一个坑',
    uploaded_by: 'lisi',
    uploaded_at: '2026-12-01T10:00:00',
    listed_at: '2026-12-02T11:30:00',
    review_note: null,
    yank_note: null,
    ...over,
  }
}

export function detail(over: Partial<SkillDetail> = {}): SkillDetail {
  return {
    name: 'my-kb',
    owner: 'henry',
    description: '知识库的读写规矩',
    roles: [],
    status: 'active',
    latest: '1.1.0',
    needs_canon: true,
    shown_version: '1.1.0',
    card: card(),
    skill_md_html: '<h2>怎么用</h2><p>先接入 canon。</p>',
    files: [{ path: 'SKILL.md', size: 10, sha256: 'a'.repeat(64) }],
    versions: [
      row({ id: 2, version: '1.1.0' }),
      row({ id: 1, version: '1.0.0', changes: '第一版', listed_at: '2026-11-20T09:00:00' }),
    ],
    install: {
      installed: null,
      skipped: null,
      action: 'install',
      target: '1.1.0',
      withdrawn_note: null,
      changes_since: [],
    },
    can_manage: false,
    ...over,
  }
}
