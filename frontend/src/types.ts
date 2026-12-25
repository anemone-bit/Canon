/** 后端出的形状。字段名与 Python 侧一一对应，别在这里改名。 */

/** provenance 契约：每一条可被引用的东西都带这八个字段。 */
export interface Provenance {
  layer: string
  verified: boolean
  path: string
  evidence: string | null
  baseline_date: string | null
  updated: string | null
  commit_sha: string | null
  stale: boolean
}

export interface DocSummary {
  doc_id?: number
  basename: string
  title: string
  zone: string
  service: string | null
  frontmatter?: Record<string, unknown>
  /** 最后改动的日期：写了 updated 听它的，没写就是 git 时间。 */
  changed?: string | null
  /** 路径只在 provenance 里，别在顶层再复制一份。 */
  provenance: Provenance
}

export interface DocDetail extends DocSummary {
  frontmatter: Record<string, unknown>
  body: string
  html?: string
  sections: Section[]
  broken_links: { target: string; form: string; line: number }[]
}

export interface Section {
  heading: string
  level: number
  line: number
  /** 与正文里 <h*> 的 id 同源，由后端算好 */
  anchor: string
}

export interface SearchHit extends DocSummary {
  snippet: string
  score?: number
  /** 同义词命中：原词没命中、靠同组的其它叫法找到的。老后端没有这个字段 */
  via_synonym?: boolean
}

/** 一处同义词扩展：`term` 是词表里的原文（用户打 kyc，这里是 KYC），`synonyms` 是一起搜的其它叫法 */
export interface SynonymExpansion {
  term: string
  synonyms: string[]
}

/** 检索响应：match 说明结果按什么口径召回，降级了必须展示出来 */
export interface SearchResponse {
  query: string
  /** 这一页有几条 */
  count: number
  /** 一共命中多少篇，不随翻页变；老后端没有这个字段 */
  total?: number
  match: 'all' | 'subset' | 'any'
  dropped: string[]
  /**
   * 实际参与匹配的词：jieba 分过、去掉了 dropped。高亮只认它——
   * 前端不自己切词，中文整串去匹配会一个都标不出来。同义词扩展时也含同义词。
   */
  terms: string[]
  /** 按同义词扩展了什么（零命中时也可能有）；没扩展是 []，老后端没有这个字段 */
  expanded?: SynonymExpansion[]
  /** 同义词命中一共多少篇：总数，不随 limit 变 */
  synonym_count?: number
  results: SearchHit[]
}

export interface RelatedDocs {
  basename: string
  backlinks: DocSummary[]
  outgoing: DocSummary[]
  siblings: DocSummary[]
}

export interface IndexStatus {
  commit_sha: string | null
  indexed_at: string | null
  age_minutes: number | null
  behind: boolean
}

export interface ScopeRule {
  prefix: string
  allow: boolean
}

export interface LayoutSection {
  /** 分区就是目录，这是它的路径；根级是 `.` */
  path: string
  label: string
  kind: string
  /** canon.toml 里写了的；没写的顶层目录也会列出来 */
  declared: boolean
  protected: boolean
}

export interface LayoutPayload {
  name: string
  /** 看得见的文档里有没有写 evidence 的；一篇都没有，界面就不提「依据」。 */
  evidence?: boolean
  sections: LayoutSection[]
}

export interface Session {
  user_id: string | null
  roles: string[]
  /** 可见范围规则（目录前缀 + 放行/扣掉）。判定按匹配到的最长前缀。 */
  scopes: ScopeRule[]
  is_admin: boolean
  index: IndexStatus
  stale_days: number
  /** 知识库的规范：库名、分区。可选只为兼容测试替身。 */
  layout?: LayoutPayload
  /** 站内 agent 配好了没。**只是个布尔**——密钥不下发。 */
  llm_ready: boolean
  /**
   * 写回总开关与就绪。可选只为兼容测试替身与旧后端：没有这一段一律当成关着
   * （lib/access.ts）。新后端总会给。
   */
  writeback?: WritebackState
  /** 有没有任何一个目录能写。审核权 = 写权限，所以它也决定「审核台」画不画。 */
  can_write_any?: boolean
  /** 侧栏角标。 */
  counts?: SessionCounts
  /** 技能区：开没开、我的可更新数、待审数（admin）。可选同上：缺了就当技能区关着。 */
  skills?: SkillCounts
  /** Lark 登录：能不能用、绑没绑、绑的是谁、账号有没有密码。可选同上：缺了就当没有。 */
  lark?: LarkState
  /** 登录这一次响应里的一次性字段：登录时顺手绑定的结果。`GET /api/session` 不带。 */
  lark_bind?: 'bound' | 'conflict'
}

