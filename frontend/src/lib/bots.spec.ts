import { describe, expect, it } from 'vitest'

import { ApiError, NotFound } from '../api'
import type { BotChat, BotItem, RoleGrant, RolesPayload } from '../types'
import {
  DELETE_WARNING,
  GROUP_WARNING,
  IDLE_MAX,
  IDLE_MIN,
  NAME_MISSING_HINT,
  PLATFORM_LABEL,
  SETUP_STEPS,
  TEXT_MAX,
  canReconnect,
  changed,
  chatLabel,
  failText,
  formOf,
  idleProblem,
  listNote,
  liveRoles,
  missingText,
  monthDay,
  nameProblem,
  optionsProblem,
  rowBadge,
  statusLabel,
  statusLine,
  statusTone,
  switchOff,
  textProblem,
  userLabel,
  wildcardRoles,
} from './bots'

function bot(over: Partial<BotItem> = {}): BotItem {
  return {
    id: 1,
    name: '客服助手',
    platform: 'lark',
    app_id: 'cli_a1b2c3d4',
    has_secret: true,
    roles: ['dev', 'support'],
    dead_roles: [],
    enabled: true,
    group_enabled: false,
    link_sources: true,
    status: { state: 'connected', reason: '', since: '2026-12-09T10:21:00+08:00' },
    keep_context: false,
    idle_minutes: 30,
    help_text: '',
    extra_prompt: '',
    visible_docs: 214,
    pending_chats: 0,
    ...over,
  }
}

function grant(role: string, allow: string[]): RoleGrant {
  return { role, label: '', builtin: true, allow, deny: [], doc_count: 10, unrestricted: allow.includes('*'), users: 0 }
}

function chat(over: Partial<BotChat> = {}): BotChat {
  return {
    chat_id: 'oc_0123456789abcdef',
    name: '运营日常群',
    status: 'allowed',
    asked_by: '张三',
    first_at: '2026-12-01T09:00:00+08:00',
    last_at: '2026-12-08T18:30:00+08:00',
    ...over,
  }
}

describe('平台与状态的文案', () => {
  it('PLATFORM_LABEL：Lark 国际版 / 飞书', () => {
    expect(PLATFORM_LABEL).toEqual({ lark: 'Lark 国际版', feishu: '飞书' })
  })

  it('statusLabel：五个状态各一句', () => {
    expect(statusLabel('off')).toBe('未运行')
    expect(statusLabel('disabled')).toBe('已停用')
    expect(statusLabel('connecting')).toBe('连接中')
    expect(statusLabel('connected')).toBe('已连接')
    expect(statusLabel('error')).toBe('连接失败')
  })

  it('statusTone：connected ok；off、disabled muted；connecting warn；error bad', () => {
    expect(statusTone('connected')).toBe('ok')
    expect(statusTone('off')).toBe('muted')
    expect(statusTone('disabled')).toBe('muted')
    expect(statusTone('connecting')).toBe('warn')
    expect(statusTone('error')).toBe('bad')
  })

  it('statusLine：已连接带「MM-DD HH:MM 起」，连接失败带原因，其余就是状态名', () => {
    expect(statusLine({ state: 'connected', reason: '', since: '2026-12-09T10:21:00+08:00' })).toBe('已连接 · 12-09 10:21 起')
    expect(statusLine({ state: 'error', reason: 'App ID 或 Secret 不对', since: null })).toBe('连接失败：App ID 或 Secret 不对')
    expect(statusLine({ state: 'connecting', reason: '', since: null })).toBe('连接中')
    expect(statusLine({ state: 'disabled', reason: '', since: null })).toBe('已停用')
    expect(statusLine({ state: 'off', reason: '', since: null })).toBe('未运行')
  })

  it('statusLine：没有 since（或读不懂）的已连接不写「起」；连接失败没有原因就只写「连接失败」', () => {
    expect(statusLine({ state: 'connected', reason: '', since: null })).toBe('已连接')
    expect(statusLine({ state: 'connected', reason: '', since: 'yesterday' })).toBe('已连接')
    expect(statusLine({ state: 'error', reason: '', since: null })).toBe('连接失败')
  })

  it('statusLine：已连接而带着一句说明（比如没取到机器人自己的 open_id）时，说明接在后面', () => {
    const reason = '没取到机器人自己的 open_id，群里暂时不可用'
    expect(statusLine({ state: 'connected', reason, since: '2026-12-09T10:21:00+08:00' })).toBe(`已连接 · 12-09 10:21 起；${reason}`)
    expect(statusLine({ state: 'connected', reason, since: null })).toBe(`已连接；${reason}`)
  })

  it('canReconnect：只有 connected / connecting / error 时能重连', () => {
    expect(canReconnect('connected')).toBe(true)
    expect(canReconnect('connecting')).toBe(true)
    expect(canReconnect('error')).toBe(true)
    expect(canReconnect('off')).toBe(false)
    expect(canReconnect('disabled')).toBe(false)
  })

  it('monthDay：取 ISO 串的月-日；读不懂的是空串', () => {
    expect(monthDay('2026-12-09T10:21:00+08:00')).toBe('12-09')
    expect(monthDay('')).toBe('')
    expect(monthDay('nope')).toBe('')
  })
})

