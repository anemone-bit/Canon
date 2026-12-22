import { RouterLinkStub, config, flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { NavDoc } from '../lib/tree'
import { useNav } from '../stores/nav'

const routeParams = vi.hoisted(() => ({ path: '' }))

vi.mock('vue-router', () => ({
  useRoute: () => ({ params: routeParams }),
  RouterLink: { props: ['to'], template: '<a><slot /></a>' },
}))

const dir = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      dir,
    },
  }
})

import DirView from './DirView.vue'

// <RouterLink> 是全局注册的组件，vi.mock('vue-router') 顶替不了它；整份文件统一用 RouterLinkStub。
config.global.stubs = { ...config.global.stubs, RouterLink: RouterLinkStub }

function summary(path: string) {
  const basename = path.split('/').pop()!.replace(/\.md$/, '')
  return {
    basename,
    title: basename,
    zone: 'llm',
    service: null,
    provenance: {
      layer: 'kb',
      verified: false,
      path,
      evidence: null,
      baseline_date: null,
      updated: '2026-08-28',
      commit_sha: null,
      stale: false,
    },
  }
}

function navDoc(dirPath: string, basename: string, zone = 'llm'): NavDoc {
  return { path: `${dirPath}/${basename}.md`, basename, title: basename, dir: dirPath, zone }
}

beforeEach(() => {
  setActivePinia(createPinia())
  dir.mockReset()
  dir.mockResolvedValue({ dir: '.', docs: [] })
})

describe('DirView：route.params.path → api.dir', () => {
  it('空路径映射成根级 "."——不是空串、不是 undefined', async () => {
    routeParams.path = ''
    mount(DirView)
    await flushPromises()
    expect(dir).toHaveBeenCalledWith('.')
  })

  it('program/apis 原样传给 api.dir，不做二次改写', async () => {
    routeParams.path = 'program/apis'
    mount(DirView)
    await flushPromises()
    expect(dir).toHaveBeenCalledWith('program/apis')
  })
})

describe('目录页排版', () => {
  beforeEach(() => {
    routeParams.path = 'llm'
    dir.mockResolvedValue({ dir: 'llm', docs: [summary('llm/services/account.md')] })
  })

  it('文档表四列，表头是中文', async () => {
    const wrapper = mount(DirView)
    await flushPromises()
    expect(wrapper.findAll('thead th').map((th) => th.text())).toEqual(['文档', '服务', '依据', '更新'])
  })

  it('路径相对当前目录，写在标题下面', async () => {
    const wrapper = mount(DirView)
    await flushPromises()
    expect(wrapper.get('.rel').text()).toBe('services/account.md')
  })

  it('手机上后三列并进第一格：标题下面一行是服务 chip、紧凑依据、日期', async () => {
    dir.mockResolvedValue({ dir: 'llm', docs: [{ ...summary('llm/services/account.md'), service: 'account' }] })
    const wrapper = mount(DirView)
    await flushPromises()
    const meta = wrapper.get('tbody tr td:first-child .phonemeta')
    expect(meta.text()).toContain('account')
    expect(meta.find('.evd').exists()).toBe(true)
    expect(meta.text()).toContain('2026-08-28')
  })

  it('依据用紧凑形态，不再是一排彩色胶囊', async () => {
    const wrapper = mount(DirView)
    await flushPromises()
    expect(wrapper.find('tbody .evd').exists()).toBe(true)
    expect(wrapper.find('tbody .badge').exists()).toBe(false)
  })

  it('标题是目录名本身，不再是等宽字体的灰块', async () => {
    const wrapper = mount(DirView)
    await flushPromises()
    expect(wrapper.get('h1').text()).toContain('llm')
    expect(wrapper.find('h1 code').exists()).toBe(false)
  })

  it('子目录卡片来自侧栏的全库清单', async () => {
    useNav().docs = [
      navDoc('llm/services', 'account'),
      navDoc('llm/services', 'crm'),
      navDoc('llm', 'index'),
    ]
    const wrapper = mount(DirView)
    await flushPromises()
    const cards = wrapper.findAll('.subdir')
    expect(cards).toHaveLength(1)
    expect(cards[0].text()).toContain('services')
    expect(cards[0].text()).toContain('2 篇')
  })

  it('根级标题写「知识库」', async () => {
    routeParams.path = ''
    dir.mockResolvedValue({ dir: '.', docs: [] })
    const wrapper = mount(DirView)
    await flushPromises()
    expect(wrapper.get('h1').text()).toContain('知识库')
  })
})
