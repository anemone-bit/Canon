/**
 * 后端 API 客户端。
 *
 * 两条纪律：
 *
 * 1. **401 与 404 是有语义的**，不能被吞成「加载失败」。401 → 跳登录页；
 *    404 → 渲染「不存在」。后端对「不可见」也返回 404（zone 硬墙），
 *    前端不许把它翻译成「你没有权限」——那等于替后端把硬墙拆了个洞。
 * 2. 前端的路由守卫只是**体验**，不是安全边界。真正的门在后端每一个端点上。
 */

import type {
  AdminPayload,
  AuthMethods,
  AuditFacets,
  AuditPage,
  BotChat,
  BotCreate,
  BotItem,
  BotUpdate,
  BotUser,
  BotsPayload,
  ContributionAccepted,
  ContributionDetail,
  ContributionItem,
  ContributionList,
  ContributionVerb,
  DocContributions,
  DocDetail,
  DocHistory,
  DocRaw,
  GapList,
  GapStatus,
  GraphPayload,
  HealthPayload,
  HistoryDiff,
  HomePayload,
  IssuedToken,
  MissingTarget,
  NewContribution,
  Proposal,
  RelatedDocs,
  RoleGrant,
  RolesPayload,
  ScopeRule,
  ScopesTree,
  SaveDocBody,
  SaveDocResult,
  SearchResponse,
  ServiceDetail,
  SettingsBody,
  SettingsGroup,
  SettingsGroupKey,
  SettingsPayload,
  SettingsTestOk,
  SkillCard,
  SkillDetail,
  SkillDiff,
  SkillDraft,
  SkillFileContent,
  SkillPrompt,
  SkillVersionDetail,
  SkillsPayload,
  ZonesPayload,
  Session,
  TokensPayload,
  DocSummary,
  UsageBoard,
  WritebackStatus,
} from './types'
import type { NavDoc } from './lib/tree'

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    readonly detail?: unknown,
  ) {
    super(message)
    this.name = 'ApiError'
  }
}

export class Unauthorized extends ApiError {
  constructor(detail?: unknown) {
    super(401, '需要登录', detail)
    this.name = 'Unauthorized'
  }
}

export class NotFound extends ApiError {
  constructor(detail?: unknown) {
    super(404, '不存在', detail)
    this.name = 'NotFound'
  }
}

/**
 * 连不上服务器时给人看的那一句：fetch 自己失败（断网、服务没起、被代理掐掉）抛的是
 * TypeError，浏览器写的是英文「Failed to fetch」，从前原样出现在各页的出错条上。只此一份，
 * lib/sse.ts、lib/useExport.ts 也用它。
 */
export const OFFLINE_MESSAGE = '连不上服务器，检查网络后重试。'

/** 401 时通知外层（路由守卫挂上去）。放在模块里，避免 store 与 api 循环依赖。 */
let onUnauthorized: (() => void) | null = null
export function setUnauthorizedHandler(fn: () => void) {
  onUnauthorized = fn
}

function messageOf(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (detail && typeof detail === 'object') {
    const reason = (detail as Record<string, unknown>).reason
    if (typeof reason === 'string') return reason
  }
  return fallback
}

/** JSON 请求：Content-Type 固定为 JSON。 */
function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  return send<T>(path, {
    ...init,
    headers: { Accept: 'application/json', 'Content-Type': 'application/json', ...(init.headers ?? {}) },
  })
}

/**
 * 表单上传（multipart）：**不设 Content-Type**——浏览器看着 FormData 自己带上 boundary，
 * 写死 JSON 或手写 multipart 都会让服务端读不出文件。其余（401 / 404 / 断网的处理）与 request 完全一样，共用 send。
 */
function requestForm<T>(path: string, form: FormData, init: RequestInit = {}): Promise<T> {
  return send<T>(path, {
    method: 'POST',
    ...init,
    body: form,
    headers: { Accept: 'application/json', ...(init.headers ?? {}) },
  })
}

