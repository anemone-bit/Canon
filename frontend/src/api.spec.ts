import { afterEach, describe, expect, it, vi } from 'vitest'

import { ApiError, NotFound, OFFLINE_MESSAGE, Unauthorized, api, setUnauthorizedHandler } from './api'

function reply(status: number, body: unknown, type = 'application/json') {
  return new Response(status === 204 ? null : JSON.stringify(body), {
    status,
    headers: { 'content-type': type },
  })
}

afterEach(() => {
  vi.unstubAllGlobals()
  setUnauthorizedHandler(() => {})
})

describe('API 客户端的状态码语义', () => {
  it('401 抛 Unauthorized 并通知外层去跳登录页', async () => {
    const notified = vi.fn()
    setUnauthorizedHandler(notified)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(401, { detail: '需要登录' })))

    await expect(api.home()).rejects.toBeInstanceOf(Unauthorized)
    expect(notified).toHaveBeenCalledOnce()
  })

  it('404 抛 NotFound——「看不到」与「不存在」在这里是同一件事', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(404, { detail: 'not found' })))
    await expect(api.doc('program/databases-秘密')).rejects.toBeInstanceOf(NotFound)
  })

  it('422 把后端给的 reason 原样带出来，别翻译成「加载失败」', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(reply(422, { detail: { reason: '文件名里不许带版本号' } })),
    )
    await expect(api.propose({})).rejects.toMatchObject({
      status: 422,
      message: '文件名里不许带版本号',
    })
  })

  it('422 的 gate_report 要能拿到，不然审核意见无从显示', async () => {
    const gates = [{ gate: 'unique_filename', ok: false, level: 'error', message: '重名' }]
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(reply(422, { detail: { reason: '重名', gate_report: gates } })),
    )
    await api.propose({}).catch((err: ApiError) => {
      expect((err.detail as { gate_report: unknown }).gate_report).toEqual(gates)
    })
    expect.hasAssertions()
  })

  it('204 不当成 JSON 去解析', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(null, { status: 204 })))
    await expect(api.logout()).resolves.toBeUndefined()
  })
})

describe('URL 拼装', () => {
  it('basename 里的中文与斜杠逐段编码，不把结构编没了', async () => {
    const fetcher = vi.fn().mockResolvedValue(reply(200, {}))
    vi.stubGlobal('fetch', fetcher)
    await api.doc('program/apis/crm-库表结构')
    const url = fetcher.mock.calls[0][0] as string
    expect(url.startsWith('/api/doc/program/apis/')).toBe(true)
    expect(url).toContain(encodeURIComponent('crm-库表结构'))
  })

  it('空筛选项不进 query string', async () => {
    const fetcher = vi.fn().mockResolvedValue(reply(200, {}))
    vi.stubGlobal('fetch', fetcher)
    await api.search({ q: '付款', service: '', zone: ['llm', 'requirements'] })
    const url = fetcher.mock.calls[0][0] as string
    expect(url).not.toContain('service=')
    expect(url).toContain('zone=llm')
    expect(url).toContain('zone=requirements')
  })
})

describe('自助 MCP token', () => {
  it('签发走 POST /api/tokens：备注 + 写开关，默认只读', async () => {
    const fetcher = vi.fn().mockResolvedValue(reply(201, { secret: 's', tokens: [], max: 5, remaining: 4 }))
    vi.stubGlobal('fetch', fetcher)
    await api.issueMyToken('claude-code')
    await api.issueMyToken('写库用', true)
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/tokens')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({ name: 'claude-code', can_write: false })
    expect(JSON.parse(String((fetcher.mock.calls[1] as [string, RequestInit])[1].body))).toEqual({
      name: '写库用',
      can_write: true,
    })
  })

  it('吊销走自助路径而不是 /api/admin/tokens', async () => {
    const fetcher = vi.fn().mockResolvedValue(new Response(null, { status: 204 }))
    vi.stubGlobal('fetch', fetcher)
    await api.revokeMyToken('abc123')
    const [url, init] = fetcher.mock.calls[0] as [string, RequestInit]
    expect(url).toBe('/api/tokens/abc123')
    expect(url).not.toContain('admin')
    expect(init.method).toBe('DELETE')
  })

  it('满额的 409 带着后端的说法抛出来，不吞成「签发失败」', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(409, { detail: '最多只能有 5 个有效 token，先吊销一个再签发' })))
    await expect(api.issueMyToken('x')).rejects.toMatchObject({
      status: 409,
      message: '最多只能有 5 个有效 token，先吊销一个再签发',
    })
  })
})

