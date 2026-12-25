"""首次启动：空着也能直接用；已有的内容一个字节都不动。"""

from __future__ import annotations

import subprocess

import pytest

from canon import cli, starter
from canon.core import secretbox
from canon.core.config import MANAGED_MARK, Settings
from canon.core.db import connect, init_schema
from canon.gitserve.bootstrap import bootstrap
from canon.identity.access import SINGLE_USER_VIEWER, viewer_from_db
from canon.identity.users import authenticate
from canon.indexing.indexer import Indexer
from canon.indexing.watch import start as start_watch
from canon.query.health import broken_links, missing_frontmatter, stale_docs
from canon.writeback import readiness
from canon.writeback.gates import GateItem, run_changeset_gates


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("CANON_ENV_FILE", str(tmp_path / "没有.env"))
    for name in ("CANON_BARE_REPO", "CANON_STARTER", "CANON_ADMIN_USER", "CANON_ADMIN_PASSWORD", "CANON_WRITEBACK_ENABLED", "CANON_SECRET_KEY"):
        monkeypatch.delenv(name, raising=False)

    def settings(**extra) -> Settings:
        return Settings.from_env(
            {"CANON_KB_ROOT": str(tmp_path / "kb"), "CANON_DB_PATH": str(tmp_path / "var" / "index.db"), **extra}
        )

    settings.root = tmp_path / "kb"
    settings.args = ["--kb-root", str(tmp_path / "kb"), "--db", str(tmp_path / "var" / "index.db")]
    return settings


def git(root, *args) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8", check=True).stdout


def tree(root) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


# ── 起步内容 ─────────────────────────────────────────────────────


def test_the_starter_content_passes_its_own_rules(conn, env):
    """起步内容就是示范：规范解析得过、没有断链、每一篇都过得了自己的写入规则。"""
    starter.create(env())
    stats = Indexer(conn).full_rebuild(env.root)
    assert not stats.errors and stats.docs >= 9
    assert broken_links(conn) == [] and missing_frontmatter(conn) == [] and stale_docs(conn) == []
    counts = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("api_route", "db_table", "service", "synonym_term")}
    assert counts["api_route"] == 2 and counts["db_table"] == 2 and counts["service"] == 1 and counts["synonym_term"] > 0
    for path in [r["path"] for r in conn.execute("SELECT path FROM doc")]:
        text = (env.root / path).read_text(encoding="utf-8")
        name = path.rsplit("/", 1)[-1][:-3]
        conn.execute("SAVEPOINT s")
        conn.execute("UPDATE doc SET basename = basename || '-旧' WHERE path = ?", (path,))
        (report,) = run_changeset_gates(conn, [GateItem("create", name, path, content=text)], SINGLE_USER_VIEWER, check_write=False)
        conn.execute("ROLLBACK TO s")
        problems = [r for r in report.results if not r.ok and r.gate not in ("paired_changes", "links_resolve")]
        assert problems == [], path


def test_an_empty_directory_becomes_an_editable_knowledge_base(conn, env):
    env.root.mkdir()
    settings = env()
    starter.create(settings)
    assert (env.root / ".git" / MANAGED_MARK).is_file()
    assert git(env.root, "status", "--porcelain") == ""
    assert readiness.full_check(env.root, settings.maint_dir) is None, "建好就能站内编辑"
    assert env().writeback_enabled is True
    assert starter.create(settings) == [], "可以重复跑"


def test_existing_files_are_left_alone(env):
    env.root.mkdir()
    (env.root / "我的笔记.md").write_text("# 笔记\n", encoding="utf-8")
    before = tree(env.root)
    assert starter.create(env()) == []
    assert tree(env.root) == before
    assert env().writeback_enabled is False


def test_the_starter_can_be_switched_off(env):
    assert starter.create(env(CANON_STARTER="0")) == []
    assert not env.root.exists()


def test_a_lost_working_copy_comes_back_from_the_remote(env):
    starter.create(env())
    (env.root / "新的一篇.md").write_text("# 新\n", encoding="utf-8")
    git(env.root, "add", "-A")
    git(env.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "加一篇")
    git(env.root, "push", "-q")
    env.root.rename(env.root.with_name("弄丢了"))
    starter.create(env())
    assert (env.root / "新的一篇.md").is_file(), "从远端恢复，不另起一份"


@pytest.mark.parametrize("extra", [{}, {"CANON_BARE_REPO": "data/kb.git"}], ids=["本机", "容器"])
def test_editing_stays_on_after_the_working_copy_is_lost(env, tmp_path, extra):
    extra = {k: str(tmp_path / v) for k, v in extra.items()}
    bootstrap(env(**extra))
    assert env(**extra).writeback_enabled is True
    env.root.rename(env.root.with_name("弄丢了"))
    bootstrap(env(**extra))
    assert env(**extra).writeback_enabled is True, "还是 canon 建的那个库，不能悄悄变成只读"


