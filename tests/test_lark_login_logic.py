"""Lark 登录的逻辑层（identity/lark_login.py 后半）：内存表、回跳地址、起名、判定、开通、绑定、改用老账号。

不碰网络、不碰 HTTP：判定与开通直接喂 ``LarkUser``，会话与账号用 ``conn`` 里的真表。
"""

from __future__ import annotations

import dataclasses
import datetime
import json
import re
import sqlite3
import threading

import pytest
from settings_helpers import base, put

from canon.core.db import connect
from canon.identity import access, auth, larkbind, lark_login
from canon.identity.lark_login import (
    FLOWS,
    PENDINGS,
    Flow,
    LoginConfig,
    MoveRefused,
    Outcome,
    Pending,
    ProvisionRefused,
    TtlStore,
    bind_pending,
    decide,
    first_candidate,
    generated_username,
    move_to,
    normalize_username,
    provision,
    safe_next,
    session_info,
    suffixed_username,
    usable_roles,
    username_ok,
    with_param,
)
from canon.identity.lark_oauth import LarkUser
from canon.identity.users import NO_PASSWORD, create_user, get_user, has_password, set_password, set_status

CST = datetime.timezone(datetime.timedelta(hours=8))
T0 = datetime.datetime(2026, 12, 11, 10, 0, 0, tzinfo=CST)
T1 = T0 + datetime.timedelta(hours=1)
UNION = "on_abcdefghijklmnop"
PASSWORD = "pw-1234567890"


def cfg(**kw) -> LoginConfig:
    values = {
        "platform": "lark",
        "app_id": "cli_test",
        "app_secret": "SECRETSENTINEL",
        "tenant_key": "",
        "self_provision": True,
        "provision_roles": ("dev",),
        "read_email": False,
    }
    return LoginConfig(**{**values, **kw})


def lark_user(**kw) -> LarkUser:
    values = {"union_id": UNION, "open_id": "ou_u1", "tenant_key": "t_main", "name": "张三", "en_name": "", "email": ""}
    return LarkUser(**{**values, **kw})


def pending_for(user: LarkUser, *, clash: str | None = None, next: str = "/") -> Pending:
    return Pending(
        union_id=user.union_id,
        tenant_key=user.tenant_key,
        name=user.name,
        clash=clash,
        next=next,
    )


def audits(conn, action: str) -> list[tuple[str, dict]]:
    rows = conn.execute("SELECT actor, detail FROM audit WHERE action = ? ORDER BY id", (action,)).fetchall()
    return [(r["actor"], json.loads(r["detail"])) for r in rows]


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ── 内存表 ──────────────────────────────────────────────────────────────


def test_ttl_store_take_once_expiry_and_cap():
    clock = Clock()
    store: TtlStore[str] = TtlStore(clock=clock)
    token = store.put("a")
    assert len(token) >= 43, "secrets.token_urlsafe(32)"
    assert store.peek(token) == "a"
    assert store.peek(token) == "a", "peek 不取走"
    assert store.take(token) == "a"
    assert store.take(token) is None, "取出即删：第二次取不到"
    assert store.peek(token) is None

    token = store.put("b")
    clock.now += 599
    assert store.peek(token) == "b"
    clock.now += 2
    assert store.peek(token) is None, "过了 600 秒就过期"
    assert store.take(token) is None
    assert len(store) == 0, "过期的当场清掉，不占位置"

    small: TtlStore[int] = TtlStore(cap=3, clock=clock)
    tokens = [small.put(i) for i in range(4)]
    assert small.peek(tokens[0]) is None, "满了先丢最旧的"
    assert [small.peek(t) for t in tokens[1:]] == [1, 2, 3]
    assert len(small) == 3


def test_an_empty_ttl_store_is_still_truthy():
    store: TtlStore[str] = TtlStore()
    assert len(store) == 0 and bool(store) is True
    assert (store or "fallback") is store


def test_ttl_store_defaults_and_drop_and_clear():
    assert (lark_login.TTL_SECONDS, lark_login.STORE_CAP) == (600, 1000)
    store: TtlStore[str] = TtlStore()
    a, b = store.put("a"), store.put("b")
    assert a != b
    store.drop(a)
    store.drop(a)  # 没有也不抛
    assert (store.peek(a), store.peek(b)) == (None, "b")
    store.clear()
    assert store.peek(b) is None and len(store) == 0


def test_ttl_store_is_safe_under_threads():
    store: TtlStore[int] = TtlStore(cap=50)
    errors: list[BaseException] = []

    def work(n: int) -> None:
        try:
            for i in range(300):
                token = store.put(n * 1000 + i)
                store.peek(token)
                store.take(token)
                store.put(i)
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(store) <= 50


def test_module_level_stores_are_ttl_stores_of_flow_and_pending():
    flow = Flow(state="s", verifier="v", next="/")
    token = FLOWS.put(flow)
    assert FLOWS.take(token) == flow
    pending = pending_for(lark_user())
    token = PENDINGS.put(pending)
    assert PENDINGS.take(token) == pending
    with pytest.raises(dataclasses.FrozenInstanceError):
        flow.state = "x"  # type: ignore[misc]


