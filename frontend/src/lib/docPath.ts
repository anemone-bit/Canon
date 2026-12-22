/**
 * 文档路径的几种展示：目录页里的相对路径、检索结果顶上那一行「在哪个目录」。
 */

import { dirLabel } from './layout'

/** 去掉文件名只留目录；根级文档给空串。 */
export function dirOf(path: string): string {
  const at = path.lastIndexOf('/')
  return at < 0 ? '' : path.slice(0, at)
}

/** 相对 `dir` 的路径。根级（`.` 或空串）、或者 path 不在 dir 之下时原样返回，不瞎截。 */
export function relPath(path: string, dir: string): string {
  if (!dir || dir === '.') return path
  const prefix = `${dir}/`
  return path.startsWith(prefix) ? path.slice(prefix.length) : path
}

export interface Place {
  /** 给 ZoneTile 的键：顶层目录名；根级是 `.` */
  tile: string
  label: string
}

export function placeOf(path: string): Place {
  const parts = dirOf(path).split('/').filter(Boolean)
  if (!parts.length) return { tile: '.', label: '知识库' }
  const label = parts.map((_, i) => dirLabel(parts.slice(0, i + 1).join('/'))).join(' / ')
  return { tile: parts[0], label }
}
