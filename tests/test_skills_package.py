"""技能安装包：解包、剥离、限额、预检、确定性定稿。"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import zipfile
from pathlib import Path

import pytest

from canon.skills.package import (
    MANIFEST,
    MAX_FILE_BYTES,
    MAX_FILES,
    Entry,
    PackageError,
    apply_ignores,
    changed_paths,
    check_limits,
    draft_path,
    finalize,
    load_entries,
    normalize_path,
    package_path,
    precheck,
    read_files,
    read_member,
    read_zip,
    strip_top_dir,
    unified_diff,
    write_atomic,
)

# 墙钟上限只是防卡死的护栏，不是性能基准：这些用例的坏实现以前要跑 20 秒到几小时，
# 15 秒足以把它们拦下来。收紧到 1–5 秒在 pytest -n auto 下会因机器忙而抖动误报。
HANG_GUARD_S = 15.0

MIB = 1024 * 1024
FM_TESTER_GITIGNORE = (
    "config.local.toml\ntestusers*.csv\nmy-tester-report/\nspike/\n__pycache__/\n*.py[cod]\n"
    ".venv/\n*.egg-info/\n.pytest_cache/\n.tokens/\nleases.json\n*.lock\n.token-*\n"
)
SKILL_MD = "---\nname: my-tester\ndescription: 打 beta 接口\n---\n# my-tester\n"


def make_zip(files: dict[str, bytes | str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for path, data in files.items():
            zf.writestr(path, data)
    return buf.getvalue()


def entries_of(files: dict[str, bytes | str]) -> list[Entry]:
    return [Entry(p, d.encode() if isinstance(d, str) else d) for p, d in files.items()]


def kept_paths(files: dict[str, bytes | str]) -> list[str]:
    kept, _ = apply_ignores(entries_of(files))
    return sorted(e.path for e in kept)


# ── 路径与 zip 条目检查 ───────────────────────────────────────────────────


@pytest.mark.parametrize("bad", ["../x", "/abs/x", "C:/x", "a\\b", "a/../../b", "a/\x01b"])
def test_bad_paths_are_rejected(bad):
    shown = bad.replace("\x01", "\\x01")
    with pytest.raises(PackageError) as exc:
        normalize_path(bad)
    assert any(shown in p for p in exc.value.problems)
    # 经 zip、经文件夹上传，一样挡
    if not (os.sep == "\\" and "\\" in bad):  # zipfile 在 Windows 上读 zip 时会把反斜杠换成斜杠，线上（Linux）不会
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            info = zipfile.ZipInfo("placeholder")
            info.filename = bad
            zf.writestr(info, b"x")
        with pytest.raises(PackageError) as exc:
            read_zip(buf.getvalue(), max_bytes=MIB)
        assert any(shown in p for p in exc.value.problems)
    with pytest.raises(PackageError) as exc:
        read_files([(bad, b"x")], max_bytes=MIB)
    assert any(shown in p for p in exc.value.problems)


def test_normalize_path_strips_leading_dot_slash_and_rejects_empty():
    assert normalize_path("./bin/x.py") == "bin/x.py"
    assert normalize_path("a/b.txt") == "a/b.txt"
    for bad in ("", "./", "a//b", "a/./b"):
        with pytest.raises(PackageError):
            normalize_path(bad)


def test_all_bad_entries_are_collected_in_one_error():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(zipfile.ZipInfo("../a"), b"x")
        zf.writestr(zipfile.ZipInfo("ok.txt"), b"x")
        zf.writestr(zipfile.ZipInfo("/b"), b"x")
    with pytest.raises(PackageError) as exc:
        read_zip(buf.getvalue(), max_bytes=MIB)
    assert len(exc.value.problems) == 2


def test_symlink_and_non_utf8_names_are_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        link = zipfile.ZipInfo("link")
        link.external_attr = 0o120777 << 16
        zf.writestr(link, "target")
    with pytest.raises(PackageError) as exc:
        read_zip(buf.getvalue(), max_bytes=MIB)
    assert any("link" in p and "符号链接" in p for p in exc.value.problems)

    device = io.BytesIO()
    with zipfile.ZipFile(device, "w") as zf:
        info = zipfile.ZipInfo("dev")
        info.external_attr = 0o020666 << 16
        zf.writestr(info, b"")
    with pytest.raises(PackageError):
        read_zip(device.getvalue(), max_bytes=MIB)

    # 非 ASCII 名字：先让 zipfile 写（它会设 UTF-8 标志），再把本地头与中央目录里的 0x800 清掉
    raw = bytearray(make_zip({"中文.txt": b"hi"}))
    assert read_zip(bytes(raw), max_bytes=MIB)[0].path == "中文.txt"
    local = raw.find(b"PK\x03\x04")
    central = raw.find(b"PK\x01\x02")
    for flag_at in (local + 6, central + 8):
        flags = int.from_bytes(raw[flag_at : flag_at + 2], "little")
        assert flags & 0x800
        raw[flag_at : flag_at + 2] = (flags & ~0x800).to_bytes(2, "little")
    with pytest.raises(PackageError) as exc:
        read_zip(bytes(raw), max_bytes=MIB)
    assert any("UTF-8" in p for p in exc.value.problems)


def test_zip_bomb_rejected_but_small_compressible_text_ok():
    with pytest.raises(PackageError) as exc:
        read_zip(make_zip({"zeros.bin": bytes(2 * MIB)}), max_bytes=50 * MIB)
    assert any("zeros.bin" in p and "压缩" in p for p in exc.value.problems)
    entries = read_zip(make_zip({"zeros.txt": bytes(50 * 1024)}), max_bytes=50 * MIB)
    assert len(entries[0].data) == 50 * 1024


def test_directory_entries_are_skipped_and_duplicates_rejected():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("bin/", b"")
        zf.writestr("bin/x.py", b"1")
    assert [e.path for e in read_zip(buf.getvalue(), max_bytes=MIB)] == ["bin/x.py"]

    dup = io.BytesIO()
    with zipfile.ZipFile(dup, "w") as zf:
        zf.writestr("a.txt", b"1")
        with pytest.warns(UserWarning):
            zf.writestr("a.txt", b"2")
    with pytest.raises(PackageError) as exc:
        read_zip(dup.getvalue(), max_bytes=MIB)
    assert any("a.txt" in p and "重复" in p for p in exc.value.problems)

    with pytest.raises(PackageError):
        read_files([("a", b"1"), ("a/b", b"2")], max_bytes=MIB)


def test_not_a_zip():
    with pytest.raises(PackageError):
        read_zip(b"not a zip at all", max_bytes=MIB)


def test_limits_apply_after_stripping():
    big = os.urandom(2 * MIB)
    ok = make_zip({"SKILL.md": SKILL_MD, ".venv/lib/big": big})
    result = precheck(read_zip(ok, max_bytes=MIB), max_bytes=MIB)
    assert [e.path for e in result.entries] == ["SKILL.md"]
    assert result.stripped[0]["path"] == ".venv/lib/big"

    too_big = make_zip({"SKILL.md": SKILL_MD, "data.bin": os.urandom(MIB + MIB // 2)})
    with pytest.raises(PackageError):
        precheck(read_zip(too_big, max_bytes=MIB), max_bytes=MIB)


def test_file_count_and_single_file_limits():
    many = {"SKILL.md": SKILL_MD, **{f"f{i}.txt": "x" for i in range(MAX_FILES)}}
    assert len(many) == MAX_FILES + 1
    with pytest.raises(PackageError):
        precheck(read_zip(make_zip(many), max_bytes=50 * MIB), max_bytes=50 * MIB)
    many.pop("f0.txt")
    assert len(precheck(read_zip(make_zip(many), max_bytes=50 * MIB), max_bytes=50 * MIB).entries) == MAX_FILES

    with pytest.raises(PackageError):
        read_zip(make_zip({"big.bin": os.urandom(MAX_FILE_BYTES + 1)}), max_bytes=50 * MIB)
    # 刚好 5 MiB 可以
    entries = read_zip(make_zip({"big.bin": os.urandom(MAX_FILE_BYTES)}), max_bytes=50 * MIB)
    check_limits(entries, max_bytes=50 * MIB)
    # 文件夹上传没有解压这一步，单个超限由 check_limits 挡
    with pytest.raises(PackageError):
        check_limits([Entry("big.bin", bytes(MAX_FILE_BYTES + 1))], max_bytes=50 * MIB)


def test_raw_cap():
    with pytest.raises(PackageError):
        read_zip(b"x" * (1024 * 4 + 1), max_bytes=1024)
    with pytest.raises(PackageError):
        read_files([("a", b"x" * (1024 * 4 + 1))], max_bytes=1024)


def test_single_top_dir_is_stripped():
    entries = read_zip(
        make_zip({"my-tester/SKILL.md": SKILL_MD, "my-tester/bin/x.py": "1"}), max_bytes=MIB
    )
    assert sorted(e.path for e in strip_top_dir(entries)) == ["SKILL.md", "bin/x.py"]
    # 根上有文件、或有两个顶层目录：不剥
    mixed = entries_of({"SKILL.md": "x", "bin/x.py": "1"})
    assert [e.path for e in strip_top_dir(mixed)] == ["SKILL.md", "bin/x.py"]
    two = entries_of({"a/SKILL.md": "x", "b/x.py": "1"})
    assert [e.path for e in strip_top_dir(two)] == ["a/SKILL.md", "b/x.py"]
    assert strip_top_dir([]) == []


def test_folder_upload_entries():
    entries = read_files(
        [("my-tester/SKILL.md", SKILL_MD.encode()), ("my-tester/bin/x.py", b"print(1)")], max_bytes=MIB
    )
    assert sorted(e.path for e in strip_top_dir(entries)) == ["SKILL.md", "bin/x.py"]
    with pytest.raises(PackageError):
        read_files([("my-tester/../x", b"1")], max_bytes=MIB)


# ── 剥离 ─────────────────────────────────────────────────────────────────


def test_fm_tester_gitignore():
    files = [
        "SKILL.md",
        "bin/mytest.py",
        ".gitignore",
        "config.local.toml.example",
        "config.local.toml",
        "testusers-x.csv",
        ".tokens/a",
        "leases.json",
        "my-tester-report/r.md",
        "spike/x.py",
        "__pycache__/a.pyc",
    ]
    entries = [Entry(p, FM_TESTER_GITIGNORE.encode() if p == ".gitignore" else b"x") for p in files]
    kept, stripped = apply_ignores(entries)
    assert sorted(e.path for e in kept) == sorted(
        ["SKILL.md", "bin/mytest.py", ".gitignore", "config.local.toml.example"]
    )
    assert {s["path"] for s in stripped} == set(files) - {e.path for e in kept}
    assert all(s["reason"] for s in stripped)
    reasons = {s["path"]: s["reason"] for s in stripped}
    assert reasons["config.local.toml"].startswith(".gitignore（.gitignore：config.local.toml）")
    assert reasons["__pycache__/a.pyc"].startswith(".gitignore（")


def test_negation_anchor_nested_and_doublestar():
    files = {
        ".gitignore": "*.log\n!keep.log\n/build\ndocs/**/draft.md\n",
        "sub/.gitignore": "*.tmp\n",
        "a.log": "x",
        "keep.log": "x",
        "build/x": "x",
        "sub/build/x": "x",
        "sub/a.tmp": "x",
        "a.tmp": "x",
        "docs/a/b/draft.md": "x",
        "docs/draft.md": "x",
        "docs/a/final.md": "x",
    }
    assert kept_paths(files) == sorted(
        [".gitignore", "sub/.gitignore", "keep.log", "sub/build/x", "a.tmp", "docs/a/final.md"]
    )


def test_gitignore_directory_pattern_only_matches_directories():
    files = {".gitignore": "out/\n", "out": "a file called out", "x/out/y": "1", "keep": "1"}
    assert kept_paths(files) == [".gitignore", "keep", "out"]


def test_gitignore_cannot_reinclude_inside_an_ignored_directory():
    files = {".gitignore": "secret/\n!secret/ok.txt\n", "secret/ok.txt": "x", "a.txt": "x"}
    assert kept_paths(files) == [".gitignore", "a.txt"]


def test_gitignore_inside_ignored_directory_is_not_consulted():
    files = {"SKILL.md": "x", ".venv/.gitignore": "*\n", ".venv/lib/a": "x"}
    kept, stripped = apply_ignores(entries_of(files))
    assert [e.path for e in kept] == ["SKILL.md"]
    assert all(s["reason"].startswith("固定黑名单（.venv/）") for s in stripped)


def test_gitignore_files_themselves_are_kept_even_if_a_rule_matches():
    assert kept_paths({".gitignore": ".*\n", ".hidden": "x", "a": "1"}) == [".gitignore", "a"]


def test_blocklist_without_gitignore():
    stripped_names = [
        ".git/config",
        ".env",
        "id_rsa",
        "x.pem",
        "node_modules/a/b.js",
        ".DS_Store",
        "config.local.toml",
        "deep/dir/server.key",
        "id_ed25519.pub",
        "Thumbs.db",
        "__pycache__/m.pyc",
    ]
    kept_names = [".env.example", "config.local.toml.example", "README.md", ".env.sample", "config.local.yaml.template"]
    entries = entries_of({p: "x" for p in stripped_names + kept_names})
    kept, stripped = apply_ignores(entries)
    assert sorted(e.path for e in kept) == sorted(kept_names)
    assert {s["path"] for s in stripped} == set(stripped_names)
    assert all(s["reason"].startswith("固定黑名单（") for s in stripped)
    assert {s["path"]: s["reason"] for s in stripped}["config.local.toml"] == "固定黑名单（config.local.*）"
    # 没有被模板豁免的 .env.production 要剥
    assert kept_paths({".env.production": "x", ".env.local.example": "x"}) == [".env.local.example"]


def test_manifest_in_upload_is_stripped():
    files = {"SKILL.md": "x", MANIFEST: "{}", f"sub/{MANIFEST}": "{}"}
    kept, stripped = apply_ignores(entries_of(files))
    assert [e.path for e in kept] == ["SKILL.md"]
    assert {s["path"]: s["reason"] for s in stripped} == {
        MANIFEST: "服务端定稿时重写",
        f"sub/{MANIFEST}": "服务端定稿时重写",
    }


# ── 预检 ─────────────────────────────────────────────────────────────────


def test_precheck_reads_skill_md_toml_version_and_findings():
    entries = entries_of(
        {
            "SKILL.md": SKILL_MD,
            "canon-skill.toml": 'version = "1.1.0"\nneeds_canon = true\n',
            "VERSION": "1.0.9\n",
            "bin/x.py": 'password = "Abcd1234xyz"\n',
            ".env": "A=1",
        }
    )
    result = precheck(entries, max_bytes=MIB)
    assert result.name == "my-tester"
    assert result.description == "打 beta 接口"
    assert result.skill_md == "# my-tester\n"
    assert result.toml_card == {"version": "1.1.0", "needs_canon": True}
    assert result.version_file == "1.0.9"
    assert len(result.findings) == 1
    assert result.findings[0]["rule"] == "assignment"
    assert result.findings[0]["path"] == "bin/x.py"
    assert "Abcd1234xyz" not in json.dumps(result.findings)
    assert [e.path for e in result.entries] == ["SKILL.md", "VERSION", "bin/x.py", "canon-skill.toml"]
    assert result.stripped == ({"path": ".env", "reason": "固定黑名单（.env）"},)
    assert [f["path"] for f in result.files] == [e.path for e in result.entries]
    by_path = {f["path"]: f for f in result.files}
    assert by_path["VERSION"]["size"] == 6
    assert by_path["VERSION"]["sha256"] == hashlib.sha256(b"1.0.9\n").hexdigest()
    assert result.total_bytes == sum(len(e.data) for e in result.entries)


def test_precheck_without_toml_or_version():
    result = precheck(entries_of({"SKILL.md": SKILL_MD}), max_bytes=MIB)
    assert result.toml_card is None
    assert result.version_file is None
    assert result.findings == ()


def test_precheck_strips_top_dir_before_everything():
    result = precheck(entries_of({"my-tester/SKILL.md": SKILL_MD, "my-tester/.env": "x"}), max_bytes=MIB)
    assert [e.path for e in result.entries] == ["SKILL.md"]
    assert result.stripped[0]["path"] == ".env"


def test_precheck_rejects_missing_skill_md_and_bad_toml():
    with pytest.raises(PackageError) as exc:
        precheck(entries_of({"README.md": "x"}), max_bytes=MIB)
    assert "SKILL.md" in exc.value.reason

    # SKILL.md 不在根上（两个顶层目录没法剥）
    with pytest.raises(PackageError) as exc:
        precheck(entries_of({"a/SKILL.md": SKILL_MD, "b/x": "1"}), max_bytes=MIB)
    assert "SKILL.md" in exc.value.reason

    with pytest.raises(PackageError) as exc:
        precheck(entries_of({"SKILL.md": SKILL_MD, "canon-skill.toml": 'version = "1.0.0"\nneeds_canon = = 1\n'}), max_bytes=MIB)
    assert any("canon-skill.toml 第 2 行" in p for p in exc.value.problems)

    # 字段类型不对：同样指到行号
    with pytest.raises(PackageError) as exc:
        precheck(entries_of({"SKILL.md": SKILL_MD, "canon-skill.toml": 'version = "1.0.0"\nneeds_canon = "yes"\n'}), max_bytes=MIB)
    assert any("canon-skill.toml 第 2 行" in p for p in exc.value.problems)

    with pytest.raises(PackageError) as exc:
        precheck(entries_of({"SKILL.md": "# no frontmatter\n"}), max_bytes=MIB)
    assert "frontmatter" in exc.value.reason

    with pytest.raises(PackageError):
        precheck([Entry("SKILL.md", b"\xff\xfe\x00bad")], max_bytes=MIB)


# ── 定稿与读包 ────────────────────────────────────────────────────────────


def test_finalize_is_deterministic_and_manifest_matches():
    entries = entries_of({"SKILL.md": SKILL_MD, "bin/x.py": "print(1)\n", "中文.md": "你好"})
    built_at = "2026-12-09T15:00:00+08:00"
    a, m = finalize(entries, name="my-tester", version="1.0.0", built_at=built_at)
    b, _ = finalize(list(reversed(entries)), name="my-tester", version="1.0.0", built_at=built_at)
    assert a == b
    with zipfile.ZipFile(io.BytesIO(a)) as zf:
        assert MANIFEST in zf.namelist()
        assert zf.namelist() == sorted(zf.namelist())
        assert all(i.date_time == (1980, 1, 1, 0, 0, 0) for i in zf.infolist())
        assert all(i.external_attr >> 16 == 0o100644 for i in zf.infolist())
        assert all(i.compress_type == zipfile.ZIP_DEFLATED for i in zf.infolist())
        manifest = json.loads(zf.read(MANIFEST).decode("utf-8"))
    assert manifest == m
    assert m["files"] == {e.path: hashlib.sha256(e.data).hexdigest() for e in entries}
    assert (m["name"], m["version"], m["built_at"]) == ("my-tester", "1.0.0", built_at)
    assert "site" not in m
    assert MANIFEST not in m["files"]
    with zipfile.ZipFile(io.BytesIO(a)) as zf:
        raw = zf.read(MANIFEST).decode("utf-8")
    assert raw == json.dumps(m, sort_keys=True, indent=2, ensure_ascii=False)

    c, m2 = finalize(entries, name="my-tester", version="1.0.0", built_at=built_at, site="https://canon.example.com")
    assert m2["site"] == "https://canon.example.com"
    assert c != a

    # 自己写的包能被 read_zip 原样读回（路径、符号链接、标志位都合规）
    assert {e.path for e in read_zip(a, max_bytes=MIB)} == {*(e.path for e in entries), MANIFEST}


def test_finalize_refuses_a_manifest_entry():
    with pytest.raises(ValueError):
        finalize([Entry(MANIFEST, b"{}")], name="x", version="1.0.0", built_at="t")


def test_paths_and_atomic_write(tmp_path: Path):
    assert draft_path(tmp_path, 7) == tmp_path / ".drafts" / "7.zip"
    assert package_path(tmp_path, "my-tester", "1.0.0") == tmp_path / "my-tester" / "1.0.0.zip"
    for bad in ("../x", "a/b", ".drafts", ""):
        with pytest.raises(ValueError):
            package_path(tmp_path, bad, "1.0.0")
    with pytest.raises(ValueError):
        package_path(tmp_path, "x", "../1.0.0")

    target = package_path(tmp_path, "my-tester", "1.0.0")
    write_atomic(target, b"one")
    write_atomic(target, b"two")
    assert target.read_bytes() == b"two"
    assert [p.name for p in target.parent.iterdir()] == ["1.0.0.zip"]


def test_write_atomic_cleans_up_when_replace_fails(tmp_path: Path, monkeypatch):
    target = tmp_path / "d" / "a.zip"

    def boom(src, dst):
        raise OSError("nope")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        write_atomic(target, b"x")
    assert list(target.parent.iterdir()) == []


def build_package(tmp_path: Path, name: str, files: dict[str, bytes | str], version: str) -> Path:
    data, _ = finalize(entries_of(files), name="my-tester", version=version, built_at="2026-12-09T15:00:00+08:00")
    path = package_path(tmp_path, name, version)
    write_atomic(path, data)
    return path


def test_read_member_changed_paths_and_unified_diff(tmp_path: Path):
    old_files = {"SKILL.md": "# a\nline2\n", "old.md": "gone\n", "keep.txt": "same\n", "img.bin": b"\x00\x01\x02"}
    new_files = {
        "SKILL.md": "# a\nline2 changed\n",
        "bin/new.py": "print(1)\n",
        "keep.txt": "same\n",
        "img.bin": b"\x00\x01\x03",
        "new.png": b"\x89PNG\x00",
    }
    old = build_package(tmp_path, "my-tester", old_files, "1.0.0")
    new = build_package(tmp_path, "my-tester", new_files, "1.0.1")

    assert read_member(new, "SKILL.md") == b"# a\nline2 changed\n"
    assert read_member(new, "nope.md") is None
    assert read_member(new, MANIFEST) is not None

    def files_of(path: Path):
        return [
            {"path": e.path, "size": len(e.data), "sha256": hashlib.sha256(e.data).hexdigest()}
            for e in load_entries(path)
            if e.path != MANIFEST
        ]

    assert changed_paths(files_of(old), files_of(new)) == {
        "added": ["bin/new.py", "new.png"],
        "modified": ["SKILL.md", "img.bin"],
        "removed": ["old.md"],
    }
    assert changed_paths([], files_of(new))["added"] == sorted(f["path"] for f in files_of(new))

    diff = unified_diff(old, new)
    assert "--- a/SKILL.md" in diff
    assert "+++ b/SKILL.md" in diff
    assert "-line2\n" in diff and "+line2 changed\n" in diff
    assert "--- /dev/null" in diff
    assert "+++ b/bin/new.py" in diff
    assert "+print(1)\n" in diff
    assert "--- a/old.md" in diff
    assert "+++ /dev/null" in diff
    assert "Binary files a/img.bin and b/img.bin differ" in diff
    assert "Binary files a/new.png and b/new.png differ" in diff
    assert "keep.txt" not in diff
    assert MANIFEST not in diff

    # 第一版：没有 old，全算新增
    first = unified_diff(None, old)
    assert "--- /dev/null" in first and "+++ b/SKILL.md" in first
    assert MANIFEST not in first
    assert unified_diff(new, new) == ""


def test_unified_diff_handles_missing_trailing_newline_and_non_utf8(tmp_path: Path):
    old = build_package(tmp_path, "a", {"SKILL.md": "x\ny", "latin.txt": b"caf\xe9"}, "1.0.0")
    new = build_package(tmp_path, "a", {"SKILL.md": "x\nz", "latin.txt": b"caf\xe8"}, "1.0.1")
    diff = unified_diff(old, new)
    assert "-y\n\\ No newline at end of file\n+z\n\\ No newline at end of file\n" in diff
    assert "Binary files a/latin.txt and b/latin.txt differ" in diff


# ── 累计大小上限与 __MACOSX ────────────────────────────────────────────────


def test_cumulative_uncompressed_size_is_capped():
    # 每个条目都远小于 MAX_FILE_BYTES，合计超过 max_bytes × RAW_FACTOR（1024 × 4 = 4096）
    over = make_zip({"a.txt": bytes(3000), "b.txt": bytes(3000)})
    with pytest.raises(PackageError) as exc:
        read_zip(over, max_bytes=1024)
    assert "解压后太大" in exc.value.reason

    # 刚好等于上限可以，多一个字节就不行
    assert len(read_zip(make_zip({"a.txt": bytes(2048), "b.txt": bytes(2048)}), max_bytes=1024)) == 2
    with pytest.raises(PackageError) as exc:
        read_zip(make_zip({"a.txt": bytes(2048), "b.txt": bytes(2049)}), max_bytes=1024)
    assert "解压后太大" in exc.value.reason

    # 会被 apply_ignores 剥掉的条目也算；目录条目与 __MACOSX 不算
    with pytest.raises(PackageError):
        read_zip(make_zip({".venv/a": bytes(3000), ".venv/b": bytes(3000)}), max_bytes=1024)
    assert len(read_zip(make_zip({"a": bytes(4096), "__MACOSX/._a": bytes(4096)}), max_bytes=1024)) == 1


def test_cumulative_cap_also_guards_lying_headers(monkeypatch):
    # 头里声明的大小是小的，实际读出来的累计超了：读到就拒
    real_open = zipfile.ZipFile.open

    def fat_open(self, info, *args, **kwargs):
        handle = real_open(self, info, *args, **kwargs)
        real_read = handle.read
        handle.read = lambda n=-1: real_read(n) + bytes(3000)  # noqa: E731
        return handle

    monkeypatch.setattr(zipfile.ZipFile, "open", fat_open)
    with pytest.raises(PackageError) as exc:
        read_zip(make_zip({"a.txt": bytes(100), "b.txt": bytes(100)}), max_bytes=1024)
    assert "解压后太大" in exc.value.reason


def test_macosx_sidecars_are_skipped():
    raw = make_zip(
        {
            "my-tester/SKILL.md": SKILL_MD,
            "__MACOSX/my-tester/._SKILL.md": b"\x00\x05\x16\x07 resource fork",
            "__MACOSX/._my-tester": b"x",
        }
    )
    entries = read_zip(raw, max_bytes=MIB)
    assert [e.path for e in entries] == ["my-tester/SKILL.md"]
    stripped = strip_top_dir(entries)
    assert [e.path for e in stripped] == ["SKILL.md"]
    assert not any("__MACOSX" in e.path for e in stripped)
    result = precheck(entries, max_bytes=MIB)
    assert result.name == "my-tester"
    assert [e.path for e in result.entries] == ["SKILL.md"]
    assert result.stripped == ()

    # 即使是符号链接 / 坏名字形态的侧车条目也静默跳过；只认 __MACOSX/ 开头
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        link = zipfile.ZipInfo("__MACOSX/._x")
        link.external_attr = 0o120777 << 16
        zf.writestr(link, "t")
        zf.writestr("SKILL.md", SKILL_MD)
    assert [e.path for e in read_zip(buf.getvalue(), max_bytes=MIB)] == ["SKILL.md"]
    assert [e.path for e in read_zip(make_zip({"a/__MACOSX/x": "1"}), max_bytes=MIB)] == ["a/__MACOSX/x"]


# ── ReDoS、路径长度、清单名大小写、坏 zip ─────────────────────────


def test_pathological_gitignore_pattern_is_fast():
    import time

    rule = "*a" * 12 + "*b"  # 13 个 *，没超上限；回溯式正则对 "a"*64 跑不完
    files = {".gitignore": rule + "\n", "a" * 64: "x", "dir/" + "a" * 64: "x", "SKILL.md": "x"}
    start = time.perf_counter()
    kept, stripped = apply_ignores(entries_of(files))
    assert time.perf_counter() - start < HANG_GUARD_S
    assert not stripped
    assert len(kept) == 4
    # 能匹配上的照样匹配
    files = {".gitignore": rule + "\n", "a" * 12 + "b": "x", "SKILL.md": "x"}
    assert kept_paths(files) == [".gitignore", "SKILL.md"]


@pytest.mark.parametrize("rule", ["x" * 257, "*" * 17, "*a" * 17])
def test_overlong_or_star_heavy_gitignore_rules_are_skipped(rule):
    files = {".gitignore": rule + "\nkeepme\n", "x" * 257: "x", "a" * 20: "x", "keepme": "x", "SKILL.md": "x"}
    kept = kept_paths(files)
    assert "keepme" not in kept  # 后面的正常规则照常生效
    assert "x" * 257 in kept and "a" * 20 in kept  # 被跳过的规则不生效


def test_gitignore_wildcards_still_behave():
    files = {
        ".gitignore": "a?c\n[xy]z\n[!ab]q\n**/gen/*.js\n\\#hash\nfoo[\n",
        "abc": "1",
        "ac": "1",
        "xz": "1",
        "wz": "1",
        "cq": "1",
        "aq": "1",
        "src/gen/a.js": "1",
        "gen/b.js": "1",
        "gen/c/d.js": "1",
        "#hash": "1",
        "foo[": "1",
    }
    assert kept_paths(files) == sorted([".gitignore", "ac", "wz", "aq", "gen/c/d.js"])


@pytest.mark.parametrize(
    "bad",
    [
        "a" * 1025,
        "/".join(["d"] * 65),
        "d/" + "s" * 256,
        "中" * 86,  # 单段 258 字节
        "/".join(["中" * 30] * 12),  # 每段 90 字节、共 12 段，总长超 1024 字节
    ],
)
def test_path_length_and_depth_limits(bad):
    with pytest.raises(PackageError) as exc:
        normalize_path(bad)
    assert exc.value.problems
    assert len(exc.value.problems[0]) < 400  # 展示里不把超长路径整条吐出来
    with pytest.raises(PackageError):
        read_files([(bad, b"x")], max_bytes=MIB)


def test_path_limits_boundaries_are_accepted():
    for ok in ("a" * 255, "/".join(["d"] * 63) + "/f", "中" * 85, "/".join(["s" * 100] * 10) + "/" + "t" * 10):
        assert len(ok.encode()) <= 1024
        assert normalize_path(ok) == ok
    exactly = "/".join(["s" * 200] * 5 + ["t" * 19])
    assert len(exactly.encode()) == 1024
    assert normalize_path(exactly) == exactly


def test_deep_path_in_zip_is_rejected_cheaply():
    import time

    name = "/".join(["d"] * 20000) + "/f"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, b"x")
    start = time.perf_counter()
    with pytest.raises(PackageError):
        read_zip(buf.getvalue(), max_bytes=MIB)
    assert time.perf_counter() - start < HANG_GUARD_S


def test_manifest_name_is_stripped_case_insensitively():
    files = {"SKILL.md": "x", ".CANON-SKILL.JSON": "{}", "sub/.Canon-Skill.Json": "{}"}
    kept, stripped = apply_ignores(entries_of(files))
    assert [e.path for e in kept] == ["SKILL.md"]
    assert {s["reason"] for s in stripped} == {"服务端定稿时重写"}
    for name in (".CANON-SKILL.JSON", "sub/.Canon-Skill.Json"):
        with pytest.raises(ValueError):
            finalize([Entry(name, b"{}")], name="x", version="1.0.0", built_at="t")


def test_case_and_unicode_collisions_are_rejected():
    for pair in (["README.md", "readme.md"], ["a/B.txt", "A/b.txt"], ["caf\u00e9.txt", "cafe\u0301.txt"]):
        with pytest.raises(PackageError) as exc:
            read_files([(p, b"x") for p in pair], max_bytes=MIB)
        assert len(exc.value.problems) == 1
        assert pair[1] in exc.value.problems[0] and pair[0] in exc.value.problems[0]
        assert "大小写" in exc.value.problems[0]
    # 同名的完全重复仍是「重复的条目」
    with pytest.raises(PackageError) as exc:
        read_files([("a", b"1"), ("a", b"2")], max_bytes=MIB)
    assert "重复" in exc.value.problems[0]


def test_corrupt_zip_structures_raise_package_error_not_value_error():
    raw = bytearray(make_zip({"a.txt": b"hello"}))
    eocd = raw.rfind(b"PK\x05\x06")
    offset = int.from_bytes(raw[eocd + 16 : eocd + 20], "little")
    raw[eocd + 16 : eocd + 20] = (offset + 1000).to_bytes(4, "little")
    with pytest.raises(PackageError):
        read_zip(bytes(raw), max_bytes=MIB)


def test_bad_values_during_member_read_become_problems(monkeypatch):
    raw = make_zip({"a.txt": b"hello"})  # 先造好包：make_zip 自己也走 ZipFile.open

    def broken(self, info, *args, **kwargs):
        raise ValueError("negative seek value -1000")

    monkeypatch.setattr(zipfile.ZipFile, "open", broken)
    with pytest.raises(PackageError) as exc:
        read_zip(raw, max_bytes=MIB)
    assert any("a.txt" in p and "解压失败" in p for p in exc.value.problems)


# ── `**/` 不越过非斜杠字符；.gitignore 总工作量与规则数上限 ─────


def test_doublestar_slash_does_not_overmatch():
    # `**/` 只能匹配「零层或多层完整的目录」，不能吃掉半个名字
    assert kept_paths({".gitignore": "docs/**/draft.md\n", "docs/mydraft.md": "x", "docs/draft.md": "x", "docs/a/draft.md": "x"}) == [
        ".gitignore",
        "docs/mydraft.md",
    ]
    assert kept_paths({".gitignore": "**/build\n", "rebuild": "x", "src/prebuild": "x", "build": "x", "src/build": "x"}) == [
        ".gitignore",
        "rebuild",
        "src/prebuild",
    ]
    # 上传者自己 .gitignore 排除的文件，不能被 `!**/public.secret` 误救出来
    files = {".gitignore": "*.secret\n!**/public.secret\n", "db.public.secret": "x", "public.secret": "x", "a/public.secret": "x"}
    assert kept_paths(files) == [".gitignore", "a/public.secret", "public.secret"]
    assert kept_paths({".gitignore": "**/gen/*.js\n", "xgen/a.js": "x", "gen/a.js": "x", "p/gen/a.js": "x"}) == [".gitignore", "xgen/a.js"]


def _reference_matches(rule_text: str, path: str, is_dir: bool) -> bool:
    """测试里自带的、一眼能看懂的回溯式参考实现（正则；只用于很短的模式与路径）。"""
    text = rule_text
    if text.startswith("!"):
        text = text[1:]
    dir_only = text.endswith("/")
    if dir_only:
        text = text[:-1]
    anchored = "/" in text
    text = text[1:] if text.startswith("/") else text
    out, i, n = [], 0, len(text)
    while i < n:
        c = text[i]
        if c == "*":
            j = i
            while j < n and text[j] == "*":
                j += 1
            at_start = i == 0 or text[i - 1] == "/"
            if j - i >= 2 and at_start and j < n and text[j] == "/":
                out.append("(?:.*/)?")
                i = j + 1
            elif j - i >= 2 and at_start and j == n:
                out.append(".*")
                i = j
            else:
                out.append("[^/]*")
                i = j
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[":
            j = text.index("]", i)
            body = text[i + 1 : j]
            neg = body[:1] in ("!", "^")
            body = body[1:] if neg else body
            body = "".join("\\" + ch if ch in "\\[^&~|" else ch for ch in body)  # 保留 a-c 这样的区间
            out.append("[" + ("^/" if neg else "") + body + "]")
            i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    if dir_only and not is_dir:
        return False
    target = path if anchored else path.rsplit("/", 1)[-1]
    return re.fullmatch("".join(out), target, re.DOTALL) is not None


def test_matcher_agrees_with_a_backtracking_reference():
    import itertools

    from canon.skills.package import _parse_rule

    patterns = ["**/x", "a/**/b", "a/**", "**/gen/*.js", "*.py", "a?c", "[!a]b", "/root.txt", "dir/", "a/*/b", "**", "x**/b", "a/**/**/b", "*a*b", "[a-c]x", "[!b-d]x", "[a-cx]b", "[ab]*", "*[a-b]", "a[!a-b]b", "[a-cb-x]", "**/**/x"]
    chars = [""]
    for length in range(1, 8):
        chars += ["".join(p) for p in itertools.product("ab/x", repeat=length)]
    segments = ["gen", "xgen", "a", "x", "a.js", "b.js", "gen.js", "dir", "root.txt", "b", "c", "mx.py"]
    chars += ["/".join(p) for depth in range(1, 5) for p in itertools.product(segments, repeat=depth)][:40000]
    chars += ["abc", "aXc", "ac", "ab", "xb", "/b", "a/b", "root.txt", "sub/root.txt", "f.py", "d/f.py"]
    for pattern in patterns:
        rule = _parse_rule(pattern, "", "")
        assert rule is not None, pattern
        for path in chars:
            if path.startswith("/") or path.endswith("/") or "//" in path:
                continue
            for is_dir in (False, True):
                assert rule.matches(path, is_dir) == _reference_matches(pattern, path, is_dir), (pattern, path, is_dir)


def test_total_gitignore_work_is_bounded():
    import time

    # 每条都在 16 个 * 以内、256 字符以内；名字够长（躲不过「最短长度」的快路径）、结尾对不上，所以每条规则每个文件都要真跑
    heavy = "*a" * 8 + "?" * 200 + "[Z]"
    files = {".gitignore": (heavy + "\n") * 200, "SKILL.md": "x"}
    files.update({"a" * 250 + f"{i:02d}.txt": "x" for i in range(50)})
    start = time.perf_counter()
    with pytest.raises(PackageError) as exc:
        apply_ignores(entries_of(files))
    assert time.perf_counter() - start < HANG_GUARD_S
    assert exc.value.reason == "`.gitignore` 规则太多或太复杂，精简后再传"
    assert exc.value.problems


def test_gitignore_rule_count_is_capped():
    ok = {".gitignore": "".join(f"rule{i}.txt\n" for i in range(1000)), "SKILL.md": "x"}
    assert [e.path for e in apply_ignores(entries_of(ok))[0]] == [".gitignore", "SKILL.md"]
    too_many = {".gitignore": "".join(f"rule{i}.txt\n" for i in range(1001)), "SKILL.md": "x"}
    with pytest.raises(PackageError) as exc:
        apply_ignores(entries_of(too_many))
    assert exc.value.reason == "`.gitignore` 规则太多或太复杂，精简后再传"
    assert any("1000" in p for p in exc.value.problems)
    # 总数是所有 .gitignore 加起来算的
    split = {".gitignore": "".join(f"r{i}\n" for i in range(600)), "sub/.gitignore": "".join(f"s{i}\n" for i in range(401)), "SKILL.md": "x"}
    with pytest.raises(PackageError):
        apply_ignores(entries_of(split))


def test_realistic_gitignore_over_many_files_passes():
    import time

    rules = (
        [f"*.{ext}" for ext in ("pyc", "log", "tmp", "bak", "swp", "o", "so", "class", "egg-info", "lock")]
        + [f"build{i}/" for i in range(10)]
        + [f"/gen{i}" for i in range(10)]
        + ["**/node_cache/", "docs/**/draft.md", "!keep.log", "[Tt]humbs.db", "*~", "*.py[cod]", ".*.swp"]
        + [f"secret{i}.txt" for i in range(15)]
    )
    assert len(rules) >= 50
    files = {".gitignore": "\n".join(rules) + "\n", "SKILL.md": "x"}
    for i in range(2000):
        files[f"src/pkg{i % 40}/module_{i}.py"] = "x"
    start = time.perf_counter()
    kept, stripped = apply_ignores(entries_of(files))
    assert time.perf_counter() - start < HANG_GUARD_S
    assert len(kept) == 2002 and not stripped


def test_class_heavy_rules_are_bounded_in_wall_time():
    import time

    names = {"a" * 240 + f"{i:05d}": "x" for i in range(400)}
    cjk = "".join(chr(0x4E00 + 2 * i) for i in range(252))  # 252 个互不相邻的字
    for label, rule, lines in (
        ("252 个 b 的类 × 20 行", "*[" + "b" * 252 + "]", 20),
        ("252 个 b 的类 × 5 行", "*[" + "b" * 252 + "]", 5),
        ("CJK 类 × 1000 行", "*[" + cjk + "]", 1000),
        ("区间很多的类 × 200 行", "*[" + "".join(chr(0x61 + i % 20) + "-" + chr(0x61 + i % 20) for i in range(60)) + "]x", 200),
    ):
        assert len(rule) <= 256
        files = {".gitignore": (rule + "\n") * lines, "SKILL.md": "x", **names}
        start = time.perf_counter()
        try:
            apply_ignores(entries_of(files))
        except PackageError as exc:
            assert exc.reason == "`.gitignore` 规则太多或太复杂，精简后再传", label
        assert time.perf_counter() - start < HANG_GUARD_S, label


def test_character_class_semantics_after_compilation():
    files = {
        ".gitignore": "[a-cb-e]1\n[z-x]2\n[!a-c]3\n[]ab]4\n",
        "a1": "x", "e1": "x", "f1": "x", "z2": "x", "y2": "x", "d3": "x", "b3": "x", "]4": "x", "a4": "x", "c4": "x",
    }
    assert kept_paths(files) == sorted([".gitignore", "f1", "z2", "y2", "b3", "c4"])


# ── 规则求值的开销与路径长短无关 ─────────────────────────────


def test_long_paths_do_not_make_rule_evaluation_expensive():
    # 形状：1000 条 `*.extN` 放在约 500 字节深的 .gitignore 里，它下面一个目录里 6000 个约 992 字节、61 段的文件。
    # 以前每次规则求值只记 1，却要对约 1 KB 的路径拼接、切片、rsplit，额度用完要 3 秒多；
    # 现在相对路径、名字每个路径每个规则文件只切一次，6000 个照样用完额度被拒，但要快得多。
    import time

    base = "/".join(["b" * 15] * 31)
    under = "/".join(["y" * 15] * 29)
    gitignore = {f"{base}/.gitignore": "".join(f"*.ext{i}\n" for i in range(1000))}
    for count, rejected in ((6000, True), (4000, False)):  # 4000 个用约 4.05M，在额度内：不是靠「早早拒掉」变快的
        files = {f"{base}/{under}/file_{i:06d}_" + "z" * 20: "x" for i in range(count)}
        assert all(normalize_path(p) == p and 900 < len(p) <= 1024 for p in files)
        start = time.perf_counter()
        if rejected:
            with pytest.raises(PackageError) as exc:
                apply_ignores(entries_of({**gitignore, **files}))
            assert exc.value.reason == "`.gitignore` 规则太多或太复杂，精简后再传"
        else:
            kept, stripped = apply_ignores(entries_of({**gitignore, **files}))
            assert len(kept) == count + 1 and not stripped
        assert time.perf_counter() - start < HANG_GUARD_S, count


def test_many_distinct_deep_directories_are_cheap_without_rules():
    # 没有 .gitignore：6000 个文件各在自己的一条 61 层目录链里（约 37 万个不同的目录），名字都以 .git 开头。
    # 固定黑名单不计额度，以前每个目录对 16 条规则逐条切约 1 KB 的路径、每个路径把上级目录拼两遍，要 2.7 秒多。
    import time

    files = {"/".join(f".git{i:05d}{s:02d}qqqq" for s in range(61)) + "/f": "x" for i in range(6000)}
    assert all(normalize_path(p) == p for p in files)
    start = time.perf_counter()
    kept, stripped = apply_ignores(entries_of(files))
    assert time.perf_counter() - start < HANG_GUARD_S
    assert len(kept) == 6000 and not stripped


def test_rules_from_several_gitignore_files_keep_their_precedence():
    files = {
        ".gitignore": "*.log\n/top.txt\n",
        "sub/.gitignore": "!*.log\nnested/*.txt\n",
        "sub/x/.gitignore": "*.log\n",
        "other/.gitignore": "!keep.log\n",
        "a.log": "x",
        "top.txt": "x",
        "sub/top.txt": "x",  # /top.txt 锚定在根
        "sub/a.log": "x",  # 更深的 sub/.gitignore 取反
        "sub/x/b.log": "x",  # 再深一层又忽略
        "sub/nested/c.txt": "x",  # sub/.gitignore 的锚定规则，相对 sub/
        "nested/c.txt": "x",  # 同一条规则管不到 sub/ 外面
        "other/keep.log": "x",
        "other/drop.log": "x",
        "sub2/a.log": "x",  # 兄弟目录的取反不影响它
    }
    kept, stripped = apply_ignores(entries_of(files))
    assert sorted(e.path for e in kept) == sorted(
        [".gitignore", "sub/.gitignore", "sub/x/.gitignore", "other/.gitignore", "sub/top.txt", "sub/a.log", "nested/c.txt", "other/keep.log"]
    )
    reasons = {s["path"]: s["reason"] for s in stripped}
    assert reasons == {
        "a.log": ".gitignore（.gitignore：*.log）",
        "top.txt": ".gitignore（.gitignore：/top.txt）",
        "sub/x/b.log": ".gitignore（sub/x/.gitignore：*.log）",
        "sub/nested/c.txt": ".gitignore（sub/.gitignore：nested/*.txt）",
        "other/drop.log": ".gitignore（.gitignore：*.log）",
        "sub2/a.log": ".gitignore（.gitignore：*.log）",
    }


def test_blocklist_reason_is_the_first_matching_entry():
    files = {
        "id_rsa.key": "x",  # *.key 排在 id_rsa* 前面
        ".env.pem": "x",  # .env.* 排在 *.pem 前面
        ".env.example.key": "x",  # 不是模板后缀结尾：.env.* 照样生效
        "config.local.pem.example": "x",  # 模板：config.local.* 不生效，*.pem 也对不上
        "a/.git": "x",  # 叫 .git 的文件不是目录，.git/ 管不到
        ".git/config": "x",
        "x/node_modules/y/z.js": "x",
    }
    kept, stripped = apply_ignores(entries_of(files))
    assert sorted(e.path for e in kept) == ["a/.git", "config.local.pem.example"]
    assert {s["path"]: s["reason"] for s in stripped} == {
        "id_rsa.key": "固定黑名单（*.key）",
        ".env.pem": "固定黑名单（.env.*）",
        ".env.example.key": "固定黑名单（.env.*）",
        ".git/config": "固定黑名单（.git/）",
        "x/node_modules/y/z.js": "固定黑名单（node_modules/）",
    }


# ── 终审修复：条目数上限、./ 前缀、黑名单不分大小写 ─────────────────────────────


def test_zip_with_too_many_entries_is_refused_before_any_work():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as zf:
        for i in range(10 * MAX_FILES + 1):
            zf.writestr(f"n/{i}", b"")
    with pytest.raises(PackageError) as exc:
        read_zip(buf.getvalue(), max_bytes=MIB)
    assert "git archive" in " ".join([exc.value.reason, *exc.value.problems])
    # 恰好在上限上的不拦（其余检查照旧）
    ok = io.BytesIO()
    with zipfile.ZipFile(ok, "w", zipfile.ZIP_STORED) as zf:
        for i in range(10 * MAX_FILES):
            zf.writestr(f"n/{i}", b"")
    assert len(read_zip(ok.getvalue(), max_bytes=MIB)) == 10 * MAX_FILES


def test_folder_upload_with_too_many_files_is_refused_the_same_way():
    items = [(f"n/{i}", b"") for i in range(10 * MAX_FILES + 1)]
    with pytest.raises(PackageError) as exc:
        read_files(items, max_bytes=MIB)
    assert "git archive" in " ".join([exc.value.reason, *exc.value.problems])


def test_a_huge_dot_slash_name_is_refused_without_hanging():
    import time

    # 64 KiB 的名字，几乎全是 ./ 前缀：逐次切片剥前缀是二次方，剥之前就该按原始长度拒掉
    name = "./" * 32_000 + "a"
    for call in (
        lambda: normalize_path(name),
        lambda: read_zip(make_zip({name: "x"}), max_bytes=MIB),
        lambda: read_files([(name, b"x")], max_bytes=MIB),
    ):
        started = time.monotonic()
        with pytest.raises(PackageError):
            call()
        assert time.monotonic() - started < HANG_GUARD_S
    assert normalize_path("./././bin/x.py") == "bin/x.py"  # 正常的 ./ 前缀照旧


def test_blocklist_is_case_insensitive_but_template_suffixes_survive_in_any_case():
    sneaky = [".ENV", "server.KEY", "ID_RSA", "Config.Local.toml", "Node_Modules/a.js", ".Env.Production", "X.PEM"]
    keep = ["Config.Local.toml.EXAMPLE", ".ENV.Sample", "README.md"]
    kept, stripped = apply_ignores(entries_of({p: "x" for p in sneaky + keep}))
    assert sorted(e.path for e in kept) == sorted(keep)
    assert {s["path"] for s in stripped} == set(sneaky)
    # 理由里还是黑名单原文
    assert {s["path"]: s["reason"] for s in stripped}[".ENV"] == "固定黑名单（.env）"
    assert {s["path"]: s["reason"] for s in stripped}["Node_Modules/a.js"] == "固定黑名单（node_modules/）"
