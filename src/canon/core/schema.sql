-- Canon 索引库 schema。
-- 检索、关系图、MCP、站内 agent 共用这套表与同一套查询，可见性由一个 WHERE 收口。
-- doc.visibility 只会是 'public'。

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS doc (
    id            INTEGER PRIMARY KEY,
    path          TEXT    NOT NULL,               -- 相对知识库根，POSIX 风格
    basename      TEXT    NOT NULL,               -- 去扩展名文件名，裸链接解析键；重名时只有一篇用它，其余用去扩展名的路径
    title         TEXT    NOT NULL,
    zone          TEXT    NOT NULL,               -- 展示用的分区标签（关系图/分面/导出）
    -- 所在目录（根级文档记 '.'）。**权限判定只看这一列**，见 core/scopes.py。
    dir           TEXT    NOT NULL DEFAULT '.',
    service       TEXT,
    frontmatter   TEXT    NOT NULL DEFAULT '{}',  -- JSON 原样保留
    fm_present    INTEGER NOT NULL DEFAULT 0,
    fm_error      TEXT,                           -- YAML 解析失败时的原因
    evidence      TEXT,
    evidence_cat  TEXT,                           -- evidence 去掉「——」尾巴后的类别
    kind          TEXT    NOT NULL DEFAULT 'doc',  -- doc / api / table / service，见 core/layout.py
    verified      INTEGER NOT NULL DEFAULT 0,     -- evidence 算不算「已核实」（按规范判）
    baseline_date TEXT,                           -- YYYY-MM-DD
    updated       TEXT,                           -- YYYY-MM-DD
    undated       INTEGER NOT NULL DEFAULT 0,     -- 规范要求写 updated、却没写（算过期）
    repo          TEXT,
    branch        TEXT,
    visibility    TEXT    NOT NULL DEFAULT 'public',  -- 只会是 'public'
    -- 本行最后一次被索引时源库的 HEAD。全量重建时全表同值；增量时只有变动的
    -- 文档拿到新 sha，未变动的保留旧值——语义上就是「该文档最后一次变动所在的 commit」。
    commit_sha    TEXT,
    -- git 里的真实时间，与 frontmatter 的 updated 并存互不覆盖：
    -- 前者是**发生的事**，后者是**写下的话**，两者不一致本身就是可查的健康信号。
    -- 不在 git 里的文档（没提交的新文件、不是 git 仓库的副本）用文件 mtime 兜底，两列同值。
    created_at     TEXT,
    git_updated_at TEXT,
    -- sha256(原始字节) 的前 16 位十六进制，即 API 里的 version。按字节算：
    -- body 经过换行归一，拿它算会把 CRLF 文件算成另一个版本。
    content_sha    TEXT,
    body          TEXT    NOT NULL,
    UNIQUE (path, visibility)
);

CREATE INDEX IF NOT EXISTS idx_doc_basename ON doc (basename, visibility);
CREATE INDEX IF NOT EXISTS idx_doc_zone     ON doc (zone, visibility);
CREATE INDEX IF NOT EXISTS idx_doc_kind     ON doc (kind, basename);
CREATE INDEX IF NOT EXISTS idx_doc_dir      ON doc (dir, visibility);
CREATE INDEX IF NOT EXISTS idx_doc_service  ON doc (service);
CREATE INDEX IF NOT EXISTS idx_doc_updated  ON doc (updated);

-- 非 md 的库内文件（附件）。存在的意义有二：让 ![[附件]] 嵌入能解析（主
-- 要求内联渲染），以及避免把 22 张 png 的嵌入误报成断链污染库健康清单。
CREATE TABLE IF NOT EXISTS asset (
    id         INTEGER PRIMARY KEY,
    path       TEXT NOT NULL,
    basename   TEXT NOT NULL,   -- 含扩展名与不含扩展名都要能查到，见 links.build_asset_map
    visibility TEXT NOT NULL DEFAULT 'public',
    UNIQUE (path, visibility)
);

CREATE INDEX IF NOT EXISTS idx_asset_basename ON asset (basename, visibility);

