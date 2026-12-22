<script setup lang="ts">
import { KeyRound } from 'lucide-vue-next'
import { computed, reactive, ref } from 'vue'
import { useRoute } from 'vue-router'

import { ApiError, api } from '../api'
import { safeNext } from '../lib/safeNext'
import { useSession } from '../stores/session'

/**
 * 改用老账号：Lark 自助开通、没有密码的账号，把 Lark 登录改绑到自己
 * 以前的知识库账号上。输老账号的用户名与密码 → `POST /api/auth/lark/move`，成功后后端给老账号发了新会话、
 * 现在这个账号停用——收下返回的会话，再整页刷新回当前这一页（整页刷新才把侧栏、权限、各页缓存都换成老账号的）。
 *
 * 原生 <dialog>，写法照 PasswordDialog。`LarkReturn`（页顶提示）与 `LoginMethodsDialog`（侧栏）各放一个实例——
 * 侧栏不在 <main> 里，没法共用一个。
 *
 * 出错按状态码分流：403 一句固定话（用户名错、密码错、老账号已停用都是它，不透露哪一种；后端故意不用 401，
 * 那会触发全局踢登录页）；409 / 429（不是自助开通的账号 / 已经绑了 / 试错限流）是后端原句。
 */
const root = ref<HTMLDialogElement | null>(null)
const busy = ref(false)
const form = reactive({ username: '', password: '' })
const actionError = ref('')

const session = useSession()
const route = useRoute()

/** 每次打开都从头来（照 PasswordDialog 的口径）：上次的输入与错误不该带进下一次。 */
function open() {
  form.username = ''
  form.password = ''
  actionError.value = ''
  root.value?.showModal()
}
defineExpose({ open })

const canSubmit = computed(() => !busy.value && form.username.trim().length > 0 && form.password.length > 0)

async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  actionError.value = ''
  try {
    session.adopt(await api.larkMove(form.username.trim(), form.password))
    // 整页刷新回当前这一页；路径过 safeNext（地址栏可被人拼成 //evil 这种协议相对地址）。
    window.location.assign(safeNext(route.fullPath))
    // 成功：busy 保持 true——页面正在整页跳走，别让提交键在跳转前的一瞬间又亮起来被点第二次。
  } catch (err) {
    busy.value = false
    if (err instanceof ApiError && err.status === 403) {
      actionError.value = '用户名或密码不正确，或账号已停用。'
      // 密码错了：清掉它、焦点进去；用户名留着不用重敲。
      form.password = ''
      root.value?.querySelector<HTMLInputElement>('input[type="password"]')?.focus()
    } else {
      actionError.value = err instanceof ApiError ? err.message : '操作失败'
    }
  }
}
</script>

<template>
  <dialog ref="root" class="lmovedlg" aria-labelledby="lmove-title" @cancel.prevent="root?.close()">
    <form method="dialog" novalidate @submit.prevent="submit">
      <h2 id="lmove-title"><KeyRound :size="18" aria-hidden="true" />改用老账号</h2>
      <p class="hint">输入以前的知识库账号的用户名和密码：Lark 登录改绑到它，现在这个账号会停用。</p>

      <div class="rows">
        <label class="formfield">
          老账号的用户名
          <input v-model="form.username" type="text" autocomplete="username" required />
        </label>
        <label class="formfield">
          密码
          <input v-model="form.password" type="password" autocomplete="current-password" required />
        </label>
      </div>

      <p v-if="actionError" role="alert" class="notice notice-bad">{{ actionError }}</p>

      <div class="btns">
        <button type="button" class="ghost" :disabled="busy" @click="root?.close()">取消</button>
        <button type="submit" class="primary" :disabled="!canSubmit">
          {{ busy ? '切换中…' : '改用这个账号' }}
        </button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.lmovedlg {
  width: min(26rem, calc(100vw - 2rem));
}
h2 {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0 0 0.25rem;
  font-size: 1.05rem;
}
.hint {
  margin: 0 0 0.9rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.rows {
  display: grid;
  gap: 0.7rem;
}
.btns {
  display: flex;
  justify-content: flex-end;
  gap: 0.6rem;
  margin-top: 1rem;
}
.notice {
  margin: 0.6rem 0 0;
}
</style>
