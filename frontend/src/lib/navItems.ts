import {
  Activity,
  Blocks,
  ChartNoAxesColumn,
  House,
  KeyRound,
  MessageCircle,
  MessageSquareText,
  Search,
  Settings,
  SquareCheck,
  Users,
  Waypoints,
} from 'lucide-vue-next'
import type { Component } from 'vue'

import { canReview, countsOf, writebackOn } from './access'
import { skillsBadge } from './skills'
import type { Session } from '../types'

export interface NavItem {
  /** 等于路由名：导航靠它判断当前项，navItems.spec 靠它核对路由没有改名失联 */
  key: string
  label: string
  to: string
  icon: Component
  /** 角标；0 或没有就不画 */
  badge?: number
  /** 角标给读屏的说法：「3 条待审」 */
  badgeHint?: string
}

export interface NavGroup {
  /** 组名只用来区分，不画出来；最上面那组常用入口是空串 */
  label: string
  items: NavItem[]
}

/**
 * 导航分组。第一组是常用入口，桌面上画在图标栏里；其余几组收在「我的」里（手机抽屉里全画）。
 *
 * 入口出不出现跟着会话走，与路由守卫同一口径：「个人」里的「我的贡献」只在写回开着时有；「协作」组（审核台）
 * 只给写权限者与 admin（审核权 = 写权限）；「管理」组只给 admin。这里只管**画不画**，挡人的是路由守卫和后端。
 * 审核台的角标只数待审（counts.review）：待修复是存量，数在审核台自己的页签上，不在导航里一直催。
 * 「技能」排在第一组「库健康」之后，只在技能区开着时有，与写回开关无关；
 * 角标 = 我的可更新数 +（admin）待审数（lib/skills.ts 的 skillsBadge）。
 */
export function navGroups(
  session: Pick<Session, 'is_admin' | 'writeback' | 'can_write_any' | 'counts' | 'skills'> | null,
): NavGroup[] {
  const counts = countsOf(session)
  const skills = session?.skills?.enabled ? skillsBadge(session) : null
  const groups: NavGroup[] = [
    {
      label: '',
      items: [
        { key: 'home', label: '首页', to: '/', icon: House },
        { key: 'search', label: '检索', to: '/search', icon: Search },
        { key: 'ask', label: '问答', to: '/ask', icon: MessageCircle },
        { key: 'graph', label: '关系图', to: '/graph', icon: Waypoints },
        { key: 'health', label: '库健康', to: '/health', icon: Activity },
        ...(skills
          ? [{ key: 'skills', label: '技能', to: '/skills', icon: Blocks, badge: skills.count, badgeHint: skills.hint }]
          : []),
      ],
    },
    {
      label: '个人',
      items: [
        { key: 'tokens', label: 'MCP token', to: '/tokens', icon: KeyRound },
        ...(writebackOn(session)
          ? [
              {
                key: 'contributions',
                label: '我的贡献',
                to: '/contributions',
                icon: MessageSquareText,
                badge: counts.mine_unseen,
                badgeHint: `${counts.mine_unseen} 条有新进展`,
              },
            ]
          : []),
      ],
    },
  ]
  if (canReview(session)) {
    groups.push({
      label: '协作',
      items: [
        {
          key: 'review',
          label: '审核台',
          to: '/review',
          icon: SquareCheck,
          badge: counts.review,
          badgeHint: `${counts.review} 条待审`,
        },
      ],
    })
  }
  if (session?.is_admin) {
    groups.push({
      label: '管理',
      items: [
        { key: 'users', label: '访问管理', to: '/admin/users', icon: Users },
        // 不用 Activity：它已经是「库健康」的图标，两个入口一个图标会认错。
        { key: 'activity', label: '使用与审计', to: '/admin/activity', icon: ChartNoAxesColumn },
        { key: 'settings', label: '系统设置', to: '/admin/settings', icon: Settings },
      ],
    })
  }
  return groups
}

/** 链接的读屏名字：有角标时把数说出来；没有就用链接文字本身。 */
export function navAriaLabel(item: NavItem): string | undefined {
  return item.badge ? `${item.label}，${item.badgeHint ?? `${item.badge} 条`}` : undefined
}