def test_pending_keeps_only_what_the_flow_reads():
    """待绑定在内存里留 10 分钟：邮箱、英文名之后没人再读，就不存（少留一份个人信息）。"""
    assert {f.name for f in dataclasses.fields(Pending)} == {"union_id", "tenant_key", "name", "clash", "next"}


def test_pending_and_flow_do_not_print_secrets():
    pending = pending_for(lark_user(email="henry@example.com"))
    text = repr(pending) + repr(Flow(state="s", verifier="VERIFIERSENTINEL", next="/"))
    assert "henry@example.com" not in text and UNION not in text and "VERIFIERSENTINEL" not in text


def test_reset_fixture_part_1_dirties_everything():
    FLOWS.put(Flow(state="s", verifier="v", next="/"))
    PENDINGS.put(pending_for(lark_user()))
    auth.note_password_failure("someone")
    assert len(FLOWS) == 1 and len(PENDINGS) == 1 and auth._password_failures


def test_reset_fixture_part_2_sees_it_all_cleared():
    """conftest 的 autouse 夹具每条用例前后清空：上一条留下的不能漏进来（Ruling R3）。"""
    assert len(FLOWS) == 0 and len(PENDINGS) == 0
    assert auth._password_failures == {}


# ── 回跳地址 ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw",
    [
        None,
        7,
        ["/a"],
        "",
        "doc",
        "https://evil.com/x",
        "//evil.com",
        "/\\evil",
        "/doc/\\evil",
        "/doc//evil",
        "/api/session",
        "/api",
        "/login?next=/x",
        "/login",
        "/a\nb",
        "/a\rb",
        "/a\x00b",
        "/a\x7fb",
        "/a\tb",
        "/" + "a" * 600,
    ],
)
def test_safe_next_rejects_to_root(raw):
    assert safe_next(raw) == "/"


@pytest.mark.parametrize("raw", ["/", "/doc/x?a=1#h", "/doc/crm-库表结构?x=1#p2", "/health", "/" + "a" * 511])
def test_safe_next_keeps_site_paths(raw):
    assert safe_next(raw) == raw


def test_safe_next_length_edge():
    assert safe_next("/" + "a" * 511) != "/"
    assert safe_next("/" + "a" * 512) == "/", "长度 > 512 不要"


def test_with_param():
    assert with_param("/", "lark", "welcome") == "/?lark=welcome"
    assert with_param("/doc/x?a=1#h", "lark", "bind") == "/doc/x?a=1&lark=bind#h"
    assert with_param("/doc/x#h", "lark", "taken") == "/doc/x?lark=taken#h"
    assert with_param("/doc/x?", "lark", "taken") == "/doc/x?lark=taken"
    assert with_param("/doc/x?a=1&", "lark", "taken") == "/doc/x?a=1&lark=taken"
    assert with_param("/doc/x#a#b", "lark", "taken") == "/doc/x?lark=taken#a#b", "只认第一个 #"
    assert with_param("/", "next", "/a b&c") == "/?next=%2Fa%20b%26c", "值要按网址规矩编码"


# ── 用户名 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("Zhang.San", "zhang.san"),
        ("  Henry Ford ", "henryford"),
        ("张三abc", "abc"),
        ("__x-y_", "x-y_"),
        ("-.a1", "a1"),
        ("A" * 40, "a" * 32),
        ("...", ""),
        ("🙂", ""),
        ("", ""),
    ],
)
def test_normalize_username(raw, expected):
    assert normalize_username(raw) == expected


@pytest.mark.parametrize(
    "name, ok",
    [
        ("henry", True),
        ("ab", True),
        ("a", False),
        ("a" * 32, True),
        ("a" * 33, False),
        ("henry.ford", True),
        ("h-a_r.r1", True),
        (".henry", False),
        ("-henry", False),
        ("Henry", False),
        ("henry wu", False),
        ("henry\n", False),
        ("张三", False),
        ("bot", False),
        ("bot-x", False),
        ("botany", False),
        ("robot", True),
        ("admin", False),
        ("root", False),
        ("system", False),
        ("cli", False),
        ("lark", False),
        ("feishu", False),
        ("anonymous", False),
        ("lark-abc123", True),
    ],
)
def test_username_ok(name, ok):
    assert username_ok(name) is ok


def test_reserved_names_are_the_seven_in_the_constraints():
    assert set(lark_login.RESERVED_USERNAMES) == {"admin", "root", "system", "cli", "lark", "feishu", "anonymous"}


