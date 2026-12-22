import { readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

import { contrastRatio, overlay, parseTokens, resolveToken } from '../lib/contrast'

/**
 * 纸面配色的对比度守门。
 *
 * 正文级文字 × 它会落在的每一种底色，浅色深色各过一遍，低于 WCAG AA 的 4.5:1 就红。
 * 深色块只覆盖了一部分 token，所以深色按「浅色打底、深色覆盖」合并后再查。
 */
const css = readFileSync(join(process.cwd(), 'src/styles/base.css'), 'utf8')
const { light, dark } = parseTokens(css)
const MODES: Record<string, Record<string, string>> = { 浅色: light, 深色: { ...light, ...dark } }

const TEXT_ON: Array<[string, string[]]> = [
  ['--fg', ['--bg', '--surface', '--ground', '--bg-soft', '--bg-sunken']],
  // --accent-soft：MCP token 刚签出来的那块是浅蓝底，里面「怎么填进客户端」那行是次要文字色。
  ['--fg-mid', ['--bg', '--surface', '--ground', '--bg-soft', '--bg-sunken', '--accent-soft']],
  // --code-bg：代码块顶栏（.codelang / .code-copy 空闲态）落在 .codeblock 的底色上。
  ['--fg-dim', ['--bg', '--surface', '--bg-soft', '--bg-sunken', '--code-bg']],
  ['--link', ['--bg', '--surface', '--bg-soft', '--accent-soft']],
  // --ground：图标栏悬停；--seg-on：分段控件选中的那一格；--accent-soft：目录树当前项。
  ['--accent', ['--bg', '--surface', '--ground', '--seg-on', '--accent-soft']],
  ['--ok', ['--ok-bg']],
  ['--warn', ['--warn-bg']],
  // --surface：库健康断链目标的红字直接落在白卡片上。
  ['--bad', ['--bad-bg', '--surface']],
  ['--code-fg', ['--code-bg', '--bg']],
  // 检索命中高亮：标题是链接色、片段是次要文字色，都会落在 --mark 上。
  // --fg-dim 落在 --mark 上不到 4.5，所以路径、元信息这类弱化文字不做高亮。
  ['--fg', ['--mark']],
  ['--fg-mid', ['--mark']],
  ['--link', ['--mark']],
  // 问答：用户消息是正文色落在浅蓝气泡上；工具调用失败那行是 --warn 直接落在
  // 白底上（原来只查过它落在 --warn-bg 上）。
  ['--fg', ['--accent-soft']],
  ['--warn', ['--bg', '--surface', '--bg-soft']],
]

/**
 * 叠在半透明底上的字：行悬停的 --hover、会话历史当前项的 --nav-on 是 rgba()，要先压到
 * 下面那层不透明的底色上再算。目录树悬停时的篇数（--fg-dim 落在 --hover 叠 --bg-soft 上）从前浅色
 * 4.47、深色 4.43，深色表格悬停行 4.50——都没进过这张表。
 */
const TEXT_ON_OVERLAY: Array<[string, string, string[]]> = [
  ['--fg-dim', '--hover', ['--bg', '--bg-soft', '--surface']],
  ['--fg-dim', '--nav-on', ['--bg']],
  ['--fg-mid', '--hover', ['--bg', '--bg-soft', '--surface']],
  ['--fg-mid', '--nav-on', ['--bg', '--bg-soft']],
]

/** 实心底上压白字的那几种：主按钮、主按钮悬停、危险主按钮。 */
const WHITE_ON = ['--accent-solid', '--accent-hover', '--bad-solid']

for (const [mode, tokens] of Object.entries(MODES)) {
  describe(`${mode}模式`, () => {
    const pairs = TEXT_ON.flatMap(([fg, bgs]) => bgs.map((bg) => [fg, bg] as [string, string]))

    it.each(pairs)('%s 落在 %s 上 ≥ 4.5:1', (fg, bg) => {
      const ratio = contrastRatio(resolveToken(tokens, fg), resolveToken(tokens, bg))
      expect(ratio).toBeGreaterThanOrEqual(4.5)
    })

    it.each(WHITE_ON)('白字落在 %s 上 ≥ 4.5:1', (bg) => {
      expect(contrastRatio('#ffffff', resolveToken(tokens, bg))).toBeGreaterThanOrEqual(4.5)
    })

    const layered = TEXT_ON_OVERLAY.flatMap(([fg, top, bases]) =>
      bases.map((base) => [fg, top, base] as [string, string, string]),
    )

    it.each(layered)('%s 落在 %s 叠 %s 上 ≥ 4.5:1', (fg, top, base) => {
      const under = overlay(resolveToken(tokens, top), resolveToken(tokens, base))
      expect(contrastRatio(resolveToken(tokens, fg), under)).toBeGreaterThanOrEqual(4.5)
    })
  })
}

/**
 * 深浅色只认 html 的 data-theme（「我的」里有外观开关，lib/theme.ts）。组件样式里写
 * `@media (prefers-color-scheme: dark)` 会绕过开关：选了「浅色」、系统是深色时那一处照样变深。
 * 查系统深浅色只许在 lib/theme.ts 一处（「跟随系统」那一档要用）。
 */
describe('深浅色只认 data-theme', () => {
  const root = join(process.cwd(), 'src')
  const files = readdirSync(root, { recursive: true, encoding: 'utf8' })
    .filter((f) => /\.(vue|css|ts)$/.test(f) && !/\.spec\.ts$/.test(f))
    .map((f) => f.replace(/\\/g, '/'))

  // 认的是真用上的媒体特性 `(prefers-color-scheme: …)`；注释里、报错文案里提到这个词不算。
  const QUERY = /\(\s*prefers-color-scheme\s*:/

  it('除了 lib/theme.ts，样式与代码里都不查 prefers-color-scheme', () => {
    const offenders = files.filter((f) => {
      if (f === 'lib/theme.ts') return false
      const src = readFileSync(join(root, f), 'utf8').replace(/\/\*[\s\S]*?\*\//g, '')
      return QUERY.test(src)
    })
    expect(files.length).toBeGreaterThan(50)
    expect(offenders).toEqual([])
  })
})
