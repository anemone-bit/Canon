# 接入 AI 工具

Canon 自带 MCP 服务，地址是 `<站点>/mcp/`（streamable HTTP），用 `Authorization: Bearer <token>` 认证。Claude Code、Claude Desktop、Cursor、Codex 等支持 MCP 的工具都能接。

## 接入

最省事的办法：点网页右下角的插头按钮（「一键接入」），把复制到的内容整段发给你的 AI 工具，它会自己装好并自检。

手动接入：在「MCP token」页新建一枚 token，然后

```bash
claude mcp add --transport http canon http://localhost:8080/mcp/ \
  --header "Authorization: Bearer <token>"
```

其它客户端写进配置：

```json
{
  "mcpServers": {
    "canon": {
      "type": "http",
      "url": "http://localhost:8080/mcp/",
      "headers": { "Authorization": "Bearer <token>" }
    }
  }
}
```

## Token

- token 跟着人走：它看得到的，就是这个人看得到的。角色改了、账号停了，立即生效。
- 默认只读。要让 AI 能写，签发时勾上「允许写入」，并且这个人自己有写权限。
- 每人最多 5 枚。明文只显示一次，丢了就吊销重签。
- 自己的 token 要登录网页来签发和吊销，不能拿 token 去做。
- 例外是管理员的可写 token：它能调管理接口，给任何人签发、吊销 token，也能建账号、改密码。只在需要时签，用完就吊销。
- 「一键接入」用的是单独的一枚，每点一次换一枚新的，旧的随即失效。

## 工具

**读**

| 工具 | 用途 |
|---|---|
| `get_index` | 看全貌：分区、文档数、服务 |
| `search_kb` | 全文检索，可以按分区、服务、标签过滤。只回摘要和路径，没列全时会说一共有多少篇 |
| `get_doc` | 取一篇的正文，或用 `section=` 只取一节。太长的文档先回目录 |
| `find_api` | 按服务、方法、路径、控制器查接口 |
| `find_table` | 按表名、库名、服务查库表 |
| `get_service_facts` | 一个服务的档案，和属于它的全部文档。档案太长时先回目录 |
| `list_services` | 全部服务 |
| `list_related` | 一篇文档的引用关系 |
| `docs_for_repo` | 写某个代码仓库的那些文档 |
| `whoami` | 我是谁、能写哪里、有几条待办 |

**写**（要可写的 token）

| 工具 | 用途 |
|---|---|
| `write_kb` | 直接改：一次调用是一个变更集、一个 commit，全部通过才落库。要带上读到的版本号，被别人改过就拒绝，不会覆盖 |
| `propose_edit` | 提案：删除、移动等要由别人审的改动 |
| `submit_contribution` | 说明哪里不对、缺了什么，交给能写的人处理。只读的人也能用 |

**审核与技能**

| 工具 | 用途 |
|---|---|
| `list_queue` · `get_contribution` | 看待审、待修复 |
| `review_contribution` · `review_proposal` · `update_todo` | 审核与认领 |
| `list_skills` · `skill_package` | 看技能区、取安装包 |

检索结果都带出处：

```json
{
  "path": "apis/shop/shop-订单接口.md",
  "evidence": "源码核实",
  "verified": true,
  "updated": "2026-01-01",
  "stale": false
}
```

`verified: false` 是没核实过的，`stale: true` 是超过 90 天没核对的。工具说明里要求 AI 引用时把这两点讲出来。

## REST

读类工具有一份 REST 镜像，参数一样，方便脚本调用：

```bash
curl -X POST http://localhost:8080/api/tools/search_kb \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"query": "订单状态"}'
```

页面用的 JSON API 有交互文档，登录后打开 `/api/docs`。

## 在命令行里试

看看 AI 会得到什么：

```bash
canon tool get_index
canon tool find_api --arg service=shop --arg method=POST
canon tool search_kb --arg query=订单 --as-user alice    # 按 alice 的可见范围
```
