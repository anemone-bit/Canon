<script setup lang="ts">
import { X } from 'lucide-vue-next'
import { computed, onMounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError, NotFound, api } from '../api'
import { LARK_BIND_BOUND, larkMessage } from '../lib/larkLogin'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import LarkMoveDialog from './LarkMoveDialog.vue'

/**
 * Lark 回跳的提示：已登录的人从 Lark 绕一圈回来，地址栏带着
 * `?lark=<代码>`，挂在 <main> 里 <slot /> 之前，在每个页面上都管用。
 *
 * - `welcome`（刚自动开通）：页顶一条可关的提示，「改用老账号」打开 LarkMoveDialog；
 * - `bind`（要密码确认才绑）：弹小框，Lark 名字从 `/api/auth/methods` 的 pending 取；没绑成就关掉小框
 *   （取消、Esc）时顺手删掉后端的待绑定，免得它留在这个浏览器里；
 * - `already` / `taken` / 失败代码：toast 固定文案（已经绑过是好消息，其余用 bad）。
 *
 * 处理完都把 `lark` 从地址栏去掉、别的 query 与 # 片段原样留着（刷新或收藏时不再重来一遍）。
 * 不认识的值（含 `pending`——那个只在登录页用——和数组）不提示，同样去掉。
 *
 * 绑定框里的密码错是 403，不是 401：401 会触发全局踢登录页（main.ts → lib/unauthorized.ts），
 * 所以这里一律按状态码就地处理，不碰会话。
 */
const route = useRoute()
const router = useRouter()
const session = useSession()
const toast = useToast()

const viewer = computed(() => session.session)
const roleText = computed(() => viewer.value?.roles.join('、') || '无角色')

/** 「改用老账号」小框：页顶提示里的那颗键打开它。 */
const moveDialog = ref<InstanceType<typeof LarkMoveDialog> | null>(null)
const welcomeOpen = ref(false)

const bindRoot = ref<HTMLDialogElement | null>(null)
const bindName = ref('')
const bind = reactive({ password: '', error: '', busy: false })
/** 这一回小框是绑成了才关的吗：没绑成就关掉（取消、Esc……），要把后端的待绑定一并删掉，见 onBindClosed。 */
let bindDone = false

const BIND_EXPIRED = '绑定已过期，请重新绑定 Lark 登录'

/** 地址栏里的代码 → 动作。放在 onMounted 与 watch 里，保证 DOM 已经在了（bind 要 showModal）。 */
async function handle(raw: unknown) {
  if (raw === undefined) return
  // 先去掉 lark：不管后面做什么，地址栏已经干净了。relative 的 replace 会丢掉 # 片段，所以路径与片段都显式带上。
  const { lark: _gone, ...rest } = route.query
  void router.replace({ path: route.path, query: rest, hash: route.hash })

  if (raw === 'welcome') {
    welcomeOpen.value = true
  } else if (raw === 'bind') {
    await startBind()
  } else {
    const message = larkMessage(raw)
    if (message) toast.push(message, raw === 'already' ? 'ok' : 'bad')
  }
}

onMounted(() => void handle(route.query.lark))
watch(() => route.query.lark, (code) => void handle(code))

async function startBind() {
  let name: string | undefined
  try {
    name = (await api.authMethods()).pending?.name
  } catch (err) {
    toast.push(err instanceof ApiError ? err.message : '取不到绑定信息', 'bad')
    return
  }
  if (!name) {
    toast.push(BIND_EXPIRED, 'bad')
    return
  }
  bindName.value = name
  bind.password = ''
  bind.error = ''
  bindDone = false
  bindRoot.value?.showModal()
}

/**
 * 小框关了（`close` 事件：取消键、Esc、凡是 `close()` 都会发）而且没绑成：删掉后端的待绑定。
 * 它等于「这个浏览器里下一个输对密码的账号会被绑上这个 Lark」，人说了不绑就不该留着。
 * 失败都吞掉（204、404 都算好；断网也没处可报，那条记录 10 分钟后自己过期）。
 */
async function onBindClosed() {
  if (bindDone) return
  try {
    await api.dropLarkPending()
  } catch {
    // 见上
  }
}

async function submitBind() {
  if (bind.busy || !bind.password) return
  bind.busy = true
  bind.error = ''
  try {
    await api.larkBind(bind.password)
    bindDone = true // 先记上再关：后端已经把待绑定取走了，关框时不用再删
    bindRoot.value?.close()
    toast.push(LARK_BIND_BOUND)
    await session.refresh()
  } catch (err) {
    if (err instanceof ApiError && err.status === 403) {
      bind.error = '密码不对'
      // 密码错了：清掉它、焦点进去。
      bind.password = ''
      bindRoot.value?.querySelector<HTMLInputElement>('input')?.focus()
    } else if (err instanceof NotFound) {
      bind.error = BIND_EXPIRED
    } else {
      // 409（账号或这个 Lark 已经绑了别人）/ 429（试错限流）：后端原句。
      bind.error = err instanceof ApiError ? err.message : '操作失败'
    }
  } finally {
    bind.busy = false
  }
}
</script>

<template>
  <div v-if="welcomeOpen && viewer" class="notice notice-ok larkwelcome" role="status">
    <span class="msg">已为你开通账号「{{ viewer.user_id }}」（角色：{{ roleText }}）。以前就有知识库账号？</span>
    <button type="button" class="small" @click="moveDialog?.open()">改用老账号</button>
    <button type="button" class="ghost icon small" aria-label="关闭提示" title="关闭提示" @click="welcomeOpen = false">
      <X :size="15" aria-hidden="true" />
    </button>
  </div>

  <dialog
    ref="bindRoot"
    class="larkbind"
    aria-labelledby="lbind-title"
    @cancel.prevent="bindRoot?.close()"
    @close="onBindClosed"
  >
    <form method="dialog" novalidate @submit.prevent="submitBind">
      <h2 id="lbind-title">输入密码完成绑定</h2>
      <p class="hint">把 Lark 账号「{{ bindName }}」绑定到 {{ viewer?.user_id }}</p>

      <label class="formfield">
        密码
        <input v-model="bind.password" type="password" autocomplete="current-password" required />
      </label>

      <p v-if="bind.error" role="alert" class="notice notice-bad">{{ bind.error }}</p>

      <div class="btns">
        <button type="button" class="ghost" :disabled="bind.busy" @click="bindRoot?.close()">取消</button>
        <button type="submit" class="primary" :disabled="bind.busy || !bind.password">
          {{ bind.busy ? '绑定中…' : '绑定' }}
        </button>
      </div>
    </form>
  </dialog>

  <LarkMoveDialog ref="moveDialog" />
</template>

<style scoped>
.larkwelcome {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
}
.larkwelcome .msg {
  flex: 1 1 18rem;
}
.larkbind {
  width: min(26rem, calc(100vw - 2rem));
}
h2 {
  margin: 0 0 0.25rem;
  font-size: 1.05rem;
}
.hint {
  margin: 0 0 0.9rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.btns {
  display: flex;
  justify-content: flex-end;
  gap: 0.6rem;
  margin-top: 1rem;
}
.larkbind .notice {
  margin: 0.6rem 0 0;
}
</style>
