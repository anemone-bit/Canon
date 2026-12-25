# 配置

一项都不配也能跑。要改的写进项目根目录的 `.env`（从 [.env.example](../.env.example) 复制），或直接设环境变量。

- 真实环境变量优先于 `.env`。
- `.env` 从当前目录往上找，到仓库根为止。`CANON_ENV_FILE` 可以直接指定一个文件。
- 值里有 `$`、空格或 `#`，用**单引号**裹起来，如 `CANON_ADMIN_PASSWORD='pa$word #1'`。用 Docker 时 `.env` 由 Compose 解析：不加单引号，`$word` 会被当成变量换成空，空格加 `#` 后面的会被剥掉，写在双引号里也照样展开 `$`。
- 不用 Docker 时，`.env` 里只有 `CANON_` 开头的起作用。`FORWARDED_ALLOW_IPS`、`HTTPS_PROXY`、`NO_PROXY` 要设成真正的环境变量。

## 知识库与数据

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_KB_ROOT` | `var/kb` | 知识库目录。空目录会放进一份起步内容；已有内容的目录原样索引，一个字节都不动 |
| `CANON_DB_PATH` | `var/index.db` | 索引、账号、审计都在这个 SQLite 文件里 |
| `CANON_STARTER` | `1` | 知识库是空的时，要不要放起步内容。打算把已有的库推上来就设 `0` |
| `CANON_BARE_REPO` | 不开 | 知识库的 bare 仓库。配了就能用 git 经 `/git/canon.git` 拉取和推送。Docker 镜像已配好 |
| `CANON_BACKUP_DIR` | 不备份 | `index.db` 每日备份的目录，留 14 份。Docker 镜像已配好 |
| `CANON_MAINT_ROOT` | `<知识库目录>-edit` | `canon maint` 用的维护副本 |

## 账号与访问

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_ADMIN_USER` | `admin` | 首次启动时建的管理员 |
| `CANON_ADMIN_PASSWORD` | 随机 | 首次启动时的管理员密码。不写就随机生成，只在启动日志里打印一次 |
| `CANON_PUBLIC_URL` | 按请求推断 | 站点对外地址，如 `https://kb.example.com`。Lark 通知和 Lark 登录需要它 |
| `CANON_ALLOWED_HOSTS` | `localhost,127.0.0.1` | MCP 接受的 Host 头，逗号分隔，`*` 不校验。用域名访问时要加上 |
| `CANON_SECRET_KEY` | 自动生成 | 主密钥，见[下文](#主密钥) |

## 站内编辑

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_WRITEBACK_ENABLED` | 看情况 | 站内编辑、贡献、审核和 AI 写入的总开关。Canon 自己建的知识库默认开，接已有的目录默认关 |
| `CANON_GIT_EMAIL_DOMAIN` | `canon.local` | commit 作者邮箱：`<用户名>@<域名>` |
| `CANON_SYNC_INTERVAL` | `300` | 每隔多少秒从远端拉取一次，`0` 关闭 |
| `CANON_CLAIM_DAYS` | `7` | 「待修复」认领后多少天没处理就自动释放 |
| `CANON_TRIAGE_ENABLED` | `0` | 贡献提交后让模型先分诊、起草。要先配好模型 |

## 站内问答

不配就没有问答，检索、阅读、MCP 照常。

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_LLM_PROVIDER` | `openai` | `openai`（含一切 OpenAI 兼容接口：DeepSeek、Qwen、vLLM、Ollama……）或 `anthropic` |
| `CANON_LLM_BASE_URL` | 官方地址 | 模型接口地址 |
| `CANON_LLM_API_KEY` | | 密钥，只留在服务端。和 `CANON_LLM_MODEL` 都填了才算配好 |
| `CANON_LLM_MODEL` | | 模型名 |
| `CANON_LLM_MAX_STEPS` | `25` | 一次问答最多调用几次工具 |
| `CANON_LLM_CONTEXT_TOKENS` | `0` | 模型的上下文窗口。填了，长对话会自动压缩；`0` 不压缩 |
| `CANON_LLM_KEEP_RECENT_TOKENS` | `16000` | 压缩时原样保留多少近期对话 |

## MCP 与技能

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_MAX_BODY_BYTES` | `24576` | `get_doc` 一次最多返回多少字节，超过就只给目录 |
| `CANON_OUTLINE_BUDGET` | `16384` | 目录展开到每节不超过多少字节。不能大于上一项 |
| `CANON_SKILLS_ENABLED` | `1` | 技能区的开关 |
| `CANON_SKILLS_DIR` | `index.db` 旁的 `skills/` | 技能包放在哪 |
| `CANON_SKILLS_MAX_MB` | `20` | 单个技能解压后的大小上限 |
| `CANON_COMPANION_SKILL` | 不带 | 「一键接入」时顺带安装的技能名，要先在技能区上架 |

## Lark / 飞书

都是可选的，用法见 [Lark / 飞书集成](lark.md)。

| 变量 | 默认 | 说明 |
|---|---|---|
| `CANON_LARK_WEBHOOK` | | 通知机器人的 webhook，必须以 `https://` 开头 |
| `CANON_LARK_WEBHOOK_SECRET` | | 机器人开了「签名校验」才填 |
| `CANON_NOTIFY_DIGEST_AT` | `09:30` | 工作日摘要的发送时刻（北京时间），写成空就不发 |
| `CANON_LARK_BOTS_ENABLED` | `0` | 机器人问答的开关 |
| `CANON_LARK_BOT_STREAM` | `1` | 机器人的回答逐字出现 |
| `CANON_LARK_BOT_MAX_STEPS` | `16` | 机器人一次问答最多调用几次工具 |

## 在网页上改

管理员可以在「系统设置」里改模型、机器人问答、Lark 登录、通知机器人、摘要时刻和贡献预处理，保存后立即生效，不用重启。

某一组在网页上保存过之后，就以网页为准，环境变量里的同名项不再起作用。点「恢复为部署配置」（或 `canon settings reset <组>`）换回来。`canon settings show` 列出每组现在听谁的。

## 主密钥

网页上保存的模型密钥、Lark 密钥，用主密钥加密后存进数据库。

没设 `CANON_SECRET_KEY` 时，首次启动会自动生成一把，放在 `index.db` 旁边的 `secret.key`。**备份时要把它和 `index.db` 一起带走**：主密钥丢了，已保存的密钥就读不出来，得重新填。

想把它和数据分开放，用 `canon settings gen-key` 生成一把，设成环境变量。要在首次启动前设好，之后再换，已保存的密钥需要重新填一遍。
