/**
 * 深浅色的 DOM 这一层（推翻「只跟随系统、不加手动切换」）。
 *
 * 真正起作用的是 `<html data-theme="light|dark">`：base.css 的深色 token 只认它，样式里不再写
 * `prefers-color-scheme`（tokens.spec 把关）——否则侧栏选了「浅色」，系统是深色时那几处照样变深。
 * 选哪一档、记在哪由 stores/theme.ts 管；index.html 开头那段内联脚本在样式加载前按同一套规则先定一次，
 * 免得打开页面先白一下再变黑。
 *
 * 画布（ForceGraph）、mermaid 这类自己取色的组件不碰 store：读 currentScheme()、用 onSchemeChange()
 * 听属性变——它们的测试不必为此装 pinia。
 */
export type Scheme = 'light' | 'dark'
export type ThemeChoice = 'system' | Scheme

/** localStorage 的键。index.html 的内联脚本里写死了同一个名字，改这里要一起改。 */
export const THEME_KEY = 'canon.theme'
export const DARK_QUERY = '(prefers-color-scheme: dark)'

/** 认不出的值（没存过、被手改坏了）一律当「跟随系统」。 */
export function parseChoice(raw: string | null | undefined): ThemeChoice {
  return raw === 'light' || raw === 'dark' ? raw : 'system'
}

export function resolveScheme(choice: ThemeChoice, systemDark: boolean): Scheme {
  if (choice === 'system') return systemDark ? 'dark' : 'light'
  return choice
}

/** 系统现在是不是深色。没有 matchMedia（jsdom）当浅色。 */
export function systemPrefersDark(): boolean {
  return typeof window.matchMedia === 'function' && window.matchMedia(DARK_QUERY).matches === true
}

/**
 * 把深浅色落到页面上：`data-theme` 给样式用；`<meta name="color-scheme">` 跟着改成同一档，
 * 样式表到之前浏览器画的底色、滚动条也就不会和选择对着干。
 */
export function applyScheme(scheme: Scheme): void {
  const root = document.documentElement
  if (root.dataset.theme !== scheme) root.dataset.theme = scheme
  document.querySelector('meta[name="color-scheme"]')?.setAttribute('content', scheme)
}

/** 页面现在是哪一档。还没定过（测试里）当浅色。 */
export function currentScheme(): Scheme {
  return document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light'
}

/**
 * 深浅色一变就回调一次（拿到的是变过之后的那一档）。返回摘掉监听的函数——组件卸载时要调，
 * 不然每进一次页面就多挂一个。回调在微任务里跑，那时样式已经换过，getComputedStyle 读到的是新值。
 */
export function onSchemeChange(callback: (scheme: Scheme) => void): () => void {
  let last = currentScheme()
  const observer = new MutationObserver(() => {
    const now = currentScheme()
    if (now === last) return
    last = now
    callback(now)
  })
  observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] })
  return () => observer.disconnect()
}