async function send<T>(path: string, init: RequestInit): Promise<T> {
  let response: Response
  try {
    response = await fetch(path, { credentials: 'same-origin', ...init })
  } catch (err) {
    // 连不上服务器：换成中文。主动取消（AbortError 是 DOMException，不是 TypeError）原样抛。
    if (err instanceof TypeError) throw new ApiError(0, OFFLINE_MESSAGE)
    throw err
  }

  if (response.status === 204) return undefined as T

  let payload: unknown = null
  const type = response.headers.get('content-type') ?? ''
  if (type.includes('application/json')) {
    payload = await response.json().catch(() => null)
  } else {
    payload = await response.text().catch(() => null)
  }

  if (response.ok) return payload as T

  const detail =
    payload && typeof payload === 'object' && 'detail' in payload
      ? (payload as { detail: unknown }).detail
      : payload

  if (response.status === 401) {
    onUnauthorized?.()
    throw new Unauthorized(detail)
  }
  if (response.status === 404) throw new NotFound(detail)
  throw new ApiError(response.status, messageOf(detail, `请求失败（${response.status}）`), detail)
}

function query(params: Record<string, unknown>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null || value === '') continue
    if (Array.isArray(value)) value.forEach((v) => search.append(key, String(v)))
    else search.append(key, String(value))
  }
  const text = search.toString()
  return text ? `?${text}` : ''
}

/** basename 可能带斜杠与中文，逐段编码，别把结构编没了。 */
function seg(basename: string): string {
  return basename.split('/').map(encodeURIComponent).join('/')
}

