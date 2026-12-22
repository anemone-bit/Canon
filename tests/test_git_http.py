"""git smart HTTP 入口：路由、鉴权矩阵、CGI 桥，外加真 git 客户端的拉与推。"""

from __future__ import annotations

import base64
import os

import pytest
from fastapi.testclient import TestClient

from conftest import git
from canon.web import git_http
from canon.web.app import create_app

REFS = "/git/canon.git/info/refs"


def _basic(user, secret):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode()}


# ── 纯函数 ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "method,path,query,expected",
    [
        ("GET", "/canon.git/info/refs", "service=git-upload-pack", "git-upload-pack"),
        ("GET", "/canon.git/info/refs", "service=git-receive-pack", "git-receive-pack"),
        ("POST", "/canon.git/git-upload-pack", "", "git-upload-pack"),
        ("POST", "/canon.git/git-receive-pack", "", "git-receive-pack"),
        ("GET", "/canon.git/info/refs", "", None),  # dumb 协议
        ("GET", "/canon.git/HEAD", "", None),
        ("GET", "/canon.git/objects/info/packs", "", None),
        ("POST", "/other.git/git-upload-pack", "", None),
        ("GET", "/canon.git/git-upload-pack", "", None),
        ("POST", "/canon.git/info/refs", "service=git-upload-pack", None),
    ],
)
def test_route_only_knows_the_four_smart_endpoints(method, path, query, expected):
    assert git_http.route(method, path, query) == expected


def test_credentials_parse_basic_and_bearer():
    assert git_http.credentials("Bearer abc") == (None, "abc")
    assert git_http.credentials(_basic("boss", "tok")["Authorization"]) == ("boss", "tok")
    assert git_http.credentials("Basic !!!") is None
    assert git_http.credentials(_basic("boss", "")["Authorization"]) is None
    assert git_http.credentials("") is None


def test_parse_cgi_head():
    status, headers = git_http.parse_cgi_head(
        b"Status: 403 Forbidden\r\nContent-Type: text/plain\r\nExpires: x"
    )
    assert status == 403
    assert headers == [(b"content-type", b"text/plain"), (b"expires", b"x")]
    assert git_http.parse_cgi_head(b"Content-Type: a/b")[0] == 200


# ── 鉴权矩阵（TestClient） ──────────────────────────────────────
@pytest.fixture
def client(http_kb):
    with TestClient(create_app(http_kb.make())) as c:
        yield c


def test_no_credentials_is_401_with_a_basic_challenge(client):
    r = client.get(REFS, params={"service": "git-upload-pack"})
    assert r.status_code == 401
    assert r.headers["www-authenticate"].startswith("Basic realm=")
    assert r.headers["content-type"].startswith("text/plain")


def test_admin_token_can_list_refs(client, http_kb):
    r = client.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", http_kb.tokens["boss_ro"]))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/x-git-upload-pack-advertisement"
    assert b"refs/heads/main" in r.content


def test_bearer_works_too(client, http_kb):
    r = client.get(REFS, params={"service": "git-upload-pack"}, headers={"Authorization": f"Bearer {http_kb.tokens['boss_ro']}"})
    assert r.status_code == 200


@pytest.mark.parametrize(
    "who,secret_key,service,status",
    [
        ("boss", "boss_ro", "git-receive-pack", 403),  # 只读 token 不能推
        ("lisi", "lisi_rw", "git-upload-pack", 403),  # 非 admin 不能拉
        ("lisi", "lisi_rw", "git-receive-pack", 403),
        ("lisi", "boss_rw", "git-upload-pack", 401),  # 用户名和 token 属主对不上
        ("boss", "boss_rw", "git-receive-pack", 200),
    ],
)
def test_the_matrix(client, http_kb, who, secret_key, service, status):
    r = client.get(REFS, params={"service": service}, headers=_basic(who, http_kb.tokens[secret_key]))
    assert r.status_code == status, r.text
    if status == 403:
        assert r.headers["content-type"].startswith("text/plain")
        assert "admin" in r.text


def test_the_login_password_is_not_a_token(client):
    r = client.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", "pw-123456"))
    assert r.status_code == 401


def test_a_session_cookie_is_ignored(http_kb):
    with TestClient(create_app(http_kb.make())) as c:
        assert c.post("/api/session", json={"username": "boss", "password": "pw-123456"}).status_code == 200
        r = c.get(REFS, params={"service": "git-upload-pack"})
    assert r.status_code == 401, "浏览器里的会话推不了库（CSRF）"


