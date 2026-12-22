import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h } from 'vue'
import type { Component } from 'vue'
import { createMemoryHistory, createRouter } from 'vue-router'

import AppShell from './AppShell.vue'
import { useToast } from '../stores/toast'
import { useUi } from '../stores/ui'

const Blank = defineComponent({ render: () => h('div') })

/** 导航抽屉里要有真的可聚焦元素：品牌链接、「关闭导航」、最后一颗「登出」——照 AppSidebar 的顺序。 */
const DrawerSidebar = defineComponent({
  emits: ['close'],
  setup(_props, { emit }) {
    return () =>
      h('aside', [
        h('a', { href: '/' }, '首页'),
        h('button', { type: 'button', 'aria-label': '关闭导航', onClick: () => emit('close') }, 'x'),
        h('button', { type: 'button' }, '登出'),
      ])
  },
})

let wrapper: VueWrapper | null = null

/** 路由表里 /ask 带不带 bleed 由 router.spec.ts 查；这里只看 AppShell 认不认这个标记。 */
async function mountAt(
  path: string,
  { attach = false, sidebar }: { attach?: boolean; sidebar?: Component } = {},
) {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', name: 'home', component: Blank },
      { path: '/ask', name: 'ask', component: Blank, meta: { bleed: true } },
      { path: '/doc', name: 'doc', component: Blank, meta: { tree: true } },
    ],
  })
  await router.push(path)
  await router.isReady()
  wrapper = mount(AppShell, {
    // 要测焦点就得挂进 document：游离的节点 focus() 不生效
    attachTo: attach ? document.body : undefined,
    global: {
      plugins: [router],
      // 外壳里的几块各有各的测试；这里只看外壳自己挂的两个类
      stubs: {
        AppRail: true,
        AppSidebar: sidebar ?? true,
        NavSidebar: true,
        TopBar: true,
        AgentDrawer: true,
        ConnectFab: true,
        ToastHost: true,
      },
    },
  })
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  localStorage.clear()
  // jsdom 没有 matchMedia；AppShell 挂载时用它监听「拉宽过桌面断点」（照 HomeView.spec.ts）
  window.matchMedia = vi.fn().mockReturnValue({
    matches: true,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }) as unknown as typeof window.matchMedia
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('外壳：铺满页', () => {
  it('/ask 的内容区带 bleed', async () => {
    const shell = await mountAt('/ask')
    expect(shell.get('main.content').classes()).toContain('bleed')
  })

  it('别的页面不带 bleed，内边距照旧', async () => {
    const shell = await mountAt('/')
    expect(shell.get('main.content').classes()).not.toContain('bleed')
  })

  it('第一个能聚焦的是「跳到正文」：点了焦点落到 main#main，不走 #main 的哈希导航', async () => {
    const shell = await mountAt('/', { attach: true })
    const skip = shell.get('a.skiplink')
    expect(skip.text()).toBe('跳到正文')
    expect(shell.element.querySelector('a[href], button, input')).toBe(skip.element)
    const main = shell.get('main#main')
    // 平时 <main> 不可聚焦：点正文不会把焦点给它、Tab 不会从正文第一项重来
    expect(main.attributes('tabindex')).toBeUndefined()
    const click = new MouseEvent('click', { bubbles: true, cancelable: true })
    skip.element.dispatchEvent(click)
    expect(click.defaultPrevented).toBe(true)
    expect(document.activeElement).toBe(main.element)
    ;(main.element as HTMLElement).blur()
    expect(main.attributes('tabindex')).toBeUndefined()
  })

  it('导航抽屉：打开时焦点进「关闭导航」，Tab 在抽屉里绕圈；Esc 关上后焦点回到打开它的汉堡键', async () => {
    const opener = document.createElement('button')
    document.body.appendChild(opener)
    const shell = await mountAt('/', { attach: true, sidebar: DrawerSidebar })
    opener.focus()
    useUi().openNavDrawer()
    await flushPromises()
    const drawer = shell.get('.navdrawer')
    expect(document.activeElement?.getAttribute('aria-label')).toBe('关闭导航')

    const buttons = drawer.findAll('button')
    const last = buttons[buttons.length - 1].element as HTMLElement
    last.focus()
    await drawer.trigger('keydown', { key: 'Tab' })
    expect(document.activeElement).toBe(drawer.get('a').element)
    await drawer.trigger('keydown', { key: 'Tab', shiftKey: true })
    expect(document.activeElement).toBe(last)

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    await flushPromises()
    expect(shell.find('.navdrawer').exists()).toBe(false)
    expect(document.activeElement).toBe(opener)
    opener.remove()
  })

  it('关上时焦点已经去了别处（抽屉里点了链接、新页面拿走了焦点）：不抢回汉堡键', async () => {
    const opener = document.createElement('button')
    const elsewhere = document.createElement('input')
    document.body.append(opener, elsewhere)
    await mountAt('/', { attach: true, sidebar: DrawerSidebar })
    opener.focus()
    useUi().openNavDrawer()
    await flushPromises()
    elsewhere.focus()
    useUi().closeNavDrawer()
    await flushPromises()
    expect(document.activeElement).toBe(elsewhere)
    opener.remove()
    elsewhere.remove()
  })
})

describe('外壳：纸左边的目录树', () => {
  const tree = (shell: VueWrapper) => shell.get<HTMLElement>('#doctree').element.style.display

  it('只在读文档的页面出现；别的页面藏着但不卸载（展开状态、过滤词都在它里面）', async () => {
    const doc = await mountAt('/doc')
    expect(doc.get('.sheet').classes()).toContain('withtree')
    expect(tree(doc)).toBe('')
    doc.unmount()
    const home = await mountAt('/')
    expect(home.get('.sheet').classes()).not.toContain('withtree')
    expect(tree(home)).toBe('none')
  })

  it('收起来会记住：下次打开文档还是收着的', async () => {
    // stores/ui.ts 在 store 建出来时读这个键；beforeEach 已经换了新的 pinia
    localStorage.setItem('canon.tree', 'closed')
    const shell = await mountAt('/doc')
    expect(tree(shell)).toBe('none')
    useUi().toggleTree()
    await flushPromises()
    expect(tree(shell)).toBe('')
    expect(localStorage.getItem('canon.tree')).toBe('open')
  })
})

describe('外壳：Lark 回跳提示', () => {
  it('<main> 里挂着 LarkReturn：地址栏带 ?lark=taken 回来就弹提示，并只去掉 lark', async () => {
    const shell = await mountAt('/?lark=taken&x=1')
    await flushPromises()
    expect(useToast().items.map((t) => [t.tone, t.text])).toEqual([
      ['bad', '这个 Lark 账号已经绑定了另一个知识库账号；要换绑请找管理员解绑'],
    ])
    expect(shell.vm.$route.query).toEqual({ x: '1' })
  })
})
