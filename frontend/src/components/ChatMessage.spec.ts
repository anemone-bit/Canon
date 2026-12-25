import { config, flushPromises, mount, RouterLinkStub } from '@vue/test-utils'
import type { VueWrapper } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('vue-router', () => ({
  RouterLink: { props: ['to'], template: '<a><slot /></a>' },
}))

const contribute = vi.hoisted(() => vi.fn())
const navDocs = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return { ...actual, api: { ...actual.api, contribute, nav: navDocs } }
})

import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import ChatMessage from './ChatMessage.vue'

// 有三条没传 stubs：<RouterLink> 是全局注册的组件，vi.mock('vue-router') 顶替不了它；整份文件统一用 RouterLinkStub。
config.global.stubs = { ...config.global.stubs, RouterLink: RouterLinkStub }
import type { ChatMessage as Msg } from '../lib/chatStore'

function assistantMessage(extra: Partial<Msg> = {}): Msg {
  return { role: 'assistant', content: '答完了', ...extra }
}

// jsdom 没实现 <dialog> 的模态行为（同 ContributeDialog.spec）
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

beforeEach(() => {
  setActivePinia(createPinia())
  contribute.mockReset()
  navDocs.mockReset()
})

describe('压缩灰章', () => {
  it('compacted 有值时渲染一行灰章', () => {
    const wrapper = mount(ChatMessage, {
      props: { message: assistantMessage({ compacted: 3 }) },
    })
    expect(wrapper.text()).toContain('已压缩 3 条早期工具结果')
  })

  it('对话太长、前面的没有发出去：同样一行灰字说出来', () => {
    const wrapper = mount(ChatMessage, { props: { message: assistantMessage({ trimmed: true }) } })
    expect(wrapper.get('.compacted').text()).toBe('对话太长，前面的一部分没有发给模型。')
  })

  it('没压缩就不出章', () => {
    const wrapper = mount(ChatMessage, {
      props: { message: assistantMessage() },
    })
    expect(wrapper.text()).not.toContain('已压缩')
  })
})

describe('旧会话里的私有区痕迹（私有区已移除）', () => {
  it('旧消息带着文件卡、私有区出处与私有区工具调用：照常渲染，不再画文件卡与「私有区」徽章', () => {
    const old = {
      ...assistantMessage({
        calls: [{ name: 'write_private_file', args: { filename: '笔记.md' }, state: 'ok' }],
        citations: [
          {
            basename: '笔记',
            section: null,
            provenance: {
              layer: 'kb',
              origin: 'private',
              verified: false,
              path: '笔记.md',
              evidence: null,
              baseline_date: null,
              updated: '2026-09-01',
              commit_sha: null,
              stale: false,
            },
          },
        ],
      }),
      // localStorage 里旧会话存着的文件卡片数据；ChatMessage 类型里已经没有这个字段
      files: [{ name: '笔记.md', size: 12, mode: 'overwrite', created: true }],
    } as Msg
    const wrapper = mount(ChatMessage, { props: { message: old } })
    expect(wrapper.text()).toContain('答完了')
    expect(wrapper.find('.file').exists()).toBe(false)
    expect(wrapper.text()).not.toContain('只有你看得到')
    expect(wrapper.text()).not.toContain('私有区')
  })
})

const stubs = { RouterLink: RouterLinkStub }

const call = (name: string, args: Record<string, unknown> = {}, state: 'start' | 'ok' | 'error' = 'ok') => ({
  name,
  args,
  state,
})

