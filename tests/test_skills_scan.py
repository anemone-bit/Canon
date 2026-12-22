"""技能包的凭据扫描：纯函数。"""

from __future__ import annotations

import dataclasses

import pytest

from canon.skills.scan import RULES, TEXT_MAX_BYTES, Finding, is_placeholder, mask, scan, scan_text


@pytest.mark.parametrize("rule,line", [
    ("private_key", "-----BEGIN OPENSSH PRIVATE KEY-----"),
    ("private_key", "-----BEGIN PRIVATE KEY-----"),
    ("aws_key", "key = AKIAABCDEFGHIJKLMNOP"),
    ("openai_key", "OPENAI=sk-abcdefghijklmnopqrstuv"),
    ("github_token", "t = ghp_" + "a" * 36),
    ("gitlab_token", "glpat-" + "a" * 20),
    ("slack_token", "xoxb-123-456-abcdef"),
    ("assignment", 'password = "Abcd1234xyz"'),
    ("bearer", "Authorization: Bearer abcdefghijklmnopqrstuvwxyz123456"),
    ("url_credentials", "mysql://admin:s3cretpw@db.example.com/x"),
])
def test_each_rule_hits(rule, line):
    assert [f.rule for f in scan_text("a.py", line)] == [rule]


def test_rules_constant_lists_every_rule():
    assert RULES == ("private_key", "aws_key", "openai_key", "github_token", "gitlab_token",
                     "slack_token", "assignment", "bearer", "url_credentials")


@pytest.mark.parametrize("line", [
    'password = ""', 'password = "..."', 'password = "<your password>"', 'token = "xxx"',
    'secret = "changeme"', 'api_key = "your_api_key"', 'token = "${TOKEN}"', 'password = "********"',
    "token = token", "password = get_password()", 'token = os.environ["X"]', "sk-short",
])
def test_placeholders_and_code_do_not_hit(line):
    assert scan_text("a.py", line) == []


def test_unquoted_value_counts_only_in_config_files():
    assert scan_text("settings.ini", "password=Abcd1234") and not scan_text("a.py", "password=Abcd1234")


@pytest.mark.parametrize("path", [
    ".env", ".env.local", "conf/.env.prod", "a.toml", "a.ini", "a.cfg", "a.conf",
    "a.properties", "a.yaml", "a.yml", "a.env", "a.json", "CONFIG.TOML",
])
def test_config_files_accept_unquoted_values(path):
    assert [f.rule for f in scan_text(path, "API_KEY=Abcd1234xyz")] == ["assignment"]


def test_key_name_is_case_insensitive_and_substring():
    assert scan_text("a.py", 'DB_PASSWORD = "Abcd1234xyz"')
    assert scan_text("a.py", "'sessionId': 'Abcd1234xyz'")
    assert scan_text("a.json", '"Authorization": "Basic Zm9vOmJhcg=="')
    assert scan_text("a.py", 'cookie: "sid=abcdef123456"')


def test_placeholders_in_unquoted_config_values():
    for value in ("", "...", "<your token>", "xxxx", "changeme", "your_token_here", "your-token", "${TOKEN}", "$$$$$$"):
        assert scan_text("a.env", f"TOKEN={value}") == [], value


def test_is_placeholder():
    for value in ("", "...", "<x>", "<your password>", "xxx", "XXXXXXXX", "changeme", "ChangeMe",
                  "your_key", "your-key", "YOUR_KEY", "${A}", "aaaaaa", "******"):
        assert is_placeholder(value), value
    for value in ("Abcd1234xyz", "hunter2", "xxxy", "s3cret"):
        assert not is_placeholder(value), value


def test_masking_and_location():
    [f] = scan_text("bin/x.py", "x = 1\npassword = 'Abcd1234xyz'\n")
    assert (f.path, f.line, f.masked) == ("bin/x.py", 2, "Abcd…（共 11 位）")
    assert f.as_dict() == {"path": "bin/x.py", "line": 2, "rule": "assignment", "masked": "Abcd…（共 11 位）"}


def test_mask_never_reveals_more_than_four_characters():
    assert mask("abcdefgh") == "abcd…（共 8 位）"
    assert mask("ab") == "ab…（共 2 位）"


