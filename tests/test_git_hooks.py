"""bare 仓库的两个钩子：真 git 推送触发（本地路径推送与 HTTP 推送都会跑钩子）。

推送方的环境里设 REMOTE_USER 扮演「经 HTTP 进来的某个账号」；git 会把它继承给钩子。
"""

from __future__ import annotations

import dataclasses
import shutil
import subprocess

import pytest

from conftest import _quiet_config, commit_file, git
from canon.core.audit import recent
from canon.core.config import Settings
from canon.core.db import connect, init_schema
from canon.gitserve import bootstrap as B
from canon.gitserve import hooks as H

API = "program/apis/crm/crm-Customer.md"


@pytest.fixture
def site(tmp_path, mini_kb):
    """bootstrap 过的一块卷 + 已经种好的 main（线上副本与索引齐）+ 一份本机 clone。"""
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)
    B.bootstrap(settings)
    seed = tmp_path / "seed"
    shutil.copytree(mini_kb, seed)
    git(seed, "init", "-q", "-b", "main")
    _quiet_config(seed)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "init")
    hooks = settings.bare_repo / "hooks"
    shutil.move(str(hooks), str(tmp_path / "parked"))
    hooks.mkdir()
    git(seed, "push", "-q", str(settings.bare_repo), "main")
    shutil.rmtree(hooks)
    shutil.move(str(tmp_path / "parked"), str(hooks))
    B.bootstrap(settings)  # 克隆线上副本、全量索引
    local = tmp_path / "local"
    git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(settings.bare_repo), str(local))
    _quiet_config(local)
    return dataclasses.make_dataclass("Site", ["settings", "local", "tmp"])(settings, local, tmp_path)