export interface LarkState {
  /** Lark 登录生效（侧栏「绑定 Lark 登录」画不画）。 */
  available: boolean
  bound: boolean
  /** 绑定的 Lark 显示名；没绑为 null。 */
  name: string | null
  /** 没有密码的账号（Lark 自助开通的）不能自助改密、不能自己解绑。 */
  has_password: boolean
}

/**
 * `GET /api/auth/methods`（匿名）：登录页挂载时取一次。`pending` 只在带着有效的待绑定口令时才有。
 * `clash` 是撞上的老账号的**原样**用户名（可能带大写），预填时别转小写。
 */
export interface AuthMethods {
  password: boolean
  lark: boolean
  self_provision: boolean
  pending?: { name: string; clash: string | null; can_provision: boolean }
}

export interface Overview {
  docs: number
  services: number
  routes: number
  tables: number
  links: number
  tags: number
}

export interface CloudTerm {
  term: string
  weight: number
}

export interface NamedCount {
  name: string
  count: number
}

export interface TimelineWeek {
  week: string
  added: number
  changed: number
}

/** 按被提到的次数排的服务、接口、数据表。 */
export interface EntityRanksPayload {
  service: NamedCount[]
  route: NamedCount[]
  table: NamedCount[]
}

export interface HomePayload {
  total: number
  zones: { zone: string; count: number }[]
  broken_count: number
  frontmatter_count: number
  orphan_count: number
  stale_count: number
  stale_days: number
  recent: DocSummary[]
  index: IndexStatus
  today: string
  overview: Overview
  terms: CloudTerm[]
  tag_dist: { zones: NamedCount[]; tags: NamedCount[] }
  entities: EntityRanksPayload
  timeline: TimelineWeek[]
  graph: GraphPayload
}

/** 后端直接出 cytoscape 的 elements 形状，前端不再转换一遍。 */
export interface GraphNode {
  data: {
    id: string
    label: string
    kind: string
    zone: string | null
    href: string | null
    focus: boolean
  }
}

export interface GraphEdge {
  data: {
    id: string
    source: string
    target: string
    kind: string
    derivation: string | null
  }
}

export interface GraphPayload {
  elements: { nodes: GraphNode[]; edges: GraphEdge[] }
  counts: { nodes: number; edges: number }
  truncated: boolean
}

export interface HealthPayload {
  broken: { src_path: string; src_title: string; target: string; form: string; line: number }[]
  /** indexed 为 false：文件读不了或解析不了、没收进索引，站上没有它的页面。老后端没有这个字段。 */
  frontmatter: { path: string; zone: string; reason: string; indexed?: boolean }[]
  stale: { path: string; zone: string; title: string; updated: string | null; days_stale: number | null }[]
  /** 零反链：没有任何文档链得到它。生成的那一层挂在图外面时，这里会看见。 */
  orphan: { path: string; zone: string; title: string; outgoing: number }[]
  /** 检索同义词表的概况：词表在根级，看得见根目录的人才有这个键 */
  synonyms?: SynonymOverview
  /** canon.toml 写错了的原因；没错就没有这个键 */
  layout_error?: string
}

/**
 * 同义词表概况：`exists` 词表文档在不在；`groups` / `terms` 组数、词数；`issues` 写错跳过的行或词。
 * 整篇解析失败的那一条 `table`、`row` 都是 0，`term` 是空串。
 */
export interface SynonymOverview {
  path: string
  basename: string
  exists: boolean
  groups: number
  terms: number
  issues: { table: number; row: number; term: string; problem: string }[]
}

export interface EvidenceRef {
  kind: string
  value: string
}

export interface GateResult {
  gate: string
  ok: boolean
  level: string
  message: string
}

