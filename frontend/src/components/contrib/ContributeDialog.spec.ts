import { flushPromises, mount } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

const contribute = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, contribute } }
})

import { ApiError } from '../../api'
import { TYPE_PLACEHOLDER } from '../../lib/contributions'
import { useToast } from '../../stores/toast'
import ContributeDialog from './ContributeDialog.vue'

// jsdom 没实现 <dialog> 的模态行为，只补两个方法（同 AskDialog.spec）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

const BASE = {
  open: true,
  basename: 'crm-Foo',
  title: 'crm 订单状态',
  dir: 'program/apis/crm',
  prefill: null,
  openItems: [],
  dirs: ['program/apis/crm', 'llm/services', '.'],
}
const QUOTED = { quote: '状态 3 是已取消', section: '订单 > 状态' }
/** POST /api/contributions 的 201 响应（多 url 与 open_on_same_doc） */
const accepted = (id: number) => ({
  accepted: true,
  id,
  status: 'pending',
  triage: 'queued',
  url: `https://kb.example.com/contributions/${id}`,
  open_on_same_doc: [],
})

let wrapper: VueWrapper | null = null

async function mountDlg(over: Record<string, unknown> = {}) {
  wrapper = mount(ContributeDialog, { props: { ...BASE, ...over }, attachTo: document.body })
  await flushPromises()
  return wrapper
}

const button = (w: VueWrapper, text: string) => w.findAll('button').find((b) => b.text() === text)!
const desc = (w: VueWrapper) => w.findAll('textarea')[0]

