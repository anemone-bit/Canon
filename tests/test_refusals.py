import pytest

from canon.writeback import contributions, refusals


def test_codes_are_the_spec_table():
    assert refusals.CODES == {
        "writeback_off", "not_ready", "unauthenticated", "invalid", "forbidden", "error",
        "read_only_token", "no_write_grant", "not_found", "rate_limited", "wrong_status",
        "claimed_by_other", "not_claimer", "not_reviewer", "landing_busy", "claim_fresh",
        "target_gone", "no_draft", "stale_draft", "wrong_tool", "links_blocked",
        "committed_cannot_reject", "pending_push", "publish_failed",
        "rejected", "conflict", "push_conflict", "busy",
        "skills_off",
    }


def test_refuse_builds_the_mcp_shape():
    assert refusals.refuse("rate_limited", "歇一会儿") == {"ok": False, "code": "rate_limited", "reason": "歇一会儿"}
    assert refusals.refuse("not_found", "看不见", key="accepted", hint="h") == {
        "accepted": False, "code": "not_found", "reason": "看不见", "hint": "h",
    }


def test_unknown_codes_are_a_programming_error():
    with pytest.raises(KeyError):
        refusals.refuse("nope", "x")
    with pytest.raises(KeyError):
        refusals.tag(ValueError("x"), "nope")


def test_tag_and_code_of():
    exc = refusals.tag(PermissionError("没权限"), "not_reviewer")
    assert isinstance(exc, PermissionError) and refusals.code_of(exc, "forbidden") == "not_reviewer"
    assert refusals.code_of(ValueError("x"), "invalid") == "invalid"


def test_contribution_errors_carry_a_kind_next_to_the_http_code():
    assert contributions.NotFound("x").kind == "not_found" and contributions.NotFound("x").code == 404
    assert contributions.Conflict("x").kind == "wrong_status"
    assert contributions.Conflict("x", kind="landing_busy").kind == "landing_busy"
    assert contributions.RateLimited("x").kind == "rate_limited"
    assert contributions.Forbidden("x").kind == "forbidden"


# ── 源码里写死的 code 字面量必须都在词表里 ──────────────────────────────────────
#
# ``refuse`` / ``tag`` 在运行时会 ``_check``，写错立刻 KeyError——但那只在这条路径真被测到时才炸。
# 有些 raise 处（比如只有并发才会走到的分支）没有测试覆盖，写错了 code 要到线上才发现。
# 这里按语法树扫 ``src/canon`` 下每个 .py，把所有写死的 code 字面量找出来，逐个对词表。
# 用 ast 而不是对源码文本做正则：多行调用、注释、docstring 里的 ``kind="…"`` 示例都不会误伤，
# 也不会把 ``query/graph.py`` 里 ``kind="doc"``（图节点类型）当成拒绝 code。

import ast  # noqa: E402
from pathlib import Path  # noqa: E402

_SRC = Path(__file__).resolve().parents[1] / "src" / "canon"

#: 真实源码里每一种写法都要至少扫到一处，否则说明那条匹配悄悄失效了。
#: ``_err(…, code="…")`` 目前没有直接写字面量的调用——引擎 ``_precheck`` 先把 code 放进局部变量
#: ``bad_code`` 再传给 ``_err``，所以字面量在 ``bad_code = "…"`` 那一行。``_err(code="…")`` 本身也扫
#: （将来有人直接写字面量时不会漏），只是不要求它在现有源码里出现（见下面自检的假源码）。
_PATTERNS = {
    "refuse(code, …)",
    "tag(exc, code)",
    "code_of(exc, default)",
    "_no(code=…)",
    "bad_code = (交给 _err 的 code)",
    "_fail(code, …)",
    "<ContributionError 子类>(kind=…)",
    "<ContributionError 子类>.kind =",
    "publish_or_refusal 的返回",
    "write_guard 的返回",
}


def _name_of_callee(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else ""


def _literal(node: ast.AST) -> str | None:
    return node.value if isinstance(node, ast.Constant) and isinstance(node.value, str) else None


def _contribution_error_names(trees: list[ast.Module]) -> set[str]:
    """``ContributionError`` 及其（传递的）子类的类名——只有它们的 ``kind=`` 是拒绝 code。"""
    bases: dict[str, set[str]] = {}
    for tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef):
                bases.setdefault(node.name, set()).update(
                    b.id if isinstance(b, ast.Name) else b.attr
                    for b in node.bases
                    if isinstance(b, (ast.Name, ast.Attribute))
                )
    names = {"ContributionError"}
    while True:
        more = {cls for cls, parents in bases.items() if parents & names} - names
        if not more:
            return names
        names |= more


