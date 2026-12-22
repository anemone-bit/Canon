/**
 * 把后端给的扁平文档列表还原成库的真实文件夹树。
 *
 * `/api/nav` 一次给全部可见文档，每篇带自己的 `dir`。这里按 `/` 拆开重新
 * 嵌套——树根就是库根，**不剥公共前缀**：只看得见 `program/apis/*` 的人也该看到
 * `program/apis/` 这两层，而不是 `account/` 突兀地摆在最外层。
 */

export interface NavDoc {
  path: string
  basename: string
  title: string
  dir: string
  zone: string
}

export interface TreeFolder {
  /** 这一层的名字（不含父路径） */
  name: string
  /** 完整相对路径，用作 key 与开合状态的键 */
  path: string
  folders: TreeFolder[]
  docs: NavDoc[]
  /** 含全部子孙的文档数 */
  count: number
}

function segments(dir: string): string[] {
  if (!dir || dir === '.') return []
  return dir.split('/').filter(Boolean)
}

function emptyFolder(name: string, path: string): TreeFolder {
  return { name, path, folders: [], docs: [], count: 0 }
}

export function buildTree(docs: NavDoc[]): TreeFolder {
  const root = emptyFolder('', '')

  for (const d of docs) {
    let node = root
    for (const part of segments(d.dir)) {
      const path = node.path ? `${node.path}/${part}` : part
      let child = node.folders.find((f) => f.name === part)
      if (!child) {
        child = emptyFolder(part, path)
        node.folders.push(child)
      }
      node = child
    }
    node.docs.push(d)
  }

  const finish = (node: TreeFolder): number => {
    node.folders.sort((a, b) => a.name.localeCompare(b.name))
    node.docs.sort((a, b) => a.title.localeCompare(b.title))
    node.count = node.docs.length + node.folders.reduce((n, f) => n + finish(f), 0)
    return node.count
  }
  finish(root)
  return root
}

/** 按完整路径找到那一层；根（`''` 或 `'.'`）就是树根，找不到给 null。 */
export function findFolder(root: TreeFolder, path: string): TreeFolder | null {
  let node: TreeFolder | undefined = root
  for (const part of segments(path)) {
    node = node.folders.find((f) => f.name === part)
    if (!node) return null
  }
  return node
}

/**
 * 按关键词裁剪一棵树，只留下命中的文档与通往它们的路径。
 * 返回 null 表示这一支整个没命中。
 */
export function filterTree(node: TreeFolder, needle: string): TreeFolder | null {
  const key = needle.trim().toLowerCase()
  if (!key) return node

  const docs = node.docs.filter(
    (d) => d.title.toLowerCase().includes(key) || d.basename.toLowerCase().includes(key),
  )
  const folders = node.folders
    .map((f) => filterTree(f, key))
    .filter((f): f is TreeFolder => f !== null)

  if (!docs.length && !folders.length) return null
  return {
    ...node,
    docs,
    folders,
    count: docs.length + folders.reduce((n, f) => n + f.count, 0),
  }
}
