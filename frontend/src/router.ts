import { createRouter, createWebHistory } from 'vue-router'
import type { RouteRecordRaw } from 'vue-router'

import { canReview, writebackOn } from './lib/access'
import { scrollAfterLoad } from './lib/scrollAfterLoad'
import { useSession } from './stores/session'

/** 视图一律懒加载：首屏只下 shell + 首页。 */
const routes: RouteRecordRaw[] = [
  { path: '/login', name: 'login', component: () => import('./views/LoginView.vue'), meta: { anon: true } },
  { path: '/', name: 'home', component: () => import('./views/HomeView.vue') },
  // tree：桌面上纸的左边带一栏目录树，读文档的这几页才有。
  { path: '/doc/:basename(.*)', name: 'doc', component: () => import('./views/DocView.vue'), meta: { tree: true } },
  { path: '/dir/:path(.*)', name: 'dir', component: () => import('./views/DirView.vue'), meta: { tree: true } },
  { path: '/service/:name', name: 'service', component: () => import('./views/ServiceView.vue') },
  { path: '/search', name: 'search', component: () => import('./views/SearchView.vue') },
  // bleed：桌面上 AppShell 清掉内容区内边距，页面自己铺满。
  { path: '/ask', name: 'ask', component: () => import('./views/AskView.vue'), meta: { bleed: true } },
  // 关系图整页画布：和 /ask 一样铺满。
  { path: '/graph', name: 'graph', component: () => import('./views/GraphView.vue'), meta: { bleed: true } },
  { path: '/health', name: 'health', component: () => import('./views/HealthView.vue') },
  // 编辑、新建、移动、删除共用的表单：写回开着、有写权限才进得来。
  {
    path: '/propose',
    name: 'propose',
    component: () => import('./views/ProposeView.vue'),
    meta: { writeback: true, writer: true },
  },
  // 「我的提案」并进了「我的贡献」：旧地址与旧名字都还认，落到新页面。
  { path: '/proposals', name: 'proposals', redirect: '/contributions' },
  // 我的贡献：主从两栏，右栏是子路由。meta.counts：从别处进来时重取会话，角标跟着变。
  {
    path: '/contributions',
    name: 'contributions',
    component: () => import('./views/MyContributionsView.vue'),
    meta: { writeback: true, counts: true },
    children: [
      {
        path: ':id(\\d+)',
        name: 'contribution',
        component: () => import('./components/contrib/MyContributionDetail.vue'),
        props: (r) => ({ id: Number(r.params.id) }),
      },
      {
        path: 'p/:id(\\d+)',
        name: 'my-proposal',
        component: () => import('./components/contrib/MyProposalDetail.vue'),
        props: (r) => ({ id: Number(r.params.id) }),
      },
    ],
  },
  // 审核台搬到 /review，审核权从「仅 admin」放宽到写权限者；旧地址重定向。
  { path: '/admin/proposals', redirect: '/review' },
  {
    path: '/review',
    name: 'review',
    component: () => import('./views/ReviewView.vue'),
    meta: { writeback: true, writer: true, counts: true },
    children: [
      {
        path: 'c/:id(\\d+)',
        name: 'review-contribution',
        component: () => import('./components/contrib/ContributionReview.vue'),
        props: (r) => ({ id: Number(r.params.id) }),
      },
      {
        path: 'p/:id(\\d+)',
        name: 'review-proposal',
        component: () => import('./components/contrib/ProposalReview.vue'),
        props: (r) => ({ id: Number(r.params.id) }),
      },
    ],
  },
  {
    path: '/admin/users',
    name: 'users',
    component: () => import('./views/AdminUsersView.vue'),
    meta: { admin: true },
  },
  // 使用与审计：两个页签写在 ?tab=usage|audit，筛选条件也在地址栏里。
  {
    path: '/admin/activity',
    name: 'activity',
    component: () => import('./views/AdminActivityView.vue'),
    meta: { admin: true },
  },
  // 系统设置：五组配置一页管完，只给 admin。
  {
    path: '/admin/settings',
    name: 'settings',
    component: () => import('./views/AdminSettingsView.vue'),
    meta: { admin: true },
  },
  { path: '/tokens', name: 'tokens', component: () => import('./views/TokensView.vue') },
  // 技能区：技能区关着时这五页一律「不存在」（meta.skills，守卫里判）。
  // /skills/upload 必须排在 /skills/:name 前面，不然 upload 会被当成技能名。
  {
    path: '/skills',
    name: 'skills',
    component: () => import('./views/SkillsView.vue'),
    meta: { skills: true, counts: true },
  },
  {
    path: '/skills/upload',
    name: 'skill-upload',
    component: () => import('./views/SkillUploadView.vue'),
    meta: { skills: true },
  },
  { path: '/skills/:name', name: 'skill', component: () => import('./views/SkillDetailView.vue'), meta: { skills: true } },
  {
    path: '/skills/:name/upload',
    name: 'skill-new-version',
    component: () => import('./views/SkillUploadView.vue'),
    meta: { skills: true },
  },
  {
    path: '/skills/:name/review/:version',
    name: 'skill-review',
    component: () => import('./views/SkillReviewView.vue'),
    meta: { skills: true, admin: true },
  },
  // 文档的修改历史：不挂在 /doc/:basename 下面——那条路由的 (.*) 会把 /history
  // 吞进 basename。只读的 git 历史，不受写回开关影响，所以不带 meta.writeback。
  {
    path: '/history/:basename(.*)',
    name: 'history',
    component: () => import('./views/HistoryView.vue'),
    meta: { tree: true },
  },
  { path: '/:pathMatch(.*)*', name: 'notfound', component: () => import('./views/NotFoundView.vue') },
]

