"""技能的安装 / 更新提示词：纯函数，手工造条目。"""

from __future__ import annotations

from canon.skills import package
from canon.skills.prompt import UA, PromptItem, download_url, render_prompt

SITE = "https://canon.example.com"
EXPIRES = "2026-12-10T10:00:00+08:00"


def item(**over) -> PromptItem:
    base = dict(
        name="my-tester",
        version="1.2.0",
        listed=True,
        url=download_url(SITE, "tick3t", "my-tester", "1.2.0"),
        sha256="ab" * 32,
        size=2048,
        card={
            "version": "1.2.0",
            "changes": "加了 redis 取证",
            "needs_canon": False,
            "requires": ["python >= 3.11", "uv"],
            "setup": "cp config.local.toml.example config.local.toml\npip install -r requirements.txt",
            "check": "python scripts/run.py --selfcheck",
            "user_todo": ["在 config.local.toml 里填 beta 的库密码", "申请 beta 跳板机权限"],
            "recommends": ["my-datafinder"],
        },
        installed=None,
        action="install",
        changes_since=[],
    )
    base.update(over)
    return PromptItem(**base)


def render(*items, **kw) -> str:
    return render_prompt(list(items) or [item()], expires_at=EXPIRES, **kw)


def test_download_url_shape():
    assert download_url("https://s", "T", "my-kb", "1.3.0") == "https://s/api/skills/dl/T/my-kb/1.3.0.zip"


def test_prompt_has_the_url_hash_and_three_ua_commands():
    it = item()
    text = render(it)
    url = it.url
    assert UA == "canon-skills/1"
    assert url in text and it.sha256 in text and "2048" in text
    # Mac / Linux / Git Bash：curl 自己建目录
    assert f'curl -fL --create-dirs -A "canon-skills/1" -o ~/.canon-skills/downloads/my-tester-1.2.0.zip "{url}"' in text
    # PowerShell：先建目录，再 curl.exe；没有 curl.exe 时 Invoke-WebRequest
    assert 'New-Item -ItemType Directory -Force "$HOME\\.canon-skills\\downloads" | Out-Null' in text
    assert (
        f'curl.exe -fL -A "canon-skills/1" -o "$HOME\\.canon-skills\\downloads\\my-tester-1.2.0.zip" "{url}"' in text
    )
    assert (
        f'Invoke-WebRequest -UseBasicParsing -UserAgent "canon-skills/1" -Uri "{url}" '
        f'-OutFile "$HOME\\.canon-skills\\downloads\\my-tester-1.2.0.zip"'
    ) in text
    assert text.index("Mac / Linux / Windows 的 Git Bash") < text.index("curl -fL --create-dirs")
    assert text.index("Windows PowerShell") < text.index("New-Item -ItemType Directory")
    # 命令不再用只有 cmd 才展开的 %USERPROFILE%（装到哪那一节里标了「cmd」的路径说明除外）
    assert "%USERPROFILE%" not in text[text.index("## 技能清单") :]
    for check in ("shasum -a 256", "sha256sum", "Get-FileHash -Algorithm SHA256"):
        assert check in text
    assert "大写十六进制" in text and "不区分大小写" in text
    assert "403" in text and "1010" in text  # 被拦就停下、原样报错
    assert text.startswith("请帮我从 Canon 技能区安装 / 更新下面的技能")


def test_prompt_has_both_platform_paths_and_the_staging_dir():
    text = render()
    assert "~/.claude/skills/my-tester/" in text
    assert "$HOME\\.claude\\skills\\my-tester\\" in text  # PowerShell
    assert "cmd" in text and "%USERPROFILE%\\.claude\\skills\\my-tester\\" in text  # cmd 单独标
    assert "~/.agents/skills/" in text
    for sub in ("~/.canon-skills/", "~/.canon-skills/downloads/", "~/.canon-skills/staging/", "~/.canon-skills/backup/"):
        assert sub in text
    assert "不要放进 skills 目录" in text and "每个带 SKILL.md 的子目录都当技能加载" in text
    for heading in ("## 装到哪", "## 规矩", "## 技能清单", "## 安装 / 更新步骤", "## 装完汇报"):
        assert heading in text


