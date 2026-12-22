"""技能区的网页接口。

- **看不见 = 不存在**：看不见的技能、版本、文件、草稿一律 404，文案不暗示它存在。
- **读请求不写库**：所有 GET 只读（重建索引占着写锁时照常返回）；草稿过期清理只在上传这个 POST 里做。
- **站点地址**：提交时写进 ``.canon-skill.json`` 的 ``site`` 只用配置里的 ``public_url``，不用请求头拼——
  请求头拼出来的地址不能落盘（``core/site.py``）。
- **注册顺序**：静态段（``/uploads*``、``/install-prompt``、``/dl/…``）在前，免得 ``/{name}`` 把它们吞掉：
  ``GET ""`` → ``/uploads*`` → ``POST /install-prompt`` → ``GET /dl/{ticket}/{name}/{filename}`` →
  ``/{name}`` → ``/{name}/{ref}``（``ref`` 以 ``.zip`` 结尾是 Bearer 下载，会话访问 404）→ ``/{name}/{version}/…``。
- **下载**：两条路（票、Bearer）共用 ``serve_package``。下载是唯一「GET 里写库」的地方，而且只是顺手：
  安装记录与审计写不进去（重建索引占着写锁）就不记，文件照给。
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Annotated, Any, NoReturn

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException

from canon.core import audit, usage
from canon.core.site import site_url
from canon.identity.access import Viewer, viewer_from_db
from canon.parse.render import LinkTarget, render_markdown
from canon.skills import card as card_mod
from canon.skills import package, prompt, store, tickets
from canon.skills.scan import TEXT_MAX_BYTES
from canon.skills.store import READ_ONLY
from canon.web.deps import AdminWriteDep, ApiViewerDep, ConnDep, SettingsDep

__all__ = ["READ_ONLY", "router"]

MIB = 1024 * 1024
CHUNK = MIB


def require_skills_enabled(settings: SettingsDep) -> None:
    """总开关关着：整个 ``/api/skills`` 当它不存在。"""
    if not settings.skills_enabled:
        raise HTTPException(status_code=404, detail=store.NOT_FOUND_TEXT)


router = APIRouter(prefix="/api/skills", tags=["skills"], dependencies=[Depends(require_skills_enabled)])


# ── 错误与小零件 ────────────────────────────────────────────────────────


def _detail(reason: str, problems: list[str]) -> Any:
    """422 的 ``detail``：有逐条问题给 ``{"reason", "problems"}``，没有就只给 ``reason`` 字符串。"""
    return {"reason": reason, "problems": problems} if problems else reason


def raise_http(exc: store.SkillError) -> NoReturn:
    raise HTTPException(status_code=exc.status, detail=_detail(str(exc), exc.problems)) from exc


def _package_error(exc: package.PackageError) -> NoReturn:
    raise HTTPException(status_code=422, detail=_detail(exc.reason, exc.problems)) from exc


def _not_found() -> NoReturn:
    raise HTTPException(status_code=404, detail=store.NOT_FOUND_TEXT)


class _TextOnly:
    """SKILL.md 里的 ``[[wikilink]]`` 一律只出文字：技能区不解析知识库链接（也就不泄露文档存在性）。"""

    def resolve(self, target: str, section: str | None, form: str) -> LinkTarget:
        return LinkTarget("restricted", None, target)


def skill_md_html(text: str) -> str:
    # images=False：上传者写的 SKILL.md 里的图片只出 alt 文字，免得看页面的人被带去请求外链或同源的下载地址
    return render_markdown(text, _TextOnly(), images=False)


# ── 数据形状 ────────────────────────────────────────────────────────────


def _roles_for(viewer: Viewer, skill: store.Skill) -> list[str]:
    """可见角色只给 admin。"""
    return list(skill.roles) if viewer.is_admin else []


def draft_payload(conn: sqlite3.Connection, v: store.Version) -> dict:
    """``SkillDraft``。``roles`` 这里给技能当前的可见角色（调用方是 admin 才有意义，别人用 ``_draft_for``）。"""
    skill = store.get_skill(conn, v.skill)
    rows = store.versions(conn, v.skill)
    return {
        "id": v.id,
        "skill": v.skill,
        "status": "draft",
        "is_new_skill": all(r.status in (store.DRAFT, store.EXPIRED) for r in rows),
        "files": v.files,
        "stripped": v.stripped,
        "findings": v.findings,
        "findings_ack": v.findings_ack,
        "card": card_mod.normalize(v.card),
        "suggested_version": card_mod.suggest_version([r.version for r in rows if r.version]),
        "total_bytes": sum(int(f.get("size", 0)) for f in v.files),
        "expires_at": v.expires_at,
        "roles": list(skill.roles) if skill else [],
    }


def _draft_for(conn: sqlite3.Connection, viewer: Viewer, vid: int) -> store.Version:
    """上传者与 admin 才拿得到；别人、不是草稿的，一律当它不存在。"""
    v = store.get_version_by_id(conn, vid)
    if v is None or v.status != store.DRAFT:
        _not_found()
    if not (viewer.is_admin or (viewer.user_id is not None and viewer.user_id == v.uploaded_by)):
        _not_found()
    return v


def _draft_response(conn: sqlite3.Connection, viewer: Viewer, v: store.Version) -> dict:
    payload = draft_payload(conn, v)
    if not viewer.is_admin:
        payload["roles"] = []
    return payload


def _need_skill(conn: sqlite3.Connection, viewer: Viewer, name: str) -> store.Skill:
    skill = store.get_skill(conn, name)
    if skill is None or not store.can_see(conn, viewer, skill):
        _not_found()
    return skill


def _need_version(conn: sqlite3.Connection, viewer: Viewer, name: str, version: str) -> tuple[store.Skill, store.Version]:
    """看得见的版本：listed / yanked 跟着技能可见；其余状态只给负责人与 admin；草稿与作废的一律没有。"""
    skill = _need_skill(conn, viewer, name)
    v = store.get_version(conn, name, version)
    if v is None or v.status in (store.DRAFT, store.EXPIRED):
        _not_found()
    if v.status not in (store.LISTED, store.YANKED) and not store.can_manage(viewer, skill):
        _not_found()
    return skill, v


def _against(conn: sqlite3.Connection, v: store.Version) -> store.Version | None:
    """比它低的已上架版本里最大的。"""
    sem = card_mod.parse_semver(v.version)
    if sem is None:
        return None
    lower = [
        r
        for r in store.versions(conn, v.skill)
        if r.status == store.LISTED and r.version and (card_mod.parse_semver(r.version) or (0, 0, 0)) < sem
    ]
    return lower[-1] if lower else None


def _version_row(v: store.Version, *, manager: bool, installs: dict[str, int]) -> dict:
    row = {
        "id": v.id,
        "version": v.version,
        "status": v.status,
        "changes": card_mod.normalize(v.card)["changes"],
        "uploaded_by": v.uploaded_by,
        "uploaded_at": v.uploaded_at,
        "listed_at": v.listed_at,
        "review_note": v.review_note if manager else None,
        "yank_note": v.yank_note,
    }
    if manager:
        row["installs"] = installs.get(v.version or "", 0)
    return row


def skill_detail(conn: sqlite3.Connection, viewer: Viewer, skill: store.Skill) -> dict:
    """``SkillDetail``。"""
    manager = store.can_manage(viewer, skill)
    rows = [r for r in store.versions(conn, skill.name) if r.status not in (store.DRAFT, store.EXPIRED)]
    summary = store.summary(conn, viewer, skill)
    latest = store.latest_listed(conn, skill.name)
    shown = latest or (rows[-1] if manager and rows else None)
    visible = rows if manager else [r for r in rows if r.status == store.LISTED]
    installs = store.install_counts(conn, skill.name) if manager else {}
    return {
        "name": skill.name,
        "owner": skill.owner,
        "description": skill.description,
        "roles": _roles_for(viewer, skill),
        "status": skill.status,
        "latest": summary["latest"],
        "needs_canon": summary["needs_canon"],
        "shown_version": shown.version if shown else None,
        "card": card_mod.normalize(shown.card) if shown else None,
        "skill_md_html": skill_md_html(shown.skill_md) if shown else "",
        "files": shown.files if shown else [],
        "versions": [_version_row(r, manager=manager, installs=installs) for r in reversed(visible)],
        "install": store.install_state(conn, viewer, skill),
        "can_manage": manager,
    }


def version_detail(conn: sqlite3.Connection, viewer: Viewer, skill: store.Skill, v: store.Version) -> dict:
    """``SkillVersionDetail``。"""
    manager = store.can_manage(viewer, skill)
    against = _against(conn, v)
    return {
        "id": v.id,
        "skill": v.skill,
        "version": v.version,
        "status": v.status,
        "uploaded_by": v.uploaded_by,
        "uploaded_at": v.uploaded_at,
        "card": card_mod.normalize(v.card),
        "skill_md_html": skill_md_html(v.skill_md),
        "files": v.files,
        "stripped": v.stripped if manager else None,
        "findings": v.findings if manager else None,
        "package_sha256": v.package_sha256 or "",
        "package_size": v.package_size or 0,
        "reviewed_by": v.reviewed_by,
        "review_note": v.review_note if manager else None,
        "yank_note": v.yank_note,
        "against": against.version if against else None,
        "changed": package.changed_paths(against.files if against else [], v.files),
    }


def _my_versions(conn: sqlite3.Connection, username: str | None) -> list[dict]:
    """我上传的非 ``expired`` 版本，新的在前。"""
    if username is None:
        return []
    ids = [
        r[0]
        for r in conn.execute(
            "SELECT id FROM skill_version WHERE uploaded_by = ? AND status != ? ORDER BY id DESC",
            (username, store.EXPIRED),
        )
    ]
    out: list[dict] = []
    for vid in ids:
        v = store.get_version_by_id(conn, vid)
        if v is None:
            continue
        out.append(
            {
                "id": v.id,
                "skill": v.skill,
                "version": v.version,
                "status": v.status,
                "uploaded_at": v.uploaded_at,
                "expires_at": v.expires_at,
                "review_note": v.review_note,
                "yank_note": v.yank_note,
            }
        )
    return out


def _pending(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, skill, version, uploaded_by, uploaded_at, findings FROM skill_version "
        "WHERE status = ? ORDER BY uploaded_at, id",
        (store.PENDING,),
    ).fetchall()
    out: list[dict] = []
    for r in rows:
        try:
            findings = json.loads(r["findings"] or "[]")
        except ValueError:
            findings = []
        out.append(
            {
                "id": r["id"],
                "skill": r["skill"],
                "version": r["version"],
                "uploaded_by": r["uploaded_by"],
                "uploaded_at": r["uploaded_at"],
                "findings": len(findings) if isinstance(findings, list) else 0,
            }
        )
    return out


# ── 请求体 ──────────────────────────────────────────────────────────────


class DraftBody(BaseModel):
    version: str | None = None
    card: dict[str, Any] | None = None
    findings_ack: bool | None = None
    roles: list[str] | None = None


class SettingsBody(BaseModel):
    roles: list[str] | None = None
    owner: str | None = None
    status: str | None = None


class ReviewBody(BaseModel):
    decision: str
    note: str = ""


class YankBody(BaseModel):
    note: str = ""


class PromptItemBody(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    version: str | None = Field(default=None, max_length=64)


class InstallPromptBody(BaseModel):
    items: list[PromptItemBody] = Field(min_length=1, max_length=20)
    with_connect: bool = False


# ── 端点（静态段在前） ──────────────────────────────────────────────────


@router.get("")
def skills_list(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep) -> dict:
    skills = store.visible_skills(conn, viewer)
    return {
        "items": [store.summary(conn, viewer, s) for s in skills],
        "mine": _my_versions(conn, viewer.user_id),
        "pending": _pending(conn) if viewer.is_admin else [],
        "connected_hint": store.connected_hint(conn, viewer.user_id) if viewer.user_id else False,
        "counts": store.counts(conn, viewer, settings),
    }


FORM_OVERHEAD = 64 * 1024  # 表单自身（边界、字段头、paths）的余量
FORM_MAX_FIELDS = 16
FORM_MAX_PART = 4 * MIB  # 非文件字段（paths 的 JSON）单个上限


def _too_large(cap: int) -> HTTPException:
    return HTTPException(
        status_code=413, detail=f"上传的内容太大（上限 {cap // MIB} MiB，请去掉 .venv、node_modules 之类再传）"
    )


async def _slurp(upload: UploadFile, spent: list[int], cap: int) -> bytes:
    """边读边累计原始字节（``spent`` 是整个请求共用的计数）：一超限立刻 413，不先把整个文件读进内存。"""
    chunks: list[bytes] = []
    while True:
        chunk = await upload.read(CHUNK)
        if not chunk:
            return b"".join(chunks)
        spent[0] += len(chunk)
        if spent[0] > cap:
            raise _too_large(cap)
        chunks.append(chunk)


def _form_problem(message: str) -> HTTPException:
    """Starlette 解析表单时的拒绝（它自己回 400）→ 422 与中文说明。"""
    if "Too many files" in message:
        reason = f"文件太多（上限 {package.MAX_FILES} 个）"
    elif "Too many fields" in message:
        reason = "表单字段太多"
    elif "exceeded maximum size" in message:
        reason = f"表单里有一项太大（非文件字段上限 {FORM_MAX_PART // MIB} MiB）"
    else:
        reason = "上传的表单格式不对"
    return HTTPException(status_code=422, detail=_detail(reason, [reason]))


def _folder_paths(raw: object, count: int) -> list[str]:
    try:
        paths = json.loads(raw) if isinstance(raw, str) and raw else None
    except ValueError:
        paths = None
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        raise HTTPException(status_code=422, detail="paths 要是 JSON 数组，与 files 一一对应的相对路径")
    if len(paths) != count:
        raise HTTPException(status_code=422, detail=f"paths 有 {len(paths)} 项，files 有 {count} 个，要一一对应")
    return paths


def _uploads(values: list) -> list[UploadFile]:
    if not all(isinstance(v, UploadFile) for v in values):
        raise HTTPException(status_code=422, detail="file / files 要是文件，不是普通文本字段")
    return values


@router.post("/uploads", status_code=201)
async def upload_draft(request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep) -> dict:
    """上传（zip 或文件夹）。自己解析表单：文件数上限跟 ``package.MAX_FILES``，``Content-Length`` 超限不读直接 413。"""
    if not viewer.write_allowed:
        raise HTTPException(status_code=403, detail=READ_ONLY)
    max_bytes = settings.skills_max_mb * MIB
    cap = max_bytes * package.RAW_FACTOR
    try:
        declared = int(request.headers.get("content-length", ""))
    except ValueError:
        declared = 0
    if declared > cap + FORM_OVERHEAD:
        raise _too_large(cap)
    root = settings.skills_root
    await run_in_threadpool(store.sweep, conn, root)  # 过期草稿只在这里清（POST）；GET 不写库

    try:
        form = await request.form(
            max_files=package.MAX_FILES, max_fields=FORM_MAX_FIELDS, max_part_size=FORM_MAX_PART
        )
    except StarletteHTTPException as exc:  # Starlette 自己抛的（不是 FastAPI 那个子类）
        if exc.status_code != 400:
            raise
        raise _form_problem(str(exc.detail)) from exc
    try:
        one = form.getlist("file")
        many = _uploads(form.getlist("files"))
        if len(one) > 1 or (len(one) == 1) == bool(many):
            raise HTTPException(
                status_code=422, detail="要么传一个 zip（file），要么传文件夹（files + paths），两样都给或都不给不行"
            )
        spent = [0]
        try:
            if one:
                (zipped,) = _uploads(one)
                data = await _slurp(zipped, spent, cap)
                entries = await run_in_threadpool(package.read_zip, data, max_bytes=max_bytes)
            else:
                rel = _folder_paths(form.get("paths"), len(many))
                items = [(p, await _slurp(f, spent, cap)) for p, f in zip(rel, many, strict=True)]
                entries = await run_in_threadpool(package.read_files, items, max_bytes=max_bytes)
            pre = await run_in_threadpool(package.precheck, entries, max_bytes=max_bytes)
        except package.PackageError as exc:
            _package_error(exc)
        for_name = form.get("for")
        try:
            draft = await run_in_threadpool(
                store.create_draft,
                conn,
                viewer,
                pre,
                root=root,
                for_name=for_name if isinstance(for_name, str) and for_name else None,
            )
        except store.SkillError as exc:
            raise_http(exc)
        return _draft_response(conn, viewer, draft)
    finally:
        await form.close()


@router.get("/uploads/{vid}")
def get_draft(conn: ConnDep, viewer: ApiViewerDep, vid: int) -> dict:
    return _draft_response(conn, viewer, _draft_for(conn, viewer, vid))


@router.put("/uploads/{vid}")
def put_draft(conn: ConnDep, viewer: ApiViewerDep, vid: int, body: DraftBody) -> dict:
    try:
        v = store.update_draft(
            conn,
            viewer,
            vid,
            version=body.version,
            card=body.card,
            findings_ack=body.findings_ack,
            roles=body.roles,
        )
    except store.SkillError as exc:
        raise_http(exc)
    return _draft_response(conn, viewer, v)


@router.post("/uploads/{vid}/submit")
def submit_draft(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, vid: int) -> dict:
    try:
        v = store.submit(conn, viewer, vid, root=settings.skills_root, site=settings.public_url)
    except store.SkillError as exc:
        raise_http(exc)
    return {"id": v.id, "skill": v.skill, "version": v.version, "status": v.status}


@router.delete("/uploads/{vid}", status_code=204)
def discard_draft(conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, vid: int) -> None:
    try:
        store.discard(conn, viewer, vid, root=settings.skills_root)
    except store.SkillError as exc:
        raise_http(exc)


USAGE_CHANNEL = {"web": "网页", "mcp": "mcp"}


def serve_package(
    conn: sqlite3.Connection,
    viewer: Viewer,
    skill: store.Skill,
    version: store.Version,
    *,
    channel: str,
    ip: str,
    root: Path,
) -> FileResponse:
    """安装包下载（票下载与 Bearer 下载共用）。``channel`` 是 ``web`` / ``mcp``（票的 ``via``，Bearer 算 ``web``）。

    不能下载（看不见、待审又不是负责人、撤回的）与包文件不在，一律 404。安装记录、审计 ``skill_download`` 是顺手记的：
    库被占着写不进去就不记，文件照给；使用日志只改内存，照记。
    """
    if version.version is None or not store.can_download(conn, viewer, skill, version):
        _not_found()
    try:
        path = package.package_path(root, skill.name, version.version)
    except ValueError:
        _not_found()
    if not path.is_file():
        _not_found()
    user = viewer.user_id
    if user is not None:

        def book() -> None:
            store.record_install(conn, user, skill.name, version.version, via="download")
            audit.record(
                conn,
                actor=user,
                action="skill_download",
                detail={"skill": skill.name, "version": version.version, "via": channel},
            )

        store.best_effort(conn, book)  # 写不进去就不记，文件照给
        usage.record(
            user=user, ip=ip, channel=USAGE_CHANNEL.get(channel, "网页"), what="技能下载", status=usage.OK
        )
    return FileResponse(
        path,
        media_type="application/zip",
        filename=f"{skill.name}-{version.version}.zip",
        headers={"Cache-Control": "private, no-store"},
    )


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else ""


@router.post("/install-prompt")
def install_prompt(request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, body: InstallPromptBody) -> dict:
    """签一张下载票、拼安装提示词。票签在校验之后：要拒的请求不留下票。只给自己看得见、能下载的。"""
    user = viewer.user_id
    if user is None:
        raise HTTPException(status_code=401, detail="authentication required")
    site = site_url(settings.public_url, request.headers, request.url.scheme)
    store.sweep(conn, settings.skills_root)
    try:
        text, expires_at, items = prompt.issue_prompt(
            conn, viewer, [(i.name, i.version) for i in body.items], site=site, via="web", with_connect=body.with_connect
        )
    except store.SkillError as exc:
        raise_http(exc)
    return {
        "prompt": text,
        "expires_at": expires_at,
        "items": [{"name": i.name, "version": i.version, "sha256": i.sha256} for i in items],
    }


@router.get("/dl/{ticket}/{name}/{filename}")
def ticket_download(
    request: Request, conn: ConnDep, settings: SettingsDep, ticket: str, name: str, filename: str
) -> FileResponse:
    """凭票下载（不带登录态）。票无效一律 404；viewer 按票主人**当时**的角色重算。"""
    found = tickets.resolve(conn, ticket)
    if found is None or not filename.endswith(".zip"):
        _not_found()
    username, via = found
    viewer = viewer_from_db(conn, username)
    skill = store.get_skill(conn, name)
    version = store.get_version(conn, name, filename[: -len(".zip")])
    if viewer is None or skill is None or version is None:
        _not_found()
    return serve_package(conn, viewer, skill, version, channel=via, ip=_client_ip(request), root=settings.skills_root)


@router.get("/{name}")
def skill_get(conn: ConnDep, viewer: ApiViewerDep, name: str) -> dict:
    return skill_detail(conn, viewer, _need_skill(conn, viewer, name))


@router.put("/{name}")
def skill_put(conn: ConnDep, viewer: AdminWriteDep, name: str, body: SettingsBody) -> dict:
    try:
        skill = store.update_settings(conn, viewer, name, roles=body.roles, owner=body.owner, status=body.status)
    except store.SkillError as exc:
        raise_http(exc)
    return skill_detail(conn, viewer, skill)


@router.get("/{name}/{ref}")
def version_get(
    request: Request, conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, name: str, ref: str
) -> Any:
    if ref.endswith(".zip"):  # Bearer 下载：同样的可下载判定与记账
        # 只认 Authorization: Bearer。会话 cookie 来的一律当不存在：页面里嵌一个同源的 .zip 地址
        # （比如 SKILL.md 里的图片）不能让每个看页面的人被记一次安装；下载票地址 /dl/… 不走这里
        if not request.headers.get("authorization", "").lower().startswith("bearer "):
            _not_found()
        skill = _need_skill(conn, viewer, name)
        v = store.get_version(conn, name, ref[: -len(".zip")])
        if v is None:
            _not_found()
        return serve_package(conn, viewer, skill, v, channel="web", ip=_client_ip(request), root=settings.skills_root)
    skill, v = _need_version(conn, viewer, name, ref)
    return version_detail(conn, viewer, skill, v)


@router.get("/{name}/{version}/file")
def version_file(
    conn: ConnDep, viewer: ApiViewerDep, settings: SettingsDep, name: str, version: str, path: Annotated[str, Query()]
) -> dict:
    _, v = _need_version(conn, viewer, name, version)
    row = next((f for f in v.files if f.get("path") == path), None)
    if row is None:
        _not_found()
    out: dict[str, Any] = {
        "path": row["path"],
        "size": row["size"],
        "sha256": row["sha256"],
        "text": None,
        "binary": False,
        "too_large": False,
    }
    if row["size"] > TEXT_MAX_BYTES:  # 过大的不读出来
        out["too_large"] = True
        return out
    try:
        data = package.read_member(package.package_path(settings.skills_root, name, version), path)
    except (OSError, ValueError):  # 包文件不在了 / 坏了
        data = None
    if data is None:
        _not_found()
    try:
        if b"\x00" in data:
            raise UnicodeDecodeError("utf-8", b"", 0, 1, "NUL")
        out["text"] = data.decode("utf-8")
    except UnicodeDecodeError:
        out["binary"] = True
    return out


@router.get("/{name}/{version}/diff")
def version_diff(
    conn: ConnDep,
    viewer: ApiViewerDep,
    settings: SettingsDep,
    name: str,
    version: str,
    against: Annotated[str | None, Query()] = None,
) -> dict:
    _, v = _need_version(conn, viewer, name, version)
    if against:
        _, old = _need_version(conn, viewer, name, against)
    else:
        old = _against(conn, v)
    try:
        text = package.unified_diff(
            package.package_path(settings.skills_root, name, old.version) if old and old.version else None,
            package.package_path(settings.skills_root, name, version),
        )
    except (OSError, ValueError):  # 包文件不在了 / 坏了
        _not_found()
    return {"against": old.version if old else None, "diff": text}


@router.post("/{name}/{version}/review")
def version_review(conn: ConnDep, viewer: AdminWriteDep, name: str, version: str, body: ReviewBody) -> dict:
    try:
        v = store.review(conn, viewer, name, version, decision=body.decision, note=body.note)
    except store.SkillError as exc:
        raise_http(exc)
    skill = store.get_skill(conn, name)
    assert skill is not None
    return version_detail(conn, viewer, skill, v)


@router.post("/{name}/{version}/yank")
def version_yank(conn: ConnDep, viewer: AdminWriteDep, name: str, version: str, body: YankBody) -> dict:
    try:
        v = store.yank(conn, viewer, name, version, note=body.note)
    except store.SkillError as exc:
        raise_http(exc)
    skill = store.get_skill(conn, name)
    assert skill is not None
    return version_detail(conn, viewer, skill, v)