def push(repo, *args, user="boss"):
    """推送并把结果交回来（不论成败）。REMOTE_USER 经推送方环境继承给钩子。"""
    import os

    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env["REMOTE_USER"] = user
    return subprocess.run(
        ["git", "push", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", errors="replace", env=env
    )


def _write(repo, rel, text):
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _commit(repo, message):
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").strip()


def _audit(settings, action):
    conn = connect(settings.db_path)
    init_schema(conn)
    try:
        return recent(conn, action=action)
    finally:
        conn.close()


# ── 纯函数 ──────────────────────────────────────────────────────


def test_parse_updates_and_push_options():
    text = f"{'a' * 40} {'b' * 40} refs/heads/main\n\n{H.ZERO} {'c' * 40} refs/heads/x\n"
    assert H.parse_updates(text) == [
        H.Update("a" * 40, "b" * 40, "refs/heads/main"),
        H.Update(H.ZERO, "c" * 40, "refs/heads/x"),
    ]
    env = {"GIT_PUSH_OPTION_COUNT": "2", "GIT_PUSH_OPTION_0": "override", "GIT_PUSH_OPTION_1": "x=y"}
    assert H.push_options(env) == ["override", "x=y"]
    assert H.push_options({}) == []


def test_only_the_top_level_gitignore_is_exempt_from_the_dot_rule():
    from canon.core.layout import FREE
    from canon.writeback import maint

    def ok(path):
        return maint._path_only(path, FREE).results[0].ok

    assert ok(".gitignore")
    assert not ok("program/.gitignore")
    assert not ok(".obsidian/workspace.json")


def test_detach_git_env_keeps_only_the_quarantine():
    env = {"GIT_DIR": ".", "GIT_OBJECT_DIRECTORY": "/q", "GIT_QUARANTINE_PATH": "/q", "PATH": "/bin", "REMOTE_USER": "boss"}
    quarantine = H.detach_git_env(env)
    assert quarantine == {"GIT_OBJECT_DIRECTORY": "/q", "GIT_QUARANTINE_PATH": "/q"}
    assert env == {"PATH": "/bin", "REMOTE_USER": "boss"}


# ── 真推送 ──────────────────────────────────────────────────────


def test_a_clean_change_goes_through(site):
    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n补一行\n")
    new = _commit(site.local, "补一行")
    r = push(site.local, "origin", "main")
    assert r.returncode == 0, r.stderr
    assert git(site.settings.bare_repo, "rev-parse", "main").strip() == new


def test_a_content_gate_rejects_the_whole_push(site):
    _write(site.local, "program/apis/crm/crm-Bad.md", "# 没有 frontmatter\n")
    _commit(site.local, "加一篇不合规的")
    before = git(site.settings.bare_repo, "rev-parse", "main").strip()
    r = push(site.local, "origin", "main")
    assert r.returncode != 0
    assert "remote: ✗ program/apis/crm/crm-Bad.md：[frontmatter_fields]" in r.stderr
    assert "pre-receive hook declined" in r.stderr
    assert git(site.settings.bare_repo, "rev-parse", "main").strip() == before
    rows = _audit(site.settings, "git_push_rejected")
    assert rows and rows[0]["actor"] == "boss" and "frontmatter_fields" in rows[0]["detail"]


def test_override_lets_a_content_gate_through_and_records_it(site):
    _write(site.local, "program/apis/crm/crm-Bad.md", "# 没有 frontmatter\n")
    new = _commit(site.local, "加一篇")
    r = push(site.local, "-o", "override", "origin", "main")
    assert r.returncode == 0, r.stderr
    assert "已按 override 放行" in r.stderr
    assert git(site.settings.bare_repo, "rev-parse", "main").strip() == new
    rows = _audit(site.settings, "gate_override")
    assert rows and rows[0]["actor"] == "boss" and "frontmatter_fields" in rows[0]["detail"]


def test_the_path_gate_cannot_be_overridden(site):
    _write(site.local, "sensitive/secret.md", "---\nupdated: 2026-10-14\n---\n# x\n")
    _commit(site.local, "不该进来")
    r = push(site.local, "-o", "override", "origin", "main")
    assert r.returncode != 0
    assert "路径闸门不能放行" in r.stderr and "[path_allowed]" in r.stderr


def test_only_main_is_accepted(site):
    git(site.local, "checkout", "-q", "-b", "topic")
    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\nx\n")
    _commit(site.local, "x")
    r = push(site.local, "origin", "topic")
    assert r.returncode != 0 and "只收 main" in r.stderr


def test_force_push_and_branch_delete_are_refused(site):
    git(site.local, "reset", "-q", "--hard", "HEAD")
    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n一\n")
    _commit(site.local, "一")
    assert push(site.local, "origin", "main").returncode == 0
    git(site.local, "reset", "-q", "--hard", "HEAD~1")
    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n二\n")
    _commit(site.local, "二")
    forced = push(site.local, "--force", "origin", "main")
    assert forced.returncode != 0 and ("强推" in forced.stderr or "non-fast-forward" in forced.stderr)
    deleted = push(site.local, "origin", ":main")
    assert deleted.returncode != 0


def test_the_apps_own_push_is_waved_through_before_the_db_is_opened(site):
    """Review Focus 2：站内落库推送时 app 拿着写锁、可能正在写库——钩子在打开数据库之前就得放行。

    把钩子里的 --db 指到一个打不开的位置：要是钩子先开库，这次推送就会失败。
    """
    hook = site.settings.bare_repo / "hooks" / "pre-receive"
    bad_db = site.tmp / "not-a-dir" / "index.db"
    (site.tmp / "not-a-dir").write_text("x", encoding="utf-8")
    body = hook.read_text(encoding="utf-8").replace(
        str(site.settings.db_path.as_posix()), bad_db.as_posix()
    )
    hook.write_text(body, encoding="utf-8")
    kb = site.settings.kb_root
    _quiet_config(kb)
    commit_file(kb, API, (kb / API).read_text(encoding="utf-8") + "\n站内落的\n", "站内落库", as_bot=True)
    r = push(kb, "origin", "HEAD:main", user="")
    assert r.returncode == 0, r.stderr


def test_a_site_save_does_not_start_python_in_the_hooks(site):
    """网页每保存一次就推一次。两个钩子各起一个 Python 只为回一句「放行」，保存就要多等一倍。"""
    from canon.writeback import engine

    B._install_hooks(site.settings, site.settings.bare_repo, python=str(site.tmp / "no-such-python"))
    kb = site.settings.kb_root
    _quiet_config(kb)
    commit_file(kb, API, (kb / API).read_text(encoding="utf-8") + "\n站内落的\n", "站内落库", as_bot=True)
    conn = connect(site.settings.db_path)
    try:
        out = engine.push_pending(conn, site.settings)
    finally:
        conn.close()
    assert out.pushed, out.reason
    assert git(site.settings.bare_repo, "rev-parse", "main") == git(kb, "rev-parse", "HEAD")
    git(site.local, "pull", "-q")
    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n别人推的\n")
    _commit(site.local, "别人推的")
    assert push(site.local, "origin", "main").returncode != 0, "别人的推送照样要过钩子"


def test_the_site_cannot_open_another_branch_either(site):
    from canon.writeback import engine

    kb = site.settings.kb_root
    _quiet_config(kb)
    commit_file(kb, API, (kb / API).read_text(encoding="utf-8") + "\n站内落的\n", "站内落库", as_bot=True)
    r = engine._git_push(kb, "origin", "HEAD:refs/heads/side")
    assert r.returncode != 0 and "只收 main" in r.stderr


def test_the_first_push_only_checks_paths(tmp_path, mini_kb):
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)
    B.bootstrap(settings)
    seed = tmp_path / "seed"
    shutil.copytree(mini_kb, seed)
    shutil.rmtree(seed / "sensitive")  # 夹具里自带的 sensitive/ 会被首推的路径闸门拒收（那正是它该干的）
    (seed / "没有frontmatter.md").write_text("# 历史欠账\n", encoding="utf-8")
    git(seed, "init", "-q", "-b", "main")
    _quiet_config(seed)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "init")
    r = push(seed, str(settings.bare_repo), "main")
    assert r.returncode == 0, r.stderr  # 内容闸门没有基线：不跑
    (seed / "sensitive").mkdir()
    (seed / "sensitive" / "x.md").write_text("# x\n", encoding="utf-8")
    seed2 = tmp_path / "seed2"
    shutil.copytree(seed, seed2)
    git(seed2, "checkout", "-q", "--orphan", "fresh")
    git(seed2, "add", "-A")
    git(seed2, "commit", "-qm", "带敏感目录的首推")
    settings2 = dataclasses.replace(settings, bare_repo=tmp_path / "data2" / "canon.git", kb_root=tmp_path / "data2" / "canon")
    B.bootstrap(settings2)
    r = push(seed2, str(settings2.bare_repo), "fresh:main")
    assert r.returncode != 0 and "[path_allowed]" in r.stderr


