<script setup lang="ts">
import { CircleAlert, RefreshCw } from 'lucide-vue-next'
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import AsyncBlock from '../components/AsyncBlock.vue'
import UnderlineTabs from '../components/UnderlineTabs.vue'
import AdminAccounts from '../components/admin/AdminAccounts.vue'
import AdminBots from '../components/admin/AdminBots.vue'
import AdminRoles from '../components/admin/AdminRoles.vue'
import { api } from '../api'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useToast } from '../stores/toast'
import type { AdminPayload, BotsPayload, RolesPayload, ScopesTree } from '../types'

/**
 * 访问管理（机器人页签）：账号、角色、机器人三页，下划线页签切换。
 *
 * 这里只管四份数据、页签与深链；三页各是一个组件（A-8）。三页都用 v-show 常驻、重拉时（成功或失败）
 * 都不卸载：账号页刚签出来的一次性明文、角色页没保存的草稿，切一下页签、重拉一次列表都不能丢。
 *
 * 机器人那份数据可能拉不到（后端没有这组接口、没权限）：页签照出，里面是错误条，账号与角色页不受牵连。
 * 页签开着、又有机器人在「连接中」时每 5 秒静默重拉一次，好让刚加的机器人自己变成「已连接」。
 */
type Tab = 'users' | 'roles' | 'bots'

/** 有机器人在连接中时，机器人页签重拉列表的间隔。 */
const POLL_MS = 5000

const route = useRoute()
const router = useRouter()
const toast = useToast()

function tabOf(value: unknown): Tab {
  return value === 'roles' || value === 'bots' ? value : 'users'
}

/** 地址栏里的 bot：只认正整数，别的（abc、空）当没带。 */
function botOf(value: unknown): number | null {
  return typeof value === 'string' && /^\d+$/.test(value) ? Number(value) : null
}

const tab = ref<Tab>(tabOf(route.query.tab))
/** 角色页选中的角色（AdminRoles 的 v-model:selected）；认不出的名字由它落回第一个并回写。 */
const role = ref<string | null>(typeof route.query.role === 'string' ? route.query.role : null)
/** 机器人页选中的机器人 id（AdminBots 的 v-model:selected）；认不出的 id 由它落回第一个并回写。 */
const bot = ref<number | null>(botOf(route.query.bot))

const { data, loading, error, reload } = useAsync<AdminPayload>(() => api.adminUsers())
const { data: roles, error: rolesError, reload: reloadRoles } = useAsync<RolesPayload>(() => api.adminRoles())
const { data: bots, loading: botsLoading, error: botsError, reload: reloadBots } = useAsync<BotsPayload>(() => api.adminBots())
/** 全库目录树（管理员视角）：要能勾到自己都没在看的目录，否则没法给别人授权。 */
const { data: scopeDirs } = useAsync<ScopesTree>(() => api.adminScopesTree())
/**
 * admin 那一棵写树：受保护目录在里面是 writable: false（admin 也一样），
 * 交给角色页锁住、现算可写数时扣掉。拉不到就当没有——后端照样拦，只是界面上不标。
 * 已知边界：admin 自己看不见的目录不在这棵树里，标不出来（后端照样拦）。
 */
const { data: adminWriteTree } = useAsync<ScopesTree>(() => api.adminScopesTree('admin', 'write'))
const blockedDirs = computed(() =>
  (adminWriteTree.value?.dirs ?? []).filter((d) => d.writable === false).map((d) => d.dir),
)

/**
 * 「上次拉到的」两份数据。useAsync 重拉出错时会把 data 清成 null——两个子组件要是直接认它，重拉碰上
 * 一次 5xx 就会被卸掉：刚签出的一次性明文、没保存的草稿跟着没了（A-8）。这里各留住上一份，只在第一次
 * 加载失败时进错误态；重拉失败报一条 toast（后端给的原因，没有就用现成的「加载失败」）。
 */
const shownUsers = shallowRef<AdminPayload | null>(null)
const shownRoles = shallowRef<RolesPayload | null>(null)
const shownBots = shallowRef<BotsPayload | null>(null)
watch(data, (d) => {
  if (d) shownUsers.value = d
})
watch(roles, (r) => {
  if (r) shownRoles.value = r
})
watch(bots, (b) => {
  if (b) shownBots.value = b
})

