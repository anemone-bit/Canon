/**
 * WCAG 2.x 对比度。
 *
 * 纸面配色表的每一格都标了实测对比度，这里是那个「实测」
 * 的可执行版本：`styles/tokens.spec.ts` 拿它把 base.css 里的 token 过一遍，谁改色
 * 把正文压到 4.5:1 以下，测试当场红。3.78:1 的提示文字就漏过去过。
 */

function channel(c: number): number {
  const s = c / 255
  return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4
}

/** 只认 `#rgb` / `#rrggbb`。rgba、color-mix 这类写法不在校验范围内，直接抛，免得静默算错。 */
function rgbOf(hex: string): [number, number, number] {
  const m = /^#([0-9a-f]{3}|[0-9a-f]{6})$/i.exec(hex.trim())
  if (!m) throw new Error(`不是十六进制颜色：${hex}`)
  const full = m[1].length === 3 ? [...m[1]].map((c) => c + c).join('') : m[1]
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(full.slice(i, i + 2), 16))
  return [r, g, b]
}

export function luminance(hex: string): number {
  const [r, g, b] = rgbOf(hex)
  return 0.2126 * channel(r) + 0.7152 * channel(g) + 0.0722 * channel(b)
}

/**
 * 半透明色压到不透明底色上，得到眼睛实际看到的那个颜色（`#rrggbb`，通道四舍五入）。
 *
 * 行悬停、侧栏与会话历史当前项的底是 `--hover` / `--nav-on`，写的是 rgba()：它们上面的字到底
 * 够不够深，要先把这层叠到下面的底色上再算（深色下 --fg-dim 落在悬停行上
 * 只有 4.47:1）。只认 `rgb(r, g, b)` 与 `rgba(r, g, b, a)`；别的写法直接抛。
 */
export function overlay(color: string, under: string): string {
  const m = /^rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)$/i.exec(color.trim())
  if (!m) throw new Error(`不是 rgb/rgba 颜色：${color}`)
  const alpha = m[4] === undefined ? 1 : Number(m[4])
  const base = rgbOf(under)
  const mixed = [1, 2, 3].map((group, i) => Math.round(Number(m[group]) * alpha + base[i] * (1 - alpha)))
  return `#${mixed.map((v) => v.toString(16).padStart(2, '0')).join('')}`
}

export function contrastRatio(a: string, b: string): number {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x)
  return (hi + 0.05) / (lo + 0.05)
}

/** 深色 token 块：`:root[data-theme='dark'] { … }`（引号单双、不带都认）。`:root[data-theme='dark'] select` 这类规则不算。 */
const DARK_ROOT = /:root\[data-theme=(['"]?)dark\1\]\s*\{([^}]*)\}/g
/** 浅色 token 块：光秃秃的 `:root { … }`。带属性的 `:root[…]` 后面跟的是 `[`，这里认不着。 */
const ROOT = /:root\s*\{([^}]*)\}/g

function declarations(block: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const m of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/gi)) out[m[1]] = m[2].trim()
  return out
}

/**
 * 从 base.css 里抠出浅色与深色两套 token。
 *
 * 浅色是**每一块** `:root { … }`，深色是每一块 `:root[data-theme='dark'] { … }`（深浅色
 * 由侧栏的外观开关定、写在 html 的 data-theme 上，lib/theme.ts）；各自按出现的顺序合并，同名的后写的
 * 赢——和浏览器一样。base.css 只许在末尾追加，之后改 token 都是在末尾再写一块：只认第一块的话，
 * 这道对比度门看不见改动。
 * 样式里再出现 `prefers-color-scheme` 就直接抛：那样写的深色绕得过开关，这道门也查不到它。
 * 深色块只写了要覆盖的项，调用方按 `{ ...light, ...dark }` 合并再查。
 */
export function parseTokens(css: string): {
  light: Record<string, string>
  dark: Record<string, string>
} {
  const src = css.replace(/\/\*[\s\S]*?\*\//g, '')
  if (/prefers-color-scheme/.test(src)) {
    throw new Error("深色写成 :root[data-theme='dark'] { … }，别用 prefers-color-scheme——它绕得过侧栏的外观开关")
  }
  const dark: Record<string, string> = {}
  for (const m of src.matchAll(DARK_ROOT)) Object.assign(dark, declarations(m[2]))
  const light: Record<string, string> = {}
  for (const m of src.matchAll(ROOT)) Object.assign(light, declarations(m[1]))
  return { light, dark }
}

/** 顺着 `var(--x)` 解析到最终值。缺失就抛——返回 undefined 只会让对比度算成 NaN、断言莫名其妙地过。 */
export function resolveToken(tokens: Record<string, string>, name: string): string {
  let value: string | undefined = tokens[name]
  for (let hop = 0; hop < 8 && value?.startsWith('var('); hop += 1) {
    const ref = /^var\((--[a-z0-9-]+)\)$/i.exec(value)
    value = ref ? tokens[ref[1]] : undefined
  }
  if (value === undefined) throw new Error(`token 缺失：${name}`)
  return value
}
