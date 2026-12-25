import json
import os
import subprocess
import sys
import zipfile

import pytest

from canon.core.audit import recent
from canon.cli import main
from canon.core.db import connect


def test_index_then_stats(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    assert main(["--kb-root", str(mini_kb), "--db", str(db), "index"]) == 0
    assert "9 篇" in capsys.readouterr().out
    assert main(["--kb-root", str(mini_kb), "--db", str(db), "stats"]) == 0
    out = capsys.readouterr().out
    assert "文档          9" in out
    assert "附件          1" in out


def test_search_command_prints_hits(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    assert main(["--kb-root", str(mini_kb), "--db", str(db), "search", "库表结构"]) == 0
    assert "crm-库表结构" in capsys.readouterr().out


def test_search_json_output_carries_provenance(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    main(
        [
            "--kb-root",
            str(mini_kb),
            "--db",
            str(db),
            "search",
            "库表结构",
            "--zone",
            "program/databases",
            "--json",
        ]
    )
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["basename"] == "crm-库表结构"
    assert payload[0]["provenance"]["layer"] == "kb"
    assert payload[0]["provenance"]["verified"] is False
    assert payload[0]["provenance"]["path"] == "program/databases/crm-库表结构.md"


def test_health_reports_all_three_sections(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    main(["--kb-root", str(mini_kb), "--db", str(db), "health"])
    out = capsys.readouterr().out
    assert "断链 1 处" in out
    assert "frontmatter 问题" in out
    assert "超过 90 天没有核对" in out


def test_export_command_writes_a_zip_and_an_audit_row(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    dest = tmp_path / "out" / "kb.zip"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    assert main(["--kb-root", str(mini_kb), "--db", str(db), "export", str(dest)]) == 0
    assert "已导出 9 篇" in capsys.readouterr().out
    with zipfile.ZipFile(dest) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["user"] == "cli"
    assert manifest["doc_count"] == 9
    conn = connect(db)
    assert len(recent(conn, action="export")) == 1
    conn.close()


def test_export_command_honours_dir_filter(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    dest = tmp_path / "kb.zip"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    main(
        [
            "--kb-root",
            str(mini_kb),
            "--db",
            str(db),
            "export",
            str(dest),
            "--dir",
            "llm/services",
        ]
    )
    with zipfile.ZipFile(dest) as zf:
        assert set(zf.namelist()) == {"manifest.json", "llm/services/crm.md"}


# ── MCP token ────────────────────────────────────────────────────


def _cli(mini_kb, db, *args):
    return main(["--kb-root", str(mini_kb), "--db", str(db), *args])


def test_token_cli_issues_lists_and_revokes(tmp_path, mini_kb, capsys):
    from canon.identity.auth import MAX_API_TOKENS, token_hash

    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    capsys.readouterr()

    assert _cli(mini_kb, db, "user", "token", "henry", "--name", "laptop") == 0
    plain = capsys.readouterr().out.rsplit("：", 1)[1].strip()

    assert _cli(mini_kb, db, "user", "token", "henry", "--list") == 0
    out = capsys.readouterr().out
    assert "laptop" in out and f"1/{MAX_API_TOKENS} 个有效" in out

    assert _cli(mini_kb, db, "user", "token", "--revoke", token_hash(plain)) == 0
    capsys.readouterr()

    assert _cli(mini_kb, db, "user", "token", "henry", "--list") == 0
    out = capsys.readouterr().out
    assert "laptop" not in out, "吊销掉的默认不列"
    assert f"0/{MAX_API_TOKENS} 个有效" in out

    assert _cli(mini_kb, db, "user", "token", "henry", "--list", "--all") == 0
    assert "laptop" in capsys.readouterr().out, "--all 是逃生口"


def test_token_cli_refuses_the_sixth(tmp_path, mini_kb, capsys):
    from canon.identity.auth import MAX_API_TOKENS

    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    for i in range(MAX_API_TOKENS):
        assert _cli(mini_kb, db, "user", "token", "henry", "--name", f"t{i}") == 0
    capsys.readouterr()
    assert _cli(mini_kb, db, "user", "token", "henry", "--name", "nope") == 1
    assert str(MAX_API_TOKENS) in capsys.readouterr().err


def test_revoking_an_unknown_hash_is_an_error(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    capsys.readouterr()
    assert _cli(mini_kb, db, "user", "token", "--revoke", "deadbeef") == 1
    assert "没有这个 token_hash" in capsys.readouterr().err


def test_a_token_is_revoked_by_the_prefix_the_list_shows(tmp_path, mini_kb, capsys):
    """列表里显示多少，照抄多少就能吊销——命令行没有别的地方看得到完整的哈希。"""
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    for name in ("laptop", "desktop"):
        _cli(mini_kb, db, "user", "token", "henry", "--name", name)
    capsys.readouterr()
    _cli(mini_kb, db, "user", "token", "henry", "--list")
    shown = next(line.split()[0] for line in capsys.readouterr().out.splitlines() if "laptop" in line)

    assert _cli(mini_kb, db, "user", "token", "--revoke", shown) == 0
    said = capsys.readouterr().out
    assert "henry" in said and "laptop" in said, "吊销的是谁的哪一枚要说出来，吊错了当场就看得见"
    _cli(mini_kb, db, "user", "token", "henry", "--list")
    out = capsys.readouterr().out
    assert "laptop" not in out and "desktop" in out


def test_an_ambiguous_token_prefix_revokes_nothing(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    conn = connect(db)
    conn.executemany(
        "INSERT INTO api_token (token_hash, username, name, created_at) VALUES (?, 'henry', ?, '2026-01-01T00:00:00+08:00')",
        [("abcd0000" + "1" * 56, "一"), ("abcd0000" + "2" * 56, "二")],
    )
    capsys.readouterr()
    assert _cli(mini_kb, db, "user", "token", "--revoke", "abcd0000") == 1
    assert "多给几位" in capsys.readouterr().err
    assert _cli(mini_kb, db, "user", "token", "--revoke", "abcd000") == 1, "少于 8 位多半是没抄全，不去猜"
    assert "8 位" in capsys.readouterr().err
    assert _cli(mini_kb, db, "user", "token", "--revoke", "") == 1, "空串不能当成「没写 --revoke」去签一枚新的"
    assert conn.execute("SELECT count(*) FROM api_token WHERE revoked = 0").fetchone()[0] == 2
    conn.close()


@pytest.mark.parametrize(
    ("args", "said"),
    [
        (["add", "alice", "--role", "edtor"], "edtor"),
        (["add", "  "], "username"),
        (["role", "henry", "--role", "edtor"], "edtor"),
        (["role", "nosuch", "--role", "dev"], "nosuch"),
        (["passwd", "nosuch"], "nosuch"),
        (["disable", "nosuch"], "nosuch"),
        (["token", "nosuch"], "nosuch"),
    ],
)
def test_user_command_mistakes_are_one_line_not_a_traceback(tmp_path, mini_kb, capsys, args, said):
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "henry", "--password", "pw-123456", "--role", "admin")
    capsys.readouterr()
    assert _cli(mini_kb, db, "user", *args) == 1
    out, err = capsys.readouterr()
    assert out == "" and len(err.splitlines()) == 1 and said in err


def test_a_mistyped_role_can_be_corrected_by_running_add_again(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    assert _cli(mini_kb, db, "user", "add", "alice", "--role", "edtor") == 1
    assert _cli(mini_kb, db, "user", "add", "alice", "--role", "dev") == 0
    assert "初始密码" in capsys.readouterr().out


@pytest.mark.parametrize("extra, encoding, shown", [((), "gbk", "?未核实"), (("--json",), "utf-8", "库表结构")])
def test_output_survives_a_code_page_that_lacks_a_character(tmp_path, mini_kb, extra, encoding, shown):
    """中文 Windows 上输出接管道时按 GBK 编码，编不了 ⚠，整条命令就崩了。

    给人看的仍按系统编码，否则接管道的中文会变乱码，编不了的字符换成 ?；给程序读的 JSON 固定 UTF-8。
    """
    db = tmp_path / "i.db"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    proc = subprocess.run(
        [sys.executable, "-m", "canon.cli", "--kb-root", str(mini_kb), "--db", str(db), "search", "库表结构", *extra],
        capture_output=True,
        env={**os.environ, "PYTHONUTF8": "0", "PYTHONIOENCODING": "gbk"},
    )
    assert proc.returncode == 0, proc.stderr.decode("gbk", "replace")
    assert shown in proc.stdout.decode(encoding)


def test_tool_command_coerces_boolean_arguments(tmp_path, mini_kb, capsys, monkeypatch):
    """--arg 全是字符串，而 "false" 是真值——布尔参数必须先还原成布尔。"""
    db = tmp_path / "i.db"
    # 夹具的文档都只有几百字节，默认 16 KB 预算下大纲只有一条（会被省掉），
    # 把预算调小才看得出开关有没有生效
    monkeypatch.setenv("CANON_OUTLINE_BUDGET", "120")
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    base = [
        "--kb-root", str(mini_kb), "--db", str(db),
        "tool", "search_kb", "--arg", "query=库表结构",
    ]
    assert main(base + ["--arg", "outline=false"]) == 0
    off = json.loads(capsys.readouterr().out)
    assert all("outline" not in h for h in off["results"]), "关着却给了目录"
    assert main(base + ["--arg", "outline=true"]) == 0
    on = json.loads(capsys.readouterr().out)
    assert any("outline" in h for h in on["results"]), "打开了却没有目录"


def test_tool_command_coerces_integer_arguments(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    main(["--kb-root", str(mini_kb), "--db", str(db), "index"])
    capsys.readouterr()
    assert (
        main(
            [
                "--kb-root", str(mini_kb), "--db", str(db),
                "tool", "search_kb", "--arg", "query=crm", "--arg", "limit=2",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["count"] <= 2


def test_token_cli_can_issue_a_writable_token_only_for_a_writer(tmp_path, mini_kb, capsys):
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "user", "add", "petra", "--password", "pw-123456", "--role", "product")
    _cli(mini_kb, db, "user", "add", "lisi", "--password", "pw-123456", "--role", "dev")
    _cli(mini_kb, db, "role", "write-set", "dev", "--dir", "program")
    capsys.readouterr()

    assert _cli(mini_kb, db, "user", "token", "petra", "--write") == 1
    assert "写权限" in capsys.readouterr().err

    assert _cli(mini_kb, db, "user", "token", "lisi", "--name", "rw", "--write") == 0
    out = capsys.readouterr().out
    assert "可写" in out and "只显示这一次" in out

    assert _cli(mini_kb, db, "user", "token", "lisi", "--list") == 0
    assert "可写" in capsys.readouterr().out


def test_serve_starts_the_backup_thread_only_when_configured(tmp_path, mini_kb, monkeypatch):
    import uvicorn

    from canon import cli
    from canon.core import backup

    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: None)
    monkeypatch.setattr(backup, "start_backup_thread", lambda settings, **kw: started.append(settings.backup_dir))
    args = ["--kb-root", str(mini_kb), "--db", str(tmp_path / "x.db"), "serve"]
    monkeypatch.delenv("CANON_BACKUP_DIR", raising=False)
    assert cli.main(args) == 0 and started == []
    monkeypatch.setenv("CANON_BACKUP_DIR", str(tmp_path / "bk"))
    assert cli.main(args) == 0 and started == [tmp_path / "bk"]


def test_role_set_on_an_unknown_role_says_which_roles_exist(tmp_path, mini_kb, capsys):
    """以前这里引用了一个没导入的名字，报的是 NameError 的堆栈而不是这句提示。"""
    db = tmp_path / "i.db"
    _cli(mini_kb, db, "role", "add", "auditor", "--dir", "program")
    capsys.readouterr()

    assert _cli(mini_kb, db, "role", "set", "nobody", "--dir", "program") == 1

    err = capsys.readouterr().err
    assert "未知角色：nobody" in err
    assert "admin" in err and "auditor" in err, "可选的角色按库里现有的列，含自建的"


# ── Lark 通知：canon notify test / list / retry，serve 启动自检 ────────────────
HOOK = "https://open.larksuite.com/open-apis/bot/v2/hook/SECRET-TOKEN"


class _Net:
    """替掉 ``lark.urllib_transport``：命令行没有注入点，真实传输函数是模块级的默认值。"""

    def __init__(self, hook=(200, b'{"code":0,"msg":"success"}')):
        self.calls = []
        self.hook = hook

    def __call__(self, url, headers, body, timeout):
        self.calls.append((url, body))
        if url.endswith("/tenant_access_token/internal"):
            return 200, b'{"code":0,"tenant_access_token":"t-1","expire":7200}'
        return self.hook if "/bot/v2/hook/" in url else (200, b'{"code":0,"msg":"ok"}')


@pytest.fixture
def lark_env(tmp_path, monkeypatch):
    """隔离配置：不读仓库里的 .env，清掉所有 Lark 变量（含已下线的），传输函数换成假的。"""
    from canon.notify import lark

    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "no-such.env"))
    for name in (
        "CANON_LARK_WEBHOOK",
        "CANON_LARK_WEBHOOK_SECRET",
        "CANON_LARK_ADMIN_WEBHOOK",
        "CANON_LARK_ADMIN_WEBHOOK_SECRET",
        "CANON_LARK_APP_ID",
        "CANON_LARK_APP_SECRET",
        "CANON_LARK_BASE_URL",
        "CANON_PUBLIC_URL",
        "CANON_WRITEBACK_ENABLED",
    ):
        monkeypatch.delenv(name, raising=False)
    net = _Net()
    monkeypatch.setattr(lark, "urllib_transport", net)
    return net


def test_notify_test_group_sends_and_says_so(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    monkeypatch.setenv("CANON_LARK_WEBHOOK", HOOK)
    assert _cli(mini_kb, tmp_path / "i.db", "notify", "test") == 0
    assert capsys.readouterr().out.strip() == "已发送"
    [(url, body)] = lark_env.calls
    assert url == HOOK and "测试消息".encode("utf-8") in body


def test_notify_test_from_the_command_line_says_so_on_the_card(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    """测试消息不能匿名：命令行触发的，卡片上要写「由 cli 触发」（deliver.send_test 的 actor）。"""
    from canon.notify import deliver

    monkeypatch.setenv("CANON_LARK_WEBHOOK", HOOK)
    seen = []
    monkeypatch.setattr(deliver, "send_test", lambda *a, **kw: seen.append((a[1:], kw)))
    assert _cli(mini_kb, tmp_path / "i.db", "notify", "test") == 0
    [(args, kwargs)] = seen
    assert args == (), "没有「往哪个通道发」可选了：只有通知机器人"
    assert kwargs == {"actor": "cli"}
    assert lark_env.calls == [], "send_test 被替掉了，不会真发"


def test_notify_test_failure_prints_the_reason_to_stderr_without_the_url(
    tmp_path, mini_kb, capsys, monkeypatch, lark_env
):
    monkeypatch.setenv("CANON_LARK_WEBHOOK", HOOK)
    lark_env.hook = (200, b'{"code":19021,"msg":"sign match fail"}')
    assert _cli(mini_kb, tmp_path / "i.db", "notify", "test") == 1
    out = capsys.readouterr()
    assert "19021" in out.err and "SECRET-TOKEN" not in out.err + out.out and out.out == ""


def test_notify_test_without_the_group_bot_exits_1(tmp_path, mini_kb, capsys, lark_env):
    assert _cli(mini_kb, tmp_path / "i.db", "notify", "test") == 1
    err = capsys.readouterr().err
    assert "通知机器人没配" in err and lark_env.calls == []
    assert "在「系统设置」里配通知机器人" in err


@pytest.mark.parametrize("extra", [["--channel", "group"], ["--channel", "dm", "--to", "lisi"], ["--to", "lisi"]])
def test_notify_test_no_longer_takes_a_channel_or_a_recipient(tmp_path, mini_kb, capsys, monkeypatch, lark_env, extra):
    """私信与管理员群都没了：--channel / --to 两个选项删了，传了就是用法错误（退出码 2），什么也不发。"""
    monkeypatch.setenv("CANON_LARK_WEBHOOK", HOOK)
    with pytest.raises(SystemExit) as exc:
        _cli(mini_kb, tmp_path / "i.db", "notify", "test", *extra)
    assert exc.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err
    assert lark_env.calls == []


def _seed_notifications(db):
    from canon.core.db import init_schema
    from canon.notify import outbox

    conn = connect(db)
    init_schema(conn)
    ids = {}
    for name, kind, channel, recipient in (
        ("pending", "contribution_pending", "group", ""),
        ("failed", "proposal_pending", "group", ""),
        ("sent", "digest", "group", ""),
        # kind 不在名单里的行（比如换了版本）也要列得出来
        ("skipped", "contribution_todo", "group", ""),
    ):
        nid = outbox.enqueue(
            conn,
            channel=channel,
            kind=kind,
            subject_kind="contribution",
            subject_id=7,
            payload={},
            dedup_key=name,
            recipient=recipient,
            skip="状态已变" if name == "skipped" else None,
        )
        ids[name] = nid
        if name == "failed":
            for _ in range(5):
                outbox.mark_error(conn, nid, "Lark 返回 19021：sign match fail")
        if name == "sent":
            outbox.mark_sent(conn, nid)
    conn.close()
    return ids


def test_notify_list_prints_one_line_per_row_newest_first(tmp_path, mini_kb, capsys, lark_env):
    db = tmp_path / "i.db"
    ids = _seed_notifications(db)
    assert _cli(mini_kb, db, "notify", "list") == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 4
    assert [int(line.split()[0]) for line in lines] == sorted(ids.values(), reverse=True)
    failed = next(line for line in lines if line.split()[0] == str(ids["failed"]))
    fields = failed.split()
    assert fields[1:3] == ["failed", "group"] and "-" in fields, "没有收件人印 -"
    assert "新提案待审" in failed, "kind 印中文名"
    assert "5" in fields, "尝试次数"
    assert "19021" in failed, "最后是错误原因"
    unknown = next(line for line in lines if line.split()[0] == str(ids["skipped"]))
    assert "contribution_todo" in unknown and "状态已变" in unknown, "不认得的 kind 印原名"

    assert _cli(mini_kb, db, "notify", "list", "--status", "failed") == 0
    only = capsys.readouterr().out.strip().splitlines()
    assert len(only) == 1 and only[0].split()[0] == str(ids["failed"])
    assert _cli(mini_kb, db, "notify", "list", "--limit", "2") == 0
    assert len(capsys.readouterr().out.strip().splitlines()) == 2


def test_notify_list_on_an_empty_queue(tmp_path, mini_kb, capsys, lark_env):
    assert _cli(mini_kb, tmp_path / "i.db", "notify", "list") == 0
    assert "没有" in capsys.readouterr().out


def test_notify_retry_requeues_a_failed_row_and_unknown_ids_exit_1(tmp_path, mini_kb, capsys, lark_env):
    from canon.notify import outbox

    db = tmp_path / "i.db"
    ids = _seed_notifications(db)
    assert _cli(mini_kb, db, "notify", "retry", str(ids["failed"])) == 0
    assert str(ids["failed"]) in capsys.readouterr().out
    conn = connect(db)
    row = outbox.get(conn, ids["failed"])
    conn.close()
    assert (row.status, row.attempts, row.error) == ("pending", 0, None)

    assert _cli(mini_kb, db, "notify", "retry", "9999") == 1
    assert "9999" in capsys.readouterr().err
    assert _cli(mini_kb, db, "notify", "retry", str(ids["sent"])) == 1, "发出去的不能重发"
    assert capsys.readouterr().err


def _serve_banner(tmp_path, mini_kb, monkeypatch, capsys, **env):
    import uvicorn

    from canon import cli
    from canon.writeback import worker as W

    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: (None, None))
    capsys.readouterr()
    assert cli.main(["--kb-root", str(mini_kb), "--db", str(tmp_path / "s.db"), "serve"]) == 0
    return capsys.readouterr().err


def test_serve_says_the_group_bot_is_live(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    err = _serve_banner(
        tmp_path,
        mini_kb,
        monkeypatch,
        capsys,
        CANON_WRITEBACK_ENABLED="1",
        CANON_PUBLIC_URL="https://canon.example",
        CANON_LARK_WEBHOOK=HOOK,
    )
    assert "Lark 通知已启用：通知机器人 ✓" in err
    assert "管理员群" not in err and "私信" not in err
    assert "SECRET-TOKEN" not in err


def test_serve_warns_when_lark_is_configured_but_not_in_effect(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys, CANON_WRITEBACK_ENABLED="1", CANON_LARK_WEBHOOK=HOOK
    )
    assert "⚠ Lark 通知没有生效：缺 CANON_PUBLIC_URL" in err
    assert "已启用" not in err and "SECRET-TOKEN" not in err


def test_serve_says_nothing_about_lark_when_it_is_not_configured(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys, CANON_WRITEBACK_ENABLED="1", CANON_PUBLIC_URL="https://canon.example"
    )
    assert "Lark" not in err
    assert "写回 worker 已启动" in err


def test_serve_warns_about_lark_even_when_writeback_is_off(tmp_path, mini_kb, capsys, monkeypatch, lark_env):
    """配了 Lark、地址也有，只是写回没开（通知只覆盖写回事件）：以前启动自检整段挂在「写回开着」的分支里，
    管理员一点提示都看不到，只会觉得「我明明配了」。"""
    err = _serve_banner(
        tmp_path, mini_kb, monkeypatch, capsys, CANON_PUBLIC_URL="https://canon.example", CANON_LARK_WEBHOOK=HOOK
    )
    assert "⚠ Lark 通知没有生效：缺 写回未开启" in err
    assert "已启用" not in err and "SECRET-TOKEN" not in err
    assert "写回 worker 已启动" not in err, "写回没开：worker 照旧不起"


def test_serve_lists_everything_missing_when_writeback_is_off_and_there_is_no_public_url(
    tmp_path, mini_kb, capsys, monkeypatch, lark_env
):
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys, CANON_LARK_WEBHOOK=HOOK)
    assert "⚠ Lark 通知没有生效：缺 写回未开启、CANON_PUBLIC_URL" in err


def test_serve_without_lark_and_without_writeback_says_nothing_about_lark(
    tmp_path, mini_kb, capsys, monkeypatch, lark_env
):
    err = _serve_banner(tmp_path, mini_kb, monkeypatch, capsys, CANON_PUBLIC_URL="https://canon.example")
    assert "Lark" not in err


def test_serve_hands_the_base_settings_to_the_app_and_the_worker(tmp_path, mini_kb, monkeypatch, capsys, lark_env):
    """第 12 条：后台接管过的组，serve 也不能把叠加后的快照当成底。"""
    import uvicorn
    from canon import cli
    from canon.core import appconfig, secretbox
    from canon.core.db import connect, init_schema
    from canon.writeback import worker as W

    db, seen = tmp_path / "s.db", {}
    for name, value in {"CANON_LLM_API_KEY": "sk-ENVKEYSENTINEL0001", "CANON_LLM_MODEL": "m-env",
                        "CANON_SECRET_KEY": secretbox.generate_key(), "CANON_WRITEBACK_ENABLED": "1"}.items():
        monkeypatch.setenv(name, value)
    args = ["--kb-root", str(mini_kb), "--db", str(db)]
    base = cli._settings(cli.build_parser().parse_args([*args, "stats"]))
    conn = connect(db); init_schema(conn)
    appconfig.save(conn, base, appconfig.plan_save(conn, base, "llm", {
        "provider": "openai", "base_url": "", "model": "m-backend", "max_steps": 25, "context_tokens": 0,
        "keep_recent_tokens": 16000}, {}), actor="henry")
    conn.close()
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: seen.update(app=app))
    monkeypatch.setattr(W, "start_background", lambda settings, **kw: seen.update(worker=settings) or (None, None))
    assert cli.main([*args, "serve"]) == 0
    assert seen["app"].state.settings.llm.model == "m-env" and seen["worker"].llm.model == "m-env"
    settings, conn = cli._open(cli.build_parser().parse_args([*args, "stats"]))
    conn.close()
    assert settings.llm.model == "m-backend", "别的命令行与服务一致：拿到的是叠加后的"
