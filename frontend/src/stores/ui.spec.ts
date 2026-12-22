import { createPinia, setActivePinia } from 'pinia'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { nextTick } from 'vue'

import { useUi } from './ui'

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('目录树一栏：展开 / 收起', () => {
  it('什么都没存时默认展开', () => {
    expect(useUi().treeOpen).toBe(true)
  })

  it('收起会记住，下次打开还是收着的', async () => {
    useUi().toggleTree()
    await nextTick()
    expect(localStorage.getItem('canon.tree')).toBe('closed')

    setActivePinia(createPinia())
    expect(useUi().treeOpen).toBe(false)
  })

  it('localStorage 读写都抛（隐私模式）时不白屏：默认展开，切换照常', async () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('denied')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('denied')
    })
    const ui = useUi()
    expect(ui.treeOpen).toBe(true)
    ui.toggleTree()
    await nextTick()
    expect(ui.treeOpen).toBe(false)
  })
})

describe('窄屏导航抽屉', () => {
  it('默认关着，开了能关', () => {
    const ui = useUi()
    expect(ui.navDrawerOpen).toBe(false)
    ui.openNavDrawer()
    expect(ui.navDrawerOpen).toBe(true)
    ui.closeNavDrawer()
    expect(ui.navDrawerOpen).toBe(false)
  })

  it('不记忆：刷新之后就该是关着的', async () => {
    useUi().openNavDrawer()
    await nextTick()
    setActivePinia(createPinia())
    expect(useUi().navDrawerOpen).toBe(false)
  })
})

describe('接入面板（手机上从导航抽屉里打开，状态放这里）', () => {
  it('默认关着，开了能关；不记忆', async () => {
    const ui = useUi()
    expect(ui.connectOpen).toBe(false)
    ui.openConnect()
    expect(ui.connectOpen).toBe(true)
    ui.closeConnect()
    expect(ui.connectOpen).toBe(false)
    ui.openConnect()
    await nextTick()
    setActivePinia(createPinia())
    expect(useUi().connectOpen).toBe(false)
  })
})
