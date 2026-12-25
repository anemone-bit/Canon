import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { RouterView, createMemoryHistory, createRouter } from 'vue-router'
import type { Router } from 'vue-router'

const saveDoc = vi.hoisted(() => vi.fn())
const docRaw = vi.hoisted(() => vi.fn())
const propose = vi.hoisted(() => vi.fn())
const zones = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      saveDoc,
      docRaw,
      propose,
      proposableZones: zones,
      doc: vi.fn(async (basename: string) => ({
        title: basename, zone: 'docs', provenance: { path: `docs/${basename}.md` },
      })),
    },
  }
})

import { ApiError, Unauthorized } from '../api'
import { dropDrafts, findDraft, saveDraft } from '../lib/draft'
import { handleUnauthorized } from '../lib/unauthorized'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import ProposeView from './ProposeView.vue'

const Blank = defineComponent({ render: () => h('div') })
const RAW = '---\ntitle: 支付接口\n---\n原来的正文\n'
const EDIT = '/propose?basename=支付接口&kind=edit'

let router: Router
let host: VueWrapper
const refreshNav = vi.fn()

function signIn(user = 'zhangsan') {
  useSession().session = {
    user_id: user, roles: ['dev'], scopes: [], is_admin: false, can_write_any: true,
    writeback: { enabled: true, ready: true, reason: null }, index: { commit_sha: null },
  } as never
}

async function open(path = EDIT) {
  router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      { path: '/login', name: 'login', component: Blank },
      { path: '/doc/:basename(.*)', component: Blank },
      { path: '/contributions/p/:id', name: 'my-proposal', component: Blank },
      { path: '/propose', component: ProposeView },
    ],
  })
  await router.push(path)
  host = mount(RouterView, { global: { plugins: [router] }, attachTo: document.body })
  await flushPromises()
}

const at = () => router.currentRoute.value.fullPath
const editor = () => host.get<HTMLTextAreaElement>('.editor textarea')
const text = () => editor().element.value
const offer = () => host.find('.draftoffer')
const button = (label: string) => host.findAll('button').find((b) => b.text() === label)!
const save = () => host.get('button[type="submit"]')
const dialog = () => host.find('dialog form')
/** 关标签页、刷新时浏览器问的那一句：拦下来才会弹。 */
function closingTabAsks() {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}
/** 走开；拦下来问的时候也会等住，所以不等它走完。 */
async function go(path: string) {
  void router.push(path)
  await flushPromises()
}

beforeEach(() => {
  sessionStorage.clear()
  setActivePinia(createPinia())
  signIn()
  zones.mockReset().mockResolvedValue({
    zones: ['docs', 'apis'],
    zone_dirs: { docs: [], apis: [] },
    zone_roots: { docs: 'docs', apis: 'apis' },
    zone_required: { docs: [], apis: ['service'] },
  })
  docRaw.mockReset().mockImplementation(async (basename: string) => ({ basename, path: `docs/${basename}.md`, version: 'v1', raw: RAW }))
  saveDoc.mockReset().mockResolvedValue({ commit: 'c0ffee', files: [{ path: 'a.md', basename: '支付接口', op: 'edit', version: 'v2' }] })
  propose.mockReset()
  useNav().refresh = refreshNav.mockReset().mockResolvedValue(undefined)
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }
})

afterEach(() => host?.unmount())

