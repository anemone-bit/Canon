import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick, reactive } from 'vue'

const route = vi.hoisted(() => ({ hash: '' }))

// 组件拿到的是 route 的响应式代理：挂载前直接改 route.hash 就行；挂载后要让 HealthView 的
// watch(() => route.hash) 看得见，就经 reactive(route) 改（同一个对象，reactive 返回同一个代理）。
vi.mock('vue-router', async (importOriginal) => {
  const vue = await import('vue')
  return {
    ...(await importOriginal<typeof import('vue-router')>()),
    useRoute: () => vue.reactive(route),
  }
})

const health = vi.hoisted(() => vi.fn())
const adminGaps = vi.hoisted(() => vi.fn())
const missingTargets = vi.hoisted(() => vi.fn())
const missingReports = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, health, adminGaps, missingTargets, missingReports } }
})

import { useSession } from '../stores/session'
import type { GapItem, HealthPayload } from '../types'
import HealthView from './HealthView.vue'

function payload(): HealthPayload {
  return {
    broken: [],
    frontmatter: [{ path: 'llm/a.md', zone: 'llm', reason: 'YAML 解析失败' }],
    stale: [],
    orphan: [
      { path: 'program/apis/x.md', zone: 'program/apis', title: 'x', outgoing: 2 },
      { path: 'program/apis/y.md', zone: 'program/apis', title: 'y', outgoing: 0 },
    ],
  }
}

function gap(over: Partial<GapItem>): GapItem {
  return {
    id: 1,
    kind: 'query',
    text: '退款 对账',
    n: 5,
    days: 3,
    channels: ['网页'],
    first_at: '2026-11-01T10:00:00',
    last_at: '2026-11-10T09:30:00',
    status: 'open',
    contribution_id: null,
    note: null,
    handled_by: null,
    handled_at: null,
    resolved: false,
    hits: 0,
    ...over,
  }
}

/** RouterLinkStub 画的 <a> 没有 href，聚焦不了；这里要验证焦点。 */
const LinkStub = { props: ['to'], template: '<a :href="to"><slot /></a>' }

let wrapper: VueWrapper | null = null

async function mountView() {
  wrapper = mount(HealthView, { attachTo: document.body, global: { stubs: { RouterLink: LinkStub } } })
  await flushPromises()
  return wrapper
}

// 只数顶上那排卡：缺口页签里的状态切换也是 role="tab"，不算
const tabs = (w: VueWrapper) => w.findAll('.healthcards [role="tab"]')
const selected = (w: VueWrapper) =>
  tabs(w).find((t) => t.attributes('aria-selected') === 'true')!.get('.label').text()

