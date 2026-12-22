import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia } from 'pinia'
import type { Pinia } from 'pinia'
import { afterEach, describe, expect, it } from 'vitest'
import { defineComponent, h, nextTick } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import DocActions from './DocActions.vue'
import { useFeedback } from '../stores/feedback'
import { useSession } from '../stores/session'
import type { Session } from '../types'

const Blank = defineComponent({ render: () => h('div') })
const ON = { enabled: true, ready: true, reason: null }

function session(over: Partial<Session> = {}): Session {
  return {
    user_id: 'lisi',
    roles: ['dev'],
    scopes: [],
    is_admin: false,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 90,
    llm_ready: false,
    writeback: ON,
    can_write_any: false,
    counts: { review: 0, todo: 0, todo_claimed_by_me: 0, mine_unseen: 0 },
    ...over,
  }
}

let wrapper: VueWrapper | null = null

async function mountWith(s: Session, setup?: (pinia: Pinia) => void) {
  const pinia = createPinia()
  useSession(pinia).session = s
  setup?.(pinia)
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      { path: '/graph', name: 'graph', component: Blank },
      { path: '/propose', name: 'propose', component: Blank },
      { path: '/history/:basename(.*)', name: 'history', component: Blank },
    ],
  })
  await router.push('/')
  await router.isReady()
  wrapper = mount(DocActions, {
    props: { basename: 'account' },
    global: { plugins: [pinia, router] },
    attachTo: document.body,
  })
  return { wrapper, pinia }
}

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

const more = (w: VueWrapper) => w.get('button.more')
const items = (w: VueWrapper) => w.findAll('[role="menuitem"]')
async function openMenu(w: VueWrapper) {
  await more(w).trigger('click')
  await flushPromises()
  return items(w)
}
const ADMIN = () => session({ user_id: 'henry', roles: ['admin'], is_admin: true })

describe('文档页顶栏的操作', () => {
  it('看局部关系图指向本篇的局部视图', async () => {
    const { wrapper } = await mountWith(session())
    expect(wrapper.get('a[aria-label="看局部关系图"]').attributes('href')).toBe('/graph?scope=local&key=account')
  })
})

describe('「⋯」里的菜单项', () => {
  it('写回关着：「⋯」照样在，只剩「修改历史」——它是只读的 git 历史，不受开关影响', async () => {
    const { wrapper } = await mountWith(session({ is_admin: true, writeback: { ...ON, enabled: false } }))
    const list = await openMenu(wrapper)
    expect(list.map((i) => i.text())).toEqual(['修改历史'])
    expect(list[0].attributes('href')).toBe('/history/account')
  })

  it('读者：反馈问题、修改历史', async () => {
    const { wrapper } = await mountWith(session())
    expect((await openMenu(wrapper)).map((i) => i.text())).toEqual(['反馈问题', '修改历史'])
  })

  it('写权限者：多出移动 / 改名、删除（提案）；删除是危险样式', async () => {
    const { wrapper } = await mountWith(session({ can_write_any: true }))
    const list = await openMenu(wrapper)
    expect(list.map((i) => i.text())).toEqual(['反馈问题', '修改历史', '移动 / 改名', '删除'])
    expect(list[2].attributes('href')).toContain('kind=move')
    expect(list[3].attributes('href')).toContain('kind=delete')
    expect(list[3].attributes('href')).toContain('basename=account')
    expect(list[3].classes()).toContain('danger')
  })

  it('能写的人顶栏上有「编辑」；读者没有，写回关着也没有', async () => {
    const edit = (w: VueWrapper) => w.find('a[aria-label="编辑"]')
    const { wrapper: writer } = await mountWith(session({ can_write_any: true }))
    expect(edit(writer).attributes('href')).toBe('/propose?basename=account&kind=edit')
    writer.unmount()
    const { wrapper: reader } = await mountWith(session())
    expect(edit(reader).exists()).toBe(false)
    reader.unmount()
    const { wrapper: off } = await mountWith(session({ is_admin: true, writeback: { ...ON, enabled: false } }))
    expect(edit(off).exists()).toBe(false)
  })

  it('能不能写这篇以后端回的 can_write 为准：有别的目录的写权限、这篇不能写，就不画移动 / 删除', async () => {
    const { wrapper } = await mountWith(session({ can_write_any: true }), (pinia) => {
      useFeedback(pinia).docs = { account: { basename: 'account', can_write: false, items: [] } }
    })
    expect((await openMenu(wrapper)).map((i) => i.text())).toEqual(['反馈问题', '修改历史'])
  })

  it('这篇有未关闭的贡献：「⋯」与「反馈问题」都带数，读屏名说清楚', async () => {
    const { wrapper } = await mountWith(session(), (pinia) => {
      useFeedback(pinia).docs = {
        account: {
          basename: 'account',
          items: [
            { id: 1, type: 'error', description: 'a', status: 'pending' },
            { id: 2, type: 'outdated', description: 'b', status: 'todo' },
          ],
        },
      }
    })
    expect(more(wrapper).attributes('aria-label')).toBe('更多操作（本篇 2 条反馈还没处理完）')
    expect(more(wrapper).get('.cnt').text()).toBe('2')
    const list = await openMenu(wrapper)
    expect(list[0].get('.n').text()).toBe('2')
  })

  it('点「反馈问题」：为这篇打开反馈对话框（不带引文时用 10 秒内的选区），菜单收起；对话框关上后焦点回到「⋯」', async () => {
    const { wrapper, pinia } = await mountWith(session())
    const list = await openMenu(wrapper)
    await list[0].trigger('click')
    expect(useFeedback(pinia).request).toEqual({ basename: 'account', prefill: null })
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    // 点的那一项随菜单移除了，焦点没处落（真页面里对话框关上时也一样）：关上后交给「⋯」，不掉到 <body>
    useFeedback(pinia).close()
    await flushPromises()
    expect(document.activeElement).toBe(more(wrapper).element)
  })
})