describe('列表与名字', () => {
  it('listNote：平台 · 活角色；活角色一个不剩时「还没配置可见范围」', () => {
    expect(listNote(bot())).toBe('Lark · dev、support')
    expect(listNote(bot({ platform: 'feishu', roles: ['ops'] }))).toBe('飞书 · ops')
    expect(listNote(bot({ roles: ['gone'], dead_roles: ['gone'] }))).toBe('还没配置可见范围')
    expect(listNote(bot({ roles: [], dead_roles: [] }))).toBe('还没配置可见范围')
  })

  it('listNote：已删的角色不写进去，只写活的', () => {
    expect(listNote(bot({ roles: ['gone', 'support'], dead_roles: ['gone'] }))).toBe('Lark · support')
  })

  it('liveRoles：roles 去掉 dead_roles，顺序不动', () => {
    expect(liveRoles(bot({ roles: ['a', 'gone', 'b'], dead_roles: ['gone'] }))).toEqual(['a', 'b'])
    expect(liveRoles(bot())).toEqual(['dev', 'support'])
  })

  it('userLabel：有名字用名字，没有就「…」加 open_id 末 4 位', () => {
    expect(userLabel({ open_id: 'ou_abcdef3f9a', name: '' })).toBe('…3f9a')
    expect(userLabel({ open_id: 'ou_abcdef3f9a', name: '张三' })).toBe('张三')
    expect(userLabel({ open_id: 'ab', name: '' })).toBe('…ab')
  })

  it('chatLabel：群名，没有就「群 …」加 chat_id 末 6 位；待开通的后面接「 · 谁 MM-DD @ 过」', () => {
    expect(chatLabel(chat())).toBe('运营日常群')
    expect(chatLabel(chat({ name: '' }))).toBe('群 …abcdef')
    expect(chatLabel(chat({ status: 'pending' }))).toBe('运营日常群 · 张三 12-08 @ 过')
    expect(chatLabel(chat({ status: 'pending', name: '' }))).toBe('群 …abcdef · 张三 12-08 @ 过')
    expect(chatLabel(chat({ status: 'pending', asked_by: '' }))).toBe('运营日常群 · 12-08 @ 过')
  })

  it('chatLabel：asked_by 是 open_id（没取到姓名时后端存的就是它）时用尾巴写法，不把整串摆出来', () => {
    expect(chatLabel(chat({ status: 'pending', asked_by: 'ou_bbbbbbbb9f3a' }))).toBe('运营日常群 · …9f3a 12-08 @ 过')
    expect(chatLabel(chat({ status: 'pending', name: '', asked_by: 'ou_bbbbbbbb9f3a' }))).toBe('群 …abcdef · …9f3a 12-08 @ 过')
    // 名字恰好以 ou 开头但不是 ou_：照原样
    expect(chatLabel(chat({ status: 'pending', asked_by: 'Ouyang' }))).toBe('运营日常群 · Ouyang 12-08 @ 过')
  })

  it('rowBadge：停用标「已停用」、连接失败标「连接失败」，其余没有徽标；停用压过连接失败', () => {
    expect(rowBadge(bot())).toBeNull()
    expect(rowBadge(bot({ status: { state: 'connecting', reason: '', since: null } }))).toBeNull()
    expect(rowBadge(bot({ enabled: false, status: { state: 'disabled', reason: '', since: null } }))).toEqual({
      text: '已停用',
      tone: 'unknown',
    })
    expect(rowBadge(bot({ status: { state: 'error', reason: 'x', since: null } }))).toEqual({ text: '连接失败', tone: 'bad' })
    expect(rowBadge(bot({ enabled: false, status: { state: 'error', reason: 'x', since: null } }))?.text).toBe('已停用')
  })
})