@pytest.mark.parametrize(
    "email, en_name, read_email, expected",
    [
        ("Zhang.San@x.com", "", True, "zhang.san"),
        ("Zhang.San@x.com", "Henry Ford", True, "zhang.san"),
        ("Zhang.San@x.com", "Henry Ford", False, "henry.ford"),
        ("Zhang.San@x.com", "", False, None),
        ("", "Henry Ford", True, "henry.ford"),
        ("", "Henry  Ford", False, "henry.ford"),
        ("", " Henry\tFord ", False, "henry.ford"),
        ("", "Henry O'Brien", False, "henry.obrien"),
        ("", "张三", False, None),
        ("", "Zhang 三", False, None),
        ("", "🙂", False, None),
        ("", "...", False, None),
        ("", "a", False, None),
        ("", "_x", False, None),
        ("张三@x.com", "", True, None),
        ("noatsign", "", True, None),
        ("noatsign", "Henry Ford", True, "henry.ford"),
        ("admin@x.com", "Henry Ford", True, "henry.ford"),
        ("bot-x@x.com", "Henry Ford", True, "henry.ford"),
        ("root@x.com", "", True, None),
        ("admin@x.com", "bot-x", True, None),
        ("admin@x.com", "Admin", True, None),
        ("", "a" * 600, False, "a" * 32),
        ("", "Henry Ford " * 100, False, ("henry.ford." * 4)[:32]),
        ("x" * 100 + "@x.com", "", True, "x" * 32),
    ],
)
def test_candidate_falls_through_on_odd_names(email, en_name, read_email, expected):
    got = first_candidate(lark_user(email=email, en_name=en_name), read_email=read_email)
    assert got == expected
    if got is not None:
        assert username_ok(got), "给出来的候选名一定合规"


def test_generated_and_suffixed_usernames(conn):
    name = generated_username(conn, "on_a")
    assert re.fullmatch(r"lark-[a-z2-7]{6}", name)
    assert generated_username(conn, "on_a") == name, "同一个 union_id 算出来是稳定的"
    assert generated_username(conn, "on_b") != name
    assert username_ok(name)

    create_user(conn, name, None)
    longer = generated_username(conn, "on_a")
    assert re.fullmatch(r"lark-[a-z2-7]{8}", longer) and longer.startswith(name)
    create_user(conn, longer, None)
    assert re.fullmatch(r"lark-[a-z2-7]{10}", generated_username(conn, "on_a"))

    create_user(conn, "henry", PASSWORD)
    create_user(conn, "henry-2", PASSWORD)
    assert suffixed_username(conn, "henry", "on_a") == "henry-3"
    for n in range(3, 10):
        create_user(conn, f"henry-{n}", PASSWORD)
    assert re.fullmatch(r"lark-[a-z2-7]{10}", suffixed_username(conn, "henry", "on_a")), "henry-2…henry-9 全占：落到 lark-…"
    assert suffixed_username(conn, None, "on_a") == generated_username(conn, "on_a")
    assert suffixed_username(conn, "free", "on_a") == "free-2", "名字自己空闲也照样加后缀（调用方只在它被占时才来）"


def test_generated_and_suffixed_names_skip_case_variants(conn):
    name = generated_username(conn, "on_a")
    create_user(conn, name.upper(), None)  # 管理员建的号可以带大写：LARK-XXXXXX
    longer = generated_username(conn, "on_a")
    assert re.fullmatch(r"lark-[a-z2-7]{8}", longer) and longer.startswith(name), "大小写不同也算被占"

    create_user(conn, "Henry-2", PASSWORD)
    create_user(conn, "HENRY", PASSWORD)
    assert suffixed_username(conn, "henry", "on_a") == "henry-3", "henry-2 只差大小写地被 Henry-2 占着"
    assert suffixed_username(conn, "Henry.Ford", "on_a") == "henry.ford-2", "老账号原名当底：新名仍是小写合规的"


def test_suffixed_username_needs_the_suffix_to_stay_valid(conn):
    long_name = "a" * 32
    assert suffixed_username(conn, long_name, "on_a") == generated_username(conn, "on_a"), "加后缀超过 32 位：直接用生成名"
    assert suffixed_username(conn, "bot", "on_a") == generated_username(conn, "on_a"), "bot-2 还是 bot 开头"


def test_usable_roles_drops_missing_and_admin(conn):
    assert usable_roles(conn, cfg(provision_roles=("dev", "product"))) == ("dev", "product")
    assert usable_roles(conn, cfg(provision_roles=("admin", "dev"))) == ("dev",)
    assert usable_roles(conn, cfg(provision_roles=("ghost", "product", "product", "dev"))) == ("product", "dev")
    assert usable_roles(conn, cfg(provision_roles=("ghost",))) == ()
    assert usable_roles(conn, cfg(provision_roles=())) == ()
    access.create_role(conn, "temp")
    assert usable_roles(conn, cfg(provision_roles=("temp",))) == ("temp",)
    access.delete_role(conn, "temp")
    assert usable_roles(conn, cfg(provision_roles=("temp",))) == (), "角色被删光之后读出来的配置没重新校验过：这里要自己去掉"


