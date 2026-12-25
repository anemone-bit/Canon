# 知识库规范

Canon 的知识库就是一个放 Markdown 的目录。**目录怎么分、写得多规范，由你决定**：

- 什么都不配：任意目录结构都能索引、检索、阅读，顶层目录名就是分区名。
- 在库根放一个 `canon.toml`：声明分区、必填字段、受保护目录和写入规则。人在网页上改、AI 经 MCP 写、`git push` 进来，过的是同一套规则。

`canon.toml` 和文档一起进 git，提交后随下一次索引生效。写错了不会生效，原因显示在「库健康」页和 `canon index` 的输出里，继续沿用上一版。

## 一份完整的例子

```toml
version = 1
name = "团队知识库"                  # 浏览器标签页上显示的库名

required = ["updated"]              # 全库新文档都必填的 frontmatter 字段
protected = ["secrets"]             # 受保护目录：可以看（由角色决定），谁都不能从站内或 AI 写
ignore = ["templates"]              # 不属于知识库：不索引、不可写

[[section]]
path = "guides"
label = "指南"

[[section]]
path = "apis"
label = "接口契约"
kind = "api"
by_service = true                   # 下一级目录名就是服务名：apis/shop/…
required = ["service", "evidence"]

[[section]]
path = "tables"
label = "库表结构"
kind = "table"

[[section]]
path = "services"
label = "服务档案"
kind = "service"

[[section]]
path = "notes"
label = "记录"
dated = true                        # 文件名允许带日期前缀

[rules]
clean_filename = "off"
paired_changes = "off"

[provenance]
verified = ["源码核实", "已测试"]
```

## 分区

一个分区就是一个目录，可以多级（`docs/apis`）。没声明的目录照样能用。

| 字段 | 说明 |
|---|---|
| `path` | 必填。库内相对目录 |
| `label` | 界面上的显示名，不写就显示目录名 |
| `kind` | 放哪类文档，见下表。默认 `doc` |
| `required` | 这个分区的新文档额外必填的 frontmatter 字段 |
| `by_service` | `true`：下一级目录名就是服务名，文档自动挂到那个服务 |
| `dated` | `true`：文件名允许带日期前缀 |
| `tier` | 目录树上的小角标，如 `L1`。只是展示，不影响权限 |

| `kind` | Canon 会多做什么 |
|---|---|
| `doc` | 普通文档 |
| `api` | 从二级标题 `## GET /orders — ListOrders` 抽出接口清单，供 `find_api` 使用。frontmatter 里写 `route_prefix` 会拼成完整路径 |
| `table` | 从三级标题 `` ### `orders` `` 抽出库表清单，供 `find_table` 使用 |
| `service` | 服务档案，文件名就是服务名。打开服务页先看到它，下面列出这个服务的全部文档 |

单篇文档可以在 frontmatter 里写 `kind: api` 覆盖分区的设定。

## Frontmatter

全部可选，除非 `canon.toml` 里写了必填。Canon 认识这些：

```yaml
---
title: 订单接口            # 不写就用文件名
service: shop             # 属于哪个服务
tags: [订单, 交易]
evidence: 源码核实         # 依据。写成 [provenance].verified 里的值才显示「已核实」
updated: 2026-01-01       # 最后一次核对的日期，超过 90 天提示「可能过时」
---
```

库根的文档、各目录的 `README.md` / `index.md`，以及 `00-` 开头的说明文档不受必填约束，也不会被判为过时或孤立。

## 链接

两种写法都认，都会进关系图和反向引用：

| 写法 | 说明 |
|---|---|
| `[[文件名]]` | 按文件名找，不用写路径，文件换了目录也不会断 |
| `[[文件名#小节]]`、`[[文件名\|显示的字]]` | 指到某一节；换个显示文字 |
| `[显示的字](../guides/deploy.md)`、`![](img/flow.png)` | 普通 Markdown 链接和图片。相对路径从当前文件算起，`/` 开头的从库根算起 |
| `[显示的字][部署]`，另起一行写 `[部署]: ../guides/deploy.md` | 引用式写法，地址只写一处 |

指不到东西的链接会标红、不可点，并列进「库健康」。

**重名怎么办**：各目录可以有自己的 `README.md` / `index.md`。其它文件名应当全库唯一，这样 `[[文件名]]` 才有确定的指向。已有的库里若有重名，目录最浅的那篇占用短名字，其余用不带扩展名的路径来指，如 `[[docs/setup]]`。

## 待确认

拿不准的内容放进名为「待确认」的小节。页面上整节标灰，AI 引用时会说明它没有核实。

## 写入规则

每条规则可以设成 `error`（拦下）、`warn`（只提示）、`off`（不查）。

| 规则 | 默认 | 查什么 |
|---|---|---|
| `unique_filename` | error | 文件名全库唯一（`README.md`、`index.md` 除外） |
| `clean_filename` | warn | 文件名不带日期、版本号、状态 |
| `frontmatter_fields` | error | 必填字段齐全。改老文档时，本来就缺的字段只提示 |
| `links_resolve` | error | 新增的链接指得到东西，文档换目录后自己的相对链接也还指得到。原有的断链不追究 |
| `no_sensitive` | error | 不新增对受保护目录的引用。原有的不追究 |
| `paired_changes` | warn | 改了文档，提醒同步它的 `<文件名>-变更历史` 和服务档案 |
| `inbound_links` | error | 删除、改名时没有别的文档还指着它 |

还有一条不能关：不能写到库外、受保护目录和被忽略的路径，也不能写以 `.` 开头的文件。

## 同义词表

同一个东西有几种叫法时，在库根建一篇 `00-检索同义词表.md`，一行登记一组。搜其中任何一个，同组的都会一起搜。

```markdown
| 等价词 | 单向带上 | 说明 |
|---|---|---|
| 登录、登陆、sign in | | |
| 订单、order | | |
| 信用额度 | credit | credit 太泛，搜它时不反过来带「信用额度」 |
| 固定资产账户 | | 只有一个词：声明它是一个整词 |
```

- **等价词**互相带上；**单向带上**只在搜等价词时带上它们。
- 一格里多个词用顿号、逗号或分号分隔，空格不是分隔符。
- 可以有多张表、任意说明文字；只认表头第一格是「等价词」的表格。
- 只认库根这一个文件。写错的行跳过并列进「库健康」，不影响搜索。
- 上限：全表 1000 行，一行 12 个词，一个词 40 个字。

改完提交就生效。用 `canon synonyms --report` 逐组看它带来了哪些结果；搜索页勾「只搜原词」可以临时关掉。