def test_the_kbs_own_gitignore_goes_through_the_first_push_and_later_edits(tmp_path, mini_kb):
    """真实知识库顶层有 .gitignore（挡工具目录、敏感区进版本控制）：首推整棵树过路径闸门时它得过，以后改它也得过。"""
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)
    B.bootstrap(settings)
    seed = tmp_path / "seed"
    shutil.copytree(mini_kb, seed)
    shutil.rmtree(seed / "sensitive")  # 夹具自带的 sensitive/ 会被首推路径闸门拒收（见上）
    _write(seed, ".gitignore", ".obsidian/\n")
    git(seed, "init", "-q", "-b", "main")
    _quiet_config(seed)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "init")
    r = push(seed, str(settings.bare_repo), "main")
    assert r.returncode == 0, r.stderr
    _write(seed, ".gitignore", ".obsidian/\n*.tmp\n")
    new = _commit(seed, "多挡一类临时文件")
    r = push(seed, str(settings.bare_repo), "main")
    assert r.returncode == 0, r.stderr
    assert git(settings.bare_repo, "rev-parse", "main").strip() == new


# ── post-receive ────────────────────────────────────────────────


def test_a_push_fast_forwards_the_live_copy_and_reindexes(site):
    from canon.core.db import get_meta

    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n推上去的一行\n")
    new = _commit(site.local, "改一篇")
    r = push(site.local, "origin", "main")
    assert r.returncode == 0, r.stderr
    assert "增量完成" in r.stderr
    assert git(site.settings.kb_root, "rev-parse", "HEAD").strip() == new
    assert "推上去的一行" in (site.settings.kb_root / API).read_text(encoding="utf-8")
    conn = connect(site.settings.db_path)
    assert get_meta(conn, "commit_sha") == new, "索引对齐到新 HEAD"
    conn.close()
    rows = _audit(site.settings, "git_push")
    assert rows and rows[0]["actor"] == "boss" and new in rows[0]["detail"]


def test_the_first_push_clones_the_live_copy_and_builds_the_index(tmp_path, mini_kb):
    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)
    B.bootstrap(settings)
    seed = tmp_path / "seed"
    shutil.copytree(mini_kb, seed)
    shutil.rmtree(seed / "sensitive")  # 夹具自带的 sensitive/ 会被首推路径闸门拒收（见上）
    git(seed, "init", "-q", "-b", "main")
    _quiet_config(seed)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "init")
    r = push(seed, str(settings.bare_repo), "main")
    assert r.returncode == 0, r.stderr
    assert "已从 bare 仓库克隆" in r.stderr and "全量" in r.stderr
    assert B.is_repo(settings.kb_root)
    conn = connect(settings.db_path)
    assert conn.execute("SELECT count(*) FROM doc").fetchone()[0] > 0
    conn.close()


def test_a_push_never_touches_a_directory_the_site_only_reads(site, tmp_path):
    """知识库目录指到了用户自己的仓库：推到 kb.git 的东西和它无关，更不能顺手去拉它的上游。"""
    upstream, docs = tmp_path / "upstream", tmp_path / "docs"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    _quiet_config(upstream)
    first = commit_file(upstream, "a.md", "# a\n", "第一版")
    git(tmp_path, "clone", "-q", str(upstream), str(docs))
    commit_file(upstream, "a.md", "# a v2\n", "第二版")
    B.bootstrap(dataclasses.replace(site.settings, kb_root=docs))

    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n推上去的一行\n")
    _commit(site.local, "改一篇")
    r = push(site.local, "origin", "main")
    assert r.returncode != 0 and str(docs) in r.stderr and "看不到" in r.stderr
    assert git(docs, "rev-parse", "HEAD").strip() == first