describe('导航接口的 URL 形状', () => {
  it('nav 不再带 expand 参数', async () => {
    const seen: string[] = []
    vi.stubGlobal('fetch', async (url: string) => {
      seen.push(url)
      return reply(200, { docs: [] })
    })
    await api.nav()
    expect(seen).toEqual(['/api/nav'])
  })

  it('dir 把目录放进查询参数，不放进路径（根级的 "." 在路径里会被折叠）', async () => {
    const seen: string[] = []
    vi.stubGlobal('fetch', async (url: string) => {
      seen.push(url)
      return reply(200, { dir: '.', docs: [] })
    })
    await api.dir('.')
    expect(seen).toEqual(['/api/dir?path=.'])
  })
})

describe('连不上服务器', () => {
  it('fetch 抛 TypeError（浏览器写「Failed to fetch」）：换成中文的 ApiError(0)，出错条不再是英文', async () => {
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    const err = await api.home().catch((e: unknown) => e)
    expect(err).toBeInstanceOf(ApiError)
    expect(err).toMatchObject({ status: 0, message: OFFLINE_MESSAGE })
  })

  it('主动取消（AbortError）原样抛出去：调用方认它，不当成断网', async () => {
    const aborted = new DOMException('The user aborted a request.', 'AbortError')
    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(aborted))
    await expect(api.home()).rejects.toBe(aborted)
  })
})

