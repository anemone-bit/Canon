/**
 * 编辑器里没保存的改动留的底稿：会话过期被踢回登录页、误点链接离开之后，回来还能接着改。
 *
 * - 存在 **sessionStorage**：只在这个标签页里，关掉就没了。库里的正文不长期留在别人的浏览器里。
 * - **键里带用户名**（同 lib/chatStore.ts）：同一个标签页换人登录，不会把上一个人的字拿出来。
 * - **键里带打开时的版本**：文档后来被人改过时，在新版本上接着写不会盖掉旧版本上的那一份。
 */

const PREFIX = 'canon:draft:'

export interface Draft {
  /** 在改什么：`edit:<basename>`、`create:<目录>`、`contribution:<编号>` */
  what: string
  /** 打开编辑器时的版本；新建是空串 */
  base: string
  content: string
  /** 版本冲突后只读留着的那一份（「你刚才的版本」） */
  previous: string | null
  /** 正文以外也要还原的：落点、说明、依据…… */
  extra: Record<string, unknown>
  saved_at: number
}

function keyOf(...parts: string[]): string {
  return PREFIX + parts.map(encodeURIComponent).join(':')
}

export function saveDraft(
  user: string,
  body: Omit<Draft, 'saved_at'>,
  at = Date.now(),
  storage = safeStorage(),
): boolean {
  if (!storage) return false
  try {
    storage.setItem(keyOf(user, body.what, body.base), JSON.stringify({ ...body, saved_at: at }))
    return true
  } catch {
    return false
  }
}

/** 这一处留着的底稿，有几份就给最新的。 */
export function findDraft(user: string, what: string, storage = safeStorage()): Draft | null {
  const found = keysUnder(storage, `${keyOf(user, what)}:`)
    .map((key) => parse(storage?.getItem(key)))
    .filter((d): d is Draft => d !== null)
  return found.sort((a, b) => b.saved_at - a.saved_at)[0] ?? null
}

export function dropDraft(user: string, what: string, base: string, storage = safeStorage()): void {
  storage?.removeItem(keyOf(user, what, base))
}

/** 保存成功了：这一处的都清掉。不给 `what` 就是这个人的全部（登出）。 */
export function dropDrafts(user: string, what?: string, storage = safeStorage()): void {
  const prefix = `${what === undefined ? keyOf(user) : keyOf(user, what)}:`
  for (const key of keysUnder(storage, prefix)) storage?.removeItem(key)
}

/** 算不算同一段字：文本框会把 `\r\n` 换成 `\n`，那不是人改的。 */
export function sameText(a: string, b: string): boolean {
  return a === b || a.replace(/\r\n?/g, '\n') === b.replace(/\r\n?/g, '\n')
}

/** 「你刚才的版本」只有一处，已经留着一份时两份都放进去：新的在前，更早的接在后面。 */
export function withOlder(newer: string, older: string | null): string {
  if (older === null || sameText(newer, older)) return newer
  return `${newer}\n\n──────── 更早写的 ────────\n\n${older}`
}

function keysUnder(storage: Storage | null, prefix: string): string[] {
  if (!storage) return []
  return Array.from({ length: storage.length }, (_, i) => storage.key(i)).filter(
    (k): k is string => k !== null && k.startsWith(prefix),
  )
}

function parse(raw: string | null | undefined): Draft | null {
  if (!raw) return null
  try {
    const d = JSON.parse(raw) as Draft
    return typeof d.content === 'string' && typeof d.base === 'string' ? d : null
  } catch {
    return null
  }
}

function safeStorage(): Storage | null {
  try {
    return globalThis.sessionStorage ?? null
  } catch {
    return null
  }
}
