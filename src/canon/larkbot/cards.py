"""机器人发给 Lark 的卡片：回答卡、占位卡、一行字的卡；固定文案；模型输出的净化。

纯函数，不碰网络、不碰库、不打日志。结构照 ``tests/fixtures/larkbot/card_shapes.json``（JSON 2.0，
发、原地更新、按钮回调都在真实应用上验证过）。**卡片长什么样只有这个文件知道**：测试和别的模块
一律经 ``texts`` / ``actions`` / ``color`` 读，2.0 换成别的结构时只改这里。

模型的输出、文档名、小节名都是不可信文本——会被 Lark 当 markdown 渲染，所以净化的目标是：
不能让它变出别的站点的链接、``<at>`` 之类的标签、冒充出处区的行。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import quote, urlsplit

from canon.core.provenance import STALE_DAYS

if TYPE_CHECKING:
    from canon.larkbot.store import Bot

#: 正文最多多少个字符；超过就截断
BODY_MAX = 3000
#: 出处、降级条目各最多列几条
LIST_MAX = 8
#: 整张卡的 JSON（UTF-8）上限
CARD_MAX_BYTES = 30_000

#: 流式卡（卡片实体）里两个会被推文本的元素的 ``element_id``：进度行、正文区
PROGRESS_ID = "progress"
BODY_ID = "body"
#: 打字机的速度：每 40 毫秒出 2 个字（默认是 70 毫秒 1 个字，跟不上模型出字）；新内容到了、旧的还没打完就直接上屏
STREAMING_CONFIG = {"print_frequency_ms": {"default": 40}, "print_step": {"default": 2}, "print_strategy": "fast"}

#: 零宽空格：插在 ``://`` 的冒号后面，客户端就不把它认成可点的链接
_ZWSP = "\u200b"


@dataclass(frozen=True, slots=True)
class Source:
    """出处区里的一条：文档、小节（可无）、是否人工核实、是否过期。"""

    basename: str
    section: str | None
    verified: bool
    stale: bool


#: 默认的帮助正文（后台「帮助文案」留空时用它；也是后台预填的默认）。末尾那句「保存不保存对话」随机器人的设置变，由 ``usage_text`` 接上
USAGE_BODY = (
    "直接发问题就行，我会边查边写。\n"
    "可以用的指令（群里要先 @ 我）：\n"
    "· 新会话（/new）：清掉上文，重新开始\n"
    "· 停止（/stop）：中止正在回答的这一问\n"
    "· 压缩（/compact）：把较早的对话压成摘要，腾出上文\n"
    "· 报告缺陷（/report）：对最近一次回答提意见\n"
    "· 帮助（/help）：看这份说明\n"
    "本机器人只回答它可见范围内的知识库内容。"
)


def duration_text(minutes: int) -> str:
    """时长说给人听：整天说「N 天」、整小时说「N 小时」，否则「N 分钟」。"""
    if minutes > 0 and minutes % 1440 == 0:
        return f"{minutes // 1440} 天"
    if minutes > 0 and minutes % 60 == 0:
        return f"{minutes // 60} 小时"
    return f"{minutes} 分钟"


def usage_text(bot: Bot) -> str:
    """这个机器人回「帮助」的话：管理员写的帮助文案（没写就用 ``USAGE_BODY``），空一行，再接一句保存与否的实情
    （随「存库」与闲置时长变，管理员改不了）。"""
    idle = duration_text(bot.idle_minutes)
    if bot.keep_context:
        tail = f"对话上下文会加密保存，闲置 {idle}后删除，服务重启也能接着聊；另外记录使用次数与你的 Lark 姓名。"
    else:
        tail = f"不保存对话内容：上下文只在内存里，闲置 {idle}或服务重启后清空；另外记录使用次数与你的 Lark 姓名。"
    return f"{bot.help_text or USAGE_BODY}\n\n{tail}"


def expired_note(minutes: int) -> str:
    """回答卡顶上的「会话过期了」：说的是这个机器人实际的闲置时长（``minutes`` 是 ``Bot.idle_minutes``）。"""
    return f"距上次提问已超过 {duration_text(minutes)}，已按新会话处理"


#: 被动提示与「回一句」的固定文案（键是 ``dispatch.Say.hint``）。``"usage"`` 不在这里：帮助随机器人的设置变，
#: ``answer.run_say`` 遇到它现拼（``usage_text``）
HINTS: dict[str, str] = {
    "p2p_only": "这个机器人只支持私聊",
    "chat_pending": "这个群还没开通，请联系知识库管理员",
    "text_only": "目前只看得懂文字",
    "too_long": "问题太长了，请精简后再发",
    "busy": "上一个问题还在查，稍等（发「停止」可以中止）",
    "rate": "问得太快了，稍后再问",
    "queue_full": "现在排队的人有点多，稍后再问",
    "new_session": "已开始新会话",
    "no_report": "这里没有开通报告缺陷",
    "no_llm": "问答暂时不可用",
    "no_scope": "这个机器人还没配置可见范围",
    "form_failed": "报告表单发不出去：请先私聊本机器人一次，再点「报告缺陷」",
    "form_opened": "请填写表单",  # 点「报告缺陷」时的 toast（私聊）
    "form_sent": "表单已私信给你；没收到就先私聊本机器人一次",  # 同上（群里；决策 12）
    # 手动压缩对话的回复（指令的回复：每次都回，不节流）
    "compacted": "已把之前的对话压缩成摘要，最近一轮原样保留",
    "compact_none": "现在不用压缩：对话还很短，或者刚压缩过",  # 也包括「正有一份自动压缩在途」
    "compact_failed": "这次没压缩成，对话照旧",
    # 「停止」指令的回复（同上，不节流）
    "stopped": "已停止",
    "nothing_to_stop": "现在没有正在回答的问题",
}

#: 卡片里的固定说明（右列是放哪，只是备忘）
NOTES: dict[str, str] = {
    "overflow_retried": "对话太长，已按新会话回答",  # 顶上
    "overflow_retrying": "对话太长，正在按新会话重答…",  # 占位卡
    "trimmed": "对话较长，较早的几轮已不再带入；发「新会话」可以重新开始",  # 页脚
    "compacted": "对话较长，较早的几轮已压缩成摘要；发「新会话」可以重新开始",  # 页脚（压过之后的第一次回答）
    "no_basis": "没有在本机器人可见的范围里找到依据",  # 正文前
    "footer": "只基于本机器人可见的知识库内容 · 引用前请核对原文",  # 页脚
    "group": "本群所有成员可见",  # 页脚
    "truncated": "…（回答较长，已截断）",  # 正文末
    "failed": "这次没答上来，稍后再试",  # 失败卡
    "changed": "机器人的配置变了，请重新提问",  # 答的这一阵子角色被收窄：占位卡换成它，旧范围的回答不送出
    "empty": "这次没有得到回答，换个问法再试试",  # 空回答卡
    "report_form": "提交后进入知识库的审核队列，会记下你的 Lark 姓名。",  # 报告表单里提交按钮上面
    "searching": "正在查知识库…",  # 占位卡 / 流式卡的进度行（查的时候）
    "writing": "正在写回答…",  # 流式卡的进度行（模型开始出字之后）
    "aborted": "这次回答已中止",  # 这一轮被中止时，占位卡 / 流式卡换成它
    "stopped": "已停止回答",  # 使用者发了「停止」：占位卡 / 流式卡换成它
}

#: 模型没能正常答完时顶上那一行（键同 ``FallbackEvent.kind``）
DEGRADED = {
    "provider": "模型暂时不可用",
    "overflow": "对话太长，模型处理不了",
    "max_steps": "检索步数用尽，回答可能不完整",
    "deadline": "查得太久，先给出已找到的",
}

#: 报告表单里「不针对某一篇」那一项的值（它不是文档名；选了它、或者什么都没选，一律是「缺了什么」）
NONE_TARGET = "__none__"
NONE_LABEL = "不针对某一篇（库里缺内容）"
#: 表单里的类型下拉（针对某一篇时才有用；「缺了什么」由「不针对某一篇」决定，不在这里让人选）
REPORT_TYPES = (("error", "内容有误"), ("outdated", "已过时"), ("other", "其他"))
#: 表单里说明输入框的字数上限（Lark 输入框的上限）；默认填进去的「我问的是……」也得装得下
DESC_MAX_LENGTH = 1000


# ── 净化 ─────────────────────────────────────────────────────────────────

_WIKILINK = re.compile(r"\[\[([^\[\]#]+)(?:#([^\[\]]*))?\]\]")
# 地址里允许一层成对的括号（``javascript:alert(1)``），否则尾巴上多出来的 ``)`` 会留在正文里
_IMAGE = re.compile(r"!\[([^\[\]]*)\]\((?:[^()]|\([^()]*\))*\)")
_LINK = re.compile(r"\[([^\[\]]*)\]\(((?:[^()]|\([^()]*\))*)\)")
# 只匹配 ``https:`` 本身，主机段用前瞻看（不吞）：一段文字里每个 ``https?:`` 都要单独判一次，
# 否则 ``https://a.com/x和https://evil.com`` 里的第二个会被第一个吞进去。
# 主机段只在 ASCII 空格 / 制表 / 回车 / 换行与 ``/ ? #`` 处停：反斜杠、``\x85``、不换行空格这些，
# 解析库和浏览器各有各的理解，一律留在主机段里让 ``_origin`` 拒掉（不要换成 ``\s``，它是 Unicode 的）
_BARE_URL = re.compile(r"https?:(?=//([^ \t\r\n/?#]*))", re.IGNORECASE)
#: 保留下来的链接在拼接期间的占位符（私用区字符 + 序号）；输入里原有的这两个字符先去掉，免得被伪造
_HOLD_OPEN, _HOLD_CLOSE = "\ue000", "\ue001"
_HELD = re.compile(f"{_HOLD_OPEN}(\\d+){_HOLD_CLOSE}")
_DEFAULT_PORTS = {"http": 80, "https": 443}
#: 名字里的括号换成全角：``](`` 截不断链接，也换不了地址
_FULLWIDTH = str.maketrans("[]()", "［］（）")


def _origin(url: str) -> tuple[str, str, int] | None:
    """``(协议, 主机名, 端口)``，主机名已转小写、省略的端口按协议补；认不出或带可疑字符 → ``None``。

    带用户名密码段（``@``）、空白、控制字符、反斜杠的一律不认——浏览器与解析库对它们的理解可能不一样。
    """
    if not url or any(c.isspace() or c == "\\" or ord(c) < 32 or ord(c) == 127 for c in url):
        return None
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname or "@" in parts.netloc:
        return None
    return parts.scheme, parts.hostname, _DEFAULT_PORTS[parts.scheme] if port is None else port


def _defang(text: str, site_origin: tuple[str, str, int] | None) -> str:
    """裸地址：每个 ``https?:`` 单独判——``//`` 后到第一个 ``/ ? #`` 或 ASCII 空白（空格、制表、回车、换行）
    为止的主机段不是本站，就在 ``://`` 的冒号后面插零宽空格。主机段里的反斜杠、Unicode 空白、控制字符
    都不终止它，而是让 ``_origin`` 拒掉整个地址。幂等：已拆的（冒号后有零宽空格）不会再匹配。"""

    def fix(match: re.Match[str]) -> str:
        scheme_colon, host = match.group(0), match.group(1)
        if site_origin is not None and _origin(f"{scheme_colon}//{host}") == site_origin:
            return scheme_colon
        return scheme_colon + _ZWSP

    return _BARE_URL.sub(fix, text)


def _keepable(url: str, site_origin: tuple[str, str, int] | None) -> bool:
    """链接地址能不能原样留：本站，且干净——恰好一个 ``://``，没有空白与 ``( ) [ ] < >``。

    否则地址里能夹带 ``](``、括号和第二个地址，原样输出就等于把整串不可信文本放进了链接。
    """
    return (
        site_origin is not None
        and url.count("://") == 1
        and not any(c in url for c in "()[]<>")
        and not any(c.isspace() for c in url)
        and _origin(url) == site_origin
    )


def _wikilink(match: re.Match[str]) -> str:
    doc, section = match.group(1).strip(), (match.group(2) or "").strip()
    return f"「{doc} · {section}」" if section else f"「{doc}」"


def _links(text: str, site_origin: tuple[str, str, int] | None) -> str:
    """第 3、4 步：链接要么原样留下（本站），要么只留文字；剩下的文字里的裸地址再拆掉。

    丢掉一个链接只留文字，前后的字会因此挨在一起（``[z]`` + ``(http:evil.com)`` → ``[z](http:evil.com)``），
    拼出新的链接或新的裸地址。所以分三步：①要保留的链接先换成占位符；②对**整串**把 ``](`` 换成全角、
    再拆裸地址——结果里除了保留的链接，任何位置都不会有 ``](``；③占位符换回链接。
    输入里原有的占位符字符由 ``sanitize`` 在第一步之前去掉（晚了会绕过前两步，见 ``test_forged_placeholder…``）。
    """
    kept: list[str] = []

    def hold(match: re.Match[str]) -> str:
        label, url = match.groups()
        if not _keepable(url, site_origin):
            return label
        kept.append(f"[{_defang(label, site_origin)}]({url})")
        return f"{_HOLD_OPEN}{len(kept) - 1}{_HOLD_CLOSE}"

    text = _defang(_LINK.sub(hold, text).replace("](", "］（"), site_origin)
    return _HELD.sub(lambda m: kept[int(m.group(1))], text)


def sanitize(text: str, *, site: str = "") -> str:
    """模型的输出 → 可以放进卡片的 markdown。顺序见 spec：

    ``[[文档#小节]]`` → 图片只留文字 → 链接（只留本站的）与裸地址 → ``<`` 全角 → 截断。
    本站 = 协议、主机名、端口全等且没有用户名密码段（不是字符串前缀比较）；链接地址还得干净（见 ``_keepable``）；
    ``site`` 为空则一个链接都不留。裸地址在一段文字里出现几次就判几次。
    """
    site_origin = _origin(site)
    # 先去掉输入里的占位符字符：晚了，它们会夹在 ``!`` 与 ``[`` 之间、``[`` 与 ``[`` 之间躲过第 1、2 步，
    # 去掉之后这几个字才挨到一起
    text = text.replace(_HOLD_OPEN, "").replace(_HOLD_CLOSE, "")
    text = _WIKILINK.sub(_wikilink, text)
    text = _IMAGE.sub(lambda m: m.group(1), text)
    text = _links(text, site_origin)
    text = text.replace("<", "＜")
    if len(text) > BODY_MAX:
        text = _cut(text, BODY_MAX, site_origin)
    return text


def _cut(text: str, length: int, site_origin: tuple[str, str, int] | None) -> str:
    """截到 ``length`` 个字符再加截断提示。截断发生在拆地址之后，切点可能落在本站主机中间
    （``https://kb.example.co``，少一个字母就是另一个能注册的域名），所以截完再拆一次——
    完整的本站主机仍判本站，被切短的被拆；被切残的 ``[a](https://kb.example.co`` 里的地址也一样。"""
    return _defang(text[:length], site_origin) + NOTES["truncated"]


def _name(text: str, site_origin: tuple[str, str, int] | None) -> str:
    """文档名、小节名：不可信，还要拼进 ``[名字](链接)``——压成一行、``<`` 与括号全角、裸地址拆掉。"""
    text = " ".join(text.split()).replace("<", "＜").translate(_FULLWIDTH)
    return _defang(text, site_origin)


# ── 卡片的积木（结构只在这一节） ───────────────────────────────────────────


def _card(
    title: str,
    color_name: str,
    elements: list[dict[str, Any]],
    *,
    multi: bool = False,
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``multi``：照实测过的表单卡与回调里换上去的卡，带 ``config.update_multi``（2.0 默认就是它，写出来是照实测）。
    ``config`` 给了就整个用它（流式卡带 ``streaming_mode`` 等）。"""
    card: dict[str, Any] = {"schema": "2.0"}
    if config is not None:
        card["config"] = config
    elif multi:
        card["config"] = {"update_multi": True}
    card["header"] = {"title": {"tag": "plain_text", "content": title}, "template": color_name}
    card["body"] = {"elements": elements}
    return card


def _markdown(lines: Sequence[str]) -> dict[str, Any]:
    return {"tag": "markdown", "content": "\n".join(lines)}


def _button(text: str, value: dict[str, Any]) -> dict[str, Any]:
    return {
        "tag": "column",
        "width": "auto",
        "elements": [
            {
                "tag": "button",
                "text": {"tag": "plain_text", "content": text},
                "type": "default",
                "behaviors": [{"type": "callback", "value": value}],
            }
        ],
    }


def _buttons(can_report: bool, group: bool = False) -> dict[str, Any]:
    """``g``：群里的回答卡，点了「报告缺陷」「新会话」的回调靠它挑提示语、认会话（报告：私信表单；新会话：只清群里的那一个，
    不连提问人的私聊会话一起清）。客户端送回来的，不授予任何东西。"""
    columns = [_button("报告缺陷", {"a": "report", "g": 1} if group else {"a": "report"})] if can_report else []
    columns.append(_button("新会话", {"a": "new", "g": 1} if group else {"a": "new"}))
    return {"tag": "column_set", "flex_mode": "none", "columns": columns}


def _source_lines(sources: Sequence[Source], unsourced: int, site: str, linked: bool) -> list[str]:
    site_origin = _origin(site)
    lines: list[str] = []
    if sources:
        lines.append("出处")
    for number, source in enumerate(sources[:LIST_MAX], 1):
        name = _name(source.basename, site_origin)
        if source.section:
            name += " · " + _name(source.section, site_origin)
        if linked:
            url = f"{site.rstrip('/')}/doc/{quote(source.basename, safe='')}"
            if source.section:
                url += "#" + quote(source.section, safe="")
            name = f"[{name}]({url})"
        flags = ("" if source.verified else " ⚠ 未核实") + (f" ⚠ 超过 {STALE_DAYS} 天未核对" if source.stale else "")
        lines.append(f"{number}. {name}{flags}")
    if unsourced > 0:
        lines.append(f"有 {unsourced} 处引用没能对上本次检索，请以原文为准")
    return lines


def _hit_lines(hits: Sequence[dict[str, Any]], site: str) -> list[str]:
    site_origin = _origin(site)
    names = [str(h.get("basename") or h.get("title") or h.get("path") or "") for h in hits]
    names = [_name(n, site_origin) for n in names if n.strip()][:LIST_MAX]
    return ["已经搜到的：", *(f"- {n}" for n in names)] if names else []


def _size(card: dict[str, Any]) -> int:
    return len(json.dumps(card, ensure_ascii=False).encode("utf-8"))


def _halve(text: str, site_origin: tuple[str, str, int] | None) -> str:
    core = text.removesuffix(NOTES["truncated"])
    return _cut(core, len(core) // 2, site_origin)


def answer_card(
    title: str,
    *,
    body: str,
    sources: Sequence[Source] = (),
    unsourced: int = 0,
    no_basis: bool = False,
    top_notes: Sequence[str] = (),
    foot_notes: Sequence[str] = (),
    degraded: str | None = None,
    hits: Sequence[dict[str, Any]] = (),
    site: str = "",
    link_sources: bool = True,
    can_report: bool = True,
    group: bool = False,
) -> dict[str, Any]:
    """一张回答卡：标题是机器人名；正文区、出处区、降级条目区、页脚，最后是按钮。

    ``degraded`` 或 ``no_basis`` 时标题橙色，否则蓝色。整张卡超过 ``CARD_MAX_BYTES`` 就依次：
    去掉降级条目区 → 出处不再做链接 → 正文一半一半地截 → （还不够时）去掉出处区。
    """
    lead = [*top_notes]
    if degraded:
        lead.append(DEGRADED[degraded])
    if no_basis:
        lead.append(NOTES["no_basis"])
    foot = [NOTES["footer"], *([NOTES["group"]] if group else []), *foot_notes]
    colour = "orange" if degraded or no_basis else "blue"
    text = sanitize(body, site=site)
    hit_lines = _hit_lines(hits, site)
    show_hits, show_sources, linked = True, True, bool(link_sources and site)

    def build() -> dict[str, Any]:
        elements: list[dict[str, Any]] = []
        if lead or text:
            elements.append(_markdown([*lead, *([text] if text else [])]))
        source_lines = _source_lines(sources, unsourced, site, linked) if show_sources else []
        if source_lines:
            elements.append(_markdown(source_lines))
        if show_hits and hit_lines:
            elements.append(_markdown(hit_lines))
        elements.append(_markdown(foot))
        elements.append(_buttons(can_report, group))
        return _card(title, colour, elements)

    card = build()
    while _size(card) > CARD_MAX_BYTES:
        if show_hits and hit_lines:
            show_hits = False
        elif linked:
            linked = False
        elif text.removesuffix(NOTES["truncated"]):
            text = _halve(text, _origin(site))
        elif show_sources and (sources or unsourced > 0):
            show_sources = False
        else:
            break  # 剩下的是调用方传进来的固定说明，没得再省了
        card = build()
    return card


def placeholder_card(title: str, text: str = NOTES["searching"]) -> dict[str, Any]:
    """先发出去占位的卡：一行字，没有按钮；答完后原地换成回答卡。"""
    return _card(title, "blue", [_markdown([text])])


def progress_line(lookups: int, reads: int, *, writing: bool = False, retrying: bool = False) -> str:
    """流式卡 / 分段刷新的进度行：开头（重答 > 写 > 查）加上「检索 N 次 · 读了 N 篇」（为 0 的不写）。
    「查」时计数用一个空格接在后面，其余用全角括号括起来。"""
    lead = NOTES["overflow_retrying"] if retrying else NOTES["writing"] if writing else NOTES["searching"]
    counts = [f"检索 {lookups} 次"] if lookups > 0 else []
    if reads > 0:
        counts.append(f"读了 {reads} 篇")
    if not counts:
        return lead
    joined = " · ".join(counts)
    return f"{lead}（{joined}）" if writing or retrying else f"{lead} {joined}"


def live_card(title: str, progress: str, body: str = "", *, site: str = "", streaming: bool = True) -> dict[str, Any]:
    """答的过程中的卡：进度行加正文区；``body`` 在这里整段过 ``sanitize``（写到一半的链接也不放过）。

    ``streaming=True``：卡片实体用的，``streaming_mode`` 开着，两个元素各带 ``element_id``（空正文也留着元素）。
    ``streaming=False``：IM 占位卡上分段刷新用的，不带 ``config`` 与 ``element_id``；正文净化后为空就只有进度行
    （于是 ``live_card(t, NOTES["searching"], streaming=False) == placeholder_card(t)``）。
    """
    text = sanitize(body, site=site)
    if streaming:
        config = {"streaming_mode": True, "update_multi": True, "streaming_config": STREAMING_CONFIG}
        elements = [
            {**_markdown([progress]), "element_id": PROGRESS_ID},
            {**_markdown([text]), "element_id": BODY_ID},
        ]
        return _card(title, "blue", elements, config=config)
    return _card(title, "blue", [_markdown([progress]), *([_markdown([text])] if text else [])])


def settled(card: dict[str, Any]) -> dict[str, Any]:
    """流式卡收尾时整张换上去的卡：``card`` 的浅拷贝，``config`` 里 ``streaming_mode`` 关、``update_multi`` 开。不改传进来的那张。"""
    done = dict(card)
    done["config"] = {**(card.get("config") or {}), "update_multi": True, "streaming_mode": False}
    return done


def note_card(title: str, text: str, *, color: str = "blue") -> dict[str, Any]:
    """只有一行字的卡：失败、空回答、回调里换上去的结果。"""
    return _card(title, color, [_markdown([text])])


def _plain(text: str) -> dict[str, Any]:
    return {"tag": "plain_text", "content": text}


def _option(label: str, value: str) -> dict[str, Any]:
    return {"text": _plain(label), "value": value}


def report_form(title: str, *, docs: Sequence[str], question: str = "") -> dict[str, Any]:
    """报告缺陷的表单卡（结构照 ``card_shapes.json`` 的 ``form``）：针对哪一篇（下拉 ``target``）、哪里不对（下拉 ``type``）、
    说明（多行输入 ``desc``）、提交按钮。回调里表单值在 ``action.form_value``，键是组件的 ``name``。

    ``target`` 的选项：``docs`` 里每篇一项（**值是文档名原样**——回调回来时与登记过的名单对；**显示的字**把 ``<`` 换成全角），
    末尾一项 ``NONE_TARGET``；``docs`` 为空时默认选它。``question`` 非空就预填「我问的是：…」（人能改；``<`` 换成全角，超长的截短）。
    """
    options = [_option(doc.replace("<", "＜"), doc) for doc in docs] + [_option(NONE_LABEL, NONE_TARGET)]
    target: dict[str, Any] = {"tag": "select_static", "name": "target", "placeholder": _plain("选择针对哪一篇"), "options": options}
    if not docs:
        target["initial_option"] = NONE_TARGET
    kind = {
        "tag": "select_static",
        "name": "type",
        "initial_option": REPORT_TYPES[0][0],
        "placeholder": _plain("哪里不对"),
        "options": [_option(label, value) for value, label in REPORT_TYPES],
    }
    desc: dict[str, Any] = {
        "tag": "input",
        "name": "desc",
        "input_type": "multiline_text",
        "rows": 4,
        "max_length": DESC_MAX_LENGTH,
        "placeholder": _plain("说清哪里不对"),
    }
    if question:
        text = "我问的是：" + question.replace("<", "＜")
        desc["default_value"] = text if len(text) <= DESC_MAX_LENGTH else text[: DESC_MAX_LENGTH - 1] + "…"
    submit = {
        "tag": "button",
        "name": "submit",
        "text": _plain("提交"),
        "type": "primary",
        "form_action_type": "submit",
        "behaviors": [{"type": "callback", "value": {"a": "report_submit"}}],
    }
    elements = [
        _markdown(["针对哪一篇"]),
        target,
        _markdown(["哪里不对"]),
        kind,
        _markdown(["说明"]),
        desc,
        _markdown([NOTES["report_form"]]),
        submit,
    ]
    return _card(f"{title}：报告缺陷", "orange", [{"tag": "form", "name": "report_form", "elements": elements}], multi=True)


def report_done(title: str, cid: int) -> dict[str, Any]:
    """提交成功后，回调回执里换到表单卡上的那一行字（``card.type = raw``）。"""
    return _card(title, "green", [_markdown([f"已提交，编号 #{cid}。审核人处理后会更新知识库"])], multi=True)


# ── 读卡（测试与别的模块只经这三个函数看卡） ─────────────────────────────────


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    """按出现顺序走遍一棵 JSON 里的每个对象。"""
    if isinstance(node, dict):
        yield node
        for child in node.values():
            yield from _walk(child)
    elif isinstance(node, list):
        for child in node:
            yield from _walk(child)


def _content(node: Any) -> str:
    return (node.get("content") or "") if isinstance(node, dict) else ""


def texts(card: dict[str, Any]) -> str:
    """卡片里所有看得见的字——标题、正文、按钮字、输入框默认值、下拉的选项——按出现顺序用换行拼起来。"""
    header = card.get("header")
    parts = [_content(header.get("title")) if isinstance(header, dict) else ""]
    for node in _walk(card.get("body")):
        tag = node.get("tag")
        if tag == "markdown":
            parts.append(_content(node))
        elif tag == "button":
            parts.append(_content(node.get("text")))
        elif tag == "input" and isinstance(node.get("default_value"), str):
            parts.append(node["default_value"])
        elif tag == "select_static" and isinstance(node.get("options"), list):
            parts.extend(_content(option.get("text")) for option in node["options"] if isinstance(option, dict))
    return "\n".join(p for p in parts if p)


def actions(card: dict[str, Any]) -> list[dict[str, Any]]:
    """所有回调按钮与表单提交按钮带的 value，按出现顺序。"""
    found: list[dict[str, Any]] = []
    for node in _walk(card):
        behaviors = node.get("behaviors")
        for behavior in behaviors if isinstance(behaviors, list) else ():
            if isinstance(behavior, dict) and behavior.get("type") == "callback" and isinstance(behavior.get("value"), dict):
                found.append(behavior["value"])
    return found


def color(card: dict[str, Any]) -> str:
    """卡片的标题色（``blue`` / ``orange`` / ``red``…）；没有标题的卡是空串。"""
    header = card.get("header")
    return str(header.get("template") or "") if isinstance(header, dict) else ""


def reply_uuid(app_id: str, message_id: str, purpose: str) -> str:
    """回复的幂等键：同一条消息、同一个用途，重发时 Lark 只认第一次。"""
    return hashlib.sha1(f"{app_id}:{message_id}:{purpose}".encode(), usedforsecurity=False).hexdigest()[:40]
