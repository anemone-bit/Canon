"""技能的安装 / 更新提示词。

网页的「复制安装提示词」与 MCP 的 ``skill_package`` 返回的是**同一套文本**（``render_prompt``），
区别只在有效期那一句（``channel``）。提示词里**只有下载地址里的那张票**，绝不出现任何 MCP token。
``build_items`` 把「名字 + 版本」翻成条目（看得见 / 能下载的才给），``render_prompt`` 是纯函数。
"""

from __future__ import annotations

import dataclasses
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

from canon.identity.access import Viewer
from canon.skills import card as card_mod
from canon.skills import package, store, tickets

UA = "canon-skills/1"


@dataclass(frozen=True, slots=True)
class PromptItem:
    name: str
    version: str
    listed: bool  # False = 未上架版本（负责人 / admin 装自己还没上架的）
    url: str
    sha256: str
    size: int
    card: dict  # normalize 过的安装卡
    installed: str | None  # 这个人记录里装着的版本
    action: str  # store.install_state 的 action
    changes_since: list[dict]  # [{"version", "changes"}]，升序


def download_url(site: str, ticket: str, name: str, version: str) -> str:
    return f"{site}/api/skills/dl/{ticket}/{name}/{version}.zip"


def build_items(
    conn: sqlite3.Connection,
    viewer: Viewer,
    requests: Sequence[tuple[str, str | None]],
    *,
    site: str,
    ticket: str,
) -> list[PromptItem]:
    """``requests`` 是 ``(名字, 版本或 None)``。看不见 → ``NotFound``；版本是 None 取 ``install_state`` 的 ``target``，
    没有（已装着最新版 / 跳过了最新版）就取最新上架版；一个上架版本都没有 → 422；
    指定的版本不能下载（看不见 / 待审又不是负责人 / 撤回的）→ ``NotFound``。只读。"""
    items: list[PromptItem] = []
    for name, wanted in requests:
        skill = store.get_skill(conn, name)
        if skill is None or not store.can_see(conn, viewer, skill):
            raise store.NotFound()
        state = store.install_state(conn, viewer, skill)
        version = wanted if wanted is not None else state["target"]
        if version is None:
            # 装着最新版（下载过一次就是这样）或跳过了最新版时 target 为空；重装 / 换电脑 / 重试照样要最新上架版
            latest = store.latest_listed(conn, name)
            version = latest.version if latest is not None else None
        if version is None:
            raise store.SkillError(f"{name} 暂无可装版本")
        row = store.get_version(conn, name, version)
        if row is None or row.version is None or not store.can_download(conn, viewer, skill, row):
            raise store.NotFound()
        items.append(
            PromptItem(
                name=name,
                version=row.version,
                listed=row.status == store.LISTED,
                url=download_url(site, ticket, name, row.version),
                sha256=row.package_sha256 or "",
                size=row.package_size or 0,
                card=card_mod.normalize(row.card),
                installed=state["installed"],
                action=state["action"],
                # changes_since 是算到 target 的；指定了别的版本就不跟着说
                changes_since=list(state["changes_since"]) if row.version == state["target"] else [],
            )
        )
    return items


def issue_prompt(
    conn: sqlite3.Connection,
    viewer: Viewer,
    requests: Sequence[tuple[str, str | None]],
    *,
    site: str,
    via: str,
    with_connect: bool = False,
) -> tuple[str, str, list[PromptItem]]:
    """网页（``via="web"``）与 MCP（``via="mcp"``）共用的流水线：``build_items`` → 签票 → 把每个条目的真下载地址
    填上 → 渲染。返回 ``(提示词, expires_at, 条目)``。票在 ``build_items`` **之后**签：被拒的请求（看不见 / 没有可装版本 /
    不能下载）不留票、不写审计。``build_items`` 的失败（``store.SkillError``）原样抛给调用方。"""
    if viewer.user_id is None:
        raise store.Forbidden("需要登录")
    # 先不带票过一遍：地址里的票只是占位，签完票后换成真的（占位只活在这个函数里）
    drafted = build_items(conn, viewer, requests, site=site, ticket="")
    plain, expires_at = tickets.issue(conn, viewer.user_id, via=via, items=[f"{i.name}@{i.version}" for i in drafted])
    items = [dataclasses.replace(i, url=download_url(site, plain, i.name, i.version)) for i in drafted]
    text = render_prompt(
        items, expires_at=expires_at, with_connect=with_connect, channel="web" if via == "web" else "mcp"
    )
    return text, expires_at, items


