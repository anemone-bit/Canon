<script setup lang="ts">
/**
 * 版本页签：各版本、状态、这一版改了什么、时间。后端按看的人裁剪行——
 * 普通人只有已上架的，负责人与 admin 还有待审 / 驳回 / 撤回的；只有他们才收到 installs（安装人数）。
 * admin 在已上架的行上有「撤回」：弹框必须写原因（装了它的人会在列表里看到这句话），成功后通知父级重取。
 * changes 与各种备注都是上传者 / 管理员写的文字，按文本显示。
 */
import { ref } from 'vue'

import { ApiError, api } from '../../api'
import { when } from '../../lib/contributions'
import { SKILL_STATUS_LABEL } from '../../lib/skills'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { SkillDetail, SkillVersionRow, SkillVersionStatus } from '../../types'

const props = defineProps<{ detail: SkillDetail }>()
const emit = defineEmits<{ changed: [] }>()

const session = useSession()
const toast = useToast()

const root = ref<HTMLDialogElement | null>(null)
const target = ref<SkillVersionRow | null>(null)
const note = ref('')
const busy = ref(false)
const problem = ref('')

function tone(status: SkillVersionStatus): 'ok' | 'warn' | 'bad' | 'unknown' {
  if (status === 'listed') return 'ok'
  if (status === 'rejected' || status === 'yanked') return 'bad'
  if (status === 'pending' || status === 'withdrawn') return 'warn'
  return 'unknown'
}
function noteOf(v: SkillVersionRow): string | null {
  if (v.status === 'rejected') return v.review_note
  if (v.status === 'yanked') return v.yank_note
  return null
}

/** 每次打开都从头来：上一次写到一半的原因不该带进下一个版本。 */
function open(v: SkillVersionRow) {
  target.value = v
  note.value = ''
  problem.value = ''
  root.value?.showModal()
}

async function submit() {
  const v = target.value
  const text = note.value.trim()
  if (busy.value || !v || !v.version || !text) return
  busy.value = true
  problem.value = ''
  try {
    await api.yankSkill(props.detail.name, v.version, text)
    root.value?.close()
    toast.push(`${props.detail.name} ${v.version} 已撤回。`, 'ok')
    void session.refresh()
    emit('changed')
  } catch (err) {
    problem.value = err instanceof ApiError || err instanceof Error ? err.message : '操作失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <div class="versions">
    <ul class="vlist" aria-label="版本">
      <li v-for="v in detail.versions" :key="v.id" class="vrow" data-testid="version-row">
        <div class="vmain">
          <div class="l1">
            <strong class="num ver">{{ v.version ?? '未填' }}</strong>
            <span class="badge" :class="`badge-${tone(v.status)}`">{{ SKILL_STATUS_LABEL[v.status] }}</span>
            <span v-if="v.installs !== undefined" class="num installs">{{ v.installs }} 人安装</span>
          </div>
          <p v-if="v.changes" class="changes">{{ v.changes }}</p>
          <p v-if="noteOf(v)" class="note">{{ noteOf(v) }}</p>
          <p class="meta num">
            <span>{{ v.listed_at ? '上架于' : '上传于' }} {{ when(v.listed_at ?? v.uploaded_at) }}</span>
            <span>上传者 {{ v.uploaded_by }}</span>
          </p>
        </div>
        <button
          v-if="session.session?.is_admin && v.status === 'listed'"
          type="button"
          class="small ghost danger"
          @click="open(v)"
        >
          撤回
        </button>
      </li>
    </ul>

    <dialog ref="root" class="yankdlg" aria-labelledby="yank-title" @cancel.prevent="root?.close()">
      <form method="dialog" novalidate @submit.prevent="submit">
        <h2 id="yank-title">撤回 {{ detail.name }} {{ target?.version }}</h2>
        <p class="hint">装了这个版本的人会在技能列表里看到这句原因。撤回后不能再装它。</p>
        <label class="formfield">
          撤回原因（必填）
          <textarea v-model="note" rows="4" aria-required="true" />
        </label>
        <p v-if="problem" role="alert" class="notice notice-bad">{{ problem }}</p>
        <div class="btns">
          <button type="button" class="ghost" :disabled="busy" @click="root?.close()">取消</button>
          <button type="submit" class="primary danger" :disabled="busy || !note.trim()">
            {{ busy ? '撤回中…' : '确认撤回' }}
          </button>
        </div>
      </form>
    </dialog>
  </div>
</template>

<style scoped>
.vlist {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
.vrow {
  display: flex;
  align-items: flex-start;
  gap: 0.8rem;
  padding: 0.8rem 1rem;
}
.vrow + .vrow {
  border-top: 1px solid var(--line-soft);
}
.vmain {
  flex: 1;
  min-width: 0;
}
.l1 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.installs {
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.changes,
.note {
  margin: 0.3rem 0 0;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.note {
  color: var(--bad);
  font-size: 0.875rem;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.2rem 1rem;
  margin: 0.3rem 0 0;
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.yankdlg {
  width: min(28rem, calc(100vw - 2rem));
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
textarea {
  width: 100%;
}
.notice {
  margin: 0.6rem 0 0;
}
.btns {
  display: flex;
  justify-content: flex-end;
  gap: 0.6rem;
  margin-top: 1rem;
}
</style>
