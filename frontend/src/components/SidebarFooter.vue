<script setup lang="ts">
import {
  CloudUpload,
  Download,
  KeyRound,
  LogOut,
  Plug,
  TriangleAlert,
} from 'lucide-vue-next'
import { computed, ref, watch } from 'vue'
import { useRouter } from 'vue-router'

import { api } from '../api'
import { isWriter, writebackBlocked, writebackOn } from '../lib/access'
import { dropDrafts } from '../lib/draft'
import { indexAge } from '../lib/indexAge'
import { useExport } from '../lib/useExport'
import { useAgent } from '../stores/agent'
import { forgetUser } from '../stores/forgetUser'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { useUi } from '../stores/ui'
import type { WritebackStatus } from '../types'
import LoginMethodsDialog from './LoginMethodsDialog.vue'
import ThemeSwitch from './ThemeSwitch.vue'

/**
 * 「我的」弹层与手机抽屉的底部：写回状态 + 外观开关 + 索引新鲜度 + 当前用户 + 导出（只给 admin）+
 * 登录方式 + 登出。「内容以仓库里的 Markdown 为准」放进索引那行的 title。
 */
withDefaults(defineProps<{ drawer?: boolean }>(), { drawer: false })
const emit = defineEmits<{ unpushed: [count: number] }>()

const ui = useUi()

/** 手机上接入球不浮在页面上，入口在抽屉的这一行里：关抽屉、开接入面板（ConnectFab 读 ui.connectOpen）。 */
function connect() {
  ui.closeNavDrawer()
  ui.openConnect()
}

const store = useSession()
const agent = useAgent()
const toast = useToast()
const router = useRouter()
const { exporting, exportZip } = useExport()

const viewer = computed(() => store.session)
const index = computed(() => store.session?.index ?? null)
const age = computed(() => indexAge(index.value?.age_minutes))
const roles = computed(() => viewer.value?.roles.join('/') || '无角色')
const initial = computed(() => (viewer.value?.user_id ?? '?').slice(0, 1).toUpperCase())
/** 写回开着但没就绪：给写权限者一行原因——他们点采纳、直改都会被拒，得知道为什么。 */
const blocked = computed(() => (isWriter(store.session) ? writebackBlocked(store.session) : null))

/** admin：未推送的提交数（它们存在期间，维护者的 maint begin / publish 拉不到）。取不到就不画。 */
const wb = ref<WritebackStatus | null>(null)
async function loadWb() {
  if (!store.session?.is_admin || !writebackOn(store.session)) {
    wb.value = null
    return
  }
  try {
    wb.value = await api.adminWriteback()
  } catch {
    wb.value = null
  }
}
// 会话一换（登录、进审核台时重取）就跟着重取一次。
watch(() => store.session, () => void loadWb(), { immediate: true })
const unpushed = computed(() => wb.value?.unpushed ?? 0)
// 图标栏上「我的」要不要亮点，得知道这个数。
watch(unpushed, (n) => emit('unpushed', n))

const indexTitle = computed(() => {
  const at = index.value?.indexed_at
  const built = at ? `建于 ${at.slice(0, 19).replace('T', ' ')} · ` : ''
  return `${built}内容以仓库里的 Markdown 为准`
})

/** 去登录页；返回真就是人选了留下。登录页的分块没加载出来不算：lib/staleChunk 会整页加载它，会话照断。 */
async function staysHere(): Promise<boolean> {
  try {
    return !!(await router.push({ name: 'login' }))
  } catch {
    return false
  }
}

async function logout() {
  const who = viewer.value?.user_id
  // localStorage 按 origin 隔离而不按人，留着就等于把自己的会话留给下一个在这台机器上登录的人。没保存的底稿同理。
  const wipe = () => {
    if (!who) return
    agent.wipe(who)
    dropDrafts(who)
  }
  // 先走到登录页再断会话：编辑器里有没保存的字，走开前会问一句，会话没了就问不出来。人选了留下就不登出。
  store.leaving = true
  try {
    if (await staysHere()) return
    // 登录页可能正在整页加载（lib/staleChunk），这一页可能等不到登出返回，离开时先清掉
    window.addEventListener('pagehide', wipe)
    await store.logout()
  } catch (error) {
    // 会话还在，不能让人停在登录页以为已经登出了
    toast.push(`没能登出：${error instanceof Error ? error.message : '请稍后重试'}`, 'bad')
    if (router.currentRoute.value.name === 'login') router.back()
    return
  } finally {
    store.leaving = false
    window.removeEventListener('pagehide', wipe)
  }
  wipe()
  forgetUser()
}

