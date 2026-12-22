"""技能安装包：解包、路径检查、``.gitignore`` / 黑名单剥离、限额、预检、确定性打包与定稿、
读包内文件、差异。纯库：不碰 web、不碰数据库。

上传来的东西一律不可信：路径、符号链接、压缩炸弹、大小都在这里挡；挡不住的凭据由 ``scan`` 标出来。
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import re
import struct
import tempfile
import unicodedata
import zipfile
import zlib
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import unified_diff as _difflib_unified_diff
from pathlib import Path, PurePosixPath

from canon.skills import scan as scan_mod
from canon.skills.card import CardError, parse_toml, skill_md_meta, version_file

MAX_FILES = 2000
MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_RATIO = 100
RATIO_MIN_BYTES = 1024 * 1024  # 解压后不到 1 MiB 的条目不看压缩比（短文本天然压得很狠）
RAW_FACTOR = 4  # 上传请求原始字节上限 = max_bytes × RAW_FACTOR
MANIFEST = ".canon-skill.json"
BLOCKLIST = (
    ".git/",
    "config.local.*",
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "id_rsa*",
    "id_ed25519*",
    ".tokens/",
    "__pycache__/",
    "*.pyc",
    ".pytest_cache/",
    ".venv/",
    "node_modules/",
    ".DS_Store",
    "Thumbs.db",
)
#: 提示词里「本地文件不带」的那几项
CARRY_SKIP = (".git/", "__pycache__/", "*.pyc", ".pytest_cache/", ".venv/", "node_modules/")
#: ``config.local.*`` / ``.env.*`` 不剥这些结尾的文件（安装步骤要从模板复制配置）
TEMPLATE_SUFFIXES = (".example", ".sample", ".template", ".dist")
_TEMPLATE_RULES = frozenset({"config.local.*", ".env.*"})

_UNIX_TYPE_MASK, _SYMLINK, _REGULAR = 0o170000, 0o120000, 0o100000
_UTF8_FLAG = 0x800


class PackageError(ValueError):
    """安装包不合格。``reason`` 一句话；``problems`` 逐条（可为空）。"""

    def __init__(self, reason: str, problems: list[str] | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.problems = list(problems or [])


@dataclass(frozen=True, slots=True)
class Entry:
    path: str
    data: bytes


@dataclass(frozen=True, slots=True)
class Precheck:
    name: str
    description: str
    skill_md: str  # SKILL.md 去掉 frontmatter 的正文
    entries: tuple[Entry, ...]  # 剥离后保留的，按路径排序
    stripped: tuple[dict, ...]  # {"path", "reason"}
    files: tuple[dict, ...]  # {"path", "size", "sha256"}，与 entries 一一对应
    toml_card: dict | None
    version_file: str | None
    findings: tuple[dict, ...]  # scan.Finding.as_dict()
    total_bytes: int


def _size(n: int) -> str:
    return f"{n / (1024 * 1024):.1f} MiB" if n >= 1024 * 1024 else f"{n / 1024:.1f} KiB" if n >= 1024 else f"{n} 字节"


def _show(raw: str) -> str:
    """错误信息里展示路径：控制字符转义，免得把终端 / 日志搞乱；超长的截断（zip 里的名字能到 64 KiB）。"""
    shown = "".join(f"\\x{ord(c):02x}" if ord(c) < 32 or 0x7F <= ord(c) < 0xA0 else c for c in raw[:200])
    return shown + "…" if len(raw) > 200 else shown


# ── 路径与上传 ───────────────────────────────────────────────────────────

PATH_MAX_BYTES = 1024
PATH_MAX_SEGMENTS = 64
SEGMENT_MAX_BYTES = 255
#: 剥 ``./`` 之前先按原始长度拒（字符数；够放得下 1 KiB 的路径加不少 ``./`` 前缀）：名字能到 64 KiB，不能先拿它去剥
RAW_PATH_MAX_CHARS = 2 * PATH_MAX_BYTES
#: 一个包里的条目数（剥离之前，含会被剥掉的 ``.git`` / ``.venv`` / ``node_modules``）上限：超了不往下做任何事
MAX_ENTRIES = 10 * MAX_FILES
_ENTRIES_HINT = "用 git archive 打包，或去掉 .git / .venv / node_modules 再压缩"
_DOT_SLASH = re.compile(r"(?:\./)*")


def _too_many_entries(count: int) -> PackageError:
    return PackageError(f"包里有 {count} 个条目，超过 {MAX_ENTRIES} 个的上限", [_ENTRIES_HINT])


def normalize_path(raw: str) -> str:
    """去掉开头的 ``./``；空、绝对、盘符、反斜杠、``..`` 段、空段 / ``.`` 段、控制字符一律 ``PackageError``。"""
    if len(raw) > RAW_PATH_MAX_CHARS:
        why = f"路径超过 {PATH_MAX_BYTES} 字节"
        raise PackageError(f"路径不合格：{why}", [f"{_show(raw)}：{why}"])
    path = raw[_DOT_SLASH.match(raw).end() :]  # 一次求出前缀长度，不逐次切片
    why: str | None = None
    if not path:
        why = "路径为空"
    elif len(path.encode("utf-8", "surrogatepass")) > PATH_MAX_BYTES:
        why = f"路径超过 {PATH_MAX_BYTES} 字节"
    elif path.startswith("/"):
        why = "不许用绝对路径"
    elif re.match(r"[A-Za-z]:", path):
        why = "不许带盘符"
    elif "\\" in path:
        why = "不许含反斜杠"
    elif any(ord(c) < 32 or 0x7F <= ord(c) < 0xA0 for c in path):
        why = "不许含控制字符"
    else:
        parts = path.split("/")
        if len(parts) > PATH_MAX_SEGMENTS:
            why = f"目录层数超过 {PATH_MAX_SEGMENTS} 层"
        elif any(len(part.encode("utf-8", "surrogatepass")) > SEGMENT_MAX_BYTES for part in parts):
            why = f"某一段（文件名或目录名）超过 {SEGMENT_MAX_BYTES} 字节"
        elif ".." in parts:
            why = "不许含 .. 段"
        elif "" in parts or "." in parts:
            why = "不许含空段或 . 段"
    if why is not None:
        raise PackageError(f"路径不合格：{why}", [f"{_show(raw)}：{why}"])
    return path


def _raw_cap(max_bytes: int) -> int:
    return max_bytes * RAW_FACTOR


def _assemble(pairs: Iterable[tuple[str, bytes]], problems: list[str]) -> list[Entry]:
    """规整路径、查重、查「既是文件又是目录」；所有问题收齐了一次抛。"""
    entries: list[Entry] = []
    seen: set[str] = set()
    folded: dict[str, str] = {}  # 大小写 / Unicode 写法归一后的名字 → 先到的那个路径
    for raw, data in pairs:
        try:
            path = normalize_path(raw)
        except PackageError as exc:
            problems.extend(exc.problems)
            continue
        if path in seen:
            problems.append(f"{_show(path)}：重复的条目")
            continue
        key = unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())
        if key in folded:
            problems.append(
                f"{_show(path)}：与「{_show(folded[key])}」只差大小写或 Unicode 写法，"
                "在 Windows / macOS 上会变成同一个文件，装不干净"
            )
            continue
        seen.add(path)
        folded[key] = path
        entries.append(Entry(path, data))
    for entry in entries:
        parent = PurePosixPath(entry.path).parent
        while str(parent) != ".":
            if str(parent) in seen:
                problems.append(f"{_show(entry.path)}：上级「{_show(str(parent))}」同时是个文件")
                break
            parent = parent.parent
    if problems:
        raise PackageError(f"安装包里有 {len(problems)} 处不合格", problems)
    return entries


def _is_sidecar(info: zipfile.ZipInfo) -> bool:
    """macOS 访达打包时夹带的 ``__MACOSX/`` 资源分支，不是包的内容，同目录条目一样静默跳过。"""
    name = info.filename
    return name[_DOT_SLASH.match(name).end() :].startswith("__MACOSX/")


def read_zip(data: bytes, *, max_bytes: int) -> list[Entry]:
    """解开上传的 zip。目录条目跳过；不合格条目收齐了一次抛。"""
    cap = _raw_cap(max_bytes)
    if len(data) > cap:
        raise PackageError(f"上传的内容太大（{_size(len(data))}，上限 {_size(cap)}）")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except (zipfile.BadZipFile, EOFError, OSError, ValueError, struct.error, OverflowError) as exc:
        raise PackageError("不是有效的 zip 文件") from exc
    problems: list[str] = []
    pairs: list[tuple[str, bytes]] = []
    with zf:
        everything = zf.infolist()
        if len(everything) > MAX_ENTRIES:  # 先数条目：后面每一步都是按条目数放大的纯 Python 活
            raise _too_many_entries(len(everything))
        infos = [i for i in everything if not _is_sidecar(i)]
        # 解压前先按声明大小累加（含之后会被剥掉的），超了直接拒；读的时候再按实际读出的字节累加，防头里说谎
        declared = sum(i.file_size for i in infos if not i.is_dir())
        if declared > cap:
            raise PackageError(f"解压后太大（{_size(declared)}，上限 {_size(cap)}）")
        read_total = 0
        for info in infos:
            name = info.filename
            shown = _show(name)
            mode = info.external_attr >> 16
            kind = mode & _UNIX_TYPE_MASK
            if kind == _SYMLINK:
                problems.append(f"{shown}：符号链接不收")
                continue
            if info.is_dir():
                continue
            if kind not in (0, _REGULAR):
                problems.append(f"{shown}：不是普通文件")
                continue
            if not name.isascii() and not info.flag_bits & _UTF8_FLAG:
                problems.append(f"{shown}：文件名不是 UTF-8 编码，重新打包（用系统自带的压缩，或 zip -UN=UTF8）")
                continue
            if info.flag_bits & 0x1:
                problems.append(f"{shown}：加密的条目没法读")
                continue
            if info.file_size > MAX_FILE_BYTES:
                problems.append(f"{shown}：单个文件超过 {_size(MAX_FILE_BYTES)}")
                continue
            if info.file_size > RATIO_MIN_BYTES and info.file_size / max(info.compress_size, 1) > MAX_RATIO:
                problems.append(f"{shown}：压缩比超过 {MAX_RATIO}:1，当作压缩炸弹拒收")
                continue
            try:
                with zf.open(info) as handle:
                    content = handle.read(info.file_size + 1)
            except (
                zipfile.BadZipFile,
                RuntimeError,
                NotImplementedError,
                zlib.error,
                EOFError,
                OSError,
                ValueError,
                struct.error,
                OverflowError,
            ):
                problems.append(f"{shown}：解压失败（文件损坏或压缩方式不支持）")
                continue
            read_total += len(content)
            if read_total > cap:
                raise PackageError(f"解压后太大（实际已读出 {_size(read_total)}，上限 {_size(cap)}）")
            if len(content) != info.file_size:
                problems.append(f"{shown}：解压出来的大小与声明的不符")
                continue
            pairs.append((name, content))
    return _assemble(pairs, problems)


def read_files(items: Sequence[tuple[str, bytes]], *, max_bytes: int) -> list[Entry]:
    """文件夹上传：``(相对路径, 字节)`` 列表，走同样的路径检查。"""
    cap = _raw_cap(max_bytes)
    if len(items) > MAX_ENTRIES:
        raise _too_many_entries(len(items))
    total = sum(len(data) for _, data in items)
    if total > cap:
        raise PackageError(f"上传的内容太大（{_size(total)}，上限 {_size(cap)}）")
    return _assemble(items, [])


def strip_top_dir(entries: Sequence[Entry]) -> list[Entry]:
    """所有条目都在同一个顶层目录下，就把这一层去掉（整个文件夹打成 zip 的常见形态）。"""
    if not entries:
        return []
    tops = {e.path.split("/", 1)[0] for e in entries}
    if len(tops) == 1 and all("/" in e.path for e in entries):
        prefix = next(iter(tops)) + "/"
        return [Entry(e.path[len(prefix) :], e.data) for e in entries]
    return list(entries)


# ── 剥离：.gitignore 与固定黑名单 ─────────────────────────────────────────


#: 一条规则的长度、``*`` 个数上限：超了的规则整条跳过（不是整包拒收）
RULE_MAX_CHARS = 256
RULE_MAX_STARS = 16

#: 匹配时可以「零个字符」通过的记号：``*``、结尾的 ``**``、``**/``
_SKIPPABLE = frozenset({"s", "ga", "gsl"})


def _compile_class(negate: bool, items: Sequence[tuple[str, str]]) -> tuple:
    """字符类 → ``("cls", 取反, 单个字符的集合, 区间起点们, 区间终点们, 单次测试的预算成本)``。

    单个字符进集合（O(1)）；区间排序并合并相邻 / 重叠的，用二分查（O(log 区间数)）。起点大于终点的区间什么也不匹配。
    """
    singles = {lo for lo, hi in items if lo == hi}
    merged: list[list[str]] = []
    for lo, hi in sorted((lo, hi) for lo, hi in items if lo < hi):
        if merged and ord(lo) <= ord(merged[-1][1]) + 1:
            if hi > merged[-1][1]:
                merged[-1][1] = hi
        else:
            merged.append([lo, hi])
    starts = tuple(r[0] for r in merged)
    ends = tuple(r[1] for r in merged)
    return ("cls", negate, frozenset(singles), starts, ends, 1 + len(starts).bit_length())


def _in_class(tok: tuple, ch: str) -> bool:
    if ch in tok[2]:
        return True
    starts = tok[3]
    if not starts:
        return False
    k = bisect_right(starts, ch) - 1
    return k >= 0 and ch <= tok[4][k]


def _tokenize(pat: str) -> tuple[tuple, ...]:
    """gitignore 模式（已去掉 ``!``、开头 / 结尾的 ``/``）→ 记号。``*`` 不跨 ``/``、``**`` 跨层、``?`` 一个字符。

    记号：``("c", 字符)``、``("q",)`` 任一非 ``/`` 字符、``("s",)`` ``*``、``("ga",)`` 结尾的 ``**``（任意）、
    ``("gsl",)`` ``**/``（零层或多层目录）、``("cls", …)`` 字符类（见 ``_compile_class``）。
    """
    out: list[tuple] = []
    i, n = 0, len(pat)
    while i < n:
        c = pat[i]
        if c == "*":
            j = i
            while j < n and pat[j] == "*":
                j += 1
            at_start = i == 0 or pat[i - 1] == "/"
            if j - i >= 2 and at_start and j < n and pat[j] == "/":
                out.append(("gsl",))
                i = j + 1
            elif j - i >= 2 and at_start and j == n:
                out.append(("ga",))
                i = j
            else:
                out.append(("s",))
                i = j
        elif c == "?":
            out.append(("q",))
            i += 1
        elif c == "[":
            j = i + 1
            if j < n and pat[j] in "!^":
                j += 1
            if j < n and pat[j] == "]":
                j += 1
            while j < n and pat[j] != "]":
                j += 1
            if j >= n:
                out.append(("c", c))
                i += 1
            else:
                body = pat[i + 1 : j]
                negate = body[:1] in ("!", "^")
                if negate:
                    body = body[1:]
                items: list[tuple[str, str]] = []
                k = 0
                while k < len(body):
                    lo = body[k]
                    if lo == "\\" and k + 1 < len(body):
                        lo = body[k + 1]
                        k += 1
                    k += 1
                    if k + 1 < len(body) and body[k] == "-":
                        items.append((lo, body[k + 1]))
                        k += 2
                    else:
                        items.append((lo, lo))
                out.append(_compile_class(negate, items))
                i = j + 1
        elif c == "\\" and i + 1 < n:
            out.append(("c", pat[i + 1]))
            i += 2
        else:
            out.append(("c", c))
            i += 1
    return tuple(out)


#: ``.gitignore`` 匹配的总工作量上限、规则总条数上限。工作量的单位大致是「一次常数时间的比较」（本机约 0.1–0.25 µs）：
#: 每次求值（一个路径对全部规则文件）先记 ``_VERDICT_COST``、每看一个规则文件记 1、每看一条规则记 1
#: （与路径长短无关：相对路径、名字每个路径每个规则文件只切一次，见 ``_first_hit``）、
#: 每进一次匹配器另记 ``_GLOB_CALL_COST``、匹配器每吃一个字符记「状态数 + 1」、字符类另按实际成本记（见 ``_glob_match``）
GITIGNORE_WORK_BUDGET = 5_000_000
GITIGNORE_MAX_RULES = 1000
_VERDICT_COST = 4  # 调用、切名字，加上逐级缓存目录结论的簿记（每个新目录一次）
_GLOB_CALL_COST = 4
_RULES_REASON = "`.gitignore` 规则太多或太复杂，精简后再传"


class _Budget:
    """一次 ``apply_ignores`` 里所有 ``.gitignore`` 匹配共用的工作量额度，用完抛 ``PackageError``。"""

    __slots__ = ("left",)

    def __init__(self, left: int) -> None:
        self.left = left

    def spend(self, n: int) -> None:
        self.left -= n
        if self.left < 0:
            raise PackageError(_RULES_REASON, ["`.gitignore` 匹配的工作量超过上限：规则里的 * ? 太多，或文件名太长"])


def _glob_match(tokens: Sequence[tuple], text: str, budget: _Budget | None = None) -> bool:
    """整串匹配，不回溯：按字符推进「当前可能所处的记号位置」的集合，O(字符数 × 记号数)。

    状态 ``i``（``0 ≤ i ≤ m``）是「下一个要匹配的记号是 ``tokens[i]``」；``m + 1 + i`` 是「正在 ``**/`` 里面」
    （记号 ``i`` 是 ``("gsl",)``）：吃任意字符，遇到 ``/`` 才可以出去。零层的那条路只在**进入** ``**/`` 时走，
    进去吃过字符之后就不能再当零宽用（否则 ``**/foo`` 会匹配 ``xfoo``）。
    """
    m = len(tokens)
    if budget is not None:
        budget.spend(_GLOB_CALL_COST)  # 进来一趟的固定开销（调用、建集合），与字符数无关
    states = _close(tokens, m, {0})
    for ch in text:
        if budget is not None:
            budget.spend(len(states) + 1)  # 处理这些状态，加上下面求闭包的开销（量级同状态数）
        extra = 0  # 字符类的测试比别的记号贵，按实际成本另计
        nxt: set[int] = set()
        for i in states:
            if i > m:  # 在 ``**/`` 里面
                nxt.add(i)
                if ch == "/":
                    nxt.add(i - m)  # 记号 i-m-1 之后
                continue
            if i == m:
                continue
            tok = tokens[i]
            kind = tok[0]
            if kind == "c":
                if ch == tok[1]:
                    nxt.add(i + 1)
            elif kind == "q":
                if ch != "/":
                    nxt.add(i + 1)
            elif kind == "s":
                if ch != "/":
                    nxt.add(i)
            elif kind == "ga":
                nxt.add(i)
            elif kind == "gsl":
                nxt.add(m + 1 + i)
                if ch == "/":
                    nxt.add(i + 1)
            else:  # 字符类
                extra += tok[5]
                if ch != "/" and _in_class(tok, ch) != tok[1]:
                    nxt.add(i + 1)
        if extra and budget is not None:
            budget.spend(extra)
        if not nxt:
            return False
        states = _close(tokens, m, nxt)
    return m in states


def _close(tokens: Sequence[tuple], m: int, states: set[int]) -> set[int]:
    """补上能「零个字符」跳过的记号之后的位置。"""
    out: set[int] = set()
    for i in states:
        out.add(i)
        while i < m and tokens[i][0] in _SKIPPABLE:  # 只有进入时的状态（≤ m）会走到这里
            i += 1
            if i in out:  # 后面的链已经（或正在）被走过了
                break
            out.add(i)
    return out


@dataclass(frozen=True, slots=True)
class _Rule:
    source: str  # 规则文件路径（黑名单是 ""）
    base: str  # 规则文件所在目录（根是 ""）
    text: str  # 规则原文
    negate: bool
    dir_only: bool
    anchored: bool
    tokens: tuple[tuple, ...]
    literal: str | None  # 不含通配符时的原样字符串（走字符串相等，不进匹配器）
    prefix: str  # 命中者必须以它开头 / 以 suffix 结尾、至少 min_len 长：不进匹配器就能排除的快路径
    suffix: str
    min_len: int

    def matches(self, path: str, is_dir: bool, budget: _Budget | None = None) -> bool:
        """``path``（相对根）是不是这条规则命中的对象；规则只管自己所在目录之下的路径。
        与成组求值走同一段代码（``_first_hit``）。"""
        return _first_hit((_group(self.base, (self,)),), path, is_dir, budget) is not None


def _group(base: str, rules: Sequence[_Rule]) -> tuple:
    """同一个规则文件里的规则 → ``(base + "/"（根是 ""），有没有锚定的规则，扁平元组们)``。

    扁平元组按文件里的顺序，``(序号, dir_only, anchored, literal, min_len, prefix, suffix, tokens, 规则)``：
    热循环里拆元组比读属性快。"""
    packed = tuple(
        (k, r.dir_only, r.anchored, r.literal, r.min_len, r.prefix, r.suffix, r.tokens, r) for k, r in enumerate(rules)
    )
    return (base + "/" if base else "", any(r.anchored for r in rules), packed)


def _first_hit(groups: Sequence[tuple], path: str, is_dir: bool, budget: _Budget | None) -> _Rule | None:
    """从后往前找第一条命中 ``path``（相对根）的规则（不管是不是 ``!``）；``groups`` 是 ``_group`` 的结果，从浅到深。

    与路径长短有关的活（判断是不是在规则文件的目录下、切出相对路径与名字）每组只做一次，不随规则条数放大；
    每条规则只剩常数时间的比较（字面量相等、开头 / 结尾 / 最短长度的快路径），过了快路径才进匹配器（按字符另计）。
    预算：先记 ``_VERDICT_COST``，每看一组记 1；组的目录是 ``path`` 的上级时，组里每条规则再记 1（命中后没看到的退回）。
    """
    if budget is not None:
        budget.spend(_VERDICT_COST + len(groups))
    name = path[path.rfind("/") + 1 :]
    for base_slash, any_anchored, packed in reversed(groups):
        if base_slash:
            if not path.startswith(base_slash):
                continue
            rel = path[len(base_slash) :] if any_anchored else name
        else:
            rel = path
        if budget is not None:
            budget.spend(len(packed))
        for k, dir_only, anchored, literal, min_len, prefix, suffix, tokens, rule in reversed(packed):
            if dir_only and not is_dir:
                continue
            target = rel if anchored else name
            if literal is not None:
                if target != literal:
                    continue
            elif (
                len(target) < min_len
                or not target.startswith(prefix)
                or not target.endswith(suffix)
                or not _glob_match(tokens, target, budget)
            ):
                continue
            if budget is not None:
                budget.left += k  # 排在它前面、没看到的 k 条不算
            return rule
    return None


def _literal_run(tokens: Sequence[tuple]) -> str:
    """开头连续的普通字符。"""
    out = []
    for tok in tokens:
        if tok[0] != "c":
            break
        out.append(tok[1])
    return "".join(out)


def _parse_rule(line: str, source: str, base: str) -> _Rule | None:
    text = line.rstrip("\r\n").rstrip(" ")
    if not text or text.startswith("#"):
        return None
    if len(text) > RULE_MAX_CHARS or text.count("*") > RULE_MAX_STARS:
        return None  # 太长 / 星号太多的规则整条跳过，不拿它的匹配开销拖垮预检
    pat = text
    negate = pat.startswith("!")
    if negate:
        pat = pat[1:]
    dir_only = pat.endswith("/")
    if dir_only:
        pat = pat[:-1]
    anchored = "/" in pat
    pat = pat[1:] if pat.startswith("/") else pat
    if not pat:
        return None
    tokens = _tokenize(pat)
    literal = "".join(t[1] for t in tokens) if all(t[0] == "c" for t in tokens) else None
    prefix = _literal_run(tokens)
    suffix = _literal_run(tokens[::-1])[::-1]
    min_len = sum(1 for t in tokens if t[0] in ("c", "q", "cls"))
    return _Rule(source, base, text, negate, dir_only, anchored, tokens, literal, prefix, suffix, min_len)


def _name(path: str) -> str:
    """路径的最后一段（规整过的路径没有空段，比 ``PurePosixPath(path).name`` 便宜得多）。"""
    return path[path.rfind("/") + 1 :]


def _screen(rules: Sequence[_Rule]) -> tuple[frozenset[str], tuple[str, ...], tuple[str, ...], bool]:
    """一组规则的快筛：``(字面量们, 开头们, 结尾们, 筛不了)``。不锚定的规则命中时，名字必然等于它的字面量、
    或以它的开头开头、或以它的结尾结尾；名字一样都对不上就肯定一条也不命中。锚定的规则看整条路径，筛不了。"""
    literals: set[str] = set()
    prefixes: list[str] = []
    suffixes: list[str] = []
    always = False
    for r in rules:
        if r.anchored:
            always = True
        elif r.literal is not None:
            literals.add(r.literal)
        elif r.prefix:
            prefixes.append(r.prefix)
        elif r.suffix:
            suffixes.append(r.suffix)
        else:
            always = True
    return frozenset(literals), tuple(prefixes), tuple(suffixes), always


@dataclass(frozen=True, slots=True)
class _Blocklist:
    """编译好的固定黑名单。规则组都倒着放：``_first_hit`` 从后往前找，找到的就是 ``BLOCKLIST`` 里排在最前的。"""

    full: tuple
    full_screen: tuple
    plain: tuple  # 去掉 ``config.local.*`` / ``.env.*`` 的那组：模板文件用
    plain_screen: tuple


def _compile_blocklist(patterns: Sequence[str]) -> _Blocklist:
    """黑名单按 casefold 后的路径匹配（``.ENV``、``ID_RSA`` 也要剥）：规则按小写编译，``text`` 仍留原文给「理由」用。"""
    parsed = (_parse_rule(p.casefold(), "", "") for p in patterns)
    backwards = [dataclasses.replace(r, text=p) for p, r in zip(patterns, parsed, strict=True) if r is not None][::-1]
    plain = [r for r in backwards if r.text not in _TEMPLATE_RULES]
    return _Blocklist(_group("", backwards), _screen(backwards), _group("", plain), _screen(plain))


def _blocklist_verdict(block: _Blocklist, path: str, is_dir: bool) -> _Rule | None:
    """固定黑名单里排在最前、命中 ``path`` 的规则；``config.local.*``、``.env.*`` 对模板文件不生效。"""
    path = path.casefold()
    name = _name(path)
    if name.endswith(TEMPLATE_SUFFIXES):  # TEMPLATE_SUFFIXES 都是小写，name 已 casefold
        group, (literals, prefixes, suffixes, always) = block.plain, block.plain_screen
    else:
        group, (literals, prefixes, suffixes, always) = block.full, block.full_screen
    if not (always or name in literals or name.startswith(prefixes) or name.endswith(suffixes)):
        return None
    return _first_hit((group,), path, is_dir, None)


def apply_ignores(entries: Sequence[Entry]) -> tuple[list[Entry], list[dict]]:
    """按 ``.gitignore`` 与固定黑名单剥；返回 ``(保留的, 剥掉的 [{path, reason}])``，各自按路径排序。

    一个路径从浅到深逐级看（上级目录被忽略，整条路径就被忽略，``!`` 救不回来）；
    ``.gitignore`` 文件自己不会因为命中某条规则被剥，但落在被忽略目录里的照剥。
    ``.gitignore`` 匹配共用一份工作量额度（``GITIGNORE_WORK_BUDGET``）；固定黑名单是自己的、很短，不计额度。
    """
    block = _compile_blocklist(BLOCKLIST)
    budget = _Budget(GITIGNORE_WORK_BUDGET)
    groups: list[tuple] = []  # 每个规则文件一组，从浅到深
    dirs: dict[str, tuple[_Rule | None, _Rule | None]] = {}

    def git_verdict(path: str, is_dir: bool) -> _Rule | None:
        if not groups:
            return None
        rule = _first_hit(groups, path, is_dir, budget)  # 后命中的说了算；那条是 ``!`` 取反就不算被忽略
        return None if rule is None or rule.negate else rule

    def inherited(directory: str) -> tuple[_Rule | None, _Rule | None]:
        """``directory`` 自己或某个上级目录命中的 ``(.gitignore 规则, 黑名单规则)``，各自最浅的那级说了算。
        缓存的是这个结论：每个目录只求一次值，一个路径只往上走到第一个算过的目录。"""
        missing: list[str] = []
        git_hit: _Rule | None = None
        block_hit: _Rule | None = None
        while directory not in dirs:
            missing.append(directory)
            cut = directory.rfind("/")
            if cut < 0:
                break
            directory = directory[:cut]
        else:
            git_hit, block_hit = dirs[directory]
        for d in reversed(missing):
            if git_hit is None:
                git_hit = git_verdict(d, True)
            if block_hit is None:
                block_hit = _blocklist_verdict(block, d, True)
            dirs[d] = (git_hit, block_hit)
        return git_hit, block_hit

    # 根与各级子目录里的 .gitignore，从浅到深；自己落在被忽略（或被黑名单剥掉）目录里的规则文件不算。
    # 管得到它各级上级目录的只有比它浅的规则文件，而它们都已收进来了，所以这里缓存下的结论后面照用。
    rule_count = 0
    for entry in sorted(
        (e for e in entries if _name(e.path) == ".gitignore"), key=lambda e: (e.path.count("/"), e.path)
    ):
        cut = entry.path.rfind("/")
        base = entry.path[:cut] if cut >= 0 else ""
        if base and any(inherited(base)):
            continue
        rules: list[_Rule] = []
        for line in entry.data.decode("utf-8-sig", errors="replace").split("\n"):
            rule = _parse_rule(line, entry.path, base)
            if rule is not None:
                rules.append(rule)
                rule_count += 1
                if rule_count > GITIGNORE_MAX_RULES:
                    raise PackageError(
                        _RULES_REASON,
                        [f"`.gitignore` 里的规则（所有 .gitignore 加起来）超过 {GITIGNORE_MAX_RULES} 条"],
                    )
        if rules:
            groups.append(_group(base, rules))

    kept: list[Entry] = []
    stripped: list[dict] = []
    for entry in sorted(entries, key=lambda e: e.path):
        path = entry.path
        name = _name(path)
        reason: str | None = None
        if name.casefold() == MANIFEST:
            reason = "服务端定稿时重写"
        else:
            cut = path.rfind("/")
            git_hit, block_hit = inherited(path[:cut]) if cut >= 0 else (None, None)
            keep_self = name == ".gitignore"
            if git_hit is None and not keep_self:
                git_hit = git_verdict(path, False)
            if git_hit is not None:
                reason = f".gitignore（{git_hit.source}：{git_hit.text}）"
            else:
                if block_hit is None and not keep_self:
                    block_hit = _blocklist_verdict(block, path, False)
                if block_hit is not None:
                    reason = f"固定黑名单（{block_hit.text}）"
        if reason is None:
            kept.append(entry)
        else:
            stripped.append({"path": path, "reason": reason})
    return kept, stripped


# ── 限额与预检 ───────────────────────────────────────────────────────────


def check_limits(entries: Sequence[Entry], *, max_bytes: int) -> None:
    """只看剥离后保留的：总字节、条数、单个文件大小。"""
    problems: list[str] = []
    total = sum(len(e.data) for e in entries)
    if total > max_bytes:
        problems.append(f"总大小 {_size(total)}，超过上限 {_size(max_bytes)}")
    if len(entries) > MAX_FILES:
        problems.append(f"共 {len(entries)} 个文件，超过上限 {MAX_FILES} 个")
    for e in entries:
        if len(e.data) > MAX_FILE_BYTES:
            problems.append(f"{_show(e.path)}：{_size(len(e.data))}，超过单个文件上限 {_size(MAX_FILE_BYTES)}")
    if problems:
        raise PackageError("安装包超出限额（剥掉不该带的文件后仍然太大）", problems)


_TOML_DETAIL = re.compile(r"canon-skill\.toml (解析失败，)?(?:第 \d+ 行：)?(.*)", re.DOTALL)


def _toml_problem(exc: CardError) -> str:
    m = _TOML_DETAIL.fullmatch(str(exc))
    detail = (m.group(1) or "") + m.group(2) if m else str(exc)
    return f"canon-skill.toml 第 {exc.line} 行：{detail}" if exc.line else f"canon-skill.toml：{detail}"


def _decode(entry: Entry) -> str:
    try:
        return entry.data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PackageError(f"{entry.path} 不是 UTF-8 文本", [f"{entry.path}：不是 UTF-8 文本"]) from exc


def precheck(entries: Sequence[Entry], *, max_bytes: int) -> Precheck:
    """上传预检：去顶层目录 → 剥离 → 限额 → ``SKILL.md`` → ``canon-skill.toml`` 与 ``VERSION`` → 凭据扫描。"""
    stripped_top = strip_top_dir(entries)
    kept, stripped = apply_ignores(stripped_top)
    check_limits(kept, max_bytes=max_bytes)
    by_path = {e.path: e for e in kept}

    skill = by_path.get("SKILL.md")
    if skill is None:
        raise PackageError("包的根目录里没有 SKILL.md", ["根目录缺少 SKILL.md（技能的名字与说明都写在它的开头）"])
    try:
        name, description, body = skill_md_meta(_decode(skill))
    except CardError as exc:
        raise PackageError(str(exc), [str(exc)]) from exc

    toml_card: dict | None = None
    toml = by_path.get("canon-skill.toml")
    if toml is not None:
        try:
            toml_card = parse_toml(_decode(toml))
        except CardError as exc:
            problem = _toml_problem(exc)
            raise PackageError(problem, [problem]) from exc
    version = by_path.get("VERSION")
    file_version: str | None = None
    if version is not None:
        try:
            file_version = version_file(version.data.decode("utf-8"))
        except UnicodeDecodeError:
            file_version = None

    findings = scan_mod.scan((e.path, e.data) for e in kept)
    return Precheck(
        name=name,
        description=description,
        skill_md=body,
        entries=tuple(kept),
        stripped=tuple(stripped),
        files=tuple(_file_row(e) for e in kept),
        toml_card=toml_card,
        version_file=file_version,
        findings=tuple(f.as_dict() for f in findings),
        total_bytes=sum(len(e.data) for e in kept),
    )


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_row(entry: Entry) -> dict:
    return {"path": entry.path, "size": len(entry.data), "sha256": _sha256(entry.data)}


# ── 确定性打包与定稿 ──────────────────────────────────────────────────────


def build_zip(entries: Iterable[Entry]) -> bytes:
    """同样的条目永远打出同样的字节：按路径排序、时间戳 1980-01-01、权限 0o644、DEFLATED。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for entry in sorted(entries, key=lambda e: e.path):
            info = zipfile.ZipInfo(entry.path, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (_REGULAR | 0o644) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(info, entry.data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
    return buf.getvalue()


def finalize(
    entries: Sequence[Entry], *, name: str, version: str, built_at: str, site: str = ""
) -> tuple[bytes, dict]:
    """加 ``MANIFEST`` 再打包。清单由服务端写：``files`` 与包里实际的文件一一对应，上传者伪造不了。"""
    if any(PurePosixPath(e.path).name.casefold() == MANIFEST for e in entries):
        raise ValueError(f"{MANIFEST} 由定稿时写入，条目里不应已有")
    manifest: dict = {
        "name": name,
        "version": version,
        "built_at": built_at,
        "files": {e.path: _sha256(e.data) for e in entries},
    }
    if site:
        manifest["site"] = site
    text = json.dumps(manifest, sort_keys=True, indent=2, ensure_ascii=False)
    data = build_zip([*entries, Entry(MANIFEST, text.encode("utf-8"))])
    return data, manifest


# ── 落盘与读包 ───────────────────────────────────────────────────────────


def _safe_segment(value: str, what: str) -> str:
    if not value or value.startswith(".") or "/" in value or "\\" in value or "\x00" in value:
        raise ValueError(f"{what}不能当目录 / 文件名用：{value!r}")
    return value


def draft_path(root: Path, vid: int) -> Path:
    return root / ".drafts" / f"{int(vid)}.zip"


def package_path(root: Path, name: str, version: str) -> Path:
    return root / _safe_segment(name, "技能名") / f"{_safe_segment(version, '版本号')}.zip"


def write_atomic(path: Path, data: bytes) -> None:
    """同目录临时文件 + ``os.replace``：读的人要么看到旧的、要么看到新的，不会看到写了一半的。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def load_entries(path: Path) -> list[Entry]:
    """读自己写的 zip（草稿 / 安装包），不再做预检。安装包里的 ``MANIFEST`` 也在其中。"""
    with zipfile.ZipFile(path) as zf:
        return [Entry(i.filename, zf.read(i)) for i in zf.infolist() if not i.is_dir()]


def read_member(path: Path, member: str) -> bytes | None:
    with zipfile.ZipFile(path) as zf:
        try:
            return zf.read(member)
        except KeyError:
            return None


# ── 差异 ─────────────────────────────────────────────────────────────────


def changed_paths(old: Sequence[Mapping], new: Sequence[Mapping]) -> dict:
    """两份 ``files`` 清单（``{path, size, sha256}``）按 sha256 比。"""
    before = {f["path"]: f["sha256"] for f in old}
    after = {f["path"]: f["sha256"] for f in new}
    return {
        "added": sorted(p for p in after if p not in before),
        "modified": sorted(p for p in after if p in before and after[p] != before[p]),
        "removed": sorted(p for p in before if p not in after),
    }


def _as_text(data: bytes) -> str | None:
    if len(data) > scan_mod.TEXT_MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _lines(text: str) -> list[str]:
    return re.findall(r"[^\n]*\n|[^\n]+", text)


def unified_diff(old: Path | None, new: Path) -> str:
    """逐文件 unified diff（``a/`` ``b/`` 前缀，新增 ``--- /dev/null``，删除 ``+++ /dev/null``）。
    二进制 / 解不成 UTF-8 / 过大的文件只写一行 ``Binary files …``；不含 ``MANIFEST``。"""
    before = {e.path: e.data for e in load_entries(old)} if old is not None else {}
    after = {e.path: e.data for e in load_entries(new)}
    before.pop(MANIFEST, None)
    after.pop(MANIFEST, None)
    out: list[str] = []
    for path in sorted(before.keys() | after.keys()):
        old_data, new_data = before.get(path), after.get(path)
        if old_data == new_data:
            continue
        old_text = "" if old_data is None else _as_text(old_data)
        new_text = "" if new_data is None else _as_text(new_data)
        if old_text is None or new_text is None:
            out.append(f"Binary files a/{path} and b/{path} differ\n")
            continue
        header_old = "/dev/null" if old_data is None else f"a/{path}"
        header_new = "/dev/null" if new_data is None else f"b/{path}"
        chunk: list[str] = []
        for line in _difflib_unified_diff(_lines(old_text), _lines(new_text), header_old, header_new):
            chunk.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
        if not chunk:  # 空文件的新增 / 删除：difflib 不出内容，留个头
            chunk = [f"--- {header_old}\n", f"+++ {header_new}\n"]
        out.extend(chunk)
    return "".join(out)
