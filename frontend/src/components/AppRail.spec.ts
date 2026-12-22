import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import { useSession } from '../stores/session'
import type { Session } from '../types'
import AppRail from './AppRail.vue'

const Blank = defineComponent({ render: () => h('div') })
const Footer = defineComponent({ emits: ['unpushed'], render: () => h('footer') })

function signIn(over: Partial<Session> = {}) {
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
    counts: { review: 0, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 },
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountAt(path = '/') {
  const paths = { home: '/', search: '/search', ask: '/ask', graph: '/graph', health: '/health', tokens: '/tokens', contributions: '/contributions', review: '/review' }
  const router = createRouter({
    history: createMemoryHistory(),
    routes: Object.entries(paths).map(([name, p]) => ({ path: p, name, component: Blank })),
  })
  await router.push(path)
  wrapper = mount(AppRail, {
    attachTo: document.body,
    global: { plugins: [router], stubs: { SidebarFooter: Footer } },
  })
  await flushPromises()
  return { w: wrapper, router }
}

const btn = (w: VueWrapper) => w.get('.minebtn')
const pop = (w: VueWrapper) => w.get<HTMLElement>('.minepop').element.style.display

beforeEach(() => {
  setActivePinia(createPinia())
  signIn()
})
afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('图标栏的「我的」', () => {
  it('点开是弹层，里面有不常用的入口；点外面关上', async () => {
    const { w } = await mountAt()
    expect(pop(w)).toBe('none')
    await btn(w).trigger('click')
    expect(pop(w)).toBe('')
    expect(btn(w).attributes('aria-expanded')).toBe('true')
    expect(w.findAll('.minepop a').map((a) => a.attributes('href'))).toEqual(['/tokens', '/contributions', '/review'])
    document.body.click()
    await flushPromises()
    expect(pop(w)).toBe('none')
  })

  it('Esc 关上并把焦点还给「我的」；上面还开着对话框时不管', async () => {
    const { w } = await mountAt()
    await btn(w).trigger('click')
    const dialog = document.createElement('dialog')
    dialog.setAttribute('open', '')
    document.body.appendChild(dialog)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(pop(w)).toBe('')
    dialog.remove()
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(pop(w)).toBe('none')
    expect(document.activeElement).toBe(btn(w).element)
  })

  it('换了页面就关上；停在里面的某一页时「我的」是当前项', async () => {
    const { w, router } = await mountAt()
    await btn(w).trigger('click')
    await router.push('/tokens')
    await flushPromises()
    expect(pop(w)).toBe('none')
    expect(btn(w).classes()).toContain('on')
  })

  it('没什么要看的就不亮点；有待审、写回停了、有提交没推出去就亮，并在名字里说清楚', async () => {
    const { w } = await mountAt()
    expect(btn(w).find('.ndot').exists()).toBe(false)
    expect(btn(w).attributes('aria-label')).toBe('我的')
    signIn({
      counts: { review: 3, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 },
      writeback: { enabled: true, ready: false, reason: '工作树不干净' },
    })
    w.findComponent(Footer).vm.$emit('unpushed', 2)
    await flushPromises()
    expect(btn(w).find('.ndot').exists()).toBe(true)
    expect(btn(w).attributes('aria-label')).toBe('我的，3 条待审、写回暂停、2 个提交未推送')
  })
})
