import { RouterLinkStub, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

/** 路由 query 做成可改的：删除与改内容两种表单各测一遍。 */
const route = vi.hoisted(() => ({ query: {} as Record<string, string> }))

const push = vi.hoisted(() => vi.fn())

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push }),
  // 离开前的确认在 ProposeView.leave.spec.ts 里用真路由测
  onBeforeRouteLeave: () => {},
  onBeforeRouteUpdate: () => {},
}))

const propose = vi.hoisted(() => vi.fn())
const docRaw = vi.hoisted(() => vi.fn())
const saveDoc = vi.hoisted(() => vi.fn())
const nav = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      propose,
      docRaw,
      saveDoc,
      nav,
      proposableZones: vi.fn().mockResolvedValue({
        zones: ['business_documentation', 'docs/apis', '.'],
        zone_dirs: { business_documentation: [], 'docs/apis': ['shop'], '.': [] },
        zone_roots: { business_documentation: 'business_documentation', 'docs/apis': 'docs/apis', '.': '' },
        zone_required: { business_documentation: ['updated'], 'docs/apis': ['updated', 'service'], '.': [] },
      }),
      doc: vi.fn().mockResolvedValue({
        title: '要删的',
        zone: 'business_documentation',
        provenance: { path: '要删的.md' },
      }),
    },
  }
})

import { ApiError } from '../api'
import { useSession } from '../stores/session'
import ProposeView from './ProposeView.vue'

const STUBS = { global: { stubs: { RouterLink: RouterLinkStub } } }

const GATE_BLOCKED = new ApiError(422, '有闸门没过', {
  gate_report: [{ gate: 'inbound_links', ok: false, level: 'error', message: '会断 2 处链' }],
})

beforeEach(() => {
  setActivePinia(createPinia())
  route.query = { basename: '要删的', kind: 'delete' }
  propose.mockReset()
  docRaw.mockReset()
  saveDoc.mockReset().mockResolvedValue({ commit: 'c0ffee', pushed: true, files: [{ path: 'a.md', basename: 'account', op: 'edit', version: 'v2' }] })
  nav.mockReset().mockResolvedValue({ docs: [] })
  push.mockReset().mockResolvedValue(undefined)
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: true,
  } as never
})

describe('提案表单：闸门覆盖', () => {
  it('被闸门拦下后勾了覆盖，重交必须真的把 override_gates 发出去', async () => {
    // 第一次提交撞闸门，第二次放行——正是截图里那个操作序列
    propose.mockRejectedValueOnce(GATE_BLOCKED).mockResolvedValue({ id: 9 })

    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()

    await wrapper.find('textarea').setValue('过时了，删')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(propose).toHaveBeenCalledTimes(1)
    expect(wrapper.text()).toContain('inbound_links')

    // 勾上「直接执行」与「覆盖被拦下的闸门」再交一次
    const boxes = wrapper.findAll('input[type="checkbox"]')
    expect(boxes.length).toBe(2)
    await boxes[0].setValue(true)
    await boxes[1].setValue(true)
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(propose).toHaveBeenCalledTimes(2)
    const second = propose.mock.calls[1][0]
    expect(second.apply).toBe(true)
    expect(second.override_gates).toBe(true)
  })
})

describe('提交失败：出错条滚进视野', () => {
  it('从吸顶右栏提交失败时，页顶的出错条被滚到视野里', async () => {
    const scrollIntoView = vi.fn()
    Element.prototype.scrollIntoView = scrollIntoView
    propose.mockRejectedValue(GATE_BLOCKED)
    const wrapper = mount(ProposeView, { ...STUBS, attachTo: document.body })
    await flushPromises()
    await wrapper.find('textarea').setValue('过时了，删')
    await wrapper.find('form').trigger('submit')
    await flushPromises()
    const bar = wrapper.get('[role="alert"]').element
    expect(scrollIntoView).toHaveBeenCalledWith({ block: 'start' })
    expect(scrollIntoView.mock.contexts[0]).toBe(bar)
    wrapper.unmount()
    // @ts-expect-error 还原：jsdom 本无此方法
    delete Element.prototype.scrollIntoView
  })
})

