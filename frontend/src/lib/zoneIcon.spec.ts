import { BookOpen, Code, Database, Folder, Layers, Library, Lock } from 'lucide-vue-next'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import type { LayoutSection } from '../types'
import { setLayout } from './layout'
import { ZONE_PALETTE, zoneColor } from './zoneColor'
import { zoneIcon } from './zoneIcon'

const section = (path: string, over: Partial<LayoutSection> = {}): LayoutSection => ({
  path, label: '', kind: 'doc', declared: true, protected: false, ...over,
})

beforeEach(() =>
  setLayout({
    name: '',
    sections: [
      section('guides'),
      section('docs/apis', { kind: 'api' }),
      section('docs/tables', { kind: 'table' }),
      section('services', { kind: 'service' }),
      section('secret', { protected: true }),
      section('scratch', { declared: false }),
    ],
  }),
)
afterEach(() => setLayout(null))

describe('目录 / 分区的图标', () => {
  it('图标看分区的类型', () => {
    expect(zoneIcon('guides')).toBe(BookOpen)
    expect(zoneIcon('docs/apis')).toBe(Code)
    expect(zoneIcon('docs/tables')).toBe(Database)
    expect(zoneIcon('services')).toBe(Layers)
  })

  it('受保护的是锁，根级是书架，规范里没写的目录是文件夹', () => {
    expect(zoneIcon('secret')).toBe(Lock)
    expect(zoneIcon('.')).toBe(Library)
    expect(zoneIcon('scratch')).toBe(Folder)
    expect(zoneIcon('docs')).toBe(Folder)
  })

  it('没有分区信息时回落成文件夹，不抛', () => {
    expect(zoneIcon(null)).toBe(Folder)
    expect(zoneIcon('')).toBe(Folder)
  })
})

describe('分区配色', () => {
  it('十个以内的分区两两不同', () => {
    const names = Array.from({ length: ZONE_PALETTE.length }, (_, i) => `z${i}`)
    setLayout({ name: '', sections: names.map((n) => section(n)) })
    expect(new Set(names.map(zoneColor)).size).toBe(names.length)
  })

  it('比色板还多也有颜色，不死循环', () => {
    const names = Array.from({ length: 25 }, (_, i) => `z${i}`)
    setLayout({ name: '', sections: names.map((n) => section(n)) })
    for (const n of names) expect(ZONE_PALETTE).toContain(zoneColor(n))
  })

  it('在末尾加一个分区，已有的颜色不变', () => {
    const before = [section('guides'), section('docs/apis')]
    setLayout({ name: '', sections: before })
    const colors = before.map((s) => zoneColor(s.path))
    setLayout({ name: '', sections: [...before, section('new')] })
    expect(before.map((s) => zoneColor(s.path))).toEqual(colors)
  })
})