CREATE TABLE IF NOT EXISTS link (
    id              INTEGER PRIMARY KEY,
    src_doc         INTEGER NOT NULL REFERENCES doc (id) ON DELETE CASCADE,
    target_raw      TEXT    NOT NULL,   -- [[...]] 内 | 之前、# 之前的原文；rel（普通链接）存库内路径
    target_section  TEXT,
    alias           TEXT,
    target_resolved INTEGER REFERENCES doc (id) ON DELETE SET NULL,
    target_asset    INTEGER REFERENCES asset (id) ON DELETE SET NULL,
    form            TEXT    NOT NULL CHECK (form IN ('bare', 'path', 'anchor', 'rel')),
    embed           INTEGER NOT NULL DEFAULT 0,
    line            INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_link_src    ON link (src_doc);
CREATE INDEX IF NOT EXISTS idx_link_asset  ON link (target_asset);
CREATE INDEX IF NOT EXISTS idx_link_target ON link (target_resolved);

CREATE TABLE IF NOT EXISTS service (
    name        TEXT PRIMARY KEY,
    profile_doc INTEGER REFERENCES doc (id) ON DELETE SET NULL,  -- 服务档案（kind = service）
    domain      TEXT,
    external    INTEGER NOT NULL DEFAULT 0   -- 有 service 值但无档案的越界项
);

-- 服务 → 文档，derivation 记录该边的确定性来源。禁止从正文抽实体。
CREATE TABLE IF NOT EXISTS service_edge (
    service    TEXT    NOT NULL REFERENCES service (name) ON DELETE CASCADE,
    doc        INTEGER NOT NULL REFERENCES doc (id) ON DELETE CASCADE,
    derivation TEXT    NOT NULL CHECK (
                   derivation IN ('frontmatter', 'directory', 'filename_prefix', 'profile_sources')
               ),
    PRIMARY KEY (service, doc, derivation)
);

CREATE INDEX IF NOT EXISTS idx_service_edge_doc ON service_edge (doc);

-- 存的是 jieba 分词后的文本；展示用摘要由 search.py 从 doc.body 现算。
CREATE VIRTUAL TABLE IF NOT EXISTS doc_fts USING fts5 (
    title,
    body,
    tokenize = 'unicode61 remove_diacritics 2'
);

-- 检索同义词表（派生表：索引器后处理遍整表重建）
CREATE TABLE IF NOT EXISTS synonym_term (
    id     INTEGER PRIMARY KEY,
    grp    INTEGER NOT NULL,   -- 组号，按文档顺序从 1 起
    tbl    INTEGER NOT NULL,   -- 第几张表
    line   INTEGER NOT NULL,   -- 表内第几行
    kind   TEXT    NOT NULL CHECK (kind IN ('eq', 'oneway')),
    term   TEXT    NOT NULL,   -- 原文
    tokens TEXT    NOT NULL    -- token 序列，空格连接，已转小写
);

-- 审计流水。写导出事件（导出审计不可关闭），
-- 扩到登录、文档访问、agent 提问、提案提交。
CREATE TABLE IF NOT EXISTS audit (
    id     INTEGER PRIMARY KEY,
    ts     TEXT NOT NULL,           -- ISO 8601 带时区
    actor  TEXT NOT NULL,           -- 用户名；命令行是 'cli'，机器人是 'bot:<名称>'
    action TEXT NOT NULL,           -- 'export' | 后续扩展
    detail TEXT NOT NULL DEFAULT '{}'  -- JSON
);

CREATE INDEX IF NOT EXISTS idx_audit_ts ON audit (ts);
-- 审计流水页按人、按动作筛，再按 id 倒序翻页：(列, id) 让「筛选 + 倒序 + LIMIT」不用回表排序。
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit (action, id);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit (actor, id);

-- ── 身份与可见性 ──────────────────────────────────────────────
-- 管理员建号，无自助注册、无邮箱验证、无找回密码。

CREATE TABLE IF NOT EXISTS user (
    username      TEXT PRIMARY KEY,
    display_name  TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,           -- argon2，绝不存明文
    status        TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
    created_by    TEXT,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_role (
    username TEXT NOT NULL REFERENCES user (username) ON DELETE CASCADE,
    role     TEXT NOT NULL,
    PRIMARY KEY (username, role)
);

-- 账号与 Lark 身份的绑定：一个账号至多绑一个 Lark、一个 Lark 至多绑一个账号，
-- 两头都靠主键 / UNIQUE 兜住并发。union_id 是 Lark 里人的稳定标识，不回给前端。
-- bound_how：login = 登录页绑定并登录，session = 已登录时从侧栏绑定，provision = 自助开通，move = 从自助开通的号挪到老账号。
CREATE TABLE IF NOT EXISTS user_lark (
    username   TEXT PRIMARY KEY REFERENCES user (username) ON DELETE CASCADE,
    union_id   TEXT NOT NULL UNIQUE,
    tenant_key TEXT NOT NULL DEFAULT '',
    lark_name  TEXT NOT NULL DEFAULT '',
    bound_how  TEXT NOT NULL CHECK (bound_how IN ('login', 'session', 'provision', 'move')),
    bound_at   TEXT NOT NULL
);

-- 角色本身也是数据。内置那几个只是种子，团队实际怎么分由管理员定。
--
-- **admin 是唯一带特权语义的角色**（Viewer.is_admin 只认这个名字），
-- 因此它必然存在、不可删除；新建的角色只能通过 role_scope 拿到可见范围，
-- 拿不到管理权——不给权限提升留口子。
CREATE TABLE IF NOT EXISTS role (
    name       TEXT PRIMARY KEY,
    label      TEXT NOT NULL DEFAULT '',
    builtin    INTEGER NOT NULL DEFAULT 0,
    created_by TEXT,
    created_at TEXT NOT NULL
);

-- 目录级可见范围：一行 = 一条规则，allow=1 放行 / 0 扣掉，
-- 判定时取该角色**匹配到的最长前缀**。prefix 是目录相对路径，或保留值
-- '*'（全库）/ '.'（仅根级，不递归）。
CREATE TABLE IF NOT EXISTS role_scope (
    role   TEXT    NOT NULL,
    prefix TEXT    NOT NULL,
    allow  INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (role, prefix)
);

CREATE TABLE IF NOT EXISTS session (
    token_hash TEXT PRIMARY KEY,           -- sha256(明文)，明文只在签发那一刻存在
    username   TEXT NOT NULL REFERENCES user (username) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    last_seen  TEXT
);

CREATE INDEX IF NOT EXISTS idx_session_user ON session (username);

-- MCP 的 per-user token：绑用户身份，继承其角色，
-- 同一 endpoint 对不同用户返回不同的世界。
CREATE TABLE IF NOT EXISTS api_token (
    token_hash TEXT PRIMARY KEY,
    username   TEXT NOT NULL REFERENCES user (username) ON DELETE CASCADE,
    name       TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    last_used  TEXT,
    revoked    INTEGER NOT NULL DEFAULT 0,
    -- 写开关：默认 0，只读
    can_write  INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_api_token_user ON api_token (username);

-- ── 结构化抽取 ────────────────────────────────────────────────
-- 只从**标题**抽，不从散文抽：路由取自 `## <METHOD> <path> — <Name>`，
-- 表名取自 `### `table_name``。正则不匹配就不抽，绝不猜。
-- 留着 heading 是为了让工具返回能给出「用 get_doc(basename, section=…) 取原文」
-- 的可执行指引。

CREATE TABLE IF NOT EXISTS api_route (
    id         INTEGER PRIMARY KEY,
    doc        INTEGER NOT NULL REFERENCES doc (id) ON DELETE CASCADE,
    method     TEXT NOT NULL,
    path       TEXT NOT NULL,     -- 文档里写的相对路径
    -- route_prefix + path。前缀能确定时才是完整路径；见 path_complete。
    full_path  TEXT NOT NULL,
    route_prefix  TEXT,           -- frontmatter 原值，可能是模板而非字面前缀
    -- 0 表示前缀无法确定（frontmatter 写的是 `(convention)`），full_path 只是
    -- 相对路径。宁可标出来，也不让 agent 把半截路径当成真路径。
    path_complete INTEGER NOT NULL DEFAULT 1,
    name       TEXT,              -- 控制器方法名
    service    TEXT,
    controller TEXT,
    area       TEXT,
    heading    TEXT NOT NULL,
    line       INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_route_doc     ON api_route (doc);
CREATE INDEX IF NOT EXISTS idx_route_service ON api_route (service);
CREATE INDEX IF NOT EXISTS idx_route_path    ON api_route (full_path);

CREATE TABLE IF NOT EXISTS db_table (
    id         INTEGER PRIMARY KEY,
    doc        INTEGER NOT NULL REFERENCES doc (id) ON DELETE CASCADE,
    table_name TEXT NOT NULL,
    db         TEXT,
    service    TEXT,
    heading    TEXT NOT NULL,
    line       INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dbtable_doc  ON db_table (doc);
CREATE INDEX IF NOT EXISTS idx_dbtable_name ON db_table (table_name);

-- ── 提案队列 ──────────────────────────────────────────────────
-- agent 与人产出同一种提案对象，进同一条队列。
-- content 存的是**提议的全文**，不是 diff——diff 由服务端按 base_commit 现算，
-- 客户端算错了没人发现。

CREATE TABLE IF NOT EXISTS proposal (
    id              INTEGER PRIMARY KEY,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    author          TEXT NOT NULL,
    author_kind     TEXT NOT NULL CHECK (author_kind IN ('human', 'agent')),
    agent_name      TEXT,
    -- edit/create 改内容；delete/move 只动路径，content 恒为空串。
    -- 四种共用一条队列、一个审核台、一条写回路径（writeback/publish.py）。
    kind            TEXT NOT NULL CHECK (kind IN ('edit', 'create', 'delete', 'move')),
    target_basename TEXT,
    target_zone     TEXT,
    -- 分区目录下的子目录，POSIX，可空。落点由 zones.path_in_zone 拼，出不了分区目录
    target_dir      TEXT,
    target_filename TEXT,
    content         TEXT NOT NULL,
    rationale       TEXT NOT NULL,
    evidence_refs   TEXT NOT NULL DEFAULT '[]',   -- JSON 数组，无依据不收
    base_commit     TEXT,                          -- 提案所基于的源库 commit
    status          TEXT NOT NULL DEFAULT 'pending' CHECK (
                        status IN ('pending', 'approved_pending_push', 'merged',
                                   'rejected', 'conflict')
                    ),
    gate_report     TEXT NOT NULL DEFAULT '[]',   -- 六道闸门的逐条结论
    review_note     TEXT,
    reviewed_by     TEXT,
    reviewed_at     TEXT,
    commit_sha      TEXT,
    base_version    TEXT,                          -- 提交时目标文档的版本
    contribution_id INTEGER,                       -- 从贡献转来的删除 / 移动提案
    rewrite_links   INTEGER NOT NULL DEFAULT 0,    -- 改名时一起改写反链
    -- 首次落库用的 Change-Type（"proposal" / "admin"）；NULL = 没记过，
    -- 按 "proposal" 当默认（老行、以及走普通审核通过的行，一律是它）。只有管理员直接落库
    -- （_apply_now）会显式写成 "admin"——重推要认得这件事，不然滑回 "proposal" 就丢了
    -- Edited-by 署名。
    change_type     TEXT
);

CREATE INDEX IF NOT EXISTS idx_proposal_status ON proposal (status);
CREATE INDEX IF NOT EXISTS idx_proposal_author ON proposal (author);

-- ── 看板派生表 ────────────────────────────────────────────────
-- 拆平的 frontmatter tags。留在 frontmatter JSON 里就只能全表扫 JSON，
-- 聚合与按标签检索都做不动；拆平之后能 JOIN doc，可见范围照常一个 WHERE 收口。
CREATE TABLE IF NOT EXISTS doc_tag (
    doc INTEGER NOT NULL REFERENCES doc (id) ON DELETE CASCADE,
    tag TEXT    NOT NULL,
    PRIMARY KEY (doc, tag)
);

CREATE INDEX IF NOT EXISTS idx_doc_tag_tag ON doc_tag (tag);

-- 目录级词频。词云的可见范围靠**数据结构**收口：按目录存，聚合时只取
-- 这个人看得见的目录——而不是靠查询时记得加 WHERE。
--
-- 带 zone 列是为了让 query.docs.scope_clause 能原样套上来（它要 dir/zone/
-- visibility 三列），全库的可见范围判定因此仍旧只有那一处。
-- docs = 该目录内出现过该词的文档数，用来在聚合时滤掉「哪篇都有」的通用词。
CREATE TABLE IF NOT EXISTS dir_term (
    dir        TEXT    NOT NULL,
    visibility TEXT    NOT NULL,
    zone       TEXT    NOT NULL,
    term       TEXT    NOT NULL,
    n          INTEGER NOT NULL,
    docs       INTEGER NOT NULL,
    PRIMARY KEY (dir, visibility, term)
);

CREATE INDEX IF NOT EXISTS idx_dir_term_term ON dir_term (term);

-- ── 写回 ────────────────────────────────
-- 下面三张都是持久表：和账号、角色规则一样，丢了没处找，schema 升级时绝不清。

-- 写权限规则。结构、规范化与判定全抄 role_scope（最长前缀、跨角色并集）；
-- 能写 = 看得见 ∩ 这里放行，交集在判定时取（identity/access.Viewer.can_write_dir）。
-- 预置规则见 identity/access.ROLE_WRITE_SCOPES，每个库只种一次，之后以后台改的为准。
CREATE TABLE IF NOT EXISTS role_write_scope (
    role   TEXT    NOT NULL,
    prefix TEXT    NOT NULL,
    allow  INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (role, prefix)
);

-- 贡献。
CREATE TABLE IF NOT EXISTS contribution (
    id               INTEGER PRIMARY KEY,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    author           TEXT NOT NULL,
    channel          TEXT NOT NULL CHECK (channel IN ('web', 'mcp')),
    agent_name       TEXT,
    type             TEXT NOT NULL CHECK (type IN ('error', 'outdated', 'missing', 'other')),
    target_basename  TEXT,
    target_dir       TEXT NOT NULL,
    quote            TEXT,
    quote_section    TEXT,
    quote_found      INTEGER,                      -- 引文是否在当前版本里找到
    description      TEXT NOT NULL,
    suggestion       TEXT,
    evidence_refs    TEXT NOT NULL DEFAULT '[]',
    base_version     TEXT,
    status           TEXT NOT NULL DEFAULT 'pending' CHECK (
                         status IN ('pending', 'landed', 'todo', 'fixed', 'rejected', 'withdrawn')
                     ),
    triage_status    TEXT NOT NULL DEFAULT 'none' CHECK (
                         triage_status IN ('none', 'queued', 'running', 'done', 'failed', 'skipped')
                     ),
    triage_result    TEXT,                          -- JSON，
    triage_attempts  INTEGER NOT NULL DEFAULT 0,
    reviewed_by      TEXT,
    reviewed_at      TEXT,
    review_note      TEXT,
    claimed_by       TEXT,
    claimed_at       TEXT,
    claim_expires_at TEXT,
    resolved_by      TEXT,                          -- 落库（采纳 / 修复）或判定无需修改的人
    resolved_at      TEXT,
    commit_sha       TEXT,
    author_seen      INTEGER NOT NULL DEFAULT 1,
    reopen_count     INTEGER NOT NULL DEFAULT 0,
    -- 机器人提交的缺陷报告带来源：哪个机器人、报告人的 open_id 与姓名
    bot_id           INTEGER,
    reporter_id      TEXT,
    reporter_name    TEXT
);
CREATE INDEX IF NOT EXISTS idx_contribution_status ON contribution (status, target_dir);
CREATE INDEX IF NOT EXISTS idx_contribution_author ON contribution (author);
CREATE INDEX IF NOT EXISTS idx_contribution_target ON contribution (target_basename, status);
CREATE INDEX IF NOT EXISTS idx_contribution_triage ON contribution (triage_status, created_at);

CREATE TABLE IF NOT EXISTS contribution_event (
    id              INTEGER PRIMARY KEY,
    contribution_id INTEGER NOT NULL REFERENCES contribution (id) ON DELETE CASCADE,
    ts              TEXT NOT NULL,
    actor           TEXT NOT NULL,                  -- 用户名，或 system / canon-triage
    action          TEXT NOT NULL,
    detail          TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_contribution_event ON contribution_event (contribution_id, id);

-- ── Lark 通知 ──────────────────────────────────────
-- 待发队列，持久表：重建索引、schema 升级时都不清。
-- 通知是事件流水的读者：notify.collect 按游标读 contribution_event / audit，复核后写这里；
-- 投递按 (status, next_try_at) 取到点的 pending。payload 只放渲染卡片要的**标识**，
-- 不放文档名、引文、说明、建议、审核备注。
CREATE TABLE IF NOT EXISTS notification (
    id           INTEGER PRIMARY KEY,
    created_at   TEXT NOT NULL,
    -- 只有一个通道：通知机器人所在的群
    channel      TEXT NOT NULL CHECK (channel IN ('group')),
    recipient    TEXT NOT NULL DEFAULT '',          -- 群消息没有收件人，恒为空串
    kind         TEXT NOT NULL,
    subject_kind TEXT NOT NULL,                     -- contribution / proposal / system / digest
    subject_id   INTEGER NOT NULL DEFAULT 0,
    payload      TEXT NOT NULL DEFAULT '{}',        -- JSON
    dedup_key    TEXT NOT NULL UNIQUE,              -- 同一件事同一个收件人只有一行
    status       TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'sent', 'failed', 'skipped')),
    attempts     INTEGER NOT NULL DEFAULT 0,
    next_try_at  TEXT,
    sent_at      TEXT,
    error        TEXT                               -- skipped 时是原因；失败过的行是最近一次失败原因
);
CREATE INDEX IF NOT EXISTS idx_notification_due ON notification (status, next_try_at);
-- ── 使用统计 ──────────────────────────────────────
-- 只存按天的聚合，不存流水、不存搜索词、不存 IP。持久表：全量重建索引、schema 升级都不清。
-- 写入只发生在 core/usage_stats.py 的 flush（后台线程每 10 秒一次），请求路径上不碰。
-- day 是北京时间的日期 YYYY-MM-DD；user 不明记 '?'；what 与 core/usage.py 日志里的写法一致。
CREATE TABLE IF NOT EXISTS usage_daily (
    day     TEXT NOT NULL,
    user    TEXT NOT NULL,
    channel TEXT NOT NULL,
    what    TEXT NOT NULL,
    status  TEXT NOT NULL,
    n       INTEGER NOT NULL DEFAULT 0,    -- 次数
    ms_sum  INTEGER NOT NULL DEFAULT 0,    -- 耗时合计（毫秒），除以 n 是平均耗时
    PRIMARY KEY (day, user, channel, what, status)
) WITHOUT ROWID;

-- 热门文档：没有 user 列——回答的是「哪篇被读得多」，不是「谁读了哪篇」。
CREATE TABLE IF NOT EXISTS usage_doc_daily (
    day      TEXT NOT NULL,
    basename TEXT NOT NULL,
    channel  TEXT NOT NULL,
    n        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, basename, channel)
) WITHOUT ROWID;

-- ── 知识缺口：搜不到的词 ────────────
-- 回答「库里缺什么」，不回答「谁在找」：**没有任何能还原出搜索人的列**（tests/test_gap_log.py 拿表结构钉着）。
-- 持久表：全量重建索引、schema 升级都不清。写入只发生在 core/gap_log.py 的 flush（走使用统计的落盘线程），
-- 请求路径上不碰。kind = query 记整条零命中的查询；term 记「丢掉它才搜到」的单个词。
-- text 是规范化后的（空白折成一个、小写、截 80 字）。days 是出现过的天数（北京时间的日期，同一天只加一次）。
-- channels 逗号分隔、固定顺序「网页,mcp,问答」。first_at / last_at 是带 +08:00 的 ISO 时间。
CREATE TABLE IF NOT EXISTS kb_gap (
    id              INTEGER PRIMARY KEY,
    kind            TEXT NOT NULL CHECK (kind IN ('query', 'term')),
    text            TEXT NOT NULL,
    n               INTEGER NOT NULL DEFAULT 0,
    days            INTEGER NOT NULL DEFAULT 0,
    channels        TEXT NOT NULL DEFAULT '',
    first_at        TEXT NOT NULL,
    last_at         TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'dismissed', 'tracked')),
    contribution_id INTEGER,                        -- 转成贡献后指向它
    note            TEXT,                           -- 忽略时的备注
    handled_by      TEXT,                           -- 处理人（管理员），不是搜索的人
    handled_at      TEXT,
    UNIQUE (kind, text)
);
CREATE INDEX IF NOT EXISTS idx_kb_gap_status ON kb_gap (status, days, n);

-- ── 技能区 ────────────────────────────
-- 四张都是持久表：全量重建索引、schema 升级都不清。安装包与草稿的文件在磁盘上（Settings.skills_root）。
-- 技能：名字全站唯一；roles 是 JSON 数组，[] = 所有登录用户可见。
CREATE TABLE IF NOT EXISTS skill (
    name        TEXT PRIMARY KEY,
    owner       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    roles       TEXT NOT NULL DEFAULT '[]',
    status      TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    created_at  TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- 版本：草稿在提交前 version 为 NULL（版本号只是 card 里的表单值），提交时才写进这一列。
CREATE TABLE IF NOT EXISTS skill_version (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,  -- AUTOINCREMENT：释放名字级联删掉最大 id 的行后也不复用，审计里的 version_id 才不会指到别人的新草稿
    skill          TEXT NOT NULL REFERENCES skill (name) ON DELETE CASCADE,
    version        TEXT,
    status         TEXT NOT NULL CHECK (status IN ('draft', 'pending', 'listed', 'rejected', 'withdrawn', 'yanked', 'expired')),
    uploaded_by    TEXT NOT NULL,
    uploaded_at    TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    card           TEXT NOT NULL DEFAULT '{}',   -- JSON：合并后的安装卡（含 changes）
    files          TEXT NOT NULL DEFAULT '[]',   -- JSON：保留的文件 [{path, size, sha256}]
    stripped       TEXT NOT NULL DEFAULT '[]',   -- JSON：剥掉的文件 [{path, reason}]
    findings       TEXT NOT NULL DEFAULT '[]',   -- JSON：扫描命中 [{path, line, rule, masked}]
    findings_ack   INTEGER NOT NULL DEFAULT 0,   -- 上传者已确认「都不是真实凭据」
    package_sha256 TEXT,                         -- 定稿后才有
    package_size   INTEGER,
    skill_md       TEXT NOT NULL DEFAULT '',     -- SKILL.md 正文（详情页渲染用）
    reviewed_by    TEXT,
    reviewed_at    TEXT,
    review_note    TEXT,
    yanked_by      TEXT,
    yanked_at      TEXT,
    yank_note      TEXT,
    listed_at      TEXT,
    UNIQUE (skill, version)
);
CREATE INDEX IF NOT EXISTS idx_skill_version_status ON skill_version (status);

-- 安装记录：谁装了哪个技能的哪个版本（下载或 agent 回报）；skipped_version 是「这一版先不更新」。
CREATE TABLE IF NOT EXISTS skill_install (
    username        TEXT NOT NULL,
    skill           TEXT NOT NULL REFERENCES skill (name) ON DELETE CASCADE,
    version         TEXT NOT NULL,
    at              TEXT NOT NULL,
    via             TEXT NOT NULL CHECK (via IN ('download', 'report')),
    skipped_version TEXT,
    PRIMARY KEY (username, skill)
);

-- 下载票：库里只存 sha256，明文只在签发时出现一次；每次签票顺手删过期行。
CREATE TABLE IF NOT EXISTS skill_ticket (
    token_hash TEXT PRIMARY KEY,
    username   TEXT NOT NULL,
    via        TEXT NOT NULL DEFAULT 'web' CHECK (via IN ('web', 'mcp')),
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);

-- 系统设置：一组一行。有这一行 = 这一组由后台说了算（哪怕全空）；
-- 没有 = 用环境变量。secrets 是这一组密钥字段整体加密后的密文（core/secretbox），没有密钥时为 NULL。持久表。
CREATE TABLE IF NOT EXISTS app_setting (
    group_key  TEXT PRIMARY KEY,
    data       TEXT NOT NULL DEFAULT '{}',
    secrets    TEXT,
    updated_at TEXT NOT NULL,
    updated_by TEXT NOT NULL
);

-- Lark / 飞书机器人：四张表，都是持久表。
-- 机器人。一行 = 一个 Lark / 飞书自建应用。
CREATE TABLE IF NOT EXISTS bot (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,  -- AUTOINCREMENT：删掉最大 id 后不复用，贡献里的 bot_id 才不会指到新机器人
    name          TEXT NOT NULL UNIQUE,          -- 后台显示名；署名是 bot:<name>
    platform      TEXT NOT NULL CHECK (platform IN ('lark', 'feishu')),
    app_id        TEXT NOT NULL UNIQUE,
    secret_enc    TEXT NOT NULL,                 -- 加密后的 App Secret
    roles         TEXT NOT NULL DEFAULT '[]',    -- JSON 数组：角色名
    enabled       INTEGER NOT NULL DEFAULT 1,
    group_enabled INTEGER NOT NULL DEFAULT 0,    -- 允许在群里 @ 使用
    link_sources  INTEGER NOT NULL DEFAULT 1,    -- 回答的出处带知识库链接
    open_id       TEXT,                          -- 机器人自己的 open_id（连上后取一次；群里判断是不是 @ 了自己）
    created_by    TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    updated_by    TEXT,
    updated_at    TEXT,
    -- 逐个机器人的设置
    keep_context  INTEGER NOT NULL DEFAULT 0,    -- 上下文存库（加密落 bot_session）
    idle_minutes  INTEGER NOT NULL DEFAULT 30,   -- 闲置多久算新会话，5–10080
    help_text     TEXT NOT NULL DEFAULT '',      -- 帮助文案正文；空 = 用默认
    extra_prompt  TEXT NOT NULL DEFAULT '',      -- 补充提示词；空 = 没有
    context_epoch INTEGER NOT NULL DEFAULT 0     -- 上下文代：停用、改角色、取消存库时加一，对不上的 bot_session 行不认
);

-- 群名单：有人在没开通的群里 @ 过就记一行 pending，管理员点「开通」变 allowed。
CREATE TABLE IF NOT EXISTS bot_chat (
    bot_id     INTEGER NOT NULL REFERENCES bot (id) ON DELETE CASCADE,
    chat_id    TEXT NOT NULL,
    name       TEXT NOT NULL DEFAULT '',         -- 群名，取得到才有
    status     TEXT NOT NULL CHECK (status IN ('pending', 'allowed')),
    asked_by   TEXT NOT NULL DEFAULT '',         -- 第一个 @ 它的人（姓名或 open_id），帮管理员认群
    first_at   TEXT NOT NULL,
    last_at    TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    PRIMARY KEY (bot_id, chat_id)
);

-- 使用者：谁用过这个机器人。
CREATE TABLE IF NOT EXISTS bot_user (
    bot_id   INTEGER NOT NULL REFERENCES bot (id) ON DELETE CASCADE,
    open_id  TEXT NOT NULL,
    union_id TEXT NOT NULL DEFAULT '',
    name     TEXT NOT NULL DEFAULT '',           -- 取不到就是空，界面上显示 open_id 的尾巴
    name_at  TEXT,                               -- 上次取姓名的时间
    first_at TEXT NOT NULL,
    last_at  TEXT NOT NULL,
    PRIMARY KEY (bot_id, open_id)
);

-- 每天的用量：只有次数，没有内容。what = 提问 / 报告缺陷；status 同使用日志（成功 / 出错 / 被拒）。
CREATE TABLE IF NOT EXISTS bot_usage_daily (
    day     TEXT NOT NULL,                       -- 北京时间的日期
    bot_id  INTEGER NOT NULL REFERENCES bot (id) ON DELETE CASCADE,
    open_id TEXT NOT NULL,
    what    TEXT NOT NULL,
    status  TEXT NOT NULL,
    n       INTEGER NOT NULL DEFAULT 0,
    ms_sum  INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (day, bot_id, open_id, what, status)
) WITHOUT ROWID;

-- 勾了「上下文存库」的机器人的会话快照（加密）。持久表。
CREATE TABLE IF NOT EXISTS bot_session (
    bot_id  INTEGER NOT NULL REFERENCES bot (id) ON DELETE CASCADE,
    chat_id TEXT NOT NULL,                       -- 私聊是 ''
    open_id TEXT NOT NULL,
    epoch   INTEGER NOT NULL,                    -- 写这行时机器人的 context_epoch；对不上的不认
    payload TEXT NOT NULL,                       -- secretbox 密文：历史、摘要、备忘、「压过还没说」
    used_at REAL NOT NULL,                       -- 最后一次使用，Unix 秒
    version INTEGER NOT NULL,                    -- 每写一次加一；旧的不盖新的
    PRIMARY KEY (bot_id, chat_id, open_id)
);