# ── 判定表 ─────────────────────────────────────────────────
@pytest.mark.parametrize(
    "label, cfg_kw, bound, session, expected",
    [
        ("tenant mismatch, unbound", {"tenant_key": "t_other"}, None, None, Outcome("no_access", reason="tenant")),
        ("tenant mismatch beats a binding", {"tenant_key": "t_other"}, "active", None, Outcome("no_access", reason="tenant")),
        ("tenant mismatch with a session", {"tenant_key": "t_other"}, "active", "self", Outcome("no_access", reason="tenant")),
        ("tenant matches, bound -> login", {"tenant_key": "t_main"}, "active", None, Outcome("login", "henry")),
        ("bound active, no session", {}, "active", None, Outcome("login", "henry")),
        ("bound active, session is that account", {}, "active", "self", Outcome("already", "henry")),
        ("bound active, session is someone else", {}, "active", "other", Outcome("taken")),
        ("bound disabled, no session", {}, "disabled", None, Outcome("no_access", reason="disabled")),
        ("bound disabled, with a session", {}, "disabled", "other", Outcome("taken")),
        ("unbound, with a session", {}, None, "other", Outcome("pending")),
        ("unbound, with a session, self-provision off", {"self_provision": False}, None, "other", Outcome("pending")),
        ("unbound, no session, self-provision off", {"self_provision": False}, None, None, Outcome("pending")),
        (
            "unbound, self-provision on, roles all gone",
            {"provision_roles": ("ghost",)},
            None,
            None,
            Outcome("pending", reason="roles_missing"),
        ),
        (
            "unbound, self-provision on, only admin configured",
            {"provision_roles": ("admin",)},
            None,
            None,
            Outcome("pending", reason="roles_missing"),
        ),
        (
            "unbound, self-provision on, no roles configured",
            {"provision_roles": ()},
            None,
            None,
            Outcome("pending", reason="roles_missing"),
        ),
    ],
)
def test_decide_table(conn, label, cfg_kw, bound, session, expected):
    create_user(conn, "henry", PASSWORD, roles=["dev"])
    create_user(conn, "lisi", PASSWORD, roles=["dev"])
    if bound:
        larkbind.bind(conn, "henry", UNION, how="login", now=T0)
    if bound == "disabled":
        set_status(conn, "henry", "disabled")
    session_user = {None: None, "self": "henry", "other": "lisi"}[session]
    users_before, bindings_before = count(conn, "user"), count(conn, "user_lark")

    out = decide(conn, cfg(**cfg_kw), lark_user(), session_user=session_user, now=T0)

    assert out == expected, label
    assert (count(conn, "user"), count(conn, "user_lark")) == (users_before, bindings_before), "这些格子都不建号、不绑定"


def test_decide_pending_for_a_session_never_offers_provisioning(conn):
    create_user(conn, "lisi", PASSWORD, roles=["dev"])
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user="lisi", now=T0)
    assert out == Outcome("pending", can_provision=False)
    assert get_user(conn, "henry.ford") is None


def test_decide_provisions_directly(conn):
    user = lark_user(union_id=UNION, name="张三", en_name="Henry Ford", email="henry@example.com")
    out = decide(conn, cfg(provision_roles=("dev", "product")), user, session_user=None, now=T0)
    assert out == Outcome("provisioned", "henry.ford")

    account = get_user(conn, "henry.ford")
    assert account is not None
    assert (account.created_by, account.status, account.display_name) == ("lark", "active", "张三")
    assert account.roles == ("dev", "product")
    assert has_password(conn, "henry.ford") is False
    assert conn.execute("SELECT password_hash FROM user WHERE username = 'henry.ford'").fetchone()[0] == NO_PASSWORD
    binding = larkbind.binding_for_union(conn, UNION)
    assert binding is not None
    assert (binding.username, binding.how, binding.lark_name, binding.tenant_key) == ("henry.ford", "provision", "张三", "t_main")
    assert binding.bound_at == "2026-12-11T10:00:00+08:00"

    assert audits(conn, "user_create") == [
        ("henry.ford", {"username": "henry.ford", "roles": ["dev", "product"], "via": "lark_provision"})
    ]
    assert audits(conn, "user_lark_bound") == [("henry.ford", {"username": "henry.ford", "how": "provision", "union": "on_abcde"})]
    everything = " ".join(r["detail"] for r in conn.execute("SELECT detail FROM audit"))
    assert UNION not in everything, "union_id 只记前 8 位"
    assert "henry@example.com" not in everything and "example.com" not in everything, "审计里不记邮箱"


def test_decide_provisions_with_the_email_prefix_when_allowed(conn):
    user = lark_user(email="Zhang.San@x.com", en_name="Henry Ford")
    assert decide(conn, cfg(read_email=True), user, session_user=None, now=T0) == Outcome("provisioned", "zhang.san")


def test_decide_falls_back_to_a_generated_name(conn):
    expected = generated_username(conn, UNION)
    out = decide(conn, cfg(), lark_user(name="", en_name="张三"), session_user=None, now=T0)
    assert out == Outcome("provisioned", expected)
    assert re.fullmatch(r"lark-[a-z2-7]{6}", expected)
    assert get_user(conn, expected).display_name == expected, "Lark 名字为空：显示名用用户名"


