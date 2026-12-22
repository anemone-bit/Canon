import { describe, expect, it } from 'vitest'

import { swapTerm } from './synonyms'

describe('swapTerm：点一个同义词换词重搜', () => {
  it('把查询里的原词换成点的那个同义词，其余词不动', () => {
    expect(swapTerm('提现 审核', '提现', 'withdrawal')).toBe('withdrawal 审核')
  })

  it('不分大小写：用户打 kyc，后端报的是词表原文 KYC', () => {
    expect(swapTerm('kyc 流程', 'KYC', '实名认证')).toBe('实名认证 流程')
  })

  it('按字面找，不当正则：c++ 里的加号是字', () => {
    expect(swapTerm('c++ 教程', 'c++', 'cpp')).toBe('cpp 教程')
  })

  it('只换第一次出现的', () => {
    expect(swapTerm('提现提现', '提现', '退款')).toBe('退款提现')
  })

  it('查询里找不到原词（认词按分词结果，字面可以不同）：就只搜那个同义词', () => {
    expect(swapTerm('user_group 配置', 'user group', '用户分组')).toBe('用户分组')
  })

  it('不换到别的词中间：先找整段相等的，再找两边不紧挨字母数字的，最后才是字面第一处', () => {
    expect(swapTerm('distribution ib', 'IB', '渠道合作方')).toBe('distribution 渠道合作方')
    expect(swapTerm('预付款 付款', '付款', '存款')).toBe('预付款 存款')
    expect(swapTerm('user group 配置', 'user group', '用户分组')).toBe('用户分组 配置')
  })
})