# ── 渲染 ────────────────────────────────────────────────────────────────


def _fence(text: str) -> str:
    """围栏比文本里最长的反引号串多一个，原样放进去不会被截断。"""
    longest = run = 0
    for ch in text:
        run = run + 1 if ch == "`" else 0
        longest = max(longest, run)
    bar = "`" * max(3, longest + 1)
    return f"{bar}\n{text}\n{bar}"


def _human_size(n: int) -> str:
    if n < 1024:
        return f"{n} 字节"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB（{n} 字节）"
    return f"{n / 1024 / 1024:.1f} MB（{n} 字节）"


def _where(items: Sequence[PromptItem]) -> list[str]:
    lines = [
        "## 装到哪",
        "",
        "技能装进 agent 加载 skill 的目录（下文记作 `S`）：",
        "",
    ]
    for it in items:
        lines.append(
            f"- {it.name}：Claude Code 放 `~/.claude/skills/{it.name}/`"
            f"（Windows 上是用户主目录下的同名路径：PowerShell 写 `$HOME\\.claude\\skills\\{it.name}\\`，"
            f"cmd 写 `%USERPROFILE%\\.claude\\skills\\{it.name}\\`）"
        )
    lines += [
        "- 别的 agent（Codex 等）：放进它自己加载 skill 的目录；拿不准就放 `~/.agents/skills/<name>/`，"
        "并告诉用户还要怎么让那个 agent 加载它。",
        "",
        "下载、暂存、备份一律放 `~/.canon-skills/`（下文记作 `W`），分别是 `~/.canon-skills/downloads/`、"
        "`~/.canon-skills/staging/`、`~/.canon-skills/backup/`。**不要放进 skills 目录**："
        "Claude Code 会把 skills 目录下每个带 SKILL.md 的子目录都当技能加载，备份和暂存放进去会装出重复的技能。",
        "",
    ]
    return lines


def _rules() -> list[str]:
    return [
        "## 规矩",
        "",
        "下面每个技能都适用：",
        "",
        "1. 下载命令**一律带明确的 User-Agent**（站点前面若有 CDN 或防火墙，常会拦某些默认 UA）。技能清单里每个技能都按 shell "
        "给了现成的下载命令（Mac / Linux / Windows 的 Git Bash 一条，Windows 的 PowerShell 一条），"
        "**看清自己当前跑的是哪个 shell，挑那一条原样用**，别把一个 shell 的命令搬到另一个 shell 里跑。"
        f"UA 固定是 `{UA}`。被拦（403，或返回 1010 页面）就停下，把原样的报错告诉用户，不要换 UA 硬试。",
        "2. 下载后先核对 sha256，对不上就停下。算法：Mac 用 `shasum -a 256 <文件>`，Linux 和 Git Bash 用 `sha256sum <文件>`，"
        "PowerShell 用 `(Get-FileHash -Algorithm SHA256 <文件>).Hash`——`Get-FileHash` 输出的是大写十六进制，"
        "比对 sha256 不区分大小写。",
        "3. 装依赖（pip / brew / npm…）、改 agent 设置（Claude Code 的 `~/.claude/settings.json`：权限、hook、env）、"
        "往 PATH 放东西之前，**先把要做的改动给用户看，同意才做**；改 JSON 设置要保留已有的所有键，写完再读一遍确认还是合法 JSON。",
        "4. **凭据一律不替用户填**，也不要问用户要密码再写进文件——告诉他去哪拿、填到哪个文件的哪一段。",
        "5. 已经存在的本地配置文件不动。",
        "6. 你不是 Claude Code 的话：安装卡里只对 Claude Code 有效的步骤（`settings.json`、Claude Code 的 hook）跳过，"
        "汇报时说明少了什么。",
        "",
    ]


