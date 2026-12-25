import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { DocDetail, DocSummary, RelatedDocs } from '../types'

const doc = vi.hoisted(() => vi.fn())
const related = vi.hoisted(() => vi.fn())
const docContributions = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, doc, related, docContributions } }
})

import { useAgent } from '../stores/agent'
import { useSession } from '../stores/session'
import type { Session } from '../types'
import DocView from './DocView.vue'

/**
 * 文档页。DocView 从前没有自己的 spec：给右栏的关联补 tabpanel 配对、
 * 加手机操作栏与弹层，都在这里钉。
 */
const Blank = defineComponent({ render: () => h('div') })

function summary(basename: string, title = basename): DocSummary {
  return {
    basename,
    title,
    zone: 'llm',
    service: null,
    provenance: {
      layer: 'kb',
      verified: false,
      path: `llm/${basename}.md`,
      evidence: null,
      baseline_date: null,
      updated: '2026-08-28',
      commit_sha: null,
      stale: false,
    },
  }
}

function detail(): DocDetail {
  return {
    ...summary('account', 'account 服务档案'),
    service: 'account',
    frontmatter: {},
    body: '',
    html: '<h1>account 服务档案</h1><h2 id="api">API 面</h2><p>正文一</p><h2 id="db">库表</h2><p>正文二</p>',
    sections: [
      { heading: 'account 服务档案', level: 1, line: 1, anchor: 'account-服务档案' },
      { heading: 'API 面', level: 2, line: 3, anchor: 'api' },
      { heading: '库表', level: 2, line: 5, anchor: 'db' },
    ],
    broken_links: [],
  }
}

function relatedDocs(): RelatedDocs {
  return {
    basename: 'account',
    backlinks: [summary('crm'), summary('finance')],
    outgoing: [summary('ekyc')],
    siblings: [],
  }
}

let wrapper: VueWrapper | null = null

async function mountDoc(path = '/doc/account') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/doc/:basename(.*)', name: 'doc', component: Blank },
      { path: '/service/:name', name: 'service', component: Blank },
      { path: '/graph', name: 'graph', component: Blank },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(DocView, { attachTo: document.body, global: { plugins: [router] } })
  await flushPromises()
  return { wrapper, router }
}

const tabNamed = (w: VueWrapper, label: string) =>
  w.findAll('[role="tab"]').find((t) => t.text().startsWith(label))!

