import { RouterLinkStub, config, flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const push = vi.hoisted(() => vi.fn().mockResolvedValue(undefined))
// 当前地址：默认搜「苹果 香蕉」，用例要别的地址就在挂载前换 route.query
const route = vi.hoisted(() => ({ query: {} as Record<string, unknown> }))

vi.mock('vue-router', () => ({
  useRoute: () => route,
  useRouter: () => ({ push }),
  RouterLink: { props: ['to'], template: '<a><slot /></a>' },
}))

const search = vi.hoisted(() => vi.fn())
const facets = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      facets,
      search,
    },
  }
})

import SearchView from './SearchView.vue'

// <RouterLink> 是全局注册的组件，没有路由插件时解析不到；整份文件统一用 RouterLinkStub。
config.global.stubs = { ...config.global.stubs, RouterLink: RouterLinkStub }

function hit(basename: string, over: Record<string, unknown> = {}) {
  return {
    basename,
    title: basename,
    zone: 'z',
    provenance: { path: `${basename}.md`, stale: false },
    snippet: '概要',
    ...over,
  }
}

/** 页面上文字恰好是 text 的那个链接（RouterLinkStub） */
function link(wrapper: VueWrapper, text: string) {
  const found = wrapper.findAllComponents(RouterLinkStub).filter((l) => l.text() === text)
  expect(found, `应有且只有一个「${text}」链接`).toHaveLength(1)
  return found[0]
}

beforeEach(() => {
  route.query = { q: '苹果 香蕉' }
  search.mockReset()
  push.mockClear()
  facets.mockReset()
  facets.mockResolvedValue({ zones: [], services: [], evidence: [] })
})