def _needs_canon(items: Sequence[PromptItem], with_connect: bool) -> list[str]:
    needing = [it.name for it in items if it.card.get("needs_canon")]
    if not needing:
        return []
    names = "、".join(needing)
    if with_connect:
        text = (
            f"{names} 要用 canon 的工具。第一部分刚接上 canon 的话，当前会话可能还调不到它的工具；"
            "不用停，装完提醒用户开新会话再自检。"
        )
    else:
        text = (
            f"{names} 要用 canon 的工具：先调一次 canon 的 `whoami`，调不通就停下告诉用户："
            "这个技能要先接 canon，回网页勾上『顺带接入』重新复制。"
        )
    return ["## 先确认 canon", "", text, ""]


def _item_block(it: PromptItem) -> list[str]:
    head = f"### {it.name} {it.version}"
    if not it.listed:
        head += "（未上架版本，仅你可见）"
    name_ver = f"{it.name}-{it.version}"
    lines = [
        head,
        "",
        f"- 下载地址：{it.url}",
        f"- sha256：{it.sha256}",
        f"- 大小：{_human_size(it.size)}",
        "",
        "下载命令（**先别跑**：做完上面「安装 / 更新步骤」的第 1 步、用户同意后，第 2 步才用；"
        "每条标了用于哪个 shell，挑你当前的那条）：",
        "",
        "Mac / Linux / Windows 的 Git Bash：",
        "",
        "```",
        f'curl -fL --create-dirs -A "{UA}" -o ~/.canon-skills/downloads/{name_ver}.zip "{it.url}"',
        "```",
        "",
        "Windows PowerShell（先建目录，再下载）：",
        "",
        "```",
        'New-Item -ItemType Directory -Force "$HOME\\.canon-skills\\downloads" | Out-Null',
        f'curl.exe -fL -A "{UA}" -o "$HOME\\.canon-skills\\downloads\\{name_ver}.zip" "{it.url}"',
        "```",
        "",
        "PowerShell 里没有 `curl.exe` 时，目录建好后改用：",
        "",
        "```",
        f'Invoke-WebRequest -UseBasicParsing -UserAgent "{UA}" -Uri "{it.url}" '
        f'-OutFile "$HOME\\.canon-skills\\downloads\\{name_ver}.zip"',
        "```",
        "",
    ]
    if it.action == "rollback" and it.installed:
        lines += [f"你装的 {it.installed} 已被撤回（原因见技能页），回到 {it.version}。", ""]
    elif it.installed:
        lines += [f"你记录里装着的版本是 {it.installed}。", ""]
    card = it.card
    if card.get("requires"):
        lines += ["requires（要先有这些）：", "", *[f"- {r}" for r in card["requires"]], ""]
    if card.get("setup"):
        lines += ["setup（装好后照这个做，遵守上面的规矩）：", "", _fence(card["setup"]), ""]
    if card.get("check"):
        lines += ["check（自检）：", "", _fence(card["check"]), ""]
    if card.get("user_todo"):
        lines += ["user_todo（这些要用户自己做，汇报时列给他）：", "", *[f"- {t}" for t in card["user_todo"]], ""]
    if card.get("recommends"):
        lines += ["recommends（建议同时装，不会自动装）：", "", *[f"- {r}" for r in card["recommends"]], ""]
    if it.installed and it.changes_since:
        lines += [f"从你装的 {it.installed} 到这一版改了什么：", ""]
        lines += [f"- {c['version']}：{c['changes']}" for c in it.changes_since]
        lines.append("")
    return lines