beforeEach(() => {
  setActivePinia(createPinia())
  useSession().session = {
    user_id: 'henry',
    roles: ['admin'],
    scopes: [],
    is_admin: true,
    index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
    stale_days: 60,
    llm_ready: false,
  }
  route.hash = ''
  health.mockReset()
  health.mockResolvedValue(payload())
  // 缺口页签的三份数据：1 个被引用的不存在文档；两个够格未解决的词 + 一个现在能搜到了的 + 一个单次的
  adminGaps.mockReset()
  adminGaps.mockResolvedValue({
    status: 'open',
    total: 4,
    truncated: false,
    items: [
      gap({ id: 1 }),
      gap({ id: 2, n: 1, days: 2 }),
      gap({ id: 3, resolved: true, hits: 2 }),
      gap({ id: 4, n: 1, days: 1 }),
    ],
  })
  missingTargets.mockReset()
  missingTargets.mockResolvedValue({ items: [{ target: '退款流程', count: 2, sources: [] }] })
  missingReports.mockReset()
  missingReports.mockResolvedValue({ items: [] })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('库健康', () => {
  it('五张卡：名称、条数、说明；有问题的那几张标黄', async () => {
    const w = await mountView()
    expect(tabs(w).map((t) => t.get('.label').text())).toEqual([
      '断链',
      'frontmatter 问题',
      '可能过时',
      '孤立页面',
      '缺口',
    ])
    // 缺口卡：停在断链页签时 admin 的词清单还没取（懒加载），数字只有 1 个被引用的不存在文档
    expect(tabs(w).map((t) => t.get('.n').text())).toEqual(['0', '1', '0', '2', '1'])
    expect(tabs(w)[2].get('.sub').text()).toBe('超过 60 天没有核对')
    expect(tabs(w).map((t) => t.classes().includes('warn'))).toEqual([false, true, false, true, true])
  })

  it('卡片那排不用全站的 .cards 类名（base.css 里那条带 max-width: 62rem，会把这排卡压窄）', async () => {
    const w = await mountView()
    const classes = w.get('[role="tablist"]').classes()
    expect(classes).toContain('healthcards')
    expect(classes).not.toContain('cards')
  })

  it('admin 停在别的页签：不请求「搜不到的词」（每次最多复核 100 条）；第一次切到「缺口」才取、只取一次，数字补上够格未解决的词', async () => {
    const w = await mountView()
    expect(adminGaps).not.toHaveBeenCalled()
    expect(missingTargets).toHaveBeenCalledTimes(1)
    await tabs(w)[4].trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(1)
    expect(adminGaps).toHaveBeenCalledWith('open', false)
    // 1 个被引用的不存在文档 + 2 个够格且没解决的词（单次的、已解决的不算）
    expect(tabs(w)[4].get('.n').text()).toBe('3')
    await tabs(w)[0].trigger('click')
    await tabs(w)[4].trigger('click')
    await flushPromises()
    expect(adminGaps).toHaveBeenCalledTimes(1)
  })

  it('缺口卡：#gaps 深链直接落在它上面，面板是缺口页签；其余四张的面板收起', async () => {
    route.hash = '#gaps'
    const w = await mountView()
    expect(selected(w)).toBe('缺口')
    expect(adminGaps).toHaveBeenCalledTimes(1)
    const panel = w.get('#gaps')
    expect(panel.isVisible()).toBe(true)
    expect(panel.attributes('role')).toBe('tabpanel')
    expect(panel.attributes('aria-labelledby')).toBe('htab-gaps')
    expect(panel.find('[data-col="terms"]').exists()).toBe(true)
    expect(w.get('#broken').isVisible()).toBe(false)
  })

  it('缺口卡的数字不等点开页签才有：一进页面就是算好的；非 admin 没有「词」那一份', async () => {
    useSession().session = { ...useSession().session!, is_admin: false, user_id: 'zhangsan', roles: ['dev'] }
    const w = await mountView()
    expect(adminGaps).not.toHaveBeenCalled()
    expect(tabs(w)[4].get('.n').text()).toBe('1')
  })

  it('默认选中断链；断链 0 条时是绿勾空状态，不是表格里一个「无」', async () => {
    const w = await mountView()
    expect(selected(w)).toBe('断链')
    const panel = w.get('#broken')
    expect(panel.isVisible()).toBe(true)
    expect(panel.find('table').exists()).toBe(false)
    expect(panel.get('.emptystate').classes()).toContain('tone-ok')
    expect(panel.text()).toContain('没有断链')
  })

  it('从首页「问题提醒」的 #orphan 链进来：直接落在孤立页面那张卡（Review Focus）', async () => {
    route.hash = '#orphan'
    const w = await mountView()
    expect(selected(w)).toBe('孤立页面')
    expect(w.get('#orphan').isVisible()).toBe(true)
    expect(w.get('#broken').isVisible()).toBe(false)
    expect(w.findAll('#orphan tbody tr')).toHaveLength(2)
  })

  it('认不出的锚点落回断链，不白屏', async () => {
    route.hash = '#nope'
    const w = await mountView()
    expect(selected(w)).toBe('断链')
  })

  it('停在本页时地址栏换了锚点（再点一次首页的深链）：跟着切到那张卡；认不出的锚点不动', async () => {
    const w = await mountView()
    expect(selected(w)).toBe('断链')
    reactive(route).hash = '#stale'
    await nextTick()
    expect(selected(w)).toBe('可能过时')
    expect(w.get('#stale').isVisible()).toBe(true)
    reactive(route).hash = '#nope'
    await nextTick()
    expect(selected(w)).toBe('可能过时')
  })

  it('点卡片切换；左右方向键也能切，两头绕回', async () => {
    const w = await mountView()
    await tabs(w)[1].trigger('click')
    expect(selected(w)).toBe('frontmatter 问题')
    expect(w.get('#frontmatter').isVisible()).toBe(true)
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowLeft' })
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowLeft' })
    expect(selected(w)).toBe('缺口')
    expect(w.get('#gaps').isVisible()).toBe(true)
    await w.get('[role="tablist"]').trigger('keydown', { key: 'ArrowRight' })
    expect(selected(w)).toBe('断链')
  })

  it('看得见根目录（接口带 synonyms）：第六张「同义词表」，点它显示词表的概况与问题', async () => {
    health.mockResolvedValue({
      ...payload(),
      synonyms: {
        path: '00-检索同义词表.md',
        basename: '00-检索同义词表',
        exists: true,
        groups: 3,
        terms: 9,
        issues: [{ table: 1, row: 2, term: '提现', problem: '只有标点，分不出词，忽略' }],
      },
    })
    const w = await mountView()
    expect(tabs(w).map((t) => t.get('.label').text())).toEqual([
      '断链',
      'frontmatter 问题',
      '可能过时',
      '孤立页面',
      '缺口',
      '同义词表',
    ])
    expect(tabs(w)[5].get('.n').text()).toBe('1')
    // 六张时宽屏不排成 5 + 1（样式挂在这个类上）
    expect(w.get('[role="tablist"]').classes()).toContain('six')
    expect(w.get('#synonyms').isVisible()).toBe(false)
    await tabs(w)[5].trigger('click')
    expect(selected(w)).toBe('同义词表')
    const panel = w.get('#synonyms')
    expect(panel.isVisible()).toBe(true)
    expect(panel.attributes('role')).toBe('tabpanel')
    expect(panel.attributes('aria-labelledby')).toBe('htab-synonyms')
    expect(panel.text()).toContain('共 3 组、9 个词')
    expect(panel.text()).toContain('第 1 张表第 2 行')
    expect(w.get('#broken').isVisible()).toBe(false)
  })

  it('看不见根目录（接口不带 synonyms）：还是五张卡，没有这个面板', async () => {
    const w = await mountView()
    expect(tabs(w)).toHaveLength(5)
    expect(w.get('[role="tablist"]').classes()).not.toContain('six')
    expect(w.find('#synonyms').exists()).toBe(false)
  })

  it('看不见根目录却带着 #synonyms 进来：没有这张卡，落回断链', async () => {
    route.hash = '#synonyms'
    const w = await mountView()
    expect(selected(w)).toBe('断链')
    expect(w.get('#broken').isVisible()).toBe(true)
  })

  it('分区列带 zone 瓦片；表头是中文', async () => {
    route.hash = '#frontmatter'
    const w = await mountView()
    const panel = w.get('#frontmatter')
    expect(panel.findAll('th').map((t) => t.text())).toEqual(['文档', '分区', '原因'])
    expect(panel.find('tbody .tile').exists()).toBe(true)
  })
})

describe('没收进索引的文件', () => {
  it('站上没有这一页：只写路径，不给点了是「不存在」的链接；收进来的（含不带这个字段的老后端）照常有链接', async () => {
    route.hash = '#frontmatter'
    health.mockResolvedValue({
      ...payload(),
      frontmatter: [
        { path: 'llm/坏.md', zone: 'llm', reason: '不是 UTF-8', indexed: false },
        { path: 'llm/a.md', zone: 'llm', reason: '缺失', indexed: true },
        { path: 'llm/b.md', zone: 'llm', reason: '缺失' },
      ],
    })
    const w = await mountView()
    const cells = w.findAll('#frontmatter tbody tr').map((r) => r.get('td'))
    expect(cells.map((c) => c.text())).toEqual(['llm/坏.md', 'llm/a.md', 'llm/b.md'])
    expect(cells.map((c) => c.find('a').exists())).toEqual([false, true, true])
  })
})

describe('长清单', () => {
  const stale = (n: number) =>
    Array.from({ length: n }, (_, i) => ({ path: `llm/d${i + 1}.md`, zone: 'llm', title: `d${i + 1}`, updated: '2026-01-01', days_stale: 300 - i }))
  const rows = (w: VueWrapper, id: string) => w.findAll(`#${id} tbody tr`)

  it('只画眼前这张页签：别的清单再长也不进页面，切过去才画', async () => {
    health.mockResolvedValue({ ...payload(), stale: stale(740) })
    const w = await mountView()
    // 页签指着的面板都在（aria-controls 不悬空），里面是空的
    expect(w.find('#stale').exists()).toBe(true)
    expect(w.findAll('tr')).toHaveLength(0)
    expect(w.find('#orphan').text()).toBe('')
    await tabs(w)[3].trigger('click')
    expect(rows(w, 'orphan')).toHaveLength(2)
    expect(rows(w, 'stale')).toHaveLength(0)
  })

  it('先画 100 行，「显示更多」再加 100 行，说清还有多少；焦点落在新加的第一行上', async () => {
    route.hash = '#stale'
    health.mockResolvedValue({ ...payload(), stale: stale(230) })
    const w = await mountView()
    expect(rows(w, 'stale')).toHaveLength(100)
    const more = () => w.find('#stale .morerows button')
    expect(more().text()).toBe('显示更多（还有 130 条）')
    await more().trigger('click')
    await nextTick()
    expect(rows(w, 'stale')).toHaveLength(200)
    expect(more().text()).toBe('显示更多（还有 30 条）')
    expect(document.activeElement).toBe(rows(w, 'stale')[100].get('a').element)
    await more().trigger('click')
    await nextTick()
    expect(rows(w, 'stale')).toHaveLength(230)
    expect(more().exists()).toBe(false)
    // 卡上的数字一直是总数
    expect(tabs(w)[2].get('.n').text()).toBe('230')
  })

  it('100 行以内：没有这颗按钮；展开过的清单切走再切回来还展开着', async () => {
    health.mockResolvedValue({ ...payload(), stale: stale(150) })
    const w = await mountView()
    await tabs(w)[3].trigger('click')
    expect(w.find('#orphan .morerows').exists()).toBe(false)
    await tabs(w)[2].trigger('click')
    await w.get('#stale .morerows button').trigger('click')
    await tabs(w)[0].trigger('click')
    await tabs(w)[2].trigger('click')
    expect(rows(w, 'stale')).toHaveLength(150)
  })
})