def test_the_apps_own_push_does_not_sync_or_audit(site):
    kb = site.settings.kb_root
    _quiet_config(kb)
    commit_file(kb, API, (kb / API).read_text(encoding="utf-8") + "\n站内落的\n", "站内落库", as_bot=True)
    before = len(_audit(site.settings, "git_push"))
    r = push(kb, "origin", "HEAD:main", user="")
    assert r.returncode == 0, r.stderr
    assert "增量完成" not in r.stderr
    assert len(_audit(site.settings, "git_push")) == before


def test_an_accepted_push_is_not_a_traceback_when_its_audit_row_cannot_be_written(site, monkeypatch):
    """推送已经收下了：库正忙记不上这一行，不能让推送的人看到一屏报错。"""
    import sqlite3

    from canon.core import audit

    def busy(*_args, **_kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(audit, "record", busy)
    head = git(site.settings.bare_repo, "rev-parse", "main").strip()
    update = H.Update(H.ZERO, "f" * 40, H.MAIN)
    out = H.post_receive(
        site.settings, [update], pusher="boss", options=[], open_conn=lambda: connect(site.settings.db_path)
    )
    assert out.code == 0 and any(head[:12] in line for line in out.lines)


def test_a_busy_write_lock_does_not_fail_the_push(site, monkeypatch):
    """站内正在落库、写锁一直被占：推送照样成功，只说这次没同步。"""
    from canon.writeback.lock import kb_write_lock

    _write(site.local, API, (site.local / API).read_text(encoding="utf-8") + "\n锁着的时候\n")
    _commit(site.local, "锁着推")
    with kb_write_lock(site.settings.lock_path):
        r = push(site.local, "origin", "main")
    assert r.returncode == 0, r.stderr
    assert "这次没同步" in r.stderr


# ── HTTP 端到端：bootstrap + 真 uvicorn + 真 git 客户端 ─────────────


def test_end_to_end_over_http(tmp_path, mini_kb, serve, git_client):
    from canon.identity.auth import issue_api_token
    from canon.identity.users import create_user
    from canon.web.app import create_app

    data = tmp_path / "data"
    data.mkdir()
    settings = Settings(kb_root=data / "canon", db_path=data / "var" / "index.db", bare_repo=data / "canon.git", starter=False)
    B.bootstrap(settings)
    conn = connect(settings.db_path)
    init_schema(conn)
    create_user(conn, "boss", "pw-123456", roles=["admin"], created_by="test")
    token = issue_api_token(conn, "boss", "sync", can_write=True)
    conn.close()
    base = serve(create_app(settings))
    url = f"http://boss:{token}@{base.removeprefix('http://')}/git/canon.git"

    local = tmp_path / "local"
    shutil.copytree(mini_kb, local)
    shutil.rmtree(local / "sensitive")  # 夹具自带的 sensitive/ 会被首推路径闸门拒收（见上）
    assert git_client(local, "init", "-q", "-b", "main").returncode == 0
    git_client(local, "add", "-A")
    git_client(local, "commit", "-qm", "init")
    git_client(local, "remote", "add", "site", url)
    first = git_client(local, "push", "site", "main")
    assert first.returncode == 0, first.stderr
    assert "remote: " in first.stderr and "全量" in first.stderr, "post-receive 的输出经 HTTP 回显"

    (local / "program/apis/crm/crm-Bad.md").write_text("# 没有 frontmatter\n", encoding="utf-8")
    git_client(local, "add", "-A")
    git_client(local, "commit", "-qm", "不合规")
    bad = git_client(local, "push", "site", "main")
    assert bad.returncode != 0 and "[frontmatter_fields]" in bad.stderr
    ok = git_client(local, "push", "-o", "override", "site", "main")
    assert ok.returncode == 0, ok.stderr
    assert _audit(settings, "gate_override")[0]["actor"] == "boss", "REMOTE_USER 经 http-backend 传到钩子"
    assert _audit(settings, "git_push")[0]["actor"] == "boss"

    kb = settings.kb_root
    _quiet_config(kb)
    landed = commit_file(kb, API, (kb / API).read_text(encoding="utf-8") + "\n站内落的\n", "站内落库", as_bot=True)
    assert push(kb, "origin", "HEAD:main", user="").returncode == 0
    fetched = git_client(local, "fetch", "site")
    assert fetched.returncode == 0, fetched.stderr
    assert git_client(local, "rev-parse", "site/main").stdout.strip() == landed, "本机拉得到站内落的提交"