def _scan(tree: ast.Module, rel: str, error_classes: set[str]) -> list[tuple[str, int, str]]:
    """``(字面量, 行号, 哪种写法)``；变量 / 表达式当 code 的不管（那条路径在运行时有 ``_check``）。"""
    found: list[tuple[str, int, str]] = []

    def add(node: ast.AST, how: str) -> None:
        lit = _literal(node)
        if lit is not None:
            found.append((lit, node.lineno, how))

    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _name_of_callee(node)
            args, kwargs = node.args, {k.arg: k.value for k in node.keywords if k.arg}
            if name == "refuse" and args:
                add(args[0], "refuse(code, …)")
            elif name == "tag" and len(args) >= 2:
                add(args[1], "tag(exc, code)")
            elif name == "code_of" and len(args) >= 2:
                add(args[1], "code_of(exc, default)")
            elif name in ("_no", "_err") and "code" in kwargs:
                add(kwargs["code"], f"{name}(code=…)")
            elif name == "_fail" and args and rel.endswith("writeback/engine.py"):
                # maint.py 里另有一个同名 _fail，第一个参数是消息，不是 code——所以只认 engine 的
                add(args[0], "_fail(code, …)")
            if name in error_classes and "kind" in kwargs:
                add(kwargs["kind"], "<ContributionError 子类>(kind=…)")
        elif isinstance(node, ast.Assign) and rel.endswith("writeback/engine.py"):
            if any(isinstance(t, ast.Name) and t.id == "bad_code" for t in node.targets):
                add(node.value, "bad_code = (交给 _err 的 code)")
        elif isinstance(node, ast.ClassDef) and node.name in error_classes:
            for stmt in node.body:
                if isinstance(stmt, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "kind" for t in stmt.targets):
                    add(stmt.value, "<ContributionError 子类>.kind =")
        elif isinstance(node, ast.FunctionDef) and node.name in ("publish_or_refusal", "write_guard"):
            for ret in ast.walk(node):
                if isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple) and ret.value.elts:
                    add(ret.value.elts[0], f"{node.name} 的返回")
    return found


def _scan_source_tree() -> list[tuple[str, str, int, str]]:
    parsed = [(p, ast.parse(p.read_text(encoding="utf-8"))) for p in sorted(_SRC.rglob("*.py"))]
    error_classes = _contribution_error_names([t for _, t in parsed])
    return [
        (lit, p.relative_to(_SRC).as_posix(), line, how)
        for p, tree in parsed
        for lit, line, how in _scan(tree, p.as_posix(), error_classes)
    ]


def test_the_scanner_recognises_every_way_a_code_is_written():
    """扫描器自己的自检：每种写法各给一个假 code，必须全被扫出来——否则下面那条测试可能是空转。"""
    source = '''
class Sub(ContributionError):
    kind = "bogus_class_default"

def f(exc):
    refusals.refuse("bogus_refuse", "x")
    raise refusals.tag(ValueError("x"), "bogus_tag")
    refusals.code_of(exc, "bogus_default")
    _no("x", code="bogus_no")
    _err(1, "p", "m", code="bogus_err")
    bad_code = "bogus_bad_code"
    _fail("bogus_fail", "x")
    raise Sub("x", kind="bogus_kind")
    refusals.refuse(some_variable, "x")        # 变量不算字面量
    Other("x", kind="not_an_error_class")     # 不是 ContributionError 的子类，kind 是别的意思

def publish_or_refusal():
    return "bogus_publish", "x"

def write_guard():
    return "bogus_guard", "x"
'''
    tree = ast.parse(source)
    found = {lit for lit, _, _ in _scan(tree, "x/writeback/engine.py", _contribution_error_names([tree]))}
    assert found == {
        "bogus_class_default", "bogus_refuse", "bogus_tag", "bogus_default", "bogus_no", "bogus_err",
        "bogus_fail", "bogus_kind", "bogus_publish", "bogus_guard", "bogus_bad_code",
    }


def test_every_code_literal_in_the_source_is_in_the_vocabulary():
    found = _scan_source_tree()
    # 不能空转：现有源码里这类字面量有几十处，扫出来的比这少得多就是匹配失效了
    assert len(found) >= 40, f"只扫到 {len(found)} 处 code 字面量，扫描器可能失效了"
    seen = {how for *_, how in found}
    assert _PATTERNS <= seen, f"有的写法在现有源码里一处都没扫到，匹配可能失效了：{sorted(_PATTERNS - seen)}"
    unknown = sorted({(lit, f"{rel}:{line}", how) for lit, rel, line, how in found if lit not in refusals.CODES})
    assert not unknown, f"源码里有词表（refusals.CODES）之外的 code：{unknown}"