export interface Proposal {
  id: number
  created_at: string
  author: string
  author_kind: string
  agent_name: string | null
  /** edit | create | delete | move */
  kind: string
  target: string | null
  target_zone: string | null
  /** zone 目录下的子目录；空串＝直接放在 zone 目录下。 */
  target_dir: string | null
  /** 拼好的落点。edit / delete 动的是既有文件，这里是 null。 */
  target_path: string | null
  rationale: string
  evidence_refs: EvidenceRef[]
  base_commit: string | null
  status: string
  gate_report: GateResult[]
  review_note: string | null
  reviewed_by: string | null
  commit_sha: string | null
  content: string
  diff: string
  /** 已通过但还没完成时的原因。状态停在 approved_pending_push，可重推。 */
  publish_error?: string | null
  /** 提交时目标文档的版本，落库时比对；旧行没有 */
  base_version?: string | null
  /** 从哪条贡献转来的删除 / 移动提案 */
  contribution_id?: number | null
  /** 移动时一起改写反链 */
  rewrite_links?: boolean
}

/** 提案表单要的东西：能往哪个 zone 提、每个 zone 下已经有哪些目录。 */
export interface ZonesPayload {
  zones: string[]
  zone_dirs: Record<string, string[]>
  zone_roots: Record<string, string>
  /** 各分区新文档必填的 frontmatter 字段 */
  zone_required?: Record<string, string[]>
}

/** 网页上保存一篇：带 basename 是改，不带是新建。 */
export interface SaveDocBody {
  basename?: string
  base_version?: string
  directory?: string
  filename?: string
  content: string
  message?: string
  sources?: { kind: string; value: string }[]
}

export interface SaveDocResult {
  commit: string
  pushed: boolean
  files: { path: string; basename: string; op: string; version: string | null }[]
  note?: string
}

export type ProposalKind = 'edit' | 'create' | 'delete' | 'move'

/**
 * 一枚 MCP token 的「壳」。
 *
 * 明文不在这里，也永远不会在这里——它只在签发那一次的响应里出现一次。
 * 吊销掉的 token 后端根本不返回，所以这里没有 `revoked` 字段。
 */
export interface ApiToken {
  /** 完整 sha256。换不出明文，但它是吊销的句柄。 */
  hash: string
  /** 前 12 位，给人认。 */
  short: string
  name: string
  created_at: string
  last_used: string | null
  /** 可写 token。没有这个字段的旧 token 一律当只读。 */
  can_write?: boolean
}

export type AdminToken = ApiToken

export interface TokensPayload {
  tokens: ApiToken[]
  max: number
  remaining: number
}

/** 签发的响应：明文 + 刷新后的列表，省一次往返。 */
export interface IssuedToken extends TokensPayload {
  secret: string
}

export interface AdminUser {
  username: string
  display_name: string
  status: string
  roles: string[]
  created_by: string | null
  created_at: string
  /** 这个账号最终放行的目录前缀（多角色取并集） */
  scopes: string[]
  tokens: AdminToken[]
  /** Lark 绑定（不回 union_id）：how = login | session | provision | move。 */
  lark: { bound: boolean; name: string | null; bound_at: string | null; how: string | null }
  /** false = 没有密码（Lark 自助开通的），只能用 Lark 登录。 */
  has_password: boolean
}

export interface AdminPayload {
  roles: string[]
  suggested_password: string
  token_max: number
  users: AdminUser[]
}

export interface RoleGrant {
  role: string
  label: string
  /** 内置角色（代码里的种子）。自建的可以删。 */
  builtin: boolean
  /** 放行的目录前缀（父目录递归覆盖子目录） */
  allow: string[]
  /** 从放行范围里扣掉的目录前缀（判定按最长前缀） */
  deny: string[]
  /** 这个角色最终看得到多少篇——改错了当场看得出来 */
  doc_count: number
  /** 全库放行（一条 `*`）：新增目录自动可见 */
  unrestricted: boolean
  users: number
  /**
   * 写规则，结构与判定同可见范围。没有这个字段 = 没有写权限（非 admin 默认如此）。
   * admin 不看它：能写全部看得见的。
   */
  write_rules?: ScopeRule[]
  /** 后端把写规则拆成的两串（前端不读，读 write_rules） */
  write_allow?: string[]
  write_deny?: string[]
  /** 能写的目录数，**不计受保护目录** */
  write_dir_count?: number
}

export interface RolesPayload {
  roles: RoleGrant[]
  /** 不可删除的角色（admin 是唯一带特权语义的） */
  protected: string[]
  reserved: { all: string; root: string }
}