describe('改内容与新建：直接保存', () => {
  const RAW = '---\nservice: account\n---\n正文'

  async function openEdit() {
    route.query = { basename: 'account', kind: 'edit' }
    docRaw.mockResolvedValue({ basename: 'account', path: 'llm/services/account.md', version: 'v1', raw: RAW })
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    return wrapper
  }

  it('改一篇：原文进左边的编辑器、带行号；什么都不用填就能保存，带上打开时的版本，然后回到那一篇', async () => {
    const wrapper = await openEdit()
    expect(wrapper.get('form').classes()).toContain('split')
    expect(wrapper.findAll('.editor .no').map((n) => n.text())).toEqual(['1', '2', '3', '4'])
    expect(wrapper.get('aside button[type="submit"]').text()).toBe('保存')
    expect(wrapper.getComponent(RouterLinkStub).props('to')).toBe('/doc/account')

    await wrapper.get('.editor textarea').setValue(`${RAW}\n补一段`)
    await wrapper.get('form').trigger('submit')
    await flushPromises()

    expect(saveDoc).toHaveBeenCalledWith({
      basename: 'account', base_version: 'v1', content: `${RAW}\n补一段`, message: '', sources: [],
    })
    expect(propose).not.toHaveBeenCalled()
    expect(push).toHaveBeenCalledWith('/doc/account')
    expect(nav).toHaveBeenCalled()
  })

  it('说明与依据填了就带上', async () => {
    const wrapper = await openEdit()
    await wrapper.get('#p-why').setValue('补一条接口')
    await wrapper.get('.evidence input').setValue('src/a.py:1')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(saveDoc.mock.calls[0][0]).toMatchObject({
      message: '补一条接口', sources: [{ kind: 'source', value: 'src/a.py:1' }],
    })
  })

  it('别人先改过：原话进出错条，不跳走，写的东西还在', async () => {
    const wrapper = await openEdit()
    saveDoc.mockRejectedValue(new ApiError(409, '打开之后有人改过', { reason: '打开之后有人改过', code: 'conflict' }))
    await wrapper.get('.editor textarea').setValue('我写的')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe('打开之后有人改过')
    expect(push).not.toHaveBeenCalled()
    expect((wrapper.get('.editor textarea').element as HTMLTextAreaElement).value).toBe('我写的')
  })

  it('规则没过：列出是哪几条；admin 勾了覆盖再保存，走提案那一条直接执行', async () => {
    const wrapper = await openEdit()
    expect(wrapper.find('.adminbox').exists()).toBe(false)
    saveDoc.mockRejectedValue(new ApiError(422, '缺：updated', {
      reason: '缺：updated',
      gate_report: [{ path: 'a.md', results: [{ gate: 'frontmatter_fields', ok: false, level: 'error', message: '缺：updated' }] }],
    }))
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('.gatecard').text()).toContain('缺：updated')

    propose.mockResolvedValue({ id: 5, commit_sha: 'abc' })
    await wrapper.get('.adminbox input[type="checkbox"]').setValue(true)
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(saveDoc).toHaveBeenCalledTimes(1)
    expect(propose.mock.calls[0][0]).toMatchObject({
      kind: 'edit', apply: true, override_gates: true, base_version: 'v1',
    })
    expect(propose.mock.calls[0][0].rationale).not.toBe('')
    expect(propose.mock.calls[0][0].evidence).toHaveLength(1)
    // 直接执行的已经落库：侧栏清单跟着变
    expect(nav).toHaveBeenCalledOnce()
  })

  it('从某个目录新建：落点选好，必填字段写好（日期是今天）；没动过正文时换分区跟着换', async () => {
    route.query = { kind: 'create', dir: 'docs/apis/shop' }
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    const zone = wrapper.get<HTMLSelectElement>('.landing select')
    expect(zone.element.value).toBe('docs/apis')
    expect(wrapper.get<HTMLInputElement>('.landing input[list]').element.value).toBe('shop')
    const editor = wrapper.get<HTMLTextAreaElement>('.editor textarea')
    expect(editor.element.value).toMatch(/^---\ntitle:\nupdated: \d{4}-\d\d-\d\d\nservice:\n---\n/)

    await zone.setValue('business_documentation')
    expect(editor.element.value).not.toContain('service')
    await editor.setValue('写了一点')
    await zone.setValue('docs/apis')
    expect(editor.element.value).toBe('写了一点')

    await wrapper.get('.landing input:not([list])').setValue('下单.md')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(saveDoc.mock.calls[0][0]).toMatchObject({ directory: 'docs/apis/shop', filename: '下单.md', content: '写了一点' })
  })

  it('没有声明过的目录也能往里新建：落在根级分区下的那个目录', async () => {
    route.query = { kind: 'create', dir: 'scratch/x' }
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    expect(wrapper.get<HTMLSelectElement>('.landing select').element.value).toBe('.')
    expect(wrapper.get('.path').text()).toContain('scratch/x/')
  })
})