beforeEach(() => {
  setActivePinia(createPinia())
  contribute.mockReset()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('反馈对话框', () => {
  it('打开：模态对话框，焦点在说明框；类型是一组单选，默认「内容有误」；占位文案跟着类型', async () => {
    const w = await mountDlg()
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(true)
    expect(document.activeElement).toBe(desc(w).element)
    const radios = w.findAll('[role="radio"]')
    expect(w.find('[role="radiogroup"]').exists()).toBe(true)
    expect(radios.map((r) => r.text())).toEqual(['内容有误', '已过时', '缺了什么', '其他'])
    expect(radios.map((r) => r.attributes('aria-checked'))).toEqual(['true', 'false', 'false', 'false'])
    expect(desc(w).attributes('placeholder')).toBe(TYPE_PLACEHOLDER.error)
    await radios[1].trigger('click')
    expect(desc(w).attributes('placeholder')).toBe(TYPE_PLACEHOLDER.outdated)
  })

  it('方向键在四个类型之间走、两头绕回，焦点跟着走', async () => {
    const w = await mountDlg()
    const group = w.get('[role="radiogroup"]')
    await group.trigger('keydown', { key: 'ArrowLeft' })
    await flushPromises()
    expect(w.findAll('[role="radio"]').map((r) => r.attributes('aria-checked'))).toEqual(['false', 'false', 'false', 'true'])
    expect(document.activeElement).toBe(w.findAll('[role="radio"]')[3].element)
    await group.trigger('keydown', { key: 'ArrowDown' })
    expect(w.findAll('[role="radio"]')[0].attributes('aria-checked')).toBe('true')
  })

  it('划词预填：引文与小节都在；「移除引文」之后提交就不带引文', async () => {
    contribute.mockResolvedValue(accepted(58))
    const w = await mountDlg({ prefill: QUOTED })
    expect(w.get('blockquote').text()).toBe('状态 3 是已取消')
    expect(w.get('.quote figcaption').text()).toContain('订单 > 状态')
    await button(w, '移除引文').trigger('click')
    expect(w.find('blockquote').exists()).toBe(false)
    await desc(w).setValue('整节都过时了')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute.mock.calls[0][0]).toMatchObject({ quote: null, quote_section: null })
  })

  it('提交：带上类型、说明、引文、小节、这篇的 basename；成功后提示编号，先发 submitted 再关', async () => {
    contribute.mockResolvedValue(accepted(57))
    const w = await mountDlg({ prefill: QUOTED })
    await desc(w).setValue('  其实是已退款  ')
    await w.findAll('textarea')[1].setValue('状态 3：已退款')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute).toHaveBeenCalledWith({
      type: 'error',
      description: '其实是已退款',
      basename: 'crm-Foo',
      directory: null,
      quote: '状态 3 是已取消',
      quote_section: '订单 > 状态',
      suggestion: '状态 3：已退款',
    })
    expect(useToast().items.map((t) => t.text)).toEqual(['已提交反馈 #57，可以在「我的贡献」里看进度'])
    expect(w.emitted('submitted')).toEqual([[57]])
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('「缺了什么」：多一个「挂在哪个目录」，默认这篇所在的目录；选了别的目录就只发目录、不挂这篇', async () => {
    contribute.mockResolvedValue(accepted(59))
    const w = await mountDlg()
    expect(w.find('select').exists()).toBe(false)
    await button(w, '缺了什么').trigger('click')
    const select = w.get('select')
    expect((select.element as HTMLSelectElement).value).toBe('program/apis/crm')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['program/apis/crm', '根目录', 'llm/services'])
    await desc(w).setValue('没写退款回调的重试')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute.mock.calls[0][0]).toMatchObject({ type: 'missing', basename: 'crm-Foo', directory: null })
    await select.setValue('llm/services')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute.mock.calls[1][0]).toMatchObject({ type: 'missing', basename: null, directory: 'llm/services' })
  })

  it('上方列出这篇还没处理完的反馈：类型、状态、说明', async () => {
    const w = await mountDlg({ openItems: [{ id: 51, type: 'outdated', description: '状态枚举过时了', status: 'todo' }] })
    const list = w.get('.openlist')
    expect(list.text()).toContain('这篇已有 1 条反馈还没处理完')
    expect(list.text()).toContain('已过时')
    expect(list.text()).toContain('待修复')
    expect(list.text()).toContain('状态枚举过时了')
  })

  it('截断的引文：说一句「只留了前 2000 字」（Review Focus）', async () => {
    const w = await mountDlg({ prefill: { ...QUOTED, truncated: true } })
    expect(w.get('.quote').text()).toContain('选得太长，只留了前 2000 字。')
  })

  it('说明没写：不发请求，原地说清楚', async () => {
    const w = await mountDlg()
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute).not.toHaveBeenCalled()
    expect(w.get('[role="alert"]').text()).toBe('说明必填：说清楚哪里不对。')
  })

  it('后端拒收（比如一天 50 条的上限）：原话显示，对话框不关；提交中再点不会发第二次', async () => {
    let fail: (e: unknown) => void = () => {}
    contribute.mockImplementationOnce(() => new Promise((_, no) => (fail = no)))
    const w = await mountDlg()
    await desc(w).setValue('x')
    await w.get('form').trigger('submit')
    await w.get('form').trigger('submit')
    expect(contribute).toHaveBeenCalledTimes(1)
    fail(new ApiError(429, '今天已经提交了 50 条，明天再来'))
    await flushPromises()
    expect(w.get('[role="alert"]').text()).toBe('今天已经提交了 50 条，明天再来')
    expect(w.emitted('close')).toBeUndefined()
  })

  it('Esc（dialog 的 cancel）、关闭键、取消键都发 close；点背景不关', async () => {
    const w = await mountDlg()
    await w.get('dialog').trigger('click')
    expect(w.emitted('close')).toBeUndefined()
    await w.get('dialog').trigger('cancel')
    await button(w, '取消').trigger('click')
    await w.get('[aria-label="关闭"]').trigger('click')
    expect(w.emitted('close')).toHaveLength(3)
  })

  it('open 变成 false：对话框关上', async () => {
    const w = await mountDlg()
    await w.setProps({ open: false })
    await flushPromises()
    expect((w.get('dialog').element as HTMLDialogElement).open).toBe(false)
  })

  it('prefill.description：说明框一打开就是它（挂文档的用法也认），超过 4000 字的截到 4000', async () => {
    const w = await mountDlg({ prefill: { ...QUOTED, description: '状态 3 其实是已退款' } })
    expect((desc(w).element as HTMLTextAreaElement).value).toBe('状态 3 其实是已退款')
    await w.setProps({ open: false })
    await w.setProps({ open: true, prefill: { description: 'x'.repeat(4100) } })
    await flushPromises()
    expect((desc(w).element as HTMLTextAreaElement).value).toHaveLength(4000)
  })
})

