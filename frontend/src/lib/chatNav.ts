/**
 * 聊天界面的几处纯逻辑：贴底判定、翻发送历史、找回复的位置。
 *
 * 都拆出来是因为它们各有一个容易写错的边界，而组件里没法单独测这些边界。
 */

/** 离底多近算「贴着底」。一行多一点——留点余量，不然浏览器的小数像素会让它一直判 false。 */
export const BOTTOM_SLACK = 80

export interface Scrollable {
  scrollTop: number
  scrollHeight: number
  clientHeight: number
}

/**
 * 用户现在是不是贴在底部。
 *
 * 自动滚动只在这为真时才跟随——否则用户往上翻着看，新内容会一次次把他拽回去，
 * 那比不自动滚还烦。
 */
export function isNearBottom(el: Scrollable | null, slack = BOTTOM_SLACK): boolean {
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight <= slack
}

/**
 * 发送历史的游标（输入框里按 ↑ / ↓ 翻）。
 *
 * 两个边界：翻之前**当前草稿要存下来**，一路 ↓ 回到底要能拿回它；
 * 已经在最老一条上继续 ↑ 就停住，不该绕回最新的。
 */
export class DraftHistory {
  /** null = 没在翻，输入框里是用户自己的草稿 */
  private index: number | null = null
  private draft = ''

  constructor(private entries: string[] = []) {}

  /** 用最新的发送记录换掉整份历史（顺序：老 → 新）。 */
  load(entries: string[]): void {
    this.entries = entries
    this.reset()
  }

  get browsing(): boolean {
    return this.index !== null
  }

  /** 往老里翻。返回要填进输入框的文本；没得翻就返回 null（让按键照常走）。 */
  up(current: string): string | null {
    if (!this.entries.length) return null
    if (this.index === null) {
      this.draft = current
      this.index = this.entries.length - 1
      return this.entries[this.index]
    }
    if (this.index === 0) return null
    this.index -= 1
    return this.entries[this.index]
  }

  /** 往新里翻。翻过最新一条就把草稿还回来。 */
  down(): string | null {
    if (this.index === null) return null
    if (this.index >= this.entries.length - 1) {
      this.index = null
      return this.draft
    }
    this.index += 1
    return this.entries[this.index]
  }

  /** 发出去了、或者按了 Esc：回到「没在翻」的状态。 */
  reset(): void {
    this.index = null
    this.draft = ''
  }
}

/**
 * 「上一条 / 下一条回复」的游标。
 *
 * **按序号走，不按滚动位置推。** 第一版是拿当前 scrollTop 去比锚点位置算出来的，
 * 有两个治不好的毛病：跳过去时为了留白会减掉十几像素，于是刚落脚的那一条仍然
 * 算在「下方」，「下一条」就跳回自己、看着像没反应；而且滚动是平滑动画，
 * 连点两下时 scrollTop 还没走到位，第二下的基准就是错的。
 *
 * 记一个序号就没有这些问题：`null` 表示「在底部，没在翻」。
 */
export class ReplyCursor {
  private index: number | null = null

  constructor(private count = 0) {}

  /** 回复条数变了（又答了一轮）就回到底部那个状态。 */
  sync(count: number): void {
    if (count !== this.count) {
      this.count = count
      this.index = null
    }
  }

  /** 用户自己滚回底部了，游标也跟着松开。 */
  release(): void {
    this.index = null
  }

  get current(): number | null {
    return this.index
  }

  get canPrev(): boolean {
    return this.count > 0 && this.index !== 0
  }

  get canNext(): boolean {
    return this.index !== null
  }

  /** 往上一条。返回要滚到第几条；没得走返回 null。 */
  prev(): number | null {
    if (!this.canPrev) return null
    this.index = this.index === null ? this.count - 1 : this.index - 1
    return this.index
  }

  /**
   * 往下一条。走过最后一条就回到底部——返回 `'bottom'`，
   * 因为「最后一条回复的开头」和「整段的底部」不是一回事，
   * 后者才是人点到头时想去的地方。
   */
  next(): number | 'bottom' | null {
    if (this.index === null) return null
    if (this.index >= this.count - 1) {
      this.index = null
      return 'bottom'
    }
    this.index += 1
    return this.index
  }
}
