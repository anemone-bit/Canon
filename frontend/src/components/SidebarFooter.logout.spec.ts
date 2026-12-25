import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { RouterView } from 'vue-router'

const logout = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())
const saveDoc = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      logout,
      session,
      saveDoc,
      authMethods: vi.fn(async () => ({ password: true, lark: false, self_provision: false })),
      proposableZones: vi.fn(async () => ({ zones: ['docs'], zone_dirs: { docs: [] }, zone_roots: { docs: 'docs' } })),
      doc: vi.fn(async (basename: string) => ({ title: basename, zone: 'docs', provenance: { path: `docs/${basename}.md` } })),
      docRaw: vi.fn(async (basename: string) => ({ basename, path: `docs/${basename}.md`, version: 'v1', raw: '原来的正文\n' })),
    },
  }
})

// 后退会等内容出来再滚，等得比用例长：环境拆掉之后它还在找 window
vi.mock('../lib/scrollAfterLoad', () => ({ scrollAfterLoad: async () => false }))

import { ApiError, OFFLINE_MESSAGE } from '../api'
import { ChatStore } from '../lib/chatStore'
import { findDraft, saveDraft } from '../lib/draft'
import { router } from '../router'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import SidebarFooter from './SidebarFooter.vue'

const EDIT = '/propose?basename=支付接口&kind=edit'
const ME = {
  user_id: 'zhangsan', roles: ['dev'], scopes: [], is_admin: false, can_write_any: true, stale_days: 90, llm_ready: true,
  index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
  writeback: { enabled: true, ready: true, reason: null },
}
/** 像 App.vue 那样：登录页自己占满一屏，别的页面旁边有「登出」。 */
const Shell = defineComponent({
  setup: () => () => [router.currentRoute.value.meta.anon ? null : h(SidebarFooter), h(RouterView)],
})

let host: VueWrapper
const at = () => decodeURIComponent(router.currentRoute.value.fullPath)
const editor = () => host.get<HTMLTextAreaElement>('.editor textarea')
const button = (label: string) => host.findAll('dialog button').find((b) => b.text() === label)!
const chats = () => new ChatStore('zhangsan').list()

async function clickLogout() {
  await host.get('button[aria-label="登出"]').trigger('click')
  await vi.dynamicImportSettled()
  await flushPromises()
}

beforeEach(async () => {
  localStorage.clear()
  sessionStorage.clear()
  const pinia = createPinia()
  setActivePinia(pinia)
  logout.mockReset().mockResolvedValue(undefined)
  window.scrollTo = (() => {}) as typeof window.scrollTo
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false }

  session.mockReset().mockResolvedValue(ME)
  saveDoc.mockReset()
  useSession().adopt(ME)
  const chat = new ChatStore('zhangsan').create()
  chat.messages.push({ role: 'user', content: '问过的事' })
  new ChatStore('zhangsan').save(chat)

  await router.push(EDIT)
  host = mount(Shell, { global: { plugins: [pinia, router] }, attachTo: document.body })
  await flushPromises()
})
afterEach(() => host.unmount())

describe('编辑器里有没保存的字时登出', () => {
  it('先问一句；选留下：没登出，字、问答历史都在', async () => {
    await editor().setValue('改到一半')
    await clickLogout()
    expect(host.get('dialog[open]').text()).toContain('改动还没保存')
    // 登出会把底稿清掉：不能说回来还能接着改
    expect(host.get('dialog[open]').text()).toContain('离开就找不回来了')
    expect(button('离开').classes()).toContain('danger')
    expect(logout).not.toHaveBeenCalled()
    window.dispatchEvent(new Event('pagehide'))
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改到一半')

    await button('留下').trigger('click')
    await flushPromises()
    expect(at()).toBe(EDIT)
    expect(editor().element.value).toBe('改到一半')
    expect(logout).not.toHaveBeenCalled()
    expect(useSession().session?.user_id).toBe('zhangsan')
    expect(chats()).toHaveLength(1)
    expect(useSession().leaving).toBe(false)
  })

  it('选离开：登出，底稿、问答历史一起清掉，停在登录页', async () => {
    await editor().setValue('改到一半')
    await clickLogout()
    await button('离开').trigger('click')
    await vi.waitFor(() => expect(useSession().session).toBeNull())
    await flushPromises()
    expect(at()).toBe('/login')
    expect(logout).toHaveBeenCalledOnce()
    expect(findDraft('zhangsan', 'edit:支付接口')).toBeNull()
    expect(sessionStorage.length).toBe(0)
    expect(chats()).toEqual([])
  })

  it('保存还没返回就登出：也问——没存上的话，底稿已经清了', async () => {
    saveDoc.mockImplementation(() => new Promise(() => {}))
    await editor().setValue('改好了')
    await host.get('form.proposeform').trigger('submit')
    await clickLogout()
    expect(host.get('dialog[open]').text()).toContain('离开就找不回来了')
    expect(logout).not.toHaveBeenCalled()
  })
})

