<script setup lang="ts">
/**
 * 技能详情：页头 + 页签。
 *
 * 页签写在地址栏 ?tab=（说明是默认，不写）：说明 / 安装卡 / 文件 / 版本 /（admin）设置。`tab` 直接从 route.query 算，
 * 非 admin 手敲 ?tab=settings 退回「说明」。说明、安装卡、文件都取自 shown_version（最新上架版；没有时负责人与 admin
 * 取最新一个非草稿版）。404（看不见 = 不存在）交给 AsyncBlock 说「没有这个东西」。
 *
 * 页头那一句「我装的」只看后端给的 install（actionLabel），另外只要 withdrawn_note 非空就把撤回原因写出来——
 * update 的时候 actionLabel 只说「→ 最新」，装的版本其实已经被撤回了，这件事不能被盖掉。
 * SKILL.md 渲染成的 HTML 由服务端的 markdown 渲染（关掉了内嵌 HTML）产出，经 DocBody 的 .doc-body 显示；
 * 除它以外，上传来的一切（安装卡、文件内容、changes、备注）都按文本显示。
 */
import { Blocks, Copy, Upload } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '../api'
import AsyncBlock from '../components/AsyncBlock.vue'
import DocBody from '../components/DocBody.vue'
import EmptyState from '../components/EmptyState.vue'
import SkillCardView from '../components/skills/SkillCardView.vue'
import SkillFiles from '../components/skills/SkillFiles.vue'
import SkillSettings from '../components/skills/SkillSettings.vue'
import SkillVersions from '../components/skills/SkillVersions.vue'
import UnderlineTabs from '../components/UnderlineTabs.vue'
import { copyText } from '../lib/clipboard'
import { actionLabel } from '../lib/skills'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { SkillDetail } from '../types'

type Tab = 'doc' | 'card' | 'files' | 'versions' | 'settings'

const route = useRoute()
const router = useRouter()
const store = useSession()
const toast = useToast()

const name = computed(() => String(route.params.name))
const { data, loading, error, reload } = useAsync<SkillDetail>(() => api.skill(name.value), { watch: name })

const isAdmin = computed(() => store.session?.is_admin === true)
const tab = computed<Tab>(() => {
  const t = route.query.tab
  if (t === 'card' || t === 'files' || t === 'versions') return t
  if (t === 'settings' && isAdmin.value) return 'settings'
  return 'doc'
})
const tabs = computed(() => [
  { value: 'doc', label: '说明' },
  { value: 'card', label: '安装卡' },
  { value: 'files', label: '文件' },
  { value: 'versions', label: '版本' },
  ...(isAdmin.value ? [{ value: 'settings', label: '设置' }] : []),
])

function pick(value: string) {
  void router.replace({ path: route.path, query: value === 'doc' ? {} : { tab: value } })
}

const label = computed(() => (data.value ? actionLabel(data.value.install, data.value.latest) : null))
const withdrawn = computed(() => {
  const s = data.value?.install
  if (!s || s.withdrawn_note === null) return null
  return `你装的 ${s.installed ?? ''} 已撤回：${s.withdrawn_note}`
})

const busy = ref(false)

/** 单个技能的安装提示词（不顺带接入）：签发失败与剪贴板不让写是两种处置，分开说（同技能列表）。 */
async function copyPrompt() {
  if (busy.value || !data.value?.latest) return
  busy.value = true
  try {
    let text: string
    try {
      text = (await api.skillInstallPrompt([{ name: name.value }], false)).prompt
    } catch (err) {
      toast.push(`签发失败：${err instanceof Error ? err.message : '请稍后重试'}`, 'bad')
      return
    }
    if (!(await copyText(text))) {
      toast.push('浏览器不让写剪贴板，没复制成功。换个浏览器，或用 https / localhost 打开再试。', 'bad')
      return
    }
    toast.push('已复制。粘给你的 agent 执行；下载链接 24 小时内有效。', 'ok')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="mdpage skilldetail">
    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <template v-if="data">
        <header class="skillhead">
          <div class="titlerow">
            <h1>{{ data.name }}</h1>
            <span v-if="data.status === 'archived'" class="badge badge-warn">已下架</span>
            <span v-if="data.needs_canon" class="tagchip">需要 canon</span>
          </div>
          <p v-if="data.description" class="desc">{{ data.description }}</p>
          <p class="meta num">
            <span>{{ data.latest ? `最新 ${data.latest}` : '暂无可装版本' }}</span>
            <span>负责人 {{ data.owner }}</span>
          </p>
          <p v-if="label" class="badge badge-info actionlabel">{{ label }}</p>
          <p v-if="withdrawn" class="notice notice-warn" data-testid="withdrawn">{{ withdrawn }}</p>
          <div class="headactions">
            <button type="button" class="primary" :disabled="busy || !data.latest" @click="copyPrompt">
              <Copy :size="15" aria-hidden="true" />复制安装提示词
            </button>
            <RouterLink v-if="data.can_manage" class="button" :to="`/skills/${encodeURIComponent(data.name)}/upload`">
              <Upload :size="15" aria-hidden="true" />传新版本
            </RouterLink>
          </div>
        </header>

        <UnderlineTabs :options="tabs" :model-value="tab" label="技能详情" panel="skill-panel" @update:model-value="pick" />

        <div id="skill-panel" role="tabpanel" :aria-labelledby="tabId('skill-panel', tab)">
          <template v-if="tab === 'settings'">
            <SkillSettings :detail="data" @changed="reload" />
          </template>
          <template v-else-if="tab === 'versions'">
            <SkillVersions :detail="data" @changed="reload" />
          </template>
          <EmptyState
            v-else-if="!data.shown_version || !data.card"
            :icon="Blocks"
            title="暂无可看的版本。"
            text="等有版本上架后，这里会显示说明、安装卡和文件。"
          />
          <DocBody v-else-if="tab === 'doc'" :html="data.skill_md_html" />
          <SkillCardView v-else-if="tab === 'card'" :card="data.card" />
          <SkillFiles v-else :name="data.name" :version="data.shown_version" :files="data.files" />
        </div>
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.skillhead {
  display: grid;
  gap: 0.5rem;
  margin-bottom: 1.2rem;
}
.titlerow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem;
}
.titlerow h1 {
  margin: 0;
  overflow-wrap: anywhere;
}
.desc {
  margin: 0;
  color: var(--fg-mid);
  line-height: 1.7;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.2rem 1rem;
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.85rem;
}
.actionlabel {
  justify-self: start;
  margin: 0;
}
.notice {
  margin: 0;
}
.headactions {
  display: flex;
  flex-wrap: wrap;
  gap: 0.6rem;
  margin-top: 0.3rem;
}
</style>
