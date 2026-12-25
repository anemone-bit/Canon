<script setup lang="ts">
/**
 * 审核台右栏：一份删除 / 移动提案。提案卡（ProposalCard）+ 审核键。
 *
 * 审核权 = 写权限且非本人，或 admin（admin 可自批，不变）。列表来自 scope=review，本来就只有
 * 我能审的；直接敲地址打开自己发起的，这里不画审核键、说一句要由别人来审——真正的门在后端（无权一律 404）。
 * 词沿用原审核台：「通过并落库」「拒绝」「重推（上次 push 失败）」；拒绝必须写理由（后端原话「拒绝必须写明理由」）。
 * 通过了但还没完成：常驻的黄色提示带上原因，与提案表单（ProposeView）同一句。
 *
 * 提案没有 actions 字段：审核键按状态画——只有待审的才有「通过 / 拒绝」，「已通过·待推送」的只有 admin 的重推
 * （它已经落库、只差推送，拒绝撤不掉它：后端回 409 COMMITTED_CANNOT_REJECT）。出错时后端那句话原样显示；409 再
 * 重取一次（别人可能刚批准了），键按最新状态换掉，状态真变了让列表也重拉；审核框收起时刚写的意见照样摆出来。
 * 等返回的时候人已经点开了别的：只提示、重拉列表，不碰眼前这一份。
 */
import { computed, inject, nextTick, reactive, ref, watch } from 'vue'

import AsyncBlock from '../AsyncBlock.vue'
import ProposalCard from './ProposalCard.vue'
import { LIST_CHANGED } from './listChanged'
import { ApiError, Unauthorized, api } from '../../api'
import { useStillHere } from '../../lib/stillHere'
import { useAsync } from '../../lib/useAsync'
import { useNav } from '../../stores/nav'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { Proposal } from '../../types'

const props = defineProps<{ id: number }>()
const emit = defineEmits<{ changed: [] }>()

const session = useSession()
const nav = useNav()
const toast = useToast()
const visit = useStillHere(() => props.id)
const listChanged = inject(LIST_CHANGED, () => emit('changed'))

const { data, loading, error, reload } = useAsync<Proposal>(() => api.proposal(props.id), {
  watch: () => props.id,
})

const note = ref('')
/** 正在等返回的提案：各等各的，上一份没返回不挡着审下一份。 */
const acting = reactive(new Set<number>())
const busy = computed(() => acting.has(props.id))
const actError = ref('')
const head = ref<HTMLElement | null>(null)

watch(
  () => props.id,
  () => {
    note.value = ''
    actError.value = ''
  },
)

const mine = computed(() => !!data.value && data.value.author === session.session?.user_id)
const isAdmin = computed(() => !!session.session?.is_admin)
const canAct = computed(() => data.value?.status === 'pending' && (isAdmin.value || !mine.value))
const canRetry = computed(() => data.value?.status === 'approved_pending_push' && isAdmin.value)

async function act(what: 'approve' | 'reject' | 'retry') {
  const p = data.value
  if (!p || busy.value) return
  const text = note.value.trim()
  if (what === 'reject' && !text) {
    actError.value = '拒绝必须写明理由。'
    return
  }
  const here = visit()
  acting.add(p.id)
  actError.value = ''
  try {
    const out =
      what === 'approve' ? await api.approve(p.id, text) : what === 'reject' ? await api.reject(p.id, text) : await api.retryPush(p.id)
    if (out.publish_error) toast.push(`提案 #${p.id} 已通过，但还没完成：${out.publish_error}`, 'warn', true)
    else if (out.commit_sha) toast.push(`提案 #${p.id} 已落库：${out.commit_sha.slice(0, 10)}`, 'ok')
    else toast.push(what === 'reject' ? `提案 #${p.id} 已拒绝` : `提案 #${p.id} 已处理`, 'ok')
    listChanged()
    void session.refresh()
    if (what !== 'reject') void nav.refresh()
    if (!here()) return
    note.value = ''
    await reload()
    await nextTick()
    if (here()) head.value?.focus()
  } catch (err) {
    const why = err instanceof ApiError ? err.message : '操作失败'
    if (!here()) {
      // 会话没了的那一种不必说：人已经在登录页了
      if (!(err instanceof Unauthorized)) toast.push(`提案 #${p.id}：${why}`, 'bad', true)
      return
    }
    actError.value = why
    // 409：状态可能已经变了（比如别人刚批准、commit 已记下只等推送——COMMITTED_CANNOT_REJECT）。重取一次，
    // 审核键按最新状态画；状态真变了，列表那一行也要换（changed）。写的意见不清。
    if (err instanceof ApiError && err.status === 409) {
      const before = p.status
      await reload()
      if (here() && data.value && data.value.status !== before) listChanged()
    }
  } finally {
    acting.delete(p.id)
  }
}
</script>

<template>
  <div class="preview">
    <AsyncBlock :loading="loading && data?.id !== id" :error="error" :rows="6" width="none" @retry="reload">
      <div v-if="data" class="pr">
        <!-- 动作完成后焦点的落点：提案卡的标题在子组件里，这里放一个看不见的锚 -->
        <span ref="head" tabindex="-1" class="sr-only">提案 #{{ data.id }}</span>
        <ProposalCard :p="data" />

        <p v-if="data.status === 'pending' && mine && !isAdmin" class="notice self">
          这是你自己发起的提案，要由另一位写权限者或管理员来审。
        </p>

        <section v-if="canAct || canRetry" class="acts" aria-label="审核">
          <label v-if="canAct" class="formfield">
            审核意见（拒绝时必填）
            <textarea v-model="note" rows="2" maxlength="2000" />
          </label>
          <div class="btns">
            <template v-if="canAct">
              <button type="button" class="primary" :disabled="busy" @click="act('approve')">通过并落库</button>
              <button type="button" class="danger" :disabled="busy" @click="act('reject')">拒绝</button>
            </template>
            <button v-if="canRetry" type="button" :disabled="busy" @click="act('retry')">重推（上次 push 失败）</button>
          </div>
        </section>
        <!-- 不放在 .acts 里：409 重取后审核键可能都没了，原因照样要看得到 -->
        <div v-if="actError" class="failure" role="alert">
          <p class="notice notice-bad">{{ actError }}</p>
          <!-- 状态已经变了、审核框收起了：刚写的意见别就这么没了（要再提一条删除 / 移动时用得上） -->
          <figure v-if="!canAct && note.trim()" class="kept">
            <figcaption>你刚写的审核意见</figcaption>
            <blockquote>{{ note }}</blockquote>
          </figure>
        </div>
      </div>
    </AsyncBlock>
  </div>
</template>

<style scoped>
.pr {
  display: grid;
  gap: 1rem;
}
.notice {
  margin: 0;
}
.failure {
  display: grid;
  gap: 0.5rem;
}
.kept {
  margin: 0;
}
.kept figcaption {
  margin-bottom: 0.25rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.kept blockquote {
  margin: 0;
  padding: 0.45rem 0.7rem;
  border-radius: var(--r);
  background: var(--bg-soft);
  color: var(--fg-mid);
  font-size: 0.86rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.acts {
  display: grid;
  gap: 0.6rem;
  padding-top: 0.9rem;
  border-top: 1px solid var(--line-soft);
}
.btns {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
</style>