def test_consent_comes_before_every_download_command():
    """全文层面：征求同意那句要排在第一条下载命令之前（说不就什么都没下载、什么都没记）。"""
    text = render(item(), item(name="my-kb", version="1.3.0"))
    consent = text.index("同意才继续")
    for command in ("curl", "Invoke-WebRequest", "New-Item", "-OutFile"):
        assert consent < text.index(command), command
    # 栏目顺序：规矩与步骤在技能清单之前；清单那里再提醒一次先别跑
    order = [text.index(h) for h in ("## 装到哪", "## 规矩", "## 安装 / 更新步骤", "## 技能清单", "## 装完汇报")]
    assert order == sorted(order)
    assert "先别跑" in text[text.index("## 技能清单") :]
    # 步骤里的第 2 步指回清单里的命令
    assert "用「技能清单」里该技能的下载命令" in text
    assert text.index("同意才继续") < text.index("下载到 `~/.canon-skills/downloads/")
    # 规矩的六点都在
    for fragment in ("User-Agent", "核对 sha256", "同意才做", "凭据一律不替用户填", "已经存在的本地配置文件不动", "不是 Claude Code 的"):
        assert fragment in text


def test_local_files_skip_cache_dirs():
    text = render()
    step4 = text[text.index("4. 旧目录在的话") : text.index("5. 旧目录整个挪到")]
    for skipped in package.CARRY_SKIP:
        assert f"`{skipped}`" in step4
    assert "config.local.*" in step4
    assert "`.canon-skill.json` 本身除外" in step4  # 旧记录文件不算本地文件
    assert "相对于已装的技能目录" in text and "`S/<name>`" in text  # setup / check 的执行目录
    # 其余步骤的关键句
    assert "挪不动" in text and "回滚做法" in text and "最近 2 份" in text
    assert "list_skills(installed=[…])" in text


def test_user_todo_requires_setup_check_are_verbatim():
    it = item()
    text = render(it)
    assert it.card["setup"] in text and it.card["check"] in text
    for line in it.card["user_todo"] + it.card["requires"]:
        assert f"- {line}" in text
    assert "建议同时装，不会自动装" in text and "- my-datafinder" in text
    # setup 里自带围栏也不会被截断
    tricky = item(card={**it.card, "setup": "echo ```x```"})
    assert "echo ```x```" in render(tricky) and "````" in render(tricky)


def test_no_token_anywhere():
    for with_connect in (False, True):
        for channel in ("web", "mcp"):
            text = render(item(card={**item().card, "needs_canon": True}), with_connect=with_connect, channel=channel)
            for banned in ("Bearer", "Authorization", "claude mcp add"):
                assert banned not in text


def test_unlisted_and_rollback_and_changes_since_wording():
    unlisted = render(item(listed=False))
    assert "### my-tester 1.2.0（未上架版本，仅你可见）" in unlisted
    assert "（未上架版本，仅你可见）" not in render(item())

    back = render(item(version="1.0.0", installed="1.1.0", action="rollback"))
    assert "你装的 1.1.0 已被撤回（原因见技能页），回到 1.0.0" in back

    since = render(
        item(
            installed="1.0.0",
            action="update",
            changes_since=[{"version": "1.1.0", "changes": "修了 A"}, {"version": "1.2.0", "changes": "加了 B"}],
        )
    )
    assert "从你装的 1.0.0 到这一版改了什么" in since
    assert since.index("- 1.1.0：修了 A") < since.index("- 1.2.0：加了 B")
    assert "从你装的" not in render(item())  # 全新安装不附


def test_needs_canon_gate_depends_on_with_connect():
    needs = item(card={**item().card, "needs_canon": True})
    plain = render(needs)
    assert "`whoami`" in plain and "回网页勾上『顺带接入』重新复制" in plain
    assert "第二部分" not in plain

    joined = render(needs, with_connect=True)
    assert "这是第二部分：第一部分（接入 canon）做完再做这里" in joined
    assert "当前会话可能还调不到它的工具" in joined and "开新会话再自检" in joined
    assert "回网页勾上『顺带接入』" not in joined

    # 没有需要 canon 的条目：两段都不出现
    quiet = render(item(), with_connect=True)
    assert "`whoami`" not in quiet and "当前会话可能还调不到" not in quiet


def test_expiry_wording_per_channel():
    web = render(channel="web")
    assert f"下载链接 24 小时内有效（到 {EXPIRES}）" in web and "这张下载票在" not in web
    mcp = render(channel="mcp")
    assert f"这张下载票在 {EXPIRES} 前有效" in mcp and "24 小时" not in mcp
    assert "开新会话才会加载新技能" in web
    assert "| 技能 | 版本 | 装在哪 | 自检结果 | 还要你自己做的 |" in web