describe('nameProblem：与后端 NAME_RE 同一条', () => {
  it('空、太长、含空白 / 冒号 / 逗号 / 斜杠 → 一句话', () => {
    expect(nameProblem('')).not.toBeNull()
    expect(nameProblem('   ')).not.toBeNull()
    expect(nameProblem('a b')).not.toBeNull()
    expect(nameProblem('a\tb')).not.toBeNull()
    expect(nameProblem('a:b')).not.toBeNull()
    expect(nameProblem('a,b')).not.toBeNull()
    expect(nameProblem('a/b')).not.toBeNull()
    expect(nameProblem('字'.repeat(31))).not.toBeNull()
  })

  it('合规 → null；正好 30 个字合规；首尾空白后端会去掉，这里也不算错', () => {
    expect(nameProblem('客服知识库助手')).toBeNull()
    expect(nameProblem('字'.repeat(30))).toBeNull()
    expect(nameProblem('  研发助手  ')).toBeNull()
  })

  it('一个字按一个算（不按 UTF-16 的两个单元）', () => {
    expect(nameProblem('😀'.repeat(30))).toBeNull()
    expect(nameProblem('😀'.repeat(31))).not.toBeNull()
  })
})

describe('missingText：功能没生效时顶上那句', () => {
  const state = { enabled: false, runnable: false, missing: ['「机器人问答」开关（系统设置里打开）', '问答模型'], secret_store: true, writeback: true }

  it('缺什么写什么', () => {
    expect(missingText(state)).toBe('机器人功能没生效：缺 「机器人问答」开关（系统设置里打开）、问答模型')
  })

  it('生效了 → null', () => {
    expect(missingText({ ...state, enabled: true, runnable: true, missing: [] })).toBeNull()
  })

  it('没生效却没说缺什么：只说没生效，不写「缺」', () => {
    expect(missingText({ ...state, missing: [] })).toBe('机器人功能没生效')
  })
})

describe('switchOff：「机器人问答」开关关着（提示里要不要带去系统设置的链接）', () => {
  const state = { enabled: false, runnable: false, missing: ['「机器人问答」开关（系统设置里打开）'], secret_store: true, writeback: true }

  it('switch_on 为假 → true', () => {
    expect(switchOff({ ...state, switch_on: false })).toBe(true)
  })

  it('switch_on 为真 → false（比如开关开着、只缺问答模型）', () => {
    expect(switchOff({ ...state, runnable: true, switch_on: true, missing: ['问答模型'] })).toBe(false)
  })

  it('没有 switch_on 这个键（老后端）→ false，不显示链接', () => {
    expect(switchOff(state)).toBe(false)
  })
})

describe('wildcardRoles：names 里放行全库（allow 含 *）的', () => {
  const all: RolesPayload = {
    roles: [grant('admin', ['*']), grant('wide', ['*']), grant('support', ['cs']), grant('dev', ['llm'])],
    protected: ['admin'],
    reserved: { all: '*', root: '.' },
  }

  it('按 names 的顺序挑', () => {
    expect(wildcardRoles(['support', 'wide', 'dev'], all)).toEqual(['wide'])
    expect(wildcardRoles(['wide', 'admin'], all)).toEqual(['wide', 'admin'])
  })

  it('没有 / 角色表里没这个名字 → 空', () => {
    expect(wildcardRoles(['support', 'dev'], all)).toEqual([])
    expect(wildcardRoles(['gone'], all)).toEqual([])
    expect(wildcardRoles([], all)).toEqual([])
  })
})

