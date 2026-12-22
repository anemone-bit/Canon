import { defineStore } from 'pinia'
import { computed, ref, watch } from 'vue'

import {
  DARK_QUERY,
  THEME_KEY,
  applyScheme,
  parseChoice,
  resolveScheme,
  systemPrefersDark,
  type ThemeChoice,
} from '../lib/theme'

function stored(): ThemeChoice {
  try {
    return parseChoice(localStorage.getItem(THEME_KEY))
  } catch {
    // 隐私模式 / 禁了站点数据时 localStorage 会直接抛，当跟随系统。
    return 'system'
  }
}

/**
 * 外观：跟随系统 / 浅色 / 深色三档（「我的」里的开关）。
 *
 * 选择记在这台浏览器的 localStorage 里，不跟账号走——同一个人在两台电脑上想要的未必一样。
 * 「跟随系统」不存（删掉那一项），以后改默认也不会被旧值卡住。
 * main.ts 启动时就建这个 store：登录页没有侧栏，也得跟着系统切深浅色、跟着别的标签页改。
 */
export const useTheme = defineStore('theme', () => {
  const choice = ref<ThemeChoice>(stored())
  const systemDark = ref(systemPrefersDark())
  /** 页面实际是哪一档 */
  const scheme = computed(() => resolveScheme(choice.value, systemDark.value))

  // 同步落到页面上：画布、mermaid 在微任务里听 data-theme，得保证它们醒来时属性已经换好。
  watch(scheme, applyScheme, { immediate: true, flush: 'sync' })

  function set(next: ThemeChoice) {
    choice.value = next
    try {
      if (next === 'system') localStorage.removeItem(THEME_KEY)
      else localStorage.setItem(THEME_KEY, next)
    } catch {
      /* 记不住就只管这一次，不值得为此报错 */
    }
  }

  if (typeof window.matchMedia === 'function') {
    // 别的测试里 matchMedia 是只带 matches 的假对象，没有 addEventListener。
    window.matchMedia(DARK_QUERY).addEventListener?.('change', (event) => {
      systemDark.value = event.matches
    })
  }
  // 另一个标签页改了外观，这边跟着变（storage 事件只发给别的标签页）。
  window.addEventListener('storage', (event) => {
    if (event.key === THEME_KEY) choice.value = parseChoice(event.newValue)
  })

  return { choice, scheme, set }
})
