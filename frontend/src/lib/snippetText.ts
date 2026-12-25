/**
 * 检索片段洗成给人看的字：wikilink 显示别名或目标名，粗体、斜体、表格的记号去掉。**只管显示**，
 * 后端给 MCP 与站内 agent 的片段仍是原文。
 *
 * 片段不是一篇完整的 Markdown，不能交给渲染器：它是原文折成一行（换行没了，表格的行连在一起）、再按字数
 * 截出来的一段，截断处两头各补一个「…」，记号可能只剩半个。所以这里只认几种记号，拿不准的一律原样留着：
 * 多显示一个星号没关系，把 `a_b_c`、`2 * 3 * 4`、`src/**` 吃掉一截就是错的。
 *
 * 反引号里的字不动：先换成占位符，洗完再放回去。占位符用 Unicode 的非字符（U+FDD0 起），正文里不会有。
 */

export interface SnippetPiece {
  code: boolean
  text: string
}

const CODE_OPEN = '\uFDD0'
const CODE_CLOSE = '\uFDD1'
const CODE_REF = new RegExp(`${CODE_OPEN}(\\d+)${CODE_CLOSE}`)
/** 反斜杠转义的记号：是字，不是记号。换成占位符，最后还原成那个字。 */
const ESCAPED = '|*_[]'
const ESCAPED_AT = 0xfdd2

/** 左边的截断号：在最前面，或紧跟在小节路径的冒号后面（「退款 > 流程:…」）。 */
const LEFT_CUT = /(^|:)…/
const LETTER = /[\p{L}\p{N}]/u
const ASCII_WORD = /[0-9A-Za-z]/

