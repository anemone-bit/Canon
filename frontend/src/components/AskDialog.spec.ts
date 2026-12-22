import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { mount } from '@vue/test-utils'
import { beforeAll, describe, expect, it } from 'vitest'

import AskDialog from './AskDialog.vue'

// jsdom 没实现 <dialog> 的模态行为。这里只补上两个方法——测的是「问一句、
// 等一个答案」这条契约，不是浏览器怎么画遮罩。
beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () {
    this.open = true
  }
  HTMLDialogElement.prototype.close = function () {
    this.open = false
  }
})

async function open(options: Parameters<InstanceType<typeof AskDialog>['ask']>[0]) {
  const wrapper = mount(AskDialog, { attachTo: document.body })
  const promise = (wrapper.vm as any).ask(options)
  await wrapper.vm.$nextTick()
  await wrapper.vm.$nextTick()
  return { wrapper, promise }
}

describe('站内确认框', () => {
  it('确认返回 true，取消返回 null', async () => {
    const a = await open({ title: '删除会话', danger: true })
    await a.wrapper.find('button[type="submit"]').trigger('submit')
    expect(await a.promise).toBe(true)

    const b = await open({ title: '删除会话' })
    await b.wrapper.find('button.ghost').trigger('click')
    expect(await b.promise).toBeNull()
  })

  it('改名框返回填的内容，且去掉首尾空白', async () => {
    const { wrapper, promise } = await open({ title: '改名', input: '旧名字' })
    const field = wrapper.find('input')
    expect((field.element as HTMLInputElement).value).toBe('旧名字')
    await field.setValue('  新名字  ')
    await wrapper.find('form').trigger('submit')
    expect(await promise).toBe('新名字')
  })

  it('空名字不让提交——按钮是灰的，回车也不生效', async () => {
    const { wrapper, promise } = await open({ title: '改名', input: '旧名字' })
    await wrapper.find('input').setValue('   ')
    const submit = wrapper.find('button[type="submit"]')
    expect(submit.attributes('disabled')).toBeDefined()

    await wrapper.find('form').trigger('submit')
    // 还开着，没有 resolve
    expect(wrapper.find('form').exists()).toBe(true)

    await wrapper.find('input').setValue('救回来了')
    await wrapper.find('form').trigger('submit')
    expect(await promise).toBe('救回来了')
  })

  it('Esc / 点背景关掉，也要把 promise 收尾——不然调用方会一直等下去', async () => {
    const { wrapper, promise } = await open({ title: '删除' })
    await wrapper.find('dialog').trigger('cancel')
    expect(await promise).toBeNull()
  })

  it('文案按传进来的走，危险动作的按钮带 danger', async () => {
    const { wrapper } = await open({
      title: '清空全部历史',
      message: '3 段会话会被抹掉。',
      confirmLabel: '全部清空',
      danger: true,
    })
    expect(wrapper.text()).toContain('清空全部历史')
    expect(wrapper.text()).toContain('3 段会话会被抹掉。')
    const submit = wrapper.find('button[type="submit"]')
    expect(submit.text()).toBe('全部清空')
    expect(submit.classes()).toContain('danger')
  })
})

describe('确认框的样子', () => {
  it('确认键是主按钮；危险动作叠 danger，整颗变红', async () => {
    const a = await open({ title: '删除会话', danger: true })
    expect(a.wrapper.find('button[type="submit"]').classes()).toEqual(
      expect.arrayContaining(['primary', 'danger']),
    )

    const b = await open({ title: '改名', input: '旧名字' })
    const submit = b.wrapper.find('button[type="submit"]')
    expect(submit.classes()).toContain('primary')
    expect(submit.classes()).not.toContain('danger')
  })

  it('组件不再自己给危险键上色：红底只由 base.css 的 button.primary.danger 给', () => {
    // 以前这里读 --bad：深色下它是浅粉 #f08a84，压白字看不清。--bad-solid 白字的对比度
    // 由 styles/tokens.spec.ts 在查；只要组件里没有自己的覆盖，深色就不会再出问题。
    const src = readFileSync(join(process.cwd(), 'src/components/AskDialog.vue'), 'utf8')
    const style = src.slice(src.indexOf('<style'))
    expect(style).not.toMatch(/\.danger/)
    expect(style).not.toMatch(/var\(--bad[,)]/)
  })
})

describe('确认框的名字（读屏从前只念「对话框」）', () => {
  it('aria-labelledby 指标题、aria-describedby 指说明', async () => {
    const { wrapper } = await open({ title: '删除会话', message: '删了就找不回来了。', danger: true })
    const dlg = wrapper.get('dialog')
    // useId 按 app 编号，这份 spec 里别的用例挂上的对话框没卸载、编号会撞：只在这一个对话框里找
    expect(dlg.get(`[id="${dlg.attributes('aria-labelledby')}"]`).text()).toBe('删除会话')
    expect(dlg.get(`[id="${dlg.attributes('aria-describedby')}"]`).text()).toBe('删了就找不回来了。')
    wrapper.unmount()
  })

  it('没有说明就不挂 aria-describedby', async () => {
    const { wrapper } = await open({ title: '会话改名', input: 'x' })
    expect(wrapper.get('dialog').attributes('aria-labelledby')).toBeTruthy()
    expect(wrapper.get('dialog').attributes('aria-describedby')).toBeUndefined()
    wrapper.unmount()
  })
})
