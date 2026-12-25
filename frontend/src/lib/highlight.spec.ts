import { describe, expect, it } from 'vitest'

import { highlight, snippetParts } from './highlight'
import type { Segment } from './highlight'

const hits = (segs: Segment[]) => segs.filter((s) => s.hit).map((s) => s.text)

describe('命中分段', () => {
  it('中文词分开命中：前端不自己切词，只认后端给的 terms', () => {
    expect(hits(highlight('账户权限的说明', ['账户', '权限']))).toEqual(['账户', '权限'])
  })

  it('长词优先：母子词同时给出时，不把长词切成两截', () => {
    expect(highlight('账户权限说明', ['账户', '账户权限'])).toEqual([
      { text: '账户权限', hit: true },
      { text: '说明', hit: false },
    ])
  })

  it('大小写不敏感，原文大小写不变', () => {
    expect(hits(highlight('CRM 与 crm', ['crm']))).toEqual(['CRM', 'crm'])
  })

  it('正则元字符按字面匹配', () => {
    expect(hits(highlight('c++ 和 a.b 以及 axb', ['c++', 'a.b']))).toEqual(['c++', 'a.b'])
  })

  it('没有 terms 就原样一段', () => {
    expect(highlight('原文', [])).toEqual([{ text: '原文', hit: false }])
  })

  it('空白与重复的词不影响结果', () => {
    expect(highlight('苹果', ['', ' ', '苹果', '苹果'])).toEqual([{ text: '苹果', hit: true }])
  })

  it('分段拼回去一字不差——像标签的文字也只是文字', () => {
    const text = '<img src=x onerror=alert(1)> 苹果 &amp;'
    expect(highlight(text, ['苹果']).map((s) => s.text).join('')).toBe(text)
  })

  it('空串给空数组', () => {
    expect(highlight('', ['a'])).toEqual([])
  })
})

describe('片段里的行内 code', () => {
  it('成对的反引号变成 code，里面照样高亮', () => {
    const parts = snippetParts('调用 `getUser` 返回用户', ['getuser', '用户'])
    expect(parts.map((p) => p.code)).toEqual([false, true, false])
    expect(hits(parts[1].segments)).toEqual(['getUser'])
    expect(hits(parts[2].segments)).toEqual(['用户'])
  })

  it('落单的反引号原样留着——片段可能正好截在代码中间', () => {
    expect(snippetParts('截断处 `half', [])).toEqual([
      { code: false, segments: [{ text: '截断处 `half', hit: false }] },
    ])
  })
})

/** 片段洗过之后给人看的字（code 两边补回反引号，好认） */
const shown = (snippet: string, terms: string[] = []) =>
  snippetParts(snippet, terms)
    .map((p) => {
      const text = p.segments.map((s) => s.text).join('')
      return p.code ? `\`${text}\`` : text
    })
    .join('')

