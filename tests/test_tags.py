"""frontmatter tags 拆平。"""

from __future__ import annotations

import json

from canon.parse.tags import rebuild_tags, tags_of


def test_tags_of_accepts_scalar_list_and_strips_hash():
    assert tags_of({"tags": "team/crm"}) == ["team/crm"]
    assert tags_of({"tags": ["team/crm", "#jpy"]}) == ["team/crm", "jpy"]
    assert tags_of({"tags": [" team/crm ", "team/crm"]}) == ["team/crm"]   # 去空白后去重
    assert tags_of({"tags": [123]}) == ["123"]                       # 非字符串也收
    assert tags_of({}) == []
    assert tags_of({"tags": None}) == []


def test_rebuild_tags_writes_rows_and_is_idempotent(indexed_mini):
    conn, _ = indexed_mini
    conn.execute(
        "UPDATE doc SET frontmatter = ? WHERE path = ?",
        (json.dumps({"tags": ["team/crm", "fm/business"]}), "llm/services/crm.md"),
    )
    assert rebuild_tags(conn, "public") == 2
    rows = conn.execute("SELECT tag FROM doc_tag ORDER BY tag").fetchall()
    assert [r["tag"] for r in rows] == ["fm/business", "team/crm"]
    # 再跑一遍不该翻倍
    assert rebuild_tags(conn, "public") == 2
    assert conn.execute("SELECT count(*) FROM doc_tag").fetchone()[0] == 2
