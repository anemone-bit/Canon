<script setup lang="ts">
/**
 * 审核页（admin）：一个待审版本的全貌。
 *
 * 顶部：上传者、时间、状态、安装卡、扫描命中（标红）与剥离清单；中间：文件树 + 查看器，树上打和上一版相比的
 * 新增 / 改动 / 删除，右侧看差异；底部（只在 pending 时）「通过」「驳回」。驳回必须写备注（空白不算），
 * 通过的备注可空。成功后 Toast、刷新会话（侧栏待审角标跟着变）、回到 /skills?tab=pending。
 * 后端不让（比如别的 admin 已经审过）就把原因留在页面上，不跳走。
 */
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { ApiError, api } from '../api'
import AsyncBlock from '../components/AsyncBlock.vue'
import SkillCardView from '../components/skills/SkillCardView.vue'
import SkillFiles from '../components/skills/SkillFiles.vue'
import SkillFindings from '../components/skills/SkillFindings.vue'
import { when } from '../lib/contributions'
import { SKILL_STATUS_LABEL } from '../lib/skills'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { SkillVersionDetail } from '../types'

const route = useRoute()
const router = useRouter()
const store = useSession()
const toast = useToast()

const name = computed(() => String(route.params.name))
const version = computed(() => String(route.params.version))
const { data, loading, error, reload } = useAsync<SkillVersionDetail>(() => api.skillVersion(name.value, version.value), {
  watch: [name, version],
})

const note = ref('')
const busy = ref(false)
const problem = ref('')
const rejectBlocked = computed(() => !note.value.trim())

async function decide(decision: 'approve' | 'reject') {
  if (busy.value || (decision === 'reject' && rejectBlocked.value)) return
  busy.value = true
  problem.value = ''
  try {
    await api.reviewSkill(name.value, version.value, decision, note.value.trim())
    toast.push(decision === 'approve' ? `${name.value} ${version.value} 已上架。` : `${name.value} ${version.value} 已驳回。`, 'ok')
    void store.refresh()
    await router.push({ path: '/skills', query: { tab: 'pending' } })
  } catch (err) {
    problem.value = err instanceof ApiError || err instanceof Error ? err.message : '操作失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="mdpage skillreview">
    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <template v-if="data">
        <header class="reviewhead">
          <h1>
            <RouterLink :to="`/skills/${encodeURIComponent(data.skill)}`">{{ data.skill }}</RouterLink>
            <span class="num ver">{{ data.version }}</span>
          </h1>
          <p class="meta num">
            <span>上传者 {{ data.uploaded_by }}</span>
            <span>{{ when(data.uploaded_at) }}</span>
            <span class="badge" :class="data.status === 'pending' ? 'badge-warn' : 'badge-unknown'">
              {{ SKILL_STATUS_LABEL[data.status] }}
            </span>
            <span v-if="data.reviewed_by">审核人 {{ data.reviewed_by }}</span>
          </p>
          <p v-if="data.review_note" class="reviewnote">{{ data.review_note }}</p>
        </header>

        <section class="block">
          <h2>安装卡</h2>
          <SkillCardView :card="data.card" />
        </section>

        <section class="block">
          <h2>预检</h2>
          <SkillFindings :findings="data.findings" :stripped="data.stripped" />
        </section>

        <section class="block">
          <h2>文件{{ data.against ? `（与 ${data.against} 相比）` : '（第一个上架版本，全部算新增）' }}</h2>
          <SkillFiles
            :name="data.skill"
            :version="data.version"
            :files="data.files"
            :marks="data.changed"
            :diff-against="data.against"
          />
        </section>

        <section v-if="data.status === 'pending'" class="reviewbar" aria-label="审核">
          <label class="formfield">
            备注（驳回必填，通过可不填）
            <textarea v-model="note" rows="3" />
          </label>
          <p v-if="rejectBlocked" class="hint">驳回必须写备注，上传者会看到这句话。</p>
          <p v-if="problem" class="notice notice-bad" role="alert">{{ problem }}</p>
          <div class="btns">
            <button type="button" class="primary" :disabled="busy" @click="decide('approve')">通过</button>
            <button type="button" class="danger" :disabled="busy || rejectBlocked" @click="decide('reject')">驳回</button>
          </div>
        </section>
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.reviewhead h1 {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 0.6rem;
}
.ver {
  color: var(--fg-mid);
  font-size: 0.7em;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.2rem 1rem;
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.85rem;
}
.reviewnote {
  margin: 0.6rem 0 0;
  white-space: pre-wrap;
}
.block {
  margin-top: 1.6rem;
}
.block h2 {
  margin: 0 0 0.7rem;
  font-size: 1.05rem;
}
.reviewbar {
  position: sticky;
  bottom: 1rem;
  z-index: 5;
  display: grid;
  gap: 0.6rem;
  margin-top: 1.6rem;
  padding: 0.8rem 1rem;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
.reviewbar textarea {
  width: 100%;
}
.hint {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.notice {
  margin: 0;
}
.btns {
  display: flex;
  gap: 0.6rem;
}
</style>