# ── canon init ───────────────────────────────────────────────────


def test_init_turns_a_plain_directory_into_an_editable_one(env, capsys):
    env.root.mkdir()
    (env.root / "a.md").write_text("# a\n", encoding="utf-8")
    assert cli.main([*env.args, "init"]) == 0
    assert "1 篇" in capsys.readouterr().out
    assert (env.root / "a.md").read_text(encoding="utf-8") == "# a\n"
    assert readiness.full_check(env.root, env().maint_dir) is None
    assert env().writeback_enabled is True


def test_init_keeps_an_existing_repository_and_its_remote(env, tmp_path, capsys):
    env.root.mkdir()
    (env.root / "a.md").write_text("# a\n", encoding="utf-8")
    git(env.root, "init", "-q", "-b", "main")
    git(env.root, "remote", "add", "origin", "https://git.example.com/team/kb.git")
    git(env.root, "add", "-A")
    git(env.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    head = git(env.root, "rev-parse", "HEAD")
    assert cli.main([*env.args, "init"]) == 0
    assert git(env.root, "rev-parse", "HEAD") == head
    assert git(env.root, "remote", "get-url", "origin").strip() == "https://git.example.com/team/kb.git"
    assert not (tmp_path / "kb.git").exists()


def test_init_starts_over_after_the_first_push_is_refused(env, tmp_path):
    """远端只收 main：推不上去就不算接上，再跑一次照样报错；分支改对了就能接上。"""
    env.root.mkdir()
    (env.root / "a.md").write_text("# a\n", encoding="utf-8")
    git(env.root, "init", "-q", "-b", "master")
    git(env.root, "add", "-A")
    git(env.root, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")
    bare = {"CANON_BARE_REPO": str(tmp_path / "data" / "kb.git")}
    bootstrap(env(**bare))
    for _ in range(2):
        with pytest.raises(starter.StarterError, match="只收 main"):
            starter.adopt(env(**bare))
        assert env(**bare).writeback_enabled is False
    git(env.root, "branch", "-m", "main")
    starter.adopt(env(**bare))
    assert readiness.full_check(env.root, env(**bare).maint_dir) is None
    assert env(**bare).writeback_enabled is True


# ── 管理员 ───────────────────────────────────────────────────────


def test_the_first_admin_gets_a_random_password_shown_once(conn, env):
    lines = starter.ensure_admin(conn, env())
    password = lines[-1].split()[-1]
    assert authenticate(conn, "admin", password) is not None
    assert viewer_from_db(conn, "admin").is_admin
    assert starter.ensure_admin(conn, env()) == [], "已经有账号：不建也不印"


def test_the_admin_password_from_the_environment_is_never_printed(conn, env):
    lines = starter.ensure_admin(conn, env(CANON_ADMIN_USER="root", CANON_ADMIN_PASSWORD="pw-1234567890"))
    assert authenticate(conn, "root", "pw-1234567890") is not None
    assert "pw-1234567890" not in "\n".join(lines)


def test_a_password_that_breaks_the_rules_is_refused(conn, env):
    with pytest.raises(starter.StarterError, match="CANON_ADMIN_PASSWORD"):
        starter.ensure_admin(conn, env(CANON_ADMIN_PASSWORD="1"))
    assert conn.execute("SELECT count(*) FROM user").fetchone()[0] == 0


def test_a_master_key_is_generated_once_and_reused(conn, env):
    settings, lines = starter.ensure_key(conn, env())
    assert secretbox.parse_key(settings.secret_key) and "secret.key" in lines[0]
    assert settings.secret_key not in lines[0]
    again = starter.with_key(env())
    assert again.secret_key == settings.secret_key and starter.ensure_key(conn, again) == (again, [])


def test_a_configured_master_key_wins(conn, env):
    key = secretbox.generate_key()
    settings = env(CANON_SECRET_KEY=key)
    assert starter.ensure_key(conn, settings) == (settings, []) and not settings.key_path.exists()
    settings.key_path.parent.mkdir(parents=True, exist_ok=True)
    settings.key_path.write_text(secretbox.generate_key(), encoding="ascii")
    assert starter.with_key(settings).secret_key == key


def test_a_lost_master_key_is_not_papered_over(conn, env):
    """库里有用旧密钥封过的东西：换一把新的只会让「密钥丢了」看起来像「密文坏了」。"""
    conn.execute("INSERT INTO app_setting (group_key, data, secrets, updated_at, updated_by) VALUES ('llm','{}','v1:x','t','a')")
    settings, lines = starter.ensure_key(conn, env())
    assert (settings.secret_key, lines) == ("", []) and not settings.key_path.exists()


# ── serve 与容器启动 ─────────────────────────────────────────────


@pytest.fixture
def serve(env, monkeypatch, capsys):
    """跑一次 ``canon serve``，uvicorn 换成空函数，返回 stderr。"""
    import uvicorn

    from canon.indexing import watch
    from canon.writeback import worker

    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    monkeypatch.setattr(worker, "start_background", lambda *a, **k: (None, None))
    monkeypatch.setattr(watch, "start", lambda *a, **k: None)

    def run() -> str:
        capsys.readouterr()
        assert cli.main([*env.args, "serve"]) == 0
        return capsys.readouterr().err

    return run


def test_serve_from_nothing_ends_up_with_content_and_a_login(env, serve, tmp_path):
    first = serve()
    assert "索引完成" in first and "密码" in first and "写回 worker 已启动" in first
    second = serve()
    assert "索引完成" not in second and "密码" not in second, "第二次启动什么都不用补"


def test_serve_on_a_plain_directory_reads_it_as_is(env, serve):
    env.root.mkdir()
    (env.root / "a.md").write_text("# a\n", encoding="utf-8")
    before = tree(env.root)
    err = serve()
    assert "1 篇" in err and "自动刷新已启动" in err and "写回 worker" not in err
    assert tree(env.root) == before


@pytest.mark.parametrize("is_repo", [True, False], ids=["git 仓库", "普通目录"])
def test_switching_the_directory_and_back_shows_the_right_content_each_time(env, serve, tmp_path, is_repo):
    """同一个索引库换了个知识库目录：不能端着上一个库的内容，换回来也一样。"""
    serve()
    other = tmp_path / "别的库"
    other.mkdir()
    (other / "a.md").write_text("# a\n", encoding="utf-8")
    if is_repo:
        git(other, "init", "-q", "-b", "main")
        git(other, "add", "-A")
        git(other, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "init")

    def indexed() -> list[str]:
        conn = connect(env().db_path)
        paths = [r["path"] for r in conn.execute("SELECT path FROM doc")]
        conn.close()
        return paths

    env.args[1] = str(other)
    serve()
    assert indexed() == ["a.md"]
    env.args[1] = str(env.root)
    serve()
    assert len(indexed()) >= 9


def test_a_clean_stop_folds_the_wal_back_into_the_database(env, serve, monkeypatch):
    """后台线程的连接没关就随进程退了，SQLite 不会替它们收 WAL；留着它，以后只覆盖 index.db 的恢复会白做。"""
    import uvicorn

    left_open = []

    def run(*args, **kwargs):
        conn = connect(env().db_path)
        conn.execute("INSERT INTO meta (key, value) VALUES ('marker', '停机前写的')")
        left_open.append(conn)

    monkeypatch.setattr(uvicorn, "run", run)
    serve()
    wal = env().db_path.with_name("index.db-wal")
    assert not wal.exists() or wal.stat().st_size == 0
    left_open[0].close()


def test_a_clean_stop_ends_the_watcher_before_folding_the_wal(env, serve, monkeypatch):
    """它要是正在重建索引，占着写锁，WAL 就收不起来。"""
    from canon.indexing import watch

    env.root.mkdir()
    (env.root / "a.md").write_text("# a\n", encoding="utf-8")
    started, alive = [], []

    def start(*args, **kwargs):
        started.append(start_watch(*args, **kwargs))
        return started[-1]

    monkeypatch.setattr(watch, "start", start)
    monkeypatch.setattr(cli, "_fold_wal", lambda path: alive.append(started[0][0].is_alive()))
    serve()
    assert alive == [False]


def test_bootstrap_with_a_bare_repository_starts_from_the_starter(env, tmp_path):
    settings = env(CANON_BARE_REPO=str(tmp_path / "data" / "kb.git"))
    lines = bootstrap(settings)
    assert any("起步知识库" in line for line in lines) and any("索引" in line for line in lines)
    assert git(env.root, "remote", "get-url", "origin").strip() == str(tmp_path / "data" / "kb.git")
    conn = connect(settings.db_path)
    init_schema(conn)
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] >= 9
    conn.close()


def test_bootstrap_without_a_bare_repository_is_fine(env):
    assert any("起步知识库" in line for line in bootstrap(env()))


def test_bootstrap_waits_for_a_push_when_the_starter_is_off(env, tmp_path):
    lines = bootstrap(env(CANON_BARE_REPO=str(tmp_path / "kb.git"), CANON_STARTER="0"))
    assert "推到 bare 仓库" in lines[-1] and not env.root.exists()