describe('写回的端点', () => {
  function capture() {
    const fetcher = vi.fn().mockResolvedValue(reply(200, {}))
    vi.stubGlobal('fetch', fetcher)
    return () => fetcher.mock.calls.map(([url, init]) => [url as string, init as RequestInit] as const)
  }

  it('贡献的动作：POST /api/contributions/{id}/<动作>，请求体原样', async () => {
    const calls = capture()
    await api.contributionAct(57, 'reject', { note: '核实后库里是对的' })
    await api.contributionAct(57, 'claim')
    const [[url, init], [url2, init2]] = calls()
    expect(url).toBe('/api/contributions/57/reject')
    expect(init.method).toBe('POST')
    expect(JSON.parse(String(init.body))).toEqual({ note: '核实后库里是对的' })
    expect(url2).toBe('/api/contributions/57/claim')
    expect(JSON.parse(String(init2.body))).toEqual({})
  })

  it('列表按 view 取；提交贡献走 POST /api/contributions', async () => {
    const calls = capture()
    await api.contributions('todo')
    await api.contribute({ type: 'error', description: '状态写错了', basename: 'crm-Foo' })
    const [[url], [url2, init2]] = calls()
    expect(url).toBe('/api/contributions?view=todo')
    expect(url2).toBe('/api/contributions')
    expect(init2.method).toBe('POST')
    expect(JSON.parse(String(init2.body))).toEqual({ type: 'error', description: '状态写错了', basename: 'crm-Foo' })
  })

  it('文档的附属端点：basename 逐段编码；修改历史的 sha 单独一段', async () => {
    const calls = capture()
    await api.docContributions('crm-业务与数据流转')
    await api.docRaw('crm-业务与数据流转')
    await api.docHistory('crm-业务与数据流转')
    await api.docHistoryDiff('crm-业务与数据流转', '3f9c21a')
    const enc = encodeURIComponent('crm-业务与数据流转')
    expect(calls().map(([url]) => url)).toEqual([
      `/api/doc/${enc}/contributions`,
      `/api/doc/${enc}/raw`,
      `/api/doc/${enc}/history`,
      `/api/doc/${enc}/history/3f9c21a`,
    ])
  })

  it('一键接入与管理员代签都带写开关', async () => {
    const calls = capture()
    await api.quickstartToken(true)
    await api.issueToken('lisi', 'ci')
    const [[url, init], [url2, init2]] = calls()
    expect(url).toBe('/api/tokens/quickstart')
    expect(JSON.parse(String(init.body))).toEqual({ can_write: true })
    expect(url2).toBe('/api/admin/users/lisi/tokens')
    expect(JSON.parse(String(init2.body))).toEqual({ name: 'ci', can_write: false })
  })

  it('可写范围：PUT /api/admin/roles/{role}/write-scopes，{rules}；写回状态 GET /api/admin/writeback', async () => {
    const calls = capture()
    await api.setRoleWriteScopes('dev', [{ prefix: 'llm', allow: true }])
    await api.adminWriteback()
    const [[url, init], [url2]] = calls()
    expect(url).toBe('/api/admin/roles/dev/write-scopes')
    expect(init.method).toBe('PUT')
    expect(JSON.parse(String(init.body))).toEqual({ rules: [{ prefix: 'llm', allow: true }] })
    expect(url2).toBe('/api/admin/writeback')
  })

  it('通知机器人测试 POST /api/admin/notify/test，没有请求体', async () => {
    const calls = capture()
    await api.testNotify()
    const [[url, init]] = calls()
    expect([url, init.method, init.body]).toEqual(['/api/admin/notify/test', 'POST', undefined])
  })

  it('提案：审核台的列表 scope=review；单份提案 GET /api/proposals/{id}', async () => {
    const calls = capture()
    await api.proposals('review')
    await api.proposal(12)
    expect(calls().map(([url]) => url)).toEqual(['/api/proposals?scope=review', '/api/proposals/12'])
  })

  it('目录树：不给 kind 照旧；可写范围那一棵带 role 与 kind=write', async () => {
    const calls = capture()
    await api.adminScopesTree()
    await api.adminScopesTree('admin', 'write')
    expect(calls().map(([url]) => url)).toEqual(['/api/admin/scopes/tree', '/api/admin/scopes/tree?role=admin&kind=write'])
  })

  it('审计流水：URLSearchParams 原样接在 /api/admin/audit 后面；没有参数就不带问号；facets、使用看板各一条', async () => {
    const calls = capture()
    await api.adminAudit(new URLSearchParams())
    await api.adminAudit(new URLSearchParams({ actor: 'zhangsan', before: '57' }))
    await api.adminAuditFacets()
    await api.adminUsage(7)
    expect(calls().map(([url]) => url)).toEqual([
      '/api/admin/audit',
      '/api/admin/audit?actor=zhangsan&before=57',
      '/api/admin/audit/facets',
      '/api/admin/usage?days=7',
    ])
  })

  it('知识缺口：清单带 status 与 all=1（不勾「显示全部」就不带 all）；四个动作各自的方法与请求体；断链聚合与用户报的缺失两条读', async () => {
    const calls = capture()
    await api.adminGaps('open')
    await api.adminGaps('dismissed', true)
    await api.gapDismiss(3, '别的系统的词')
    await api.gapTrack(3, 12)
    await api.gapDelete(3)
    await api.gapsClearResolved()
    await api.missingTargets()
    await api.missingReports()
    const seen = calls()
    expect(seen.map(([url, init]) => `${init.method ?? 'GET'} ${url}`)).toEqual([
      'GET /api/admin/gaps?status=open',
      'GET /api/admin/gaps?status=dismissed&all=1',
      'POST /api/admin/gaps/3/dismiss',
      'POST /api/admin/gaps/3/track',
      'DELETE /api/admin/gaps/3',
      'POST /api/admin/gaps/clear-resolved',
      'GET /api/health/missing-targets',
      'GET /api/health/missing-reports',
    ])
    expect(JSON.parse(String(seen[2][1].body))).toEqual({ note: '别的系统的词' })
    expect(JSON.parse(String(seen[3][1].body))).toEqual({ contribution_id: 12 })
  })

  it('管理后台用只读 token 改东西的 403：detail 是字符串，原话带出来', async () => {
    const said = '正在用只读 token：管理后台只能查看，改动要用网页登录或可写 token'
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(403, { detail: said })))
    await expect(api.setRoleWriteScopes('dev', [])).rejects.toMatchObject({ status: 403, message: said })
  })
})

