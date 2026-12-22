import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

/**
 * 「角色和账号的输入框太丑」的根因守门。
 *
 * 没写 type 的 <input> 本来就是文本框，可 base.css 的输入框样式只认 input[type=text] 等，
 * 漏写 type 的就落回浏览器默认的 2px 内凹边。这里读 base.css，确认两者吃的是同一套。
 */
const css = readFileSync(join(process.cwd(), 'src/styles/base.css'), 'utf8')

/** 选择器列表里含有 `selector` 的每一条规则的声明块（注释先剥掉）。 */
function blocksFor(selector: string): string[] {
  const out: string[] = []
  for (const m of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = m[1]
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .split(',')
      .map((s) => s.trim())
    if (selectors.includes(selector)) out.push(m[2])
  }
  return out
}

const LOOK = [
  'border: 1px solid var(--line-strong)',
  'border-radius: var(--r)',
  'background: var(--surface)',
  'color: var(--fg)',
]

describe('没写 type 的输入框', () => {
  it('和文本框吃同一套边框、圆角、底色、字色', () => {
    const text = blocksFor('input[type=text]').join('\n')
    const bare = blocksFor('input:where(:not([type]))').join('\n')
    for (const decl of LOOK) {
      expect(text).toContain(decl)
      expect(bare).toContain(decl)
    }
  })

  it('悬停、聚焦、占位符那几条写的是不带属性的 input，本来就管得到它', () => {
    expect(blocksFor('input:hover:not(:disabled)')).not.toHaveLength(0)
    expect(blocksFor('input:focus').join('\n')).toContain('border-color: var(--accent)')
    expect(blocksFor('input::placeholder')).not.toHaveLength(0)
  })

  it('没写 type 的输入框规则用 :where() 包装，不会盖掉聚焦边框色', () => {
    // input:where(:not([type])) 有特异度 (0,0,1)，低于 input:focus 的 (0,1,1)，
    // 所以 input:focus 的 border-color 不会被这条规则的 border 简写覆盖。
    const bare = blocksFor('input:where(:not([type]))').join('\n')
    expect(bare).toContain('border: 1px solid var(--line-strong)')
    // 确保没有直接的 input:not([type]) 规则在设置 border（即没有用老选择器）
    const oldSelector = blocksFor('input:not([type])').join('\n')
    expect(oldSelector).not.toContain('border')
  })
})
