import { afterEach, describe, expect, it } from 'vitest'

import type { LayoutSection } from '../types'
import { dirLabel, evidenceInUse, layoutName, sectionOf, setLayout, zoneLabel, zoneLink } from './layout'

const section = (path: string, over: Partial<LayoutSection> = {}): LayoutSection => ({
  path, label: '', kind: 'doc', declared: true, protected: false, ...over,
})

afterEach(() => setLayout(null))

describe('知识库规范', () => {
  it('没有会话、没有规范：名字空着，分区名就是目录', () => {
    expect(layoutName()).toBe('')
    expect(sectionOf('docs')).toBeUndefined()
    expect(zoneLabel('docs/apis')).toBe('docs/apis')
  })

  it('起了显示名就用显示名，没起就是目录；根级叫「根目录」', () => {
    setLayout({ name: '手册', sections: [section('docs/apis', { label: '接口' }), section('notes')] })
    expect(layoutName()).toBe('手册')
    expect(zoneLabel('docs/apis')).toBe('接口')
    expect(zoneLabel('notes')).toBe('notes')
    expect(zoneLabel('.')).toBe('根目录')
  })

  it('目录起了显示名就用它，没起是自己这一段', () => {
    setLayout({ name: '', sections: [section('docs/apis', { label: '接口' })] })
    expect(dirLabel('docs/apis')).toBe('接口')
    expect(dirLabel('docs/apis/shop')).toBe('shop')
  })

  it('后端说一篇都没写依据，才算不用依据', () => {
    expect(evidenceInUse()).toBe(true)
    setLayout({ name: '', evidence: false, sections: [] })
    expect(evidenceInUse()).toBe(false)
  })

  it('分区就是目录；根级写成空路径，不写 `.`（URL 里会被折叠掉）', () => {
    expect(zoneLink('docs/apis')).toBe('/dir/docs/apis')
    expect(zoneLink('.')).toBe('/dir/')
  })
})
