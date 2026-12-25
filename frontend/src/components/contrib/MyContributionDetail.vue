<script setup lang="ts">
/**
 * 我的贡献 · 一条的详情：原文、审核结果、时间线；提交人自己的两个动作——
 * 撤回（只能撤还没审的）、重新打开（30 天内，必须写理由）。能不能做以后端给的 actions 为准
 * （lib/contributions 的 buttonsFor 再跟状态机取交集）。
 *
 * 打开即已读：后端在详情接口里标；这里载入后告诉列表「看过了」（seen），并重取会话让侧栏的
 * 未读数跟着变。撤回要确认（AskDialog）：撤了审核人就看不到，想再提只能重新提交。
 *
 * 出错一律把后端那句话原样给人看，理由框里的字留着。409 先重取详情：撤回时状态没变，就是另一位审核人正在采纳
 * 这条（LANDING_BUSY 占位，最多 10 分钟），给「重试」（不再问一遍确认）与「刷新」；状态变了就只显示原因。
 * 等返回的时候人已经点开了别的：只提示、重拉列表，不碰眼前这一条。
 */
import { computed, inject, nextTick, reactive, ref, watch } from 'vue'

import AskDialog from '../AskDialog.vue'
import AsyncBlock from '../AsyncBlock.vue'
import DiffView from '../DiffView.vue'
import ContributionBody from './ContributionBody.vue'
import ContributionTimeline from './ContributionTimeline.vue'
import { LIST_CHANGED } from './listChanged'
import { ApiError, Unauthorized, api } from '../../api'
import {
  type ActionButton,
  buttonsFor,
  doneText,
  statusBadge,
  targetLabel,
  typeLabel,
  when,
} from '../../lib/contributions'
import { useStillHere } from '../../lib/stillHere'
import { useAsync } from '../../lib/useAsync'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { ContributionDetail, ContributionVerb } from '../../types'

const props = defineProps<{ id: number }>()
const emit = defineEmits<{ seen: [key: string]; changed: [] }>()

const session = useSession()
const toast = useToast()
const visit = useStillHere(() => props.id)
const listChanged = inject(LIST_CHANGED, () => emit('changed'))

const { data, loading, error, reload } = useAsync<ContributionDetail>(() => api.contribution(props.id), {
  watch: () => props.id,
})

watch(data, (d) => {
  if (!d) return
  emit('seen', `c${d.id}`)
  void session.refresh()
})

const buttons = computed(() => (data.value ? buttonsFor(data.value, 'mine') : []))
const needsNote = computed(() => buttons.value.some((b) => b.needsNote))
const status = computed(() => (data.value ? statusBadge(data.value.status) : null))

const note = ref('')
/** 正在等返回的条目：各等各的。 */
const acting = reactive(new Set<number>())
const busy = computed(() => acting.has(props.id))
const actError = ref('')
/** 撤回撞上「另一位审核人正在采纳」（LANDING_BUSY）：可以原样再来一次的那个动作 */
const retryable = ref<ActionButton | null>(null)
const ask = ref<InstanceType<typeof AskDialog> | null>(null)
const headEl = ref<HTMLElement | null>(null)

watch(
  () => props.id,
  () => {
    note.value = ''
    actError.value = ''
    retryable.value = null
  },
)

function refresh() {
  actError.value = ''
  retryable.value = null
  void reload()
}

/** 已经确认过一次了：重试不再弹确认框 */
function retryLast() {
  if (retryable.value) void act(retryable.value, true)
}

async function act(b: ActionButton, confirmed = false) {
  const c = data.value
  if (!c || busy.value) return
  const here = visit()
  const text = note.value.trim()
  if (b.needsNote && !text) {
    actError.value = `${b.label}要写理由。`
    return
  }
  if (b.action === 'withdraw' && !confirmed) {
    const ok = await ask.value?.ask({
      title: '撤回这条反馈',
      message: '撤回后审核人就看不到它了；想再提只能重新提交。',
      confirmLabel: '撤回',
      danger: true,
    })
    if (!ok || !here()) return
  }
  acting.add(c.id)
  actError.value = ''
  retryable.value = null
  try {
    const verb = b.action as ContributionVerb
    await api.contributionAct(c.id, verb, b.needsNote ? { note: text } : {})
    toast.push(doneText(verb), 'ok')
    listChanged()
    void session.refresh()
    if (!here()) return
    note.value = ''
    await reload()
    // 原来那颗键多半没了：焦点交给标题，不掉到 <body>
    await nextTick()
    if (here()) headEl.value?.focus()
  } catch (err) {
    const why = err instanceof ApiError ? err.message : '操作失败'
    if (!here()) {
      // 会话没了的那一种不必说：人已经在登录页了
      if (!(err instanceof Unauthorized)) toast.push(`贡献 #${c.id}：${why}`, 'bad', true)
      return
    }
    actError.value = why
    // 409：先按最新的详情把页面换掉。撤回时状态没变 = 另一位审核人正在采纳（LANDING_BUSY），过一会儿能再试
    if (err instanceof ApiError && err.status === 409) {
      const before = c.status
      await reload()
      if (here() && b.action === 'withdraw' && data.value?.status === before) retryable.value = b
    }
  } finally {
    acting.delete(c.id)
  }
}
</script>

