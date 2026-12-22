import { flushPromises, mount } from '@vue/test-utils'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const skillFile = vi.hoisted(() => vi.fn())
const skillDiff = vi.hoisted(() => vi.fn())

vi.mock('../../api', async () => {
  const actual = await vi.importActual<typeof import('../../api')>('../../api')
  return { ...actual, api: { ...actual.api, skillFile, skillDiff } }
})

import type { SkillFile, SkillFileContent } from '../../types'
import SkillFiles from './SkillFiles.vue'

const f = (path: string, size = 10): SkillFile => ({ path, size, sha256: 'a'.repeat(64) })
const FILES = [f('SKILL.md'), f('scripts/run.py'), f('assets/logo.png'), f('big.dat')]

function content(path: string, over: Partial<SkillFileContent> = {}): SkillFileContent {
  return { path, size: 10, sha256: 'a'.repeat(64), text: 'hello', binary: false, too_large: false, ...over }
}

const DIFF = [
  '--- a/SKILL.md',
  '+++ b/SKILL.md',
  '@@ -1 +1 @@',
  '-旧说明',
  '+新说明',
  'Binary files a/assets/logo.png and b/assets/logo.png differ',
  '--- /dev/null',
  '+++ b/scripts/run.py',
  '@@ -0,0 +1 @@',
  '+print(1)',
  '',
].join('\n')

beforeEach(() => {
  skillFile.mockReset()
  skillDiff.mockReset()
  skillFile.mockImplementation(async (_n: string, _v: string, path: string) => content(path, { text: `内容 ${path}` }))
  skillDiff.mockResolvedValue({ against: '1.0.0', diff: DIFF })
})

const mountFiles = (props: Record<string, unknown> = {}) =>
  mount(SkillFiles, { props: { name: 'my-kb', version: '1.1.0', files: FILES, ...props } })
const row = (w: ReturnType<typeof mountFiles>, path: string) => w.get(`[data-path="${path}"]`)

describe('SkillFiles：目录树 + 查看器', () => {
  it('树：目录在前文件在后，目录名与文件名都在', () => {
    const w = mountFiles()
    const names = w.findAll('.tree [data-testid="node"]').map((n) => n.text())
    expect(names[0]).toContain('assets')
    expect(names).toEqual(expect.arrayContaining([expect.stringContaining('logo.png'), expect.stringContaining('SKILL.md')]))
    expect(names.findIndex((n) => n.includes('SKILL.md'))).toBeGreaterThan(names.findIndex((n) => n.includes('scripts')))
  })

  it('没点之前不请求；点文件请求 skillFile(name, version, path) 并显示正文', async () => {
    const w = mountFiles()
    expect(skillFile).not.toHaveBeenCalled()
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(skillFile).toHaveBeenCalledWith('my-kb', '1.1.0', 'SKILL.md')
    expect(w.get('.viewer').text()).toContain('内容 SKILL.md')
    expect(row(w, 'SKILL.md').attributes('aria-current')).toBe('true')
  })

  it('文件内容按文本显示，不变成元素', async () => {
    skillFile.mockResolvedValue(content('SKILL.md', { text: '<img src=x onerror=alert(1)><b>粗</b>' }))
    const w = mountFiles()
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(w.find('.viewer img').exists()).toBe(false)
    expect(w.find('.viewer b').exists()).toBe(false)
    expect(w.get('.viewer pre').text()).toBe('<img src=x onerror=alert(1)><b>粗</b>')
  })

  it('二进制与过大的文件：只说一句，不显示内容', async () => {
    skillFile.mockImplementation(async (_n: string, _v: string, path: string) =>
      path === 'assets/logo.png'
        ? content(path, { text: null, binary: true })
        : content(path, { text: null, too_large: true, size: 3_000_000 }),
    )
    const w = mountFiles()
    await row(w, 'assets/logo.png').trigger('click')
    await flushPromises()
    expect(w.get('.viewer').text()).toContain('二进制文件，不显示内容')
    await row(w, 'big.dat').trigger('click')
    await flushPromises()
    expect(w.get('.viewer').text()).toContain('文件过大，不显示内容')
    expect(w.find('.viewer pre').exists()).toBe(false)
  })

  it('读文件失败：把后端的话写出来，不是空白', async () => {
    skillFile.mockRejectedValue(new Error('不存在'))
    const w = mountFiles()
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(w.get('.viewer [role="alert"]').text()).toContain('不存在')
  })
})

describe('SkillFiles：与上一版相比', () => {
  const marks = { added: ['scripts/run.py'], modified: ['SKILL.md', 'assets/logo.png'], removed: ['old/gone.md'] }

  it('树上打「新增 / 改动 / 删除」标记；删掉的文件也列出来；没变的没有标记', () => {
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    expect(row(w, 'scripts/run.py').text()).toContain('新增')
    expect(row(w, 'SKILL.md').text()).toContain('改动')
    expect(row(w, 'old/gone.md').text()).toContain('删除')
    expect(row(w, 'big.dat').find('.mark').exists()).toBe(false)
  })

  it('请求 skillDiff(name, version, diffAgainst) 一次；点改动的文件显示它那一段 diff，不请求 skillFile', async () => {
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    await flushPromises()
    expect(skillDiff).toHaveBeenCalledTimes(1)
    expect(skillDiff).toHaveBeenCalledWith('my-kb', '1.1.0', '1.0.0')
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(w.findAll('.viewer .dfile')).toHaveLength(1)
    expect(w.get('.viewer tr.add').text()).toContain('新说明')
    expect(w.get('.viewer').text()).not.toContain('print(1)')
    expect(skillFile).not.toHaveBeenCalled()
  })

  it('没变的文件照常请求 skillFile', async () => {
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    await flushPromises()
    await row(w, 'big.dat').trigger('click')
    await flushPromises()
    expect(skillFile).toHaveBeenCalledWith('my-kb', '1.1.0', 'big.dat')
  })

  it('二进制、非 UTF-8 或过大的改动文件没有 diff 段：一句说明，邻居文件的 diff 不受影响', async () => {
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    await flushPromises()
    await row(w, 'assets/logo.png').trigger('click')
    await flushPromises()
    expect(w.get('.viewer').text()).toContain('二进制或过大的文件，不显示差异')
    expect(w.find('.viewer .dfile').exists()).toBe(false)
    await row(w, 'scripts/run.py').trigger('click')
    await flushPromises()
    expect(w.get('.viewer tr.add').text()).toContain('print(1)')
  })

  it('删除的文件只列名字：点了不请求任何东西', async () => {
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    await flushPromises()
    await row(w, 'old/gone.md').trigger('click')
    await flushPromises()
    expect(w.get('.viewer').text()).toContain('新版里已删除')
    expect(skillFile).not.toHaveBeenCalled()
  })

  it('没有 diffAgainst（第一个版本，全算新增）：不请求 diff，点文件看全文', async () => {
    const w = mountFiles({ marks: { added: ['SKILL.md'], modified: [], removed: [] }, diffAgainst: null })
    await flushPromises()
    expect(skillDiff).not.toHaveBeenCalled()
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(skillFile).toHaveBeenCalledWith('my-kb', '1.1.0', 'SKILL.md')
  })

  it('diff 取不到：写出原因，不假装没有差异', async () => {
    skillDiff.mockRejectedValue(new Error('包文件不在了'))
    const w = mountFiles({ marks, diffAgainst: '1.0.0' })
    await flushPromises()
    await row(w, 'SKILL.md').trigger('click')
    await flushPromises()
    expect(w.get('.viewer [role="alert"]').text()).toContain('包文件不在了')
  })
})
