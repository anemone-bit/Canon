import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createMemoryHistory, createRouter } from 'vue-router'

const uploadSkill = vi.hoisted(() => vi.fn())
const skillDraft = vi.hoisted(() => vi.fn())
const updateSkillDraft = vi.hoisted(() => vi.fn())
const submitSkillDraft = vi.hoisted(() => vi.fn())
const discardSkillDraft = vi.hoisted(() => vi.fn())
const adminRoles = vi.hoisted(() => vi.fn())
const session = vi.hoisted(() => vi.fn())

vi.mock('../api', async () => {
  const actual = await vi.importActual<typeof import('../api')>('../api')
  return {
    ...actual,
    api: {
      ...actual.api,
      uploadSkill,
      skillDraft,
      updateSkillDraft,
      submitSkillDraft,
      discardSkillDraft,
      adminRoles,
      session,
    },
  }
})

import { ApiError, NotFound } from '../api'
import { card } from '../components/skills/skillFixtures'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { FsEntryLike } from '../lib/skillUpload'
import type { SkillDraft } from '../types'
import SkillUploadView from './SkillUploadView.vue'

const Stub = { template: '<div />' }

const fileEntry = (name: string): FsEntryLike => ({
  isFile: true,
  isDirectory: false,
  name,
  file: (ok) => ok(new File(['x'], name)),
})
const dirEntry = (name: string, children: FsEntryLike[]): FsEntryLike => ({
  isFile: false,
  isDirectory: true,
  name,
  createReader: () => {
    let given = false
    return {
      readEntries: (ok) => {
        ok(given ? [] : children)
        given = true
      },
    }
  },
})


function draft(over: Partial<SkillDraft> = {}): SkillDraft {
  return {
    id: 7,
    skill: 'my-tester',
    status: 'draft',
    is_new_skill: true,
    files: [
      { path: 'SKILL.md', size: 1024, sha256: 'a'.repeat(64) },
      { path: 'run.py', size: 2048, sha256: 'b'.repeat(64) },
    ],
    stripped: [{ path: '.env', reason: '凭据文件' }],
    findings: [],
    findings_ack: false,
    card: card({ version: '', changes: '' }),
    suggested_version: '1.0.0',
    total_bytes: 3072,
    expires_at: '2026-12-10T10:00:00',
    roles: [],
    ...over,
  }
}

function signIn(is_admin: boolean) {
  useSession().session = {
    username: 'henry',
    is_admin,
  } as never
}

beforeEach(() => {
  setActivePinia(createPinia())
  for (const fn of [uploadSkill, skillDraft, updateSkillDraft, submitSkillDraft, discardSkillDraft, adminRoles, session])
    fn.mockReset()
  session.mockResolvedValue(null)
  adminRoles.mockResolvedValue({ roles: [{ role: 'dev' }, { role: 'qa' }], protected: [], reserved: {} })
  uploadSkill.mockResolvedValue(draft())
  skillDraft.mockResolvedValue(draft())
  updateSkillDraft.mockImplementation(async () => draft())
  submitSkillDraft.mockResolvedValue({ id: 7, skill: 'my-tester', version: '1.0.0', status: 'pending' })
  discardSkillDraft.mockResolvedValue(undefined)
  signIn(false)
})

async function mountView(path = '/skills/upload') {
  const router = createRouter({
    history: createMemoryHistory(),
    routes: [
      { path: '/skills', name: 'skills', component: Stub },
      { path: '/skills/upload', name: 'skill-upload', component: SkillUploadView },
      { path: '/skills/:name/upload', name: 'skill-new-version', component: SkillUploadView },
      { path: '/skills/:name', name: 'skill', component: Stub },
    ],
  })
  await router.push(path)
  await router.isReady()
  const w = mount(SkillUploadView, { global: { plugins: [router] } })
  await flushPromises()
  return { w, router }
}

type W = Awaited<ReturnType<typeof mountView>>['w']

async function pickZip(w: W, file = new File(['zip'], 'my-tester.zip')) {
  const input = w.get('[data-testid="zip-input"]')
  Object.defineProperty(input.element, 'files', { value: [file], configurable: true })
  await input.trigger('change')
  await flushPromises()
}

