"""响应头这一层：压缩与安全头（web/middleware.py、spa.py、api/assets.py）。"""

import asyncio
import base64
import gzip
import hashlib
import re

import pytest

from canon.web.middleware import Compress
from canon.web.spa import INDEX, shell_csp


def _asgi(app, path="/x", accept="gzip", sent=None):
    """直接跑一次 ASGI，原样收下每一条 send——TestClient 会把流拼起来，看不出有没有被攒住。
    应用跑到一半就要看已经送出去什么的，自己传 ``sent`` 进来。"""
    sent = [] if sent is None else sent

    async def go():
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            sent.append(message)

        scope = {"type": "http", "method": "GET", "path": path, "headers": [(b"accept-encoding", accept.encode())]}
        await app(scope, receive, send)

    asyncio.run(go())
    return sent


def _streams(content_type, *chunks):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", content_type)]})
        for chunk in chunks:
            await send({"type": "http.response.body", "body": chunk, "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    return app


def _headers(message):
    return {k.decode().lower(): v.decode() for k, v in message["headers"]}


def test_big_json_is_compressed_and_small_json_is_not(live_app):
    c = live_app()
    big = c.get("/api/openapi.json")
    assert big.headers["content-encoding"] == "gzip" and "Accept-Encoding" in big.headers["vary"]
    assert int(big.headers["content-length"]) * 3 < len(big.content)
    assert "content-encoding" not in c.get("/healthz/live").headers
    assert "content-encoding" not in c.get("/api/openapi.json", headers={"Accept-Encoding": "identity"}).headers


def test_streamed_answers_are_neither_compressed_nor_held_back():
    """问答是 SSE：一片到了就得送出去，压缩层不许攒。"""
    chunks = [b"data: a\n\n", b"data: b\n\n"]
    sent = _asgi(Compress(_streams(b"text/event-stream; charset=utf-8", *chunks)))
    assert "content-encoding" not in _headers(sent[0])
    assert [m["body"] for m in sent[1:3]] == chunks


@pytest.mark.parametrize("accept", ["gzip", "identity"])
def test_stream_headers_go_out_before_the_first_chunk(accept):
    """MCP 的常驻事件流可能十几秒才有第一片：响应头不能等它，等久了客户端当超时。"""
    sent, before_first_chunk = [], []

    async def app(scope, receive, send):
        head = [(b"content-type", b"text/event-stream; charset=utf-8")]
        await send({"type": "http.response.start", "status": 200, "headers": head})
        before_first_chunk.extend(m["type"] for m in sent)
        await send({"type": "http.response.body", "body": b": ping\n\n", "more_body": False})

    _asgi(Compress(app), accept=accept, sent=sent)
    assert before_first_chunk == ["http.response.start"]
    assert [m["type"] for m in sent] == ["http.response.start", "http.response.body"], "响应头只送一次"


def test_git_traffic_bypasses_compression():
    """pack 本来就是压过的，几十 MB 再压一遍只费 CPU。"""
    body = b"x" * 5000
    sent = _asgi(Compress(_streams(b"application/x-git-upload-pack-result", body)), path="/git/canon.git/git-upload-pack")
    assert "content-encoding" not in _headers(sent[0]) and sent[1]["body"] == body
    packed = _asgi(Compress(_streams(b"text/plain", body)), path="/other")
    assert _headers(packed[0])["content-encoding"] == "gzip"
    assert gzip.decompress(b"".join(m["body"] for m in packed[1:])) == body


def test_every_response_forbids_content_sniffing(live_app):
    c = live_app()
    for path in ("/healthz/live", "/api/这个端点不存在", "/static/x", "/"):
        r = c.get(path)
        assert r.headers["x-content-type-options"] == "nosniff", path
        assert r.headers["referrer-policy"] == "same-origin", path


def test_shell_policy_allows_exactly_the_inline_script_in_the_page():
    """页面里那段定外观的内联脚本按哈希放行；换行是 CRLF 也一样——浏览器先归一成 LF 再算。"""
    script = "\n  var a = 1\n"
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    page = f"<head><script>{script}</script><script type=\"module\" src=\"/a.js\"></script></head>"
    for html in (page, page.replace("\n", "\r\n")):
        policy = shell_csp(html)
        assert f"script-src 'self' 'sha256-{digest}'" in policy
    script_src = next(d for d in policy.split("; ") if d.startswith("script-src"))
    assert "unsafe" not in script_src and script_src.count("sha256-") == 1
    assert "frame-ancestors 'self'" in policy and "object-src 'none'" in policy


@pytest.mark.skipif(not INDEX.is_file(), reason="前端未构建")
def test_the_shell_is_served_with_its_policy(live_app):
    r = live_app().get("/doc/whatever")
    inline = re.findall(r"<script>(.*?)</script>", r.text, re.S)
    assert inline and r.headers["content-security-policy"].count("'sha256-") == len(inline)


@pytest.mark.parametrize("name", ["evil.html", "evil.svg", "evil.xml", "note.pdf", "clip.mp4"])
def test_attachments_opened_directly_cannot_run_scripts_as_the_site(app_client, name):
    """库里的 HTML / SVG 与站点同源：直接打开时关进沙箱。跑不了脚本的不管——Chrome 不在沙箱里显示 PDF。"""
    from canon.core.db import connect
    from canon.indexing.indexer import Indexer

    kb = app_client.app_settings.kb_root
    (kb / "llm" / name).write_text("<script>alert(1)</script>", encoding="utf-8")
    (kb / "llm" / "引用附件.md").write_text(f"# 引用附件\n\n[附件]({name})\n", encoding="utf-8")
    conn = connect(app_client.app_settings.db_path)
    Indexer(conn).full_rebuild(kb, commit_sha="x")
    key = conn.execute("SELECT path FROM asset WHERE path LIKE ?", (f"%{name}",)).fetchone()[0]
    conn.close()
    r = app_client.get(f"/asset/{key}")
    assert r.status_code == 200 and r.headers["x-content-type-options"] == "nosniff"
    policy = r.headers.get("content-security-policy")
    assert policy.startswith("sandbox;") if name.startswith("evil") else policy is None
