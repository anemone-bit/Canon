import { afterEach, describe, expect, it } from 'vitest'

import { focusables, restoreFocus, trapTab } from './focusTrap'

function build(html: string): HTMLElement {
  const root = document.createElement('div')
  root.innerHTML = html
  document.body.appendChild(root)
  return root
}

const tab = (shiftKey = false) => new KeyboardEvent('keydown', { key: 'Tab', shiftKey, cancelable: true })

afterEach(() => {
  document.body.innerHTML = ''
})

describe('focusables：浮层里能 Tab 到的元素', () => {
  it('按文档顺序；跳过禁用的、tabindex=-1 的（自带可聚焦的按钮、链接写了 -1 也跳过）、没有 href 的链接、type=hidden、藏在 [hidden] 里的', () => {
    const root = build(`
      <a href="/a">链接</a>
      <a>没有 href</a>
      <button type="button">键</button>
      <button type="button" disabled>禁用</button>
      <div hidden><button type="button">藏着</button></div>
      <input type="text" aria-label="框" />
      <input type="hidden" />
      <span tabindex="-1">程序聚焦</span>
      <button type="button" tabindex="-1">没选中的页签</button>
      <a href="/b" tabindex="-1">菜单项</a>
      <span tabindex="0">可聚焦</span>
    `)
    expect(focusables(root).map((el) => el.textContent?.trim() || el.getAttribute('aria-label'))).toEqual([
      '链接',
      '键',
      '框',
      '可聚焦',
    ])
  })
})

describe('trapTab：Tab 在模态浮层里绕圈', () => {
  it('在最后一个上按 Tab 回到第一个；在第一个上按 Shift+Tab 到最后一个', () => {
    const root = build('<button id="a">a</button><button id="b">b</button><button id="c">c</button>')
    ;(root.querySelector('#c') as HTMLElement).focus()
    const forward = tab()
    expect(trapTab(forward, root)).toBe(true)
    expect(forward.defaultPrevented).toBe(true)
    expect(document.activeElement?.id).toBe('a')
    const back = tab(true)
    expect(trapTab(back, root)).toBe(true)
    expect(document.activeElement?.id).toBe('c')
  })

  it('中间的照常交给浏览器：不拦、不挪焦点', () => {
    const root = build('<button id="a">a</button><button id="b">b</button><button id="c">c</button>')
    ;(root.querySelector('#b') as HTMLElement).focus()
    const event = tab()
    expect(trapTab(event, root)).toBe(false)
    expect(event.defaultPrevented).toBe(false)
    expect(document.activeElement?.id).toBe('b')
  })

  it('焦点跑到浮层外面（比如点了遮罩再按 Tab）：拉回第一个；不是 Tab 的键不管', () => {
    const root = build('<button id="a">a</button><button id="b">b</button>')
    const outside = document.createElement('button')
    document.body.appendChild(outside)
    outside.focus()
    expect(trapTab(tab(), root)).toBe(true)
    expect(document.activeElement?.id).toBe('a')
    expect(trapTab(new KeyboardEvent('keydown', { key: 'Escape', cancelable: true }), root)).toBe(false)
  })
})

describe('restoreFocus：浮层关上时还焦点', () => {
  it('还给第一个还在页面上、没藏起来的候选（<body> 不算）；一个都没有就返回 null', () => {
    const gone = document.createElement('button')
    const hidden = build('<div hidden><button id="h">h</button></div>').querySelector('#h') as HTMLElement
    const menu = build('<button id="menu">menu</button>').querySelector('#menu') as HTMLElement
    expect(restoreFocus([null, document.body, gone, hidden, menu])).toBe(menu)
    expect(document.activeElement).toBe(menu)
    expect(restoreFocus([gone, undefined])).toBeNull()
  })
})