describe('技能区接口', () => {
  function capture(status = 200, body: unknown = {}) {
    const fetcher = vi.fn().mockResolvedValue(reply(status, body))
    vi.stubGlobal('fetch', fetcher)
    return () => fetcher.mock.calls.map(([url, init]) => [url as string, init as RequestInit] as const)
  }

  it('读：技能名、版本、文件路径逐段编码；差异的 against 空着不进查询串', async () => {
    const calls = capture()
    await api.skills()
    await api.skill('fm kb')
    await api.skillVersion('my-kb', '1.2.0')
    await api.skillFile('my-kb', '1.2.0', 'scripts/中文 文件.py')
    await api.skillDiff('my-kb', '1.2.0')
    await api.skillDiff('my-kb', '1.2.0', '1.1.0')
    expect(calls().map(([url]) => url)).toEqual([
      '/api/skills',
      '/api/skills/fm%20kb',
      '/api/skills/my-kb/1.2.0',
      `/api/skills/my-kb/1.2.0/file?${new URLSearchParams({ path: 'scripts/中文 文件.py' })}`,
      '/api/skills/my-kb/1.2.0/diff',
      '/api/skills/my-kb/1.2.0/diff?against=1.1.0',
    ])
  })

  it('草稿：上传走 POST /uploads、不设 Content-Type（让浏览器带 boundary）；改、提交、丢弃各走各的方法', async () => {
    const calls = capture()
    const form = new FormData()
    form.append('file', new File(['x'], 'a.zip'))
    await api.uploadSkill(form)
    await api.skillDraft(7)
    await api.updateSkillDraft(7, { version: '1.0.1', findings_ack: true })
    await api.submitSkillDraft(7)
    await api.discardSkillDraft(7)
    const [[u1, i1], [u2], [u3, i3], [u4, i4], [u5, i5]] = calls()
    expect([u1, i1.method]).toEqual(['/api/skills/uploads', 'POST'])
    expect(i1.body).toBe(form)
    const headers = i1.headers as Record<string, string>
    expect(headers.Accept).toBe('application/json')
    expect(Object.keys(headers).map((k) => k.toLowerCase())).not.toContain('content-type')
    expect(u2).toBe('/api/skills/uploads/7')
    expect([u3, i3.method, JSON.parse(String(i3.body))]).toEqual([
      '/api/skills/uploads/7',
      'PUT',
      { version: '1.0.1', findings_ack: true },
    ])
    expect([u4, i4.method]).toEqual(['/api/skills/uploads/7/submit', 'POST'])
    expect([u5, i5.method]).toEqual(['/api/skills/uploads/7', 'DELETE'])
  })

  it('JSON 请求仍带 Content-Type', async () => {
    const calls = capture()
    await api.reviewSkill('my-kb', '1.2.0', 'reject', '缺说明')
    const [[url, init]] = calls()
    expect(url).toBe('/api/skills/my-kb/1.2.0/review')
    expect((init.headers as Record<string, string>)['Content-Type']).toBe('application/json')
    expect(JSON.parse(String(init.body))).toEqual({ decision: 'reject', note: '缺说明' })
  })

  it('撤回版本、改设置、签安装提示词的路径与请求体', async () => {
    const calls = capture()
    await api.yankSkill('my-kb', '1.2.0', '有 bug')
    await api.updateSkill('my-kb', { status: 'archived' })
    await api.skillInstallPrompt([{ name: 'my-kb' }, { name: 'tracker', version: '1.0.0' }], true)
    const [[u1, i1], [u2, i2], [u3, i3]] = calls()
    expect([u1, i1.method, JSON.parse(String(i1.body))]).toEqual([
      '/api/skills/my-kb/1.2.0/yank',
      'POST',
      { note: '有 bug' },
    ])
    expect([u2, i2.method, JSON.parse(String(i2.body))]).toEqual(['/api/skills/my-kb', 'PUT', { status: 'archived' }])
    expect([u3, i3.method, JSON.parse(String(i3.body))]).toEqual([
      '/api/skills/install-prompt',
      'POST',
      { items: [{ name: 'my-kb' }, { name: 'tracker', version: '1.0.0' }], with_connect: true },
    ])
  })

  it('上传的错误处理与 JSON 请求一致：401 跳登录、404 不存在、422 带 reason、断网换中文', async () => {
    const form = new FormData()
    const notified = vi.fn()
    setUnauthorizedHandler(notified)
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(401, { detail: '需要登录' })))
    await expect(api.uploadSkill(form)).rejects.toBeInstanceOf(Unauthorized)
    expect(notified).toHaveBeenCalledOnce()

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(404, { detail: 'x' })))
    await expect(api.uploadSkill(form)).rejects.toBeInstanceOf(NotFound)

    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(reply(422, { detail: { reason: '包里没有 SKILL.md', problems: ['缺 SKILL.md'] } })),
    )
    await expect(api.uploadSkill(form)).rejects.toMatchObject({
      status: 422,
      message: '包里没有 SKILL.md',
      detail: { problems: ['缺 SKILL.md'] },
    })

    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(reply(413, { detail: '上传的内容太大' })))
    await expect(api.uploadSkill(form)).rejects.toMatchObject({ status: 413, message: '上传的内容太大' })

    vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
    await expect(api.uploadSkill(form)).rejects.toMatchObject({ status: 0, message: OFFLINE_MESSAGE })
  })
})

