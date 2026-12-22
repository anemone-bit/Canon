"""运行期配置：知识库位置、索引库位置，以及站内 agent 的模型接入。"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from canon.core.secretbox import ENV_KEY


# 默认值必须放在类**外面**。`slots=True` 会把类属性换成 slot 描述符，
# `cls.allowed_hosts` 拿到的是 member_descriptor 而不是这个元组——
# 之前 from_env 里就是这么写的，结果 MCP 的 Host 校验拿到一个不可迭代的
# 对象、整个 /mcp 挂载静默失败。测试没抓到是因为测试都直接构造 Settings(...)，
# 走的是 __init__ 的默认值，只有「环境变量没设」这条路会踩中。
DEFAULT_ALLOWED_HOSTS: tuple[str, ...] = ("localhost", "127.0.0.1", "testserver")

ENV_FILE = ".env"


def find_env_file(start: Path | None = None) -> Path | None:
    """从当前目录往上找 `.env`，**到仓库根为止**。

    为什么不一直找到磁盘根：那样会捡到上层目录里某个无关项目的 `.env`，
    而且「到底读了哪个文件」变得说不清。到 `.git` / `pyproject.toml` 那一层
    就停——那是这个项目的边界。

    `CANON_ENV_FILE` 可以直接指定一个文件，指定了就不找。
    """
    override = os.environ.get("CANON_ENV_FILE")
    if override:
        path = Path(override)
        return path if path.is_file() else None
    here = (start or Path.cwd()).resolve()
    for directory in (here, *here.parents):
        candidate = directory / ENV_FILE
        if candidate.is_file():
            return candidate
        if (directory / ".git").exists() or (directory / "pyproject.toml").is_file():
            break
    return None


def parse_env_file(text: str) -> dict[str, str]:
    """够用就好的 `.env` 解析。

    支持 `KEY=VALUE`、`export KEY=VALUE`、`#` 整行注释、值两端的成对引号。
    **刻意不做的两件事**：不做 `${VAR}` 展开，也不剥行尾的 `# 注释`——
    密钥和 Windows 路径里都可能有 `#`，为了一个注释语法去猜值的边界不划算。
    要在值里放井号，直接写，或者用引号裹起来。
    """
    out: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[7:].strip()
        if not key:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        out[key] = value
    return out


def load_env_file(path: Path | None = None) -> dict[str, str]:
    path = path or find_env_file()
    if path is None:
        return {}
    try:
        return parse_env_file(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        # 读不了、或者根本不是 UTF-8（存成 GBK、或者干脆是个二进制文件）——
        # 都当没有。配置文件坏了不该让整个服务起不来。
        #
        # UnicodeDecodeError 是 ValueError 不是 OSError，得单列——第一版
        # 只写了 OSError，测试直接拿它当场抓住了。
        return {}


def environ() -> Mapping[str, str]:
    """真实环境 + `.env`，**真实环境优先**。

    这个顺序是标准语义，也是唯一合理的那个：`.env` 是长期配置，
    命令行前面临时设的变量是当下的意图，临时的该赢。
    """
    return {**load_env_file(), **os.environ}

# 工具面的上下文预算。按 UTF-8 **字节**算，不是字符——中文一字
# 三字节，按字符算会算错三倍。
#
# 24 KB：绝大多数文档整篇给得出去，只有特别长的改走「先给目录」那条路。各家 MCP 客户端对
# 单次返回的上限不一样，取小一点更稳。
DEFAULT_MAX_BODY_BYTES = 24 * 1024
DEFAULT_OUTLINE_BUDGET = 16 * 1024

#: 站内 agent 默认走 OpenAI 兼容接口：DeepSeek、Qwen、vLLM、各种网关都认它
DEFAULT_LLM_PROVIDER = "openai"

#: 写回总开关关着时，所有写入口给出的同一句话。
WRITEBACK_OFF = "写回未开启（管理员设 CANON_WRITEBACK_ENABLED=1 后才能用）。"

DEFAULT_GIT_EMAIL_DOMAIN = "canon.local"
#: 没配 ``CANON_KB_ROOT`` 时知识库放在这里（相对当前目录）；第一次启动自动建起步内容，见 ``canon/starter``
DEFAULT_KB_ROOT = "var/kb"
DEFAULT_ADMIN_USER = "admin"
#: canon 建的知识库，``.git`` 里有这个文件
MANAGED_MARK = "canon-managed"
DEFAULT_SYNC_INTERVAL = 300
DEFAULT_CLAIM_DAYS = 7
#: 每日摘要的时刻（北京时间，``HH:MM``）；空串 = 关
DEFAULT_DIGEST_AT = "09:30"
_HHMM = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
_TRUTHY = ("1", "true", "yes", "on")
#: 技能区：单个技能解压后的上限（MB）
DEFAULT_SKILLS_MAX_MB = 20
_FALSY = ("0", "false", "no", "off")


def _default_on(raw: str | None) -> bool:
    """默认开的开关：没设 / 空 → 开；小写后是 0 / false / no / off → 关；其余都当开。"""
    return (raw or "").strip().lower() not in _FALSY


def _writeback_default(kb_root: Path, starter: bool) -> bool:
    """没设写回开关时：canon 自己建的（或马上要建的）库默认开；接一个已有的库默认关——
    不声不响就往别人的仓库里提交、推送，太意外了。"""
    if (kb_root / ".git" / MANAGED_MARK).is_file():
        return True
    return starter and not (kb_root.is_dir() and any(kb_root.iterdir()))


def _int_env(raw: str | None, default: int, *, minimum: int) -> int:
    """整数配置：没给、不是整数、小于下限，一律回默认值——配错一个数不该让服务起不来。"""
    text = (raw or "").strip()
    if not text:
        return default
    try:
        value = int(text)
    except ValueError:
        return default
    return value if value >= minimum else default


def _digest_at(raw: str | None) -> str:
    """每日摘要时刻：没设 → 默认；设成空串（或只有空白）→ ``""``（关）；不是两位 ``HH:MM`` → 默认。"""
    if raw is None:
        return DEFAULT_DIGEST_AT
    text = raw.strip()
    if not text:
        return ""
    return text if _HHMM.fullmatch(text) else DEFAULT_DIGEST_AT


def _https_url(raw: str | None) -> str:
    """webhook 地址：必须以 ``https://`` 开头，否则当没配（明文 http 会把地址里的口令送出去）。"""
    text = (raw or "").strip()
    return text if text.startswith("https://") else ""


