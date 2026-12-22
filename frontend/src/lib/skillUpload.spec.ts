import { describe, expect, it, vi } from 'vitest'

import { ApiError } from '../api'
import {
  buildUploadForm,
  problemsOf,
  readEntryTree,
  splitLines,
  splitWords,
  uploadProblems,
} from './skillUpload'
import type { FsEntryLike } from './skillUpload'

const fileEntry = (name: string): FsEntryLike => ({
  isFile: true,
  isDirectory: false,
  name,
  file: (ok) => ok(new File(['x'], name)),
})

/** 每批最多给 `batch` 个，和 Chrome 一样读到空数组才算完。 */
const dirEntry = (name: string, children: FsEntryLike[], batch = 2): FsEntryLike => ({
  isFile: false,
  isDirectory: true,
  name,
  createReader: () => {
    let at = 0
    return {
      readEntries: (ok) => {
        ok(children.slice(at, at + batch))
        at += batch
      },
    }
  },
})

describe('readEntryTree', () => {
  it('递归读目录，路径带上目录名；一批读不完也能读全；顺序确定', async () => {
    const root = dirEntry('skill', [
      fileEntry('SKILL.md'),
      dirEntry('bin', [fileEntry('a.py'), fileEntry('b.py'), fileEntry('c.py')]),
      fileEntry('README.md'),
    ])
    const { files, skipped } = await readEntryTree([root])
    expect(files.map((g) => g.path)).toEqual([
      'skill/SKILL.md',
      'skill/bin/a.py',
      'skill/bin/b.py',
      'skill/bin/c.py',
      'skill/README.md',
    ])
    expect(files.map((g) => g.file.name)).toEqual(['SKILL.md', 'a.py', 'b.py', 'c.py', 'README.md'])
    expect(skipped).toBe(0)
  })

  it('单个文件就是它的名字', async () => {
    const { files } = await readEntryTree([fileEntry('a.zip')])
    expect(files.map((g) => g.path)).toEqual(['a.zip'])
  })

  it('skipDirs 里的目录（顶层与嵌套）不读内容，每个算跳过 1 项', async () => {
    const spies: ReturnType<typeof vi.fn>[] = []
    const watched = (name: string, children: FsEntryLike[]): FsEntryLike => {
      const d = dirEntry(name, children)
      const create = vi.fn(d.createReader)
      spies.push(create)
      return { ...d, createReader: create }
    }
    const top = watched('node_modules', [fileEntry('x.js')])
    const nested = watched('node_modules', [fileEntry('y.js')])
    const venv = watched('.venv', [fileEntry('pyvenv.cfg')])
    const root = dirEntry('skill', [fileEntry('SKILL.md'), dirEntry('a', [nested, fileEntry('b.py')]), venv])
    const { files, skipped } = await readEntryTree([top, root], { skipDirs: ['.venv', 'node_modules'] })
    expect(files.map((g) => g.path)).toEqual(['skill/SKILL.md', 'skill/a/b.py'])
    expect(skipped).toBe(3)
    for (const s of spies) expect(s).not.toHaveBeenCalled()
  })

  it('skipDirs 不分大小写：Node_Modules 也剪掉', async () => {
    const mixed = dirEntry('Node_Modules', [fileEntry('x.js')])
    const { files, skipped } = await readEntryTree([mixed, fileEntry('SKILL.md')], { skipDirs: ['node_modules'] })
    expect(files.map((g) => g.path)).toEqual(['SKILL.md'])
    expect(skipped).toBe(1)
  })

  it('取文件限并发，结果仍按原顺序', async () => {
    let live = 0
    let peak = 0
    const slow = (name: string, ms: number): FsEntryLike => ({
      isFile: true,
      isDirectory: false,
      name,
      file: (ok) => {
        live++
        peak = Math.max(peak, live)
        setTimeout(() => {
          live--
          ok(new File(['x'], name))
        }, ms)
      },
    })
    const names = Array.from({ length: 10 }, (_, i) => `f${i}.txt`)
    const root = dirEntry(
      'd',
      names.map((n, i) => slow(n, 10 - i)),
      100,
    )
    const { files } = await readEntryTree([root], { concurrency: 3 })
    expect(peak).toBe(3)
    expect(files.map((f) => f.path)).toEqual(names.map((n) => `d/${n}`))
  })
})

describe('buildUploadForm', () => {
  it('文件夹：被跳过的不进 files，paths 顺序对应', () => {
    const f = (path: string) => ({ path, file: new File(['x'], path.split('/').pop()!) })
    const { form, kept, skipped } = buildUploadForm(
      { folder: [f('s/a.md'), f('s/.git/HEAD'), f('s/b.md')] },
      'my-kb',
    )
    expect(kept).toBe(2)
    expect(skipped).toBe(1)
    expect((form.getAll('files') as File[]).map((x) => x.name)).toEqual(['a.md', 'b.md'])
    expect(JSON.parse(form.get('paths') as string)).toEqual(['s/a.md', 's/b.md'])
    expect(form.get('for')).toBe('my-kb')
  })
})

describe('说法与拆分', () => {
  it('problemsOf：逐条优先，没有就是那句话', () => {
    expect(problemsOf(new ApiError(422, 'x', { reason: 'x', problems: ['a', 'b'] }))).toEqual(['a', 'b'])
    expect(problemsOf(new ApiError(422, '一句话', '一句话'))).toEqual(['一句话'])
    expect(problemsOf(new ApiError(422, '只有 reason', { reason: '只有 reason', problems: [] }))).toEqual(['只有 reason'])
  })

  it('uploadProblems：413 取后端的数', () => {
    expect(uploadProblems(new ApiError(413, '上传的内容太大（上限 160 MiB，请…）'))).toEqual(['太大了（上限 160 MB）'])
    expect(uploadProblems(new ApiError(413, '太大'))[0]).toContain('太大了')
  })

  it('splitLines / splitWords', () => {
    expect(splitLines(' a \r\n\n b\n')).toEqual(['a', 'b'])
    expect(splitWords('a, b  c，d')).toEqual(['a', 'b', 'c', 'd'])
    expect(splitWords('')).toEqual([])
  })
})