describe('不挂文档的模式（知识缺口；basename 为空串）', () => {
  const NODOC = {
    open: true,
    basename: '',
    title: '',
    dir: '.',
    prefill: { description: '「退款 对账」累计被搜了 5 次（3 天）没有结果，库里可能缺这部分内容。' },
    openItems: [{ id: 51, type: 'outdated', description: '别的文档上的反馈', status: 'todo' }],
    dirs: ['llm/services', 'program/apis/crm', '.'],
  }

  it('标题区不画文档名、不列「这篇尚未关闭的贡献」；类型固定为「缺了什么」，不是一组可选的单选', async () => {
    const w = await mountDlg(NODOC)
    expect(w.get('h2').text()).toBe('报个缺口')
    expect(w.find('.doc').exists()).toBe(false)
    expect(w.find('.openlist').exists()).toBe(false)
    expect(w.find('[role="radiogroup"]').exists()).toBe(false)
    expect(w.get('.fixedtype').text()).toBe('缺了什么')
  })

  it('说明预填；目录必选（默认是调用方给的 dir，选项里根目录在最前、其余排序）；没有引文', async () => {
    const w = await mountDlg({ ...NODOC, prefill: { ...NODOC.prefill, ...QUOTED } })
    expect((desc(w).element as HTMLTextAreaElement).value).toContain('「退款 对账」累计被搜了 5 次')
    expect(desc(w).attributes('placeholder')).toBe(TYPE_PLACEHOLDER.missing)
    const select = w.get('select')
    expect((select.element as HTMLSelectElement).value).toBe('.')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['根目录', 'llm/services', 'program/apis/crm'])
    expect(w.find('blockquote').exists()).toBe(false)
  })

  it('默认目录不是根目录时（问答里命中最多的那个目录）：排第一、被选中', async () => {
    const w = await mountDlg({ ...NODOC, dir: 'program/apis/crm' })
    const select = w.get('select')
    expect((select.element as HTMLSelectElement).value).toBe('program/apis/crm')
    expect(select.findAll('option')[0].text()).toBe('program/apis/crm')
  })

  it('调用方的提示话显示在标题下面（问答里写「这段会提交给审核人」）', async () => {
    const w = await mountDlg({ ...NODOC, hint: '这段会提交给审核人，可以先改。' })
    expect(w.get('.doc').text()).toBe('这段会提交给审核人，可以先改。')
  })

  it('提交体：type 是 missing，没有 basename、没有引文，带目录与说明；成功后提示编号、先发 submitted 再关', async () => {
    contribute.mockResolvedValue(accepted(61))
    const w = await mountDlg(NODOC)
    await desc(w).setValue('  订单对账怎么做？  ')
    await w.get('select').setValue('llm/services')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute).toHaveBeenCalledWith({
      type: 'missing',
      description: '订单对账怎么做？',
      basename: null,
      directory: 'llm/services',
      quote: null,
      quote_section: null,
      suggestion: null,
    })
    expect(w.emitted('submitted')).toEqual([[61]])
    expect(w.emitted('close')).toHaveLength(1)
  })

  it('目录就是默认的根目录时也只发 directory，不挂文档', async () => {
    contribute.mockResolvedValue(accepted(62))
    const w = await mountDlg(NODOC)
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute).toHaveBeenCalledTimes(1)
    expect(contribute.mock.calls[0][0]).toMatchObject({ type: 'missing', basename: null, directory: '.' })
  })

  it('说明预填被清空后提交：照样拦下，不发请求', async () => {
    const w = await mountDlg(NODOC)
    await desc(w).setValue('   ')
    await w.get('form').trigger('submit')
    await flushPromises()
    expect(contribute).not.toHaveBeenCalled()
    expect(w.get('[role="alert"]').text()).toBe('说明必填：说清楚哪里不对。')
  })
})
