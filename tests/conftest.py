"""共享测试夹具。"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

TESTS_DIR = Path(__file__).parent
REPO_ROOT = TESTS_DIR.parent
MINI_KB = TESTS_DIR / "fixtures" / "mini_kb"


@pytest.fixture
def mini_kb() -> Path:
    """9 篇的合成知识库，覆盖全部解析分支。"""
    return MINI_KB


from argon2 import PasswordHasher  # noqa: E402

from canon.core.db import connect, init_schema  # noqa: E402
from canon.identity import access  # noqa: E402
from canon.identity import auth as _auth  # noqa: E402

#: 口令哈希换成最便宜的参数：建号、登录每次省约 40 毫秒，几百条用例都要走。
#: 生产参数由 ``test_auth.py`` 对着 ``STOCK_HASHER`` 单独验
STOCK_HASHER = _auth._hasher
_auth._hasher = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1)

#: 测试用的团队：五种角色、按目录给不同的可见范围，配套 ``fixtures/mini_kb/canon.toml`` 声明的目录。
#: 产品自带的角色只有 admin / editor / reader 三种且都看得到全库，验不出硬墙——硬墙是这套测试的重点。
#: 产品自带的种子由 ``test_access.py`` 单独验
_ROOT, _ALL = access.normalize_prefix("."), access.ALL
_TECH = tuple(
    (d, True)
    for d in (_ROOT, "business_documentation", "program", "requirements", "investigation_reports", "llm")
)
TEAM_SCOPES = {
    "admin": ((_ALL, True),),
    "dev": _TECH,
    "qa": _TECH,
    "product": tuple((d, True) for d in (_ROOT, "business_documentation", "requirements", "program/pages")),
    "ops": tuple(
        (d, True)
        for d in (_ROOT, "business_documentation", "requirements", "program/pages", "program/configurations")
    ),
}
STOCK_ROLES, STOCK_SCOPES, STOCK_WRITE_SCOPES = access.ROLES, access.ROLE_SCOPES, access.ROLE_WRITE_SCOPES
access.ROLES, access.ROLE_SCOPES, access.ROLE_WRITE_SCOPES = tuple(TEAM_SCOPES), TEAM_SCOPES, {}


@pytest.fixture(autouse=True)
def _reset_login_lockout():
    """登录试错的账本在进程内存里——用例之间必须清零，不然一条用例输错的次数泄进下一条，
    同一个用户名在别的文件里再输错几次就被锁了。"""
    from canon.identity import auth

    auth._login_failures.clear()
    yield
    auth._login_failures.clear()


@pytest.fixture(autouse=True)
def _reset_lark_login_state():
    """Lark 登录的「发起」「待绑定」两张内存表（identity/lark_login.py）与自助改密的试错账本都在进程内存里：
    用例之间必须清零，不然上一条用例留下的口令、输错的次数会漏进下一条。"""
    from canon.identity import auth, lark_login

    def clear():
        lark_login.FLOWS.clear()
        lark_login.PENDINGS.clear()
        auth._password_failures.clear()

    clear()
    yield
    clear()


@pytest.fixture(autouse=True)
def _slow_pushes(monkeypatch):
    """机器人的中途推送默认关掉（间隔调到一小时）：测试里一问瞬间答完，中途推不推全看线程调度，
    而现有用例数的是「发了几条、改了几次」。要测中途推送的用例自己把间隔调成 0。"""
    from canon.larkbot import live

    monkeypatch.setattr(live, "STREAM_EVERY", 3600.0)
    monkeypatch.setattr(live, "SEGMENT_EVERY", 3600.0)


@pytest.fixture(autouse=True)
def _reset_usage_stats():
    """使用统计的计数缓冲也在进程内存里（core/usage_stats.py）：每条用例前清零，
    上一条用例留下的计数不能算进下一条的断言。"""
    from canon.core import gap_log, usage_stats

    usage_stats.reset()
    gap_log.reset()  # 知识缺口的缓冲与去重集合同理（core/gap_log.py）
    yield


@pytest.fixture(autouse=True)
def _reset_synonym_cache():
    """同义词表的词典缓存在进程内存里（query/synonyms.py），按表内容的哈希认版本：各用例的词表
    内容常常相同（哈希相同），不清的话一条用例会借到上一条读好的词典。每条用例前清掉。"""
    from canon.query import synonyms

    synonyms.reset_cache()
    yield


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "index.db")
    init_schema(c)
    yield c
    c.close()


@pytest.fixture
def indexed_mini(conn, mini_kb):
    """把 mini_kb 全量索引好的连接。"""
    from canon.indexing.indexer import Indexer

    stats = Indexer(conn).full_rebuild(mini_kb, commit_sha="deadbeef")
    return conn, stats


def _kb_copy(tmp_path: Path, mini_kb: Path) -> Path:
    """把 mini_kb 复制一份到 tmp_path，**绝不让应用直接指向仓库里那份原件**。

    血的教训：写回路径（``writeback/publish``）会在 kb_root 里跑 git add /
    git commit。``tests/fixtures/mini_kb`` 就在本仓库内，于是一条测出来的提案
    真的在 canon 自己的历史里落了个 commit，还顺手把夹具改了。副本在
    tmp_path 下、不是 git 仓库，最坏也只是 GitError，碰不到任何真东西。
    """
    kb = tmp_path / "kb"
    if not kb.exists():
        shutil.copytree(mini_kb, kb)
    return kb


@pytest.fixture
def app_client(tmp_path, mini_kb):
    """起一个打 mini_kb 的应用。默认 Viewer 是 admin。"""
    from fastapi.testclient import TestClient

    from canon.identity.access import SINGLE_USER_VIEWER
    from canon.core.config import Settings
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    kb = _kb_copy(tmp_path, mini_kb)
    db = tmp_path / "web.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(kb, commit_sha="deadbeef")
    c.close()

    settings = Settings(
        kb_root=kb, db_path=db, writeback_enabled=True
    )
    app = create_app(settings, viewer=SINGLE_USER_VIEWER)
    with TestClient(app) as client:
        client.app_settings = settings
        yield client


@pytest.fixture
def client_factory(tmp_path, mini_kb):
    """按角色造客户端，用来验硬墙。"""
    from fastapi.testclient import TestClient

    from canon.identity.access import viewer_for
    from canon.core.config import Settings
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    kb = _kb_copy(tmp_path, mini_kb)
    db = tmp_path / "web.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(kb, commit_sha="deadbeef")
    c.close()
    settings = Settings(
        kb_root=kb, db_path=db, writeback_enabled=True
    )

    def make(roles, user_id=None):
        app = create_app(settings, viewer=viewer_for(user_id, roles))
        return TestClient(app)

    return make


@pytest.fixture
def live_app(tmp_path, mini_kb):
    """带真实身份系统的应用（不注入 Viewer），返回 (make_client, settings, db)。"""
    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    # kb_root 指向 mini_kb 的**副本**，不是仓库里那份原件。
    #
    # 血的教训：写回路径（publish）会在 kb_root 里跑 git add / git commit。
    # tests/fixtures/mini_kb 就在本仓库内，于是一条测出来的提案真的在 canon
    # 自己的历史里落了个 commit。副本在 tmp_path 下、不是 git 仓库，
    # 最坏也只是 GitError，碰不到任何真东西。
    kb = _kb_copy(tmp_path, mini_kb)

    db = tmp_path / "live.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(kb, commit_sha="deadbeef")
    c.close()
    settings = Settings(
        kb_root=kb, db_path=db, writeback_enabled=True
    )

    opened = []

    def make():
        # 必须进上下文：挂载的 MCP 子应用要靠 lifespan 起 session manager。
        client = TestClient(create_app(settings), follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    make.settings = settings
    make.db = db
    try:
        yield make
    finally:
        for client in opened:
            client.__exit__(None, None, None)


@pytest.fixture
def make_account(live_app):
    """在 live_app 的库里建号。"""
    from canon.identity.users import create_user

    def add(username, roles, password="pw-123456"):
        c = connect(live_app.db)
        init_schema(c)
        create_user(c, username, password, roles=roles, created_by="test")
        c.close()
        return username, password

    return add


@pytest.fixture
def login(live_app):
    """建好号后拿一个已登录的 client。会话走 ``POST /api/session``。"""

    def do(username, password="pw-123456"):
        client = live_app()
        r = client.post("/api/session", json={"username": username, "password": password})
        assert r.status_code == 200, r.text[:400]
        return client

    return do


@pytest.fixture
def lark_site(tmp_path, mini_kb):
    """带真身份系统、Lark 登录接口可测的应用。

    ``make(**overrides)`` 起一个新客户端（自己的 cookie 罐；``overrides`` 覆盖 ``Settings`` 的字段，默认带
    ``public_url="https://canon.example"`` 与 ``secret_key=RAW_KEY``），``follow_redirects=False``：回调的 302 要原样看。
    ``make.fake`` 是一个 ``FakeLark``，每个新客户端都把它挂到 ``app.state.lark_login_request``——
    换用户就改 ``make.fake.user_reply``，换错误就改 ``token_reply`` / ``raise_on``。
    ``make.account(...)`` 建号；``make.configure(**values)`` 直接存一组「Lark 登录」设置（缺的字段取默认：开、
    ``platform="lark"``、``app_id=APP_ID``、不开自助开通、Secret 是 ``SECRET``；``app_secret=`` 可换 Secret）。
    """
    from fastapi.testclient import TestClient
    from larklogin_helpers import APP_ID, SECRET, FakeLark
    from settings_helpers import RAW_KEY

    from canon.core import appconfig
    from canon.core.config import Settings
    from canon.identity.users import create_user
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    kb = _kb_copy(tmp_path, mini_kb)
    db = tmp_path / "lark.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(kb, commit_sha="deadbeef")
    c.close()
    base = Settings(kb_root=kb, db_path=db, secret_key=RAW_KEY)
    opened = []

    def make(**overrides):
        settings = Settings(
            **{
                "kb_root": kb,
                "db_path": db,
                "writeback_enabled": True,
                "public_url": "https://canon.example",
                "secret_key": RAW_KEY,
                **overrides,
            }
        )
        app = create_app(settings)
        app.state.lark_login_request = make.fake
        client = TestClient(app, follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    def account(username, roles, password="pw-123456"):
        c = connect(db)
        init_schema(c)
        create_user(c, username, password, roles=roles, created_by="test")
        c.close()
        return username, password

    def configure(**values):
        secret = values.pop("app_secret", SECRET)
        data = {
            "enabled": True,
            "platform": "lark",
            "app_id": APP_ID,
            "tenant_key": "",
            "self_provision": False,
            "provision_roles": [],
            "read_email": False,
            **values,
        }
        c = connect(db)
        init_schema(c)
        appconfig.save(c, base, appconfig.plan_save(c, base, "lark_login", data, {"app_secret": secret}), actor="test")
        c.close()

    make.fake = FakeLark()
    make.db = db
    make.account = account
    make.configure = configure
    try:
        yield make
    finally:
        for client in opened:
            client.__exit__(None, None, None)


# ── 写回：真 git 工作副本 + 同机 bare 远端 ─────────────────
#
# 线上拓扑是 /srv/canon（工作副本，app 在上面 commit）+ /srv/canon.git（bare），这里照搬。
# 每个仓库都关掉 autocrlf 与签名：本机系统级 gitconfig 是 autocrlf=true，不关的话
# checkout / 恢复会改换行，字节比对就飘了。


def git(repo, *args) -> str:
    """在 repo 里跑 git；失败直接让测试红，并把 stderr 带出来。"""
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if proc.returncode != 0:
        raise AssertionError(f"git {' '.join(args)} 失败：{proc.stderr}")
    return proc.stdout


def _quiet_config(repo) -> None:
    for key, value in (
        ("user.email", "t@example.com"),
        ("user.name", "t"),
        ("core.autocrlf", "false"),
        ("commit.gpgsign", "false"),
    ):
        git(repo, "config", key, value)


def commit_file(
    repo, rel: str, text: str, message: str = "改一笔", *, push: bool = False, as_bot: bool = False
) -> str:
    """在 repo 里写一篇、提交（可选推送），返回新 commit——用来扮演维护者或本机的桥。

    ``as_bot=True``：提交者是 Canon Bot，扮演「站内落库做的、推送失败留下的」提交（写前同步只肯 rebase 这种）。
    """
    from canon.indexing.gitsync import bot_args

    target = Path(repo) / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(text.encode("utf-8"))
    git(repo, "add", "--", rel)
    git(repo, *(bot_args() if as_bot else ()), "commit", "-qm", message)
    if push:
        git(repo, "push", "-q", "origin", "HEAD")
    return git(repo, "rev-parse", "HEAD").strip()


@pytest.fixture(scope="session")
def _git_kb_template(tmp_path_factory):
    """建好的一套 git_kb，每个测试进程只建一次：从零建要起 10 次 git（Windows 上半秒多），
    近九百条用例都要一份，各自复制（约 30 毫秒）就够了。"""
    root = tmp_path_factory.mktemp("git-kb-template")
    origin = root / "origin.git"
    git(root, "init", "--bare", "-q", "-b", "main", str(origin))
    repo = root / "kb"
    shutil.copytree(MINI_KB, repo)
    git(repo, "init", "-q", "-b", "main")
    _quiet_config(repo)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "init")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    # 复制之后要改的只有远端地址：先写成占位符，用的时候替换，不必再起一次 git
    config = repo / ".git" / "config"
    text = config.read_text(encoding="utf-8")
    url = next(line for line in text.splitlines() if line.strip().startswith("url = "))
    config.write_text(text.replace(url, "\turl = {origin}"), encoding="utf-8", newline="\n")
    return repo, origin


@pytest.fixture
def git_kb(tmp_path, _git_kb_template):
    """mini_kb 的 git 工作副本（tmp_path/kb）+ bare 远端（tmp_path/origin.git），main 已推上去。"""
    made_repo, made_origin = _git_kb_template
    repo, origin = tmp_path / "kb", tmp_path / "origin.git"
    shutil.copytree(made_origin, origin)
    shutil.copytree(made_repo, repo)
    config = repo / ".git" / "config"
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace("{origin}", origin.as_posix()), encoding="utf-8", newline="\n")
    return repo, origin


@pytest.fixture
def clone_of(tmp_path, git_kb):
    """再克隆一份 bare 远端：扮演维护者副本或本机的桥，往远端推提交。"""
    _, origin = git_kb

    def make(name: str = "other") -> Path:
        path = tmp_path / name
        git(tmp_path, "clone", "-q", "-c", "core.autocrlf=false", str(origin), str(path))
        _quiet_config(path)
        return path

    return make


@pytest.fixture
def wb(tmp_path, git_kb, conn):
    """写回可用的一整套：工作副本 + bare 远端 + 建好的索引 + 打开写回的 Settings。"""
    from canon.core.config import Settings
    from canon.indexing.gitsync import head_sha
    from canon.indexing.indexer import Indexer

    repo, origin = git_kb
    Indexer(conn).full_rebuild(repo, commit_sha=head_sha(repo))
    settings = Settings(kb_root=repo, db_path=tmp_path / "index.db", writeback_enabled=True)
    return SimpleNamespace(conn=conn, repo=repo, origin=origin, settings=settings)


def parse_trailers(message: str) -> dict[str, list[str]]:
    """用 git 自己的 ``interpret-trailers --parse`` 解析署名行——验收口径。"""
    proc = subprocess.run(
        ["git", "interpret-trailers", "--parse"],
        input=message,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    out: dict[str, list[str]] = {}
    for line in proc.stdout.splitlines():
        key, _, value = line.partition(":")
        out.setdefault(key.strip(), []).append(value.strip())
    return out


@pytest.fixture
def wb_live(tmp_path, git_kb):
    """带真身份系统、真 git 工作副本与 bare 远端、写回打开的应用。

    ``make(**overrides)`` 起一个客户端（overrides 覆盖 Settings 的字段，比如
    ``writeback_enabled=False`` / ``public_url=…``）；``make.account(...)`` 建号、给角色写规则、
    签一枚 token 并返回明文。
    """
    from fastapi.testclient import TestClient

    from canon.core.config import Settings
    from canon.identity.access import set_role_write_scopes
    from canon.identity.auth import issue_api_token
    from canon.identity.users import create_user
    from canon.indexing.gitsync import head_sha
    from canon.indexing.indexer import Indexer
    from canon.web.app import create_app

    repo, origin = git_kb
    db = tmp_path / "wb.db"
    c = connect(db)
    init_schema(c)
    Indexer(c).full_rebuild(repo, commit_sha=head_sha(repo))
    c.close()
    opened = []

    def make(**overrides):
        settings = Settings(**{"kb_root": repo, "db_path": db, "writeback_enabled": True, **overrides})
        client = TestClient(create_app(settings), follow_redirects=False)
        client.__enter__()
        opened.append(client)
        return client

    def account(username, roles, *, display_name="", write_rules=None, can_write=False, token_name=None):
        c = connect(db)
        init_schema(c)
        create_user(c, username, "pw-123456", roles=roles, display_name=display_name, created_by="test")
        for role, rules in (write_rules or {}).items():
            set_role_write_scopes(c, role, rules)
        token = issue_api_token(c, username, token_name or f"{username}-laptop", can_write=can_write)
        c.close()
        return token

    make.account = account
    make.db = db
    make.repo = repo
    make.origin = origin
    try:
        yield make
    finally:
        for client in opened:
            client.__exit__(None, None, None)


def mcp_call(client, token, name, args=None, *, user_agent=None, headers=None) -> dict:
    """直接打一次 MCP 的 tools/call（stateless + JSON 响应，不需要先 initialize）。"""
    h = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}",
        **(headers or {}),
    }
    if user_agent:
        h["User-Agent"] = user_agent
    r = client.post(
        "/mcp/",
        headers=h,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": args or {}},
        },
    )
    assert r.status_code == 200, r.text[:300]
    out = json.loads(r.json()["result"]["content"][0]["text"])
    # 不变式：整个测试套里，凡是 MCP 上回出来的拒绝，都必须带词表里的 code。
    # 新加的拒绝路径漏了 code，在这里就会红，不用等 skill 在线上撞到。
    if isinstance(out, dict) and (out.get("ok") is False or out.get("accepted") is False):
        from canon.writeback import refusals

        assert out.get("code") in refusals.CODES, f"{name} 的拒绝没带合法 code：{out}"
    return out


# ── 预处理 / worker 的假模型 ────────────────────────
class ScriptedProvider:
    """按剧本一轮一轮地回：第 N 次 stream 吐第 N 幕，剧本用完就回 end_turn。

    ``explode`` 给了就每次都抛 ProviderError（模型那边坏了）。``seen`` 记下每次看到的系统提示词、
    消息与工具名，测试拿它断言「模型看到了什么」。
    """

    def __init__(self, *turns, explode=None):
        self.turns = list(turns)
        self.explode = explode
        self.calls = 0
        self.seen: list[dict] = []

    def stream(self, *, system, messages, tools, timeout=None):
        from canon.agent.llm.base import ProviderError, Stop

        self.seen.append(
            {"system": system, "messages": list(messages), "tools": [t.name for t in tools]}
        )
        n = self.calls
        self.calls += 1
        if self.explode is not None:
            raise ProviderError(self.explode)
        script = self.turns[n] if n < len(self.turns) else [Stop("end_turn")]
        yield from script


def tool_turn(name, args, *, id="t1"):
    """一幕：调一个工具（带用量）。"""
    from canon.agent.llm.base import Stop, ToolCallArgsDelta, ToolCallStart, UsageDelta

    return [
        ToolCallStart(id=id, name=name),
        ToolCallArgsDelta(id=id, fragment=json.dumps(args, ensure_ascii=False)),
        UsageDelta(prompt_tokens=100, completion_tokens=20),
        Stop("tool_use"),
    ]


def text_turn(text):
    """一幕：只说话、不调工具。"""
    from canon.agent.llm.base import Stop, TextDelta

    return [TextDelta(text), Stop("end_turn")]


# ── git HTTP：真 uvicorn + 真 git 客户端 ──────────────


@pytest.fixture
def serve():
    """把一个 ASGI 应用真起在 127.0.0.1 的随机端口上（uvicorn，在线程里跑），返回 base url。

    git 客户端要打真 HTTP，TestClient 不行。夹具退出时停掉全部起过的服务。
    """
    import uvicorn

    servers = []

    def start(app) -> str:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="on"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        deadline = time.monotonic() + 20
        while not server.started:
            if time.monotonic() > deadline or not thread.is_alive():
                raise AssertionError("uvicorn 没起来")
            time.sleep(0.05)
        servers.append((server, thread))
        return f"http://127.0.0.1:{port}"

    yield start
    for server, thread in servers:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def git_client(tmp_path):
    """跑真 git 客户端：全局 / 系统配置隔离、凭据助手清空、不弹提示。

    本机系统级 gitconfig 配了 Git Credential Manager：不隔离的话一个 401 就会弹窗把测试卡住。
    """
    cfg = tmp_path / "client.gitconfig"
    cfg.write_text(
        "[core]\n\tautocrlf = false\n[user]\n\tname = t\n\temail = t@example.com\n"
        "[commit]\n\tgpgsign = false\n[init]\n\tdefaultBranch = main\n[credential]\n\thelper =\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("GIT_", "GCM_"))}
    env.update(GIT_CONFIG_GLOBAL=str(cfg), GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")

    def run(cwd, *args, extra_env=None):
        return subprocess.run(
            ["git", *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**env, **(extra_env or {})},
            timeout=180,
        )

    return run


@pytest.fixture
def http_kb(tmp_path, git_kb):
    """git_kb 的 bare 远端当 ``CANON_BARE_REPO``，库里建好 boss（admin）与 lisi（dev），各签 token。

    ``make(**overrides)`` 造 Settings；``tokens`` 里有 boss_rw（可写）、boss_ro（只读）、lisi_rw（可写）。
    """
    from canon.core.config import Settings
    from canon.identity.auth import issue_api_token
    from canon.identity.users import create_user

    repo, origin = git_kb
    db = tmp_path / "http.db"
    c = connect(db)
    init_schema(c)
    create_user(c, "boss", "pw-123456", roles=["admin"], created_by="test")
    create_user(c, "lisi", "pw-123456", roles=["dev"], created_by="test")
    tokens = {
        "boss_rw": issue_api_token(c, "boss", "sync", can_write=True),
        "boss_ro": issue_api_token(c, "boss", "mcp"),
        "lisi_rw": issue_api_token(c, "lisi", "lisi", can_write=True, limit=None),
    }
    c.close()

    def make(**overrides):
        return Settings(**{"kb_root": repo, "db_path": db, "bare_repo": origin, **overrides})

    return SimpleNamespace(make=make, repo=repo, origin=origin, db=db, tokens=tokens)