beforeAll(() => {
  // jsdom 没实现 <dialog> 的模态行为（同 AskDialog.spec）
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

beforeEach(() => {
  setActivePinia(createPinia())
  doc.mockReset().mockResolvedValue(detail())
  related.mockReset().mockResolvedValue(relatedDocs())
  docContributions.mockReset().mockResolvedValue({ basename: 'account', can_write: false, items: [] })
})

afterEach(() => {
  window.getSelection()?.removeAllRanges()
  wrapper?.unmount()
  wrapper = null
})

describe('带小节的链接', () => {
  const HEADING = '错误码（对外）、`重试` 说明'
  const ANCHOR = '错误码对外重试-说明'

  beforeEach(() => {
    const d = detail()
    d.html += `<h2 id="${ANCHOR}">错误码</h2>`
    d.sections.push({ heading: HEADING, level: 2, line: 7, anchor: ANCHOR })
    doc.mockResolvedValue(d)
  })

  it('问答出处的 # 后面是标题原文：换成正文里真正的锚点（不添一条历史），查询串留着', async () => {
    const { router } = await mountDoc(`/doc/account?from=ask#${encodeURIComponent('错误码（对外）、重试 说明')}`)
    expect(router.currentRoute.value.hash).toBe(`#${ANCHOR}`)
    expect(router.currentRoute.value.query).toEqual({ from: 'ask' })
    expect(router.currentRoute.value.params.basename).toBe('account')
  })

  it('停在本篇时再点一条出处（只换 #）也对得上', async () => {
    const { router } = await mountDoc()
    await router.push({ path: '/doc/account', hash: `#${HEADING}` })
    await flushPromises()
    expect(router.currentRoute.value.hash).toBe(`#${ANCHOR}`)
  })

  it('本来就是锚点、或者没有这一节：地址不动', async () => {
    const { router } = await mountDoc('/doc/account#db')
    expect(router.currentRoute.value.hash).toBe('#db')
    await router.push({ path: '/doc/account', hash: '#没有这一节' })
    await flushPromises()
    expect(router.currentRoute.value.hash).toBe('#没有这一节')
  })
})

describe('文档页右栏的关联', () => {
  it('关联三页签与面板配对：面板是 tabpanel，被当前页签标注；切到「出链」跟着换', async () => {
    const { wrapper } = await mountDoc()
    const panel = wrapper.get('#doc-related-list')
    expect(panel.attributes('role')).toBe('tabpanel')
    const backlinks = tabNamed(wrapper, '反链')
    expect(backlinks.attributes('aria-controls')).toBe('doc-related-list')
    expect(panel.attributes('aria-labelledby')).toBe(backlinks.attributes('id'))
    const outgoing = tabNamed(wrapper, '出链')
    await outgoing.trigger('click')
    expect(panel.attributes('aria-labelledby')).toBe(outgoing.attributes('id'))
    expect(panel.text()).toContain('ekyc')
  })
})

describe('文档页手机版式', () => {
  const bar = (w: VueWrapper) => w.get('nav.docbar')
  const barButton = (w: VueWrapper, text: string) => bar(w).findAll('button').find((b) => b.text().startsWith(text))!

  it('底部操作栏三键：大纲 / 反链 N / 问这篇', async () => {
    const { wrapper } = await mountDoc()
    expect(bar(wrapper).attributes('aria-label')).toBe('本篇')
    expect(bar(wrapper).findAll('button').map((b) => b.text())).toEqual(['大纲', '反链 2', '问这篇'])
  })

  it('点「大纲」：右栏变成大纲弹层（dialog、aria-modal），焦点落在「关闭」；Esc 收起、焦点回到「大纲」', async () => {
    const { wrapper } = await mountDoc()
    const outlineBtn = barButton(wrapper, '大纲')
    ;(outlineBtn.element as HTMLElement).focus()
    await outlineBtn.trigger('click')
    await flushPromises()
    const rail = wrapper.get('aside.rail')
    expect(rail.classes()).toEqual(expect.arrayContaining(['sheet', 'sheet-outline']))
    const dialog = rail.get('.railbody')
    expect(dialog.attributes('role')).toBe('dialog')
    expect(dialog.attributes('aria-modal')).toBe('true')
    expect(dialog.attributes('aria-label')).toBe('大纲')
    expect(document.activeElement).toBe(rail.get('.sheethead button').element)
    expect(wrapper.find('.sheetscrim').exists()).toBe(true)

    await rail.trigger('keydown', { key: 'Escape' })
    await flushPromises()
    expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
    expect(wrapper.find('.sheetscrim').exists()).toBe(false)
    expect(document.activeElement).toBe(outlineBtn.element)
  })

  it('弹层里点大纲的一节：链接还是 #锚点（照常跳），弹层收起；焦点不抢回「大纲」键，交给片段导航（Review Focus）', async () => {
    const { wrapper } = await mountDoc()
    const outlineBtn = barButton(wrapper, '大纲')
    ;(outlineBtn.element as HTMLElement).focus()
    await outlineBtn.trigger('click')
    await flushPromises()
    const link = wrapper.findAll('.outline a').find((a) => a.text() === '库表')!
    expect(link.attributes('href')).toBe('#db')
    await link.trigger('click')
    await flushPromises()
    expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
    // 片段导航自己会把顺序导航的起点挪到那一节；这里还焦点的话，下一次 Tab 又从底栏开始
    expect(document.activeElement).not.toBe(outlineBtn.element)
  })

  it('点「反链 N」：关联弹层、页签切回反链；点遮罩收起', async () => {
    const { wrapper } = await mountDoc()
    await tabNamed(wrapper, '出链').trigger('click')
    await barButton(wrapper, '反链').trigger('click')
    await flushPromises()
    const rail = wrapper.get('aside.rail')
    expect(rail.classes()).toContain('sheet-related')
    expect(rail.get('.railbody').attributes('aria-label')).toBe('关联')
    expect(tabNamed(wrapper, '反链').attributes('aria-selected')).toBe('true')
    await wrapper.get('.sheetscrim').trigger('click')
    expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
  })

  it('「问这篇」打开问答抽屉；手机上元信息行的「N 条反链」不跳锚点，改开关联弹层', async () => {
    const { wrapper } = await mountDoc()
    await barButton(wrapper, '问这篇').trigger('click')
    expect(useAgent().drawerOpen).toBe(true)

    const original = window.matchMedia
    window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia
    const chip = wrapper.findAll('.meta a').find((a) => a.text().includes('条反链'))!
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    chip.element.dispatchEvent(click)
    await flushPromises()
    window.matchMedia = original
    expect(click.defaultPrevented).toBe(true)
    expect(wrapper.get('aside.rail').classes()).toContain('sheet-related')
  })

  it('点了弹层里不可聚焦的地方（焦点落到 body）：Tab 拉回弹层里，Esc 照样收起', async () => {
    const { wrapper } = await mountDoc()
    await barButton(wrapper, '大纲').trigger('click')
    await flushPromises()
    ;(document.activeElement as HTMLElement).blur()
    const tab = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    document.body.dispatchEvent(tab)
    expect(tab.defaultPrevented).toBe(true)
    expect(wrapper.get('aside.rail').element.contains(document.activeElement)).toBe(true)
    ;(document.activeElement as HTMLElement).blur()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await flushPromises()
    expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
  })
})

describe('文档页弹层的收尾', () => {
  const barButton = (w: VueWrapper, text: string) =>
    w.get('nav.docbar').findAll('button').find((b) => b.text().startsWith(text))!

  it('弹层开着时窗口拉宽过 900px：弹层收起、aria-modal 没了，不还焦点', async () => {
    const listeners: Array<(e: { matches: boolean }) => void> = []
    const original = window.matchMedia
    window.matchMedia = vi.fn().mockReturnValue({
      matches: false,
      addEventListener: (_: string, fn: (e: { matches: boolean }) => void) => listeners.push(fn),
      removeEventListener: vi.fn(),
    }) as unknown as typeof window.matchMedia
    try {
      const { wrapper } = await mountDoc()
      await barButton(wrapper, '大纲').trigger('click')
      await flushPromises()
      expect(wrapper.get('.railbody').attributes('aria-modal')).toBe('true')
      listeners.forEach((fn) => fn({ matches: true }))
      await flushPromises()
      expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
      expect(wrapper.get('.railbody').attributes('aria-modal')).toBeUndefined()
      expect(wrapper.find('.sheetscrim').exists()).toBe(false)
    } finally {
      window.matchMedia = original
    }
  })

  it('打开者是 <body>（Safari 点按不聚焦）：关上时焦点落在对应的操作栏键', async () => {
    const { wrapper } = await mountDoc()
    ;(document.activeElement as HTMLElement).blur()
    await barButton(wrapper, '反链').trigger('click')
    await flushPromises()
    await wrapper.get('.sheethead button').trigger('click')
    await flushPromises()
    expect(document.activeElement).toBe(barButton(wrapper, '反链').element)
  })

  it('问答抽屉开着时 Esc 只收弹层，抽屉不动', async () => {
    const { wrapper } = await mountDoc()
    useAgent().drawerOpen = true
    await barButton(wrapper, '大纲').trigger('click')
    await flushPromises()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true }))
    await flushPromises()
    expect(wrapper.get('aside.rail').classes()).not.toContain('sheet')
    expect(useAgent().drawerOpen).toBe(true)
  })
})

