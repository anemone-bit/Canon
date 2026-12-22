import { mount } from '@vue/test-utils'
import { describe, expect, it } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

import type { SkillCard } from '../../types'
import SkillCardView from './SkillCardView.vue'

const Stub = { template: '<div />' }

function card(over: Partial<SkillCard> = {}): SkillCard {
  return {
    version: '1.3.0',
    changes: '加了 setup 流程',
    needs_canon: true,
    requires: ['python>=3.10', 'git'],
    setup: '第一步：复制配置\n第二步：填 token',
    check: 'python bin/fmkb.py config',
    user_todo: ['填写 config.local.toml', '重启 agent'],
    recommends: ['my-tester', 'tracker'],
    ...over,
  }
}

function mountCard(c: SkillCard) {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/:p(.*)*', component: Stub }] })
  return mount(SkillCardView, { props: { card: c }, global: { plugins: [router] } })
}

describe('SkillCardView：安装卡', () => {
  it('需要 canon、依赖、装后步骤、自检、要你自己做的都渲染出来', () => {
    const w = mountCard(card())
    const text = w.text()
    expect(text).toContain('需要 canon')
    expect(text).toContain('python>=3.10')
    expect(text).toContain('git')
    expect(text).toContain('第一步：复制配置')
    expect(text).toContain('python bin/fmkb.py config')
    expect(text).toContain('填写 config.local.toml')
    expect(text).toContain('重启 agent')
    expect(text).toContain('加了 setup 流程')
  })

  it('装后步骤保留换行（pre-wrap）', () => {
    const w = mountCard(card())
    const setup = w.get('[data-testid="card-setup"]')
    expect(setup.classes()).toContain('prewrap')
    expect(setup.text()).toBe('第一步：复制配置\n第二步：填 token')
  })

  it('建议同时装：每个链到 /skills/<name>', () => {
    const w = mountCard(card())
    const links = w.findAll('a[href^="/skills/"]')
    expect(links.map((a) => [a.text(), a.attributes('href')])).toEqual([
      ['my-tester', '/skills/my-tester'],
      ['tracker', '/skills/tracker'],
    ])
  })

  it('不需要 canon、各项都空：写「不需要」与「无」，不画空链接', () => {
    const w = mountCard(card({ needs_canon: false, requires: [], setup: '', check: '', user_todo: [], recommends: [], changes: '' }))
    expect(w.text()).toContain('不需要 canon')
    expect(w.findAll('.none').length).toBeGreaterThanOrEqual(5)
    expect(w.find('a').exists()).toBe(false)
  })

  it('上传者写的字都按文本显示，不变成元素', () => {
    const w = mountCard(card({ setup: '<img src=x onerror=alert(1)>', requires: ['<b>x</b>'], user_todo: ['<i>y</i>'] }))
    expect(w.find('img').exists()).toBe(false)
    expect(w.find('b').exists()).toBe(false)
    expect(w.find('i').exists()).toBe(false)
    expect(w.get('[data-testid="card-setup"]').text()).toBe('<img src=x onerror=alert(1)>')
  })
})
