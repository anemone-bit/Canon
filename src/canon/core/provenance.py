"""检索结果的来源标注。

这个结构是 web / MCP / 站内 agent 三个消费端共用的契约。「什么算已核实」由规范的
``[provenance] verified`` 定（``core/layout.py``），建索引时算好存进 ``doc.verified``——
只算这一次，消费端都读这一列，口径不会分裂。

第一版只有 kb 一层，``layer`` 恒为 "kb"；字段现在就在契约里，CLI 接入本地层
时服务端一行不用改。
"""

from __future__ import annotations

import datetime
from dataclasses import asdict, dataclass
from typing import Any, Mapping

from canon.core.layout import is_guide

STALE_DAYS = 90


@dataclass(frozen=True, slots=True)
class Provenance:
    layer: str
    verified: bool
    path: str
    evidence: str | None
    baseline_date: str | None
    updated: str | None
    commit_sha: str | None
    stale: bool

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def is_stale(
    updated: str | None,
    today: datetime.date | None = None,
    days: int = STALE_DAYS,
    undated: bool = False,
) -> bool:
    """``updated`` 距今超过 days 天，或写得认不出。

    没写 ``updated`` 时看 ``undated``：规范要求写的分区没写才算过期。没有这条要求的库里，不写日期只是
    「不知道」，不该让每一篇都挂着「引用前先核实」。
    """
    if not updated:
        return undated
    try:
        when = datetime.date.fromisoformat(updated[:10])
    except ValueError:
        return True
    return ((today or datetime.date.today()) - when).days > days


def from_doc_row(row: Mapping[str, Any], today: datetime.date | None = None) -> Provenance:
    """从 doc 表的一行构造 provenance。evidence 原样透传，不做加工。"""
    return Provenance(
        layer="kb",
        verified=bool(row["verified"]),
        path=row["path"],
        evidence=row["evidence"],
        baseline_date=row["baseline_date"],
        updated=row["updated"],
        commit_sha=row["commit_sha"],
        stale=not is_guide(row["path"])
        and is_stale(row["updated"], today=today, undated=bool(row["undated"])),
    )