describe('划词反馈', () => {
  function signIn(on: boolean) {
    useSession().session = {
      user_id: 'lisi',
      roles: ['dev'],
      scopes: [],
      is_admin: false,
      index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
      stale_days: 90,
      llm_ready: false,
      writeback: { enabled: on, ready: true, reason: null },
    } satisfies Session
  }

  /** 选中一段并等一帧：DocView 把 selectionchange 合并到下一帧才算。等的办法与它一致。 */
  async function selectIn(el: Element) {
    const range = document.createRange()
    range.selectNodeContents(el)
    const sel = window.getSelection()!
    sel.removeAllRanges()
    sel.addRange(range)
    document.dispatchEvent(new Event('selectionchange'))
    await new Promise<void>((resolve) =>
      typeof window.requestAnimationFrame === 'function'
        ? window.requestAnimationFrame(() => resolve())
        : window.setTimeout(resolve, 16),
    )
  }

  it('写回开着：拉这篇未关闭的贡献；正文里选中一段浮出「反馈这段」，点了打开对话框并预填引文与小节', async () => {
    signIn(true)
    const { wrapper } = await mountDoc()
    expect(docContributions).toHaveBeenCalledWith('account')
    await selectIn(wrapper.findAll('.doc-body p')[1].element)
    await flushPromises()
    const pick = wrapper.get('button.pickbtn')
    expect(pick.text()).toBe('反馈这段')
    await pick.trigger('click')
    await flushPromises()
    const dialog = wrapper.get('dialog.cdlg')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    expect(dialog.get('blockquote').text()).toBe('正文二')
    expect(dialog.get('.quote figcaption').text()).toContain('库表')
    expect(wrapper.find('button.pickbtn').exists()).toBe(false)
  })

  it('选区落在页头标题上（正文外面）：不浮按钮（Review Focus）', async () => {
    signIn(true)
    const { wrapper } = await mountDoc()
    await selectIn(wrapper.get('h1.doc-title').element)
    await flushPromises()
    expect(wrapper.find('button.pickbtn').exists()).toBe(false)
  })

  it('写回关着：选中也不浮按钮、不挂对话框、不去拉贡献', async () => {
    signIn(false)
    const { wrapper } = await mountDoc()
    await selectIn(wrapper.findAll('.doc-body p')[1].element)
    await flushPromises()
    expect(wrapper.find('button.pickbtn').exists()).toBe(false)
    expect(wrapper.find('dialog.cdlg').exists()).toBe(false)
    expect(docContributions).not.toHaveBeenCalled()
  })

  it('按 Esc 收起浮钮（选区留着）', async () => {
    signIn(true)
    const { wrapper } = await mountDoc()
    await selectIn(wrapper.findAll('.doc-body p')[0].element)
    await flushPromises()
    expect(wrapper.find('button.pickbtn').exists()).toBe(true)
    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(wrapper.find('button.pickbtn').exists()).toBe(false)
    expect(window.getSelection()?.isCollapsed).toBe(false)
  })
})
