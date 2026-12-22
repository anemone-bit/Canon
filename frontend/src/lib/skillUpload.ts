/**
 * 技能上传页的纯函数：递归读拖进来的目录、组 FormData、
 * 把后端的 422 / 413 说成人话、表单里「每行一条」「逗号或空格分隔」的拆分。
 *
 * 读目录单拎出来是为了能喂假的 entry 测：浏览器的 FileSystemEntry 在 jsdom 里没有。
 */
import { ApiError } from '../api'
import { folderPayload } from './skills'

export interface PickedFile {
  /** 相对路径，含最外层目录名（服务端自己去掉单一的顶层目录）。 */
  path: string
  file: File
}

/** FileSystemEntry 里用得到的那几个成员（`DataTransferItem.webkitGetAsEntry()` 的返回）。 */
export interface FsEntryLike {
  isFile: boolean
  isDirectory: boolean
  name: string
  file?: (ok: (file: File) => void, fail?: (err: unknown) => void) => void
  createReader?: () => {
    readEntries: (ok: (entries: FsEntryLike[]) => void, fail?: (err: unknown) => void) => void
  }
}

function fileOf(entry: FsEntryLike): Promise<File> {
  return new Promise((ok, fail) => entry.file!(ok, fail))
}

/** readEntries 一次只给一批（Chrome 是 100 个），要读到返回空数组为止。 */
async function childrenOf(entry: FsEntryLike): Promise<FsEntryLike[]> {
  const reader = entry.createReader!()
  const all: FsEntryLike[] = []
  for (;;) {
    const batch = await new Promise<FsEntryLike[]>((ok, fail) => reader.readEntries(ok, fail))
    if (!batch.length) return all
    all.push(...batch)
  }
}

export interface ReadOptions {
  /** 目录名在这里面就不下去读（依赖 / 缓存目录：动辄几万个文件）；每剪掉一个目录算跳过 1 项。 */
  skipDirs?: readonly string[]
  /** 同时读几个文件（`file()` 调用）；默认 8。 */
  concurrency?: number
}

/**
 * 递归读拖进来的条目：文件按名字、目录按「目录名/…」给出相对路径。
 * 先走一遍目录树（遇到 skipDirs 里的目录直接剪掉、不读它的内容），再以有限并发取各文件的 File；
 * 结果顺序与遍历顺序一致（确定性），skipped 是被剪掉的目录个数。
 */
export async function readEntryTree(
  entries: FsEntryLike[],
  opts: ReadOptions = {},
): Promise<{ files: PickedFile[]; skipped: number }> {
  // 目录名不分大小写（Windows / macOS 上 Node_Modules 与 node_modules 是同一个目录）
  const skipDirs = (opts.skipDirs ?? []).map((d) => d.toLowerCase())
  const limit = Math.max(1, opts.concurrency ?? 8)
  const found: { path: string; entry: FsEntryLike }[] = []
  let skipped = 0

  async function walk(list: FsEntryLike[], prefix: string) {
    for (const entry of list) {
      const path = `${prefix}${entry.name}`
      if (entry.isFile) found.push({ path, entry })
      else if (entry.isDirectory) {
        if (skipDirs.includes(entry.name.toLowerCase())) skipped++
        else await walk(await childrenOf(entry), `${path}/`)
      }
    }
  }
  await walk(entries, '')

  const files: PickedFile[] = new Array(found.length)
  let next = 0
  async function worker() {
    while (next < found.length) {
      const i = next++
      files[i] = { path: found[i].path, file: await fileOf(found[i].entry) }
    }
  }
  await Promise.all(Array.from({ length: Math.min(limit, found.length) }, worker))
  return { files, skipped }
}

/** `<input webkitdirectory>` 选出来的文件：路径取 webkitRelativePath（没有就退回文件名）。 */
export function pickedFromInput(files: ArrayLike<File>): PickedFile[] {
  return Array.from(files).map((file) => ({ path: file.webkitRelativePath || file.name, file }))
}

export type UploadSource = { zip: File } | { folder: PickedFile[] }

/**
 * 上传表单：zip → `file`；文件夹 → 每个文件一个 `files`，外加 `paths`（相对路径的 JSON 数组，顺序与 files 一致）；
 * 传新版本时加 `for`。文件夹先过 folderPayload（.venv、node_modules 等不上传），skipped 是被跳过的个数。
 */
export function buildUploadForm(
  source: UploadSource,
  forName?: string | null,
): { form: FormData; kept: number; skipped: number } {
  const form = new FormData()
  let kept = 1
  let skipped = 0
  if ('zip' in source) {
    form.append('file', source.zip)
  } else {
    const payload = folderPayload(source.folder)
    kept = payload.kept.length
    skipped = payload.skipped
    for (const f of payload.kept) form.append('files', f.file, f.file.name)
    form.append('paths', JSON.stringify(payload.kept.map((f) => f.path)))
  }
  if (forName) form.append('for', forName)
  return { form, kept, skipped }
}

/** 后端的 `detail` 是 `{reason, problems}`（逐条）或一句话；返回要列出来的几条，没有逐条时是那一句。 */
export function problemsOf(err: unknown): string[] {
  if (err instanceof ApiError) {
    const d = err.detail
    if (d && typeof d === 'object') {
      const problems = (d as { problems?: unknown }).problems
      if (Array.isArray(problems) && problems.length) return problems.map(String)
    }
    return [err.message]
  }
  return [err instanceof Error ? err.message : '操作失败']
}

/** 上传失败的说法：413 换成「太大了（上限 N MB）」（N 取自后端那句话里的数），其余同 problemsOf。 */
export function uploadProblems(err: unknown): string[] {
  if (err instanceof ApiError && err.status === 413) {
    const n = /上限\s*(\d+)/.exec(err.message)?.[1]
    return [n ? `太大了（上限 ${n} MB）` : '太大了，请去掉 .venv、node_modules 之类再传']
  }
  return problemsOf(err)
}

/** 「每行一条」：去掉空行与首尾空白。 */
export function splitLines(text: string): string[] {
  return text
    .split(/\r?\n/)
    .map((s) => s.trim())
    .filter(Boolean)
}

/** 「逗号或空格分隔」（中文逗号也算）。 */
export function splitWords(text: string): string[] {
  return text.split(/[\s,，]+/).filter(Boolean)
}
