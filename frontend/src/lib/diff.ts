/**
 * unified diff 的解析（审核台的草稿、修改历史、我的贡献共用一个 DiffView）。
 *
 * 输入有三种来源：git 的 `diff --git`（修改历史）、Python difflib 的 unified_diff（提案、草稿——
 * 只有 --- / +++ / @@，没有 diff --git 头）、提案「移动」那种只有 `rename from / to` 两行的。
 * 只认行首，不猜内容：hunk 里按 @@ 给的行数一行行吃，所以一行以「--」开头的删除行不会被当成
 * 下一个文件的头；认不出的行原样当说明行（note）显示，不丢。
 */
export type DiffLineKind = 'add' | 'del' | 'ctx' | 'hunk' | 'note'

export interface DiffLine {
  kind: DiffLineKind
  /** 去掉行首 + / - / 空格之后的正文；hunk 与 note 行是整行 */
  text: string
  old: number | null
  new: number | null
}

export interface DiffFile {
  /** a/ b/ 前缀已去掉；/dev/null（新建或删除）是 null */
  oldPath: string | null
  newPath: string | null
  lines: DiffLine[]
  added: number
  removed: number
}

const HUNK = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/
/** git 头里对人没用的几行 */
const NOISE = /^(index |old mode |new mode |new file mode |deleted file mode |similarity index |dissimilarity index )/

const BINARY = /^Binary files .+ differ$/

function blank(): DiffFile {
  return { oldPath: null, newPath: null, lines: [], added: 0, removed: 0 }
}

function line(kind: DiffLineKind, text: string, old: number | null, nw: number | null): DiffLine {
  return { kind, text, old, new: nw }
}

/** difflib 可能在文件名后面带一个 \t 和时间戳。 */
function pathOf(raw: string): string | null {
  const p = raw.replace(/\t.*$/, '').trim()
  if (p === '/dev/null') return null
  return p.replace(/^[ab]\//, '')
}

export function parseDiff(text: string): DiffFile[] {
  const files: DiffFile[] = []
  let file: DiffFile | null = null
  /** 当前文件的「--- 」头已经出现过：再来一个「--- 」就是下一个文件（difflib 没有 diff --git 头） */
  let header = false
  let oldNo = 0
  let newNo = 0
  let oldLeft = 0
  let newLeft = 0

  const rows = text.replace(/\r\n/g, '\n').split('\n')
  if (rows[rows.length - 1] === '') rows.pop()

  for (const row of rows) {
    if (file && (oldLeft > 0 || newLeft > 0)) {
      const mark = row.charAt(0)
      if (mark === '+') {
        file.lines.push(line('add', row.slice(1), null, newNo++))
        file.added++
        newLeft--
      } else if (mark === '-') {
        file.lines.push(line('del', row.slice(1), oldNo++, null))
        file.removed++
        oldLeft--
      } else if (mark === '\\') {
        file.lines.push(line('note', row, null, null))
      } else {
        // 上下文行；有的工具把只剩一个空格的空行剥成了空串，照样当上下文
        file.lines.push(line('ctx', row.slice(1), oldNo++, newNo++))
        oldLeft--
        newLeft--
      }
      continue
    }

    if (row.startsWith('diff --git ')) {
      file = blank()
      files.push(file)
      header = false
      const m = /^diff --git a\/(.+) b\/(.+)$/.exec(row)
      if (m) {
        file.oldPath = m[1]
        file.newPath = m[2]
      }
      continue
    }

    if (row.startsWith('--- ')) {
      if (!file || header || file.lines.length) {
        file = blank()
        files.push(file)
      }
      header = true
      file.oldPath = pathOf(row.slice(4))
      continue
    }

    if (row.startsWith('+++ ') && file && header && !file.lines.length) {
      file.newPath = pathOf(row.slice(4))
      continue
    }

    const hunk = HUNK.exec(row)
    if (hunk) {
      if (!file) {
        file = blank()
        files.push(file)
      }
      header = true
      oldNo = Number(hunk[1])
      oldLeft = hunk[2] === undefined ? 1 : Number(hunk[2])
      newNo = Number(hunk[3])
      newLeft = hunk[4] === undefined ? 1 : Number(hunk[4])
      file.lines.push(line('hunk', row, null, null))
      continue
    }

    if (NOISE.test(row)) continue

    const rename = /^rename (from|to) (.+)$/.exec(row)
    if (rename) {
      if (!file) {
        file = blank()
        files.push(file)
      }
      if (rename[1] === 'from') file.oldPath = rename[2]
      else file.newPath = rename[2]
      continue
    }

    // difflib（技能包的 diff）遇到二进制 / 非 UTF-8 / 过大的文件，只写一行 Binary files … differ，没有 ---/+++ 头：
    // 不能当说明行并进前一个文件，也不生出一个空文件；这个文件就是「没有差异段」，由调用方自己说明。
    // git 的 diff --git 头之后紧跟的那一行不在此列（header 还没出现、文件里还没有行），照旧是那个文件的说明行。
    if (BINARY.test(row) && (!file || header || file.lines.length)) {
      file = null
      header = false
      continue
    }

    if (!file) {
      file = blank()
      files.push(file)
    }
    file.lines.push(line('note', row, null, null))
  }
  return files
}
