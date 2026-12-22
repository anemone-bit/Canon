"""审计动作词表：action → （分组，中文名）。

审计流水页拿它把库里的 ``action`` 翻成管理员看得懂的中文名、按分组筛。
**源码里每一个 ``audit.record(..., action="…")`` 的字面量都必须在这里**——
``tests/test_audit_vocab.py`` 按语法树扫源码守着，新加动作忘了登记会直接失败。

库里遇到词表外的 action（老版本写的、已经改名或下线的）不是错误：``describe`` 把它归进「其他」、
显示原名。所以这张表只增不删——动作下线了，库里的老行还在。
"""

from __future__ import annotations

#: 分组的展示顺序（筛选下拉、facets 都按它排）。「其他」永远最后，留给词表外的动作。
GROUPS = ("登录", "账号与权限", "token", "检索与问答", "贡献与提案", "落库与同步", "导出", "通知", "知识缺口", "技能", "系统设置", "机器人", "其他")
OTHER = "其他"

VOCAB: dict[str, tuple[str, str]] = {
    # ── 登录 ──
    "login": ("登录", "登录"),
    "login_failed": ("登录", "登录失败"),
    "password_changed": ("登录", "自己改密码"),
    # ── 账号与权限 ──
    "user_create": ("账号与权限", "建账号"),
    "user_roles": ("账号与权限", "改账号角色"),
    "user_status": ("账号与权限", "启用 / 停用账号"),
    "user_password": ("账号与权限", "重置账号密码"),
    # 用 Lark 登录：detail 里只有用户名、绑定方式与 union_id 前 8 位，不记邮箱
    "user_lark_bound": ("账号与权限", "绑定 Lark 登录"),
    "user_lark_unbound": ("账号与权限", "解绑 Lark 登录"),
    "user_lark_moved": ("账号与权限", "Lark 绑定改挂到老账号"),
    "lark_provision_refused": ("账号与权限", "Lark 自助开通被拒"),  # 默认角色全失效等；detail 里只有原因与 union_id 前 8 位
    "role_create": ("账号与权限", "建角色"),
    "role_delete": ("账号与权限", "删角色"),
    "role_scopes": ("账号与权限", "改角色可见范围"),
    "role_write_scope_set": ("账号与权限", "改角色可写范围"),
    # ── token ──
    "token_issue": ("token", "签发 token"),
    "token_revoke": ("token", "吊销 token"),
    # ── 检索与问答 ──
    "mcp_tool": ("检索与问答", "调用 MCP 工具"),
    "agent_ask": ("检索与问答", "问答提问"),
    # ── 贡献与提案 ──
    "contribution_submit": ("贡献与提案", "提交贡献"),
    "contribution_review": ("贡献与提案", "审核贡献"),
    "contribution_reopen": ("贡献与提案", "重开贡献"),
    "todo_claim": ("贡献与提案", "认领待修复"),
    "todo_release": ("贡献与提案", "放弃认领"),
    "todo_expire": ("贡献与提案", "认领超时作废"),
    "proposal_submit": ("贡献与提案", "提交提案"),
    "proposal_approve": ("贡献与提案", "通过提案"),
    "proposal_reject": ("贡献与提案", "驳回提案"),
    # ── 落库与同步 ──
    "kb_write": ("落库与同步", "写入知识库"),
    "kb_write_undone": ("落库与同步", "写入被撤回（推送冲突）"),
    "kb_push_retry": ("落库与同步", "补推知识库"),
    "direct_apply": ("落库与同步", "管理员直改"),
    "gate_override": ("落库与同步", "越过闸门落库"),
    "git_push": ("落库与同步", "git 推送"),
    "git_push_rejected": ("落库与同步", "git 推送被拒"),
    "writeback_error": ("落库与同步", "写回出错"),
    "writeback_restore": ("落库与同步", "写回失败后还原"),
    "writeback_repair": ("落库与同步", "修复写回"),
    "maintenance_publish": ("落库与同步", "维护发布"),
    "proposal_merged": ("落库与同步", "提案已落库"),
    "proposal_push_failed": ("落库与同步", "提案推送失败"),
    "proposal_state_skipped": ("落库与同步", "提案状态更新被并发跳过"),
    "proposal_sha_unknown": ("落库与同步", "提案已落库但提交号待核实"),
    "proposal_commit_lost": ("落库与同步", "提案提交不在历史里（重新落库）"),
    "proposal_commit_recovered": ("落库与同步", "找回提案的提交号"),
    # ── 导出 ──
    "export": ("导出", "一键导出"),
    # ── 通知 ──
    "notify_test": ("通知", "发测试通知"),
    # ── 知识缺口：detail 里只有行号，不放搜索词与备注 ──
    "gap_dismiss": ("知识缺口", "忽略搜不到的词"),
    "gap_track": ("知识缺口", "搜不到的词转成贡献"),
    "gap_delete": ("知识缺口", "删除搜不到的词"),
    "gap_clear": ("知识缺口", "清掉已解决的缺口"),
    # ── 技能：detail 里只有技能名、版本号、版本行 id 与计数，不放文件内容 ──
    "skill_upload": ("技能", "上传技能"),
    "skill_submit": ("技能", "提交技能待审"),
    "skill_withdraw": ("技能", "撤回 / 丢弃技能"),
    "skill_approve": ("技能", "通过技能"),
    "skill_reject": ("技能", "驳回技能"),
    "skill_publish": ("技能", "管理员直接上架技能"),
    "skill_yank": ("技能", "撤回技能版本"),
    "skill_settings": ("技能", "改技能设置"),
    "skill_prompt": ("技能", "签技能下载票"),
    "skill_download": ("技能", "下载技能包"),
    # ── 系统设置：detail 里只有组名、字段名与非密钥字段的新旧值，绝无密钥 ──
    "settings_update": ("系统设置", "改系统设置"),
    "settings_reset": ("系统设置", "恢复为部署配置"),
    "settings_test": ("系统设置", "测试系统设置"),
    # ── 机器人：detail 里只有机器人 id、名称、App ID、角色与改了哪些字段，绝无 Secret 与密文；重连不记 ──
    "bot_create": ("机器人", "建机器人"),
    "bot_update": ("机器人", "改机器人设置"),
    "bot_status": ("机器人", "启用 / 停用机器人"),
    "bot_secret": ("机器人", "换机器人的 App Secret"),
    "bot_delete": ("机器人", "删机器人"),
    "bot_chat_allow": ("机器人", "开通机器人可用的群"),
    "bot_chat_remove": ("机器人", "移除机器人可用的群"),
}


def describe(action: str) -> tuple[str, str]:
    """``(分组, 中文名)``；词表外的动作归「其他」、中文名就是原名。"""
    return VOCAB.get(action, (OTHER, action))


def actions_in(group: str) -> tuple[str, ...]:
    """某个分组下的全部动作（词表登记顺序）。「其他」与不存在的分组返回空——词表外的动作不在表里。"""
    return tuple(action for action, (g, _) in VOCAB.items() if g == group)