describe('问答消息的样子', () => {
  it('用户消息：纯文本气泡，markdown 与标签都原样显示', () => {
    const wrapper = mount(ChatMessage, {
      props: { message: { role: 'user', content: '**别加粗** <b>也别变粗</b>' } },
      global: { stubs },
    })
    const bubble = wrapper.get('.bubble.user')
    expect(bubble.text()).toBe('**别加粗** <b>也别变粗</b>')
    expect(bubble.find('b').exists()).toBe(false)
    expect(bubble.find('strong').exists()).toBe(false)
  })

  it('回答不包气泡：左上一个 ✦ 瓦片；工具轨迹折起来写「检索 N 次 · 读了 N 篇」', () => {
    const wrapper = mount(ChatMessage, {
      props: {
        message: assistantMessage({
          calls: [call('search_kb'), call('search_kb'), call('get_doc', { basename: 'account' })],
        }),
      },
      global: { stubs },
    })
    expect(wrapper.find('.head .spark').exists()).toBe(true)
    expect(wrapper.get('.trace summary').text()).toBe('检索 2 次 · 读了 1 篇')
    expect(wrapper.get('.trace').attributes('open')).toBeUndefined()
  })

  it('没调工具的回答也有 ✦ 瓦片，只是没有轨迹', () => {
    const wrapper = mount(ChatMessage, { props: { message: assistantMessage() }, global: { stubs } })
    expect(wrapper.find('.head .spark').exists()).toBe(true)
    expect(wrapper.find('.trace').exists()).toBe(false)
  })

  it('工具还在跑：摘要写「正在查 xxx…」、轨迹展开；没出正文前不给复制', () => {
    const wrapper = mount(ChatMessage, {
      props: {
        message: assistantMessage({ content: '', pending: true, calls: [call('search_kb', {}, 'start')] }),
      },
      global: { stubs },
    })
    expect(wrapper.get('.trace summary').text()).toBe('正在查 search_kb…')
    expect(wrapper.get('.trace').attributes('open')).toBeDefined()
    expect(wrapper.get('.thinking').text()).toBe('正在查 search_kb…')
    expect(wrapper.find('.acts').exists()).toBe(false)
  })

  it('正文已经在流出来但还没完（pending）：也不给复制，等答完才出', () => {
    const wrapper = mount(ChatMessage, {
      props: { message: assistantMessage({ content: '半截', pending: true }) },
      global: { stubs },
    })
    expect(wrapper.find('.acts').exists()).toBe(false)
  })

  it('出处：同一篇合成一条、编号从 1 起；只命中一节的链到那一节，命中多节的写「N 处」', () => {
    const wrapper = mount(ChatMessage, {
      props: {
        message: assistantMessage({
          citations: [
            { basename: 'account', section: 'API 面', provenance: { evidence: '源码核实' } },
            { basename: 'crm-库表结构', section: '订单表', provenance: {} },
            { basename: 'account', section: '库表', provenance: {} },
          ],
        }),
      },
      global: { stubs },
    })
    const items = wrapper.findAll('.cites li')
    expect(items.map((li) => li.get('.mention .n').text())).toEqual(['1', '2'])
    expect(items[0].text()).toContain('2 处')
    const links = wrapper.findAllComponents(RouterLinkStub).filter((l) => l.classes('mention'))
    expect(links.map((l) => l.props('to'))).toEqual([
      '/doc/account',
      `/doc/${encodeURIComponent('crm-库表结构')}#${encodeURIComponent('订单表')}`,
    ])
  })

  it('出处里像标签的篇名按文字显示，不变成元素', () => {
    const wrapper = mount(ChatMessage, {
      props: {
        message: assistantMessage({
          citations: [{ basename: '<img src=x onerror=alert(1)>', section: null, provenance: {} }],
        }),
      },
      global: { stubs },
    })
    expect(wrapper.find('img').exists()).toBe(false)
    expect(wrapper.get('.mention').text()).toContain('<img src=x onerror=alert(1)>')
  })

  it('复制是常驻的幽灵小按钮，不再等鼠标移上来才出现', () => {
    const wrapper = mount(ChatMessage, { props: { message: assistantMessage() }, global: { stubs } })
    const copy = wrapper.get('.acts button')
    expect(copy.text()).toBe('复制')
    expect(copy.classes()).toEqual(expect.arrayContaining(['ghost', 'small']))
  })

  it('降级与对不上的出处：都是警示 callout，话一个字不改', () => {
    const wrapper = mount(ChatMessage, {
      props: {
        message: assistantMessage({ fallback: { reason: '超时', results: [] }, unsourced: ['[[不存在]]'] }),
      },
      global: { stubs },
    })
    expect(wrapper.get('.fallback .notice-warn').text()).toBe(
      '模型没能回答（超时）。下面是已经检索到的结果——这不是回答。',
    )
    const unsourced = wrapper.get('.unsourced')
    expect(unsourced.classes()).toContain('notice-warn')
    expect(unsourced.text()).toContain('已按纯文本处理，不要当成引用：')
    expect(unsourced.text()).toContain('[[不存在]]')
  })
})

