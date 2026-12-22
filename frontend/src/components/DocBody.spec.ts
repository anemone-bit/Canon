import { flushPromises, mount } from '@vue/test-utils'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'
import { defineComponent, h } from 'vue'

const copyText = vi.hoisted(() => vi.fn())
vi.mock('../lib/clipboard', () => ({ copyText }))
const mermaidApi = vi.hoisted(() => ({ initialize: vi.fn(), run: vi.fn() }))
vi.mock('mermaid', () => ({ default: mermaidApi }))

import DocBody from './DocBody.vue'

const Blank = defineComponent({ render: () => h('div') })

function makeRouter() {
  return createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/', component: Blank },
      { path: '/doc/:basename(.*)', component: Blank },
      { path: '/asset/:key(.*)', component: Blank },
    ],
  })
}

async function mountWith(html: string) {
  const router = makeRouter()
  await router.push('/')
  await router.isReady()
  const wrapper = mount(DocBody, { props: { html }, global: { plugins: [router] } })
  return { wrapper, router }
}

describe('正文里的链接', () => {
  it('站内 wikilink 走前端路由，不整页刷新', async () => {
    const { wrapper, router } = await mountWith(
      '<p>见 <a class="wikilink" href="/doc/crm-库表结构">crm 库表结构</a></p>',
    )
    const push = vi.spyOn(router, 'push')
    await wrapper.get('a.wikilink').trigger('click')
    expect(push).toHaveBeenCalledWith('/doc/crm-库表结构')
  })

  it('/asset/ 放行，交给浏览器直接下——它不是前端路由的事', async () => {
    const { wrapper, router } = await mountWith('<p><a href="/asset/img/x.png">图</a></p>')
    const push = vi.spyOn(router, 'push')
    await wrapper.get('a').trigger('click')
    expect(push).not.toHaveBeenCalled()
  })

  it('断链是 span 不是 a，点它什么都不该发生', async () => {
    const { wrapper, router } = await mountWith(
      '<p><span class="link-broken">[[根本没有这篇]]</span></p>',
    )
    const push = vi.spyOn(router, 'push')
    await wrapper.get('span.link-broken').trigger('click')
    expect(push).not.toHaveBeenCalled()
  })

  it('ctrl+click 让浏览器开新标签，别抢', async () => {
    const { wrapper, router } = await mountWith('<p><a href="/doc/a">a</a></p>')
    const push = vi.spyOn(router, 'push')
    await wrapper.get('a').trigger('click', { ctrlKey: true })
    expect(push).not.toHaveBeenCalled()
  })
})

describe('代码块复制', () => {
  it('只复制代码本身，按钮上的字换成「已复制」', async () => {
    copyText.mockResolvedValue(true)
    const { wrapper } = await mountWith('<pre><code class="language-python">print("hi")\n</code></pre>')
    await flushPromises()
    await wrapper.get('button.code-copy').trigger('click')
    await flushPromises()
    expect(copyText).toHaveBeenCalledWith('print("hi")\n')
    expect(wrapper.get('button.code-copy').text()).toBe('已复制')
  })

  it('复制失败要说出来，不假装成功', async () => {
    copyText.mockResolvedValue(false)
    const { wrapper } = await mountWith('<pre><code>x</code></pre>')
    await flushPromises()
    await wrapper.get('button.code-copy').trigger('click')
    await flushPromises()
    expect(wrapper.get('button.code-copy').text()).toBe('复制失败')
  })

  it('点复制按钮不触发路由', async () => {
    copyText.mockResolvedValue(true)
    const { wrapper, router } = await mountWith('<pre><code>x</code></pre>')
    await flushPromises()
    const push = vi.spyOn(router, 'push')
    await wrapper.get('button.code-copy').trigger('click')
    expect(push).not.toHaveBeenCalled()
  })
})

describe('mermaid 图跟着深浅色', () => {
  afterEach(() => {
    delete document.documentElement.dataset.theme
    mermaidApi.initialize.mockReset()
    mermaidApi.run.mockReset()
  })

  /** 假 mermaid：像真的一样把画过的块标上 data-processed、源码换成 svg，顺便记下每次拿到的源码。 */
  function fakeRun(seen: string[]) {
    mermaidApi.run.mockImplementation(async ({ nodes }: { nodes: HTMLElement[] }) => {
      for (const node of nodes) {
        seen.push(node.textContent ?? '')
        node.setAttribute('data-processed', 'true')
        node.innerHTML = '<svg></svg>'
      }
    })
  }

  it('深色下用 dark 主题；切回浅色时把图换回源码、用 neutral 重画', async () => {
    document.documentElement.dataset.theme = 'dark'
    const seen: string[] = []
    fakeRun(seen)
    const { wrapper } = await mountWith('<pre class="mermaid">graph TD; A--&gt;B</pre>')
    await flushPromises()
    expect(mermaidApi.initialize).toHaveBeenLastCalledWith(expect.objectContaining({ theme: 'dark' }))
    expect(wrapper.get('pre.mermaid').html()).toContain('<svg>')

    document.documentElement.dataset.theme = 'light'
    await flushPromises()
    expect(mermaidApi.initialize).toHaveBeenLastCalledWith(expect.objectContaining({ theme: 'neutral' }))
    expect(seen).toEqual(['graph TD; A-->B', 'graph TD; A-->B'])
    expect(wrapper.get('pre.mermaid').html()).toContain('<svg>')

    wrapper.unmount()
    document.documentElement.dataset.theme = 'dark'
    await flushPromises()
    expect(seen).toHaveLength(2)
  })
})
