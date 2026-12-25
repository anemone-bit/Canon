"""审计动作词表（core/audit_vocab.py）与它的守卫测试。

流水页要把 ``action`` 翻成中文名、按分组筛。源码里新加一个 ``audit.record(..., action="xxx")``
却忘了进词表，页面上就会冒出一个原名（归「其他」）——不报错，但管理员看不懂。
这里按语法树扫 ``src/canon`` 下每个 .py 里对审计 ``record`` / ``record_done`` 的调用，逐个对词表。
写法参照 ``tests/test_refusals.py`` 里对拒绝码的同类测试：用 ast 而不是正则，
多行调用、注释、docstring 里的示例都不会误伤；``usage.record`` 是另一个东西，也不会被当成审计。
"""

from __future__ import annotations

import ast
from pathlib import Path

from canon.core.audit_vocab import GROUPS, OTHER, VOCAB, actions_in, describe

_SRC = Path(__file__).resolve().parents[1] / "src" / "canon"

#: 源码里 action 不是字符串字面量的调用点：``(相对 src/canon 的文件, action 实参的源码文本)`` →
#: 它可能取到的全部值（这些值也必须在词表里）。**行号不进键**，改代码挪了行不用来改这里。
#: 现状：全仓近 60 处审计调用，action 全是字面量，所以这张表是空的。以后谁写了
#: ``audit.record(conn, actor, kind, ...)`` 这种变量写法，测试会失败并指到这里——补一行，
#: 并在注释里写清 ``kind`` 从哪来、可能是哪几个值。
NON_LITERAL_ALLOWLIST: dict[tuple[str, str], frozenset[str]] = {}

#: 写审计的函数，参数的位置都一样
_RECORDERS = ("record", "record_done")

#: 扫到的字面量比这少，说明扫描器悄悄失效了（现状近 60 处）
_MIN_LITERAL_CALLS = 40


# ── 扫描器 ───────────────────────────────────────────────────────────────


def _dotted(node: ast.AST) -> str:
    """``a.b.c`` 形式的调用名；不是纯名字链（比如 ``x().y``）返回空串。"""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return ""


def _audit_bindings(tree: ast.Module) -> tuple[set[str], set[str]]:
    """这个文件里「审计模块」与「审计 record 函数」各绑定成了什么名字。

    ``from canon.core import audit [as a]`` / ``import canon.core.audit as a`` → 模块名；
    ``from canon.core.audit import record [as r]`` → 函数名（``record_done`` 同样）。函数里的局部 import（cli.py 就有）也算，
    所以用整棵树 walk 而不只看模块顶层。
    """
    modules: set[str] = set()
    funcs: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            for alias in node.names:
                bound = alias.asname or alias.name
                if alias.name == "audit" and mod.split(".")[-1] in ("", "core"):
                    modules.add(bound)
                elif alias.name in _RECORDERS and mod.split(".")[-1] == "audit":
                    funcs.add(bound)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "canon.core.audit" and alias.asname:
                    modules.add(alias.asname)
    return modules, funcs


def _action_arg(call: ast.Call) -> ast.AST | None:
    """``record(conn, actor, action, detail, now)``：关键字 ``action`` 或第 3 个位置参数。"""
    for kw in call.keywords:
        if kw.arg == "action":
            return kw.value
    return call.args[2] if len(call.args) > 2 else None


