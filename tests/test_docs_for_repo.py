"""docs_for_repo：手上是某个代码仓库，一次拿到写它的那批文档与各自的代码基线。"""

from __future__ import annotations

import shutil

import pytest

from conftest import mcp_call
from canon.agent import tools
from canon.core.version import content_version
from canon.identity.access import ROLES, viewer_for
from canon.indexing.indexer import Indexer

ADMIN = viewer_for("boss", ["admin"])
PRODUCT = viewer_for("petra", ["product"])
ORDER = "program/apis/crm/crm-Order.md"


@pytest.fixture
def kb(conn, tmp_path, mini_kb):
    root = tmp_path / "kb"
    shutil.copytree(mini_kb, root)
    (root / ORDER).write_text(
        "---\nservice: crm\ncontroller: OrderController\nrepo:\n  - acme.cms2\n  - Acme.CRM\n"
        "code_commit: 8a1f2c3\nbranch: dev\nbaseline_date: 2026-07-02\nevidence: 源码核实\n"
        "updated: 2026-08-30\n---\n\n# 订单\n",
        encoding="utf-8",
    )
    Indexer(conn).full_rebuild(root)
    return conn, root


ALL = {"crm-Customer", "crm-业务与数据流转", "crm-Order"}


@pytest.mark.parametrize(
    "repo",
    [
        "acme.crm",
        "ACME.Crm",
        "git@git.example.com:acme/acme.crm.git",
        "https://git.example.com/acme/acme.crm.git",
        "git@git.example.com:acme.crm.git",
        " acme.crm/ ",
    ],
)
def test_a_repo_by_name_or_git_url(kb, repo):
    conn, _ = kb
    out = tools.docs_for_repo(conn, ADMIN, repo)
    assert out["repo"].lower() == "acme.crm"
    assert {d["basename"] for d in out["docs"]} == ALL
    assert out["services"] == ["crm"]


def test_each_doc_carries_its_code_baseline_and_version(kb):
    conn, root = kb
    doc = next(d for d in tools.docs_for_repo(conn, ADMIN, "acme.crm")["docs"] if d["basename"] == "crm-Order")
    assert doc == {
        "basename": "crm-Order",
        "path": ORDER,
        "zone": "program/apis",
        "service": "crm",
        "title": "订单",
        "code_commit": "8a1f2c3",
        "branch": "dev",
        "baseline_date": "2026-07-02",
        "updated": "2026-08-30",
        "version": content_version((root / ORDER).read_bytes()),
    }


def test_the_code_baseline_prefers_baseline_commit(conn, tmp_path, mini_kb):
    """库里实际用的是 baseline_commit，其次 commit，最后 code_commit。"""
    root = tmp_path / "kb2"
    shutil.copytree(mini_kb, root)
    (root / ORDER).write_text(
        "---\nservice: crm\ncontroller: X\nrepo: acme.crm\nbaseline_commit: aaa111\ncommit: bbb222\n"
        "code_commit: ccc333\nevidence: e\nupdated: 2026-08-30\n---\n\n# 订单\n",
        encoding="utf-8",
    )
    Indexer(conn).full_rebuild(root)
    doc = next(d for d in tools.docs_for_repo(conn, ADMIN, "acme.crm")["docs"] if d["basename"] == "crm-Order")
    assert doc["code_commit"] == "aaa111"


def test_a_list_valued_repo_matches_every_entry(kb):
    conn, _ = kb
    assert [d["basename"] for d in tools.docs_for_repo(conn, ADMIN, "acme.cms2")["docs"]] == ["crm-Order"]


def test_a_partial_name_does_not_match(kb):
    conn, _ = kb
    assert tools.docs_for_repo(conn, ADMIN, "acme.cr")["docs"] == []


def test_only_visible_docs_come_back(kb):
    conn, _ = kb
    out = tools.docs_for_repo(conn, PRODUCT, "acme.crm")
    assert {d["basename"] for d in out["docs"]} == {"crm-业务与数据流转"}


