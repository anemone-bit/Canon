import { defineStore } from 'pinia'
import { ref, watch } from 'vue'

const KEY = 'canon.tree'

function initial(): boolean {
  try {
    return localStorage.getItem(KEY) !== 'closed'
  } catch {
    // 隐私模式 / 禁了站点数据时 localStorage 会直接抛，默认展开就好。
    return true
  }
}

export const useUi = defineStore('ui', () => {
  /** 桌面上读文档时，纸左边那一栏目录树开没开。记在浏览器里；没有树的页面不受影响。 */
  const treeOpen = ref(initial())

  /** 窄屏（≤900px）的导航抽屉。不记忆：刷新之后就该是关着的。 */
  const navDrawerOpen = ref(false)

  /**
   * 接入面板（ConnectFab）开没开。放在这里而不是组件里：组件外面也要能开它——手机上球不浮在页面上，
   * 面板从导航抽屉底部的插头键打开；两个入口开的是同一个面板、同一份缓存的明文。
   * 不记忆。
   */
  const connectOpen = ref(false)

  /**
   * 「允许写入」的选择（接入球里的勾选框）。接入 token 的槽位全站只有一个，技能页「顺带接入」签的也是它——
   * 两处必须用同一份选择，否则技能页每次都会悄悄把接入球那边配好的可写接入降成只读。不记忆（刷新回只读）。
   */
  const connectAllowWrite = ref(false)

  watch(treeOpen, (open) => {
    try {
      localStorage.setItem(KEY, open ? 'open' : 'closed')
    } catch {
      /* 记不住就算了，不值得为此报错 */
    }
  })

  function toggleTree() {
    treeOpen.value = !treeOpen.value
  }

  function openNavDrawer() {
    navDrawerOpen.value = true
  }

  function closeNavDrawer() {
    navDrawerOpen.value = false
  }

  function openConnect() {
    connectOpen.value = true
  }

  function closeConnect() {
    connectOpen.value = false
  }

  /** 换人时收回开着的面板与临时选择；treeOpen 是这台浏览器的偏好，不动。 */
  function reset() {
    navDrawerOpen.value = false
    connectOpen.value = false
    connectAllowWrite.value = false
  }

  return {
    treeOpen,
    navDrawerOpen,
    connectOpen,
    connectAllowWrite,
    toggleTree,
    openNavDrawer,
    closeNavDrawer,
    openConnect,
    closeConnect,
    reset,
  }
})