def test_decide_without_candidate_and_a_taken_generated_name_uses_more_characters(conn):
    taken = generated_username(conn, UNION)
    create_user(conn, taken, PASSWORD)
    out = decide(conn, cfg(), lark_user(en_name="张三"), session_user=None, now=T0)
    assert out.kind == "provisioned" and out.username != taken and out.username.startswith(taken)


@pytest.mark.parametrize("status", ["active", "disabled"])
def test_decide_clash_with_unbound_account_asks_first(conn, status):
    create_user(conn, "henry.ford", PASSWORD, roles=["dev"])
    if status == "disabled":
        set_status(conn, "henry.ford", "disabled")
    users_before = count(conn, "user")
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("pending", clash="henry.ford", can_provision=True)
    assert count(conn, "user") == users_before, "没建号"
    assert larkbind.binding_for_union(conn, UNION) is None


@pytest.mark.parametrize("status", ["active", "disabled"])
def test_decide_clash_is_case_insensitive_and_carries_the_existing_name(conn, status):
    create_user(conn, "Henry.Ford", PASSWORD, roles=["dev"])
    if status == "disabled":
        set_status(conn, "Henry.Ford", "disabled")
    users_before = count(conn, "user")
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("pending", clash="Henry.Ford", can_provision=True), "clash 是老账号的原名，登录页拿它预填"
    assert count(conn, "user") == users_before and larkbind.binding_for_union(conn, UNION) is None


def test_decide_case_variant_bound_to_another_lark_takes_a_suffix(conn):
    create_user(conn, "Henry.Ford", PASSWORD, roles=["dev"])
    larkbind.bind(conn, "Henry.Ford", "on_someone_else", how="login")
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("provisioned", "henry.ford-2")
    assert get_user(conn, "henry.ford") is None, "不会再造一个和 Henry.Ford 只差大小写的 henry.ford"


def test_decide_prefers_the_unbound_case_variant_as_the_clash(conn):
    create_user(conn, "Henry.Ford", PASSWORD)
    larkbind.bind(conn, "Henry.Ford", "on_someone_else", how="login")
    create_user(conn, "HENRY.FORD", PASSWORD)  # 没绑
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("pending", clash="HENRY.FORD", can_provision=True)
    create_user(conn, "henry.ford", PASSWORD)  # 一字不差的那个也没绑：它排最前
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("pending", clash="henry.ford", can_provision=True)