export const router = createRouter({
  history: createWebHistory(),
  routes,
  scrollBehavior: (to, from, saved) =>
    scrollAfterLoad(to, from, saved, () => router.currentRoute.value === to),
})

/**
 * 守卫只管**体验**：没登录就别让人对着空页面发呆。
 * 它不是安全边界——真正的门在后端每一个 API 上，绕过守卫也拿不到数据。
 */
router.beforeEach(async (to, from) => {
  const store = useSession()
  // 从别处进审核台 / 我的贡献：先重取会话，页签计数与导航角标是新的。在里面换条目不再取。
  if (to.meta.counts && !from.meta.counts && store.ready) await store.refresh()
  const session = await store.load()

  if (to.meta.anon) {
    return session && !store.leaving ? { name: 'home' } : true
  }
  if (!session) {
    return { name: 'login', query: to.fullPath === '/' ? {} : { next: to.fullPath } }
  }
  // 非 admin 看到的是「不存在」，不是「无权限」——与后端 404 的口径一致。
  if (to.meta.admin && !session.is_admin) {
    return { name: 'notfound', params: { pathMatch: to.path.slice(1).split('/') }, replace: true }
  }
  // 技能区关着：技能的五个页面「不存在」（后端整组 404；会话里没有 skills 字段 = 旧后端，也当关着）。
  if (to.meta.skills && !session.skills?.enabled) {
    return { name: 'notfound', params: { pathMatch: to.path.slice(1).split('/') }, replace: true }
  }
  // 写回关着时，贡献、审核台这些页面「不存在」（后端整组 404）。修改历史不在此列。
  if (to.meta.writeback && !writebackOn(session)) {
    return { name: 'notfound', params: { pathMatch: to.path.slice(1).split('/') }, replace: true }
  }
  // 审核权 = 写权限：一个目录都写不了的人看到的是「不存在」，与后端无权一律 404 同一口径。
  if (to.meta.writer && !canReview(session)) {
    return { name: 'notfound', params: { pathMatch: to.path.slice(1).split('/') }, replace: true }
  }
  return true
})

// 目录树、角标跟着会话里的索引版本走；标签页一直开着，别人的改动要靠换页时重取会话才看得到。
router.afterEach((_to, _from, failure) => {
  if (!failure) useSession().refreshIfOld()
})