/** `目标#小节|别名` 显示成什么，和正文页同一个写法（后端 parse/render.py）。 */
function linkName(inner: string): string {
  const text = inner.replace(/\\\|/g, '|')
  const bar = text.indexOf('|')
  const alias = bar < 0 ? '' : text.slice(bar + 1).trim()
  if (alias) return alias
  const [path, ...rest] = (bar < 0 ? text : text.slice(0, bar)).split('#')
  const target = path.trim().replace(/\.md$/, '').replace(/^.*\//, '')
  const section = rest.join('#').trim()
  return target && section ? `${target} § ${section}` : target || section
}

/** 地址看着像地址才算链接：`arr[0](x)` 不是。 */
const looksLikeUrl = (url: string) => /[/.#:]/.test(url)

function stripLinks(text: string): string {
  return (
    text
      .replace(/!?\[\[([^[\]]+)\]\]/g, (raw, inner: string) => linkName(inner) || raw)
      // 截在链接中间：剩下的半截照样是名字，半个括号去掉
      .replace(/!?\[\[([^[\]]*)\]?…$/, (_, inner: string) => `${linkName(inner)}…`)
      .replace(/!?\[…$/, '…')
      .replace(/((?:^|:)…)([^[\]]*)\]\]/, (_, cut: string, inner: string) => cut + linkName(inner))
      .replace(/((?:^|:)…)\]/, '$1')
      .replace(/!?\[([^[\]]*)\]\(([^()\s]*)(?:\s+"[^"]*")?\)/g, (raw, label: string, url: string) =>
        looksLikeUrl(url) ? label : raw,
      )
      .replace(/!?\[([^[\]]*)\]\([^()\s]*…$/, '$1…')
      .replace(/((?:^|:)…[^[\]]*)\]\(([^()\s]*)\)/, (raw, before: string, url: string) =>
        looksLikeUrl(url) ? before : raw,
      )
  )
}

/**
 * 表格：分隔行去掉，单元格之间换成一个点。
 * 单独的竖线（`a | b`）、`||`、管道命令不是表格：要有分隔行、行与行相接的 `| |`、或一开头就是一行单元格才算。
 */
function flattenTable(text: string): string {
  let table = /\|\s+\|/.test(text) || /(?:^|[:：…])\s*\|\s.*\s\|/.test(text)
  let out = text.replace(/[\s|:-]{3,}/g, (run) => {
    if (!run.includes('|') || !/-{3}|:-|-:/.test(run)) return run
    table = true
    return ' | '
  })
  if (!table) return out
  // 截在分隔行中间：连着截断号的那半截
  out = out.replace(/((?:^|:)…)[\s|:-]*\|[\s|:-]*/, '$1').replace(/\s*\|[\s|:-]*…$/, '…')
  return out.replace(/\s*\|[\s|]*/g, (run, at: number) => {
    if (run.includes('||')) return run
    const before = out.slice(0, at)
    if (!before || at + run.length === out.length) return ''
    return /[:：]$/.test(before) ? ' ' : ' · '
  })
}

interface Run {
  at: number
  size: number
  left: number
  opens: boolean
  closes: boolean
  /** 紧挨着截断号：`**` 可能只剩半个，也可能是被截走的那一对的另一半 */
  edge: boolean
}

function starRuns(text: string): Run[] {
  const cutAt = LEFT_CUT.exec(text)
  const start = cutAt ? cutAt.index + cutAt[0].length : -1
  return [...text.matchAll(/\*+/g)].map((m) => {
    const at = m.index ?? 0
    const size = m[0].length
    const prev = text[at - 1] ?? ' '
    const next = text[at + size] ?? ' '
    const edge = at === start || (next === '…' && at + size === text.length - 1)
    // 两边都是英文数字的是乘号、乘方；挨着斜杠的是通配符与注释
    const literal = (ASCII_WORD.test(prev) && ASCII_WORD.test(next)) || prev === '/' || next === '/'
    // 单个星号更可能是别的意思：里侧得是字（或行内代码），count(*)、*.md 都不算
    const inside = (c: string, extra: RegExp) => LETTER.test(c) || extra.test(c)
    const opens =
      size === 1 ? inside(next, /[\uFDD0“「『《（]/) : !/[\s，。、；：！？）】」』”,;:!?)\]}…|·]/.test(next)
    const closes = size === 1 ? inside(prev, /[\uFDD1”」』》）。！？%]/) : !/[\s（【「『“([{|·]/.test(prev)
    return {
      at,
      size,
      left: edge && size === 1 ? 2 : size,
      opens: !literal && opens,
      closes: !literal && closes,
      edge,
    }
  })
}

/** 成对的星号去掉；被截走另一半的 `**` 也去掉。配不上对的原样留着。 */
function stripStars(text: string): string {
  const runs = starRuns(text)
  const open: Run[] = []
  for (const run of runs) {
    while (run.closes && run.left) {
      const k = matching(text, open, run)
      if (k < 0) break
      const used = Math.min(open[k].left, run.left, 2)
      open[k].left -= used
      run.left -= used
      // 夹在中间没配上的不再等了
      open.length = open[k].left ? k + 1 : k
    }
    if (run.opens && run.left) open.push(run)
  }

  const leftCut = LEFT_CUT.test(text)
  const rightCut = text.endsWith('…')
  let out = ''
  let last = 0
  for (const run of runs) {
    const after = text.slice(run.at + run.size)
    const orphan =
      run.edge ||
      (run.size > 1 &&
        ((leftCut && run.closes) ||
          // `f(**kwargs)`、`char **p;` 不是截断的粗体
          (rightCut && run.opens && !/^\w+\s*[),;=]/.test(after))))
    out += text.slice(last, run.at) + (orphan ? '' : '*'.repeat(run.left))
    last = run.at + run.size
  }
  return out + text.slice(last)
}

/** 收尾的这串星号配哪个开头：先找一样长的，`***`（粗斜体）与截断处的才许长短不一。没有是 -1。 */
function matching(text: string, open: Run[], close: Run): number {
  // `长*宽*高`：两头都贴着字的单星号是乘号
  const fits = (o: Run) =>
    o.size > 1 || close.size > 1 || !LETTER.test(text[o.at - 1] ?? ' ') || !LETTER.test(text[close.at + 1] ?? ' ')
  const loose = (o: Run) => o.size > 2 || close.size > 2 || o.edge || close.edge
  for (let k = open.length - 1; k >= 0; k -= 1) if (open[k].left === close.left && fits(open[k])) return k
  for (let k = open.length - 1; k >= 0; k -= 1) if (loose(open[k]) && fits(open[k])) return k
  return -1
}

/** 下划线多半是标识符的一部分：要在词的外侧，且里面不是单独一个英文标识符（`__init__`）才算强调。 */
function stripUnderscores(text: string): string {
  return text.replace(
    /(^|[^\p{L}\p{N}_])(_{1,3})([^\s_](?:[^_]*[^\s_])?)\2(?![\p{L}\p{N}_])/gu,
    (raw, before: string, _mark, inner: string) => (/^[\w.-]+$/.test(inner) ? raw : before + inner),
  )
}

type Keep = (code: string) => string

/** 开头的 ``` 后面紧跟着的是语言名，不是代码；隔着空格的（原来换了行）才是。一行写完的（```npm install```）没有语言名。 */
const withoutLanguage = (code: string) => code.replace(/^[\w+#.-]+ (?=\S)/, '')

/** 代码块（``` 折成一行后也一样）换成占位符；截掉了半边的，剩下那半也算代码。 */
function maskFences(snippet: string, keep: Keep): string {
  let text = snippet
  // 左边截断后的第一道 ``` 是收尾还是开头：紧跟着语言名的是开头；它不是、下一道是，或一共单数道，就是收尾
  const cut = LEFT_CUT.exec(text)
  const fences = [...text.matchAll(/`{3,}/g)]
  const opens = (m?: RegExpMatchArray) => !!m && /^\w/.test(text.slice((m.index ?? 0) + m[0].length))
  const at = fences[0]?.index ?? 0
  // 右边正好截在冒号后面，看着也像左边的截断号：在 ``` 前面的才算
  if (cut && cut.index < at && !opens(fences[0]) && (opens(fences[1]) || fences.length % 2)) {
    const from = cut.index + cut[0].length
    text = text.slice(0, from) + keep(text.slice(from, at)) + text.slice(at + fences[0][0].length)
  }
  return text
    .replace(/(`{2,})([^`](?:.*?[^`])?)\1(?!`)/g, (_raw, ticks: string, code: string) =>
      // 收尾的 ``` 前面有空格：原来在另一行
      keep(ticks.length > 2 && code.endsWith(' ') ? withoutLanguage(code) : code),
    )
    .replace(/`{3,}([^`…]+)(…?)$/, (_raw, code: string, end: string) => keep(withoutLanguage(code)) + end)
}

/**
 * 行内代码换成占位符。反引号不分左右，左边截在代码中间时照着两两配对，代码与正文会整个颠倒；
 * 所以两种配法都试，取「像代码」（两头不空、没有汉字）的段数多的那种。没被截断的落单反引号原样留着。
 */
function maskInline(text: string, keep: Keep): string {
  const ticks = [...text.matchAll(/`+/g)].filter((m) => m[0].length === 1).map((m) => m.index ?? 0)
  const cut = LEFT_CUT.exec(text)
  const start = cut ? cut.index + cut[0].length : -1
  const end = text.endsWith('…') ? text.length - 1 : -1
  const codeAt = ([a, b]: [number, number]) => text.slice(a + 1, b)
  const codeLike = (span: [number, number]) => /^\S(?:.*\S)?$/.test(codeAt(span)) && !/[\u4e00-\u9fff]/.test(codeAt(span))
  /** 每段代码的 [开头那个反引号, 收尾那个]；被截掉的那个用截断号的位置顶上 */
  const pairs = (fromCut: boolean) => {
    const marks = fromCut ? [start - 1, ...ticks] : [...ticks]
    if (marks.length % 2 && end >= 0) marks.push(end)
    const out: [number, number][] = []
    for (let i = 0; i + 1 < marks.length; i += 2) out.push([marks[i], marks[i + 1]])
    return out
  }
  const plain = pairs(false)
  const shifted = cut && ticks.length ? pairs(true) : []
  const score = (spans: [number, number][]) => spans.filter(codeLike).length

  let out = ''
  let last = 0
  for (const span of score(shifted) > score(plain) ? shifted : plain) {
    const half = span[0] === start - 1 || span[1] === end
    const code = codeAt(span)
    if (!code || (half && !codeLike(span))) continue
    out += text.slice(last, span[0] === start - 1 ? start : span[0]) + keep(code)
    last = span[1] === end ? end : span[1] + 1
  }
  return out + text.slice(last)
}

export function cleanSnippet(snippet: string): SnippetPiece[] {
  const kept: string[] = []
  // 落单的反引号会把已经换成占位符的代码夹在中间：先还原，再整段留着
  const whole = (code: string) => code.replace(new RegExp(CODE_REF, 'g'), (_, i: string) => kept[Number(i)])
  const keep: Keep = (code) => `${CODE_OPEN}${kept.push(whole(code)) - 1}${CODE_CLOSE}`
  let text = stripLinks(maskInline(maskFences(snippet, keep), keep))
  text = text.replace(/\\([|*_[\]])/g, (_, c: string) => String.fromCharCode(ESCAPED_AT + ESCAPED.indexOf(c)))
  text = stripUnderscores(stripStars(flattenTable(text)))
    .replace(/[\uFDD2-\uFDD6]/g, (c) => ESCAPED[c.charCodeAt(0) - ESCAPED_AT])
    .replace(/((?:^|:)…)\s+/, '$1')
    .replace(/ {2,}/g, ' ')
    .trim()

  // split 带捕获组：奇数位是占位符里的序号
  return text
    .split(CODE_REF)
    .map((part, i) => (i % 2 ? { code: true, text: kept[Number(part)] } : { code: false, text: part }))
    .filter((p) => p.text)
}