def test_decide_clash_with_a_bound_account_just_takes_a_suffix(conn):
    create_user(conn, "henry.ford", PASSWORD, roles=["dev"])
    larkbind.bind(conn, "henry.ford", "on_someone_else", how="login")
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("provisioned", "henry.ford-2")
    assert larkbind.binding_for_union(conn, UNION).username == "henry.ford-2"

    # 下一个人又叫 henry.ford：henry.ford、henry.ford-2 都绑过别人了 → henry.ford-3
    out = decide(conn, cfg(), lark_user(union_id="on_third", en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("provisioned", "henry.ford-3")


def test_decide_clash_with_a_bound_account_falls_to_generated_when_suffixes_run_out(conn):
    create_user(conn, "henry.ford", PASSWORD)
    larkbind.bind(conn, "henry.ford", "on_someone_else", how="login")
    for n in range(2, 10):
        create_user(conn, f"henry.ford-{n}", PASSWORD)
    expected = generated_username(conn, UNION)
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("provisioned", expected)


@pytest.mark.parametrize("disabled", [False, True])
def test_provision_race_logs_into_the_one_account(conn, monkeypatch, disabled):
    """两个请求同时给同一个 union_id 开通：后到的撞上绑定，不建第二个号，按「已绑定」处理。"""
    create_user(conn, "zhangsan", PASSWORD, roles=["dev"])
    larkbind.bind(conn, "zhangsan", UNION, how="provision")
    if disabled:
        set_status(conn, "zhangsan", "disabled")
    real = larkbind.binding_for_union
    seen: list[str] = []

    def stale_first(conn_, union_id):
        seen.append(union_id)
        return None if len(seen) == 1 else real(conn_, union_id)

    monkeypatch.setattr(larkbind, "binding_for_union", stale_first)
    users_before = count(conn, "user")
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)

    assert out == (Outcome("no_access", reason="disabled") if disabled else Outcome("login", "zhangsan"))
    assert len(seen) >= 3, "判定先查一次（得到过期的 None），撞约束时 bind 再查，最后重读"
    assert get_user(conn, "henry.ford") is None, "建号的那半步随事务回滚"
    assert count(conn, "user") == users_before
    assert conn.execute("SELECT count(*) FROM user_lark WHERE union_id = ?", (UNION,)).fetchone()[0] == 1
    assert audits(conn, "user_create") == [] and audits(conn, "user_lark_bound") == []
    assert not conn.in_transaction


def test_two_real_connections_racing_for_one_union_id_make_one_account(conn):
    """两条连接同时处理同一个 union_id 的首次登录：一个开通、另一个按「已绑定」登录，库里只有一个号、一条绑定。"""
    db_file = conn.execute("PRAGMA database_list").fetchone()["file"]
    barrier = threading.Barrier(4)
    outcomes: list[Outcome] = []
    errors: list[BaseException] = []

    def worker() -> None:
        c = connect(db_file)
        try:
            barrier.wait(timeout=10)
            outcomes.append(decide(c, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0))
        except BaseException as exc:
            errors.append(exc)
        finally:
            c.close()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert sorted(o.kind for o in outcomes) == ["login", "login", "login", "provisioned"]
    assert {o.username for o in outcomes} == {"henry.ford"}
    assert [r["username"] for r in conn.execute("SELECT username FROM user")] == ["henry.ford"]
    assert conn.execute("SELECT count(*) FROM user_lark WHERE union_id = ?", (UNION,)).fetchone()[0] == 1
    assert len(audits(conn, "user_create")) == 1


def test_decide_retries_when_the_name_is_taken_in_between(conn, monkeypatch):
    """起好名之后、建号之前，有人把这个名字用掉了（没绑定的老账号）：重新判一遍，变成撞名待绑定。"""
    real = lark_login.provision
    calls: list[str] = []

    def sneaky(conn_, cfg_, user, username, *, now=None):
        calls.append(username)
        if len(calls) == 1:
            create_user(conn_, username, PASSWORD)  # 抢先建了同名号
        return real(conn_, cfg_, user, username, now=now)

    monkeypatch.setattr(lark_login, "provision", sneaky)
    out = decide(conn, cfg(), lark_user(en_name="Henry Ford"), session_user=None, now=T0)
    assert out == Outcome("pending", clash="henry.ford", can_provision=True)
    assert calls == ["henry.ford"]
    assert larkbind.binding_for_union(conn, UNION) is None


# ── 开通 ────────────────────────────────────────────────────────────────


def test_provision_refuses_a_name_that_only_differs_in_case(conn):
    create_user(conn, "Henry.Ford", PASSWORD)
    with pytest.raises(ProvisionRefused) as e:
        provision(conn, cfg(), lark_user(), "henry.ford", now=T0)
    assert e.value.reason == "username_taken"
    assert get_user(conn, "henry.ford") is None and larkbind.binding_for_union(conn, UNION) is None


def test_provision_takes_a_pending_too(conn):
    user = lark_user(en_name="Henry Ford")
    pending = pending_for(user, clash="henry.ford")
    assert provision(conn, cfg(provision_roles=("product",)), pending, "henry.ford-2", now=T0) == "henry.ford-2"
    assert get_user(conn, "henry.ford-2").roles == ("product",)
    assert larkbind.binding_for_user(conn, "henry.ford-2").union_id == UNION


def test_provision_refusals_leave_nothing_behind(conn):
    user = lark_user()
    with pytest.raises(ProvisionRefused) as e:
        provision(conn, cfg(provision_roles=("ghost",)), user, "newbie", now=T0)
    assert e.value.reason == "roles_missing"
    assert get_user(conn, "newbie") is None

    create_user(conn, "henry", PASSWORD)
    with pytest.raises(ProvisionRefused) as e:
        provision(conn, cfg(), user, "henry", now=T0)
    assert e.value.reason == "username_taken"
    assert larkbind.binding_for_union(conn, UNION) is None

    create_user(conn, "zhangsan", PASSWORD)
    larkbind.bind(conn, "zhangsan", UNION, how="login")
    with pytest.raises(ProvisionRefused) as e:
        provision(conn, cfg(), user, "newbie", now=T0)
    assert e.value.reason == "already_bound"
    assert get_user(conn, "newbie") is None, "建号随绑定失败一起回滚"
    assert audits(conn, "user_create") == [] and audits(conn, "user_lark_bound") == []
    assert not conn.in_transaction


def test_provision_joins_the_callers_transaction_without_committing_it(conn):
    conn.execute("BEGIN IMMEDIATE")
    provision(conn, cfg(), lark_user(), "newbie", now=T0)
    assert conn.in_transaction, "调用方开的事务不替它提交"
    # 在调用方的事务里失败：只撤销自己写的那几笔，调用方先前写的还在
    create_user(conn, "other", PASSWORD)
    with pytest.raises(ProvisionRefused):
        provision(conn, cfg(), lark_user(), "second", now=T0)
    assert get_user(conn, "second") is None and get_user(conn, "other") is not None
    assert conn.in_transaction
    conn.rollback()
    assert get_user(conn, "newbie") is None and get_user(conn, "other") is None


def test_provision_commits_when_it_opened_the_transaction(conn):
    provision(conn, cfg(), lark_user(), "newbie", now=T0)
    assert not conn.in_transaction
    other = sqlite3.connect(conn.execute("PRAGMA database_list").fetchone()["file"])
    try:
        assert other.execute("SELECT count(*) FROM user_lark").fetchone()[0] == 1, "别的连接看得到：已提交"
    finally:
        other.close()


# ── 绑定 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("how", ["login", "session"])
def test_bind_pending_bound(conn, how):
    create_user(conn, "henry", PASSWORD)
    user = lark_user(name="张三")
    assert bind_pending(conn, "henry", pending_for(user), how=how, now=T0) == "bound"
    binding = larkbind.binding_for_user(conn, "henry")
    assert (binding.union_id, binding.how, binding.lark_name, binding.tenant_key) == (UNION, how, "张三", "t_main")
    assert audits(conn, "user_lark_bound") == [("henry", {"username": "henry", "how": how, "union": "on_abcde"})]


def test_bind_pending_conflicts_do_not_log_a_binding(conn):
    create_user(conn, "henry", PASSWORD)
    create_user(conn, "lisi", PASSWORD)
    create_user(conn, "wang", PASSWORD)
    larkbind.bind(conn, "henry", "on_first", how="login")
    # 账号已经绑了另一个 Lark
    assert bind_pending(conn, "henry", pending_for(lark_user(union_id="on_second")), how="login", now=T0) == "conflict"
    assert larkbind.binding_for_user(conn, "henry").union_id == "on_first"
    assert larkbind.binding_for_union(conn, "on_second") is None
    # 这个 Lark 已经绑了别的账号
    assert bind_pending(conn, "lisi", pending_for(lark_user(union_id="on_first")), how="session", now=T0) == "conflict"
    assert larkbind.binding_for_user(conn, "lisi") is None
    # 同一个账号同一个 Lark 再绑一次也是冲突（已经绑过了）
    assert bind_pending(conn, "henry", pending_for(lark_user(union_id="on_first")), how="login", now=T0) == "conflict"
    assert audits(conn, "user_lark_bound") == []
    assert not conn.in_transaction


def test_bind_pending_for_an_unknown_account_is_not_a_conflict(conn):
    with pytest.raises(sqlite3.IntegrityError):
        bind_pending(conn, "ghost", pending_for(lark_user()), how="login", now=T0)
    assert not conn.in_transaction


# ── 改用老账号 ──────────────────────────────────────────────────────────


@pytest.fixture
def moving(conn):
    """老账号 henry（有密码、没绑 Lark）+ Lark 自助开通出来的新号 zhang.san（带会话和 token）。"""
    create_user(conn, "henry", PASSWORD, roles=["dev"])
    provision(conn, cfg(), lark_user(en_name="Zhang San"), "zhang.san", now=T0)
    auth.create_session(conn, "zhang.san", now=T0)
    auth.issue_api_token(conn, "zhang.san", "laptop", now=T0)
    return conn


def test_move_to_success(moving):
    conn = moving
    assert move_to(conn, "zhang.san", "henry", now=T1) is None

    binding = larkbind.binding_for_user(conn, "henry")
    assert (binding.union_id, binding.how, binding.lark_name, binding.bound_at) == (UNION, "move", "张三", "2026-12-11T11:00:00+08:00")
    assert larkbind.binding_for_user(conn, "zhang.san") is None
    assert get_user(conn, "zhang.san").status == "disabled"
    assert get_user(conn, "henry").status == "active"
    assert conn.execute("SELECT count(*) FROM session WHERE username = 'zhang.san'").fetchone()[0] == 0, "新号的会话被踢"
    assert conn.execute("SELECT revoked FROM api_token WHERE username = 'zhang.san'").fetchone()[0] == 1
    assert audits(conn, "user_lark_moved") == [("henry", {"from": "zhang.san", "to": "henry"})]
    assert audits(conn, "user_status") == [
        ("henry", {"username": "zhang.san", "status": "disabled", "via": "lark_move"})
    ]
    assert not conn.in_transaction
    # 同一个 Lark 再来：绑在老账号上，登录的是老账号
    assert decide(conn, cfg(), lark_user(), session_user=None, now=T1) == Outcome("login", "henry")


@pytest.mark.parametrize("case", ["no_binding", "bound_by_login", "has_password"])
def test_move_to_needs_a_provisioned_passwordless_account(conn, case):
    create_user(conn, "henry", PASSWORD)
    create_user(conn, "fresh", PASSWORD)
    if case == "bound_by_login":
        larkbind.bind(conn, "fresh", UNION, how="login")
        set_password(conn, "fresh", PASSWORD)
    elif case == "has_password":
        provision(conn, cfg(), lark_user(), "fresh2", now=T0)
        set_password(conn, "fresh2", PASSWORD)  # 管理员后来给它重置了密码
    fresh = "fresh2" if case == "has_password" else "fresh"
    with pytest.raises(MoveRefused) as e:
        move_to(conn, fresh, "henry", now=T1)
    assert e.value.reason == "not_provisioned"
    assert get_user(conn, fresh).status == "active"
    assert audits(conn, "user_lark_moved") == [] and audits(conn, "user_status") == []
    assert not conn.in_transaction


def test_move_to_refuses_when_the_old_account_is_already_bound(moving):
    conn = moving
    larkbind.bind(conn, "henry", "on_henry_own", how="login")
    with pytest.raises(MoveRefused) as e:
        move_to(conn, "zhang.san", "henry", now=T1)
    assert e.value.reason == "old_bound"
    assert larkbind.binding_for_user(conn, "zhang.san").union_id == UNION, "绑定还在新号上"
    assert get_user(conn, "zhang.san").status == "active"
    assert conn.execute("SELECT count(*) FROM session WHERE username = 'zhang.san'").fetchone()[0] == 1
    assert audits(conn, "user_lark_moved") == [] and audits(conn, "user_status") == []
    assert not conn.in_transaction


def test_move_to_itself_is_refused(moving):
    with pytest.raises(MoveRefused) as e:
        move_to(moving, "zhang.san", "zhang.san", now=T1)
    assert e.value.reason == "same"
    assert get_user(moving, "zhang.san").status == "active"


@pytest.mark.parametrize("old", ["ghost", "henry"], ids=["nonexistent", "disabled"])
def test_move_to_refuses_an_old_account_that_is_not_active(moving, old):
    conn = moving
    if old == "henry":
        set_status(conn, "henry", "disabled")
    with pytest.raises(MoveRefused) as e:
        move_to(conn, "zhang.san", old, now=T1)
    assert e.value.reason == "old_inactive"
    assert larkbind.binding_for_user(conn, "zhang.san").union_id == UNION, "绑定还在新号上"
    assert larkbind.binding_for_user(conn, old) is None
    assert get_user(conn, "zhang.san").status == "active"
    assert conn.execute("SELECT count(*) FROM session WHERE username = 'zhang.san'").fetchone()[0] == 1
    assert audits(conn, "user_lark_moved") == [] and audits(conn, "user_status") == []
    assert not conn.in_transaction


# ── 解绑 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("by,actor", [("self", "henry"), ("admin", "boss")])
def test_unbind_removes_the_binding_and_logs_who_did_it(conn, by, actor):
    create_user(conn, "henry", PASSWORD)
    larkbind.bind(conn, "henry", UNION, lark_name="张三", how="login")
    gone = lark_login.unbind(conn, "henry", by=by, actor=actor, now=T1)
    assert (gone.username, gone.union_id) == ("henry", UNION)
    assert larkbind.binding_for_user(conn, "henry") is None
    assert audits(conn, "user_lark_unbound") == [(actor, {"username": "henry", "by": by})], "不带 union_id、不带邮箱"
    assert not conn.in_transaction


def test_unbind_without_a_binding_is_a_quiet_none(conn):
    create_user(conn, "henry", PASSWORD)
    assert lark_login.unbind(conn, "henry", by="admin", actor="boss", now=T1) is None
    assert lark_login.unbind(conn, "ghost", by="admin", actor="boss", now=T1) is None
    assert audits(conn, "user_lark_unbound") == []
    assert not conn.in_transaction


def test_unbind_and_its_audit_roll_back_together(conn, monkeypatch):
    create_user(conn, "henry", PASSWORD)
    larkbind.bind(conn, "henry", UNION, how="login")

    def boom(*args, **kwargs):
        raise RuntimeError("audit down")

    monkeypatch.setattr(lark_login.audit, "record", boom)
    with pytest.raises(RuntimeError):
        lark_login.unbind(conn, "henry", by="admin", actor="boss", now=T1)
    assert larkbind.binding_for_user(conn, "henry") is not None, "审计没记上，解绑也不算数"
    assert not conn.in_transaction


# ── 登录方式的摘要 ──────────────────────────────────────────────────────

LOGIN_STORED = {
    "enabled": True,
    "platform": "lark",
    "app_id": "cli_a1b2",
    "tenant_key": "",
    "self_provision": True,
    "provision_roles": ["dev"],
    "read_email": False,
}


def test_session_info_shapes(conn, tmp_path):
    create_user(conn, "henry", PASSWORD)
    off = base(tmp_path, public_url="https://canon.example")
    assert session_info(conn, off, "henry") == {"available": False, "bound": False, "name": None, "has_password": True}

    put(conn, "lark_login", LOGIN_STORED, {"app_secret": "APPSECRETSENTINEL-0001"})
    on = base(tmp_path, public_url="https://canon.example")
    assert session_info(conn, on, "henry") == {"available": True, "bound": False, "name": None, "has_password": True}
    assert session_info(conn, base(tmp_path), "henry")["available"] is False, "没配对外地址：不生效"

    larkbind.bind(conn, "henry", UNION, lark_name="张三", how="session")
    assert session_info(conn, on, "henry") == {"available": True, "bound": True, "name": "张三", "has_password": True}

    provision(conn, cfg(), lark_user(union_id="on_other", name="李四"), "lisi", now=T0)
    assert session_info(conn, on, "lisi") == {"available": True, "bound": True, "name": "李四", "has_password": False}
    assert "APPSECRET" not in json.dumps(session_info(conn, on, "lisi"))
