import { mount, RouterLinkStub } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const push = vi.hoisted(() => vi.fn())

vi.mock('vue-router', async (importOriginal) => ({
  ...(await importOriginal<typeof import('vue-router')>()),
  useRouter: () => ({ push }),
}))

import { useAgent } from '../../stores/agent'
import { useSession } from '../../stores/session'
import type { Session } from '../../types'
import BoardSearch from './BoardSearch.vue'

const mountWith = (tags: string[] = []) =>
  mount(BoardSearch, { props: { tags }, global: { stubs: { RouterLink: RouterLinkStub } } })

beforeEach(() => {
  setActivePinia(createPinia())
  push.mockReset()
})

describe('首页大搜索框', () => {
  it('# 开头按标签浏览', async () => {
    const wrapper = mountWith()
    await wrapper.get('input').setValue('#acme/crm')
    await wrapper.get('form').trigger('submit')
    expect(push).toHaveBeenCalledWith({ name: 'search', query: { tag: 'acme/crm' } })
  })

  it('其余按全文检索，前后空白去掉', async () => {
    const wrapper = mountWith()
    await wrapper.get('input').setValue('  账户权限 ')
    await wrapper.get('form').trigger('submit')
    expect(push).toHaveBeenCalledWith({ name: 'search', query: { q: '账户权限' } })
  })

  it('空串什么都不做', async () => {
    const wrapper = mountWith()
    await wrapper.get('input').setValue('   ')
    await wrapper.get('form').trigger('submit')
    expect(push).not.toHaveBeenCalled()
  })

  it('常用标签一个个链到按标签浏览', () => {
    const links = mountWith(['acme/crm', 'jpy']).findAllComponents(RouterLinkStub)
    expect(links.map((l) => l.props('to'))).toEqual([
      { name: 'search', query: { tag: 'acme/crm' } },
      { name: 'search', query: { tag: 'jpy' } },
    ])
    expect(links[0].text()).toBe('acme/crm')
  })

  it('没有标签就不画那一行', () => {
    expect(mountWith([]).find('.tagrow').exists()).toBe(false)
  })
})

describe('搜索框里的「问答」', () => {
  function ready(llm_ready: boolean) {
    useSession().session = { user_id: 'lisi', llm_ready } as Session
    const agent = useAgent()
    return { agent, start: vi.spyOn(agent, 'start'), send: vi.spyOn(agent, 'send').mockResolvedValue() }
  }

  it('框里有字：打开抽屉，新开一段把这句话问出去，框清空', async () => {
    const { agent, start, send } = ready(true)
    const wrapper = mountWith()
    await wrapper.get('input').setValue(' 退款怎么走 ')
    await wrapper.get('.ask').trigger('click')
    expect(agent.drawerOpen).toBe(true)
    expect(start).toHaveBeenCalledOnce()
    expect(send).toHaveBeenCalledWith('退款怎么走')
    expect(wrapper.get('input').element.value).toBe('')
  })

  it('框是空的、或者问答没配好：只打开抽屉，字留着', async () => {
    const { agent, send } = ready(false)
    const wrapper = mountWith()
    await wrapper.get('input').setValue('退款怎么走')
    await wrapper.get('.ask').trigger('click')
    expect(agent.drawerOpen).toBe(true)
    expect(send).not.toHaveBeenCalled()
    expect(wrapper.get('input').element.value).toBe('退款怎么走')
  })

  it('一句话太长服务端不收：不开新会话，字留着', async () => {
    const { agent, start, send } = ready(true)
    const wrapper = mountWith()
    const long = '长'.repeat(20_001)
    await wrapper.get('input').setValue(long)
    await wrapper.get('.ask').trigger('click')
    expect(start).not.toHaveBeenCalled()
    expect(send).not.toHaveBeenCalled()
    expect(agent.drawerOpen).toBe(false)
    expect(wrapper.get('input').element.value).toBe(long)
  })
})
