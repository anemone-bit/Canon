<script setup lang="ts">
import { Eye, EyeOff, KeyRound } from 'lucide-vue-next'
import { computed, reactive, ref } from 'vue'

import { ApiError, api } from '../api'
import { passwordProblem } from '../lib/passwords'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'

/**
 * 自助修改密码。
 *
 * 原生 <dialog>（Esc 关、焦点困在框里、关掉焦点自动回到触发键——C10 不用自己写）。
 * 默认全遮明文：自助改密是「肩膀后有人」的场景，与 AdminAccounts 的明文 text
 * （A-2，管理员当面看着别人输入）不同；一颗「显示明文」键统管三个框。
 *
 * 出错按状态码分流：403 旧密码不对（清旧密码框、焦点进去，新密码留着
 * 不用重敲；后端故意不用 401——那会触发全局踢登录页）；429 试错限流；422 规则。
 * 成功：其他设备被踢的数量进 toast，token 不动，提醒一句去 token 页自查。
 */
const root = ref<HTMLDialogElement | null>(null)
const busy = ref(false)
const showPlain = ref(false)
const form = reactive({ old: '', next: '', again: '' })
const actionError = ref('')

const session = useSession()
const toast = useToast()

/** 每次打开都从头来（照 ContributeDialog 的口径）：半截密码不该带进下一次。 */
function open() {
  form.old = ''
  form.next = ''
  form.again = ''
  actionError.value = ''
  showPlain.value = false
  root.value?.showModal()
}
defineExpose({ open })

/** 两个新密码框都填过才说话——确认框敲到一半就报「两次不一样」是骚扰。 */
const problem = computed(() => {
  if (!form.next || !form.again) return ''
  if (form.next !== form.again) return '两次输入的新密码不一样'
  return passwordProblem(form.next, {
    oldPassword: form.old,
    username: session.session?.user_id ?? '',
  })
})
const canSubmit = computed(
  () => !busy.value && form.old.length > 0 && form.next.length > 0 && problem.value === '',
)

async function submit() {
  if (!canSubmit.value) return
  busy.value = true
  actionError.value = ''
  try {
    const out = await api.changeMyPassword(form.old, form.next)
    root.value?.close()
    const kicked = out.sessions_revoked > 0 ? `，其他 ${out.sessions_revoked} 台设备已退出` : ''
    toast.push(`密码已修改${kicked}。如怀疑泄露，请到 token 页吊销你的 token`, 'ok')
  } catch (err) {
    if (err instanceof ApiError) {
      actionError.value = err.message
      if (err.status === 403) {
        // 旧密码不对：清掉它、焦点进去；新密码留着，不用重敲。
        form.old = ''
        root.value?.querySelector<HTMLInputElement>('#pw-old')?.focus()
      }
    } else {
      actionError.value = '操作失败'
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog ref="root" class="pwdlg" aria-labelledby="pw-title" @cancel.prevent="root?.close()">
    <form method="dialog" novalidate @submit.prevent="submit">
      <h2 id="pw-title"><KeyRound :size="18" aria-hidden="true" />修改密码</h2>
      <p class="hint">改完其他设备会被退出登录；token 不受影响。</p>

      <div class="rows">
        <label class="formfield">
          旧密码
          <input
            id="pw-old"
            v-model="form.old"
            :type="showPlain ? 'text' : 'password'"
            autocomplete="current-password"
            required
          />
        </label>
        <label class="formfield">
          新密码
          <input
            v-model="form.next"
            :type="showPlain ? 'text' : 'password'"
            :autocomplete="showPlain ? 'off' : 'new-password'"
            :aria-invalid="problem ? 'true' : undefined"
            required
          />
        </label>
        <label class="formfield">
          再输一遍新密码
          <input
            v-model="form.again"
            :type="showPlain ? 'text' : 'password'"
            :autocomplete="showPlain ? 'off' : 'new-password'"
            :aria-invalid="problem ? 'true' : undefined"
            required
          />
        </label>
      </div>

      <button
        type="button"
        class="ghost small eye"
        :aria-pressed="showPlain"
        @click="showPlain = !showPlain"
      >
        <EyeOff v-if="showPlain" :size="14" aria-hidden="true" />
        <Eye v-else :size="14" aria-hidden="true" />
        {{ showPlain ? '遮住明文' : '显示明文' }}
      </button>

      <p v-if="problem" role="alert" class="notice notice-bad">{{ problem }}</p>
      <p v-if="actionError" role="alert" class="notice notice-bad">{{ actionError }}</p>

      <div class="btns">
        <button type="button" class="ghost" :disabled="busy" @click="root?.close()">取消</button>
        <button type="submit" class="primary" :disabled="!canSubmit">
          {{ busy ? '修改中…' : '修改密码' }}
        </button>
      </div>
    </form>
  </dialog>
</template>

<style scoped>
.pwdlg {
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
.eye {
  margin-top: 0.6rem;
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