<template>
  <div class="minedetail">
    <AsyncBlock :loading="loading && data?.id !== id" :error="error" :rows="6" width="none" @retry="reload">
      <article v-if="data" class="mine">
        <header class="chead">
          <h2 ref="headEl" tabindex="-1" class="ctitle">
            贡献 #{{ data.id }}
            <span v-if="status" class="badge" :class="`badge-${status.tone}`">{{ status.label }}</span>
          </h2>
          <p class="meta">
            {{ typeLabel(data.type) }} ·
            <RouterLink v-if="data.target_basename && data.target_exists" :to="`/doc/${data.target_basename}`">{{ data.target_basename }}</RouterLink>
            <template v-else>{{ targetLabel(data.target_basename, data.target_dir) }}</template>
            · {{ when(data.created_at) }}
          </p>
        </header>

        <p v-if="data.status === 'rejected' && data.review_note" class="notice notice-bad">
          <strong>驳回理由：</strong>{{ data.review_note }}
        </p>
        <p v-else-if="data.review_note" class="notice"><strong>审核备注：</strong>{{ data.review_note }}</p>
        <p v-if="data.commit_sha && data.target_basename" class="landed">
          <RouterLink :to="{ path: `/history/${data.target_basename}`, query: { sha: data.commit_sha } }">
            看这次修改（{{ data.commit_sha.slice(0, 10) }}）
          </RouterLink>
        </p>

        <ContributionBody :c="data" />

        <section v-if="data.draft_diff" class="block" aria-label="草稿">
          <h3 class="lbl">预处理起草的修改</h3>
          <DiffView :diff="data.draft_diff" />
        </section>

        <section v-if="buttons.length" class="acts" aria-label="操作">
          <label v-if="needsNote" class="formfield">
            理由
            <textarea v-model="note" rows="2" maxlength="2000" placeholder="写清楚为什么还不对，审核人会看到" />
          </label>
          <div class="btns">
            <button
              v-for="b in buttons"
              :key="b.action"
              type="button"
              :class="b.kind === 'danger' ? 'danger' : b.kind === 'primary' ? 'primary' : ''"
              :disabled="busy"
              @click="act(b)"
            >
              {{ b.label }}
            </button>
          </div>
        </section>
        <!-- 不放在 .acts 里：409 之后按钮可能都没了，原因照样要看得到 -->
        <div v-if="actError" class="failure" role="alert">
          <p class="notice notice-bad">{{ actError }}</p>
          <div v-if="retryable" class="btns">
            <button type="button" :disabled="busy" @click="retryLast">重试</button>
            <button type="button" class="ghost" :disabled="busy" @click="refresh">刷新</button>
          </div>
        </div>

        <section class="block">
          <h3 class="lbl">时间线</h3>
          <ContributionTimeline :events="data.events" />
        </section>
      </article>
    </AsyncBlock>
    <AskDialog ref="ask" />
  </div>
</template>

<style scoped>
.mine {
  display: grid;
  gap: 1rem;
}
.ctitle {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin: 0;
  font-size: 1.06rem;
}
.ctitle:focus {
  outline: none;
}
.meta {
  margin: 0.25rem 0 0;
  color: var(--fg-dim);
  font-size: 0.84rem;
  overflow-wrap: anywhere;
}
.notice {
  margin: 0;
}
.landed {
  margin: 0;
  font-size: 0.9rem;
}
.block {
  display: grid;
  gap: 0.4rem;
}
.lbl {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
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
.failure {
  display: grid;
  gap: 0.5rem;
}
</style>
