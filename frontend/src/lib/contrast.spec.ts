import { describe, expect, it } from 'vitest'

import { contrastRatio, luminance, overlay, parseTokens, resolveToken } from './contrast'

describe('对比度', () => {
  it('黑白是 21:1', () => {
    expect(contrastRatio('#000000', '#ffffff')).toBeCloseTo(21, 5)
  })

  it('与参数顺序无关', () => {
    expect(contrastRatio('#ffffff', '#6d4aff')).toBeCloseTo(contrastRatio('#6d4aff', '#ffffff'), 10)
  })

  it('白字压在一个实心色上，算出来的数与实测一致（5.15:1）', () => {
    const ratio = contrastRatio('#6d4aff', '#ffffff')
    expect(ratio).toBeGreaterThan(5.1)
    expect(ratio).toBeLessThan(5.2)
  })

  it('三位简写与六位写法等价', () => {
    expect(luminance('#abc')).toBeCloseTo(luminance('#aabbcc'), 10)
  })

  it('不认的写法直接抛，不静默算错', () => {
    expect(() => luminance('rgba(0, 0, 0, .5)')).toThrow()
  })
})

describe('从 base.css 抠 token', () => {
  const css = `
    /* --fake: #000000; 注释里的不算 */
    :root { --bg: #ffffff; --fg: #111111;  --link: var(--accent); --accent: #6d4aff; }
    :root[data-theme='dark'] { --bg: #191918; --fg: #e8e6e1; }
  `
  const tokens = parseTokens(css)

  it('浅色是光秃秃的 :root，一行多条也认', () => {
    expect(tokens.light['--bg']).toBe('#ffffff')
    expect(tokens.light['--fg']).toBe('#111111')
  })

  it("深色取 :root[data-theme='dark']，不混进浅色", () => {
    expect(tokens.dark['--bg']).toBe('#191918')
    expect(tokens.light['--fg']).toBe('#111111')
  })

  it('data-theme 的引号单双、不带都认', () => {
    for (const q of ['"', '']) {
      expect(parseTokens(`:root[data-theme=${q}dark${q}] { --bg: #000000; }`).dark['--bg']).toBe('#000000')
    }
  })

  it('注释里的声明不算', () => {
    expect(tokens.light['--fake']).toBeUndefined()
  })

  it('var() 引用顺着解析到底', () => {
    expect(resolveToken(tokens.light, '--link')).toBe('#6d4aff')
  })

  it('缺失的 token 直接抛，而不是返回 undefined 让对比度算成 NaN', () => {
    expect(() => resolveToken(tokens.light, '--nope')).toThrow('--nope')
  })
})

describe('base.css 末尾追加的 token', () => {
  it('后写的 :root 覆盖前面的：base.css 只许末尾追加，改 token 靠在末尾再写一块', () => {
    const css = `
      :root { --fg-dim: #6f6c65; --bg: #ffffff; }
      body { color: red; }
      :root { --fab-size: 46px; }
      :root { --fg-dim: #6b6861; }
    `
    const { light } = parseTokens(css)
    expect(light['--fg-dim']).toBe('#6b6861')
    expect(light['--bg']).toBe('#ffffff')
    expect(light['--fab-size']).toBe('46px')
  })

  it('深色块可以有好几块，同样后写的赢；深色下别的规则（select 的箭头）不混进来', () => {
    const css = `
      :root { --fg-dim: #6f6c65; }
      :root[data-theme='dark'] { --fg-dim: #95928b; --bg: #191918; }
      :root[data-theme='dark'] select { --fg-dim: #000000; background-image: none; }
      :root[data-theme='dark'] { --fg-dim: #9a978f; }
    `
    const { light, dark } = parseTokens(css)
    expect(light['--fg-dim']).toBe('#6f6c65')
    expect(dark['--fg-dim']).toBe('#9a978f')
    expect(dark['--bg']).toBe('#191918')
  })

  it('样式里写了 prefers-color-scheme 就抛：那样的深色绕得过外观开关，对比度门也查不到', () => {
    const css = `
      :root { --fg-dim: #6f6c65; }
      @media (prefers-color-scheme: dark) {
        :root { --fg-dim: #9a978f; }
      }
    `
    expect(() => parseTokens(css)).toThrow('prefers-color-scheme')
  })
})

describe('overlay：半透明底压到不透明底上', () => {
  it('rgba 按透明度混进底色，得到眼睛实际看到的颜色', () => {
    expect(overlay('rgba(255, 255, 255, .06)', '#191918')).toBe('#272726')
    expect(overlay('rgba(43, 42, 39, .05)', '#ffffff')).toBe('#f4f4f4')
    expect(overlay('rgb(0, 0, 0)', '#ffffff')).toBe('#000000')
  })

  it('不认的写法直接抛，不静默算错', () => {
    expect(() => overlay('color-mix(in srgb, red 5%, transparent)', '#ffffff')).toThrow('不是 rgb/rgba 颜色')
  })
})