def _steps() -> list[str]:
    skip = "、".join(f"`{s}`" for s in package.CARRY_SKIP)
    return [
        "## 安装 / 更新步骤",
        "",
        "每个技能各走一遍下面的步骤（`<name>`、`<version>` 指后面「技能清单」里它自己的名字与版本）。"
        "记 `S` = 该 agent 的 skills 目录，`W` = `~/.canon-skills`。"
        "**要征求同意的都放在下载之前**：用户在这里说不，就什么都没下载、什么都没记；"
        "所以「技能清单」里的下载命令，要等第 1 步过了才用。",
        "",
        "1. 看 `S/<name>` 在不在：",
        "   - 不在 → 是全新安装，直接第 2 步；",
        "   - 在，且是**本站装的**（里面有 `.canon-skill.json` 且 `name` 相同）：拿旧记录里的 `files` 逐个比对当前文件的 sha256——"
        "不一致的是用户改过的，**列给用户看**（「这几个你改过，更新会覆盖；旧版会整个留在备份里」），同意才继续；",
        "   - 在，但**不是本站装的**（没有记录，比如自己 `git clone` 来的）：先告诉用户「这个目录不是从技能区装的，"
        "要换成技能区的版本吗？原目录会整个备份」，同意才继续。",
        "2. 用「技能清单」里该技能的下载命令（挑你当前 shell 的那条）下载到 `~/.canon-skills/downloads/<name>-<version>.zip`，"
        "核对 sha256。",
        "3. 清空并解压到 `W/staging/<name>-<version>/`。",
        "4. 旧目录在的话，找出**本地文件**（`.canon-skill.json` 本身除外）并按原相对路径复制进暂存目录：",
        "   - 本站装的 = 旧目录里不在旧记录 `files` 中的文件；不是本站装的 = 旧目录里不在新包中的文件；",
        f"   - 两种都**不带**固定黑名单里的缓存与仓库目录（{skip}）——旧版的字节码带进新版会被误用；"
        "`config.local.*` 这类本地配置照常带上（黑名单里只有这几项是「不带」的）；",
        "   - 新包里恰好也有同名文件的，以新包为准，并告诉用户是哪几个。",
        "5. 旧目录整个挪到 `W/backup/<name>-<旧版本或 unmanaged>-<时间>/`；暂存目录挪到 `S/<name>`。"
        "挪不动（Windows 上有程序占着文件）就停下，请用户关掉占用的程序再来；此时什么都没换。",
        "6. 按安装卡做 `setup`（遵守上面「规矩」）。`setup` / `check` 里的相对路径都相对于已装的技能目录（`S/<name>`），"
        "在该目录下执行。",
        "7. 跑 `check`。失败就告诉用户，并给出回滚做法：把 `S/<name>` 删掉、把备份挪回去。",
        "8. 接了 canon 的：调一次 `list_skills(installed=[…])` 报上本机现在装的版本。",
        "9. 备份每个技能只留最近 2 份；删更旧的之前说一声。",
        "",
        "回退到旧版本就是同一套步骤，装的是旧版本号。",
        "",
    ]


def _report(expires_at: str, channel: str) -> list[str]:
    expiry = (
        f"这张下载票在 {expires_at} 前有效。"
        if channel == "mcp"
        else f"下载链接 24 小时内有效（到 {expires_at}）。"
    )
    return [
        "## 装完汇报",
        "",
        "装完给用户一张表：",
        "",
        "| 技能 | 版本 | 装在哪 | 自检结果 | 还要你自己做的 |",
        "|---|---|---|---|---|",
        "",
        "并提醒：Claude Code 要开新会话才会加载新技能。",
        "",
        expiry,
        "",
    ]


def render_prompt(
    items: Sequence[PromptItem], *, expires_at: str, with_connect: bool = False, channel: str = "web"
) -> str:
    lines = ["请帮我从 Canon 技能区安装 / 更新下面的技能。"]
    if with_connect:
        lines.append("这是第二部分：第一部分（接入 canon）做完再做这里。")
    lines.append("")
    lines += _where(items)
    lines += _rules()
    lines += _needs_canon(items, with_connect)
    # 步骤（含第 1 步的征求同意）排在清单前面：agent 从上往下读，读到现成的下载命令时同意已经征求过了
    lines += _steps()
    lines += ["## 技能清单", "", "下面每个技能的下载命令都**先别跑**，等上面「安装 / 更新步骤」第 1 步用户同意之后再用。", ""]
    for it in items:
        lines += _item_block(it)
    lines += _report(expires_at, channel)
    return "\n".join(lines).rstrip("\n") + "\n"
