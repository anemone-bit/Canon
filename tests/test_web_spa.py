"""SPA 壳子的边界。

只有一条真正要紧的规则：**catch-all 绝不能吃 /api**。脚本打错一个端点却拿到
一坨 HTML，会以为自己成功了——这种 bug 排查起来极其痛苦。
"""

import pytest

from canon.web.spa import DIST_DIR, INDEX, RESERVED


def test_unknown_api_endpoint_is_json_404_not_the_shell(live_app):
    r = live_app().get("/api/这个端点不存在")
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")


@pytest.mark.parametrize("path", ["/api/x", "/static/x", "/asset/x", "/mcp/x"])
def test_reserved_prefixes_never_fall_through_to_the_shell(live_app, path):
    r = live_app().get(path)
    body = r.text
    assert "<div id=\"app\">" not in body, f"{path} 落到 SPA 壳子上了"


def test_reserved_list_matches_what_is_actually_mounted():
    """新挂一个前缀却忘了加进 RESERVED，就会被 catch-all 悄悄吃掉。"""
    assert set(RESERVED) == {"api", "static", "mcp", "asset"}


@pytest.mark.skipif(not INDEX.is_file(), reason="前端未构建")
def test_any_other_path_gets_the_shell(live_app):
    c = live_app()
    for path in ["/", "/doc/whatever", "/admin/users", "/深/层/路径"]:
        r = c.get(path)
        assert r.status_code == 200, path
        assert "<div id=\"app\">" in r.text, path
        assert r.headers["cache-control"] == "no-store"


@pytest.mark.skipif(not INDEX.is_file(), reason="前端未构建")
def test_the_shell_only_pulls_local_assets(live_app):
    """构建产物走 /static/dist/，由 /static 挂载点服务。

    只看 src/href 是不是指向公网——内联 SVG favicon 里的 XML 命名空间
    (``http://www.w3.org/2000/svg``) 不是一次请求，别把它算成违规。
    """
    import re

    html = live_app().get("/").text
    assert "/static/dist/assets/" in html
    assert not re.findall(r"""(?:src|href)\s*=\s*["']https?://""", html)
    assert not re.findall(r"""(?:src|href)\s*=\s*["']//""", html)


@pytest.mark.skipif(not INDEX.is_file(), reason="前端未构建")
def test_built_assets_are_actually_reachable(live_app):
    import re

    c = live_app()
    html = c.get("/").text
    (asset,) = re.findall(r'src="(/static/dist/assets/[^"]+\.js)"', html)[:1]
    assert c.get(asset).status_code == 200


def test_missing_build_explains_how_to_build(live_app, monkeypatch, tmp_path):
    """产物不在时不能白屏——要告诉人怎么构建，且不能拖垮 API。"""
    monkeypatch.setattr("canon.web.spa.INDEX", tmp_path / "nope.html")
    r = live_app().get("/")
    assert r.status_code == 503
    assert "pnpm build" in r.text or "npm run build" in r.text


def test_dist_lives_inside_static_so_one_mount_serves_it():
    assert DIST_DIR.parent.name == "static"


# ── 带 hash 的构建产物长缓存 ────────────────────────
def _static_client(tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from canon.web.spa import HashedStatic

    (tmp_path / "dist" / "assets").mkdir(parents=True)
    (tmp_path / "dist" / "assets" / "index-BO4VBMU0.js").write_text("x=1", encoding="utf-8")
    (tmp_path / "dist" / "index.html").write_text("<html>", encoding="utf-8")
    (tmp_path / "logo.txt").write_text("logo", encoding="utf-8")
    app = FastAPI()
    app.mount("/static", HashedStatic(directory=tmp_path))
    return TestClient(app)


def test_hashed_build_assets_are_cached_forever(tmp_path):
    r = _static_client(tmp_path).get("/static/dist/assets/index-BO4VBMU0.js")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_files_without_a_content_hash_are_not_cached_forever(tmp_path):
    """文件名里没有 hash 的东西换了内容地址不变，长缓存会把人卡在旧版本上。"""
    c = _static_client(tmp_path)
    assert "immutable" not in c.get("/static/dist/index.html").headers.get("cache-control", "")
    assert "immutable" not in c.get("/static/logo.txt").headers.get("cache-control", "")


def test_a_missing_asset_is_not_cached(tmp_path):
    r = _static_client(tmp_path).get("/static/dist/assets/gone.js")
    assert r.status_code == 404
    assert "immutable" not in r.headers.get("cache-control", "")


def test_the_app_serves_static_through_the_caching_mount(tmp_path):
    from canon.core.config import Settings
    from canon.web.app import create_app
    from canon.web.spa import HashedStatic

    app = create_app(Settings(kb_root=tmp_path / "kb", db_path=tmp_path / "x.db"))
    (mount,) = [r for r in app.routes if getattr(r, "path", None) == "/static"]
    assert isinstance(mount.app, HashedStatic)