describe('没保存就走：先问一句', () => {
  it('没改过、改了又改回去：不拦，也不留底稿', async () => {
    await open()
    expect(closingTabAsks()).toBe(false)
    await editor().setValue('改了')
    expect(closingTabAsks()).toBe(true)
    await editor().setValue(RAW)
    expect(closingTabAsks()).toBe(false)
    await go('/doc/支付接口')
    expect(dialog().exists()).toBe(false)
    expect(at()).toContain('/doc/')
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
    // 地址变了，但人是走了，不是换了一篇：不再去载入
    expect(zones).toHaveBeenCalledOnce()
  })

  it('改过：站内走开先问；选留下就还在原地、字都在', async () => {
    await open()
    await editor().setValue('改到一半')
    await go('/')
    expect(dialog().text()).toContain('改动还没保存')
    expect(dialog().text()).toContain('关掉标签页或登出就没了')
    await button('留下').trigger('click')
    await flushPromises()
    expect(at()).toContain('/propose')
    expect(text()).toBe('改到一半')
  })

  it('选离开：走得掉，回来能恢复；保存成功之后底稿就没了', async () => {
    await open()
    await editor().setValue('改到一半')
    await host.get('#p-why').setValue('改金额口径')
    await go('/')
    await button('离开').trigger('click')
    await flushPromises()
    expect(at()).toBe('/')

    await go(EDIT)
    expect(offer().text()).toContain('上次没保存的改动还在')
    expect(text()).toBe(RAW)
    // 没定下来之前不让动：改了、存了，底稿就不知道该算谁的
    expect(editor().element.readOnly).toBe(true)
    expect(save().attributes('disabled')).toBeDefined()

    await button('恢复').trigger('click')
    expect(offer().exists()).toBe(false)
    expect(text()).toBe('改到一半')
    expect(host.get<HTMLTextAreaElement>('#p-why').element.value).toBe('改金额口径')
    expect(editor().element.readOnly).toBe(false)

    await host.get('form.proposeform').trigger('submit')
    await flushPromises()
    expect(saveDoc.mock.calls[0][0]).toMatchObject({ content: '改到一半', base_version: 'v1', message: '改金额口径' })
    expect(dialog().exists()).toBe(false)
    expect(at()).toContain('/doc/')
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
    expect(refreshNav).toHaveBeenCalledOnce()
  })

  it('不要了就丢掉：底稿清掉，接着在原文上改', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v1', content: '上次写的', previous: null, extra: {} })
    await open()
    await button('丢掉').trigger('click')
    expect(offer().exists()).toBe(false)
    expect(text()).toBe(RAW)
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
    expect(closingTabAsks()).toBe(false)
  })

  it('底稿和现在的正文一样（那次其实存上了）：不提', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v0', content: RAW, previous: null, extra: {} })
    await open()
    expect(offer().exists()).toBe(false)
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
  })

  it('浏览器不让存：不说「还能接着改」', async () => {
    await open()
    const setItem = vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => { throw new DOMException('满了', 'QuotaExceededError') })
    try {
      await editor().setValue('改到一半')
      await go('/')
      expect(dialog().text()).toContain('离开就找不回来了')
    } finally {
      setItem.mockRestore()
    }
  })
})