describe('写到一半，写权限被收走了', () => {
  it('表单和问话都收起了：照样走得开，也登得出去；字留着底', async () => {
    await editor().setValue('改到一半')
    session.mockResolvedValue({ ...ME, can_write_any: false })
    void router.push('/review')
    await flushPromises()
    await button('离开').trigger('click')
    await vi.dynamicImportSettled()
    await flushPromises()
    expect(router.currentRoute.value.name).toBe('notfound')
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改到一半')

    await clickLogout()
    await vi.waitFor(() => expect(useSession().session).toBeNull())
    expect(at()).toBe('/login')
  })

  it('人还停在编辑页就登出：没处可问，也登得出去', async () => {
    await editor().setValue('改到一半')
    session.mockResolvedValue({ ...ME, can_write_any: false })
    await useSession().refresh()
    await flushPromises()
    expect(host.find('.proposeform').exists()).toBe(false)
    await clickLogout()
    await vi.waitFor(() => expect(logout).toHaveBeenCalledOnce())
    expect(at()).toBe('/login')
  })
})

describe('登出', () => {
  it('没有没保存的字：不问，直接登出', async () => {
    await clickLogout()
    await vi.waitFor(() => expect(useSession().session).toBeNull())
    expect(host.find('dialog[open]').exists()).toBe(false)
    expect(at()).toBe('/login')
  })

  it('连不上服务器：会话还在，回到原来那一页说一声，什么都不清——不能让人以为已经登出了', async () => {
    logout.mockRejectedValue(new ApiError(0, OFFLINE_MESSAGE))
    await editor().setValue('改到一半')
    await clickLogout()
    await button('离开').trigger('click')
    await vi.waitFor(() => expect(useToast().items.map((t) => t.text)).toEqual([`没能登出：${OFFLINE_MESSAGE}`]))
    await vi.waitFor(() => expect(at()).toBe(EDIT))
    expect(logout).toHaveBeenCalledOnce()
    expect(useSession().session?.user_id).toBe('zhangsan')
    expect(findDraft('zhangsan', 'edit:支付接口')?.content).toBe('改到一半')
    expect(chats()).toHaveLength(1)
  })

  it('升级过的旧标签页，登录页的分块没了：照样登出（lib/staleChunk 会整页加载登录页）', async () => {
    const push = vi.spyOn(router, 'push').mockRejectedValueOnce(new TypeError('Failed to fetch dynamically imported module'))
    await clickLogout()
    push.mockRestore()
    expect(logout).toHaveBeenCalledOnce()
    expect(useSession().session).toBeNull()
    expect(chats()).toEqual([])
    expect(useToast().items).toEqual([])
  })

  describe('登录页正在整页加载，这一页随时没了', () => {
    beforeEach(() => {
      saveDraft('zhangsan', { what: 'edit:退款', base: 'v1', content: '以前写的', previous: null, extra: {} })
      vi.spyOn(router, 'push').mockRejectedValueOnce(new TypeError('Failed to fetch dynamically imported module'))
    })
    afterEach(() => vi.mocked(router.push).mockRestore())

    it('登出还没返回，这一页就没了：问答历史、底稿照样清掉', async () => {
      let done!: () => void
      logout.mockImplementation(() => new Promise<void>((resolve) => (done = resolve)))
      await clickLogout()
      expect(chats()).toHaveLength(1)
      window.dispatchEvent(new Event('pagehide'))
      expect(chats()).toEqual([])
      expect(findDraft('zhangsan', 'edit:退款')).toBeNull()
      // 收尾：不然它挂着的监听会带进下一条用例
      done()
      await flushPromises()
    })

    it('没登出成、这一页还在：什么都不清，之后关掉它也不清', async () => {
      logout.mockRejectedValue(new ApiError(0, OFFLINE_MESSAGE))
      await clickLogout()
      expect(useToast().items.map((t) => t.text)).toEqual([`没能登出：${OFFLINE_MESSAGE}`])
      window.dispatchEvent(new Event('pagehide'))
      expect(chats()).toHaveLength(1)
      expect(findDraft('zhangsan', 'edit:退款')?.content).toBe('以前写的')
    })
  })
})