def test_unknown_paths_and_a_missing_bare_repo_are_404(http_kb):
    with TestClient(create_app(http_kb.make())) as c:
        assert c.get("/git/canon.git/HEAD").status_code == 404
    with TestClient(create_app(http_kb.make(bare_repo=None))) as c:
        r = c.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", http_kb.tokens["boss_rw"]))
    assert r.status_code == 404 and "CANON_BARE_REPO" in r.text


def test_it_does_not_care_about_the_writeback_switch(http_kb):
    with TestClient(create_app(http_kb.make(writeback_enabled=False))) as c:
        r = c.get(REFS, params={"service": "git-upload-pack"}, headers=_basic("boss", http_kb.tokens["boss_rw"]))
    assert r.status_code == 200


# ── 断开（Review Focus 1） ──────────────────────────────────────
def test_a_client_that_disconnects_mid_body_kills_the_backend(http_kb, monkeypatch):
    """推到一半客户端走了：子进程被杀、handler 返回，不挂住。直接调裸 ASGI app。"""
    import anyio
    import subprocess

    spawned = []
    real_popen = subprocess.Popen

    def spy(*a, **kw):
        proc = real_popen(*a, **kw)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(git_http.subprocess, "Popen", spy)
    app = git_http.make_git_app(http_kb.make())
    auth = _basic("boss", http_kb.tokens["boss_rw"])["Authorization"].encode()
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/git/canon.git/git-receive-pack",
        "root_path": "/git",
        "query_string": b"",
        "headers": [(b"authorization", auth), (b"content-type", b"application/x-git-receive-pack-request")],
        "client": ("127.0.0.1", 5555),
    }
    messages = iter(
        [
            {"type": "http.request", "body": b"0000", "more_body": True},
            {"type": "http.disconnect"},
        ]
    )
    sent = []

    async def receive():
        return next(messages, {"type": "http.disconnect"})

    async def send(message):
        sent.append(message)

    async def main():
        with anyio.fail_after(30):
            await app(scope, receive, send)

    anyio.run(main)
    assert spawned and all(p.poll() is not None for p in spawned), "子进程得被收掉"


# ── 真 git 客户端 ──────────────────────────────────────────────


@pytest.fixture
def remote(http_kb, serve):
    base = serve(create_app(http_kb.make()))
    port = base.rsplit(":", 1)[1]

    def url(user="boss", key="boss_rw"):
        return f"http://{user}:{http_kb.tokens[key]}@127.0.0.1:{port}/git/canon.git"

    return url


def test_clone_fetch_and_push_through_http(http_kb, remote, git_client, tmp_path):
    work = tmp_path / "local"
    r = git_client(tmp_path, "clone", "-q", remote(), str(work))
    assert r.returncode == 0, r.stderr
    (work / "新的一篇.md").write_text("# 新\n", encoding="utf-8")
    assert git_client(work, "add", "-A").returncode == 0
    assert git_client(work, "commit", "-qm", "本机加一篇").returncode == 0
    r = git_client(work, "push", "-q", "origin", "main")
    assert r.returncode == 0, r.stderr
    assert git(http_kb.origin, "rev-parse", "main").strip() == git_client(work, "rev-parse", "HEAD").stdout.strip()


def test_a_read_only_token_cannot_push_and_git_says_why(http_kb, remote, git_client, tmp_path):
    work = tmp_path / "local"
    assert git_client(tmp_path, "clone", "-q", remote(key="boss_ro"), str(work)).returncode == 0
    (work / "x.md").write_text("# x\n", encoding="utf-8")
    git_client(work, "add", "-A")
    git_client(work, "commit", "-qm", "x")
    r = git_client(work, "push", "origin", "main")
    assert r.returncode != 0
    assert "403" in r.stderr or "可写 token" in r.stderr


def test_a_push_bigger_than_post_buffer_goes_through_chunked(http_kb, remote, git_client, tmp_path):
    """真实知识库首推约 30MB：大于 http.postBuffer 时 git 改用 chunked、不带 Content-Length（Review Focus 5）。"""
    work = tmp_path / "local"
    assert git_client(tmp_path, "clone", "-q", remote(), str(work)).returncode == 0
    (work / "attachments").mkdir(exist_ok=True)
    (work / "attachments" / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
    git_client(work, "add", "-A")
    git_client(work, "commit", "-qm", "大附件")
    r = git_client(work, "-c", "http.postBuffer=65536", "push", "-q", "origin", "main")
    assert r.returncode == 0, r.stderr
    assert git(http_kb.origin, "cat-file", "-e", "main:attachments/big.bin") == ""