def test_masked_text_does_not_contain_the_secret():
    [f] = scan_text("a.py", 'password = "Abcd1234xyz"')
    assert "1234xyz" not in f.masked


def test_one_finding_per_rule_per_line():
    line = "a=AKIAABCDEFGHIJKLMNOP b=AKIAQRSTUVWXYZ234567"
    assert [f.rule for f in scan_text("a.py", line)] == ["aws_key"]
    # 同一行命中两条不同的规则，各记一条
    line = 'token = "ghp_' + "a" * 36 + '"'
    assert sorted(f.rule for f in scan_text("a.py", line)) == ["assignment", "github_token"]


def test_finding_is_frozen():
    f = Finding("a", 1, "aws_key", "AKIA…（共 20 位）")
    with pytest.raises(dataclasses.FrozenInstanceError):
        f.line = 2  # type: ignore[misc]


def test_crlf_and_line_numbers():
    fs = scan_text("a.py", "ok\r\nok\r\npassword = 'Abcd1234xyz'\r\n")
    assert [f.line for f in fs] == [3]


def test_url_without_password_does_not_hit():
    assert scan_text("a.py", "https://example.com/path") == []
    assert scan_text("a.py", "git@github.com:org/repo.git") == []
    assert scan_text("a.py", "ssh://git@host/repo") == []


def test_short_bearer_does_not_hit():
    assert scan_text("a.py", "Authorization: Bearer <token>") == []
    assert scan_text("a.py", "Authorization: Bearer abc") == []


def test_binary_and_huge_files_are_skipped():
    assert scan([("a.bin", b"\xff\xfe password='Abcd1234xyz'"), ("b.txt", b"x" * (TEXT_MAX_BYTES + 1))]) == []


def test_scan_walks_entries_in_order():
    found = scan([
        ("a.txt", b"nothing here"),
        ("b.py", "password = 'Abcd1234xyz'".encode()),
        ("c.env", b"x=1\nTOKEN=Abcd1234xyz"),
    ])
    assert [(f.path, f.line) for f in found] == [("b.py", 1), ("c.env", 2)]


def test_file_exactly_at_the_limit_is_scanned():
    body = b"password = 'Abcd1234xyz'\n"
    pad = b"#" * (TEXT_MAX_BYTES - len(body))
    assert len(scan([("a.py", body + pad)])) == 1


def test_utf8_bom_is_tolerated():
    assert scan([("a.env", b"\xef\xbb\xbfTOKEN=Abcd1234xyz")])


def test_very_long_lines_do_not_blow_up():
    import time

    start = time.monotonic()
    for line in ("password" * 20000, "a" * 200000, "http://" * 20000, "token=${" * 20000, "token:a=" * 20000):
        scan_text("a.env", line)
    assert time.monotonic() - start < 20
    # 超长行里靠后的凭据照样扫得到
    assert scan_text("a.js", "x" * 10000 + " ghp_" + "a" * 36)


@pytest.mark.parametrize("path,line", [
    ("a.py", 'connect(token=tok, password="Abcd1234xyz")'),
    ("a.py", 'cfg = {"token": tok, "password": "Abcd1234xyz"}'),
    ("a.py", 'password: str = "Abcd1234xyz"'),
    ("a.ts", 'const token: string = "Abcd1234xyz";'),
    ("a.js", 'a={token:e.token,password:"Abcd1234xyz"}'),
    ("a.json", '{"token": null, "password": "Abcd1234xyz"}'),
    ("a.json", '{"token": tok, "password": "Abcd1234xyz"}'),
    ("a.yaml", "token: false\npassword: 'Abcd1234xyz'"),
])
def test_quoted_literal_after_an_unquoted_value_or_type_annotation(path, line):
    findings = scan_text(path, line)
    assert [f.rule for f in findings] == ["assignment"]
    assert findings[0].masked == "Abcd…（共 11 位）"


def test_json_null_alone_is_not_a_credential():
    assert scan_text("a.json", '{"token": null}') == []
    assert scan_text("a.env", "TOKEN=false") == []


def test_type_annotation_placeholders_still_do_not_hit():
    assert scan_text("a.py", 'password: str = ""') == []
    assert scan_text("a.py", "password: str = os.environ['X']") == []
    assert scan_text("a.ts", 'const token: string = "xxx";') == []
