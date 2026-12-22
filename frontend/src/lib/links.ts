/**
 * 断链目标怎么写给人看。`[[名字]]` 照原样带方括号；普通的相对链接（`[字](../a.md)`）给的是库内路径，
 * 套上方括号反而搜不到原文。后端存 `[[…]]` 的目标时去掉了 `.md`，所以带 `.md` 的一定是后一种。
 */
export function brokenTarget(target: string, form?: string): string {
  return form === 'rel' || target.endsWith('.md') ? target : `[[${target}]]`
}