export interface ScopeDir {
  dir: string
  docs: number
  /** 读者层角标（canon.toml 的 tier，如 L0 / L1）；没写是空串 */
  tier: string
  /** 给了 role 时才有：当前是否可见、以及是哪条规则决定的 */
  visible?: boolean
  rule?: { prefix: string; allow: boolean } | null
  inherited?: boolean
  /** 只在 kind=write 的树里有：这个角色能不能写；受保护目录恒 false，admin 也是 */
  writable?: boolean
}

export interface ScopesTree {
  role: string | null
  /** kind=write 时 dirs 只列这个角色看得见的 */
  kind?: 'read' | 'write'
  dirs: ScopeDir[]
}

export interface ServiceDetail {
  name: string
  domain: string | null
  external: boolean
  profile: DocDetail | null
  profile_html: string | null
  docs_by_zone: Record<string, { basename: string; path: string; title: string }[]>
}

// ── 知识库写回。HTTP 形状见本计划「依赖的后端契约」 ──

export interface WritebackState {
  enabled: boolean
  ready: boolean
  /** 没就绪的原因，原样给人看（「工作树不干净，维护请改 /srv/canon-edit」之类） */
  reason: string | null
}

export interface SessionCounts {
  /** 我能审的待审贡献 + 我能审的待审提案 */
  review: number
  /** 我能修的待修复 */
  todo: number
  /** 我的贡献里有更新还没看的 */
  mine_unseen: number
  /** 我认领着的待修复（后端给，前端不读） */
  todo_claimed_by_me?: number
}

export type ContributionType = 'error' | 'outdated' | 'missing' | 'other'
export type ContributionStatus = 'pending' | 'landed' | 'todo' | 'fixed' | 'rejected' | 'withdrawn'
export type TriageStatus = 'none' | 'queued' | 'running' | 'done' | 'failed' | 'skipped'
export type TriageRoute = 'text' | 'verify' | 'reject_suggested' | 'duplicate'
export type Confidence = 'low' | 'medium' | 'high'

/** 调用者此刻能做的动作；名字就是 POST /api/contributions/{id}/<动作> 的最后一段。 */
export type ContributionVerb =
  | 'adopt'
  | 'todo'
  | 'reject'
  | 'retriage'
  | 'claim'
  | 'release'
  | 'fix'
  | 'close'
  | 'withdraw'
  | 'reopen'

export interface TriageBrief {
  status: TriageStatus
  route: TriageRoute | null
  confidence: Confidence | null
}

/** 列表里的一行（GET /api/contributions?view=…）：字段与 MCP list_queue 的贡献条目同名。 */
export interface ContributionItem {
  kind?: 'contribution'
  id: number
  type: ContributionType
  status: ContributionStatus
  /** 目标文档的 basename；「缺了什么」可以没有 */
  target: string | null
  dir: string
  /** 说明前 200 字 */
  summary: string
  author: string
  created_at: string
  claimed_by: string | null
  triage: TriageBrief | null
  /** 只在 view=mine 时有：false = 有更新还没看 */
  author_seen?: boolean
  /** Lark 机器人代提的才有：机器人 id（机器人删了也还在，显示别拿它去查）、报告人的 open_id 与姓名；别的贡献为 null / 没有 */
  bot_id?: number | null
  reporter_id?: string | null
  reporter_name?: string | null
}

export interface ContributionList {
  view: string
  items: ContributionItem[]
}

/** 文档页与反馈对话框里的「这篇尚未关闭的贡献」。 */
export interface OpenContribution {
  id: number
  type: ContributionType
  /** 说明前 200 字 */
  description: string
  status: ContributionStatus
}

export interface DocContributions {
  basename: string
  /** 调用者能不能写这篇所在的目录；没有这个字段时按 can_write_any 画 */
  can_write?: boolean
  items: OpenContribution[]
}

export interface NewContribution {
  type: ContributionType
  description: string
  basename?: string | null
  directory?: string | null
  quote?: string | null
  quote_section?: string | null
  suggestion?: string | null
}

// ── 知识缺口（形状照后端 query/gaps.py） ──

export type GapStatus = 'open' | 'dismissed' | 'tracked'
/** query = 整条查询词零命中；term = 丢掉这个词才命中 */
export type GapKind = 'query' | 'term'

/** 「搜不到的词」清单的一行（GET /api/admin/gaps，仅 admin）。resolved / hits 是打开清单时用查看者自己的范围现搜的结果。 */
export interface GapItem {
  id: number
  kind: GapKind
  text: string
  /** 累计次数 */
  n: number
  /** 出现过的天数 */
  days: number
  channels: string[]
  first_at: string
  last_at: string
  status: GapStatus
  contribution_id: number | null
  note: string | null
  handled_by: string | null
  handled_at: string | null
  /** 现在能搜到了（只对 open 的行复核） */
  resolved: boolean
  /** 现在命中的篇数；没复核或没命中是 0 */
  hits: number
}

