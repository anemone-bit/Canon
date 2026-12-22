<script setup lang="ts">
import { computed } from 'vue'

import { copyText } from '../../lib/clipboard'
import { useToast } from '../../stores/toast'
import type { SettingsPayload } from '../../types'

/**
 * 「Lark 登录」卡片字段上方的信息块，只读、不碰表单：
 * 回调地址（带复制，要登记到 Lark 应用里）、没生效时缺什么、有几个账号只能用 Lark 登录，外加两句常驻提醒。
 *
 * 数据是后端按**已保存**的设置算的（`effective` / `missing` 与表单里没保存的字无关）：开关关着时 `missing` 为空，
 * 所以「还没有生效」只在开着且缺东西时出现。
 */
const props = defineProps<{ info: NonNullable<SettingsPayload['lark_login']> }>()

const toast = useToast()

const missingText = computed(() =>
  !props.info.effective && props.info.missing.length ? `还没有生效：缺 ${props.info.missing.join('、')}` : '',
)

async function copy() {
  const url = props.info.callback_url
  if (!url) return
  if (await copyText(url)) toast.push('已复制到剪贴板')
  else toast.push('浏览器不让复制，手动选中吧', 'warn')
}
</script>

<template>
  <div class="larkinfo">
    <div class="callback">
      <span class="fieldname">回调地址</span>
      <template v-if="info.callback_url">
        <div class="urlrow">
          <code class="callback-url">{{ info.callback_url }}</code>
          <button type="button" class="small" @click="copy">复制</button>
        </div>
        <span class="hint">登记到 Lark 应用的 开发配置 → 安全设置 → 重定向 URL</span>
      </template>
      <span v-else class="hint">先在部署里配 <code>CANON_PUBLIC_URL</code></span>
    </div>

    <p v-if="missingText" class="notice notice-warn">{{ missingText }}</p>
    <p v-if="info.passwordless > 0" class="notice notice-warn">
      有 {{ info.passwordless }} 个账号只能用 Lark 登录（没有密码）；关掉或换应用后，他们要找管理员重置密码才能登录
    </p>

    <ul class="reminders hint">
      <li>开了自助开通，能进站的人 = Lark 应用「可用范围」里的人</li>
      <li>换成另一个企业的应用后，大家的绑定都会失效，要重新绑定</li>
    </ul>
  </div>
</template>

<style scoped>
.larkinfo {
  display: flex;
  flex-direction: column;
  gap: 0.7rem;
  margin: 0 0 1rem;
}
.callback {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.35rem;
}
.fieldname {
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.urlrow {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  max-width: 100%;
}
.callback-url {
  min-width: 0;
  padding: 0.3rem 0.55rem;
  border-radius: var(--r-sm);
  background: var(--bg-sunken);
  color: var(--fg);
  font-size: 0.8125rem;
  word-break: break-all;
  user-select: all;
}
.larkinfo .notice {
  margin: 0;
}
.reminders {
  margin: 0;
  padding-left: 1.1rem;
}
</style>
