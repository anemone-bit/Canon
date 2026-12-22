<script setup lang="ts">
import { KeyRound } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { useRoute } from 'vue-router'

import { ApiError, NotFound, api } from '../api'
import { larkStartHref } from '../lib/larkLogin'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import LarkMoveDialog from './LarkMoveDialog.vue'
import PasswordDialog from './PasswordDialog.vue'

/**
 * 登录方式：侧栏钥匙键打开的对话框，原来的「修改密码」入口并进来。分两块——
 *
 * - **Lark 登录**（`session.lark.available` 才出现）：已绑定显示 Lark 名字，有密码才给「解绑」（没密码的账号解了就
 *   登不进来，要找管理员）；没绑且有密码才给「绑定 Lark 登录」——普通链接、整页跳转，带上当前页，回来时由
 *   LarkReturn 接（绑定要输密码，没密码的账号绑不了，整块不给）。
 * - **密码**：有密码是「修改密码」，打开现有 PasswordDialog；没密码（Lark 自助开通的）说明一句，Lark 登录开着时
 *   外加「改用已有的知识库账号」，打开自己的 LarkMoveDialog（LarkReturn 里还有一个，侧栏不在 <main> 里，没法共用）。
 *
 * 原生 <dialog>，写法照 PasswordDialog。两个子对话框是兄弟节点、不嵌在本框里：从这里打开时叠在上面，
 * 关掉焦点回到本框里的那颗键。
 */
const root = ref<HTMLDialogElement | null>(null)
const busy = ref(false)
const actionError = ref('')

const session = useSession()
const toast = useToast()
const route = useRoute()

const passwordDialog = ref<InstanceType<typeof PasswordDialog> | null>(null)
const moveDialog = ref<InstanceType<typeof LarkMoveDialog> | null>(null)

const lark = computed(() => session.session?.lark)
/** 老后端没有 lark 字段：按有密码处理（原来就是这样）。 */
const hasPassword = computed(() => lark.value?.has_password ?? true)

/**
 * 每次打开都从头来：上次的错误不该带进下一次。
 *
 * 同时重取一遍会话：单页内刚登录（密码登录、开通、改用老账号）拿到的会话载荷不带 `lark`（后端的密码登录响应
 * 逐字节不变），不重取的话 Lark 块整块不出现、无密码账号还看到「修改密码」。不阻塞——框先开着，回来后响应式重画；
 * `refresh()` 自己吞掉非 401 的失败，所以断网也不弹错、画面保持现有数据。
 */
function open() {
  actionError.value = ''
  root.value?.showModal()
  void session.refresh()
}
defineExpose({ open })

async function unbind() {
  if (busy.value) return
  busy.value = true
  actionError.value = ''
  try {
    await api.larkUnbindMe()
    await session.refresh()
    root.value?.close()
    toast.push('已解绑')
  } catch (err) {
    if (err instanceof NotFound) {
      // 刚被管理员解掉了：会话里的绑定状态过期，重取一遍，框里自己就变成「绑定 Lark 登录」。
      await session.refresh()
    } else {
      actionError.value = err instanceof ApiError ? err.message : '操作失败'
    }
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <dialog ref="root" class="lmdlg" aria-labelledby="lm-title" @cancel.prevent="root?.close()">
    <h2 id="lm-title"><KeyRound :size="18" aria-hidden="true" />登录方式</h2>

    <section v-if="lark?.available && (lark.bound || lark.has_password)" class="block larkblock" aria-labelledby="lm-lark">
      <h3 id="lm-lark">Lark 登录</h3>
      <template v-if="lark.bound">
        <p>已绑定 Lark 账号「{{ lark.name }}」</p>
        <button v-if="lark.has_password" type="button" :disabled="busy" @click="unbind">解绑</button>
      </template>
      <!-- 没有密码又没绑的账号绑不了（绑定要输密码），整块不给；有密码才给链接 -->
      <a v-else class="button" :href="larkStartHref(route.fullPath)">绑定 Lark 登录</a>
    </section>

    <section class="block pwblock" aria-labelledby="lm-pw">
      <h3 id="lm-pw">密码</h3>
      <button v-if="hasPassword" type="button" @click="passwordDialog?.open()">修改密码</button>
      <template v-else>
        <p>你的账号是用 Lark 开通的，没有密码；需要密码请找管理员重置</p>
        <!-- Lark 登录关掉后改用老账号的接口是 404，按钮不给 -->
        <button v-if="lark?.available" type="button" @click="moveDialog?.open()">改用已有的知识库账号</button>
      </template>
    </section>

    <p v-if="actionError" role="alert" class="notice notice-bad">{{ actionError }}</p>

    <div class="btns">
      <button type="button" class="ghost" @click="root?.close()">关闭</button>
    </div>
  </dialog>
  <PasswordDialog ref="passwordDialog" />
  <LarkMoveDialog ref="moveDialog" />
</template>

<style scoped>
.lmdlg {
  width: min(26rem, calc(100vw - 2rem));
}
h2 {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0 0 0.9rem;
  font-size: 1.05rem;
}
.block {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.5rem;
  padding: 0.8rem 0;
  border-top: 1px solid var(--line);
}
h3 {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.block p {
  margin: 0;
  font-size: 0.9rem;
}
.btns {
  display: flex;
  justify-content: flex-end;
  margin-top: 0.4rem;
}
.notice {
  margin: 0.6rem 0 0;
}
</style>
