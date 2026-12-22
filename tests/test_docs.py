"""文档跟着代码走：变量、工具、规则漏写一个，或者链接指空了，这里会红。"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

from canon.agent.toolspec import names
from canon.core.layout import DEFAULT_RULES, KINDS, parse_layout
from canon.parse.render import slug

ROOT = Path(__file__).parent.parent
PAGES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
ENV = re.compile(r"CANON_[A-Z][A-Z_]*[A-Z]")


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def test_every_setting_is_documented_and_every_documented_one_exists():
    code = set(ENV.findall(_text("src/canon/core/config.py"))) | {"CANON_SECRET_KEY"}
    table = set(re.findall(r"^\| `(CANON_\w+)` \|", _text("docs/configuration.md"), re.M))
    assert code - table == {"CANON_ENV_FILE"}, "这一个写在表格上面的说明里"
    assert table <= code
    assert "CANON_ENV_FILE" in _text("docs/configuration.md")
    for page in [*PAGES, ROOT / ".env.example"]:
        assert set(ENV.findall(page.read_text(encoding="utf-8"))) <= code, page.name


def test_every_mcp_tool_is_documented():
    documented = set(re.findall(r"`([a-z_]+)`", _text("docs/mcp.md")))
    assert set(names("mcp")) <= documented


def test_every_rule_and_kind_is_documented():
    text = _text("docs/conventions.md")
    for word in (*DEFAULT_RULES, *KINDS):
        assert f"| `{word}` |" in text, word
    for rule, level in DEFAULT_RULES.items():
        assert f"| `{rule}` | {level} |" in text


@pytest.mark.parametrize("page", ["README.md", "docs/conventions.md"])
def test_sample_canon_toml_is_valid(page):
    samples = re.findall(r"```toml\n(.*?)```", _text(page), re.S)
    assert samples
    for sample in samples:
        assert tomllib.loads(sample) and parse_layout(sample).sections


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_links_resolve(page):
    text = re.sub(r"`[^`\n]+`", "", page.read_text(encoding="utf-8"))  # 行内代码里的是写法示例
    for href in [*re.findall(r"\]\(([^)\s]+)\)", text), *re.findall(r'(?:src|href)="([^"]+)"', text)]:
        if re.match(r"[a-z]+:", href):
            continue
        path, _, anchor = href.partition("#")
        target = (page.parent / path).resolve() if path else page
        assert target.exists(), f"{page.name} → {href}"
        if anchor:
            headings = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), re.M)
            assert anchor in {slug(h.replace("`", "")).lower() for h in headings}, f"{page.name} → {href}"


def test_the_lark_page_lists_what_the_bot_needs():
    text = _text("docs/lark.md")
    for word in (
        "im:message.p2p_msg:readonly", "im:message:send_as_bot", "im:message.group_at_msg:readonly", "cardkit:card:write",
        "im.message.receive_v1", "application.bot.menu_v6", "card.action.trigger", "/api/auth/lark/callback",
    ):
        assert word in text, word
