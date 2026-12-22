"""``canon bots status / ask`` 与 ``serve`` 起不起机器人运行时。

环境一律用 monkeypatch 设：``CANON_SECRET_KEY`` / ``CANON_LARK_BOTS_ENABLED``，并清掉会混进来的 LLM 与 Lark 变量
（开发机上的真配置不许影响结果）。Lark 一律用 ``FakeLarkHttp`` 顶替 ``notify.lark.urllib_request``，不连外网。
"""

import json
import threading
import urllib.request

import pytest
from conftest import ScriptedProvider, _kb_copy, text_turn, tool_turn
from larkbot_helpers import RAW_KEY, SECRET, Q, FakeLarkHttp, base, ensure_role, make_bot
from settings_helpers import LLM_VALUES, put

from canon import cli
from canon.cli import main
from canon.core.db import connect, init_schema
from canon.larkbot import answer, cards, store
from canon.larkbot.runtime import Runtime
from canon.notify import lark

DOC = "crm-库表结构"
ENV_NAMES = (
    "CANON_LLM_PROVIDER", "CANON_LLM_BASE_URL", "CANON_LLM_API_KEY", "CANON_LLM_MODEL", "CANON_LLM_MAX_STEPS",
    "CANON_LLM_CONTEXT_TOKENS", "CANON_LLM_KEEP_RECENT_TOKENS", "CANON_LARK_WEBHOOK", "CANON_LARK_WEBHOOK_SECRET",
    "CANON_LARK_BASE_URL", "CANON_PUBLIC_URL", "CANON_WRITEBACK_ENABLED", "CANON_LARK_BOTS_ENABLED", "CANON_SECRET_KEY",
)


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch):
    """``websockets`` 默认按环境变量 / 系统设置走代理；测试只连 127.0.0.1，不能被带偏。"""
    monkeypatch.setattr(urllib.request, "getproxies", lambda: {})


@pytest.fixture
def env(tmp_path, monkeypatch):
    """隔离配置：不读仓库里的 .env，清掉 LLM / Lark / 机器人的变量；主密钥与总开关由各条测试自己要不要设。"""
    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "no-such.env"))
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)

    def on() -> None:
        monkeypatch.setenv("CANON_SECRET_KEY", RAW_KEY)
        monkeypatch.setenv("CANON_LARK_BOTS_ENABLED", "1")

    return on


@pytest.fixture
def world(tmp_path, mini_kb, env):
    """库（索引好了的 mini_kb）、一个角色 support（只放行 program）、一个启用的机器人「客服助手」。"""
    kb, db = _kb_copy(tmp_path, mini_kb), tmp_path / "s.db"
    assert main(["--kb-root", str(kb), "--db", str(db), "index"]) == 0
    b = base(tmp_path, kb_root=kb, db_path=db)
    conn = connect(db)
    init_schema(conn)
    ensure_role(conn, "support", ["program"])
    bot = make_bot(conn, b)

    class World:
        pass

    w = World()
    w.kb, w.db, w.base, w.conn, w.bot = kb, db, b, conn, bot
    w.cli = lambda *args: main(["--kb-root", str(kb), "--db", str(db), *args])
    try:
        yield w
    finally:
        conn.close()


@pytest.fixture
def lark_http(monkeypatch):
    http = FakeLarkHttp()
    monkeypatch.setattr(lark, "urllib_request", http)
    return http


# ── status ──


def test_status_lists_bots_without_secrets_and_says_what_is_missing(world, env, capsys):
    env()
    ensure_role(world.conn, "temp", ["llm"])
    second = make_bot(world.conn, world.base, "停用的", roles=("support", "temp"), app_id="cli_test0002")
    store.update_bot(world.conn, world.base, second.id, enabled=False, actor="t")
    third = make_bot(world.conn, world.base, "坏密钥", app_id="cli_test0003")
    world.conn.execute("DELETE FROM role WHERE name = 'temp'")                 # 绕过接口删角色：机器人上还挂着
    world.conn.execute("UPDATE bot SET secret_enc = 'v1:garbage' WHERE id = ?", (third.id,))
    capsys.readouterr()
    assert world.cli("bots", "status") == 0
    out = capsys.readouterr().out
    first_line = out.splitlines()[0]
    assert first_line.startswith("Lark 机器人：没生效（缺 问答模型") , "第一行是横幅"
    rows = {name: ln for ln in out.splitlines()[1:] for name in ("客服助手", "停用的", "坏密钥") if ln.startswith(name)}
    assert set(rows) == {"客服助手", "停用的", "坏密钥"}
    assert "lark" in rows["客服助手"] and "cli_test0001" in rows["客服助手"] and "support" in rows["客服助手"]
    assert "启用" in rows["客服助手"] and "停用" not in rows["客服助手"] and "Secret 可用" in rows["客服助手"]
    assert "停用" in rows["停用的"] and "temp（已删）" in rows["停用的"], "已删的角色标出来"
    assert "Secret 解不开" in rows["坏密钥"]
    assert "SENTINEL" not in out and SECRET not in out and "v1:garbage" not in out, "不印 Secret，也不印密文"