@dataclass(frozen=True, slots=True, repr=False)
class LarkSettings:
    """Lark 通知的接入：一个群机器人（通知机器人）。

    **地址与密钥只在服务端**：webhook 地址本身就是口令（谁拿到谁能往群里发消息），所以
    ``__repr__`` 与 ``redacted()`` 都只说「配没配」。任何 /api/* 返回、日志、审计里都不放别的。
    """

    #: 通知机器人的完整地址
    webhook: str = ""
    webhook_secret: str = ""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "LarkSettings | None":
        """webhook 是 https 地址才算配上，否则 → ``None``；没配上就连签名密钥一并清空，不留半截。"""
        webhook = _https_url(env.get("CANON_LARK_WEBHOOK"))
        if not webhook:
            return None
        return cls(webhook=webhook, webhook_secret=(env.get("CANON_LARK_WEBHOOK_SECRET") or "").strip())

    @property
    def has_group(self) -> bool:
        return bool(self.webhook)

    def redacted(self) -> dict[str, bool]:
        """给日志与 /api 用的样子：只有一个布尔，没有别的键。"""
        return {"group": self.has_group}

    def __repr__(self) -> str:
        return f"LarkSettings({self.redacted()})"


@dataclass(frozen=True, slots=True, repr=False)
class LlmSettings:
    """站内 agent 的模型接入。**密钥只在服务端**，任何 /api/* 返回里都没有它。"""

    provider: str
    base_url: str | None
    api_key: str
    model: str
    #: 单次问答的工具调用上限（默认放开自主步数，这个只是兜底）
    max_steps: int = 25
    #: 模型上下文窗口。**0 = 关**——不知道窗口时瞎猜比不压更危险，
    #: 关着时行为与没有这个功能时逐字节一致。
    context_tokens: int = 0
    #: 压缩后保底保留的近期对话预算。
    keep_recent_tokens: int = 16_000

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> "LlmSettings | None":
        """四个变量。**缺 key 就返回 None**——页面照常在，只是发不出去。

        不抛异常：一个没配模型的部署仍然是个完整可用的阅读端，不该因为
        agent 没配就起不来。
        """
        api_key = (env.get("CANON_LLM_API_KEY") or "").strip()
        if not api_key:
            return None
        model = (env.get("CANON_LLM_MODEL") or "").strip()
        if not model:
            return None
        base_url = (env.get("CANON_LLM_BASE_URL") or "").strip() or None
        provider = (env.get("CANON_LLM_PROVIDER") or DEFAULT_LLM_PROVIDER).strip().lower()
        steps = (env.get("CANON_LLM_MAX_STEPS") or "").strip()
        context = (env.get("CANON_LLM_CONTEXT_TOKENS") or "").strip()
        keep = (env.get("CANON_LLM_KEEP_RECENT_TOKENS") or "").strip()
        return cls(
            provider=provider,
            base_url=base_url,
            api_key=api_key,
            model=model,
            max_steps=int(steps) if steps.isdigit() and int(steps) > 0 else 25,
            context_tokens=int(context) if context.isdigit() and int(context) > 0 else 0,
            keep_recent_tokens=(
                int(keep) if keep.isdigit() and int(keep) > 0 else 16_000
            ),
        )

    def redacted(self) -> dict[str, object]:
        """给日志与 /api 用的样子。**没有 api_key 这个键**，不是置空，是没有。"""
        return {
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "max_steps": self.max_steps,
        }

    def __repr__(self) -> str:
        # dataclass 自带的 repr 会带出 api_key，Settings 的 repr 又会带出整个 LlmSettings
        return f"LlmSettings({self.redacted()})"