export interface GapList {
  status: GapStatus
  /** 截断前的行数 */
  total: number
  truncated: boolean
  items: GapItem[]
}

/** 被引用的不存在文档（GET /api/health/missing-targets）：断链按目标聚合。 */
export interface MissingTarget {
  target: string
  /** 链到它的不同来源文档数 */
  count: number
  /** 前几篇来源文档，按路径排序 */
  sources: { path: string; title: string }[]
}

export interface ContributionAccepted {
  accepted: boolean
  id: number
  status: ContributionStatus
  triage: TriageStatus
  /** `<site>/contributions/<id>`（前端不读，站内直接用路由） */
  url?: string | null
  open_on_same_doc?: OpenContribution[]
}

/** 闸门报告按文件分组。 */
export interface GateFileReport {
  path: string
  results: GateResult[]
}

/** 预处理结果，已按查看人过滤。 */
export interface TriageView {
  status: TriageStatus
  route: TriageRoute | null
  /** 一句话复述问题 */
  summary: string | null
  /** excerpt 在目标文档里逐字找不到时是空串 ""，不是 null */
  located: { basename: string; section: string | null; excerpt: string } | null
  /** 理由引用了查看人看不见的文档时是 null，reasoning_hidden 为 true */
  reasoning: string | null
  reasoning_hidden: boolean
  duplicate_of: number | null
  suggested_location: { directory: string; filename: string } | null
  confidence: Confidence | null
  /** failed 时的原因 */
  error: string | null
  /** 草稿应用后的闸门结论 */
  gate_report: GateFileReport[]
  /** 事实改动迹象之类的提醒，原样显示 */
  warnings: string[]
  model: string | null
}

export interface ContributionEvent {
  id: number
  ts: string
  /** 用户名，或 system / canon-triage */
  actor: string
  action: string
  detail: Record<string, unknown>
}

export interface ContributionDetail {
  id: number
  created_at: string
  updated_at: string
  author: string
  channel: 'web' | 'mcp'
  agent_name: string | null
  type: ContributionType
  target_basename: string | null
  target_dir: string
  /** 目标文档还在不在（被删、被改名后为 false） */
  target_exists: boolean
  quote: string | null
  quote_section: string | null
  /** 引文在当前版本里找不找得到；没有引文时是 null */
  quote_found: boolean | null
  description: string
  suggestion: string | null
  evidence_refs: EvidenceRef[]
  base_version: string | null
  status: ContributionStatus
  triage_status: TriageStatus
  triage: TriageView | null
  /** 草稿 diff（对当前版本现算）；没有草稿或查看人不该看时为 null */
  draft_diff: string | null
  /** 草稿应用后的全文（「编辑后采纳」载入它）；没有草稿或已过期时为 null */
  draft_content: string | null
  /** 草稿基于的版本 */
  draft_base_version: string | null
  draft_stale: boolean
  reviewed_by: string | null
  reviewed_at: string | null
  review_note: string | null
  claimed_by: string | null
  claimed_at: string | null
  claim_expires_at: string | null
  resolved_by: string | null
  resolved_at: string | null
  commit_sha: string | null
  reopen_count: number
  events: ContributionEvent[]
  actions: ContributionVerb[]
  /** Lark 机器人代提的才有（作者是 `bot:<名称>`）；机器人删了 bot_id 还在，显示只认 author 与 reporter_*，别去查机器人 */
  bot_id?: number | null
  reporter_id?: string | null
  reporter_name?: string | null
}

/** 编辑器用的原文（GET /api/doc/{basename}/raw）。 */
export interface DocRaw {
  basename: string
  path: string
  version: string
  raw: string
}

export type HistoryChannel = 'direct' | 'contribution' | 'proposal' | 'admin' | 'maintenance' | 'external' | 'merge'

export interface HistoryCommit {
  sha: string
  date: string
  subject: string
  channel: HistoryChannel
  /** git 作者的显示名 */
  author: string
  reported_by: string | null
  proposed_by: string | null
  reviewed_by: string | null
  edited_by: string | null
  agent: string | null
  contribution: number | null
  proposal: number | null
  draft_edited: boolean
  /** 提交正文；这次提交还动了读者看不见的文件时是 null、body_hidden 为 true */
  body: string | null
  body_hidden: boolean
}

