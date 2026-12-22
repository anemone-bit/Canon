"""Canon 知识库配套 web 应用。

目录按**职责**分层，依赖只向下走：

    core/       配置、SQLite、审计、zone 定义、provenance 契约。不依赖任何业务模块。
    parse/      把 markdown 变成结构：frontmatter、章节、wikilink、渲染、结构化抽取。
    indexing/   从 git 主树建索引：全量重建与增量。
    query/      读出口。**每个公开函数都带可见范围参数**——tests/test_permission_matrix.py
                有一条元测试专门盯这件事，新加一个出口忘了加参数就会红。
    identity/   身份与可见性：账号、会话、token、角色 → zone 的硬墙。
    writeback/  唯一的写路径：提案 → 六道闸门 → 人工审核 → commit 回主树。
    agent/      给 agent 的面：工具层与 MCP 服务端。
    web/        HTTP 面：应用装配、请求级依赖、SPA 壳子，api/ 下是各组端点。
    cli.py      命令行入口。

包内一律用**绝对导入**（``from canon.query.docs import ...``）。分层之后 ``..``
链既难读也容易在搬文件时失效；绝对路径一眼能看出跨了哪一层。
"""

__version__ = "0.1.0"