/**
 * 登录方式：入口跟着用户名走，排在登出旁。原来这颗钥匙键直接开
 * 自助改密，现在开「登录方式」，改密从里面再点开。
 */
const loginMethods = ref<InstanceType<typeof LoginMethodsDialog> | null>(null)
</script>

<template>
  <footer class="sfoot">
    <p v-if="blocked" class="wbline" role="status" :title="`写回暂停：${blocked}`">
      <TriangleAlert :size="14" class="warnic" aria-hidden="true" />
      <span>写回暂停：{{ blocked }}</span>
    </p>
    <p v-if="unpushed" class="wbline" :title="`${unpushed} 个提交还没推到远端，后台每分钟重试`">
      <CloudUpload :size="14" class="warnic" aria-hidden="true" />
      <span>{{ unpushed }} 个提交未推送</span>
    </p>
    <div class="look">
      <span class="looklabel" aria-hidden="true">外观</span>
      <ThemeSwitch />
    </div>
    <div class="index" :title="indexTitle">
      <span>索引 <code>{{ index?.commit_sha?.slice(0, 10) ?? '未知' }}</code></span>
      <span v-if="age">{{ age }}</span>
    </div>
    <div v-if="viewer" class="me">
      <span class="avatar" :title="`${viewer.user_id} · ${roles}`">{{ initial }}</span>
      <div class="who">
        <div class="name">{{ viewer.user_id }}</div>
        <div class="sub">{{ roles }} · {{ viewer.scopes.length }} 条可见范围</div>
      </div>
      <button
        v-if="drawer"
        type="button"
        class="ghost icon"
        data-connect-toggle
        aria-label="连接到你的 AI 工具"
        title="连接到你的 AI 工具"
        @click="connect"
      >
        <Plug :size="17" aria-hidden="true" />
      </button>
      <button
        v-if="viewer.is_admin"
        type="button"
        class="ghost icon"
        :disabled="exporting"
        :aria-label="exporting ? '导出中…' : '导出全部'"
        :title="exporting ? '导出中…' : '导出全部'"
        @click="exportZip"
      >
        <Download :size="17" aria-hidden="true" />
      </button>
      <button
        type="button"
        class="ghost icon"
        aria-label="登录方式"
        title="登录方式"
        @click="loginMethods?.open()"
      >
        <KeyRound :size="17" aria-hidden="true" />
      </button>
      <button type="button" class="ghost icon" aria-label="登出" title="登出" @click="logout">
        <LogOut :size="17" aria-hidden="true" />
      </button>
    </div>
    <LoginMethodsDialog ref="loginMethods" />
  </footer>
</template>

<style scoped>
.sfoot {
  display: flex;
  flex-direction: column;
  gap: 0.55rem;
  margin-top: 0.5rem;
  padding: 0.75rem 0.2rem 0.2rem;
  border-top: 1px solid var(--line);
}
/* 外观、索引两行：左边是名目，右边是值。 */
.look,
.index {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem;
  padding: 0 0.5rem;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.index code {
  background: none;
  padding: 0;
  color: var(--fg-dim);
}
.me {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin-top: 0.2rem;
  padding: 0.55rem 0.3rem 0.2rem 0.5rem;
  border-top: 1px solid var(--line-soft);
}
.me button.icon {
  margin-left: -0.35rem;
}
.avatar {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex: none;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.8125rem;
  font-weight: 500;
}
.who {
  flex: 1;
  min-width: 0;
  line-height: 1.4;
}
.name {
  font-size: 0.875rem;
  font-weight: 500;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.sub {
  font-size: 0.75rem;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 写回状态：正文是次要文字色，只有图标是警示黄。 */
.wbline {
  display: flex;
  align-items: flex-start;
  gap: 0.45rem;
  margin: 0;
  padding: 0 0.5rem;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  line-height: 1.5;
  overflow-wrap: anywhere;
}
.warnic {
  flex: none;
  margin-top: 0.2rem;
  color: var(--warn);
}
</style>