describe('检索降级提示', () => {
  it('subset：明说删了哪些词，别让人以为是全词命中', async () => {
    search.mockResolvedValue({
      query: '苹果 香蕉',
      count: 1,
      match: 'subset',
      dropped: ['苹果'],
      results: [hit('b1')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('已忽略')
    expect(wrapper.text()).toContain('苹果')
  })

  it('all：精确命中时不出提示条', async () => {
    search.mockResolvedValue({
      query: '苹果',
      count: 1,
      match: 'all',
      dropped: [],
      results: [hit('b1')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).not.toContain('已忽略')
    expect(wrapper.text()).not.toContain('任一命中')
  })

  it('any：放宽到 OR 的空结果也要说清', async () => {
    search.mockResolvedValue({
      query: '苹果 香蕉',
      count: 0,
      match: 'any',
      dropped: [],
      results: [],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('任一命中')
  })

  it('回车键要能提交检索——内嵌 webview 里表单的隐式提交不可靠', async () => {
    search.mockResolvedValue({
      query: 'qrcode',
      count: 0,
      match: 'all',
      dropped: [],
      results: [],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    const input = wrapper.find('input[type="search"]')
    await input.setValue('qrcode 短链')
    await input.trigger('keydown.enter')
    expect(push).toHaveBeenCalledTimes(1)
    expect(push.mock.calls[0][0]).toMatchObject({
      name: 'search',
      query: { q: 'qrcode 短链' },
    })
  })
})

describe('命中高亮', () => {
  it('标题与片段里 terms 的词包进 <mark>', async () => {
    search.mockResolvedValue({
      query: '苹果',
      count: 1,
      match: 'all',
      dropped: [],
      terms: ['苹果'],
      results: [hit('b1', { title: '苹果一号', snippet: '正文提到苹果。' })],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.get('.hit-title').findAll('mark').map((m) => m.text())).toEqual(['苹果'])
    expect(wrapper.get('.hit-snippet').findAll('mark').map((m) => m.text())).toEqual(['苹果'])
  })

  it('像标签的标题与片段按文字原样显示，不会变成元素', async () => {
    search.mockResolvedValue({
      query: '苹果',
      count: 1,
      match: 'all',
      dropped: [],
      terms: ['苹果'],
      results: [hit('x', { title: '<img src=x onerror=alert(1)>苹果', snippet: '<b>粗</b>' })],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.find('.hits img').exists()).toBe(false)
    expect(wrapper.find('.hits b').exists()).toBe(false)
    expect(wrapper.get('.hit-title').text()).toBe('<img src=x onerror=alert(1)>苹果')
  })

  it('响应里没有 terms（老后端、测试桩）照常显示，只是不高亮', async () => {
    search.mockResolvedValue({
      query: '苹果',
      count: 1,
      match: 'all',
      dropped: [],
      results: [hit('b1', { title: '苹果一号' })],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.get('.hit-title').text()).toBe('苹果一号')
    expect(wrapper.find('.hits mark').exists()).toBe(false)
  })

  it('片段里成对的反引号渲染成行内 code', async () => {
    search.mockResolvedValue({
      query: 'getUser',
      count: 1,
      match: 'all',
      dropped: [],
      terms: [],
      results: [hit('b1', { snippet: '调用 `getUser` 返回' })],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.get('.hit-snippet code').text()).toBe('getUser')
  })

  it('结果顶上写它在哪个目录；根级写「知识库」', async () => {
    search.mockResolvedValue({
      query: '苹果',
      count: 2,
      match: 'all',
      dropped: [],
      terms: [],
      results: [
        hit('a', { zone: 'llm', provenance: { path: 'llm/services/a.md', stale: false } }),
        hit('README', { zone: '.', provenance: { path: 'README.md', stale: false } }),
      ],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.findAll('.hit-place').map((p) => p.text())).toEqual(['llm / services', '知识库'])
  })
})

describe('zone 开关', () => {
  it('带色点，按下状态用 aria-pressed 说出来，点了就进 URL', async () => {
    facets.mockResolvedValue({ zones: ['llm'], services: [], evidence: [] })
    search.mockResolvedValue({
      query: '苹果 香蕉',
      count: 0,
      match: 'all',
      dropped: [],
      terms: [],
      results: [],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    const btn = wrapper.get('.zonetoggle')
    expect(btn.attributes('aria-pressed')).toBe('false')
    expect(btn.find('.dot').exists()).toBe(true)
    await btn.trigger('click')
    expect(push).toHaveBeenCalledWith({ name: 'search', query: { q: '苹果 香蕉', zone: ['llm'] } })
    expect(btn.attributes('aria-pressed')).toBe('true')
  })
})

describe('同义词扩展', () => {
  const expanded = [{ term: '提现', synonyms: ['退款', 'withdrawal'] }]

  it('结果数下面说明扩展了什么、多找到几篇；每个同义词是换词重搜的链接，「只搜原词」给地址加 exact=1', async () => {
    route.query = { q: '提现 审核', service: 'finance' }
    search.mockResolvedValue({
      query: '提现 审核',
      count: 2,
      match: 'all',
      dropped: [],
      terms: ['提现', '审核', '退款', 'withdrawal'],
      expanded,
      synonym_count: 56,
      results: [hit('a'), hit('b')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    // 没开 exact 时不带这个参数
    expect(search.mock.calls[0][0]).not.toHaveProperty('exact')
    const text = wrapper.text()
    expect(text).toContain('已按同义词扩展：')
    expect(text).toContain('提现 →')
    expect(text).toContain('多找到 56 篇')
    // 换词重搜：当前的筛选条件原样带着
    expect(link(wrapper, '退款').props('to')).toEqual({
      name: 'search',
      query: { q: '退款 审核', service: 'finance' },
    })
    expect(link(wrapper, 'withdrawal').props('to')).toEqual({
      name: 'search',
      query: { q: 'withdrawal 审核', service: 'finance' },
    })
    expect(link(wrapper, '只搜原词').props('to')).toEqual({
      name: 'search',
      query: { q: '提现 审核', service: 'finance', exact: '1' },
    })
  })

  it('多处扩展用「；」隔开', async () => {
    route.query = { q: '提现 kyc' }
    search.mockResolvedValue({
      query: '提现 kyc',
      count: 1,
      match: 'all',
      dropped: [],
      expanded: [...expanded, { term: 'KYC', synonyms: ['实名认证'] }],
      synonym_count: 3,
      results: [hit('a')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('退款、withdrawal；KYC → 实名认证')
    expect(link(wrapper, '实名认证').props('to')).toEqual({ name: 'search', query: { q: '提现 实名认证' } })
  })

  it('同义词命中的结果在元信息一行标「同义词命中」，原词命中的不标', async () => {
    route.query = { q: '提现' }
    search.mockResolvedValue({
      query: '提现',
      count: 2,
      match: 'all',
      dropped: [],
      expanded,
      synonym_count: 1,
      results: [hit('a', { via_synonym: false }), hit('b', { via_synonym: true })],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    const hits = wrapper.findAll('.hit')
    expect(hits[0].text()).not.toContain('同义词命中')
    expect(hits[1].get('.hit-meta').text()).toContain('同义词命中')
  })

  it('零命中也说：后端照样报出试过的同义词，「只搜原词」也在', async () => {
    route.query = { q: '提现 审核' }
    search.mockResolvedValue({
      query: '提现 审核',
      count: 0,
      match: 'any',
      dropped: [],
      expanded,
      synonym_count: 0,
      results: [],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('已按同义词扩展：')
    expect(wrapper.text()).toContain('多找到 0 篇')
    expect(link(wrapper, '只搜原词').props('to')).toEqual({
      name: 'search',
      query: { q: '提现 审核', exact: '1' },
    })
    expect(wrapper.text()).toContain('无结果')
  })

  it('地址带 exact=1：接口收到 exact，页面说正在只搜原词、可以恢复；提交表单时 exact 留着', async () => {
    route.query = { q: '提现 审核', exact: '1' }
    search.mockResolvedValue({
      query: '提现 审核',
      count: 1,
      match: 'all',
      dropped: [],
      // 后端开着 exact 不会扩展；这里故意给一个非空的，验证这一行确实被换掉了
      expanded,
      synonym_count: 5,
      results: [hit('a')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(search.mock.calls[0][0]).toMatchObject({ q: '提现 审核', exact: 1 })
    expect(wrapper.text()).toContain('正在只搜原词')
    expect(wrapper.text()).not.toContain('已按同义词扩展')
    const restore = link(wrapper, '恢复同义词扩展').props('to') as { name: string; query: object }
    expect(restore).toEqual({ name: 'search', query: { q: '提现 审核' } })
    expect(restore.query).not.toHaveProperty('exact')
    await wrapper.get('form').trigger('submit')
    expect(push).toHaveBeenCalledTimes(1)
    expect(push.mock.calls[0][0].query).toMatchObject({ q: '提现 审核', exact: '1' })
  })

  it('老后端的响应里没有 expanded：照常显示，不出这一行', async () => {
    search.mockResolvedValue({
      query: '苹果 香蕉',
      count: 1,
      match: 'all',
      dropped: [],
      results: [hit('a')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.find('.hit').exists()).toBe(true)
    expect(wrapper.text()).not.toContain('已按同义词扩展')
    expect(wrapper.text()).not.toContain('只搜原词')
    expect(wrapper.text()).not.toContain('同义词命中')
  })

  it('降级提示与扩展提示可以同时出现', async () => {
    route.query = { q: '提现 审核 苹果' }
    search.mockResolvedValue({
      query: '提现 审核 苹果',
      count: 1,
      match: 'subset',
      dropped: ['苹果'],
      expanded,
      synonym_count: 2,
      results: [hit('a')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('已忽略')
    expect(wrapper.text()).toContain('已按同义词扩展：')
  })

  it('换词用这次结果对应的查询：搜索框里改了字还没提交，同义词链接仍按原查询换', async () => {
    route.query = { q: '提现 审核' }
    search.mockResolvedValue({
      query: '提现 审核',
      count: 1,
      match: 'all',
      dropped: [],
      expanded,
      synonym_count: 1,
      results: [hit('a')],
    })
    const wrapper = mount(SearchView)
    await flushPromises()
    await wrapper.get('input[type="search"]').setValue('完全不同的字')
    expect((link(wrapper, '退款').props('to') as { query: { q: string } }).query.q).toBe('退款 审核')
    expect(push).not.toHaveBeenCalled()

    // 响应里没有 query（老后端、测试桩）：退到地址上的 q
    search.mockResolvedValue({ count: 1, match: 'all', dropped: [], expanded, synonym_count: 1, results: [hit('a')] })
    const bare = mount(SearchView)
    await flushPromises()
    await bare.get('input[type="search"]').setValue('完全不同的字')
    expect((link(bare, 'withdrawal').props('to') as { query: { q: string } }).query.q).toBe('withdrawal 审核')
  })

  it('只搜原词时零命中：不说「库里确实没有」，说只搜原词时没找到、可以恢复扩展；没开时原文案不变', async () => {
    const none = { query: '提现 审核', count: 0, match: 'any', dropped: [], results: [] }
    route.query = { q: '提现 审核', exact: '1' }
    search.mockResolvedValue(none)
    const wrapper = mount(SearchView)
    await flushPromises()
    expect(wrapper.text()).toContain('只搜原词时没有找到。换个叫法，或恢复同义词扩展再搜。')
    expect(wrapper.text()).not.toContain('库里确实没有')
    expect(link(wrapper, '恢复同义词扩展').props('to')).toEqual({ name: 'search', query: { q: '提现 审核' } })

    route.query = { q: '提现 审核' }
    const plain = mount(SearchView)
    await flushPromises()
    expect(plain.text()).toContain('已放宽到任一命中仍没有——库里确实没有这些词，本站不做模糊猜测。')
    expect(plain.text()).not.toContain('只搜原词时没有找到')
  })
})

describe('结果数与翻页', () => {
  const names = (w: VueWrapper) => w.findAll('.hit-title').map((t) => t.text())
  const range = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => hit(`d${from + i}`))
  const page = (from: number, to: number, total?: number) => ({
    query: '退款',
    count: to - from + 1,
    ...(total === undefined ? {} : { total }),
    match: 'all',
    dropped: [],
    terms: [],
    results: range(from, to),
  })
  const more = (w: VueWrapper) => w.find('.morerow button')

  beforeEach(() => {
    route.query = { q: '退款' }
  })

  it('写的是一共命中多少篇，不是这一页的条数；还有没显示的就说出来，给一颗「再看 50 条」', async () => {
    search.mockResolvedValue(page(1, 50, 1234))
    const w = mount(SearchView)
    await flushPromises()
    expect(w.get('.resultcount').text()).toBe('1,234 条结果')
    expect(w.get('.morerow').text()).toContain('已显示 50 条')
    expect(more(w).text()).toBe('再看 50 条')
  })

  it('一页就放得下：没有按钮', async () => {
    search.mockResolvedValue(page(1, 3, 3))
    const w = mount(SearchView)
    await flushPromises()
    expect(w.get('.resultcount').text()).toBe('3 条结果')
    expect(more(w).exists()).toBe(false)
  })

  it('点了接着往下加：带 offset、筛选照旧，顺序不变、不重复；加完按钮就没了', async () => {
    route.query = { q: '退款', service: 'pay' }
    search.mockResolvedValueOnce(page(1, 50, 72))
    const w = mount(SearchView)
    await flushPromises()
    expect(more(w).text()).toBe('再看 22 条')
    // 搜索框里改了字还没提交：续的仍是眼前这一次的检索
    await w.get('input[type="search"]').setValue('别的词')
    // 两页之间库里多了一篇：上一页的最后两条又落进这一页
    search.mockResolvedValueOnce(page(49, 72, 72))
    await more(w).trigger('click')
    await flushPromises()
    expect(search.mock.calls[1][0]).toEqual({ ...search.mock.calls[0][0], offset: 50 })
    expect(search.mock.calls[1][0]).toMatchObject({ q: '退款', service: 'pay' })
    expect(names(w)).toEqual(range(1, 72).map((h) => h.basename))
    expect(more(w).exists()).toBe(false)
  })

  it('没取到：说原因，已经显示的都留着，可以再点', async () => {
    search.mockResolvedValueOnce(page(1, 50, 80))
    const w = mount(SearchView)
    await flushPromises()
    search.mockRejectedValueOnce(new Error('连不上服务器，检查网络后重试。'))
    await more(w).trigger('click')
    await flushPromises()
    expect(w.get('.morerow [role="alert"]').text()).toBe('连不上服务器，检查网络后重试。')
    expect(names(w)).toHaveLength(50)
    search.mockResolvedValueOnce(page(51, 80, 80))
    await more(w).trigger('click')
    await flushPromises()
    expect(search.mock.calls[2][0]).toMatchObject({ offset: 50 })
    expect(names(w)).toHaveLength(80)
    expect(w.find('[role="alert"]').exists()).toBe(false)
  })

  it('等着的时候再点不重复发', async () => {
    search.mockResolvedValueOnce(page(1, 50, 200))
    const w = mount(SearchView)
    await flushPromises()
    search.mockReturnValueOnce(new Promise(() => {}))
    await more(w).trigger('click')
    await more(w).trigger('click')
    expect(search).toHaveBeenCalledTimes(2)
    // 不用 disabled：焦点会掉到 <body>
    expect(more(w).attributes('disabled')).toBeUndefined()
    expect(more(w).attributes('aria-busy')).toBe('true')
  })

  it('后面那页是空的（两页之间删掉了）：不留一颗点了没反应的按钮', async () => {
    search.mockResolvedValueOnce(page(1, 50, 60))
    const w = mount(SearchView)
    await flushPromises()
    search.mockResolvedValueOnce({ ...page(1, 0, 60), results: [] })
    await more(w).trigger('click')
    await flushPromises()
    expect(names(w)).toHaveLength(50)
    expect(more(w).exists()).toBe(false)
  })

  it('老后端没有 total：照旧写条数，没有按钮', async () => {
    search.mockResolvedValue(page(1, 50))
    const w = mount(SearchView)
    await flushPromises()
    expect(w.get('.resultcount').text()).toBe('50 条结果')
    expect(more(w).exists()).toBe(false)
  })
})
