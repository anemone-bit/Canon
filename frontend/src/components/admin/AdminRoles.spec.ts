import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, ref } from 'vue'

const setRoleScopes = vi.hoisted(() => vi.fn())
const setRoleWriteScopes = vi.hoisted(() => vi.fn())
const createRole = vi.hoisted(() => vi.fn())
const deleteRole = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, setRoleScopes, setRoleWriteScopes, createRole, deleteRole } }
})

import { ApiError } from '../../api'
import { useToast } from '../../stores/toast'
import type { RolesPayload, ScopeDir } from '../../types'
import AdminRoles from './AdminRoles.vue'

const DIRS: ScopeDir[] = [
  { dir: '.', docs: 4, tier: 'L0' },
  { dir: 'llm', docs: 70, tier: 'L1' },
  { dir: 'llm/services', docs: 5, tier: 'L1' },
  { dir: 'program', docs: 10, tier: 'L1' },
  { dir: 'program/databases', docs: 20, tier: 'L2' },
  { dir: 'sensitive', docs: 1, tier: 'L3' },
]

function roles(): RolesPayload {
  return {
    roles: [
      {
        role: 'admin',
        label: '管理员',
        builtin: true,
        allow: ['*'],
        deny: [],
        doc_count: 821,
        unrestricted: true,
        users: 2,
      },
      {
        role: 'dev',
        label: '',
        builtin: true,
        allow: ['llm', 'program'],
        deny: ['program/databases'],
        doc_count: 500,
        unrestricted: false,
        users: 1,
        // write_rules、两串拆开的、不计受保护目录的目录数
        write_rules: [{ prefix: 'llm', allow: true }],
        write_allow: ['llm'],
        write_deny: [],
        write_dir_count: 2,
      },
      {
        role: 'analyst',
        label: '数据分析',
        builtin: false,
        allow: ['llm'],
        deny: [],
        doc_count: 75,
        unrestricted: false,
        users: 0,
        write_rules: [],
        write_allow: [],
        write_deny: [],
        write_dir_count: 0,
      },
    ],
    protected: ['admin'],
    reserved: { all: '*', root: '.' },
  }
}

let refresh: ReturnType<typeof vi.fn>

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [setRoleScopes, setRoleWriteScopes, createRole, deleteRole]) fn.mockReset()
  refresh = vi.fn().mockResolvedValue(undefined)
})

/** 外面套一层替父页面拿着 v-model:selected，和 AdminUsersView 的用法一样。 */
function mountRoles(
  initial: string | null = null,
  {
    dirs = DIRS as ScopeDir[] | null,
    attach = false,
    blocked = [] as string[],
  }: { dirs?: ScopeDir[] | null; attach?: boolean; blocked?: string[] } = {},
) {
  const payload = roles()
  const Host = defineComponent({
    setup() {
      const selected = ref<string | null>(initial)
      return () =>
        h(AdminRoles, {
          roles: payload,
          dirs,
          blocked,
          refresh,
          selected: selected.value,
          'onUpdate:selected': (next: string | null) => {
            selected.value = next
          },
        })
    },
  })
  // 要测焦点就得挂进 document；挂进去的测完自己 unmount
  return mount(Host, { attachTo: attach ? document.body : undefined })
}

const rows = (w: VueWrapper) => w.findAll('.rolerow')
const row = (w: VueWrapper, role: string) => rows(w).find((r) => r.get('.rname').text() === role)!
const detail = (w: VueWrapper) => w.get('.detail')
const treeBox = (w: VueWrapper, name: string) =>
  detail(w)
    .findAll('label.row')
    .find((l) => l.get('.name').text() === name)!
    .get('input')
const detailButton = (w: VueWrapper, text: string) =>
  detail(w)
    .findAll('button')
    .find((b) => b.text() === text)

