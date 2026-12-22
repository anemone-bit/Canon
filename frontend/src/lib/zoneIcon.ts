import { BookOpen, Code, Database, Folder, Layers, Library, Lock } from 'lucide-vue-next'
import type { Component } from 'vue'

import { sectionOf } from './layout'

/**
 * 目录 / 分区配哪个图标。看分区的类型（canon.toml 的 kind）：接口、库表、服务档案各有一个，受保护的是锁，
 * 其余是书；没声明过的目录是文件夹。
 */
const KIND_ICONS: Record<string, Component> = { api: Code, table: Database, service: Layers, doc: BookOpen }

export function zoneIcon(key: string | null | undefined): Component {
  if (!key) return Folder
  if (key === '.') return Library
  const section = sectionOf(key)
  if (!section?.declared && !section?.protected) return Folder
  return section.protected ? Lock : (KIND_ICONS[section.kind] ?? BookOpen)
}