describe('changed：只带变了的字段', () => {
  it('与 bot 相同的表单 → {}', () => {
    const b = bot()
    expect(changed(b, formOf(b))).toEqual({})
  })

  it('formOf 取 bot 现在的值', () => {
    expect(formOf(bot({ group_enabled: true, link_sources: false }))).toEqual({
      roles: ['dev', 'support'],
      group_enabled: true,
      link_sources: false,
      keep_context: false,
      idle_minutes: 30,
      help_text: '',
      extra_prompt: '',
    })
    expect(formOf(bot({ keep_context: true, idle_minutes: 120, help_text: '先看这里', extra_prompt: '回答最后加「以上」' }))).toMatchObject({
      keep_context: true,
      idle_minutes: 120,
      help_text: '先看这里',
      extra_prompt: '回答最后加「以上」',
    })
  })

  it('changed() 只带变了的四项', () => {
    const b = bot({ keep_context: true, idle_minutes: 120, help_text: '旧帮助', extra_prompt: '旧提示' })
    expect(changed(b, formOf(b))).toEqual({})
    expect(changed(b, { ...formOf(b), keep_context: false })).toEqual({ keep_context: false })
    expect(changed(b, { ...formOf(b), idle_minutes: 60 })).toEqual({ idle_minutes: 60 })
    expect(changed(b, { ...formOf(b), help_text: '新帮助' })).toEqual({ help_text: '新帮助' })
    expect(changed(b, { ...formOf(b), extra_prompt: '' })).toEqual({ extra_prompt: '' })
    // 四项一起改；没动的 roles、开关一个都不带
    expect(
      changed(b, { ...formOf(b), keep_context: false, idle_minutes: 5, help_text: 'a', extra_prompt: 'b' }),
    ).toEqual({ keep_context: false, idle_minutes: 5, help_text: 'a', extra_prompt: 'b' })
    // 改的是别的：四项不跟着出
    const other = changed(b, { ...formOf(b), group_enabled: true })
    expect(other).toEqual({ group_enabled: true })
    expect('keep_context' in other || 'idle_minutes' in other || 'help_text' in other || 'extra_prompt' in other).toBe(false)
  })

  it('只改了角色 → { roles }', () => {
    const b = bot()
    expect(changed(b, { ...formOf(b), roles: ['dev', 'support', 'ops'] })).toEqual({ roles: ['dev', 'support', 'ops'] })
  })

  it('角色只是换了个顺序不算改（后端本来就排序去重）', () => {
    const b = bot()
    expect(changed(b, { ...formOf(b), roles: ['support', 'dev'] })).toEqual({})
  })

  it('只改了开关 → 只带那个开关', () => {
    const b = bot()
    expect(changed(b, { ...formOf(b), group_enabled: true })).toEqual({ group_enabled: true })
    expect(changed(b, { ...formOf(b), link_sources: false })).toEqual({ link_sources: false })
    expect(changed(b, { ...formOf(b), group_enabled: true, link_sources: false })).toEqual({
      group_enabled: true,
      link_sources: false,
    })
  })

  it('有已删的角色时只改开关：不带 roles（后端会拒绝含已删角色的列表）', () => {
    const b = bot({ roles: ['gone', 'support'], dead_roles: ['gone'] })
    const out = changed(b, { ...formOf(b), link_sources: false })
    expect(out).toEqual({ link_sources: false })
    expect('roles' in out).toBe(false)
  })

  it('有已删的角色时改了角色：发出去的列表里不再带已删的', () => {
    const b = bot({ roles: ['gone', 'support'], dead_roles: ['gone'] })
    expect(changed(b, { ...formOf(b), roles: ['gone', 'support', 'dev'] })).toEqual({ roles: ['support', 'dev'] })
    expect(changed(b, { ...formOf(b), roles: ['support'] })).toEqual({ roles: ['support'] })
  })
})

