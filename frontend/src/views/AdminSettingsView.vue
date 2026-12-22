<script setup lang="ts">
import { computed } from 'vue'

import AsyncBlock from '../components/AsyncBlock.vue'
import SettingsCard from '../components/admin/SettingsCard.vue'
import { api } from '../api'
import { GROUP_SPECS } from '../lib/settingsForm'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import type { SettingsGroup, SettingsPayload } from '../types'

/**
 * 系统设置：单栏，一组一张卡片，顺序按 GROUP_SPECS。
 *
 * 没配主密钥（secret_store 为假）时，带密钥字段的卡片整张只读，页面顶上说一句；没有密钥字段的三张（机器人问答、通知选项、其它）照常能改。
 * 「Lark 登录」那张要的两样附加数据（`roles` 角色多选的选项、`lark_login` 回调地址与生效状态）随 GET 一起来，原样转给卡片。
 * 卡片保存或恢复之后只换那一组（不重拉整页，别的卡片上没保存的字不能丢），并强制刷新会话：
 * `llm_ready` 之类跟着设置变，侧栏、问答页的提示要立刻对上。「Lark 登录」存完还要再单独刷新它的信息块（见 refreshLarkInfo）。
 */
const session = useSession()
const { data, loading, error, reload } = useAsync<SettingsPayload>(() => api.adminSettings())

const cards = computed(() =>
  GROUP_SPECS.flatMap((spec) => {
    const group = data.value?.groups.find((g) => g.key === spec.key)
    if (!group) return []
    return [{ spec, group, readOnly: !data.value!.secret_store && spec.fields.some((f) => f.kind === 'secret') }]
  }),
)

function replaced(saved: SettingsGroup) {
  const current = data.value
  if (!current) return
  data.value = { ...current, groups: current.groups.map((g) => (g.key === saved.key ? saved : g)) }
  // 会话刷不出来不碍事：设置已经存下了，侧栏的状态晚一点对上
  void session.load(true).catch(() => {})
  if (saved.key === 'lark_login') void refreshLarkInfo()
}

/**
 * Lark 登录存了 / 恢复了之后，卡片上「生效没有、缺什么」是后端按存之前的样子算的，要重拉一次。
 * 只换 roles 与 lark_login 这两块，groups 一个不动：别的卡片上没保存的字不能丢。拉不到就留着旧的，不碍事。
 */
async function refreshLarkInfo() {
  try {
    const fresh = await api.adminSettings()
    const current = data.value
    if (current) data.value = { ...current, roles: fresh.roles, lark_login: fresh.lark_login }
  } catch {
    // 信息块晚一点对上，设置已经存下了
  }
}
</script>

<template>
  <div class="adminpage">
    <h1>系统设置</h1>
    <AsyncBlock :loading="loading && !data" :error="error" width="880px" @retry="reload">
      <template v-if="data">
        <p v-if="!data.secret_store" class="notice notice-warn masterkey">
          要在后台保存密钥，先在部署里配 <code>CANON_SECRET_KEY</code>
        </p>
        <SettingsCard
          v-for="c in cards"
          :key="c.spec.key"
          :group="c.group"
          :spec="c.spec"
          :read-only="c.readOnly"
          :roles="data.roles"
          :lark-login="data.lark_login"
          @saved="replaced"
        />
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中（与访问管理、使用与审计一致）；设置是单栏表单，收窄一点读起来舒服。 */
.adminpage {
  max-width: 880px;
  margin-inline: auto;
}
.adminpage > h1 {
  margin-bottom: 0.9rem;
}
</style>