describe('访问管理 · 角色：主从两栏', () => {
  it('左栏一行一个角色：名字、显示名、人数与篇数；admin 挂「全库放行」，自建的挂「自建」', () => {
    const w = mountRoles()
    expect(rows(w).map((r) => r.get('.rname').text())).toEqual(['admin', 'dev', 'analyst'])
    expect(row(w, 'admin').text()).toContain('全库放行')
    expect(row(w, 'admin').get('.line2').text()).toBe('管理员 · 2 人 · 821 篇')
    // dev：llm 70 + llm/services 5 + program 10；program/databases 扣掉
    expect(row(w, 'dev').get('.line2').text()).toBe('1 人 · 85 篇')
    expect(row(w, 'analyst').text()).toContain('自建')
  })

  it('右栏只放选中的那一个：默认第一个；点左栏换人，右栏跟着换、只有一棵树', async () => {
    const w = mountRoles()
    expect(detail(w).get('h2').text()).toBe('admin')
    expect(row(w, 'admin').attributes('aria-current')).toBe('true')
    await row(w, 'dev').trigger('click')
    expect(detail(w).get('h2').text()).toBe('dev')
    expect(row(w, 'dev').attributes('aria-current')).toBe('true')
    expect(row(w, 'admin').attributes('aria-current')).toBeUndefined()
    expect(w.findAll('.scopetree')).toHaveLength(1)
  })

  it('选中的名字不在列表里（删了、拼错了）：落回第一个，不白屏；实际选中的那个回写给父页面（Review Focus；A-7）', async () => {
    const w = mountRoles('nope')
    await flushPromises()
    expect(detail(w).get('h2').text()).toBe('admin')
    expect(row(w, 'admin').attributes('aria-current')).toBe('true')
    expect(w.findComponent(AdminRoles).props('selected')).toBe('admin')
  })

  it('右栏的目录树默认只列顶层', () => {
    const w = mountRoles('dev')
    expect(detail(w).findAll('label.row .name').map((n) => n.text())).toEqual([
      '根级规则文档',
      'llm',
      'program',
      'sensitive',
    ])
  })

  it('换角色时目录树的展开状态留着：同一个目录上对比两个角色，不必重新点开（A-4）', async () => {
    const w = mountRoles('dev')
    await detail(w)
      .findAll('label.row')
      .find((l) => l.get('.name').text() === 'llm')!
      .get('button.twist')
      .trigger('click')
    expect(detail(w).findAll('label.row .name').map((n) => n.text())).toContain('services')
    await row(w, 'analyst').trigger('click')
    expect(detail(w).get('h2').text()).toBe('analyst')
    expect(detail(w).findAll('label.row .name').map((n) => n.text())).toContain('services')
  })

  it('全库放行的 admin 也能勾掉目录：勾掉 llm 后挂「未保存」、篇数按草稿现算、提示收起；保存发 * + 扣掉', async () => {
    setRoleScopes.mockResolvedValue({ ...roles().roles[0], deny: ['llm'], doc_count: 35, unrestricted: false })
    const w = mountRoles('admin')
    expect(treeBox(w, 'llm').attributes('disabled')).toBeUndefined()
    await treeBox(w, 'llm').trigger('change')
    expect(row(w, 'admin').get('.badge-warn').text()).toBe('未保存')
    // 根级 4 + program 10 + program/databases 20 + sensitive 1；llm（含 services）扣掉
    expect(detail(w).get('.meta').text()).toBe('2 人 · 35 篇 ← 821')
    expect(detail(w).text()).not.toContain('要改成按目录给')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(setRoleScopes).toHaveBeenCalledWith('admin', ['*'], ['llm'])
  })

  it('勾掉再勾回来：草稿等于原样，不算「未保存」，篇数回到后端的数', async () => {
    const w = mountRoles('admin')
    await treeBox(w, 'llm').trigger('change')
    await treeBox(w, 'llm').trigger('change')
    expect(row(w, 'admin').find('.badge-warn').exists()).toBe(false)
    expect(row(w, 'admin').get('.line2').text()).toBe('管理员 · 2 人 · 821 篇')
  })

  it('在 dev 上改出草稿：左栏挂「未保存」、卡头写新旧篇数；换到 analyst 再回来，草稿还在（Review Focus）', async () => {
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
    expect(detail(w).get('.meta').text()).toBe('1 人 · 86 篇 ← 500')
    await row(w, 'analyst').trigger('click')
    expect(row(w, 'dev').find('.badge-warn').exists()).toBe(true)
    expect(row(w, 'analyst').find('.badge-warn').exists()).toBe(false)
    await row(w, 'dev').trigger('click')
    expect((treeBox(w, 'sensitive').element as HTMLInputElement).checked).toBe(true)
  })

  it('保存 analyst 不动 dev 的草稿：dev 仍是「未保存」', async () => {
    setRoleScopes.mockResolvedValue({ ...roles().roles[2], doc_count: 76 })
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    await row(w, 'analyst').trigger('click')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(setRoleScopes).toHaveBeenCalledWith('analyst', ['llm', 'sensitive'], [])
    expect(row(w, 'analyst').find('.badge-warn').exists()).toBe(false)
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
  })

  it('保存在途时又勾了同一个角色：回来只丢发出去的那一份，后来的勾选与「未保存」都留着', async () => {
    let done: (v: unknown) => void = () => {}
    setRoleScopes.mockImplementationOnce(() => new Promise((ok) => (done = ok)))
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    // 请求在途：接着把 llm 勾掉
    await treeBox(w, 'llm').trigger('change')
    done({ ...roles().roles[1], doc_count: 86 })
    await flushPromises()
    expect((treeBox(w, 'llm').element as HTMLInputElement).checked).toBe(false)
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
  })

  it('A 的保存还在途时保存 B：A 先回来，B 的「保存」仍然禁用，不会被 A 的收尾放开', async () => {
    let doneA: (v: unknown) => void = () => {}
    setRoleScopes
      .mockImplementationOnce(() => new Promise((ok) => (doneA = ok)))
      .mockImplementationOnce(() => new Promise(() => {}))
    const w = mountRoles('analyst')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await row(w, 'dev').trigger('click')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    expect(setRoleScopes).toHaveBeenCalledTimes(2)
    doneA({ ...roles().roles[2], doc_count: 76 })
    await flushPromises()
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
  })

  it('保存失败：草稿留着、仍挂「未保存」，报一条 bad 提示', async () => {
    setRoleScopes.mockRejectedValue(new Error('boom'))
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect((treeBox(w, 'sensitive').element as HTMLInputElement).checked).toBe(true)
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([['操作失败', 'bad']])
    expect(refresh).not.toHaveBeenCalled()
  })

  it('保存按 allow / deny 分开发、提示篇数、两边一起重拉；撤销丢掉草稿', async () => {
    setRoleScopes.mockResolvedValue({ ...roles().roles[1], doc_count: 86 })
    const w = mountRoles('dev')
    expect(detailButton(w, '保存')!.attributes('disabled')).toBeDefined()
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(setRoleScopes).toHaveBeenCalledWith('dev', ['llm', 'program', 'sensitive'], ['program/databases'])
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(useToast().items.map((t) => t.text)).toEqual(['dev 现在能看到 86 篇，已对在线用户即时生效'])
    await treeBox(w, 'sensitive').trigger('change')
    expect(row(w, 'dev').find('.badge-warn').exists()).toBe(true)
    await detailButton(w, '撤销')!.trigger('click')
    expect(row(w, 'dev').find('.badge-warn').exists()).toBe(false)
  })

  it('admin 没有删除键；有人挂着的删不掉；删掉没人用的自建角色后落回第一个', async () => {
    deleteRole.mockResolvedValue(undefined)
    const w = mountRoles('admin')
    expect(detailButton(w, '删除')).toBeUndefined()
    await row(w, 'dev').trigger('click')
    expect(detailButton(w, '删除')!.attributes('disabled')).toBeDefined()
    await row(w, 'analyst').trigger('click')
    await detailButton(w, '删除')!.trigger('click')
    await flushPromises()
    expect(deleteRole).toHaveBeenCalledWith('analyst')
    expect(refresh).toHaveBeenCalledTimes(1)
    expect(detail(w).get('h2').text()).toBe('admin')
  })

  it('「新建角色」是左栏顶上的入口：右栏换成表单，输入框都写了 type；建完选中新角色、两边一起重拉', async () => {
    createRole.mockResolvedValue({ ...roles().roles[2], role: 'qa', label: '测试', doc_count: 75 })
    const w = mountRoles('dev')
    await w.get('button.newrole').trigger('click')
    // 不是开关，不带 aria-pressed；表单打开时列表里哪一行都没有 aria-current（A-17）
    expect(w.get('button.newrole').attributes('aria-pressed')).toBeUndefined()
    expect(w.get('button.newrole').classes()).toContain('on')
    expect(row(w, 'dev').attributes('aria-current')).toBeUndefined()
    const form = w.get('.detail form')
    expect(form.get('h2').text()).toBe('新建角色')
    expect(form.findAll('input:not([type])')).toHaveLength(0)
    // 浏览器按 v 标志编译 pattern：类里裸的结尾 - 是语法错误，整条 pattern 会被忽略
    const pattern = form.get('input[placeholder="小写字母开头，如 analyst"]').attributes('pattern')!
    expect(() => new RegExp(pattern, 'v')).not.toThrow()
    expect(form.findAll('label.checkchip').map((l) => l.text().replace(/L\d$/, '').trim())).toEqual([
      'llm',
      'program',
      'sensitive',
    ])
    await form.get('input[placeholder="小写字母开头，如 analyst"]').setValue('qa')
    await form.get('input[placeholder="可空，如 数据分析"]').setValue('测试')
    await form.findAll('label.checkchip')[0].get('input').setValue(true)
    expect(form.findAll('label.checkchip')[0].classes()).toContain('on')
    await form.trigger('submit')
    await flushPromises()
    expect(createRole).toHaveBeenCalledWith({ role: 'qa', label: '测试', allow: ['llm'] })
    expect(refresh).toHaveBeenCalledTimes(1)
    // 建完选中新角色（真实页面里 refresh 之后列表就有它了；这里的 refresh 是替身，只看发出去的值）
    expect(w.findComponent(AdminRoles).emitted('update:selected')).toContainEqual(['qa'])
    expect(w.find('.detail form').exists()).toBe(false)
  })

  it('新建表单点「取消」：右栏回到原来选中的角色，目录树的展开状态也还在', async () => {
    const w = mountRoles('dev')
    await detail(w)
      .findAll('label.row')
      .find((l) => l.get('.name').text() === 'llm')!
      .get('button.twist')
      .trigger('click')
    await w.get('button.newrole').trigger('click')
    await detailButton(w, '取消')!.trigger('click')
    expect(detail(w).get('h2').text()).toBe('dev')
    expect(detail(w).findAll('label.row .name').map((n) => n.text())).toContain('services')
  })

  it('目录树还没拉到（dirs 为 null）：左栏先报后端算好的篇数，不先闪一排「0 篇」', () => {
    const w = mountRoles(null, { dirs: null })
    expect(row(w, 'dev').get('.line2').text()).toBe('1 人 · 500 篇')
    expect(row(w, 'analyst').get('.line2').text()).toBe('数据分析 · 0 人 · 75 篇')
  })

  it('左栏是一组按钮：role="group"、名字「角色」，不再是装着按钮的 <nav>', () => {
    const group = mountRoles().get('.rolelist')
    expect(group.element.tagName).toBe('DIV')
    expect(group.attributes('role')).toBe('group')
    expect(group.attributes('aria-label')).toBe('角色')
  })

  it('点「新建角色」焦点进表单的第一个输入框；「取消」把焦点还给「新建角色」', async () => {
    const w = mountRoles('dev', { attach: true })
    await w.get('button.newrole').trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(w.get('.detail form input').element)
    await detailButton(w, '取消')!.trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(w.get('button.newrole').element)
    w.unmount()
  })

  it('删完、建完：原来那颗键没了，焦点落在左栏某一行，不掉到 <body>', async () => {
    createRole.mockResolvedValue({ ...roles().roles[2], role: 'qa', label: '测试', doc_count: 75 })
    deleteRole.mockResolvedValue(undefined)
    const w = mountRoles('analyst', { attach: true })
    await detailButton(w, '删除')!.trigger('click')
    await flushPromises()
    expect(document.activeElement?.classList.contains('rolerow')).toBe(true)

    await w.get('button.newrole').trigger('click')
    await flushPromises()
    await w.get('.detail form input[placeholder="小写字母开头，如 analyst"]').setValue('qa')
    await w.get('.detail form').trigger('submit')
    await flushPromises()
    expect(document.activeElement?.classList.contains('rolerow')).toBe(true)
    w.unmount()
  })
})