describe('idleProblem / textProblem：与后端 store.py 同一套规则和文案', () => {
  const BAD_IDLE = '闲置时长要是 5 到 10080 之间的整数（分钟）'

  it('上下限与字数上限是后端那几个数', () => {
    expect([IDLE_MIN, IDLE_MAX, TEXT_MAX]).toEqual([5, 10080, 2000])
  })

  it('闲置时长：5 到 10080 之间的整数才行', () => {
    for (const n of [4, 10081, 2.5, 0, -30, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(idleProblem(n)).toBe(BAD_IDLE)
    }
    for (const n of [5, 30, 120, 10080]) expect(idleProblem(n)).toBeNull()
  })

  it('文字：超 2000 个字、含控制字符各一句话，文案带上是哪一段', () => {
    expect(textProblem('帮助文案', 'a'.repeat(2001))).toBe('帮助文案最多 2000 个字')
    expect(textProblem('补充提示词', '字'.repeat(2001))).toBe('补充提示词最多 2000 个字')
    expect(textProblem('帮助文案', 'a'.repeat(2000))).toBeNull()
    expect(textProblem('补充提示词', 'a\u0007b')).toBe('补充提示词不能含控制字符')
    expect(textProblem('帮助文案', 'a\u007fb')).toBe('帮助文案不能含控制字符')
    expect(textProblem('帮助文案', 'a\tb\nc')).toBeNull()
    expect(textProblem('帮助文案', '')).toBeNull()
  })

  it('文字：和后端一样先换行归一、去首尾空白再数；字数按字符（emoji 算一个）', () => {
    expect(textProblem('帮助文案', `  ${'a'.repeat(2000)}  \r\n`)).toBeNull()
    expect(textProblem('帮助文案', `${'a\r\n'.repeat(1000)}`)).toBeNull() // 归一后 1000 个换行 + 1000 个 a，去掉末尾换行后 1999 个
    expect(textProblem('帮助文案', '😀'.repeat(2000))).toBeNull()
    expect(textProblem('帮助文案', '😀'.repeat(2001))).toBe('帮助文案最多 2000 个字')
    // 只剩空白 = 空，不算超
    expect(textProblem('补充提示词', ' \n\t ')).toBeNull()
    // \r 先被归成 \n，不算控制字符
    expect(textProblem('补充提示词', 'a\rb')).toBeNull()
  })

  it('optionsProblem：闲置时长、帮助文案、补充提示词里头一个不合规的；都合规 → null', () => {
    const ok = { idle_minutes: 30, help_text: '', extra_prompt: '' }
    expect(optionsProblem(ok)).toBeNull()
    expect(optionsProblem({ ...ok, idle_minutes: 3, help_text: 'a'.repeat(2001) })).toBe(BAD_IDLE)
    expect(optionsProblem({ ...ok, help_text: 'a'.repeat(2001), extra_prompt: 'a\u0007' })).toBe('帮助文案最多 2000 个字')
    expect(optionsProblem({ ...ok, extra_prompt: 'a\u0007' })).toBe('补充提示词不能含控制字符')
  })

  it('NAME_MISSING_HINT 原话', () => {
    expect(NAME_MISSING_HINT).toBe(
      '没取到姓名：应用可能没开 contact:contact.base:readonly 与 contact:user.base:readonly，或这个人不在通讯录权限范围里（开了并发版之后 1 小时内会补上）',
    )
  })
})

describe('failText：接口失败时给人看的那句', () => {
  it('后端的 detail.reason 原样；连 404 的「不存在」也换成后端更具体的那句', () => {
    expect(failText(new ApiError(422, 'Lark 不认这组凭据：x', { reason: 'Lark 不认这组凭据：x' }))).toBe('Lark 不认这组凭据：x')
    expect(failText(new NotFound({ reason: '没有这个机器人' }))).toBe('没有这个机器人')
  })

  it('没有 reason（detail 是字符串 / 空）：用 ApiError 的 message', () => {
    expect(failText(new ApiError(403, '正在用只读 token', '正在用只读 token'))).toBe('正在用只读 token')
    expect(failText(new NotFound())).toBe('不存在')
    expect(failText(new ApiError(0, '连不上服务器，检查网络后重试。'))).toBe('连不上服务器，检查网络后重试。')
  })

  it('不是 ApiError（程序自己的异常）：用 fallback，不把异常文本糊到界面上', () => {
    expect(failText(new Error('Cannot read properties of undefined'))).toBe('操作失败')
    expect(failText(new TypeError('x'), '添加失败')).toBe('添加失败')
    expect(failText('boom')).toBe('操作失败')
    expect(failText(null)).toBe('操作失败')
  })
})

describe('固定文案', () => {
  it('SETUP_STEPS 六条', () => {
    expect(SETUP_STEPS).toHaveLength(6)
    expect(SETUP_STEPS[0]).toContain('企业自建应用')
    expect(SETUP_STEPS[0]).toContain('open.larksuite.com')
    expect(SETUP_STEPS[0]).toContain('open.feishu.cn')
    expect(SETUP_STEPS[1]).toContain('im:message.p2p_msg:readonly')
    expect(SETUP_STEPS[1]).toContain('im:message:send_as_bot')
    expect(SETUP_STEPS[1]).toContain('cardkit:card:write')
    // 显示姓名要两项权限（API 权限 + 字段权限），缺一项取姓名就报 99991672
    expect(SETUP_STEPS[1]).toContain('contact:contact.base:readonly 与 contact:user.base:readonly 两项')
    expect(SETUP_STEPS[1]).toContain('「通讯录权限范围」')
    expect(SETUP_STEPS[1]).toContain('im:chat:readonly')
    expect(SETUP_STEPS[3]).toContain('长连接')
    expect(SETUP_STEPS[3]).toContain('im.message.receive_v1')
    expect(SETUP_STEPS[3]).toContain('card.action.trigger')
    for (const key of ['new_session', 'report', 'stop', 'compact', 'help']) {
      expect(SETUP_STEPS[4]).toContain(` ${key}`)
    }
    expect(SETUP_STEPS[5]).toContain('可用范围')
    expect(SETUP_STEPS[5]).toMatch(/以后改了权限，也要重新创建版本并发布才生效。$/)
  })

  it('SETUP_STEPS 是纯文字：没有 markdown 的粗体与反引号', () => {
    for (const s of SETUP_STEPS) {
      expect(s).not.toContain('**')
      expect(s).not.toContain('`')
    }
  })

  it('删除与群的提醒原话', () => {
    expect(DELETE_WARNING).toBe('使用者与用量记录会一起删除；只想暂停请用停用')
    expect(GROUP_WARNING).toBe('开了之后回答对群里所有人可见，先确认这些角色的内容贴到群里没问题')
  })
})