function relFile(path: string, content = 'x'): File {
  const f = new File([content], path.split('/').pop()!)
  Object.defineProperty(f, 'webkitRelativePath', { value: path })
  return f
}

async function pickFolder(w: W, paths: string[]) {
  const input = w.get('[data-testid="folder-input"]')
  Object.defineProperty(input.element, 'files', { value: paths.map((p) => relFile(p)), configurable: true })
  await input.trigger('change')
  await flushPromises()
}

const btn = (w: W, text: string) => w.findAll('button').find((b) => b.text() === text)!
const submitBtn = (w: W) => btn(w, '提交')

async function fillForm(w: W, changes = '修了一个坑') {
  await w.get('[data-testid="changes"]').setValue(changes)
}

describe('第 1 步：拖放区', () => {
  it('传 zip：FormData 里有 file，没有 files / paths / for', async () => {
    const { w } = await mountView()
    const zip = new File(['zip'], 'my-tester.zip')
    await pickZip(w, zip)
    expect(uploadSkill).toHaveBeenCalledTimes(1)
    const form = uploadSkill.mock.calls[0][0] as FormData
    expect(form.get('file')).toBeInstanceOf(File)
    expect((form.get('file') as File).name).toBe('my-tester.zip')
    expect(form.getAll('files')).toEqual([])
    expect(form.has('paths')).toBe(false)
    expect(form.has('for')).toBe(false)
  })

  it('传文件夹：.venv 与 node_modules 下的不进 files，paths 与 files 顺序对应，并提示跳过几个', async () => {
    const { w } = await mountView()
    await pickFolder(w, [
      'my-tester/SKILL.md',
      'my-tester/.venv/lib/a.py',
      'my-tester/bin/run.py',
      'my-tester/node_modules/x/index.js',
    ])
    const form = uploadSkill.mock.calls[0][0] as FormData
    const files = form.getAll('files') as File[]
    expect(files.map((f) => f.name)).toEqual(['SKILL.md', 'run.py'])
    expect(JSON.parse(form.get('paths') as string)).toEqual(['my-tester/SKILL.md', 'my-tester/bin/run.py'])
    expect(form.has('file')).toBe(false)
    expect(w.text()).toContain('已跳过 2 个缓存 / 依赖目录或文件（.venv、node_modules 等）')
  })

  it('拖进来的文件夹：递归读目录，.venv 读取时就剪掉（不读它的内容）', async () => {
    const { w } = await mountView()
    const venv = dirEntry('.venv', [fileEntry('pyvenv.cfg')])
    const readVenv = vi.fn(venv.createReader)
    const root = dirEntry('my-tester', [fileEntry('SKILL.md'), { ...venv, createReader: readVenv }])
    await w.get('[data-testid="dropzone"]').trigger('drop', {
      dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => root }], files: [] },
    })
    await flushPromises()
    const form = uploadSkill.mock.calls[0][0] as FormData
    expect(JSON.parse(form.get('paths') as string)).toEqual(['my-tester/SKILL.md'])
    expect(readVenv).not.toHaveBeenCalled()
    expect(w.text()).toContain('已跳过 1 个缓存 / 依赖目录或文件')
  })

  it('读目录期间：显示「读取文件夹中……」，再拖一次不理，只上传一份', async () => {
    const { w } = await mountView()
    let release: (es: FsEntryLike[]) => void = () => {}
    const slowDir: FsEntryLike = {
      isFile: false,
      isDirectory: true,
      name: 'my-tester',
      createReader: () => {
        let given = false
        return {
          readEntries: (ok) => {
            if (given) return ok([])
            given = true
            release = ok
          },
        }
      },
    }
    const drop = (entry: FsEntryLike) =>
      w.get('[data-testid="dropzone"]').trigger('drop', {
        dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => entry }], files: [] },
      })
    await drop(slowDir)
    await flushPromises()
    expect(w.text()).toContain('读取文件夹中……')
    expect(w.get('[data-testid="zip-input"]').attributes('disabled')).toBeDefined()
    await drop(dirEntry('other', [fileEntry('SKILL.md')]))
    await flushPromises()
    expect(uploadSkill).not.toHaveBeenCalled()
    release([fileEntry('SKILL.md')])
    await flushPromises()
    expect(uploadSkill).toHaveBeenCalledTimes(1)
    expect(JSON.parse((uploadSkill.mock.calls[0][0] as FormData).get('paths') as string)).toEqual(['my-tester/SKILL.md'])
  })

  it('拖进来一个 zip：当 zip 传', async () => {
    const { w } = await mountView()
    const zip = new File(['zip'], 'a.zip')
    const entry = { isFile: true, isDirectory: false, name: 'a.zip', file: (ok: (f: File) => void) => ok(zip) }
    await w.get('[data-testid="dropzone"]').trigger('drop', {
      dataTransfer: { items: [{ kind: 'file', webkitGetAsEntry: () => entry }], files: [zip] },
    })
    await flushPromises()
    expect((uploadSkill.mock.calls[0][0] as FormData).get('file')).toBe(zip)
  })

  it('/skills/my-tester/upload 带 for=my-tester', async () => {
    const { w } = await mountView('/skills/my-tester/upload')
    await pickZip(w)
    expect((uploadSkill.mock.calls[0][0] as FormData).get('for')).toBe('my-tester')
  })

  it('写着 git archive 的建议', async () => {
    const { w } = await mountView()
    expect(w.text()).toContain('git archive -o <name>.zip HEAD')
    expect(w.text()).toContain('按 .gitignore 排除、不带 .git、不带没提交的改动')
  })

  it('上传中禁用选择；422 把 problems 逐条列出来', async () => {
    let fail: (e: unknown) => void = () => {}
    uploadSkill.mockReturnValue(new Promise((_, reject) => (fail = reject)))
    const { w } = await mountView()
    await pickZip(w)
    expect(w.get('[data-testid="zip-input"]').attributes('disabled')).toBeDefined()
    expect(w.get('[data-testid="folder-input"]').attributes('disabled')).toBeDefined()
    fail(new ApiError(422, '包不合格', { reason: '包不合格', problems: ['缺少 SKILL.md', '路径越界：../x'] }))
    await flushPromises()
    const items = w.findAll('[role="alert"] li').map((li) => li.text())
    expect(items).toEqual(['缺少 SKILL.md', '路径越界：../x'])
    expect(w.get('[data-testid="zip-input"]').attributes('disabled')).toBeUndefined()
  })

  it('422 只有一句 reason：显示这句', async () => {
    uploadSkill.mockRejectedValue(new ApiError(422, '要么传一个 zip，要么传文件夹', '要么传一个 zip，要么传文件夹'))
    const { w } = await mountView()
    await pickZip(w)
    expect(w.get('[role="alert"]').text()).toContain('要么传一个 zip，要么传文件夹')
  })

  it('413：太大了（上限 N MB）', async () => {
    uploadSkill.mockRejectedValue(
      new ApiError(413, '上传的内容太大（上限 160 MiB，请去掉 .venv、node_modules 之类再传）'),
    )
    const { w } = await mountView()
    await pickZip(w)
    expect(w.get('[role="alert"]').text()).toContain('太大了（上限 160 MB）')
  })

  it('文件夹过滤后什么都不剩：不发请求，说清楚', async () => {
    const { w } = await mountView()
    await pickFolder(w, ['x/.venv/a.py'])
    expect(uploadSkill).not.toHaveBeenCalled()
    expect(w.get('[role="alert"]').text()).toContain('没有可上传的文件')
  })
})