def test_status_check_exits_1_when_a_credential_is_refused(world, env, capsys, lark_http):
    env()
    make_bot(world.conn, world.base, "第二个", app_id="cli_test0002")
    lark_http.fail("tenant_access_token", 10003, "invalid param", times=1)     # 第一个取 token 就被拒
    capsys.readouterr()
    assert world.cli("bots", "status", "--check") == 1
    out = capsys.readouterr().out
    rows = {ln.split()[0]: ln for ln in out.splitlines()[1:]}
    assert "10003" in rows["客服助手"] and "凭据有效" not in rows["客服助手"], "Lark 给的原因照印"
    assert "凭据有效" in rows["第二个"]
    assert "SENTINEL" not in out
    assert lark_http.token_requests == 2
    capsys.readouterr()
    assert world.cli("bots", "status", "--check") == 0, "都通过：退出码 0"
    assert capsys.readouterr().out.count("凭据有效") == 2


def test_status_check_counts_an_unreadable_secret_as_a_failure(world, env, capsys, lark_http):
    env()
    world.conn.execute("UPDATE bot SET secret_enc = 'v1:garbage' WHERE id = ?", (world.bot.id,))
    assert world.cli("bots", "status", "--check") == 1
    assert "解不开" in capsys.readouterr().out and lark_http.token_requests == 0, "没有 Secret 可用：不去问 Lark"


def test_status_blames_the_missing_master_key_not_the_secret(world, capsys, lark_http):
    """没配主密钥时每个机器人的 Secret 都解不开，但真正的原因是缺主密钥：别让人去重填 Secret。"""
    assert world.cli("bots", "status") == 0                                   # env 夹具清掉了 CANON_SECRET_KEY，这里不设
    out = capsys.readouterr().out
    row = next(ln for ln in out.splitlines()[1:] if ln.startswith("客服助手"))
    assert "缺主密钥" in row and "解不开" not in row
    assert world.cli("bots", "status", "--check") == 1
    out = capsys.readouterr().out
    row = next(ln for ln in out.splitlines()[1:] if ln.startswith("客服助手"))
    assert "凭据没法验：缺主密钥" in row and "解不开" not in row
    assert lark_http.token_requests == 0 and "SENTINEL" not in out and SECRET not in out


def test_status_banner_alone_without_bots(tmp_path, mini_kb, env, capsys):
    assert main(["--kb-root", str(mini_kb), "--db", str(tmp_path / "e.db"), "bots", "status"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 1 and out[0].startswith("Lark 机器人：没生效（缺 「机器人问答」开关")


# ── ask ──


def test_ask_prints_a_card_as_json(world, env, capsys, monkeypatch, lark_http):
    env()
    monkeypatch.setattr(cli, "_PROVIDER", ScriptedProvider(tool_turn("get_doc", {"basename": DOC}), text_turn(f"客户表有三个字段 [[{DOC}]]")))
    capsys.readouterr()
    assert world.cli("bots", "ask", "--bot", "客服助手", "--text", Q) == 0
    out = capsys.readouterr().out
    card = json.loads(out)
    assert "客户表有三个字段" in cards.texts(card) and DOC in cards.texts(card)
    assert "客户表有三个字段" in out and "\\u" not in out, "ensure_ascii=False"
    assert out.startswith("{\n ") , "indent=1"
    assert lark_http.raw == [], "不连 Lark"
    assert "本群所有成员可见" not in out
    monkeypatch.setattr(cli, "_PROVIDER", ScriptedProvider(text_turn("好的")))
    assert world.cli("bots", "ask", "--bot", "客服助手", "--text", Q, "--group") == 0
    assert "本群所有成员可见" in cards.texts(json.loads(capsys.readouterr().out))


def test_ask_unknown_bot_exits_1(world, env, capsys):
    env()
    capsys.readouterr()
    assert world.cli("bots", "ask", "--bot", "不存在", "--text", Q) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "不存在" in captured.err and len(captured.err.strip().splitlines()) == 1
    assert "QSENTINEL" not in captured.err


def test_ask_without_a_scope_or_a_model_exits_1_with_one_sentence(world, env, capsys, monkeypatch):
    env()
    capsys.readouterr()
    assert world.cli("bots", "ask", "--bot", "客服助手", "--text", Q) == 1, "没配模型（环境变量与后台设置里都没有）"
    err = capsys.readouterr().err
    assert "模型" in err and len(err.strip().splitlines()) == 1
    put(world.conn, "llm", LLM_VALUES, {"api_key": "sk-DBKEYSENTINEL0002"}, raw_key=RAW_KEY)   # 模型只在后台设置里
    world.conn.execute("DELETE FROM role WHERE name = 'support'")
    monkeypatch.setattr(cli, "_PROVIDER", ScriptedProvider(text_turn("不该走到这里")))
    assert world.cli("bots", "ask", "--bot", "客服助手", "--text", Q) == 1
    err = capsys.readouterr().err
    assert "可见范围" in err and len(err.strip().splitlines()) == 1


def test_ask_takes_the_model_from_the_admin_settings(world, env, capsys, monkeypatch):
    """生产里模型只存在后台设置里：不能拿环境变量（base.llm）判断「配没配模型」。"""
    env()
    put(world.conn, "llm", LLM_VALUES, {"api_key": "sk-DBKEYSENTINEL0002"}, raw_key=RAW_KEY)
    seen = {}
    def fake(settings, **kw):
        seen["model"] = settings.model
        return ScriptedProvider(text_turn("好的"))
    monkeypatch.setattr(answer, "provider_for", fake)
    assert world.cli("bots", "ask", "--bot", "客服助手", "--text", Q) == 0
    assert seen == {"model": "deepseek-chat"} and "好的" in cards.texts(json.loads(capsys.readouterr().out))


# ── serve ──


def _serve(world_or_tmp, mini_kb, monkeypatch, capsys):
    """真走 ``cmd_serve`` 到印横幅（uvicorn.run 换成空函数、只留下 app）。回 (app, stderr)。"""
    import uvicorn

    from canon.writeback import worker as W

    seen = {}
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: seen.update(app=app))
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: (None, None))
    capsys.readouterr()
    assert main(["--kb-root", str(mini_kb), "--db", str(world_or_tmp / "s.db"), "serve"]) == 0
    return seen["app"], capsys.readouterr().err


