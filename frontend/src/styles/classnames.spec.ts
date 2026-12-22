import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { describe, expect, it } from 'vitest'

/**
 * 全局类名撞车守门（2026-10-14 问答排版的回归）。
 *
 * 给主从两栏列表页起过 `.md` 这个全局类（display: grid 两列），而 `.md`
 * 一直是问答回答正文的一部分（ChatMessage 的 .bubble.md，markdown 渲染）——
 * 一撞上，回答的每个段落和表格被逐个塞进两列网格：正文挤成窄竖条、表格并到旁边，
 * 抽屉和展开的 /ask 全都遭殃。jsdom 不加载 CSS、手工看界面时问答又没有真模型回答，
 * 两边都没拦住，所以这里直接读 base.css 把这条钉死。
 */
const css = readFileSync(join(process.cwd(), 'src/styles/base.css'), 'utf8')

/** 剥掉注释后，选择器列表里恰好等于 selector 的规则条数。 */
function ruleCount(selector: string): number {
  let n = 0
  const bare = css.replace(/\/\*[\s\S]*?\*\//g, '')
  for (const m of bare.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    if (m[1].split(',').map((s) => s.trim()).includes(selector)) n++
  }
  return n
}

describe('全局类名不得撞问答回答的 .md（2026-10-14 回归）', () => {
  it('.md 不再单独成选择器——复合选择器（.bubble.md）不受影响', () => {
    expect(ruleCount('.md'), 'base.css 里有裸 .md 选择器，会踩到 .bubble.md').toBe(0)
  })

  it('主从两栏还在：容器类叫 .mdsplit，还是那个两列网格', () => {
    expect(ruleCount('.mdsplit')).toBeGreaterThanOrEqual(2) // 桌面 + 两个断点至少各一条
    expect(css).toContain('.mdsplit {')
    expect(css).toContain('grid-template-columns: 20rem minmax(0, 1fr)')
  })
})
