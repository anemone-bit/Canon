/**
 * 首页用到的纯逻辑：问候、概况那句话、短日期、千分位。
 *
 * 放在这里而不是组件里，是为了能单独测——时段的边界、索引时间缺失、千分位，
 * 挂载组件去测既慢又钉不准。
 */

/**
 * 按浏览器本地时钟：「下午好」是说给坐在屏幕前的人听的，不是说给服务器的。
 * 凌晨 0–5 点也说「晚上好」——这会儿还没睡的人，过的仍是晚上。
 */
export function greeting(now: Date): string {
  const h = now.getHours()
  if (h < 5) return '晚上好'
  if (h < 9) return '早上好'
  if (h < 12) return '上午好'
  if (h < 14) return '中午好'
  if (h < 18) return '下午好'
  return '晚上好'
}

/** 列表里的日期：今年的只写月日（12-20），往年的写全；没有就写「缺失」。 */
export function shortDate(day: string | null | undefined, now = new Date()): string {
  if (!day) return '缺失'
  return day.startsWith(`${now.getFullYear()}-`) ? day.slice(5, 10) : day.slice(0, 10)
}

/** 千分位：1739 → 1,739。写死 en-US，不跟浏览器语言走，截图和测试才稳定。 */
export function fmtCount(n: number): string {
  return n.toLocaleString('en-US')
}

/**
 * 问候下面那句概况：「821 篇文档、75 个服务，索引 19 天前更新。」库里没有服务就不提服务。
 * `age` 是 indexAge() 的结果；不知道索引什么时候建的就不提这半句，不写「未知」。
 */
export function summaryLine(docs: number, services: number, age: string | null): string {
  const head = services ? `${fmtCount(docs)} 篇文档、${fmtCount(services)} 个服务` : `${fmtCount(docs)} 篇文档`
  if (!age) return `${head}。`
  return `${head}，索引${/^\d/.test(age) ? ` ${age}` : age}更新。`
}