export const api = {
  // ── 会话 ──
  session: () => request<Session>('/api/session'),
  login: (username: string, password: string) =>
    request<Session>('/api/session', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  logout: () => request<void>('/api/session', { method: 'DELETE' }),
  // ── Lark 登录。已登录时密码错回 403（不是 401），不会触发全局踢登录页 ──
  /** 登录页挂载时取一次（匿名）：Lark 能不能用、开没开自助开通；带着待绑定口令时多一个 pending。 */
  authMethods: () => request<AuthMethods>('/api/auth/methods'),
  /** 「不绑了」：删掉待绑定记录、清 cookie。 */
  dropLarkPending: () => request<void>('/api/auth/lark/pending', { method: 'DELETE' }),
  /** 撞名后选「用别的用户名开通」：不带参数，服务端起名建号，回会话。404 = 待绑定过期；409 = 开不了（口令已被服务端清掉）。 */
  larkProvision: () => request<Session>('/api/auth/lark/provision', { method: 'POST' }),
  /** 已登录 + 待绑定：验会话本人的当前密码后绑定。 */
  larkBind: (password: string) =>
    request<{ lark_bind: 'bound'; name: string }>('/api/auth/lark/bind', {
      method: 'POST',
      body: JSON.stringify({ password }),
    }),
  /** 改用老账号（Lark 自助开通、没有密码的账号用）：验老账号的用户名密码，成功回老账号的会话。 */
  larkMove: (username: string, password: string) =>
    request<Session>('/api/auth/lark/move', {
      method: 'POST',
      body: JSON.stringify({ username, password }),
    }),
  /** 本人解绑（账号有密码才行）。 */
  larkUnbindMe: () => request<void>('/api/auth/lark/binding', { method: 'DELETE' }),
  /** 自助改密：只对当前登录者生效，成功踢掉其他设备。 */
  changeMyPassword: (oldPassword: string, newPassword: string) =>
    request<{ ok: boolean; sessions_revoked: number }>('/api/session/password', {
      method: 'PUT',
      body: JSON.stringify({ old_password: oldPassword, new_password: newPassword }),
    }),

  // ── 阅读端 ──
  home: () => request<HomePayload>('/api/home'),
  nav: () => request<{ docs: NavDoc[] }>('/api/nav'),
  doc: (basename: string) => request<DocDetail>(`/api/doc/${seg(basename)}${query({ html: true })}`),
  docSource: (basename: string) =>
    request<{ basename: string; path: string; source: string }>(`/api/doc/${seg(basename)}/source`),
  related: (basename: string) => request<RelatedDocs>(`/api/doc/${seg(basename)}/related`),
  dir: (path: string) =>
    request<{ dir: string; docs: DocSummary[] }>(`/api/dir${query({ path })}`),
  service: (name: string) => request<ServiceDetail>(`/api/service/${encodeURIComponent(name)}`),
  facets: () =>
    request<{ zones: string[]; services: string[]; evidence: string[] }>('/api/facets'),
  search: (params: Record<string, unknown>) =>
    request<SearchResponse>(`/api/search${query(params)}`),
  health: () => request<HealthPayload>('/api/health/all'),
  graphGlobal: (serviceHubs = false) =>
    request<GraphPayload>(`/api/graph/global${query({ service_hubs: serviceHubs || undefined })}`),
  graphService: (name: string) =>
    request<GraphPayload>(`/api/graph/service/${encodeURIComponent(name)}`),
  graphLocal: (basename: string) => request<GraphPayload>(`/api/graph/local/${seg(basename)}`),

  // ── 提案 ──
  proposableZones: () => request<ZonesPayload>('/api/zones'),
  /** review：我能审的待审提案（审核权 = 写权限）。 */
  proposals: (scope: 'mine' | 'all' | 'review' = 'mine', status?: string) =>
    request<{ scope: string; proposals: Proposal[] }>(`/api/proposals${query({ scope, status })}`),
  proposal: (id: number) => request<Proposal>(`/api/proposals/${id}`),
  propose: (body: unknown) =>
    request<Proposal>('/api/proposals', { method: 'POST', body: JSON.stringify(body) }),
  approve: (id: number, note: string) =>
    request<Proposal>(`/api/proposals/${id}/approve`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  reject: (id: number, note: string) =>
    request<Proposal>(`/api/proposals/${id}/reject`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  retryPush: (id: number) => request<Proposal>(`/api/proposals/${id}/retry`, { method: 'POST' }),

  // ── 贡献 ──
  contributions: (view: 'mine' | 'review' | 'todo' | 'done') =>
    request<ContributionList>(`/api/contributions${query({ view })}`),
  contribution: (id: number) => request<ContributionDetail>(`/api/contributions/${id}`),
  contribute: (body: NewContribution) =>
    request<ContributionAccepted>('/api/contributions', { method: 'POST', body: JSON.stringify(body) }),
  /** 一条贡献上的动作：动作名就是端点的最后一段（adopt / todo / reject / …）。返回的东西前端只认 commit。 */
  contributionAct: (id: number, verb: ContributionVerb, body: Record<string, unknown> = {}) =>
    request<unknown>(`/api/contributions/${id}/${verb}`, { method: 'POST', body: JSON.stringify(body) }),

  // ── 文档的写回附属：未关闭的贡献、编辑器用的原文、修改历史（后两项不受写回开关影响） ──
  docContributions: (basename: string) =>
    request<DocContributions>(`/api/doc/${seg(basename)}/contributions`),
  saveDoc: (body: SaveDocBody) =>
    request<SaveDocResult>('/api/save', { method: 'POST', body: JSON.stringify(body) }),
  docRaw: (basename: string) => request<DocRaw>(`/api/doc/${seg(basename)}/raw`),
  docHistory: (basename: string) => request<DocHistory>(`/api/doc/${seg(basename)}/history`),
  docHistoryDiff: (basename: string, sha: string) =>
    request<HistoryDiff>(`/api/doc/${seg(basename)}/history/${encodeURIComponent(sha)}`),

  // ── 管理后台 ──
  adminUsers: () => request<AdminPayload>('/api/admin/users'),
  createUser: (body: unknown) =>
    request<{ username: string; secret: string; secret_kind: string }>('/api/admin/users', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  setRoles: (username: string, roles: string[]) =>
    request<unknown>(`/api/admin/users/${encodeURIComponent(username)}/roles`, {
      method: 'PUT',
      body: JSON.stringify({ roles }),
    }),
  setStatus: (username: string, status: string) =>
    request<unknown>(`/api/admin/users/${encodeURIComponent(username)}/status`, {
      method: 'PUT',
      body: JSON.stringify({ status }),
    }),
  /** 重置密码；unbindLark 为真时同一个请求里把 Lark 绑定也解掉（怀疑被盗时），不为真就不带这个键。 */
  setPassword: (username: string, password: string, unbindLark = false) =>
    request<{
      username: string
      secret: string
      secret_kind: string
      sessions_revoked: number
      lark_unbound?: boolean
    }>(`/api/admin/users/${encodeURIComponent(username)}/password`, {
      method: 'PUT',
      body: JSON.stringify(unbindLark ? { password, unbind_lark: true } : { password }),
    }),
  /** 管理员解绑某个账号的 Lark（不踢会话）。 */
  adminUnbindLark: (username: string) =>
    request<{ username: string; unbound: true }>(`/api/admin/users/${encodeURIComponent(username)}/lark`, {
      method: 'DELETE',
    }),
  issueToken: (username: string, name: string, canWrite = false) =>
    request<{ username: string; secret: string; secret_kind: string }>(
      `/api/admin/users/${encodeURIComponent(username)}/tokens`,
      { method: 'POST', body: JSON.stringify({ name, can_write: canWrite }) },
    ),
  adminRoles: () => request<RolesPayload>('/api/admin/roles'),
  adminScopesTree: (role?: string, kind?: 'read' | 'write') =>
    request<ScopesTree>(`/api/admin/scopes/tree${query({ role, kind })}`),
  adminScopesExplain: (role: string, dir: string) =>
    request<{ role: string; dir: string; visible: boolean; why: string; tier: string }>(
      `/api/admin/scopes/explain${query({ role, dir })}`,
    ),
  createRole: (body: { role: string; label?: string; allow: string[]; deny?: string[] }) =>
    request<RoleGrant>('/api/admin/roles', {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  deleteRole: (role: string) =>
    request<void>(`/api/admin/roles/${encodeURIComponent(role)}`, { method: 'DELETE' }),
  setRoleScopes: (role: string, allow: string[], deny: string[] = []) =>
    request<RoleGrant>(
      `/api/admin/roles/${encodeURIComponent(role)}/scopes`,
      { method: 'PUT', body: JSON.stringify({ allow, deny }) },
    ),
  revokeToken: (hash: string) =>
    request<void>(`/api/admin/tokens/${encodeURIComponent(hash)}`, { method: 'DELETE' }),
  /** 角色的可写范围：结构同可见范围，一次整份替换。只读 token → 403 ADMIN_READ_ONLY。 */
  setRoleWriteScopes: (role: string, rules: ScopeRule[]) =>
    request<unknown>(`/api/admin/roles/${encodeURIComponent(role)}/write-scopes`, {
      method: 'PUT',
      body: JSON.stringify({ rules }),
    }),
  adminWriteback: () => request<WritebackStatus>('/api/admin/writeback'),
  /** 往通知机器人（群）发一条测试消息。 */
  testNotify: () => request<{ ok: boolean }>('/api/admin/notify/test', { method: 'POST' }),
  // ── 系统设置 ──
  /** 五组设置的脱敏视图；密钥只回「有没有」。 */
  adminSettings: () => request<SettingsPayload>('/api/admin/settings'),
  /** 存一组：values 给全，secrets 不带 = 沿用、'' = 清掉、非空 = 换。只认网页会话。 */
  saveSettings: (group: SettingsGroupKey, body: SettingsBody) =>
    request<SettingsGroup>(`/api/admin/settings/${encodeURIComponent(group)}`, {
      method: 'PUT',
      body: JSON.stringify(body),
    }),
  /** 恢复为部署配置：删掉这一组在库里的行，返回恢复后的视图。 */
  resetSettings: (group: SettingsGroupKey) =>
    request<SettingsGroup>(`/api/admin/settings/${encodeURIComponent(group)}`, { method: 'DELETE' }),
  /** 试一次：body 不给 = 试当前生效的。失败时 ApiError.detail 是 SettingsTestFailure（502）或 { reason }。 */
  testSettings: (group: SettingsGroupKey, body: SettingsBody) =>
    request<SettingsTestOk>(`/api/admin/settings/${encodeURIComponent(group)}/test`, {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  // ── Lark / 飞书机器人 ──
  // 改动类接口只认网页会话（token → 403）；错误的 detail 都是 { reason }，ApiError.message 就是那句话。
  adminBots: () => request<BotsPayload>('/api/admin/bots'),
  /** 保存前后端先拿这组凭据向 Lark 换一次 token：不认 → 422「Lark 不认这组凭据：…」，连不上 → 502。 */
  createBot: (body: BotCreate) =>
    request<BotItem>('/api/admin/bots', { method: 'POST', body: JSON.stringify(body) }),
  /** 只发变了的字段；app_secret 给了才换（同样先验）。 */
  updateBot: (id: number, body: BotUpdate) =>
    request<BotItem>(`/api/admin/bots/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  deleteBot: (id: number) => request<void>(`/api/admin/bots/${id}`, { method: 'DELETE' }),
  /** 后端回 { ok: true }，这里不看。运行时没起 → 409。 */
  reconnectBot: (id: number) => request<void>(`/api/admin/bots/${id}/reconnect`, { method: 'POST' }),
  /** days 只认 7 / 30 / 90。 */
  botUsers: (id: number, days: 7 | 30 | 90) =>
    request<{ days: number; users: BotUser[] }>(`/api/admin/bots/${id}/users${query({ days })}`),
  botChats: (id: number) => request<{ chats: BotChat[] }>(`/api/admin/bots/${id}/chats`),
  /** 只能开通已经有人 @ 过的群（没这一行 404）。 */
  allowBotChat: (id: number, chatId: string) =>
    request<BotChat>(`/api/admin/bots/${id}/chats/${encodeURIComponent(chatId)}`, { method: 'PUT' }),
  /** 取消开通 / 忽略待开通：删这一行。 */
  removeBotChat: (id: number, chatId: string) =>
    request<void>(`/api/admin/bots/${id}/chats/${encodeURIComponent(chatId)}`, { method: 'DELETE' }),
  /** 审计流水：参数由 lib/activity.ts 的 auditParams 拼好；纯读，只读 token 也能用。 */
  adminAudit: (params: URLSearchParams) => {
    const text = params.toString()
    return request<AuditPage>(`/api/admin/audit${text ? `?${text}` : ''}`)
  },
  adminAuditFacets: () => request<AuditFacets>('/api/admin/audit/facets'),
  /** 使用看板：days 只认 7 / 30 / 90。 */
  adminUsage: (days: number) => request<UsageBoard>(`/api/admin/usage${query({ days })}`),

  // ── 知识缺口 ──
  // 「搜不到的词」只有 admin 能看（别人一律 404）；断链按目标聚合、用户报的缺失按各自可见范围，所有登录用户都能请求。
  /** all：把只出现过一次的行也列出来（默认只列「够格」的：n ≥ 2 或 days ≥ 2）。 */
  adminGaps: (status: GapStatus, all = false) =>
    request<GapList>(`/api/admin/gaps${query({ status, all: all ? 1 : undefined })}`),
  gapDismiss: (id: number, note: string) =>
    request<{ ok: boolean }>(`/api/admin/gaps/${id}/dismiss`, { method: 'POST', body: JSON.stringify({ note }) }),
  gapTrack: (id: number, contributionId: number) =>
    request<{ ok: boolean }>(`/api/admin/gaps/${id}/track`, {
      method: 'POST',
      body: JSON.stringify({ contribution_id: contributionId }),
    }),
  gapDelete: (id: number) => request<void>(`/api/admin/gaps/${id}`, { method: 'DELETE' }),
  gapsClearResolved: () => request<{ deleted: number }>('/api/admin/gaps/clear-resolved', { method: 'POST' }),
  missingTargets: () => request<{ items: MissingTarget[] }>('/api/health/missing-targets'),
  /** 写回没开时后端回空表；每一行的形状与「我的贡献」列表相同。 */
  missingReports: () => request<{ items: ContributionItem[] }>('/api/health/missing-reports'),

  // ── 自助 MCP token ──
  // 只动自己的。别人的 token 后端连「存在与否」都不回答（404）。
  myTokens: () => request<TokensPayload>('/api/tokens'),
  /** canWrite：可写 token。默认只读——旧 token 也都按只读算。 */
  issueMyToken: (name: string, canWrite = false) =>
    request<IssuedToken>('/api/tokens', {
      method: 'POST',
      body: JSON.stringify({ name, can_write: canWrite }),
    }),
  revokeMyToken: (hash: string) =>
    request<void>(`/api/tokens/${encodeURIComponent(hash)}`, { method: 'DELETE' }),
  quickstartToken: (canWrite = false) =>
    request<
      IssuedToken & {
        rotated: boolean
        name: string
        /** 配套技能的安装提示词（含先接入的开头）；没有配套技能时是 null。 */
        skill_install?: string | null
      }
    >('/api/tokens/quickstart', { method: 'POST', body: JSON.stringify({ can_write: canWrite }) }),

  // ── 技能区 ──
  // 看不见的技能 / 版本 / 草稿一律 404（NotFound），与知识库同一口径。
  skills: () => request<SkillsPayload>('/api/skills'),
  skill: (name: string) => request<SkillDetail>(`/api/skills/${encodeURIComponent(name)}`),
  skillVersion: (name: string, version: string) =>
    request<SkillVersionDetail>(`/api/skills/${encodeURIComponent(name)}/${encodeURIComponent(version)}`),
  skillFile: (name: string, version: string, path: string) =>
    request<SkillFileContent>(
      `/api/skills/${encodeURIComponent(name)}/${encodeURIComponent(version)}/file${query({ path })}`,
    ),
  /** against 不传：后端取比它低的已上架版本里最大的。 */
  skillDiff: (name: string, version: string, against?: string) =>
    request<SkillDiff>(
      `/api/skills/${encodeURIComponent(name)}/${encodeURIComponent(version)}/diff${query({ against })}`,
    ),
  /** 一个 zip（file）或一个文件夹（files + paths）；走 multipart，不设 Content-Type。 */
  uploadSkill: (form: FormData) => requestForm<SkillDraft>('/api/skills/uploads', form),
  skillDraft: (id: number) => request<SkillDraft>(`/api/skills/uploads/${id}`),
  updateSkillDraft: (
    id: number,
    body: { version?: string; card?: Partial<SkillCard>; findings_ack?: boolean; roles?: string[] },
  ) => request<SkillDraft>(`/api/skills/uploads/${id}`, { method: 'PUT', body: JSON.stringify(body) }),
  submitSkillDraft: (id: number) =>
    request<{ id: number; skill: string; version: string; status: 'pending' | 'listed' }>(
      `/api/skills/uploads/${id}/submit`,
      { method: 'POST' },
    ),
  /** 丢弃草稿，也用来撤回自己的待审版本。 */
  discardSkillDraft: (id: number) => request<void>(`/api/skills/uploads/${id}`, { method: 'DELETE' }),
  reviewSkill: (name: string, version: string, decision: 'approve' | 'reject', note: string) =>
    request<SkillVersionDetail>(
      `/api/skills/${encodeURIComponent(name)}/${encodeURIComponent(version)}/review`,
      { method: 'POST', body: JSON.stringify({ decision, note }) },
    ),
  /** admin 撤回一个已上架的版本（必须写原因）。 */
  yankSkill: (name: string, version: string, note: string) =>
    request<SkillVersionDetail>(`/api/skills/${encodeURIComponent(name)}/${encodeURIComponent(version)}/yank`, {
      method: 'POST',
      body: JSON.stringify({ note }),
    }),
  updateSkill: (name: string, body: { roles?: string[]; owner?: string; status?: 'active' | 'archived' }) =>
    request<SkillDetail>(`/api/skills/${encodeURIComponent(name)}`, { method: 'PUT', body: JSON.stringify(body) }),
  /** 签一张 24 小时的下载票并拼安装提示词；withConnect 只影响提示词里的措辞，不签接入 token。 */
  skillInstallPrompt: (items: { name: string; version?: string }[], withConnect: boolean) =>
    request<SkillPrompt>('/api/skills/install-prompt', {
      method: 'POST',
      body: JSON.stringify({ items, with_connect: withConnect }),
    }),

  // ── 站内 agent ──
  // 问答本身走 SSE（lib/sse.ts），不经过这个 JSON 客户端：EventSource 带不了
  // 请求体，而每次都要把整段历史 POST 上去。
  agentStatus: () =>
    request<{ ready: boolean; missing: string[]; model?: string; provider?: string }>(
      '/api/agent/status',
    ),
}