export interface DocHistory {
  basename: string
  path: string | null
  commits: HistoryCommit[]
}

export interface HistoryDiff {
  basename: string
  sha: string
  path: string
  diff: string
}

/** admin 的写回状态（GET /api/admin/writeback）。 */
export interface WritebackStatus {
  enabled: boolean
  ready: boolean
  reason: string | null
  unpushed: number
  last_sync_at: string | null
  last_sync_error: string | null
  triage: { queued: number; failed: number }
  /** Lark 通知的现状；老后端没有这一块，整行就不画。 */
  notify?: NotifyStatus
}

/** Lark 通知的现状（`GET /api/admin/writeback` 的 notify 块）。通知机器人只有「配没配」，地址与密钥不下发。 */
export interface NotifyStatus {
  /** 通知生效 = 写回开着 ∧ 配了对外地址 ∧ 配了通知机器人 */
  enabled: boolean
  /** 没生效时缺的东西（变量名 / 说明），按固定顺序 */
  missing: string[]
  channels: { group: boolean }
  /** 每日摘要时刻 HH:MM；空串 = 关 */
  digest_at: string
  pending: number
  failed: number
  last_sent_at: string | null
  last_error: string | null
}

// ── 审计流水与使用看板（GET /api/admin/audit、/audit/facets、/usage） ──
export interface AuditRow {
  id: number
  /** 带 +08:00 的 ISO 串 */
  ts: string
  actor: string
  /** 动作原名（词表外的老动作也在这里，label 同名） */
  action: string
  /** 动作的中文名 */
  label: string
  group: string
  /** 解析失败的老数据后端给 `{ raw: 原文前 200 字 }` */
  detail: Record<string, unknown>
}

export interface AuditPage {
  rows: AuditRow[]
  /** 还有更早的就是最后一行的 id，否则 null */
  next_before: number | null
  /** 只给了关键字、没给起始日期时后端默认只看最近 30 天，这里是那个日期；否则 null */
  defaulted_since: string | null
}

export interface AuditFacets {
  groups: { group: string; actions: { action: string; label: string }[] }[]
  actors: string[]
  total: number
  earliest: string | null
}

export interface UsageTotals {
  active_users: number
  calls: number
  refused: number
  failed: number
  unauthenticated: number
  asks: number
}

export interface UsageDay {
  day: string
  /** 渠道 → 当天次数；没有数据的天是空对象 */
  by_channel: Record<string, number>
}

export interface UsageUser {
  username: string
  display_name: string
  roles: string[]
  status: string
  /** 全部历史里最近一次活跃的日期；从没用过是 null */
  last_active: string | null
  calls: number
  by_channel: Record<string, number>
  tokens: number
}

export interface UsageTool {
  channel: string
  what: string
  n: number
  refused: number
  failed: number
  avg_ms: number
}

export interface UsageDoc {
  basename: string
  title: string
  dir: string
  n: number
}

export interface UsageBoard {
  days: number
  since: string
  until: string
  /** usage_daily 里最早的一天；全表为空是 null */
  tracking_since: string | null
  totals: UsageTotals
  /** 区间内出现过的渠道，网页、mcp、问答、Lark、git 在前 */
  channels: string[]
  daily: UsageDay[]
  users: UsageUser[]
  tools: UsageTool[]
  docs: UsageDoc[]
}

// ── 技能区（后端 web/api/skills.py 的返回就是这些形状） ──
export type SkillAction =
  | 'none'
  | 'install'
  | 'update'
  | 'rollback'
  | 'withdrawn'
  | 'unlisted'
  | 'archived'
  | 'unknown'
export type SkillVersionStatus = 'draft' | 'pending' | 'listed' | 'rejected' | 'withdrawn' | 'yanked' | 'expired'

/** 规范化后的安装卡：缺的字段一律给默认值。 */
export interface SkillCard {
  /** 草稿里是表单值，可能是 ''。 */
  version: string
  changes: string
  needs_canon: boolean
  requires: string[]
  setup: string
  check: string
  user_todo: string[]
  recommends: string[]
}

