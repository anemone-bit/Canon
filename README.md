<p align="center">
  <img src="docs/images/logo.svg" width="80" alt="">
</p>

<h1 align="center">Canon</h1>

<p align="center">
  <b>一份 Markdown，人和 AI 都从这里读</b><br>
  自托管的团队知识库。人在网页上读写，Claude、Cursor 等 AI 工具通过 MCP 读写，权限和规则是同一套。
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13+-4a9ae8" alt="Python 3.13+">
  <img src="https://img.shields.io/badge/Vue-3-4a9ae8" alt="Vue 3">
  <img src="https://img.shields.io/badge/MCP-ready-4a9ae8" alt="MCP ready">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-4a9ae8" alt="License: MIT"></a>
</p>

<p align="center">
  <a href="#快速开始">快速开始</a> ·
  <a href="#接入-ai-工具">接入 AI 工具</a> ·
  <a href="#定义你的规范">定义规范</a> ·
  <a href="#文档">文档</a>
</p>

![首页](docs/images/home.png)

## 为什么用 Canon

让 AI 写代码、答问题，它得先知道你们团队的事：接口怎么约定、表里存了什么、上次故障怎么处理的。这些往往散在各处，AI 读不到；读到了，也分不清哪些早就过时、哪些没人核实过。

Canon 把它们收进一个知识库，并给每篇文档标上来历：

- **知道能不能信。** 每篇都可以写明依据、核对日期和对应的代码版本。太久没核对的会变黄，AI 引用时也拿得到这些信息。
- **人和 AI 守同一套规矩。** 看不到的目录，网页、检索、问答和 MCP 里都不存在；写进来的内容，不管出自谁手，都过同样的检查。
- **内容始终是你的。** 文档就是你 git 仓库里的 Markdown，每次改动是一个 commit。哪天不用 Canon 了，文件还在原处。
- **装起来很轻。** 不用向量模型、向量数据库和 GPU，也不用 API key。一个进程加一个 SQLite 文件就能跑，指向现成的 Markdown 目录就能用。只有站内问答需要配大模型。

## 为什么不用向量检索

- **找得准。** 团队知识里多是接口路径、表名、错误码，要的是一字不差。接口和库表还可以单独抽成清单，AI 直接查。
- **说得清。** 带上了哪些同义词、放宽时去掉了哪些词，结果里都写着。
- **改完很快就能搜到。** 不用重新切块、重算向量。一千篇文档，搜一次约 10 毫秒。
- **省上下文。** AI 先看摘要和目录，再按小节取正文，不用整篇读。