@pytest.mark.parametrize("role", ROLES)
def test_docs_for_repo_never_leaks_across_the_wall(kb, role):
    conn, _ = kb
    viewer = viewer_for(f"u-{role}", [role])
    for d in tools.docs_for_repo(conn, viewer, "acme.crm")["docs"]:
        assert tools.get_doc(conn, viewer, d["basename"]) is not None, (role, d["basename"])


def test_an_unknown_repo_says_so_without_claiming_absence(kb):
    conn, _ = kb
    out = tools.docs_for_repo(conn, ADMIN, "acme.nothing")
    assert out["docs"] == [] and out["services"] == []
    assert "不等于不存在" in out["hint"]


def test_an_empty_repo_is_refused(kb):
    conn, _ = kb
    with pytest.raises(ValueError):
        tools.docs_for_repo(conn, ADMIN, "   ")


def test_the_limit_is_clamped(kb):
    conn, _ = kb
    assert len(tools.docs_for_repo(conn, ADMIN, "acme.crm", limit=1)["docs"]) == 1
    assert len(tools.docs_for_repo(conn, ADMIN, "acme.crm", limit=0)["docs"]) == 1


def test_docs_for_repo_through_mcp(wb_live):
    token = wb_live.account("u", ["admin"])
    client = wb_live()
    assert {d["basename"] for d in mcp_call(client, token, "docs_for_repo", {"repo": "acme.crm"})["docs"]} == {
        "crm-Customer",
        "crm-业务与数据流转",
    }
    refused = mcp_call(client, token, "docs_for_repo", {"repo": ""})
    assert refused["ok"] is False and "repo" in refused["reason"]


# ── 硬墙：repo 唯一的一篇文档躺在这个人看不见的目录里 ──────────────


def test_a_repo_whose_only_doc_is_invisible_looks_like_unknown(kb):
    """``acme.cms2`` 只有 ``crm-Order`` 一篇，且它在 ``program/apis``——product 看不见。

    product 拿到的结果必须跟「这个仓库压根没人写过」一模一样：docs 空、services 空，
    hint 是「搜不到不等于不存在」，不能露出「其实有篇你看不见」的任何痕迹——
    否则 search_kb / hint 本身就成了探测可见范围之外有没有东西的旁路。
    """
    conn, _ = kb
    out = tools.docs_for_repo(conn, PRODUCT, "acme.cms2")
    assert out["docs"] == [] and out["services"] == []
    assert "不等于不存在" in out["hint"]
    unknown = tools.docs_for_repo(conn, PRODUCT, "acme.nothing-at-all")
    # 两句 hint 的模板必须一致（只是各自回显了调用方自己传入的 repo 名）——
    # 不能一句话区分「其实有但你看不见」与「压根没有」。
    assert out["hint"].replace("acme.cms2", "X") == unknown["hint"].replace(
        "acme.nothing-at-all", "X"
    ), "看得见范围之外的『有』与『没有』必须走同一句模板"


# ── normalize_repo：吃生输入，不许炸 ────────────────────────────


@pytest.mark.parametrize(
    "repo,expected",
    [
        ("acme.crm", "acme.crm"),
        ("acme.crm\\", "acme.crm"),
        ("D:\\code\\acme.crm", "acme.crm"),
        ("repos\\group\\acme.crm.git", "acme.crm"),
        ("ssh://git@git.example.com/acme/acme.crm.git", "acme.crm"),
    ],
)
def test_normalize_repo_handles_backslashes_and_ssh_urls(repo, expected):
    assert tools.normalize_repo(repo).lower() == expected


@pytest.mark.parametrize("odd", ["", "   ", "/", "\\", ":", ".git", None])
def test_normalize_repo_never_crashes_on_odd_input(odd):
    assert tools.normalize_repo(odd) == tools.normalize_repo(odd)  # 只要求不炸