describe('第 2 步：预检与表单', () => {
  async function toStep2(over: Partial<SkillDraft> = {}, path = '/skills/upload') {
    uploadSkill.mockResolvedValue(draft(over))
    const r = await mountView(path)
    await pickZip(r.w)
    return r
  }

  it('保留几个文件、多大；剥掉的文件与原因默认展开', async () => {
    const { w } = await toStep2()
    expect(w.text()).toContain('保留 2 个文件')
    expect(w.text()).toContain('3.0 KB')
    expect(w.get('details.stripped').attributes('open')).toBeDefined()
    expect(w.text()).toContain('.env')
    expect(w.text()).toContain('凭据文件')
    expect(w.text()).toContain('my-tester')
  })

  it('版本号预填：card.version 优先，空时用 suggested_version', async () => {
    const { w } = await toStep2()
    expect((w.get('[data-testid="version"]').element as HTMLInputElement).value).toBe('1.0.0')
    const again = await toStep2({ card: card({ version: '2.3.0' }), suggested_version: '9.9.9' })
    expect((again.w.get('[data-testid="version"]').element as HTMLInputElement).value).toBe('2.3.0')
  })

  it('没有命中：不出现确认框，填了改动就能提交', async () => {
    const { w } = await toStep2()
    expect(w.find('[data-testid="ack"]').exists()).toBe(false)
    expect(submitBtn(w).attributes('disabled')).toBeDefined() // 还没写「这一版改了什么」
    await fillForm(w)
    expect(submitBtn(w).attributes('disabled')).toBeUndefined()
  })

  it('改动说明 > 500 字：计数标出来，提交禁用', async () => {
    const { w } = await toStep2()
    await fillForm(w, '字'.repeat(501))
    expect(w.get('[data-testid="changes-count"]').text()).toBe('501/500')
    expect(submitBtn(w).attributes('disabled')).toBeDefined()
    await fillForm(w, '字'.repeat(500))
    expect(w.get('[data-testid="changes-count"]').text()).toBe('500/500')
    expect(submitBtn(w).attributes('disabled')).toBeUndefined()
  })

  it('有命中：红字列出，不勾「我逐条看过了」提交就禁用', async () => {
    const { w } = await toStep2({ findings: [{ path: 'run.py', line: 3, rule: 'api-key', masked: 'sk-****9f' }] })
    expect(w.text()).toContain('run.py:3')
    expect(w.text()).toContain('sk-****9f')
    expect(w.get('[data-testid="ack"]').text()).toContain('我逐条看过了，这些都不是真实凭据')
    await fillForm(w)
    expect(submitBtn(w).attributes('disabled')).toBeDefined()
    await w.get('[data-testid="ack"] input').setValue(true)
    expect(submitBtn(w).attributes('disabled')).toBeUndefined()
  })

  it('解析出的安装卡显示出来（SkillCardView）', async () => {
    const { w } = await toStep2({ card: card({ version: '', changes: '', requires: ['python>=3.10'] }) })
    expect(w.text()).toContain('python>=3.10')
  })

  it('admin 看到「可见角色」，普通用户看不到', async () => {
    signIn(true)
    const a = await toStep2({ roles: ['dev'] })
    const opts = a.w.findAll('[data-testid="role-option"]')
    expect(opts.map((o) => o.text())).toEqual(['dev', 'qa'])
    expect((opts[0].get('input').element as HTMLInputElement).checked).toBe(true)
    expect(adminRoles).toHaveBeenCalled()

    signIn(false)
    adminRoles.mockClear()
    const b = await toStep2()
    expect(b.w.text()).not.toContain('可见角色')
    expect(adminRoles).not.toHaveBeenCalled()
  })

  it('?draft=7 进来先取草稿、直接到第 2 步', async () => {
    const { w } = await mountView('/skills/upload?draft=7')
    expect(skillDraft).toHaveBeenCalledWith(7)
    expect(uploadSkill).not.toHaveBeenCalled()
    expect(w.find('[data-testid="dropzone"]').exists()).toBe(false)
    expect(w.find('[data-testid="version"]').exists()).toBe(true)
  })

  it('?draft= 取不到（过期了）：说一句，退回第 1 步', async () => {
    skillDraft.mockRejectedValue(new NotFound())
    const { w } = await mountView('/skills/upload?draft=7')
    expect(w.get('[role="alert"]').text()).toContain('草稿不存在或已过期')
    expect(w.find('[data-testid="dropzone"]').exists()).toBe(true)
  })
})