describe('访问管理 · 可写范围', () => {
  const writeTab = (w: VueWrapper) => detail(w).findAll('[role="tab"]').find((t) => t.text() === '可写范围')!
  const writeRows = (w: VueWrapper) => detail(w).findAll('.writetree label.row')
  const writeBox = (w: VueWrapper, name: string) =>
    writeRows(w)
      .find((l) => l.get('.name').text() === name)!
      .get('input')

  it('左栏第三行：没有草稿时用后端的 write_dir_count；admin 没给这个数时写「可写：全部看得见的」', () => {
    const w = mountRoles()
    // dev 看得见 llm、llm/services、program；写规则放行 llm → llm 与 llm/services（后端也是 2）
    expect(row(w, 'dev').get('.line3').text()).toBe('可写 2 个目录')
    expect(row(w, 'admin').get('.line3').text()).toBe('可写：全部看得见的')
    expect(row(w, 'analyst').get('.line3').text()).toBe('可写 0 个目录')
    // 目录树还没拉到、前端算不了：照样是后端的数（它已扣掉受保护目录）
    const early = mountRoles(null, { dirs: null })
    expect(row(early, 'dev').get('.line3').text()).toBe('可写 2 个目录')
  })

  it('切到「可写范围」：页签与面板配对；规格原话的提示；树只列这个角色看得见的目录', async () => {
    const w = mountRoles('dev')
    await writeTab(w).trigger('click')
    expect(writeTab(w).attributes('aria-selected')).toBe('true')
    expect(detail(w).get('[role="tabpanel"]').attributes('aria-labelledby')).toBe(writeTab(w).attributes('id'))
    expect(detail(w).text()).toContain('可写 = 看得见且勾选；能写的人也能审这个目录的贡献与删除 / 移动提案。')
    expect(writeRows(w).map((r) => r.get('.name').text())).toEqual(['llm', 'program'])
  })

  it('勾一个目录：挂「未保存」、左栏数字跟着变；保存只发写规则，不动可见范围', async () => {
    setRoleWriteScopes.mockResolvedValue({})
    const w = mountRoles('dev')
    await writeTab(w).trigger('click')
    await writeBox(w, 'program').trigger('change')
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
    expect(row(w, 'dev').get('.line3').text()).toBe('可写 3 个目录')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(setRoleWriteScopes).toHaveBeenCalledWith('dev', [
      { prefix: 'llm', allow: true },
      { prefix: 'program', allow: true },
    ])
    expect(setRoleScopes).not.toHaveBeenCalled()
    expect(useToast().items.map((t) => t.text)).toEqual(['dev 现在能写 3 个目录'])
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('两套都改了：一次保存都发；撤销两套一起丢', async () => {
    setRoleScopes.mockResolvedValue({ ...roles().roles[1], doc_count: 86 })
    setRoleWriteScopes.mockResolvedValue({})
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    await writeTab(w).trigger('click')
    await writeBox(w, 'program').trigger('change')
    await detailButton(w, '撤销')!.trigger('click')
    expect(row(w, 'dev').find('.badge-warn').exists()).toBe(false)
    await writeBox(w, 'program').trigger('change')
    await detail(w).findAll('[role="tab"]').find((t) => t.text() === '可见范围')!.trigger('click')
    await treeBox(w, 'sensitive').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(setRoleScopes).toHaveBeenCalledTimes(1)
    expect(setRoleWriteScopes).toHaveBeenCalledTimes(1)
  })

  it('admin 角色：不设写规则，一句说明代替树', async () => {
    const w = mountRoles('admin')
    await writeTab(w).trigger('click')
    expect(detail(w).text()).toContain('admin 能写所有看得见的目录，不用单独设。')
    expect(detail(w).find('.writetree').exists()).toBe(false)
  })

  it('这个角色什么都看不见：先去「可见范围」放行（造不出能写但看不见的规则）', async () => {
    const w = mountRoles('analyst')
    // analyst 只放行了 llm：勾掉就什么都看不见
    await treeBox(w, 'llm').trigger('change')
    await writeTab(w).trigger('click')
    expect(detail(w).text()).toContain('这个角色什么都看不见，先在「可见范围」里放行目录。')
    expect(detail(w).find('.writetree').exists()).toBe(false)
  })

  it('换角色时停在同一个页签：方便对比两个角色的可写范围', async () => {
    const w = mountRoles('dev')
    await writeTab(w).trigger('click')
    await row(w, 'analyst').trigger('click')
    expect(writeTab(w).attributes('aria-selected')).toBe('true')
    expect(writeRows(w).map((r) => r.get('.name').text())).toEqual(['llm'])
  })

  it('受保护目录：可写范围树里锁住、标出来；有草稿时现算的数也扣掉它与它下面的目录', async () => {
    // 拿 llm 当「拦着的目录」（真实里是 sensitive 之类）：dev 看得见它、写规则也放行了它，扣没扣看得出来
    const w = mountRoles('dev', { blocked: ['llm'] })
    await writeTab(w).trigger('click')
    const locked = writeRows(w).find((l) => l.get('.name').text() === 'llm')!
    expect((locked.get('input').element as HTMLInputElement).disabled).toBe(true)
    expect((locked.get('input').element as HTMLInputElement).checked).toBe(false)
    expect(locked.text()).toContain('受保护')
    await writeBox(w, 'program').trigger('change')
    // 现算：program 能写；llm 与它下面的 llm/services 被拦着，不算
    expect(row(w, 'dev').get('.line3').text()).toBe('可写 1 个目录')
  })

  it('只读 token 保存（403，detail 是字符串 ADMIN_READ_ONLY）：原话进 bad 提示，两份草稿都留着', async () => {
    const said = '正在用只读 token：管理后台只能查看，改动要用网页登录或可写 token'
    setRoleWriteScopes.mockRejectedValue(new ApiError(403, said, said))
    const w = mountRoles('dev')
    await writeTab(w).trigger('click')
    await writeBox(w, 'program').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([[said, 'bad']])
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
    expect((writeBox(w, 'program').element as HTMLInputElement).checked).toBe(true)
    expect(refresh).not.toHaveBeenCalled()
  })

  it('两套一起存、可见范围存上了而可写范围被拒：存上的照样重拉、丢掉它的草稿，被拒的草稿留着', async () => {
    const said = '正在用只读 token：管理后台只能查看，改动要用网页登录或可写 token'
    setRoleScopes.mockResolvedValue({ ...roles().roles[1], doc_count: 86 })
    setRoleWriteScopes.mockRejectedValue(new ApiError(403, said, said))
    const w = mountRoles('dev')
    await treeBox(w, 'sensitive').trigger('change')
    await writeTab(w).trigger('click')
    await writeBox(w, 'program').trigger('change')
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => [t.text, t.tone])).toEqual([
      ['dev 现在能看到 86 篇，已对在线用户即时生效', 'ok'],
      [said, 'bad'],
    ])
    expect(refresh).toHaveBeenCalledTimes(1)
    // 可写范围那份还没存上：「未保存」留着、勾还在
    expect(row(w, 'dev').get('.badge-warn').text()).toBe('未保存')
    expect((writeBox(w, 'program').element as HTMLInputElement).checked).toBe(true)
    await detailButton(w, '保存')!.trigger('click')
    await flushPromises()
    // 再存一次只发被拒的那份：可见范围的草稿已经丢了
    expect(setRoleScopes).toHaveBeenCalledTimes(1)
    expect(setRoleWriteScopes).toHaveBeenCalledTimes(2)
  })
})