describe('删除：单栏', () => {
  it('删除没有正文与落点：单栏，整页收成 640 居中（不是只收表单、在宽页面里靠左）', async () => {
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    expect(wrapper.get('form').classes()).not.toContain('split')
    expect(wrapper.find('.editor').exists()).toBe(false)
    expect(wrapper.get('.proposepage').classes()).toContain('narrow')
  })
})

describe('提案表单', () => {
  function asWriter() {
    useSession().session = {
      user_id: 'lisi',
      roles: ['dev'],
      scopes: [],
      is_admin: false,
      index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
      stale_days: 90,
      llm_ready: false,
      writeback: { enabled: true, ready: true, reason: null },
      can_write_any: true,
    } as never
  }

  it('没有写权限的人：不给表单，指去「反馈问题」；也不去拉原文', async () => {
    asWriter()
    useSession().session!.can_write_any = false
    route.query = { basename: 'account', kind: 'edit' }
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    expect(wrapper.find('form').exists()).toBe(false)
    expect(wrapper.get('.notice.redirect').text()).toContain('反馈问题')
    expect(docRaw).not.toHaveBeenCalled()
  })

  it('不是 admin 也能直接保存', async () => {
    asWriter()
    route.query = { basename: 'account', kind: 'edit' }
    docRaw.mockResolvedValue({ basename: 'account', path: 'a.md', version: 'v1', raw: '正文' })
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(saveDoc).toHaveBeenCalledTimes(1)
  })

  it('移动：多一个「改名时一起改写指向它的链接」，勾了就发 rewrite_links: true', async () => {
    asWriter()
    route.query = { basename: '要删的', kind: 'move' }
    propose.mockResolvedValue({ id: 21 })
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    const rewrite = wrapper.get('.rewrite input[type="checkbox"]')
    expect(wrapper.get('.rewrite').text()).toContain('改名时一起改写指向它的链接')
    await rewrite.setValue(true)
    await wrapper.get('aside textarea').setValue('名字和内容对不上')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(propose.mock.calls[0][0]).toMatchObject({ kind: 'move', rewrite_links: true })
  })

  it('删除：不带 rewrite_links 勾选；提交成功后去我的贡献里这份提案的详情', async () => {
    asWriter()
    propose.mockResolvedValue({ id: 22 })
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    expect(wrapper.find('.rewrite').exists()).toBe(false)
    await wrapper.get('textarea').setValue('早就没人用了')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(propose.mock.calls[0][0]).toMatchObject({ kind: 'delete', rewrite_links: false })
    // 还在等人审，库里没变
    expect(nav).not.toHaveBeenCalled()
    expect(push).toHaveBeenCalledWith({ name: 'my-proposal', params: { id: '22' } })
  })

  it('勾了改写反链、反链里有我不能写的文档：后端 403 `{reason}` 的原话进出错条，不跳走', async () => {
    asWriter()
    route.query = { basename: '要删的', kind: 'move' }
    const said = '要改写的反链里有你不能写的文档：crm-Bar——请找管理员处理'
    propose.mockRejectedValue(new ApiError(403, said, { reason: said }))
    const wrapper = mount(ProposeView, STUBS)
    await flushPromises()
    await wrapper.get('.rewrite input[type="checkbox"]').setValue(true)
    await wrapper.get('aside textarea').setValue('改名')
    await wrapper.get('form').trigger('submit')
    await flushPromises()
    expect(wrapper.get('[role="alert"]').text()).toBe(said)
    expect(push).not.toHaveBeenCalled()
  })
})