describe('提交与丢弃', () => {
  async function ready(over: Partial<SkillDraft> = {}) {
    uploadSkill.mockResolvedValue(draft(over))
    const r = await mountView()
    await pickZip(r.w)
    await fillForm(r.w)
    return r
  }

  it('先存一次再提交：表单字段按卡的形状发出去', async () => {
    const { w } = await ready()
    await w.get('[data-testid="version"]').setValue('1.2.0')
    await w.get('[data-testid="requires"]').setValue('python>=3.10\n\n uv ')
    await w.get('[data-testid="setup"]').setValue('复制配置')
    await w.get('[data-testid="check"]').setValue('python bin/x.py')
    await w.get('[data-testid="user-todo"]').setValue('填密码\n配 token')
    await w.get('[data-testid="recommends"]').setValue('my-kb, tracker  my-code')
    await w.get('[data-testid="needs-canon"]').setValue(true)
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(updateSkillDraft).toHaveBeenCalledWith(7, {
      version: '1.2.0',
      card: {
        changes: '修了一个坑',
        needs_canon: true,
        requires: ['python>=3.10', 'uv'],
        setup: '复制配置',
        check: 'python bin/x.py',
        user_todo: ['填密码', '配 token'],
        recommends: ['my-kb', 'tracker', 'my-code'],
      },
      findings_ack: false,
    })
    expect(submitSkillDraft).toHaveBeenCalledWith(7)
    expect(updateSkillDraft.mock.invocationCallOrder[0]).toBeLessThan(submitSkillDraft.mock.invocationCallOrder[0])
  })

  it('admin 提交时带上 roles', async () => {
    signIn(true)
    const { w } = await ready({ roles: ['dev'] })
    await w.findAll('[data-testid="role-option"] input')[1].setValue(true)
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(updateSkillDraft.mock.calls[0][1].roles).toEqual(['dev', 'qa'])
  })

  it('普通用户提交不带 roles', async () => {
    const { w } = await ready()
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect('roles' in updateSkillDraft.mock.calls[0][1]).toBe(false)
  })

  it('pending：已提交，等管理员审，去「我上传的」', async () => {
    const { w, router } = await ready()
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => t.text)).toContain('已提交，等管理员审。')
    expect(router.currentRoute.value.path).toBe('/skills')
    expect(router.currentRoute.value.query.tab).toBe('mine')
  })

  it('listed：已上架，去详情页', async () => {
    submitSkillDraft.mockResolvedValue({ id: 7, skill: 'my-tester', version: '1.0.0', status: 'listed' })
    const { w, router } = await ready()
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(useToast().items.map((t) => t.text)).toContain('已上架。')
    expect(router.currentRoute.value.path).toBe('/skills/my-tester')
  })

  it('提交 422：problems 逐条列在按钮上方，不跳走', async () => {
    submitSkillDraft.mockRejectedValue(
      new ApiError(422, '版本号不对', { reason: '版本号不对', problems: ['版本号 1.0.0 已用过', '依赖写太长'] }),
    )
    const { w, router } = await ready()
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(w.findAll('[role="alert"] li').map((l) => l.text())).toEqual(['版本号 1.0.0 已用过', '依赖写太长'])
    expect(router.currentRoute.value.path).toBe('/skills/upload')
    expect(submitBtn(w).attributes('disabled')).toBeUndefined()
  })

  it('存草稿就失败（保存 422）：同样列出来，不提交', async () => {
    updateSkillDraft.mockRejectedValue(new ApiError(422, '版本号要写成 1.2.3', '版本号要写成 1.2.3'))
    const { w } = await ready()
    await submitBtn(w).trigger('click')
    await flushPromises()
    expect(submitSkillDraft).not.toHaveBeenCalled()
    expect(w.get('[role="alert"]').text()).toContain('版本号要写成 1.2.3')
  })

  it('丢弃草稿：调 discardSkillDraft，回「我上传的」', async () => {
    const { w, router } = await ready()
    await btn(w, '丢弃草稿').trigger('click')
    await flushPromises()
    expect(discardSkillDraft).toHaveBeenCalledWith(7)
    expect(router.currentRoute.value.path).toBe('/skills')
    expect(router.currentRoute.value.query.tab).toBe('mine')
  })
})