function errorText(err: unknown): string {
  return err instanceof Error && err.message ? err.message : '加载失败'
}

/** 账号和角色互相牵连（建号、改角色会动人数；改可见范围会动账号的可见目录），改完两份一起重拉。 */
async function refreshAll() {
  // 改角色的可见范围会动机器人的「可见 N 篇」：机器人那份顺手悄悄重拉（它没拉到过也不在这里报，错误条在它自己的页签里）。
  void reloadBots()
  await Promise.all([reload(), reloadRoles()])
  // 重拉失败不进错误态（两页留着），只报这一条：网关 5xx 会让两边一起失败，也只报一次，不能各报一条。
  // 首次加载失败走 AsyncBlock 的错误态，不在这里。
  const failed = (shownUsers.value && error.value) || (shownRoles.value && rolesError.value)
  if (failed) toast.push(errorText(failed), 'bad')
}

/** 机器人列表重拉（AdminBots 里加完、改完、删完调它）：和账号一样，失败不卸载页面，只报一条。 */
async function refreshBots() {
  await reloadBots()
  if (shownBots.value && botsError.value) toast.push(errorText(botsError.value), 'bad')
}

/**
 * 机器人页签还拼不出来的原因：机器人列表或角色清单（加角色的下拉要它）第一次没拉到。
 * 拉到过一份就一直留着那一份，重拉失败不会让页签回到错误条。
 */
const botsBlocked = computed<unknown>(
  () => (!shownBots.value && botsError.value) || (!shownRoles.value && rolesError.value) || null,
)

/** 错误条上的「重试」：只重拉缺的那份，账号页不动。 */
function retryBots() {
  if (!shownBots.value) void reloadBots()
  if (!shownRoles.value) void reloadRoles()
}

/** 机器人页签的计数：没拉到数据时不写（不是「0 个」）。 */
const tabs = computed(() => [
  { value: 'users', label: '账号', count: shownUsers.value?.users.length ?? 0 },
  { value: 'roles', label: '角色与可见范围', count: shownRoles.value?.roles.length ?? 0 },
  { value: 'bots', label: '机器人', count: shownBots.value?.bots.length },
])

function pick(value: string) {
  tab.value = tabOf(value)
}

/**
 * 页签与选中的角色 / 机器人写回地址栏（?tab=roles&role=dev、?tab=bots&bot=2），刷新、转发链接都回到同一处（A-7）。
 *
 * 用 history.replaceState 而不是 router.replace：后者是一次导航——全站的滚动规则会把页面滚回顶部、
 * 窄屏抽屉会被关掉、历史里多一条，而这里只是记个位置。vue-router 离开本页时会拿
 * history.state.current 改写当前这条历史的地址，所以 current 也一并改掉，不然按「后退」回来又是旧地址。
 */
watch([tab, role, bot], () => {
  const query: Record<string, string> = {}
  for (const [k, v] of Object.entries(route.query)) {
    if (k !== 'tab' && k !== 'role' && k !== 'bot' && typeof v === 'string') query[k] = v
  }
  if (tab.value === 'roles') {
    query.tab = 'roles'
    if (role.value) query.role = role.value
  } else if (tab.value === 'bots') {
    query.tab = 'bots'
    if (bot.value !== null) query.bot = String(bot.value)
  }
  const target = router.resolve({ path: route.path, query })
  window.history.replaceState({ ...window.history.state, current: target.fullPath }, '', target.href)
})

// 真的发生了导航（深链打开后又点侧栏「访问管理」）：组件是复用的，按新的 query 重新定页签、角色与机器人（A-7）。
// 上面自己用 replaceState 写地址栏不是导航，route.query 不变，不会触发这里。
watch(
  () => route.query,
  (q) => {
    tab.value = tabOf(q.tab)
    role.value = typeof q.role === 'string' ? q.role : null
    bot.value = botOf(q.bot)
  },
)