# ── repo 是纯字符串（不是 YAML 列表）时逗号分隔必须都认 ──────
#
# ``scalar()`` 只有拿到 YAML **列表**才会拼成 "a, b"（逗号+空格）；frontmatter 里
# 直接写 ``repo: a,b`` 或 ``repo: a , b`` 时，YAML 把它当一个纯字符串原样存库，
# 逗号两边有没有空格全凭作者手滑。旧版 SQL 假定分隔符一定是 ", "，这两种写法下
# 除第一项外全部被静默吞掉——复审在真实库里复现了这个问题。


@pytest.fixture
def repo_strings_kb(conn, tmp_path, mini_kb):
    """四篇边界样本文档，各自把 ``repo`` 写成一种容易出岔子的形式。"""
    root = tmp_path / "kb-repo-strings"
    shutil.copytree(mini_kb, root)
    base = root / "program" / "apis" / "crm"

    (base / "repo-CommaPlain.md").write_text(
        "---\nservice: crm\ncontroller: CommaPlainController\nrepo: edgea,edgeb\n"
        "evidence: 源码核实\nupdated: 2026-08-30\n---\n\n# CommaPlain\n",
        encoding="utf-8",
    )
    (base / "repo-CommaSpaced.md").write_text(
        "---\nservice: crm\ncontroller: CommaSpacedController\nrepo: edgec , edged\n"
        "evidence: 源码核实\nupdated: 2026-08-30\n---\n\n# CommaSpaced\n",
        encoding="utf-8",
    )
    (base / "repo-ListTwo.md").write_text(
        "---\nservice: crm\ncontroller: ListTwoController\nrepo:\n  - edgee\n  - edgef\n"
        "evidence: 源码核实\nupdated: 2026-08-30\n---\n\n# ListTwo\n",
        encoding="utf-8",
    )
    (base / "repo-SubstringSafety.md").write_text(
        "---\nservice: crm\ncontroller: SubstringController\nrepo: edgecrm-admin\n"
        "evidence: 源码核实\nupdated: 2026-08-30\n---\n\n# SubstringSafety\n",
        encoding="utf-8",
    )
    Indexer(conn).full_rebuild(root)
    return conn, root


def _basenames(conn, repo: str) -> set[str]:
    return {d["basename"] for d in tools.docs_for_repo(conn, ADMIN, repo)["docs"]}


def test_a_plain_string_with_bare_commas_matches_every_entry(repo_strings_kb):
    """``repo: edgea,edgeb``（纯字符串，逗号两边都没空格）：两项都要能查到。"""
    conn, _ = repo_strings_kb
    assert "repo-CommaPlain" in _basenames(conn, "edgea")
    assert "repo-CommaPlain" in _basenames(conn, "edgeb")


def test_a_plain_string_with_spaced_commas_matches_every_entry(repo_strings_kb):
    """``repo: edgec , edged``（逗号两边都有空格）：两项都要能查到。"""
    conn, _ = repo_strings_kb
    assert "repo-CommaSpaced" in _basenames(conn, "edgec")
    assert "repo-CommaSpaced" in _basenames(conn, "edged")


def test_a_yaml_list_still_matches_every_entry(repo_strings_kb):
    """YAML 列表这条老路必须照旧：不能为了修字符串分支把列表那条路弄坏。"""
    conn, _ = repo_strings_kb
    assert "repo-ListTwo" in _basenames(conn, "edgee")
    assert "repo-ListTwo" in _basenames(conn, "edgef")


def test_substring_safety_holds_across_a_hyphen_boundary(repo_strings_kb):
    """``edgecrm`` 不能命中 ``edgecrm-admin``；查完整名字 ``edgecrm-admin`` 必须命中。

    去空格合并分隔符之后子串安全性不能跟着松动——两边都要用同一对分隔符框住，
    不能让「去掉空格」顺带把定界符也去掉了。
    """
    conn, _ = repo_strings_kb
    assert "repo-SubstringSafety" not in _basenames(conn, "edgecrm")
    assert "repo-SubstringSafety" in _basenames(conn, "edgecrm-admin")
