"""工具的**唯一定义处**。

五个消费者共用一套定义（``SURFACE_NAMES``）：MCP、站内问答（chat）、贡献预处理（triage）、
REST 镜像、Lark 机器人（bot）。各抄一份签名迟早分叉，所以收在这一处。**签名与 docstring 就是唯一的真相**，各消费者都从它派生：

- ``mcp_server.build_server()`` 拿这些函数去 ``add_tool``；
- ``chat.py`` 拿 ``specs("chat")`` 得到 JSON Schema，喂给模型；
- ``web/api/reading.py`` 的 ``/api/tools/{name}`` 拿 ``names("rest")`` 过滤清单，
  调用走同一个 ``tools.call``。

派生用的是 MCP 自己那套 ``Tool.from_function``——不是第二套 schema 生成器，
所以各消费者看到的参数定义按构造就是同一份。

函数体一律只做一件事：把参数原样交给注入进来的 ``run``。**它们是签名的载体，
不是执行路径**——真正的执行永远是 ``tools.call(conn, viewer, name, ...)``，
权限也就永远在下面那一层，本模块同样不写一行权限代码。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

MCP = "mcp"
CHAT = "chat"
#: 预处理 agent：只读工具 + 只开在这一面的 submit_triage
TRIAGE = "triage"
#: /api/tools/{name} 镜像。它接受会话 cookie，所以**写入与审核类工具一个都不许开在这里**
REST = "rest"
#: Lark 机器人：与 chat 同一组只读工具。写入与审核类一个都不开在这里——机器人没有写权限
BOT = "bot"
SURFACE_NAMES: tuple[str, ...] = (MCP, CHAT, TRIAGE, REST, BOT)
_READ = (MCP, CHAT, TRIAGE, REST, BOT)

#: 每个工具开在哪些面上。**这张表就是那几条约束本身**——站内 agent 拿不到
#: ``propose_edit``、REST 镜像拿不到写工具，不是哪个消费者里的一句 if，而是这里的枚举，
#: 由 ``test_surfaces`` 的穷举盯着。
#:
#: 不开给 chat 的理由：公共主树的写回保持「只有人能发起」。提案要过闸门再由人审，
#: 队列是稀缺资源；一个能连续发言的 agent 往里灌，审核人会先被淹没，然后开始不看就点通过。
SURFACES: dict[str, tuple[str, ...]] = {
    "search_kb": _READ,
    "get_doc": _READ,
    "get_service_facts": _READ,
    "find_api": _READ,
    "find_table": _READ,
    "list_related": _READ,
    "list_services": _READ,
    "get_index": _READ,
    "propose_edit": (MCP, REST),
    # 只回调用者自己的信息；rest 面上给脚本自检用
    "whoami": (MCP, REST),
    "docs_for_repo": (MCP, REST),
    # 写入类：只开在 MCP。REST 镜像接受会话 cookie，不许成为一条写路径
    "write_kb": (MCP,),
    # 预处理 agent 的终止工具：只开在 triage 面
    "submit_triage": (TRIAGE,),
    # 贡献与审核：只开在 MCP——REST 镜像接受会话 cookie，不许成为一条写路径
    "submit_contribution": (MCP,),
    "list_queue": (MCP,),
    "get_contribution": (MCP,),
    "review_contribution": (MCP,),
    "update_todo": (MCP,),
    "review_proposal": (MCP,),
    # 技能区：只开在 MCP——skill_package 会签下载票，REST 镜像不该成为一条路
    "list_skills": (MCP,),
    "skill_package": (MCP,),
}


@dataclass(frozen=True, slots=True)
class ToolContext:
    """一次工具调用的消费者上下文。**由服务端构造、按位置参数传进 ``tools.call``**，
    请求体里摊不进来（REST 镜像把请求体摊成 kwargs，同名键只会撞成 TypeError）。

    - ``surface``：从哪个面进来的；``tools.call`` 按它再把一次关；
    - ``site``：对外地址，拼文档链接用（``core.site.site_url``）；
    - ``agent``：署名用的 agent 标签（MCP：``<UA 产品名/版本> (token: <备注>)``）；
    - ``ip``：请求的来源地址，只进使用日志（``core.usage``）；
    - ``gap_user``：知识缺口去重用的键，``None`` = 用 ``viewer.user_id``。机器人查库用的是机器人
      自己的 Viewer（``bot:<名称>``），去重却要按「是谁在问」——所以另给一个键。只在内存里用。
    """

    surface: str
    site: str = ""
    agent: str | None = None
    ip: str = ""
    gap_user: str | None = None


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """一个工具在模型那边的样子。"""

    name: str
    description: str
    parameters: dict[str, Any]
    surfaces: tuple[str, ...]

    def as_openai(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    def as_anthropic(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.parameters,
        }


Runner = Callable[..., str]


def build_wrappers(run: Runner) -> dict[str, Callable[..., str]]:
    """十二个签名载体。``run`` 决定它们被调用时去哪执行。

    参数默认值、类型标注、docstring 都是**给模型看的**——schema 与工具描述都从
    这里派生，所以改这里等于同时改了 MCP 与站内 agent 两边。
    """

    def search_kb(
        query: str,
        service: str | None = None,
        zone: str | None = None,
        evidence: str | None = None,
        stale_before: str | None = None,
        limit: int = 20,
        outline: bool = False,
        exact: bool = False,
    ) -> str:
        """全文 + 结构化过滤检索。只回摘要与路径，每条带 bytes（整篇多大）。

        outline=True 额外给每条的目录，省掉一次探测——但一次检索回 20 条、
        通常只打开 1–2 篇，所以**只在定点查一篇、已经知道要往里钻时才开**。
        exact=True 只按字面检索：不认同义词表、不按整词短语。排查『是不是同义词带出来的』时用。
        """
        return run(
            "search_kb",
            query=query,
            service=service,
            zone=zone,
            evidence=evidence,
            stale_before=stale_before,
            limit=limit,
            outline=outline,
            exact=exact,
        )

    def get_doc(basename: str, section: str | None = None, raw: bool = False) -> str:
        """取一篇文档的整篇或指定小节。

        不带 section：小文档回整篇；大文档只回 outline（body_omitted=true），
        按里面的 heading 再取一次即可——这一步很便宜，不要为了省它去猜小节名。

        带 section：**回整章**，父级标题下面的子小节一并带回，不用逐个再取。
        返回里的 outline 是该节内部的下一级，section_path 是面包屑，
        siblings 是同级的前后两条。

        path 永远回。version（这篇当前的版本号，用 write_kb 改它时作 base_version）通常也回，
        但 raw=True 时如果取不到真实字节（没有工作副本、磁盘上的真实落点跟记录的不一致、
        读盘失败），version 与 bytes 都不回——没有"现在的字节"可言。raw=True 回文件原文
        （含 frontmatter、原样换行），不回 body；原文太大时不回原文，改它请用 write_kb 的
        replacements。raw 与 section 同时给时忽略 raw。

        bytes 的口径随 raw 变：raw=True 时是原文件的字节数，不给 raw 时是 body 的 UTF-8 字节数
        （取不到原文的那几种情况下，bytes 干脆不在返回里）。
        """
        return run("get_doc", basename=basename, section=section, raw=raw)

    def get_service_facts(service: str) -> str:
        """服务事实档案 + 该服务全部文档按 zone 分组。查某个服务先来这里。

        档案太长时不回正文，只回 outline（body_omitted=true），按里面的 heading 用 get_doc 取。
        """
        return run("get_service_facts", service=service)

    def find_api(
        service: str | None = None,
        method: str | None = None,
        path_pattern: str | None = None,
        controller: str | None = None,
        limit: int = 50,
    ) -> str:
        """按路由 / 方法 / 控制器直查接口契约。不要用全文搜找接口。"""
        return run(
            "find_api",
            service=service,
            method=method,
            path_pattern=path_pattern,
            controller=controller,
            limit=limit,
        )

    def find_table(
        table: str | None = None,
        db: str | None = None,
        service: str | None = None,
        limit: int = 50,
    ) -> str:
        """按表名 / 库名 / 服务直查库表结构。不要用全文搜找表。"""
        return run("find_table", table=table, db=db, service=service, limit=limit)

    def list_related(basename: str, depth: int = 1) -> str:
        """某篇文档的出链 / 反链 / 服务同侪。"""
        return run("list_related", basename=basename, depth=depth)

    def list_services() -> str:
        """全部服务及其文档 / 路由 / 表数量。不知道去哪时的导航兜底。"""
        return run("list_services")

    def get_index() -> str:
        """知识库全貌：zone 分布、服务数、索引 commit 与时间、引用规则。"""
        return run("get_index")

    def propose_edit(
        content: str,
        rationale: str,
        evidence: list[dict] | None = None,
        kind: str = "edit",
        basename: str | None = None,
        zone: str | None = None,
        directory: str | None = None,
        filename: str | None = None,
        rewrite_links: bool = False,
    ) -> str:
        """提删除 / 移动（改名）提案进待审队列。**不会直接写库**，由另一位写权限者或 admin 审。

        非 admin 只能提 kind="delete" / "move"，而且要能写源目录（移动还要能写目标目录）；改内容用
        write_kb（有写权限时）或 submit_contribution。content 对删除 / 移动没有用，给空串。
        移动：zone + directory（zone 目录下的子目录）+ filename 定新位置，filename 不给就是原名；
        rewrite_links=true 时落库在同一个 commit 里把指向它的链接一起改掉（这些反链都要是你能写的）。
        admin 的 edit / create 照旧要过闸门，evidence 是 [{"kind": "source|commit|db", "value": "..."}]。
        """
        return run(
            "propose_edit",
            content=content,
            rationale=rationale,
            evidence=evidence,
            kind=kind,
            basename=basename,
            zone=zone,
            directory=directory,
            filename=filename,
            rewrite_links=rewrite_links,
        )

    def whoami() -> str:
        """我是谁：这枚 token 能不能写（token.can_write）、能写哪些目录（write.rules）、
        写回开没开 / 就绪没有（writeback）、有几条待审 / 待修复（counts）。

        rule_docs 是库规则文档，第一次写库之前按它们读一遍相关的规矩；site 拼文档链接用
        （<site>/doc/<basename>）。会话开头先调一次。
        """
        return run("whoami")

    def docs_for_repo(repo: str, limit: int = 200) -> str:
        """按代码仓库找文档：repo 可以是仓库名（acme.crm）或 git 地址。

        只回你看得见的；每篇带代码基线（code_commit / branch / baseline_date）与 version。
        开发或测试做完、要核对知识库和代码对不对得上时，先用它拿到相关文档。
        """
        return run("docs_for_repo", repo=repo, limit=limit)

    def write_kb(
        message: str,
        changes: list[dict],
        sources: list[dict] | None = None,
        todo_id: int | None = None,
    ) -> str:
        """直接改知识库（修改 / 新建）：一次调用 = 一个变更集 = 一个 commit，全部通过才落库。

        要 token 可写、目标目录可写（先 whoami 看）。删除和移动不走这里，用 propose_edit。
        changes 1–20 项：
        - 修改：{"op": "edit", "basename": "…", "base_version": "<get_doc 返回的 version>",
          "replacements": [{"old": "原文里恰好出现一次的片段", "new": "改成什么"}]}——推荐，按顺序依次
          替换（后一条匹配前几条换完的文本），至多 50 条；或者给 "content"：整篇新内容（含 frontmatter）。
        - 新建：{"op": "create", "directory": "库根下的完整目录", "filename": "名字（.md 可省）",
          "content": "整篇，含 frontmatter"}。
        message 第一行进 commit 主题，其余进正文；sources 写依据：
        [{"kind": "source|commit|db|note", "value": "…"}]。
        修的是一条待修复（list_queue(view="todo") 里的）就带 todo_id：没认领会自动认领，落库后它变成
        「已修复」；修复可以落在别的文档上。
        版本对不上就整组拒绝：重新 get_doc 再改，不要硬覆盖。返回里带每篇的新 version 与链接，
        接着改同一篇不必重读。
        """
        return run("write_kb", message=message, changes=changes, sources=sources, todo_id=todo_id)

    def submit_triage(
        route: str,
        summary: str,
        reasoning: str = "",
        confidence: str = "medium",
        located: dict | None = None,
        duplicate_of: int | None = None,
        draft: dict | None = None,
        suggested_location: dict | None = None,
    ) -> str:
        """交出预处理结论并结束（只给服务端的预处理 agent 用）。

        route：text 纯文字、可以直接起草 / verify 需要核实 / reject_suggested 建议驳回 / duplicate 重复。
        summary：一句话复述问题。located：{"basename", "section", "excerpt"}，excerpt 必须是文档里逐字
        出现的片段。reasoning：分诊理由，库内证据用 [[basename#小节]] 标出。duplicate_of：route=duplicate
        时重复的那条贡献编号。draft：只在 route=text 时给，{"replacements": [{"old": "当前全文里恰好出现
        一次的片段", "new": "改成什么"}]}，不许碰 frontmatter。suggested_location：「缺了什么」时建议的
        {"directory", "filename"}。confidence：low / medium / high。
        """
        return run(
            "submit_triage",
            route=route,
            summary=summary,
            reasoning=reasoning,
            confidence=confidence,
            located=located,
            duplicate_of=duplicate_of,
            draft=draft,
            suggested_location=suggested_location,
        )

    def submit_contribution(
        type: str,
        description: str,
        basename: str | None = None,
        directory: str | None = None,
        quote: str | None = None,
        suggestion: str | None = None,
        evidence: list[dict] | None = None,
    ) -> str:
        """提一条贡献：说清知识库里哪里不对、过时了、缺了什么。**不写库**，由能写这个目录的人审；
        只读 token 也能用。

        type：error 内容有误 / outdated 已过时 / missing 缺了什么 / other 其他。basename 是哪一篇（只有
        missing 可以不给、改给 directory 说挂在哪个目录）。quote 是原文里的一段（≤2000 字），description
        必填（≤4000 字），suggestion 是建议的写法（≤8000 字），evidence 写依据
        [{"kind": "source|commit|db|note", "value": "…"}]。每人每天 50 条。返回里的 open_on_same_doc 是这篇
        别的未关闭贡献——别人已经提过同一件事就不必再提。
        """
        return run(
            "submit_contribution",
            type=type,
            description=description,
            basename=basename,
            directory=directory,
            quote=quote,
            suggestion=suggestion,
            evidence=evidence,
        )

    def list_queue(view: str = "review", limit: int = 50) -> str:
        """待办队列。view：review 我能审的待审贡献与删除 / 移动提案；todo 我能修的待修复；mine 我提的贡献
        与我发起的提案。每条有 kind（contribution / proposal）、id、type、target、dir、summary、status；
        贡献还有 triage（预处理的 status / route / confidence）与 claimed_by。"""
        return run("list_queue", view=view, limit=limit)

    def get_contribution(id: int) -> str:
        """一条贡献的全部：原文（引文、说明、建议、依据）、预处理结论与理由、草稿 diff 与闸门结论、
        draft_stale、时间线（events），以及 actions——你此刻能做的动作，只用里面列出的。"""
        return run("get_contribution", id=id)

    def review_contribution(id: int, action: str, note: str = "", claim: bool = False) -> str:
        """审一条贡献（要可写 token；调之前先取得用户明确同意）。

        action：adopt 按预处理草稿原样采纳并落库 / todo 转入待修复（note 写给修复人的话，claim=true
        同时由自己认领）/ reject 驳回（note 必填，提交人会看到）。不能审自己提交的。MCP 上没有
        「编辑后采纳」：要改草稿就 todo + claim=true，再用 write_kb(todo_id=…) 以替换的方式改。
        """
        return run("review_contribution", id=id, action=action, note=note, claim=claim)

    def update_todo(id: int, action: str, note: str = "") -> str:
        """待修复池（要可写 token）：claim 认领（7 天没修好会自动释放）/ release 释放 / close 判定无需
        修改（note 必填，写清核实了什么，例如「核实 acme.crm@3f9c21a 后库里是对的」）。
        修好了用 write_kb(..., todo_id=id)，不用这里。"""
        return run("update_todo", id=id, action=action, note=note)

    def review_proposal(id: int, action: str, note: str = "") -> str:
        """审一份删除 / 移动提案（要可写 token；调之前先取得用户明确同意）。action：approve 通过并落库 /
        reject 拒绝（note 必填）。不能审自己发起的；移动要源与目标两个目录都能写。"""
        return run("review_proposal", id=id, action=action, note=note)

    def list_skills(installed: list[dict] | None = None, skip: list[dict] | None = None) -> str:
        """技能区：列出你看得见的技能、最新版本和该做的动作（install / update / rollback …）。
        installed：本机从技能区装的技能 [{"name", "version"}]（各 skills 目录下带 .canon-skill.json 的子目录）；
        skip：用户说「这次不更新」时报上他跳过的 [{"name", "version"}]。"""
        return run("list_skills", installed=installed, skip=skip)

    def skill_package(name: str, version: str | None = None) -> str:
        """拿一个技能的安装包：下载地址（带 24 小时下载票）、sha256、安装卡与完整安装步骤 steps。
        version 缺省 = 该装的版本（最新上架版，或撤回后的回退版本）。照 steps 做，先征得用户同意。"""
        return run("skill_package", name=name, version=version)

    wrappers = {
        "search_kb": search_kb,
        "get_doc": get_doc,
        "get_service_facts": get_service_facts,
        "find_api": find_api,
        "find_table": find_table,
        "list_related": list_related,
        "list_services": list_services,
        "get_index": get_index,
        "propose_edit": propose_edit,
        "whoami": whoami,
        "docs_for_repo": docs_for_repo,
        "write_kb": write_kb,
        "submit_triage": submit_triage,
        "submit_contribution": submit_contribution,
        "list_queue": list_queue,
        "get_contribution": get_contribution,
        "review_contribution": review_contribution,
        "update_todo": update_todo,
        "review_proposal": review_proposal,
        "list_skills": list_skills,
        "skill_package": skill_package,
    }
    missing = set(SURFACES) ^ set(wrappers)
    if missing:
        raise RuntimeError(f"SURFACES 与签名载体对不上：{sorted(missing)}")
    return wrappers


def _never_runs(name: str, /, **_: Any) -> str:  # pragma: no cover —— 只为派生 schema
    raise RuntimeError(f"{name}：这些包装函数只用来派生 schema，不该被直接调用")


def _derive() -> tuple[ToolSpec, ...]:
    """用 MCP 自己那套反射把签名变成 JSON Schema。

    刻意复用 ``Tool.from_function`` 而不是另写一个生成器：两个消费者看到的参数
    定义因此按构造就是同一份，不存在「MCP 那边改了 chat 这边没跟上」。
    """
    from mcp.server.mcpserver.tools.base import Tool

    out = []
    for name, fn in build_wrappers(_never_runs).items():
        tool = Tool.from_function(fn, name=name)
        out.append(
            ToolSpec(
                name=name,
                description=(tool.description or "").strip(),
                parameters=_normalize(tool.parameters),
                surfaces=SURFACES[name],
            )
        )
    return tuple(out)


def _normalize(schema: dict[str, Any]) -> dict[str, Any]:
    """pydantic 的产物 → 各家 function-calling 都收的朴素 JSON Schema。

    只做两件事：去掉纯展示用的 ``title``；把 ``anyOf: [X, null]``（可选参数的
    pydantic 写法）压平成 X。DeepSeek 一类的 OpenAI 兼容端点对 ``anyOf`` 的支持
    参差，压平之后 9 个工具的参数就只剩 string / integer / array 三种，谁都收。
    """
    schema = {k: v for k, v in schema.items() if k != "title"}
    props = schema.get("properties")
    if isinstance(props, dict):
        schema["properties"] = {k: _normalize_prop(v) for k, v in props.items()}
    schema.setdefault("type", "object")
    return schema


def _normalize_prop(prop: Any) -> Any:
    if not isinstance(prop, dict):
        return prop
    out = {k: v for k, v in prop.items() if k != "title"}
    branches = out.pop("anyOf", None)
    if branches:
        real = [b for b in branches if isinstance(b, dict) and b.get("type") != "null"]
        if len(real) == 1:
            out = {**{k: v for k, v in real[0].items() if k != "title"}, **out}
        else:
            out["anyOf"] = branches
    if out.get("default") is None:
        out.pop("default", None)
    return out


SPECS: tuple[ToolSpec, ...] = _derive()

BY_NAME: dict[str, ToolSpec] = {s.name: s for s in SPECS}


def specs(surface: str) -> tuple[ToolSpec, ...]:
    """某个面上开放的工具。这是**唯一**该被用来决定「agent 能调什么」的入口。"""
    return tuple(s for s in SPECS if surface in s.surfaces)


def names(surface: str) -> tuple[str, ...]:
    return tuple(s.name for s in specs(surface))
