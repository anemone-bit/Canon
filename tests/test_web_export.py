"""导出端点：三条硬性规则在 HTTP 层的落实。"""

import io
import json
import zipfile


def _zip(resp):
    return zipfile.ZipFile(io.BytesIO(resp.content))


def test_export_returns_a_zip_with_a_manifest(app_client):
    r = app_client.get("/api/export")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    assert "attachment" in r.headers["content-disposition"]
    with _zip(r) as zf:
        assert "manifest.json" in zf.namelist()
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
    assert manifest["doc_count"] == 9
    assert manifest["kb_commit_sha"] == "deadbeef"
    assert manifest["roles"] == ["admin"]
    assert "includes_private" not in manifest


def test_only_admin_can_export(client_factory, tmp_path):
    """导出整包只给 admin：别的角色和管理后台一样 404，也不留导出审计。

    按可见范围裁剪（规则①）仍由 export_zip 保证，见 test_export.py。
    """
    from canon.core.audit import recent
    from canon.core.db import connect

    c = client_factory(["product"])
    r = c.get("/api/export", params={"zone": ["sensitive"], "visibility": "private:someone"})
    assert r.status_code == 404
    assert r.headers["content-type"].startswith("application/json")
    conn = connect(tmp_path / "web.db")  # client_factory 的库就建在这里
    rows = recent(conn, action="export")
    conn.close()
    assert rows == []


def test_export_writes_an_audit_row_every_time(app_client):
    from canon.core.audit import recent
    from canon.core.db import connect

    app_client.get("/api/export")
    app_client.get("/api/export")
    conn = connect(app_client.app_settings.db_path)
    rows = recent(conn, action="export")
    conn.close()
    assert len(rows) == 2
    detail = json.loads(rows[0]["detail"])
    assert detail["doc_count"] == 9
    assert detail["kb_commit_sha"] == "deadbeef"


def test_exported_documents_round_trip(app_client):
    with _zip(app_client.get("/api/export")) as zf:
        text = zf.read("llm/services/crm.md").decode("utf-8")
    assert text.startswith("---\n")
    assert "service: crm" in text
    assert "# crm 服务档案" in text


def test_export_headers_advertise_the_snapshot(app_client):
    r = app_client.get("/api/export")
    assert r.headers["x-canon-doc-count"] == "9"
    assert r.headers["x-canon-commit"] == "deadbeef"