describe('问答里的「报缺口」（知识缺口）', () => {
  const QUESTION = 'crm 的退款怎么对账？'
  const prov = (path: string) => ({ layer: 'kb', verified: true, path, evidence: null, stale: false })
  const cited = (basename: string, path: string) => ({ basename, section: null, provenance: prov(path) })

  function writeback(on: boolean) {
    useSession().session = {
      user_id: 'zhangsan',
      roles: ['dev'],
      scopes: [],
      is_admin: false,
      index: { commit_sha: null, indexed_at: null, age_minutes: null, behind: false },
      stale_days: 90,
      llm_ready: true,
      writeback: { enabled: on, ready: on, reason: null },
    }
  }

  let wrapper: VueWrapper | null = null
  const mountAnswer = (message: Msg, question: string | undefined = QUESTION) => {
    wrapper = mount(ChatMessage, { props: { message, question }, attachTo: document.body, global: { stubs } })
    return wrapper
  }
  /** 答完了、有出处、正常结束：不该亮提示条的那种回答。 */
  const fine = (extra: Partial<Msg> = {}) =>
    assistantMessage({
      calls: [call('search_kb'), call('get_doc', { basename: 'crm-Foo' })],
      citations: [cited('crm-Foo', 'program/apis/crm/crm-Foo.md')],
      stop: 'end_turn',
      ...extra,
    })
  const ENTRY = '没答上来？报个缺口'
  const entryButton = (w: VueWrapper) => w.findAll('.gapentry button').find((b) => b.text().includes('报个缺口'))!

  beforeEach(() => {
    writeback(true)
    // 侧栏早就拉好的文档清单（点开报缺口时只读它，不再请求）
    useNav().docs = [
      { path: 'program/apis/crm/crm-Foo.md', basename: 'crm-Foo', title: 'Foo', dir: 'program/apis/crm', zone: 'program' },
      { path: 'program/apis/crm/crm-Bar.md', basename: 'crm-Bar', title: 'Bar', dir: 'program/apis/crm', zone: 'program' },
      { path: 'llm/services/pay.md', basename: 'pay', title: 'pay', dir: 'llm/services', zone: 'llm' },
    ]
    contribute.mockResolvedValue({ accepted: true, id: 71, status: 'pending', triage: 'queued' })
  })

  afterEach(() => {
    wrapper?.unmount()
    wrapper = null
  })

  it('每条答完的回答下面有一个次要按钮「没答上来？报个缺口」；有出处、正常结束的回答它不是提示条', () => {
    const w = mountAnswer(fine())
    expect(w.find('.gapentry.nudge').exists()).toBe(false)
    const button = entryButton(w)
    expect(button.text()).toBe(ENTRY)
    expect(button.classes()).toEqual(expect.arrayContaining(['ghost', 'small']))
  })

  it('还在生成中不显示入口；答完（pending 落下）才出现', async () => {
    const w = mountAnswer(fine({ pending: true }))
    expect(w.find('.gapentry').exists()).toBe(false)
    await w.setProps({ message: fine({ pending: false }) })
    expect(w.find('.gapentry').exists()).toBe(true)
  })

  it('写回没开不显示入口（提交出去也没人审）；用户自己的消息也没有', () => {
    writeback(false)
    expect(mountAnswer(fine()).find('.gapentry').exists()).toBe(false)
    wrapper?.unmount()
    writeback(true)
    const w = mountAnswer({ role: 'user', content: QUESTION })
    expect(w.find('.gapentry').exists()).toBe(false)
  })

  it('查了（调过工具）却一篇出处都没有：入口亮成提示条，话是「没在库里找到依据」', () => {
    const w = mountAnswer(assistantMessage({ calls: [call('search_kb')], stop: 'end_turn' }))
    const bar = w.get('.gapentry.nudge')
    expect(bar.classes()).toContain('notice')
    expect(bar.text()).toContain('这次没在库里找到依据。可以报个缺口，让维护的人知道缺了什么。')
    expect(entryButton(w).text()).toBe(ENTRY)
  })

  it('压根没去查（一次工具都没调：寒暄、反问）：没有出处不亮提示条，也不说「没找到依据」；普通的次要按钮还在', () => {
    const w = mountAnswer(assistantMessage({ content: '你好！想查点什么？', stop: 'end_turn' }))
    expect(w.find('.gapentry.nudge').exists()).toBe(false)
    expect(w.text()).not.toContain('没在库里找到依据')
    const button = entryButton(w)
    expect(button.text()).toBe(ENTRY)
    expect(button.classes()).toEqual(expect.arrayContaining(['ghost', 'small']))
  })

  it('没调工具、但有对不上的引用：照样亮提示条，话不说「没找到依据」（没查过，不能说库里没有）', () => {
    const w = mountAnswer(assistantMessage({ unsourced: ['[[不存在]]'], stop: 'end_turn' }))
    const bar = w.get('.gapentry.nudge')
    expect(bar.text()).toContain('可以报个缺口，让维护的人知道缺了什么。')
    expect(bar.text()).not.toContain('没在库里找到依据')
  })

  it.each([
    ['有对不上的引用', { unsourced: ['[[不存在]]'] }],
    ['步数用尽', { stop: 'max_steps' }],
    ['降级成结果列表', { fallback: { reason: '超时', results: [] } }],
  ])('%s：也亮成提示条（有出处也一样）', (_name, extra) => {
    const w = mountAnswer(fine(extra as Partial<Msg>))
    const bar = w.get('.gapentry.nudge')
    expect(bar.text()).toContain('可以报个缺口，让维护的人知道缺了什么。')
    expect(bar.text()).not.toContain('没在库里找到依据')
    expect(entryButton(w).text()).toBe(ENTRY)
  })

  it('传输层失败（网络 / 浏览器侧，fallback.transport）：库里并不缺东西，不亮提示条、也不说「没找到依据」；普通的次要按钮还在', () => {
    const transport = { reason: 'Failed to fetch', results: [], transport: true }
    // 流断在工具调用之后、还没有出处：以前会被当成「查了却没找到」
    const cut = mountAnswer(assistantMessage({ calls: [call('search_kb')], fallback: transport }))
    expect(cut.find('.gapentry.nudge').exists()).toBe(false)
    expect(cut.text()).not.toContain('没在库里找到依据')
    expect(cut.text()).not.toContain('可以报个缺口')
    expect(entryButton(cut).classes()).toEqual(expect.arrayContaining(['ghost', 'small']))
    // 错误原因照旧摆在回答里
    expect(cut.get('.fallback .notice-warn').text()).toContain('Failed to fetch')
    wrapper?.unmount()
    // 有出处也一样
    const cited_ = mountAnswer(fine({ fallback: transport }))
    expect(cited_.find('.gapentry.nudge').exists()).toBe(false)
    expect(entryButton(cited_).text()).toBe(ENTRY)
  })

  it('真降级（服务端发的 fallback 事件，没有 transport 标记）照样亮；标记出现之前存下的会话没有这个字段，行为与以前一致', () => {
    const real = mountAnswer(assistantMessage({ calls: [call('search_kb')], fallback: { reason: '超时', results: [] } }))
    const bar = real.get('.gapentry.nudge')
    expect(bar.text()).toContain('可以报个缺口，让维护的人知道缺了什么。')
    expect(bar.text()).not.toContain('没在库里找到依据')
  })

  it('点了只是打开对话框：不发任何请求；说明预填这条回答对应的问题原文，对话框里写明「这段会提交给审核人」', async () => {
    const w = mountAnswer(fine())
    expect(w.find('dialog').exists()).toBe(false)
    await entryButton(w).trigger('click')
    await flushPromises()
    expect(contribute).not.toHaveBeenCalled()
    expect(navDocs).not.toHaveBeenCalled()
    const dialog = w.get('dialog')
    expect((dialog.element as HTMLDialogElement).open).toBe(true)
    expect((dialog.get('textarea').element as HTMLTextAreaElement).value).toBe(QUESTION)
    expect(dialog.get('.doc').text()).toContain('这段会提交给审核人')
    expect(dialog.get('.fixedtype').text()).toBe('缺了什么')
  })

  it('目录默认是这轮回答引用的文档里出现最多的那个目录；候选是自己看得见的目录', async () => {
    const w = mountAnswer(
      fine({
        citations: [
          cited('crm-Foo', 'program/apis/crm/crm-Foo.md'),
          cited('crm-Bar', 'program/apis/crm/crm-Bar.md'),
          cited('pay', 'llm/services/pay.md'),
        ],
      }),
    )
    await entryButton(w).trigger('click')
    await flushPromises()
    const select = w.get('dialog select')
    expect((select.element as HTMLSelectElement).value).toBe('program/apis/crm')
    expect(select.findAll('option').map((o) => o.text())).toEqual(['program/apis/crm', '根目录', 'llm/services'])
  })

  it('同一篇引了好几节只算一篇：2 篇 llm/services 压过 1 篇引了三节的 crm', async () => {
    const w = mountAnswer(
      fine({
        citations: [
          { ...cited('crm-Foo', 'program/apis/crm/crm-Foo.md'), section: 'A' },
          { ...cited('crm-Foo', 'program/apis/crm/crm-Foo.md'), section: 'B' },
          { ...cited('crm-Foo', 'program/apis/crm/crm-Foo.md'), section: 'C' },
          cited('pay', 'llm/services/pay.md'),
          cited('pay2', 'llm/services/pay2.md'),
        ],
      }),
    )
    await entryButton(w).trigger('click')
    await flushPromises()
    expect((w.get('dialog select').element as HTMLSelectElement).value).toBe('llm/services')
  })

  it('一篇都没命中：默认根目录；降级结果里的命中也算', async () => {
    const none = mountAnswer(assistantMessage({ calls: [call('search_kb')] }))
    await entryButton(none).trigger('click')
    await flushPromises()
    expect((none.get('dialog select').element as HTMLSelectElement).value).toBe('.')
    none.unmount()

    const degraded = mountAnswer(
      assistantMessage({
        fallback: {
          reason: '超时',
          results: [{ basename: 'pay', title: 'pay', snippet: '…', provenance: prov('llm/services/pay.md') }],
        },
      }),
    )
    await entryButton(degraded).trigger('click')
    await flushPromises()
    expect((degraded.get('dialog select').element as HTMLSelectElement).value).toBe('llm/services')
  })

  it('点「提交」才发出请求：一条普通的 missing 贡献，说明就是（可能改过的）问题原文，不挂文档；关掉对话框', async () => {
    const w = mountAnswer(fine())
    await entryButton(w).trigger('click')
    await flushPromises()
    await w.get('dialog textarea').setValue(`${QUESTION}（补充：对账周期是 T+1）`)
    await w.get('dialog form').trigger('submit')
    await flushPromises()
    expect(contribute).toHaveBeenCalledTimes(1)
    expect(contribute).toHaveBeenCalledWith({
      type: 'missing',
      description: `${QUESTION}（补充：对账周期是 T+1）`,
      basename: null,
      directory: 'program/apis/crm',
      quote: null,
      quote_section: null,
      suggestion: null,
    })
    expect(w.find('dialog').exists()).toBe(false)
  })

  it('取消：对话框收起、什么都没发', async () => {
    const w = mountAnswer(fine())
    await entryButton(w).trigger('click')
    await flushPromises()
    await w.get('dialog').findAll('button').find((b) => b.text() === '取消')!.trigger('click')
    expect(w.find('dialog').exists()).toBe(false)
    expect(contribute).not.toHaveBeenCalled()
  })
})
