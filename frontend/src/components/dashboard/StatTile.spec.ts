import { mount } from '@vue/test-utils'
import { Users } from 'lucide-vue-next'
import { describe, expect, it } from 'vitest'

import StatTile from './StatTile.vue'

describe('统计条的一格', () => {
  it('数字带千分位，下面是名称', () => {
    const wrapper = mount(StatTile, { props: { label: '活跃人数', value: 1739, icon: Users } })
    expect(wrapper.get('.num').text()).toBe('1,739')
    expect(wrapper.get('.label').text()).toBe('活跃人数')
  })
})
