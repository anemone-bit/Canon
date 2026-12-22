import { OFFLINE_MESSAGE } from '../api'

/**
 * SSE 解析。
 *
 * 为什么不用 `EventSource`：它只能发 GET，带不了请求体，而 `/api/agent/ask`
 * 每次要把整段历史 POST 上去（历史在浏览器这边）。所以自己
 * 用 `fetch` + `ReadableStream` 读。
 *
 * 解析拆成纯函数 `parseSse`，因为**分片边界不在事件边界上**：一个 chunk 可能
 * 切在 `data: {"del` 中间。缓冲区的进位逻辑是这里唯一容易写错的地方，
 * 所以它得能单独测。
 */

export interface SseEvent {
  event: string
  data: unknown
}

export interface SseParse {
  events: SseEvent[]
  /** 没凑够一个完整事件的尾巴，留给下一片 */
  rest: string
}

/**
 * 从缓冲区里切出所有**完整**的事件（以空行结尾的块），剩下的原样退回。
 */
export function parseSse(buffer: string): SseParse {
  const events: SseEvent[] = []
  // \r\n 也要认：反代和某些运行时会改行尾
  const normalized = buffer.replace(/\r\n/g, '\n')
  const parts = normalized.split('\n\n')
  const rest = parts.pop() ?? ''

  for (const block of parts) {
    let name = 'message'
    const payload: string[] = []
    for (const line of block.split('\n')) {
      if (line.startsWith(':')) continue // 心跳注释
      if (line.startsWith('event:')) name = line.slice(6).trim()
      else if (line.startsWith('data:')) payload.push(line.slice(5).trim())
    }
    if (!payload.length) continue
    const raw = payload.join('\n')
    let data: unknown = raw
    try {
      data = JSON.parse(raw)
    } catch {
      // 服务端只发 JSON；发不出来的时候原样往上抛，界面至少能显示点东西
    }
    events.push({ event: name, data })
  }
  return { events, rest }
}

export interface StreamOptions {
  signal?: AbortSignal
}

/**
 * POST 一个 JSON，把回来的 SSE 一件一件吐出来。
 *
 * 非 2xx **不当成流**：那是 401（要跳登录）或 503（没配模型），应该抛出去让
 * 调用方按普通错误处理，而不是当成空流悄悄结束。
 */
export async function* streamSse(
  path: string,
  body: unknown,
  options: StreamOptions = {},
): AsyncGenerator<SseEvent> {
  let response: Response
  try {
    response = await fetch(path, {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
      body: JSON.stringify(body),
      signal: options.signal,
    })
  } catch (err) {
    // 连不上服务器：别把浏览器的英文「Failed to fetch」带进对话里。「停止」是 AbortError，原样抛。
    if (err instanceof TypeError) throw new SseError(0, OFFLINE_MESSAGE)
    throw err
  }

  if (!response.ok || !response.body) {
    let detail: unknown = null
    try {
      detail = (await response.json())?.detail
    } catch {
      detail = null
    }
    throw new SseError(response.status, typeof detail === 'string' ? detail : `请求失败（${response.status}）`)
  }

  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let buffer = ''
  try {
    for (;;) {
      let chunk: Awaited<ReturnType<typeof reader.read>>
      try {
        chunk = await reader.read()
      } catch (err) {
        // 流到一半断网：Chrome 抛 TypeError（「network error」），同样换成中文；「停止」是 AbortError，原样抛。
        if (err instanceof TypeError) throw new SseError(0, OFFLINE_MESSAGE)
        throw err
      }
      const { done, value } = chunk
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const parsed = parseSse(buffer)
      buffer = parsed.rest
      for (const event of parsed.events) yield event
    }
    // 流结束时缓冲里可能还剩最后一个没有尾随空行的事件
    const tail = parseSse(buffer + '\n\n')
    for (const event of tail.events) yield event
  } finally {
    reader.cancel().catch(() => {})
  }
}

export class SseError extends Error {
  constructor(
    readonly status: number,
    message: string,
  ) {
    super(message)
    this.name = 'SseError'
  }
}