describe('Lark 登录的接口', () => {
  function stub(status: number, body: unknown) {
    const fetcher = vi.fn().mockResolvedValue(reply(status, body))
    vi.stubGlobal('fetch', fetcher)
    return () => fetcher.mock.calls.map(([url, init]) => [url as string, init as RequestInit] as const)
  }
  const bodyOf = (init: RequestInit) => JSON.parse(String(init.body))

  it('authMethods：GET /api/auth/methods，pending 原样带出（clash 的大小写不动）', async () => {
    const calls = stub(200, { password: true, lark: true, self_provision: true, pending: { name: '张三', clash: 'Henry', can_provision: true } })
    const methods = await api.authMethods()
    expect(calls()[0][0]).toBe('/api/auth/methods')
    expect(methods.pending?.clash).toBe('Henry')
  })

  it('dropLarkPending / larkUnbindMe 是 DELETE（204 不读响应体）', async () => {
    const calls = stub(204, null)
    await api.dropLarkPending()
    await api.larkUnbindMe()
    expect(calls().map(([url, init]) => [url, init.method])).toEqual([
      ['/api/auth/lark/pending', 'DELETE'],
      ['/api/auth/lark/binding', 'DELETE'],
    ])
  })

  it('larkProvision：POST、不带请求体，回会话', async () => {
    const calls = stub(200, { user_id: 'henry-2' })
    const session = await api.larkProvision()
    const [url, init] = calls()[0]
    expect([url, init.method, init.body]).toEqual(['/api/auth/lark/provision', 'POST', undefined])
    expect(session.user_id).toBe('henry-2')
  })

  it('larkBind / larkMove 的请求体', async () => {
    const calls = stub(200, { lark_bind: 'bound', name: '张三' })
    await api.larkBind('pw')
    await api.larkMove('henry', 'pw2')
    const [bind, move] = calls()
    expect(bind[0]).toBe('/api/auth/lark/bind')
    expect(bodyOf(bind[1])).toEqual({ password: 'pw' })
    expect(move[0]).toBe('/api/auth/lark/move')
    expect(bodyOf(move[1])).toEqual({ username: 'henry', password: 'pw2' })
  })

  it('已登录时密码错是 403，不是 401：不会触发全局踢登录页', async () => {
    const notified = vi.fn()
    setUnauthorizedHandler(notified)
    stub(403, { detail: '密码不对' })
    await expect(api.larkBind('bad')).rejects.toMatchObject({ status: 403, message: '密码不对' })
    expect(notified).not.toHaveBeenCalled()
  })

  it('setPassword 只在 unbindLark 为真时才带 unbind_lark（原来的请求体不变）', async () => {
    const calls = stub(200, { username: 'henry', secret: 's', secret_kind: 'password', sessions_revoked: 1 })
    await api.setPassword('henry', 'new')
    await api.setPassword('henry', 'new', false)
    await api.setPassword('henry', 'new', true)
    const [plain, explicitFalse, unbind] = calls()
    expect(plain[0]).toBe('/api/admin/users/henry/password')
    expect(bodyOf(plain[1])).toEqual({ password: 'new' })
    expect(bodyOf(explicitFalse[1])).toEqual({ password: 'new' })
    expect(bodyOf(unbind[1])).toEqual({ password: 'new', unbind_lark: true })
  })

  it('adminUnbindLark：DELETE /api/admin/users/{u}/lark', async () => {
    const calls = stub(200, { username: 'henry', unbound: true })
    await api.adminUnbindLark('henry')
    expect(calls()[0][0]).toBe('/api/admin/users/henry/lark')
    expect(calls()[0][1].method).toBe('DELETE')
  })
})
