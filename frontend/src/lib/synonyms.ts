/**
 * 检索同义词表在搜索页上的一点逻辑。
 *
 * 扩展提示行里每个同义词是一个链接：点「withdrawal」就把查询里的「提现」换成它重搜一次。
 * 原词命中很多时同义词命中排在 50 条之外，这是看到它们的路。
 */

import { escapeRegExp } from './highlight'

const ASCII_ALNUM = /[0-9A-Za-z]/

/**
 * 把 `q` 里的 `term` 换成 `synonym`，只换一处。不分大小写（后端报的是词表原文，用户打 kyc、这里是 KYC），
 * 按字面找、不当正则（`c++`）。换哪一处按三步找，前一步找到就用——不换到别的词中间
 * （`distribution ib` 里换 IB 不能换掉 distr[ib]ution，`预付款 付款` 里换付款不能换到预付款里）：
 *
 * 1. 按空白切开，整段与 `term` 相等的第一段；
 * 2. 两边都不紧挨 ASCII 字母数字的第一处（`user group 配置` 里的 user group 走这一步）；
 * 3. 字面第一次出现。
 *
 * 都没有就返回 `synonym` 本身——后端认词按分词结果，用户打的 `user_group` 认成了词表里的
 * `user group`，字面对不上，那就只搜这个同义词。
 */
export function swapTerm(q: string, term: string, synonym: string): string {
  const parts = q.split(/(\s+)/) // 奇数位是空白，原样留着
  const whole = parts.findIndex((p, i) => i % 2 === 0 && p.toLowerCase() === term.toLowerCase())
  if (whole !== -1) {
    parts[whole] = synonym
    return parts.join('')
  }
  const found = firstBounded(q, term) ?? new RegExp(escapeRegExp(term), 'i').exec(q)
  if (!found) return synonym
  return q.slice(0, found.index) + synonym + q.slice(found.index + found[0].length)
}

/** `term` 在 `q` 里两边都不紧挨 ASCII 字母数字的第一处（不分大小写，按字面）。 */
function firstBounded(q: string, term: string): RegExpExecArray | null {
  const re = new RegExp(escapeRegExp(term), 'gi')
  for (let m = re.exec(q); m; m = re.exec(q)) {
    const before = q.charAt(m.index - 1)
    const after = q.charAt(m.index + m[0].length)
    if (!ASCII_ALNUM.test(before) && !ASCII_ALNUM.test(after)) return m
    re.lastIndex = m.index + 1 // 候选可以重叠：从下一个字接着找
  }
  return null
}