代价是不懂「意思相近」：搜「退钱」不会自动找到「退款」。这种词在[同义词表](docs/conventions.md#同义词表)里登记一次就行，大家搜了却搜不到的词会列在「库健康」里，照着补。AI 工具搜不到时，也可以自己换个说法再搜。

## 看看长什么样

**读文档**：标题下面就是依据、更新日期和代码版本，右边是大纲和引用了它的文档。

![文档页](docs/images/doc.png)

<table>
  <tr>
    <td width="50%"><img src="docs/images/search.png" alt="检索"></td>
    <td width="50%"><img src="docs/images/graph.png" alt="关系图"></td>
  </tr>
  <tr>
    <td align="center">检索：中文分词，带同义词，可按分区、服务、依据过滤</td>
    <td align="center">关系图：文档和服务之间怎么互相引用</td>
  </tr>
</table>

<details>
<summary>深色模式</summary>

![深色模式](docs/images/dark.png)

</details>

## 快速开始

需要 [Docker](https://docs.docker.com/get-docker/)。克隆仓库后，在项目目录里：

```bash
docker compose up -d
docker compose logs canon     # 管理员密码在这里，只显示一次
```

打开 **http://localhost:8080** 登录。第一次启动会放进一份示例知识库，照着改就行，不需要另外准备数据库。

<details>
<summary><b>不用 Docker</b></summary>

需要 [uv](https://docs.astral.sh/uv/)、Node 20 以上和 git。

```bash
uv sync
cd frontend && npm ci && npm run build && cd ..
uv run canon serve            # http://localhost:8000，管理员密码打印在终端里
```

</details>

<details>
<summary><b>用在已有的 Markdown 目录上</b></summary>

```bash
uv run canon --kb-root /path/to/your/docs serve
```

任意目录结构都行，不会改动里面的文件，内容变了自动重新索引。想在站内编辑，或者用 Docker 挂载、用 git 推上来，见[部署文档](docs/deployment.md#带着已有的知识库部署)。

</details>

## 接入 AI 工具

点网页右下角的插头按钮，把复制到的内容发给你的 AI 工具，它会自己装好并自检。也可以手动加：

```bash
claude mcp add --transport http canon http://localhost:8080/mcp/ \
  --header "Authorization: Bearer <在「MCP token」页新建>"
```

然后直接问：

> 查一下知识库，下单接口在什么情况下返回 409？

> 我刚改了退款逻辑，把知识库里对应的文档更新一下。

AI 能看什么、能改什么，由这枚 token 背后的人决定。它写入时要带上读到的版本号，别人先改过就会被拒绝，不会覆盖。二十个工具的说明见 [MCP 文档](docs/mcp.md)。

## 定义你的规范

不写也能用。想要规矩时，在知识库根目录放一个 `canon.toml`，声明目录怎么分、哪些字段必填、规则多严：

```toml
version = 1
name = "团队知识库"
required = ["updated"]            # 新文档必填
protected = ["secrets"]           # 谁都不能从站内或 AI 写

[[section]]
path = "guides"
label = "指南"

[[section]]
path = "apis"
label = "接口契约"
kind = "api"                      # 自动抽出接口清单，AI 能直接查
by_service = true                 # apis/<服务>/…

[rules]
links_resolve = "error"           # 不许新增断链
clean_filename = "off"            # 不管文件名带不带日期
```

规范和文档一起进 git。网页上改、AI 写、`git push` 进来，查的是同一套。完整说明见[知识库规范](docs/conventions.md)。

## 还能做什么

| | |
|---|---|
| **站内问答** | 接 OpenAI 兼容接口或 Anthropic。只依据你看得到的文档回答，每条给出处，编造的出处会被标出来 |
| **编辑与审核** | 有写权限的在网页上直接改；没有的提贡献，由有权限的人审 |
| **目录级权限** | 按角色决定能看、能写哪些目录 |
| **库健康** | 列出断链、过时、没人引用的文档，还有大家搜了却搜不到的词 |
| **技能区** | 团队共用的 agent 技能：上传、审核、安装、更新 |
| **Lark / 飞书** | 可选：账号登录、群通知、机器人问答 |

## 工作方式

```mermaid
flowchart LR
    P([人]) -->|网页| C
    A([AI 工具]) -->|MCP| C
    B([Lark / 飞书]) -->|机器人| C
    G([本地编辑]) -->|git push| C
    subgraph C [Canon]
        direction TB
        R[权限] --> W[写入规则] --> S[(索引)]
    end
    C <-->|每次改动一个 commit| K[(Markdown + git)]
```

Markdown 是唯一的事实来源，索引随时可以重建。后端是 FastAPI 和 SQLite，前端是 Vue 3，跑起来只有一个进程。

## 文档

| | |
|---|---|
| [使用指南](docs/guide.md) | 阅读、检索、编辑与审核、权限、技能区、命令行 |
| [知识库规范](docs/conventions.md) | `canon.toml`、frontmatter、链接、写入规则、同义词表 |
| [接入 AI 工具](docs/mcp.md) | 接入方式、token、全部工具、REST |
| [部署](docs/deployment.md) | Docker、Kubernetes、反向代理、git 同步、备份、排查 |
| [配置](docs/configuration.md) | 全部环境变量、主密钥 |
| [Lark / 飞书](docs/lark.md) | 登录、群通知、机器人问答 |

## 参与开发

```bash
uv sync
uv run canon serve                # 后端，端口 8000
cd frontend && npm run dev        # 前端，改动即时生效，/api 转到 8000

uv run pytest -n auto             # 后端测试
uv run ruff check src tests
cd frontend && npm test           # 前端测试
```

后端按职责分层，依赖只向下走：`core`（配置、数据库、规范）→ `parse`（解析 Markdown）→ `indexing`（建索引）→ `query`（读）→ `identity`（账号与权限）→ `writeback`（写）→ `agent`（工具、MCP、问答）→ `web`（接口）。

## 许可证

[MIT](LICENSE)。取自其它项目的部分见[第三方声明](THIRD_PARTY_NOTICES.md)。