def _scan(tree: ast.Module) -> list[tuple[str | None, int, str]]:
    """``(action 字面量 | None, 行号, action 实参的源码文本)``——每处写审计的调用一条。

    不是字面量的（变量、f-string、表达式）字面量位置给 None，调用方去对白名单。
    """
    modules, funcs = _audit_bindings(tree)
    callee_names = {f"{m}.{fn}" for m in {*modules, "canon.core.audit"} for fn in _RECORDERS} | funcs
    found: list[tuple[str | None, int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted(node.func) in callee_names:
            arg = _action_arg(node)
            if arg is None:
                found.append((None, node.lineno, "<没有 action 实参>"))
            elif isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                found.append((arg.value, node.lineno, ast.unparse(arg)))
            else:
                found.append((None, node.lineno, ast.unparse(arg)))
    return found


def _scan_source_tree() -> list[tuple[str | None, str, int, str]]:
    return [
        (lit, p.relative_to(_SRC).as_posix(), line, text)
        for p in sorted(_SRC.rglob("*.py"))
        for lit, line, text in _scan(ast.parse(p.read_text(encoding="utf-8")))
    ]


# ── 测试 ─────────────────────────────────────────────────────────────────


def test_every_audit_action_in_source_is_in_vocab():
    found = _scan_source_tree()
    literals = [f for f in found if f[0] is not None]
    # 不能空转：现有源码里有近 60 处，扫出来的比这少得多就是匹配失效了
    assert len(literals) >= _MIN_LITERAL_CALLS, (
        f"只扫到 {len(literals)} 处 action 字面量，扫描器可能失效了"
    )
    unknown = sorted({(lit, f"{rel}:{line}") for lit, rel, line, _ in literals if lit not in VOCAB})
    assert not unknown, f"源码里有词表（core/audit_vocab.py 的 VOCAB）之外的 action：{unknown}"

    # 不是字面量的调用点：必须在白名单里，白名单列的值也必须在词表里
    loose = sorted(
        (rel, text, f"{rel}:{line}")
        for lit, rel, line, text in found
        if lit is None and (rel, text) not in NON_LITERAL_ALLOWLIST
    )
    assert not loose, (
        "有审计调用的 action 不是字符串字面量，词表守卫看不见它；"
        f"要么改成字面量，要么登记进本文件的 NON_LITERAL_ALLOWLIST（写明可能取哪些值）：{loose}"
    )


def test_the_allowlist_is_in_the_vocab_and_not_stale():
    seen = {(rel, text) for lit, rel, _, text in _scan_source_tree() if lit is None}
    for key, values in NON_LITERAL_ALLOWLIST.items():
        assert key in seen, f"白名单里的 {key} 在源码里已经没有对应的调用点，删掉它"
        assert values, f"白名单 {key} 没写可能取到的值"
        assert values <= VOCAB.keys(), f"白名单 {key} 里有词表之外的值：{sorted(values - VOCAB.keys())}"


def test_scanner_sees_keyword_and_positional_forms():
    """扫描器自己的自检：每种写法各给一个假 action，必须全被扫出来；变量与别名也要认。"""
    source = '''
from canon.core import audit
from canon.core import audit as au
from canon.core.audit import record
from canon.core.audit import record as rec
import canon.core.audit as z

def f(conn, actor, kind):
    audit.record(conn, actor="a", action="bogus_keyword", detail={})
    audit.record(conn, actor, "bogus_positional", {"x": 1})
    audit.record(
        conn,
        actor,
        action="bogus_multiline",
    )
    au.record(conn, actor, "bogus_alias")
    record(conn, actor, "bogus_direct")
    rec(conn, "a", action="bogus_direct_alias")
    z.record(conn, actor, "bogus_import_as")
    audit.record_done(conn, actor, "bogus_done")
    audit.record(conn, actor, kind)                  # 变量：拿不到字面量
    audit.record(conn, actor, action=f"x_{kind}")    # f-string：同上
    usage.record(conn, "bogus_usage_is_not_audit")   # 使用日志的 record，不是审计
    other.record(conn, actor, "bogus_not_audit")     # 别的对象的 record
'''
    found = _scan(ast.parse(source))
    literals = {lit for lit, _, _ in found if lit is not None}
    assert literals == {
        "bogus_keyword", "bogus_positional", "bogus_multiline", "bogus_alias",
        "bogus_direct", "bogus_direct_alias", "bogus_import_as", "bogus_done",
    }
    non_literal = sorted(text for lit, _, text in found if lit is None)
    assert non_literal == ["f'x_{kind}'", "kind"]


def test_the_real_source_uses_both_call_shapes():
    """真实源码里两种写法都得扫到：关键字 ``action=`` 与位置参数（hooks.py 的 git_push_rejected 等）——
    只扫到一种说明另一种的匹配悄悄失效了。"""
    positional = {"git_push_rejected", "gate_override", "git_push"}
    by_file: dict[str, set[str]] = {}
    for lit, rel, _, _ in _scan_source_tree():
        if lit is not None:
            by_file.setdefault(rel, set()).add(lit)
    assert positional <= by_file.get("gitserve/hooks.py", set())
    assert "user_create" in by_file.get("web/api/admin.py", set())


def test_unknown_action_is_other_with_raw_name():
    assert describe("legacy_thing") == ("其他", "legacy_thing")


def test_describe_known_action_gives_group_and_chinese_name():
    assert describe("role_scopes") == ("账号与权限", "改角色可见范围")
    assert describe("export")[0] == "导出"


def test_every_vocab_group_is_declared():
    assert OTHER == "其他" and OTHER in GROUPS
    assert GROUPS == ("登录", "账号与权限", "token", "检索与问答", "贡献与提案", "落库与同步", "导出", "通知", "知识缺口", "技能", "系统设置", "机器人", "其他")
    used = {group for group, _ in VOCAB.values()}
    assert used <= set(GROUPS), f"词表里用到了没声明的分组：{sorted(used - set(GROUPS))}"
    # 「其他」是留给词表外动作的，词表里不放东西；其余每个分组都至少有一个动作
    assert OTHER not in used
    assert set(GROUPS) - {OTHER} <= used


def test_every_label_is_a_readable_chinese_name():
    labels = [label for _, label in VOCAB.values()]
    assert all(label and label.strip() == label for label in labels)
    # 中文名里得有汉字——不能是英文原名换了个壳
    assert all(any("一" <= ch <= "鿿" for ch in label) for label in labels), labels
    # 下拉里两个动作显示同一个名字，管理员分不清
    assert len(set(labels)) == len(labels), "有两个动作的中文名重复了"


def test_actions_in_a_group():
    assert "login_failed" in actions_in("登录")
    assert "role_scopes" in actions_in("账号与权限")
    assert "role_scopes" not in actions_in("登录")
    assert actions_in(OTHER) == ()
    assert actions_in("不存在的分组") == ()
    # 分组的并集正好是整张词表，没有漏、没有重
    flat = [a for g in GROUPS for a in actions_in(g)]
    assert sorted(flat) == sorted(VOCAB)


def test_gap_actions_are_grouped_under_knowledge_gaps_before_other():
    """知识缺口的四个动作：自己一组，排在「其他」之前。"""
    assert GROUPS.index("知识缺口") == GROUPS.index(OTHER) - 4
    assert actions_in("知识缺口") == ("gap_dismiss", "gap_track", "gap_delete", "gap_clear")
    assert [describe(a) for a in actions_in("知识缺口")] == [
        ("知识缺口", "忽略搜不到的词"),
        ("知识缺口", "搜不到的词转成贡献"),
        ("知识缺口", "删除搜不到的词"),
        ("知识缺口", "清掉已解决的缺口"),
    ]


def test_notify_actions_are_grouped_under_notification():
    assert describe("notify_test")[0] == "通知"


def test_skill_actions_are_grouped_under_skills_before_other():
    """技能区的十个动作：自己一组，后面隔着「系统设置」「机器人」才是「其他」。"""
    assert GROUPS.index("技能") == GROUPS.index(OTHER) - 3
    assert actions_in("技能") == (
        "skill_upload", "skill_submit", "skill_withdraw", "skill_approve", "skill_reject",
        "skill_publish", "skill_yank", "skill_settings", "skill_prompt", "skill_download",
    )
    assert describe("skill_publish") == ("技能", "管理员直接上架技能")


def test_settings_actions_are_grouped_under_system_settings_right_before_other():
    """系统设置的三个动作：自己一组，后面只隔着「机器人」就是「其他」。"""
    assert GROUPS.index("系统设置") == GROUPS.index(OTHER) - 2
    assert actions_in("系统设置") == ("settings_update", "settings_reset", "settings_test")
    assert describe("settings_reset") == ("系统设置", "恢复为部署配置")


def test_bot_actions_are_grouped_under_bots_right_before_other():
    """机器人的七个动作：自己一组，紧挨在「其他」之前；重连不改数据、不记审计。"""
    assert GROUPS.index("机器人") == GROUPS.index(OTHER) - 1
    assert actions_in("机器人") == (
        "bot_create", "bot_update", "bot_status", "bot_secret", "bot_delete", "bot_chat_allow", "bot_chat_remove",
    )
    assert describe("bot_secret")[0] == "机器人" and "bot_reconnect" not in VOCAB


def test_agent_ask_is_named_for_every_surface_not_just_the_web():
    """机器人也会写 agent_ask：中文名不再带「网页」。"""
    assert describe("agent_ask") == ("检索与问答", "问答提问")
