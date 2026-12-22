"""附件字节流。

``asset`` 表就是白名单：未登记的一律 404。因此不需要在字符串层面防路径遍历——
不在表里的路径根本走不到读盘那一步。

索引器已经不收符号链接 / 联接（``Indexer._escapes_via_symlink``），但索引可能落后于
磁盘变化（同一道缝见 ``agent.tools._raw_doc``）：表里登记的路径字面上合规，磁盘上却可能
已经被换成指向库外、或库内别处的符号链接。这里用 ``resolved_rel`` 再核一道，不只是看
"root 在不在 path 的祖先里"——一个经过符号链接的路径也能满足那个包含关系，但解出来的
相对路径会跟登记的 ``rel`` 对不上。
"""

from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from canon.core.paths import resolved_rel
from canon.query.docs import find_asset
from canon.web.deps import ApiViewerDep, ConnDep, SettingsDep

router = APIRouter(tags=["assets"])


@router.get("/asset/{key:path}")
def asset(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, key: str):
    rel = find_asset(conn, key, viewer=viewer)
    if rel is None:
        raise HTTPException(status_code=404, detail="not found")
    root = Path(settings.kb_root)
    resolved = resolved_rel(root, rel)
    if resolved != rel:
        raise HTTPException(status_code=404, detail="not found")
    path = root.resolve() / resolved
    if not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path)
