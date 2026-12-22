"""使用日志：谁、什么时候、从哪个 IP、用了什么、结果、耗时，一行一条，打到 stderr。

在 ``docker logs canon`` / ``kubectl logs`` 里看：``docker logs canon 2>&1 | grep 使用``。数据库里的审计照记，
这里只是给人 grep 的流水，不替代审计。

    2026-10-19 18:03:07 使用 wendy 192.168.4.20 mcp get_doc 成功 35ms basename=00-目录细则

字段顺序固定：用户 IP 渠道 做了什么 结果 [耗时] [键=值…]。用户不明写 ``?``，IP 不明写 ``-``；值里的空白折成一个
空格，过长截断。工具参数先过 ``digest_args`` 脱敏（token 打码、正文只记长度，和审计同一份规则）。

IP 是请求的来源地址：反代 / ingress 后面靠 uvicorn 的 ``FORWARDED_ALLOW_IPS`` 信任 ``X-Forwarded-For`` 才是真实 IP；
本机 Docker Desktop 的端口转发会把来源换成网关地址（172.17.0.1）。

自带一个写 stderr 的 handler、不往根 logger 传：不依赖 uvicorn 怎么配日志，也不会和访问日志重复。
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Mapping
from typing import Any

from canon.core import usage_stats

OK = "成功"
REFUSED = "被拒"
FAILED = "出错"
UNAUTHENTICATED = "未认证"
#: 登录这个动作的名字（``what``）。统计与看板都按它认「登录没成功」
LOGIN = "登录"
#: 单个值最多这么多字
VALUE_CAP = 80
_SPACE = re.compile(r"\s+")

#: 名字沾上这几个词的参数整个打码——不管它实际装的是不是真密钥，审计行不是分辨
#: 「这次恰好是不是敏感值」的地方，名字像就当它是。
_REDACT_KEY_RE = re.compile(r"token|secret|password|authorization|cookie", re.IGNORECASE)
#: 超过这个长度的自由文本一律只记长度，不独独看 content 的脸色——plan 2 的
#: ``suggestion`` 一类长字段同理，别把一整段正文摘进审计。
_AUDIT_LONG_TEXT_CAP = 200


def digest_args(kwargs: Mapping[str, Any]) -> dict[str, str]:
    """审计与使用日志里只留参数的样子（内容正文不进审计）：token 一类的键整个打码，
    正文记长度、变更集记项数，别的长文本同样只记长度，其余截 80 字。"""
    out: dict[str, str] = {}
    for key, value in kwargs.items():
        if not value:
            continue
        if _REDACT_KEY_RE.search(key):
            out[key] = "<redacted>"
        elif key in ("content", "description", "suggestion", "quote", "note") and isinstance(value, str):
            # 贡献的说明、建议、引文、审核备注都是正文：只记长度
            out[key] = f"<{len(value)} 字符>"
        elif key == "changes" and isinstance(value, list):
            out[key] = f"<{len(value)} 项>"
        elif isinstance(value, str) and len(value) > _AUDIT_LONG_TEXT_CAP:
            out[key] = f"<{len(value)} 字符>"
        else:
            out[key] = str(value)[:80]
    return out

log = logging.getLogger("canon.usage")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s 使用 %(message)s", "%Y-%m-%d %H:%M:%S"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = _SPACE.sub(" ", str(value)).strip()
    return text if len(text) <= VALUE_CAP else text[: VALUE_CAP - 1] + "…"


def duration(seconds: float) -> str:
    return f"{seconds * 1000:.0f}ms" if seconds < 10 else f"{seconds:.1f}s"


def line(
    *,
    user: Any,
    ip: Any,
    channel: str,
    what: Any,
    status: str,
    seconds: float | None = None,
    detail: Mapping[str, Any] | None = None,
) -> str:
    parts = [_clean(user) or "?", _clean(ip) or "-", channel, _clean(what) or "-", status]
    if seconds is not None:
        parts.append(duration(seconds))
    for key, value in (detail or {}).items():
        text = _clean(value)
        if text:
            parts.append(f"{key}={text}")
    return " ".join(parts)


def doc_read(name: str, result: Any, args: Mapping[str, Any]) -> str | None:
    """这次工具调用是不是「读了一篇文档」：成功的 ``get_doc`` 返回那篇的 basename，别的返回 None。

    取返回里的 basename，返回里没有就用参数里的。找不到（``result`` 是 None）、被拒的都不算；
    返回里带 ``error`` 的也不算——``section`` 对不上时 ``get_doc`` 回的是 ``{"error": "没有名为…的小节", "outline": …}``
    （没有 ``ok: False``），没读到那一节，网页上同样的情况是 404、也不计。
    带不带 ``section`` / ``raw`` 都算：MCP 说明推荐的路径是 ``search_kb(outline=True)`` → ``get_doc(section=…)``，
    根本没有不带参数的那次。同一个人 10 分钟内重复读同一篇只算一次，是 ``usage_stats.note_doc`` 的去重，不在这里。
    MCP 与网页上的工具镜像共用这一处，两边口径不会跑偏。
    """
    if name != "get_doc" or not isinstance(result, dict) or result.get("ok") is False or "error" in result:
        return None
    return result.get("basename") or args.get("basename") or None


def record(**fields: Any) -> None:
    """打一行使用日志，并记进使用统计的内存计数。永远不抛：日志与统计出问题都不能拖垮请求。

    可选关键字 ``doc=<basename>``：这次调用读了这篇文档，顺带记进热门文档的计数（同一个人、同一篇、同一渠道
    10 分钟内只算一次，见 ``usage_stats.note_doc``）；它**不进** stderr 那一行（``line`` 看不到它）。
    计数只改内存，不碰库（见 ``usage_stats``）。

    交给统计的 ``user``：**未认证**的调用、**没成功的登录**一律记成 ``?``——这两种里的名字是对方填的
    （登录框里的用户名可能是误填的密码，git 基本认证里的用户名谁都能编），不能让攻击者可控的字符串
    成为 ``usage_daily`` 的键。stderr 那一行照旧写原文，那是给人 grep 的流水。
    """
    doc = fields.pop("doc", None)
    try:
        log.info(line(**fields))
    except Exception:  # noqa: BLE001
        pass
    try:
        status = fields.get("status")
        unverified = status == UNAUTHENTICATED or (fields.get("what") == LOGIN and status != OK)
        user = None if unverified else fields.get("user")
        usage_stats.note(
            user=user,
            channel=fields.get("channel"),
            what=fields.get("what"),
            status=status,
            seconds=fields.get("seconds"),
        )
        if doc:
            usage_stats.note_doc(doc, fields.get("channel"), user=user)
    except Exception:  # noqa: BLE001
        pass