// 页签开着、又有机器人在连接中：每 POLL_MS 静默重拉一次（失败不报：下一轮再试，页面留着上一份）。
// 上一次还没回来就不再叠一个请求；离开页签、机器人都连上了、组件卸载，定时器都清掉。
const polling = computed(
  () => tab.value === 'bots' && !!shownBots.value?.bots.some((b) => b.status.state === 'connecting'),
)
let timer: ReturnType<typeof setInterval> | null = null

function stopPolling() {
  if (timer !== null) clearInterval(timer)
  timer = null
}

watch(
  polling,
  (on) => {
    stopPolling()
    if (on) {
      timer = setInterval(() => {
        if (!botsLoading.value) void reloadBots()
      }, POLL_MS)
    }
  },
  { immediate: true },
)
onBeforeUnmount(stopPolling)
</script>

<template>
  <div class="adminpage">
    <h1>访问管理</h1>
    <UnderlineTabs
      :options="tabs"
      :model-value="tab"
      label="访问管理"
      panel="admin-panel"
      @update:model-value="pick"
    />

    <!-- 页签配对的面板：一块面板，账号 / 角色两页都在里面、按页签 v-show。 -->
    <div id="admin-panel" role="tabpanel" :aria-labelledby="tabId('admin-panel', tab)">
      <!-- 只在第一次加载时出骨架、只在第一次加载失败时进错误态：重拉时（成功或失败）两页都不卸载（A-8）。 -->
      <AsyncBlock :loading="loading && !shownUsers" :error="shownUsers ? null : error" @retry="refreshAll">
        <AdminAccounts v-if="shownUsers" v-show="tab === 'users'" :data="shownUsers" :refresh="refreshAll" />
        <AdminRoles
          v-if="shownRoles"
          v-show="tab === 'roles'"
          v-model:selected="role"
          :roles="shownRoles"
          :dirs="scopeDirs?.dirs ?? null"
          :blocked="blockedDirs"
          :refresh="refreshAll"
        />
        <!-- 角色数据比账号数据晚到、或第一次就没拉到：角色页签里先给骨架 / 红色 callout，不是一片空白。 -->
        <div v-else v-show="tab === 'roles'" class="rolespending">
          <template v-if="rolesError">
            <div class="notice notice-bad has-icon" role="alert">
              <CircleAlert :size="16" aria-hidden="true" /><span>{{ errorText(rolesError) }}</span>
            </div>
            <!-- 角色第一次没拉到：只重拉角色，账号那页不动。 -->
            <button type="button" class="retry" @click="reloadRoles">
              <RefreshCw :size="15" aria-hidden="true" />重试
            </button>
          </template>
          <div v-else aria-busy="true">
            <div v-for="i in 4" :key="i" class="skeleton" :style="{ width: `${88 - i * 12}%` }" />
          </div>
        </div>
        <!-- 机器人页签：数据没拉到（接口 404 / 报错）时页签照出，里面是错误条，不牵连别的页。 -->
        <AdminBots
          v-if="shownBots && shownRoles"
          v-show="tab === 'bots'"
          v-model:selected="bot"
          :data="shownBots"
          :roles="shownRoles"
          :refresh="refreshBots"
          :active="tab === 'bots'"
        />
        <div v-else v-show="tab === 'bots'" class="botspending">
          <template v-if="botsBlocked">
            <div class="notice notice-bad has-icon" role="alert">
              <CircleAlert :size="16" aria-hidden="true" /><span>{{ errorText(botsBlocked) }}</span>
            </div>
            <button type="button" class="retry" @click="retryBots">
              <RefreshCw :size="15" aria-hidden="true" />重试
            </button>
          </template>
          <div v-else aria-busy="true">
            <div v-for="i in 4" :key="i" class="skeleton" :style="{ width: `${88 - i * 12}%` }" />
          </div>
        </div>
      </AsyncBlock>
    </div>
  </div>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中（与阅读页一致）。 */
.adminpage {
  max-width: 1100px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，版心跟着放宽，两侧不至于空出一大片。 */
@media (min-width: 2200px) {
  .adminpage {
    max-width: 1380px;
  }
}
.adminpage > h1 {
  margin-bottom: 0.9rem;
}
</style>