@dataclass(frozen=True, slots=True)
class Settings:
    """两个路径 + 两个预算，就是本应用的全部外部状态。"""

    kb_root: Path
    db_path: Path
    #: 站内 agent 的模型接入。None = 没配，/ask 照常在但发不出去
    llm: LlmSettings | None = None
    # MCP 的 DNS rebinding 防护要校验 Host 头。通常挂在反代后面，
    # 主机名不是 localhost，所以必须能配。逗号分隔，`*` 表示不校验。
    allowed_hosts: tuple[str, ...] = DEFAULT_ALLOWED_HOSTS
    # get_doc 单次返回正文的上限；超了就只给大纲。
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    # 大纲下钻到子树不超过这个数为止。
    outline_budget: int = DEFAULT_OUTLINE_BUDGET
    #: 写回总开关：贡献、直改、提案、审核台一起开关，阅读端不受影响。没设时看库是谁建的（见
    #: ``_writeback_default``）。关掉时：/api/proposals* 与 /api/zones 一律 404，MCP 的写工具返回
    #: ``WRITEBACK_OFF``，前端按 session 里的 ``writeback.enabled`` 隐藏入口。
    writeback_enabled: bool = False
    #: 贡献预处理开关（LLM 分诊 + 起草）。**默认关**：模型配置站内问答也在用，配了模型
    #: 不等于要预处理。开着且配了模型才跑，判断一律走 ``triage_on``
    triage_enabled: bool = False
    #: commit 作者邮箱的域名：``<username>@<这里>``
    git_email_domain: str = DEFAULT_GIT_EMAIL_DOMAIN
    #: 定时同步间隔（秒），0 关闭（worker 用）
    sync_interval: int = DEFAULT_SYNC_INTERVAL
    #: 待修复认领自动释放的天数（worker 用）
    claim_days: int = DEFAULT_CLAIM_DAYS
    #: 维护者工作副本。None = ``<KB_ROOT>-edit``，见 ``maint_dir``
    maint_root: Path | None = None
    #: 对外地址，拼文档链接用；空时按 X-Forwarded-* 再按请求本身（core/site.py）
    public_url: str = ""
    #: 知识库 bare 仓库：``/git/canon.git`` 入口与 ``canon bootstrap`` 用。
    #: None = 不开 git 同步入口（/git/* 一律 404，whoami 里没有 git_sync）——本机开发就是这样
    bare_repo: Path | None = None
    #: index.db 每日备份的目录。None = 不备份
    backup_dir: Path | None = None
    #: Lark 通知的接入。None = 没配通知机器人，通知整个不工作；是否生效见 ``notify.enabled``
    lark: LarkSettings | None = None
    #: 每日摘要的时刻（北京时间 ``HH:MM``）；空串 = 关
    notify_digest_at: str = DEFAULT_DIGEST_AT
    #: 技能区总开关；默认开
    skills_enabled: bool = True
    #: 安装包与草稿的目录。None = ``index.db`` 所在目录下的 ``skills/``，见 ``skills_root``
    skills_dir: Path | None = None
    #: 单个技能解压后的上限（MB）
    skills_max_mb: int = DEFAULT_SKILLS_MAX_MB
    #: 知识库是空的时候，要不要自动放一份起步内容（``CANON_STARTER``，默认开）。
    #: 打算把已有的库整个推上来的，设成 ``0``——不然两边历史对不上，首次推送会被拒
    starter: bool = True
    #: 首次启动自动建的管理员（库里一个账号都没有时才建）。没给密码就随机生成、只打印一次
    admin_user: str = DEFAULT_ADMIN_USER
    admin_password: str = field(default="", repr=False)
    #: 「一键接入」时顺带安装的技能名（技能区里已上架的）；空 = 不带
    companion_skill: str = ""
    #: 主密钥（``CANON_SECRET_KEY``，32 字节随机数的 urlsafe-base64）：系统设置里密钥字段的加密用。
    #: 原样存字符串，格式对不对由 ``core/secretbox.parse_key`` 判；**不进 repr**
    secret_key: str = field(default="", repr=False)
    # 机器人问答的三项（开关、流式卡片、步数上限）：环境变量只是初始值，后台「系统设置 → 机器人问答」存过之后
    # 后台说了算（见 core/appconfig.py 的 ``bots`` 组），改了不用重启。
    #: Lark / 飞书机器人问答的总开关（``CANON_LARK_BOTS_ENABLED``）：**默认关**。
    #: 生效还要主密钥合法、配了模型，见 ``larkbot.state``
    lark_bots_enabled: bool = False
    #: 机器人回答用不用流式卡片（``CANON_LARK_BOT_STREAM``）：**默认开**；``0`` / ``false`` / ``no`` / ``off`` 关，
    #: 关了所有机器人都只分段刷新（流式卡片在线上出问题时不用发版就能关）
    lark_bot_stream: bool = True
    #: 机器人一问最多查几步（``CANON_LARK_BOT_MAX_STEPS``）：**默认 16**，纯数字且大于 0 才认；与网页问答的
    #: ``llm.max_steps`` 各管各的
    lark_bot_max_steps: int = 16

    def __post_init__(self) -> None:
        # 大纲的作用是「照着它取就一定取得回来」。预算比正文上限还大的话，
        # 连能下钻的那些小节都会被截断，大纲就不再是可信的取数指引了。
        if self.outline_budget > self.max_body_bytes:
            raise ValueError(
                f"outline_budget（{self.outline_budget}）不能大于 "
                f"max_body_bytes（{self.max_body_bytes}）"
            )

    @property
    def maint_dir(self) -> Path:
        """维护者工作副本的位置：没配就是知识库同级加 ``-edit``。"""
        if self.maint_root is not None:
            return Path(self.maint_root)
        root = Path(self.kb_root).resolve()
        return root.parent / f"{root.name}-edit"

    @property
    def skills_root(self) -> Path:
        """技能区的磁盘根（安装包、草稿）：没配就是 ``index.db`` 同级的 ``skills/``。"""
        if self.skills_dir is not None:
            return Path(self.skills_dir)
        return Path(self.db_path).parent / "skills"

    @property
    def key_path(self) -> Path:
        """没配 ``CANON_SECRET_KEY`` 时，首次启动自动生成的主密钥放在这里：``index.db`` 同级的 ``secret.key``。"""
        return Path(self.db_path).parent / "secret.key"

    @property
    def lock_path(self) -> Path:
        """跨进程写锁文件：和索引库放在一起，**不进知识库工作副本**。"""
        return Path(self.db_path).parent / "kb-write.lock"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        # 不传 env = 「照真实环境来」，那就包括 `.env`。
        # 显式传了一个 mapping 的（测试、CLI 覆盖参数）**就以它为全部真相**，
        # 不再偷偷叠一个文件进去——否则测试会随工作目录里有没有 .env 而变。
        env = environ() if env is None else env
        kb_root = (env.get("CANON_KB_ROOT") or "").strip()
        db_path = env.get("CANON_DB_PATH")
        hosts = env.get("CANON_ALLOWED_HOSTS")
        max_body = env.get("CANON_MAX_BODY_BYTES")
        outline = env.get("CANON_OUTLINE_BUDGET")
        writeback = (env.get("CANON_WRITEBACK_ENABLED") or "").strip()
        starter = _default_on(env.get("CANON_STARTER"))
        root = Path(kb_root) if kb_root else Path(DEFAULT_KB_ROOT).resolve()
        maint = (env.get("CANON_MAINT_ROOT") or "").strip()
        bare = (env.get("CANON_BARE_REPO") or "").strip()
        backup = (env.get("CANON_BACKUP_DIR") or "").strip()
        skills_dir = (env.get("CANON_SKILLS_DIR") or "").strip()
        bot_steps = (env.get("CANON_LARK_BOT_MAX_STEPS") or "").strip()
        return cls(
            llm=LlmSettings.from_env(env),
            kb_root=root,
            db_path=Path(db_path) if db_path else Path("var/index.db").resolve(),
            allowed_hosts=(
                tuple(h.strip() for h in hosts.split(",") if h.strip())
                if hosts
                else DEFAULT_ALLOWED_HOSTS
            ),
            max_body_bytes=int(max_body) if max_body else DEFAULT_MAX_BODY_BYTES,
            outline_budget=int(outline) if outline else DEFAULT_OUTLINE_BUDGET,
            writeback_enabled=writeback.lower() in _TRUTHY if writeback else _writeback_default(root, starter),
            triage_enabled=(env.get("CANON_TRIAGE_ENABLED") or "").strip().lower() in _TRUTHY,
            git_email_domain=(env.get("CANON_GIT_EMAIL_DOMAIN") or "").strip()
            or DEFAULT_GIT_EMAIL_DOMAIN,
            sync_interval=_int_env(
                env.get("CANON_SYNC_INTERVAL"), DEFAULT_SYNC_INTERVAL, minimum=0
            ),
            claim_days=_int_env(env.get("CANON_CLAIM_DAYS"), DEFAULT_CLAIM_DAYS, minimum=1),
            maint_root=Path(maint) if maint else None,
            public_url=(env.get("CANON_PUBLIC_URL") or "").strip().rstrip("/"),
            bare_repo=Path(bare) if bare else None,
            backup_dir=Path(backup) if backup else None,
            lark=LarkSettings.from_env(env),
            notify_digest_at=_digest_at(env.get("CANON_NOTIFY_DIGEST_AT")),
            skills_enabled=_default_on(env.get("CANON_SKILLS_ENABLED")),
            skills_dir=Path(skills_dir) if skills_dir else None,
            skills_max_mb=_int_env(
                env.get("CANON_SKILLS_MAX_MB"), DEFAULT_SKILLS_MAX_MB, minimum=1
            ),
            starter=starter,
            admin_user=(env.get("CANON_ADMIN_USER") or "").strip() or DEFAULT_ADMIN_USER,
            admin_password=(env.get("CANON_ADMIN_PASSWORD") or "").strip(),
            companion_skill=(env.get("CANON_COMPANION_SKILL") or "").strip(),
            secret_key=(env.get(ENV_KEY) or "").strip(),
            lark_bots_enabled=(env.get("CANON_LARK_BOTS_ENABLED") or "").strip().lower() in _TRUTHY,
            lark_bot_stream=_default_on(env.get("CANON_LARK_BOT_STREAM")),
            # 规矩同 CANON_LLM_MAX_STEPS：纯数字且大于 0 才认，别的写法（空、0、负数、小数、字母）一律 16。
            # 用 isdecimal 不用 isdigit：「²」这类上标 isdigit 认、int() 却不认，会让启动直接抛
            lark_bot_max_steps=int(bot_steps) if bot_steps.isdecimal() and int(bot_steps) > 0 else 16,
        )


def triage_on(settings: object) -> bool:
    """贡献预处理开没开：``CANON_TRIAGE_ENABLED`` 打开、**而且**配了模型。

    排队、重新预处理、worker 取队列、审核台的「重新预处理」、whoami 的 ``triage`` 都只认这一个判断。
    ``settings`` 可以是 None 或不完整的对象（调用方各有各的 settings 形状），缺的一律当没开。
    """
    return bool(getattr(settings, "triage_enabled", False)) and getattr(settings, "llm", None) is not None