describe('片段只给人看：Markdown 记号洗掉', () => {
  it.each([
    ['wikilink 没写别名：显示目标的名字', '见 [[支付接口]] 与 [[apis/退款.md]]', '见 支付接口 与 退款'],
    ['带别名的显示别名，表格里转义的竖线也认', '见 [[pay|支付服务]]、[[pay\\|收银台]]', '见 支付服务、收银台'],
    ['别名是空的：退回目标', '见 [[pay|]] 吧', '见 pay 吧'],
    ['带小节的和正文页一个写法；只有小节的显示小节', '见 [[退款#对账]]、[[#幂等]]', '见 退款 § 对账、幂等'],
    ['嵌入的图片、文档显示名字', '流程 ![[流程图.png]] 如上', '流程 流程图.png 如上'],
    ['普通链接与图片显示文字', '看 [部署](../ops/deploy.md) 和 ![架构](/x.png)', '看 部署 和 架构'],
    ['粗体、斜体', '**现象**：先是 *偶发*，后来 ***必现***，__注意__ 看 _这里_', '现象：先是 偶发，后来 必现，注意 看 这里'],
    ['粗体里收尾是标点、后面紧跟着字', '**现象：**下单失败**原因：**库存', '现象：下单失败原因：库存'],
    ['粗体套着链接、斜体、行内代码', '**见 [[pay|支付]]**，**用 `a*b` 算**，**粗 *斜***', '见 支付，用 `a*b` 算，粗 斜'],
    ['粗体紧挨着英文', '走HTTP**必须**加密，**API**文档', '走HTTP必须加密，API文档'],
  ])('%s', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it.each([
    ['表格：分隔行没了，单元格之间一个点', '接口如下 | 方法 | 路径 | |---|---| | POST | /pay | | GET | /pay/{id} |', '接口如下 · 方法 · 路径 · POST · /pay · GET · /pay/{id}'],
    ['带对齐的分隔行', '| 码 | 含义 | |:---|---:| | 1 | 成功 |', '码 · 含义 · 1 · 成功'],
    ['两头不写竖线的表格', '码 | 含义 --- | --- 1 | 成功', '码 · 含义 · 1 · 成功'],
    ['窗口开在表格中间：没有分隔行也认得', '订单: …付成功 | 通知商户 | | 40002 | 余额不足 | | 40003 …', '订单: …付成功 · 通知商户 · 40002 · 余额不足 · 40003 …'],
    ['只剩一行', '…| 方法 | 路径 |…', '…方法 · 路径…'],
    ['填着短横的格子是数据，留着', '| 码 | 备注 | |---|---| | 1 | - | | 2 | 有 |', '码 · 备注 · 1 · - · 2 · 有'],
    ['格子里转义的竖线是一个字', '| 值 | 说明 | |---|---| | a \\| b | 二选一 |', '值 · 说明 · a | b · 二选一'],
    ['格子里的行内代码不动', '| 值 | |---| | `a | b` |', '值 · `a | b`'],
  ])('%s', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it.each([
    ['下划线标识符', 'a_b_c 与 user_id、_id、__init__、_private_ 都是字段'],
    ['带空格的乘号', '2 * 3 * 4 等于 24'],
    ['不带空格的乘号、乘方', '2*3*4 和 a*b、c*d，2**10 与 3**4'],
    ['正文里的竖线、或运算', '用 a | b 表示二选一，true || false'],
    ['管道命令', 'cat x | grep y | wc -l'],
    ['绝对值', '|x| 加 |y|'],
    ['通配符与参数', '匹配 src/**/*.ts 和 test/**/*.ts，*.md、*.txt；f(*args, **kwargs)'],
    ['count(*)', 'count(*) 和 sum(*)'],
    ['下标', 'arr[0][1] 与 m[k[0]] 和 [待定]'],
    ['短横与分割', '甲 - 乙 -- 丙 --- 丁'],
    ['行首的列表记号', '* 第一 * 第二'],
    ['没被截断的落单记号', '他写了 **一半 就停了'],
  ])('正经文字一个字不吃：%s', (_name, raw) => {
    expect(shown(raw)).toBe(raw)
  })

  it('反引号里原样：记号就是代码的一部分', () => {
    const raw = '写成 `[[pay|支付]]`、`**x**`、`| a | b |`、`a\\|b`'
    expect(shown(raw)).toBe(raw)
  })

  it.each([
    ['右边截在链接中间', '参见 [[支付接…', '参见 支付接…'],
    ['右边截在别名中间', '参见 [[pay|支付服…', '参见 支付服…'],
    ['右边只剩半个括号', '参见 [[支付接口]…', '参见 支付接口…'],
    ['右边只剩开头', '参见 [[…', '参见 …'],
    ['右边截在两个括号中间', '参见 […', '参见 …'],
    ['左边截在链接中间', '…付接口]] 的说明', '…付接口 的说明'],
    ['左边截在目标中间，后面有别名', '…ay|支付服务]] 的说明', '…支付服务 的说明'],
    ['左边只剩半个括号', '…] 的说明', '…的说明'],
    ['前面有小节路径', '退款 > 流程:…付接口]] 的说明', '退款 > 流程:…付接口 的说明'],
    ['右边截在普通链接的地址里', '看 [部署](../ops/dep…', '看 部署…'],
    ['左边截在普通链接的文字里', '…署](../ops/deploy.md) 一节', '…署 一节'],
    ['左边截掉了粗体的开头', '…现象** 之后 **原因** 是', '…现象 之后 原因 是'],
    ['右边截掉了粗体的结尾', '先看 **现象是下单…', '先看 现象是下单…'],
    ['截在两个星号中间', '…*现象** 与 **原因*…', '…现象 与 原因…'],
    ['右边截在分隔行里', '| 码 | 含义 | |---|--…', '码 · 含义…'],
    ['左边截在分隔行里', '…--|---| | 1 | 成功 |', '…1 · 成功'],
  ])('截断处不留半个记号：%s', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it.each([
    ['整块在片段里', '执行 ```sql SELECT * FROM a WHERE b = *c* ``` 即可', '执行 `SELECT * FROM a WHERE b = *c* ` 即可'],
    ['右边截掉了收尾', '执行 ```sql SELECT a | b FROM **c…', '执行 `SELECT a | b FROM **c`…'],
    ['左边截掉了开头', '…a | b FROM **c ``` 之后看 **结果**', '…`a | b FROM **c ` 之后看 结果'],
    ['左边截掉了开头，后面还有一整块', '…= *a* ``` 再写 `.env`： ```bash A=1 ``` 完', '…`= *a* ` 再写 `.env`： `A=1 ` 完'],
    ['右边正好截在冒号后面', '配置 ``` server: port:…', '配置 ` server: port:`…'],
    ['没写语言的，第一个词是代码', '执行 ``` kubectl get pods ``` 看看', '执行 ` kubectl get pods ` 看看'],
    ['一行写完的，第一个词也是代码', '执行 ```npm install``` 再 ```git push origin main```', '执行 `npm install` 再 `git push origin main`'],
  ])('代码块折成一行也还是代码：%s', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it.each([
    ['左边', '…_CLASS` 就会建，再设 `A_B` 和 `C|D` 与 **重点**', '…`_CLASS` 就会建，再设 `A_B` 和 `C|D` 与 重点'],
    ['右边', '再设 `A_B` 和 `**kw…', '再设 `A_B` 和 `**kw`…'],
    ['两边', '…_CLASS` 就会建，再设 `A_B` 和 `C_…', '…`_CLASS` 就会建，再设 `A_B` 和 `C_`…'],
  ])('截在行内代码中间：代码与正文不颠倒（%s）', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it.each([
    ['一块', '按 ` 键打开控制台 ```js console.log(1) ``` 再按 ` 关闭', '按 ` 键打开控制台 console.log(1)  再按 ` 关闭'],
    ['两块', '按 ` 键，跑 ```js a() ``` 再跑 ```js b() ``` 再按 ` 关闭', '按 ` 键，跑 a()  再跑 b()  再按 ` 关闭'],
  ])('落单的反引号之间夹着代码块：代码还在，没有占位符（%s）', (_name, raw, want) => {
    expect(shown(raw)).toBe(want)
  })

  it('高亮认的是洗过的字：记号隔开的词连上了', () => {
    const parts = snippetParts('**退**款走 [[pay|支付服务]]', ['退款', '支付'])
    expect(parts).toHaveLength(1)
    expect(hits(parts[0].segments)).toEqual(['退款', '支付'])
  })

  it('只剩文字：像标签的也只是文字，分段里没有 HTML', () => {
    expect(shown('**<img src=x onerror=alert(1)>** &amp;')).toBe('<img src=x onerror=alert(1)> &amp;')
  })
})
