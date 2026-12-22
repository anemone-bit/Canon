# 部署

## Docker Compose

```bash
docker compose up -d
docker compose logs canon        # 管理员密码在这里，只打印一次
```

打开 `http://localhost:8080`。所有数据都在 `canon-data` 这个卷里（容器内的 `/data`）：

| 路径 | 内容 |
|---|---|
| `/data/kb` | 知识库，一个普通的 git 工作副本 |
| `/data/kb.git` | 知识库的远端仓库，你可以 clone 和 push |
| `/data/var/index.db` | 索引、账号、角色、贡献、审计 |
| `/data/var/secret.key` | 主密钥，后台保存的密钥靠它加密 |
| `/data/var/backup/` | 每天一份 `index.db`，留 14 份 |
| `/data/var/skills/` | 技能包 |

要改配置，把 [.env.example](../.env.example) 复制成 `.env` 再填，然后 `docker compose up -d`。

常用命令：

```bash
docker compose exec canon canon user add alice --role editor   # 加账号，密码打印一次
docker compose exec canon canon user passwd admin              # 忘了密码
docker compose exec canon canon index                          # 重建索引
docker compose up -d --build                                   # 更新代码之后重新构建
```

## 不用 Docker

需要 [uv](https://docs.astral.sh/uv/)、Node 20 以上和 git。

```bash
uv sync --no-dev --extra llm              # 不要站内问答就去掉 --extra llm
cd frontend && npm ci && npm run build && cd ..
uv run --no-dev canon serve --host 0.0.0.0 --port 8000
```

数据默认放在当前目录的 `var/` 下。

## 带着已有的知识库部署

**只想读和搜**：把 `CANON_KB_ROOT` 指到你的 Markdown 目录，启动。Canon 不改里面的任何文件，内容变了会自动重新索引。

用 Docker 时把目录只读挂进去：

```yaml
    environment:
      CANON_KB_ROOT: /docs
    volumes:
      - canon-data:/data
      - /path/to/your/docs:/docs:ro
```

**还想在站内编辑**，两种做法：

1. 服务和文件在同一台机器：对这个目录跑一次 `canon init`。它会建好 git 仓库（已经是仓库的就沿用），配上远端，打开站内编辑。

   ```bash
   canon --kb-root /path/to/your/docs init
   ```

2. 知识库是别处的 git 仓库：首次启动前设 `CANON_STARTER=0`，服务起来后把它推上去。

   ```bash
   docker compose exec canon canon user token admin --write --name git    # 打印一枚可写 token
   git push http://admin@localhost:8080/git/canon.git HEAD:main           # 密码处粘贴这枚 token
   ```

   推完自动建索引。没设 `CANON_STARTER=0` 时，服务端已经有一份起步内容，两边历史对不上，推送会被拒绝。

   这种方式接进来的库，站内编辑默认关着，要用就设 `CANON_WRITEBACK_ENABLED=1`。

## 用 git 同步

配了 `CANON_BARE_REPO` 就有 `/git/canon.git`（Docker 镜像已配好）。你可以像用任何 git 远端一样，在本地写、批量改，再推上来：

```bash
git clone http://admin@localhost:8080/git/canon.git
```

- 用户名是站内的管理员账号，密码填 API token，不是登录密码。推送要可写的 token。
- 只收 `main`，不许强推和删分支。
- 推送时会对改动跑一遍[写入规则](conventions.md#写入规则)，有 error 就整次拒绝，原因显示在你的终端里。确实要放行就加 `git push -o override`，会记进审计。
- 站内的编辑也落在同一个仓库里，`git pull` 就能拿到。

## 反向代理

放在 nginx、Caddy、Traefik 后面时，对整站做到这几件事：

- 不缓冲响应：问答是流式输出。
- 读写超时放长，比如一小时。
- 不限请求体大小、不缓冲请求：git 推送需要。
- 转发 `Host`、`X-Forwarded-Proto`、`X-Forwarded-For`。

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_buffering off;
    proxy_request_buffering off;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
    client_max_body_size 0;
}
```

然后在 `.env` 里写上域名：

```bash
CANON_PUBLIC_URL=https://kb.example.com
CANON_ALLOWED_HOSTS=kb.example.com
```

想让审计记录真实 IP，再设 `FORWARDED_ALLOW_IPS` 为代理的地址。只有服务不能绕过代理直接访问时，才可以写 `*`。

## Kubernetes

`deploy/deploy.sh` 从当前提交构建镜像、推到你的镜像仓库，再把 `deploy/k8s/` 下的清单渲染好应用到集群。需要 `kubectl`、`docker` 和一个已有的 namespace。

```bash
cp deploy/deploy.env.example deploy/deploy.env     # 至少填 NAMESPACE、IMAGE、HOST
deploy/deploy.sh init
deploy/deploy.sh status                            # 管理员密码在日志里
```

| 做什么 | 命令 |
|---|---|
| 发布新版本 | `deploy/deploy.sh` |
| 只改了 `deploy.env` | `deploy/deploy.sh apply` |
| 只构建并推送镜像 | `deploy/deploy.sh build` |
| 发布前把关：ruff、后端测试、前端测试 | `deploy/deploy.sh check`（发布时默认不跑） |
| 看渲染出来的清单，不碰集群 | `deploy/deploy.sh render` |
| 看状态与日志 | `deploy/deploy.sh status` |
| 在容器里跑 `canon` 命令 | `deploy/deploy.sh canon user list` |
| 把最新的备份拉回来 | `deploy/deploy.sh backup` |

几点要知道：

- **只能有一个副本。** 数据在一块 RWO 的卷上，后台任务也只能跑一份，发布时有十几秒不可用。
- 只有已提交的代码会进镜像。
- 填了 `INGRESS_CLASS` 就会建 Ingress，并带上反向代理一节要求的那些设置；不填，就由你自己的网关转到 Service `canon:80`。
- 主密钥放在单独的 Secret `canon-key` 里，首次部署自动生成。**请另存一份**，它不在数据卷的备份里。
- 模型和 Lark 的密钥放在 Secret `canon-llm` 里，从 `deploy.env` 写入。
- 集群要走代理才能出网，在 `deploy/k8s/configmap.yaml` 里设 `HTTPS_PROXY` 和 `NO_PROXY`。

## 备份与恢复

要备份三样：知识库（一个 git 仓库，clone 一份就行）、`index.db`、主密钥。用到技能区的，再加上 `skills/`。

恢复时先停服务，把文件放回原处，再启动。索引可以随时用 `canon index` 从知识库重建，但账号、角色、审计只在 `index.db` 里。

## 排查

| 现象 | 怎么办 |
|---|---|
| 不知道管理员密码 | `canon user passwd admin` 重置 |
| 页面是一段「前端没构建」的说明 | 在 `frontend/` 里跑 `npm ci`、`npm run build` |
| 改了 `.env` 没生效 | 启动日志第一行写着读的是哪个文件；同名的环境变量优先。也可能这一组在「系统设置」里保存过，以那边为准 |
| AI 工具连不上 `/mcp/` | 用域名访问要把它加进 `CANON_ALLOWED_HOSTS`；地址末尾的斜杠不能少 |
| 没有「编辑」按钮 | 站内编辑没开（见[配置](configuration.md#站内编辑)），或你的角色对这个目录没有写权限 |
| 审核台提示写回不可用 | `canon writeback status` 会说明原因，`canon writeback repair` 查看怎么修 |
| `canon.toml` 改了没反应 | 看「库健康」页有没有报错；`canon index` 也会打印 |
| 问答提示没有配置模型 | API key 和模型名两个都要填；源码安装时还要 `uv sync --extra llm` |