describe('登录过期、登出', () => {
  it('保存时登录过期：不拦、不丢字；登录回来能恢复', async () => {
    await open()
    await editor().setValue('写了半小时')
    saveDoc.mockImplementation(async () => {
      handleUnauthorized(router, () => useSession().clear())
      throw new Unauthorized()
    })
    await host.get('form.proposeform').trigger('submit')
    await flushPromises()
    expect(dialog().exists()).toBe(false)
    expect(at()).toContain('/login')
    expect(useToast().items).toEqual([])

    signIn()
    await go(String(router.currentRoute.value.query.next))
    await button('恢复').trigger('click')
    expect(text()).toBe('写了半小时')
  })

  it('换了一个人登录：看不到上一个人的底稿', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v1', content: '张三写的', previous: null, extra: {} })
    signIn('lisi')
    await open()
    expect(offer().exists()).toBe(false)
  })

  it('登出时底稿已经清了：离开编辑页时不再写回去，也不拦', async () => {
    vi.useFakeTimers()
    try {
      await open()
      await editor().setValue('改到一半')
      await vi.advanceTimersByTimeAsync(1000)
      expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改到一半')
      dropDrafts('zhangsan')
      useSession().clear()
      await go('/login')
      expect(at()).toBe('/login')
      expect(sessionStorage.length).toBe(0)
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('回来时这篇已经被别人改过', () => {
  it('编辑器里是最新的，上次写的只读放在旁边对照：不替人合并', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v0', content: '旧版上改的', previous: null, extra: { rationale: '改口径' } })
    await open()
    expect(offer().text()).toContain('被人改过')
    await button('恢复').trigger('click')
    expect(text()).toBe(RAW)
    const mine = host.get<HTMLTextAreaElement>('.previous textarea').element
    expect(mine.value).toBe('旧版上改的')
    expect(mine.readOnly).toBe(true)
    expect(closingTabAsks()).toBe(true)

    await editor().setValue(`${RAW}并回来的一段`)
    await host.get('form.proposeform').trigger('submit')
    await flushPromises()
    expect(saveDoc.mock.calls[0][0]).toMatchObject({ base_version: 'v1', content: `${RAW}并回来的一段` })
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
  })

  it('对照到一半又走开：两份都还在', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v0', content: '旧版上改的', previous: null, extra: {} })
    await open()
    await button('恢复').trigger('click')
    await editor().setValue('并到一半')
    await go('/')
    await button('离开').trigger('click')
    await flushPromises()
    await go(EDIT)
    await button('恢复').trigger('click')
    expect(text()).toBe('并到一半')
    expect(host.get<HTMLTextAreaElement>('.previous textarea').element.value).toBe('旧版上改的')
  })

  it('对照到一半走开，这篇又被人改了一次：两次写的都在，新的在前', async () => {
    saveDraft('zhangsan', { what: 'edit:支付接口', base: 'v0', content: '第一次写的', previous: null, extra: {} })
    await open()
    await button('恢复').trigger('click')
    await editor().setValue('并到一半')
    await go('/')
    await button('离开').trigger('click')
    await flushPromises()
    docRaw.mockResolvedValue({ basename: '支付接口', path: 'docs/支付接口.md', version: 'v2', raw: '又改过的\n' })
    await go(EDIT)
    await button('恢复').trigger('click')
    expect(text()).toBe('又改过的\n')
    expect(host.get<HTMLTextAreaElement>('.previous textarea').element.value).toMatch(/^并到一半\n[^]*\n第一次写的$/)
  })
})

describe('新建', () => {
  it('只有替人起好的开头：不算写过；写了就留底，落点一起恢复', async () => {
    await open('/propose?kind=create&dir=docs/guides')
    expect(closingTabAsks()).toBe(false)
    await host.get('.landing select').setValue('apis')
    expect(text()).toContain('service:')
    expect(closingTabAsks()).toBe(false)

    await editor().setValue('新写的')
    await host.get('.landing input:not([list])').setValue('上手')
    await go('/')
    await button('离开').trigger('click')
    await flushPromises()
    await go('/propose?kind=create&dir=docs/guides')
    await button('恢复').trigger('click')
    await flushPromises()
    expect(text()).toBe('新写的')
    expect(host.get<HTMLSelectElement>('.landing select').element.value).toBe('apis')
    expect(host.get<HTMLInputElement>('.landing input[list]').element.value).toBe('guides')
    expect(host.get<HTMLInputElement>('.landing input:not([list])').element.value).toBe('上手')
  })
})

describe('同一页换了一篇', () => {
  it('从改一篇点到新建：先问；走了之后表单是新的，不带着上一篇的字', async () => {
    await open()
    await editor().setValue('改到一半')
    await host.get('#p-why').setValue('上一篇的说明')
    await go('/propose?kind=create')
    expect(dialog().text()).toContain('改动还没保存')
    await button('离开').trigger('click')
    await flushPromises()
    expect(host.get('h1').text()).toBe('新建文档')
    expect(text()).toBe('---\ntitle:\n---\n\n')
    expect(host.get<HTMLTextAreaElement>('#p-why').element.value).toBe('')
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改到一半')
  })

  it('上一篇的原文晚到：不盖掉这一篇', async () => {
    let late!: (v: unknown) => void
    docRaw.mockImplementationOnce(() => new Promise((resolve) => (late = resolve)))
    await open()
    expect(editor().element.readOnly).toBe(true)
    await go('/propose?basename=退款&kind=edit')
    await editor().setValue('在退款上改的')
    late({ basename: '支付接口', path: 'x', version: 'v9', raw: '晚到的' })
    await flushPromises()
    expect(text()).toBe('在退款上改的')
  })

  it('没载入成功（换过去的那一篇也一样）：说原因，不给保存', async () => {
    await open()
    docRaw.mockRejectedValueOnce(new ApiError(404, '不存在'))
    await go('/propose?basename=没了&kind=edit')
    expect(host.get('[role="alert"]').text()).toBe('不存在')
    expect(save().attributes('disabled')).toBeDefined()
  })
})

describe('保存还没返回就走开了', () => {
  it('不再问；成了只提示、不把人拽回那一篇，底稿清掉', async () => {
    await open()
    await editor().setValue('改好了')
    let done!: (v: unknown) => void
    saveDoc.mockImplementation(() => new Promise((resolve) => (done = resolve)))
    await host.get('form.proposeform').trigger('submit')
    await go('/')
    expect(dialog().exists()).toBe(false)
    expect(at()).toBe('/')
    done({ commit: 'c', files: [{ path: 'a.md', basename: '支付接口', op: 'edit', version: 'v2' }] })
    await flushPromises()
    expect(at()).toBe('/')
    expect(useToast().items.map((t) => t.text)).toEqual(['已保存'])
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
  })

  it('没成：用提示说清是哪一篇，底稿留着', async () => {
    await open()
    await editor().setValue('改好了')
    let fail!: (e: unknown) => void
    saveDoc.mockImplementation(() => new Promise((_, reject) => (fail = reject)))
    await host.get('form.proposeform').trigger('submit')
    await go('/')
    fail(new ApiError(409, '你打开之后，这篇已经被别人改过了'))
    await flushPromises()
    expect(useToast().items.map((t) => t.text)).toEqual(['「支付接口」没保存上：你打开之后，这篇已经被别人改过了'])
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改好了')
  })
})

it('「查看原文」开新标签页：对照着改，不离开编辑器', async () => {
  await open()
  const link = host.findAll('a').find((a) => a.text().includes('查看原文'))!
  expect(link.attributes('target')).toBe('_blank')
  expect(link.attributes('rel')).toContain('noopener')
})