export interface SkillInstallState {
  installed: string | null
  skipped: string | null
  action: SkillAction
  /** install / update / rollback 时要装的版本；unlisted 时 = latest（可为 null）；其余 null。 */
  target: string | null
  /** 装的版本被撤回时（rollback / update / withdrawn）是撤回原因，其余 null。 */
  withdrawn_note: string | null
  /** installed（不含）到 target（含）之间已上架版本，升序。 */
  changes_since: { version: string; changes: string }[]
}

export interface SkillSummary extends SkillInstallState {
  name: string
  description: string
  owner: string
  latest: string | null
  needs_canon: boolean
  updated_at: string
}

export interface SkillFile {
  path: string
  size: number
  sha256: string
}
export interface SkillFinding {
  path: string
  line: number
  rule: string
  masked: string
}
export interface SkillStripped {
  path: string
  reason: string
}

export interface SkillVersionRow {
  id: number
  version: string | null
  status: SkillVersionStatus
  changes: string
  uploaded_by: string
  uploaded_at: string
  listed_at: string | null
  review_note: string | null
  yank_note: string | null
  /** 只给负责人与 admin。 */
  installs?: number
}

export interface MySkillVersion {
  id: number
  skill: string
  version: string | null
  status: SkillVersionStatus
  uploaded_at: string
  /** 只有草稿有。 */
  expires_at: string | null
  review_note: string | null
  yank_note: string | null
}

export interface PendingSkillVersion {
  id: number
  skill: string
  version: string
  uploaded_by: string
  uploaded_at: string
  findings: number
}

export interface SkillCounts {
  enabled: boolean
  updates: number
  pending_review: number
}

export interface SkillsPayload {
  items: SkillSummary[]
  mine: MySkillVersion[]
  /** 非 admin 恒为 []。 */
  pending: PendingSkillVersion[]
  /** 有一枚没吊销的 token 在过去 14 天里用过。 */
  connected_hint: boolean
  counts: SkillCounts
}

export interface SkillDetail {
  name: string
  owner: string
  description: string
  /** 只给 admin；别人是 []。 */
  roles: string[]
  status: 'active' | 'archived'
  latest: string | null
  needs_canon: boolean
  /** 下面 card / skill_md_html / files 取自哪个版本：最新上架版；没有时负责人与 admin 取最新一个非草稿版本。 */
  shown_version: string | null
  card: SkillCard | null
  skill_md_html: string
  files: SkillFile[]
  /** 普通人只有 listed；负责人与 admin 是除 draft / expired 外的全部；按版本号倒序。 */
  versions: SkillVersionRow[]
  install: SkillInstallState
  can_manage: boolean
}

export interface SkillVersionDetail {
  id: number
  skill: string
  version: string
  status: SkillVersionStatus
  uploaded_by: string
  uploaded_at: string
  card: SkillCard
  skill_md_html: string
  files: SkillFile[]
  /** 只给负责人与 admin，别人 null。 */
  stripped: SkillStripped[] | null
  findings: SkillFinding[] | null
  package_sha256: string
  package_size: number
  reviewed_by: string | null
  review_note: string | null
  yank_note: string | null
  /** 和哪个版本比：比它低的已上架版本里最大的；没有是 null（全算新增）。 */
  against: string | null
  changed: { added: string[]; modified: string[]; removed: string[] }
}

export interface SkillDraft {
  id: number
  skill: string
  status: 'draft'
  is_new_skill: boolean
  files: SkillFile[]
  stripped: SkillStripped[]
  findings: SkillFinding[]
  findings_ack: boolean
  card: SkillCard
  suggested_version: string
  total_bytes: number
  expires_at: string
  /** 技能当前的可见角色（admin 可改）。 */
  roles: string[]
}

export interface SkillFileContent {
  path: string
  size: number
  sha256: string
  text: string | null
  binary: boolean
  too_large: boolean
}

/** unified diff 文本，DiffView 直接吃。 */
export interface SkillDiff {
  against: string | null
  diff: string
}

export interface SkillPrompt {
  prompt: string
  expires_at: string
  items: { name: string; version: string; sha256: string }[]
}

// ── 系统设置 ──
export type SettingsGroupKey = 'llm' | 'bots' | 'lark_login' | 'lark_group' | 'notify' | 'misc'
/** string[] 是「角色多选」字段（Lark 登录的默认角色）的值。 */
export type SettingsValue = string | number | boolean | string[]