def larkbot_threads():
    return [t.name for t in threading.enumerate() if t.name.startswith("larkbot-")]


def test_serve_wires_the_runtime_only_when_runnable(tmp_path, mini_kb, env, capsys, monkeypatch, lark_http):
    # 总开关关着、一个机器人也没建过：不起，也什么都不说（没用过这个功能的站，启动输出不变）
    app, err = _serve(tmp_path, mini_kb, monkeypatch, capsys)
    assert app.state.larkbot is None and "Lark" not in err
    monkeypatch.setenv("CANON_LARK_BOTS_ENABLED", "1")
    # 开了、主密钥有了、哪里都没配模型：起（连接照常），横幅说缺问答模型
    monkeypatch.setenv("CANON_SECRET_KEY", RAW_KEY)
    app, err = _serve(tmp_path, mini_kb, monkeypatch, capsys)
    assert isinstance(app.state.larkbot, Runtime) and "Lark 机器人：没生效（缺 问答模型）" in err
    assert larkbot_threads() == [], "serve 收尾时运行时停掉了"
    # 模型只存在后台设置里（环境变量没有）+ 一个启用的机器人：起，横幅用叠加后的配置——已生效、带机器人名
    kb = _kb_copy(tmp_path, mini_kb)
    conn = connect(tmp_path / "s.db")
    init_schema(conn)
    ensure_role(conn, "support", ["program"])
    make_bot(conn, base(tmp_path, kb_root=kb, db_path=tmp_path / "s.db"))
    put(conn, "llm", LLM_VALUES, {"api_key": "sk-DBKEYSENTINEL0002"}, raw_key=RAW_KEY)
    conn.close()
    lark_http.ws_url = "ws://127.0.0.1:1/x?device_id=d&service_id=1"           # 连不上：只看接线，不看连接
    app, err = _serve(tmp_path, mini_kb, monkeypatch, capsys)
    assert isinstance(app.state.larkbot, Runtime) and "Lark 机器人：已生效，启用 1 个（客服助手）" in err
    assert "SENTINEL" not in err
    assert larkbot_threads() == [], "serve 收尾时 rt.stop() 了"
    # 开关又关了、机器人还在库里：不起，横幅说缺「机器人问答」开关
    monkeypatch.delenv("CANON_LARK_BOTS_ENABLED")
    app, err = _serve(tmp_path, mini_kb, monkeypatch, capsys)
    assert app.state.larkbot is None and "Lark 机器人：没生效（缺 「机器人问答」开关（系统设置里打开）" in err
    assert larkbot_threads() == []


def test_serve_hooks_apply_and_stops_whatever_runtime_is_current(tmp_path, mini_kb, env, capsys, monkeypatch, lark_http):
    """开关在环境变量里关着：启动时不起；跑着的时候后台打开开关、设置接口调钩子 → 起来；收尾时停掉的是当下挂着的那个。"""
    import uvicorn

    from canon.writeback import worker as W

    monkeypatch.setenv("CANON_SECRET_KEY", RAW_KEY)
    seen = {}

    def run(app, **kw):                                # 「服务跑着」的这一段：存开关、调钩子
        seen["before"] = app.state.larkbot
        conn = connect(tmp_path / "s.db")
        put(conn, "bots", {"enabled": True, "stream": True, "max_steps": 16})
        conn.close()
        seen["after"] = app.state.larkbot_apply()
        seen["threads"] = larkbot_threads()

    monkeypatch.setattr(uvicorn, "run", run)
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: (None, None))
    assert main(["--kb-root", str(mini_kb), "--db", str(tmp_path / "s.db"), "serve"]) == 0
    assert seen["before"] is None and isinstance(seen["after"], Runtime) and "larkbot-loop" in seen["threads"]
    assert larkbot_threads() == [], "收尾时停掉的是后来起的那个"
