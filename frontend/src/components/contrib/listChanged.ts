import type { InjectionKey } from 'vue'

/**
 * 「列表该重拉了」：审核台、我的贡献交给右栏的一个函数。
 *
 * 右栏的 changed 事件不够用：动作还在路上时从一条贡献切到一份提案，右栏换了组件，原来那个已经卸载，
 * Vue 不再替它发事件，左边的列表就一直是旧的。没有外层页面时（单独挂载）才退回发事件。
 */
export const LIST_CHANGED: InjectionKey<() => void> = Symbol('list-changed')
