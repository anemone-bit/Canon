import { describe, expect, it } from 'vitest'

import { parseDiff } from './diff'

/** difflib.unified_diff 的样子：只有 --- / +++ / @@，没有 diff --git 头（提案、草稿 diff）。 */
const EDIT = [
  '--- a/crm-Foo',
  '+++ b/crm-Foo',
  '@@ -1,3 +1,3 @@',
  ' 第一行',
  '-状态 3 是已取消',
  '+状态 3 是已退款',
  ' 第三行',
  '',
].join('\n')

describe('parseDiff：unified diff → 文件与行', () => {
  it('difflib 的输出：一个文件，行号逐行往下数，增删各计一', () => {
    expect(parseDiff(EDIT)).toEqual([
      {
        oldPath: 'crm-Foo',
        newPath: 'crm-Foo',
        added: 1,
        removed: 1,
        lines: [
          { kind: 'hunk', text: '@@ -1,3 +1,3 @@', old: null, new: null },
          { kind: 'ctx', text: '第一行', old: 1, new: 1 },
          { kind: 'del', text: '状态 3 是已取消', old: 2, new: null },
          { kind: 'add', text: '状态 3 是已退款', old: null, new: 2 },
          { kind: 'ctx', text: '第三行', old: 3, new: 3 },
        ],
      },
    ])
  })

  it('git 的输出：diff --git 起一个新文件；index / new file mode 这类行不显示；/dev/null 是 null', () => {
    const text = [
      'diff --git a/llm/a.md b/llm/a.md',
      'index 1111111..2222222 100644',
      '--- a/llm/a.md',
      '+++ b/llm/a.md',
      '@@ -1 +1 @@',
      '-x',
      '+y',
      'diff --git a/llm/b.md b/llm/b.md',
      'new file mode 100644',
      'index 0000000..3333333',
      '--- /dev/null',
      '+++ b/llm/b.md',
      '@@ -0,0 +1 @@',
      '+新的一篇',
    ].join('\n')
    const files = parseDiff(text)
    expect(files.map((f) => [f.oldPath, f.newPath, f.added, f.removed])).toEqual([
      ['llm/a.md', 'llm/a.md', 1, 1],
      [null, 'llm/b.md', 1, 0],
    ])
    expect(files[1].lines.map((l) => l.kind)).toEqual(['hunk', 'add'])
    expect(files[1].lines[1]).toEqual({ kind: 'add', text: '新的一篇', old: null, new: 1 })
  })

  it('hunk 里一行以「--」开头的删除行，不会被当成下一个文件的头——按 @@ 给的行数认', () => {
    const text = '--- a/x\n+++ b/x\n@@ -1,2 +1,1 @@\n--- 分隔线\n 保留\n'
    const files = parseDiff(text)
    expect(files).toHaveLength(1)
    expect(files[0].lines.slice(1)).toEqual([
      { kind: 'del', text: '-- 分隔线', old: 1, new: null },
      { kind: 'ctx', text: '保留', old: 2, new: 1 },
    ])
  })

  it('「\ No newline at end of file」是说明行，不算增删', () => {
    const text = '--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n\ No newline at end of file\n'
    const [f] = parseDiff(text)
    expect(f.lines.at(-1)).toEqual({ kind: 'note', text: '\ No newline at end of file', old: null, new: null })
    expect([f.added, f.removed]).toEqual([1, 1])
  })

  it('提案「移动」只有两行 rename：路径落到 old / new 上，没有行', () => {
    expect(parseDiff('rename from program/a.md\nrename to program/b.md\n')).toEqual([
      { oldPath: 'program/a.md', newPath: 'program/b.md', lines: [], added: 0, removed: 0 },
    ])
  })

  it('认不出的行原样当说明行，不丢（「路径没变」这种）', () => {
    expect(parseDiff('（路径没变：program/a.md）\n')[0].lines).toEqual([
      { kind: 'note', text: '（路径没变：program/a.md）', old: null, new: null },
    ])
  })

  it('技能包的 diff：两个文本文件之间夹一行「Binary files … differ」，邻居不受影响、这一行不并进前一个文件', () => {
    const text = [
      '--- a/a.md',
      '+++ b/a.md',
      '@@ -1 +1 @@',
      '-旧',
      '+新',
      'Binary files a/img.png and b/img.png differ',
      '--- /dev/null',
      '+++ b/z.md',
      '@@ -0,0 +1 @@',
      '+新文件',
      '',
    ].join('\n')
    const files = parseDiff(text)
    expect(files.map((f) => [f.oldPath, f.newPath, f.added, f.removed])).toEqual([
      ['a.md', 'a.md', 1, 1],
      [null, 'z.md', 1, 0],
    ])
    expect(files[0].lines.some((l) => l.text.includes('Binary files'))).toBe(false)
  })

  it('Binary 行在最前、最后、连着出现，也不生出空文件', () => {
    const only = 'Binary files a/x.bin and b/x.bin differ\nBinary files a/y.bin and b/y.bin differ\n'
    expect(parseDiff(only)).toEqual([])
    const tail = '--- a/a.md\n+++ b/a.md\n@@ -1 +1 @@\n-a\n+b\nBinary files a/x.bin and b/x.bin differ\n'
    expect(parseDiff(tail)).toHaveLength(1)
  })

  it('git 的 diff：diff --git 头之后紧跟的 Binary 行仍是那个文件里的说明行（修改历史照旧）', () => {
    const text = 'diff --git a/x.png b/x.png\nindex 1..2 100644\nBinary files a/x.png and b/x.png differ\n'
    const [f] = parseDiff(text)
    expect(f.lines).toEqual([{ kind: 'note', text: 'Binary files a/x.png and b/x.png differ', old: null, new: null }])
  })

  it('CRLF 与 LF 一样解析；空串是空列表', () => {
    expect(parseDiff(EDIT.replace(/\n/g, '\r\n'))).toEqual(parseDiff(EDIT))
    expect(parseDiff('')).toEqual([])
  })
})
