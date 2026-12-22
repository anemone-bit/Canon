import type { Section } from '../types'

/** 大纲里标题带着 markdown 记号（反引号、加粗），显示时去掉。 */
export function plainHeading(heading: string): string {
  return heading
    .replace(/`([^`]*)`/g, '$1')
    .replace(/\*\*([^*]*)\*\*/g, '$1')
    .replace(/\*([^*]*)\*/g, '$1')
    // [[目标|显示名]] 显示的是显示名，别把目标名摆出来
    .replace(/\[\[([^\]|]*)(?:\|([^\]]*))?\]\]/g, (_m, target: string, alias?: string) =>
      (alias ?? target).trim(),
    )
    .trim()
}

/**
 * 该显示到几级。
 *
 * `crm-库表结构` 有 200 个 `### \`表名\`` 三级标题——全列出来大纲就成了另一份
 * 正文。超过阈值就只留二级，正文里照样能翻到。
 */
export const DEEP_OUTLINE_LIMIT = 40

export function outlineFor(sections: Section[], limit = DEEP_OUTLINE_LIMIT): Section[] {
  const shallow = sections.filter((s) => s.level <= 2)
  if (sections.length <= limit) return sections
  return shallow.length ? shallow : sections.slice(0, limit)
}

/**
 * 把正文开头那个 `<h1>` 降成 `<h2>`：服务页的 h1 是页头的服务名，档案正文自己的一级标题再来一个 h1，
 * 页面大纲里就有两个。只换标签名，属性与里面的内容原样；开头不是 h1 就不动。
 * HTML 是后端渲染好的（lib/markdown 同源），这里不拼任何输入。
 */
export function demoteLeadingH1(html: string): string {
  return html.replace(/^(\s*)<h1(\b[^>]*)>([\s\S]*?)<\/h1>/, '$1<h2$2>$3</h2>')
}