describe('「⋯」菜单的键盘与收起', () => {
  it('按 Esc 关菜单，焦点回到「⋯」', async () => {
    const { wrapper } = await mountWith(ADMIN())
    await openMenu(wrapper)
    document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    expect(document.activeElement).toBe(more(wrapper).element)
  })

  it('点菜单外面关；点了其中一项就关；换了一篇文档就关', async () => {
    const { wrapper } = await mountWith(ADMIN())
    await openMenu(wrapper)
    document.body.click()
    await nextTick()
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    const list = await openMenu(wrapper)
    await list[1].trigger('click')
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    await openMenu(wrapper)
    await wrapper.setProps({ basename: 'crm' })
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
  })

  it('打开后焦点落在第一项；上下键走、两头绕回，Home / End 到头尾', async () => {
    const { wrapper } = await mountWith(ADMIN())
    const list = await openMenu(wrapper)
    expect(document.activeElement).toBe(list[0].element)
    // 旧 spec 钉过的那句：读屏靠它知道菜单开着
    expect(more(wrapper).attributes('aria-expanded')).toBe('true')
    const menu = wrapper.get('[role="menu"]')
    await menu.trigger('keydown', { key: 'ArrowUp' })
    expect(document.activeElement).toBe(list[3].element)
    await menu.trigger('keydown', { key: 'ArrowDown' })
    expect(document.activeElement).toBe(list[0].element)
    await menu.trigger('keydown', { key: 'End' })
    expect(document.activeElement).toBe(list[3].element)
    await menu.trigger('keydown', { key: 'Home' })
    expect(document.activeElement).toBe(list[0].element)
  })

  it('菜单项不在 Tab 序列里（tabindex=-1）；按 Tab 离开菜单就收起，焦点先还给「⋯」', async () => {
    const { wrapper } = await mountWith(ADMIN())
    const list = await openMenu(wrapper)
    expect(list.every((i) => i.attributes('tabindex') === '-1')).toBe(true)
    await wrapper.get('[role="menu"]').trigger('keydown', { key: 'Tab' })
    expect(wrapper.find('[role="menu"]').exists()).toBe(false)
    expect(document.activeElement).toBe(more(wrapper).element)
  })
})