/** 一组设置的脱敏视图：密钥只有「有没有」，没有别的。 */
export interface SettingsGroup {
  key: SettingsGroupKey
  source: 'db' | 'env' | 'none'
  state: 'ok' | 'unreadable'
  /** source 不是 db 时为 null；带 +08:00 的 ISO 串。 */
  updated_at: string | null
  updated_by: string | null
  env_present: boolean
  /** 这一组的全部非密钥字段，当前生效的值。 */
  values: Record<string, SettingsValue>
  /** 这一组的全部密钥字段：有没有。 */
  secrets: Record<string, boolean>
}

/** groups 固定六项：llm、bots（机器人问答）、lark_login（Lark 登录）、lark_group（通知机器人）、notify、misc。 */
export interface SettingsPayload {
  secret_store: boolean
  groups: SettingsGroup[]
  /** 可选角色（不含 admin）：「角色多选」字段的选项。 */
  roles?: string[]
  /** Lark 登录卡片要的附加信息：回调地址、生效与否、缺什么、只能用 Lark 登录（没有密码）的账号数。 */
  lark_login?: { callback_url: string | null; effective: boolean; missing: string[]; passwordless: number }
}

export interface SettingsBody {
  /** PUT 必给全；测试接口不给 = 试当前生效的。 */
  values?: Record<string, SettingsValue>
  /** 不带 / null = 沿用；'' = 清掉；非空 = 换。 */
  secrets?: Record<string, string | null>
}

export interface SettingsTestOk {
  ok: true
  model?: string
  ms?: number
}

/** 测试接口 502 的 detail。 */
export interface SettingsTestFailure {
  kind: 'auth' | 'rejected' | 'unreachable' | 'timeout' | 'other'
  status: number | null
  reason: string
}

// ── Lark / 飞书机器人（后端 web/api/bots.py） ──
/** 一个机器人现在的连接状态：off = 运行时没起；disabled = 被停用。 */
export interface BotStatus {
  state: 'off' | 'disabled' | 'connecting' | 'connected' | 'error'
  reason: string
  /** 带 +08:00 的 ISO 串；没有（还没连上过）时为 null。 */
  since: string | null
}

export interface BotItem {
  id: number
  name: string
  platform: 'lark' | 'feishu'
  app_id: string
  /** Secret 只以密文存在库里，接口永远只说「有」。 */
  has_secret: true
  roles: string[]
  /** dead_roles ⊆ roles：role 表里已经没有的。 */
  dead_roles: string[]
  enabled: boolean
  group_enabled: boolean
  link_sources: boolean
  /** 上下文存库：勾了，对话上下文加密存进库、重启后接着聊；没勾只在内存里。 */
  keep_context: boolean
  /** 闲置多久算新会话（分钟，5 到 10080）。 */
  idle_minutes: number
  /** 帮助文案正文；'' = 用默认（BotsPayload.help_default）。 */
  help_text: string
  /** 补充提示词；'' = 没有。 */
  extra_prompt: string
  status: BotStatus
  visible_docs: number
  pending_chats: number
}

export interface BotsPayload {
  state: {
    enabled: boolean
    runnable: boolean
    /** 「机器人问答」开关开着没有（系统设置里那一组）；老后端没有这个键。 */
    switch_on?: boolean
    missing: string[]
    secret_store: boolean
    writeback: boolean
  }
  bots: BotItem[]
  /** 帮助文案留空时机器人用的默认正文（后台拿它当占位符）；老后端没有这个键。 */
  help_default?: string
}

export interface BotCreate {
  name: string
  platform: 'lark' | 'feishu'
  app_id: string
  app_secret: string
  roles: string[]
  group_enabled?: boolean
  link_sources?: boolean
  keep_context?: boolean
  idle_minutes?: number
  help_text?: string
  extra_prompt?: string
}

/** 名称、平台、App ID 建好后没有改的入口；带上它们后端回 422。 */
export interface BotUpdate {
  roles?: string[]
  enabled?: boolean
  group_enabled?: boolean
  link_sources?: boolean
  keep_context?: boolean
  idle_minutes?: number
  help_text?: string
  extra_prompt?: string
  app_secret?: string
}

export interface BotUser {
  open_id: string
  name: string
  asks: number
  reports: number
  first_at: string
  last_at: string
}

/** 群名单的一行：待开通的在前，各自按最近一次被 @ 倒序。 */
export interface BotChat {
  chat_id: string
  name: string
  status: 'pending' | 'allowed'
  asked_by: string
  first_at: string
  last_at: string
}
