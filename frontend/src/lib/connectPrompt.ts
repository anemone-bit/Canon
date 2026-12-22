/**
 * 「一键接入」复制出去的那段提示词。
 *
 * 它要同时干三件事，缺一件人就得回来问：
 *
 * 1. **把 MCP 装上**——两种客户端各给一条能直接执行的命令 / 一段能直接粘的配置；
 * 2. **让 agent 立刻自检**——装完先跑一次 `whoami` 与 `get_index`，通不通、能写哪里当场知道，
 *    而不是等到第一次真用的时候才发现 token 错了；
 * 3. **把用法约定交代清楚**——这套工具有几个反直觉的地方（正文要按小节取、
 *    接口和库表有专用工具、provenance 得看、写库分三条路），不说的话 agent 一定会用错。
 *
 * 站点配了配套技能时，服务端给出 `skill_install`，那一节放在最后；没给就没有。
 *
 * 写库的口径是 MCP INSTRUCTIONS 那一套（先 whoami；有写权限 write_kb，没有
 * submit_contribution，删除移动 propose_edit）；末尾按这枚 token 只读 / 可写各说一句。
 *
 * 纯函数，没有副作用，方便单测——这段文本是要被人原样粘到别处执行的，
 * 拼错一个引号就白搭。
 */

export interface ConnectOptions {
  /** 站点根，如 `http://127.0.0.1:8765`。用浏览器地址栏里的那个，别自己猜。 */
  origin: string
  /** 明文 token。只有签发那一刻拿得到。 */
  token: string
  /** 当前用户，写进提示词只是让人回头能认出这段是谁的。 */
  user?: string
  /** 这枚 token 可不可写。 */
  canWrite?: boolean
  /**
   * 配套技能的整段安装提示词（服务端 quickstart 的 `skill_install`）。非空时在末尾加
   * 「装配套技能」，正文原样放进去；空就没有这一节。
   */
  skillInstall?: string | null
}

/** MCP endpoint 带尾斜杠：Starlette 的 Mount 不匹配裸 `/mcp`。 */
export function mcpEndpoint(origin: string): string {
  return `${origin.replace(/\/+$/, '')}/mcp/`
}

export function connectPrompt({ origin, token, user, canWrite = false, skillInstall }: ConnectOptions): string {
  const url = mcpEndpoint(origin)
  const sections: Array<[string, string]> = []

  sections.push([
    '接入',
    `Claude Code —— 执行：

    claude mcp add --transport http canon ${url} --header "Authorization: Bearer ${token}"

Codex / 其它客户端 —— 写进配置：

    {
      "mcpServers": {
        "canon": {
          "type": "http",
          "url": "${url}",
          "headers": { "Authorization": "Bearer ${token}" }
        }
      }
    }`,
  ])

  sections.push([
    '接完先自检',
    `先调用一次 \`whoami\`，把我的身份、这枚 token 能不能写、能写哪些目录、有几条待审报给我；
再调用一次 \`get_index\`，把文档总数、分区分布、索引 commit 报给我。
报不出来就是没接上，别往下走。`,
  ])

  sections.push([
    '用法约定（这几条不看一定会用错）',
    `- 先 \`get_index()\` 看全貌，或 \`get_service_facts(service)\` 拿服务事实档案；
- 要接口契约用 \`find_api\`，要库表用 \`find_table\`——**别用全文搜找这两类**；
- \`search_kb\` 只回摘要与路径，每条带 \`bytes\`（整篇多大）。正文用 \`get_doc\` 取：
  小文档 \`get_doc(basename)\` 拿整篇；大文档它只回 \`outline\` 不回正文
  （\`body_omitted: true\`），照 outline 里的标题再发一次
  \`get_doc(basename, section=…)\` 就行，每条的 \`bytes\` 就是那一节多大。
  **section 取到的是整章**，父级标题连子小节一起回来，不用逐个子标题分开取；
  已经知道要往哪一篇里钻，就 \`search_kb(..., outline=True)\` 连目录一起拿；
- 每个返回都带 provenance，引用前看它：\`verified=false\` 是没核实过的材料，
  引用时必须说明；\`stale=true\` 是超过 90 天没有核对过，先核实再用；
- 检索不到就说检索不到，**不要编**。也要知道：你看到的范围由这枚 token 背后
  那个人的角色决定，搜不到不等于库里没有，别替他下这个结论；
- 往知识库里写：先 \`whoami\` 看自己能写哪里。有写权限用 \`write_kb\`（先 \`get_doc(basename, raw=True)\`
  拿原文和 \`version\`，优先用 \`replacements\` 精确替换，别整篇重写）；没有写权限就用 \`submit_contribution\`
  说清「哪里不对」，由能写这个目录的人审；删除、移动用 \`propose_edit\`，要另一位写权限者审；
- 装了这个库的配套技能，就按技能里的流程走；`,
  ])

  const whose = user ? ` \`${user}\` ` : '我的'
  const access = canWrite
    ? '这枚 token **可写**：在我有写权限的目录里能直接改库，每一次改动都记在 git 里、署我的名字。'
    : '这枚 token 是**只读**的：能检索、能反馈问题，改不了库。要写库请到网页 /tokens 签一枚勾了「允许写入」的 token（或者在一键接入里勾上），再重新接一次。'
  sections.push([
    '关于这枚 token',
    `它绑的是${whose}账号，能看到的东西和我登录后看到的一模一样，
不多一分。${access}
别把它写进会提交的文件里，也别贴到公开的地方。`,
  ])

  // 从技能区装：排在最后，agent 先把 MCP 接上、自检过，再按这一节装技能（它自带下载票与更新步骤）。
  if (skillInstall) sections.push(['装配套技能', skillInstall])

  const body = sections.map(([title, text], i) => `## ${i + 1}. ${title}\n\n${text}`).join('\n\n')
  return `请把 Canon 知识库作为 MCP 服务接进来，然后确认能用。\n\n${body}\n`
}
