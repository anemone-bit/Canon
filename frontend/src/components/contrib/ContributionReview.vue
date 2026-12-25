<script setup lang="ts">
/**
 * 审核台右栏：一条贡献。
 *
 * 从上到下：贡献原文 → 预处理卡 → 草稿 diff（含事实改动迹象的提醒）→ 草稿的闸门结论 → 动作。
 * 动作 = 后端给的 actions ∩ 状态机（lib/contributions 的 buttonsFor）：待审核时采纳并落库 / 编辑后采纳 /
 * 转入待修复 / 重新预处理 / 驳回；待修复时认领 / 我来改 / 释放认领 / 判定无需修改。
 *
 * 编辑器（复用 SourceEditor）：编辑后采纳载入「草稿应用后的全文」（没有草稿或过期就载入当前原文）；
 * 我来改载入当前原文。提交时总把载入时的版本号带上（adopt / fix 的 base_version），后端据此判冲突。
 *
 * 出错的出路按状态码与最新状态定，不按文案：409 有四种（草稿过期、编辑器里那份
 * 版本冲突、目标没了、状态变了），先重取详情再分——直接采纳、草稿已过期 → 「重新预处理」「在最新版上手动编辑」
 * 两个选择；编辑器里交上去的、目标还在、状态没变、且 detail 带结构化的 `code: "conflict"`（只有落库失败的
 * 版本冲突才带；「刚被别人认领」「状态变了」没有）→ 版本冲突，给「载入最新版」（后端那句话已经说了不会自动合并、
 * 先复制留底——「绝不自动三方合并」；载入前把编辑器里那份留在一个只读的「你刚才的版本」里，字不会丢）；
 * 重取后已经不是该处理的状态 → 编辑器收起，不留一颗交不上去的键；采纳 / 转入待修复 / 驳回撞上 409、重取后状态
 * 没变、又不是上面两种 → 另一位审核人正在采纳这条（落库占位 LANDING_BUSY，最多 10 分钟），给「重试」
 * 「刷新」，备注与编辑器都留着；其余（刚被别人认领、admin 释放别人刚动过的认领 CLAIM_FRESH……）只显示原因。
 * 待审核的条目上出现 claimed_by，就是那位审核人正在落库，标题下写「X 正在采纳这条」。422：按文件给闸门报告，`errors` /
 * `conflicts` 逐条列出，编辑器留着。403（只读 token、没有这个目录的写权限）与 503（写锁忙、未就绪）：原因原样
 * 显示，什么都不重试。
 *
 * 编辑器里没保存的字不丢（lib/useUnsaved）：换一条、走开先问，底稿留在这个标签页里，回来问要不要恢复。恢复的
 * 仍按打开时的版本交，这期间文档被改过就走上面版本冲突那条路。编辑器得收起的时候（别人已经处理了这条），
 * 改过的字只读留在「你刚才的版本」里。
 *
 * 每次动作成功：提示（采纳与修复带这一次的 commit）、通知列表重拉（changed）、重取详情与会话（侧栏角标），
 * 焦点交给标题——原来那颗键多半已经没了。采纳、修复要等 git 落库，等的时候人常常已经点开了下一条：那时只提示、
 * 重拉列表，不碰眼前这一条；没成的原因也走提示，写明是哪一条。
 */
import { TriangleAlert } from 'lucide-vue-next'
import { computed, inject, nextTick, reactive, ref, watch } from 'vue'

import AskDialog from '../AskDialog.vue'
import AsyncBlock from '../AsyncBlock.vue'
import DiffView from '../DiffView.vue'
import DraftOffer from '../DraftOffer.vue'
import PreviousText from '../PreviousText.vue'
import SourceEditor from '../SourceEditor.vue'
import ContributionBody from './ContributionBody.vue'
import ContributionTimeline from './ContributionTimeline.vue'
import GateReport from './GateReport.vue'
import TriageCard from './TriageCard.vue'
import { LIST_CHANGED } from './listChanged'
import { ApiError, Unauthorized, api } from '../../api'
import {
  type ActionButton,
  actorLabel,
  buttonsFor,
  commitOf,
  doneText,
  gateReportOf,
  problemsOf,
  reporterLine,
  statusBadge,
  targetLabel,
  typeLabel,
  when,
} from '../../lib/contributions'
import { type Draft, sameText, withOlder } from '../../lib/draft'
import { useStillHere } from '../../lib/stillHere'
import { useAsync } from '../../lib/useAsync'
import { type Editing as Unsaved, useUnsaved } from '../../lib/useUnsaved'
import { useNav } from '../../stores/nav'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { ContributionDetail, ContributionVerb, GateFileReport } from '../../types'

const props = defineProps<{ id: number }>()
const emit = defineEmits<{ changed: [] }>()

const session = useSession()
const nav = useNav()
const toast = useToast()
const visit = useStillHere(() => props.id)
const listChanged = inject(LIST_CHANGED, () => emit('changed'))

const { data, loading, error, reload } = useAsync<ContributionDetail>(() => api.contribution(props.id), {
  watch: () => props.id,
})

interface Failure {
  message: string
  gates: GateFileReport[]
  /** errors / conflicts 逐条（lib/contributions 的 problemsOf） */
  problems: string[]
  /** 直接采纳撞上 409、重取后草稿确实过期了 */
  stale: boolean
  /** 编辑器里交上去的撞上 409、目标还在、状态没变、带 code: "conflict"：文档在打开编辑器之后被改过 */
  conflict: boolean
  /** 另一位审核人正在采纳（LANDING_BUSY）：可以原样再来一次的动作；fromEditor = 从编辑器交的 */
  retry: { verb: ContributionVerb; fromEditor: boolean } | null
}

interface Editing {
  mode: 'adopt' | 'fix'
  text: string
  /** 编辑器载入时的正文，拿来判改没改过；从底稿恢复的没有这一份，一律算改过 */
  loaded: string | null
  /** 编辑器载入时的版本：提交时作 base_version */
  base: string | null
  loading: boolean
}

const note = ref('')
/** 正在等返回的条目：各等各的，上一条没返回不挡着审下一条。 */
const acting = reactive(new Set<number>())
const busy = computed(() => acting.has(props.id))
const failure = ref<Failure | null>(null)
const editing = ref<Editing | null>(null)
/** 编辑器换成了最新的、或者只能收起时，人写的那一份：只读留着，让人把自己的改动复制回去（字不能丢）。 */
const previous = ref<string | null>(null)
/** 上次没保存的那一份：等人决定恢复还是丢掉。 */
const offer = ref<Draft | null>(null)
const headEl = ref<HTMLElement | null>(null)
const dialog = ref<InstanceType<typeof AskDialog> | null>(null)
/** 每开一次编辑器、取消一次、换一条都 +1：晚到的原文认得出自己过期了。 */
let opening = 0

/** 编辑器里改过没有；原文还在路上时没有可留的。 */
const changed = computed(() => {
  const e = editing.value
  return !!e && !e.loading && (e.loaded === null || !sameText(e.text, e.loaded))
})

const draftOf = (id: number) => `contribution:${id}`
const unsaved = useUnsaved({
  current: unsavedNow,
  busy: () => busy.value,
  // 审核台里别的地址参数变了不算
  leaves: (to, from) => to.params.id !== from.params.id,
  dialog,
})

function unsavedNow(): Unsaved | null {
  const e = editing.value
  if (!e && previous.value === null) return null
  return {
    what: draftOf(props.id),
    base: e?.base ?? '',
    content: e?.text ?? '',
    previous: previous.value,
    changed: changed.value,
    extra: { note: note.value },
  }
}

// 换了一条：上一条的备注、错误、编辑器都不该带过来。
watch(
  () => props.id,
  () => {
    note.value = ''
    failure.value = null
    offer.value = null
    closeEditor()
  },
)

// 载入了一条：上次在这里没保存的还在，就问一句。
watch(data, (c) => {
  if (c?.id === props.id && !editing.value && previous.value === null) offer.value = unsaved.find(draftOf(c.id))
})

const buttons = computed(() => (data.value ? buttonsFor(data.value, 'review') : []))
const status = computed(() => (data.value ? statusBadge(data.value.status) : null))
const editorLabel = computed(() =>
  data.value?.target_basename ? `${data.value.target_basename} 全文（含 frontmatter）` : '全文（含 frontmatter）',
)

function fail(message: string, extra: Partial<Failure> = {}) {
  failure.value = { message, gates: [], problems: [], stale: false, conflict: false, retry: null, ...extra }
}

function closeEditor() {
  opening += 1
  editing.value = null
  previous.value = null
}

async function startEdit(mode: 'adopt' | 'fix', fromRaw = false) {
  const c = data.value
  if (!c?.target_basename) return
  const mine = ++opening
  failure.value = null
  // 没理会「上次没保存的改动还在」就又打开了编辑器：那一份放在旁边，不丢
  if (offer.value) previous.value = withOlder(offer.value.content, offer.value.previous)
  offer.value = null
  if (mode === 'adopt' && !fromRaw && c.draft_content !== null && !c.draft_stale && c.draft_base_version) {
    editing.value = { mode, text: c.draft_content, loaded: c.draft_content, base: c.draft_base_version, loading: false }
    return
  }
  editing.value = { mode, text: '', loaded: '', base: null, loading: true }
  try {
    const raw = await api.docRaw(c.target_basename)
    if (mine !== opening) return
    editing.value = { mode, text: raw.raw, loaded: raw.raw, base: raw.version, loading: false }
  } catch (err) {
    if (mine !== opening) return
    editing.value = null
    fail(err instanceof ApiError ? err.message : '载入原文失败')
  }
}

/** 恢复上次没保存的那一份；这条已经不归我改了，就只读给看。 */
function restore() {
  const left = offer.value
  if (!left) return
  offer.value = null
  const can = (action: ActionButton['action']) => buttons.value.some((b) => b.action === action)
  const mode = can('adopt_edit') ? 'adopt' : can('fix') ? 'fix' : null
  if (!mode) {
    previous.value = withOlder(left.content, left.previous)
    return
  }
  opening += 1
  failure.value = null
  note.value ||= String(left.extra.note ?? '')
  previous.value = left.previous
  editing.value = { mode, text: left.content, loaded: null, base: left.base || null, loading: false }
}

function discard() {
  unsaved.drop(draftOf(props.id))
  offer.value = null
}

async function cancelEdit() {
  if (changed.value || previous.value !== null) {
    const sure = await dialog.value?.ask({
      title: '丢掉这些改动？',
      message: '取消编辑之后找不回来。',
      confirmLabel: '丢掉',
      cancelLabel: '接着改',
      danger: true,
    })
    if (!sure) return
    unsaved.drop(draftOf(props.id))
  }
  closeEditor()
}

async function run(verb: ContributionVerb, body: Record<string, unknown>) {
  const c = data.value
  if (!c || busy.value) return
  const here = visit()
  acting.add(c.id)
  failure.value = null
  try {
    const out = await api.contributionAct(c.id, verb, body)
    // 只有采纳与修复回的是这一次的落库结果；别的动作回详情，里面的 commit_sha 是以前那次的
    const sha = verb === 'adopt' || verb === 'fix' ? commitOf(out) : null
    toast.push(sha ? `${doneText(verb)}（commit ${sha}）` : doneText(verb), 'ok')
    listChanged()
    void session.refresh()
    if (verb === 'adopt' || verb === 'fix') {
      void nav.refresh()
      unsaved.drop(draftOf(c.id))
    }
    if (!here()) return
    note.value = ''
    closeEditor()
    await reload()
    await nextTick()
    if (here()) headEl.value?.focus()
  } catch (err) {
    // 409 有四种，文案不拿来分辨：先按最新的详情把页面换掉，再看该给哪条出路
    if (here() && err instanceof ApiError && err.status === 409) await reload()
    if (!here()) {
      // 会话没了的那一种不必说：人已经在登录页了
      const why = err instanceof ApiError ? err.message : '操作失败'
      if (!(err instanceof Unauthorized)) toast.push(`贡献 #${c.id}：${why}`, 'bad', true)
      return
    }
    if (!(err instanceof ApiError)) {
      fail('操作失败')
      return
    }
    const fresh = data.value
    const fromEditor = 'content' in body
    const live = !!fresh && fresh.target_exists && fresh.status === (verb === 'fix' ? 'todo' : 'pending')
    // 重取后已经不是该处理的状态（被驳回、已落库、目标没了）：编辑器收起，不留一颗交不上去的「采纳 / 修复并落库」
    if (err.status === 409 && !live) {
      setAside()
      editing.value = null
    }
    const stale = err.status === 409 && verb === 'adopt' && !fromEditor && live && !!fresh?.draft_stale
    // 版本冲突才给「载入最新版」：落库失败的 409 带结构化的 code（不是文案）；「刚被别人认领」「状态变了」没有
    const conflict =
      err.status === 409 && fromEditor && live && (err.detail as { code?: unknown } | undefined)?.code === 'conflict'
    // 状态没变、也不是草稿过期或版本冲突：另一位审核人正在采纳这条（LANDING_BUSY，落库占位最多 10 分钟）。
    // 只有采纳 / 转入待修复 / 驳回会撞上它；修复、释放认领各有各的 409（刚被别人认领、CLAIM_FRESH），只显示原因
    const landing = verb === 'adopt' || verb === 'todo' || verb === 'reject'
    fail(err.message, {
      gates: gateReportOf(err.detail),
      problems: problemsOf(err.detail),
      stale,
      conflict,
      retry: err.status === 409 && live && landing && !stale && !conflict ? { verb, fromEditor } : null,
    })
  } finally {
    acting.delete(c.id)
  }
}

/** 编辑器里改过的字放到旁边，只读留着；没改过就不用留。 */
function setAside() {
  if (changed.value && editing.value) previous.value = withOlder(editing.value.text, previous.value)
}

/** 版本冲突之后：把编辑器换成最新原文（不自动合并）；换之前把刚才那份只读留着。 */
function loadLatest() {
  setAside()
  void startEdit(editing.value?.mode ?? 'fix', true)
}

function withNote(): Record<string, unknown> {
  const text = note.value.trim()
  return text ? { note: text } : {}
}

/** 另一位审核人正在采纳（LANDING_BUSY）：同一个动作再来一次——备注、编辑器里的字都还在，照现在的再发。 */
function retryLast() {
  const r = failure.value?.retry
  if (!r) return
  if (r.fromEditor) submitEdit()
  else void run(r.verb, withNote())
}

/** 不重试，按最新状态看：只重取详情，备注与编辑器照旧留着。 */
function refresh() {
  failure.value = null
  void reload()
}

function onButton(b: ActionButton) {
  if (b.action === 'adopt_edit') {
    void startEdit('adopt')
    return
  }
  if (b.action === 'fix') {
    void startEdit('fix')
    return
  }
  if (b.needsNote && !note.value.trim()) {
    fail(`${b.label}必须写理由。`)
    return
  }
  const verb = b.action as ContributionVerb
  void run(verb, verb === 'adopt' || verb === 'todo' || b.needsNote ? withNote() : {})
}

function submitEdit() {
  const e = editing.value
  if (!e || e.loading) return
  void run(e.mode, { content: e.text, base_version: e.base, ...withNote() })
}
</script>

<template>
  <div class="creview">
    <AsyncBlock :loading="loading && data?.id !== id" :error="error" :rows="8" width="none" @retry="reload">
      <article v-if="data" class="cr">
        <header class="chead">
          <h2 ref="headEl" tabindex="-1" class="ctitle">
            贡献 #{{ data.id }}
            <span class="tagchip">{{ typeLabel(data.type) }}</span>
            <span v-if="status" class="badge" :class="`badge-${status.tone}`">{{ status.label }}</span>
          </h2>
          <p class="meta">
            <RouterLink v-if="data.target_basename && data.target_exists" :to="`/doc/${data.target_basename}`">{{ data.target_basename }}</RouterLink>
            <template v-else>{{ targetLabel(data.target_basename, data.target_dir) }}</template>
            · {{ actorLabel(data.author) }}<template v-if="data.channel === 'mcp'">（经 {{ data.agent_name || 'MCP' }}）</template>
            · {{ when(data.created_at) }}
          </p>
          <!-- 机器人代提的：谁在 Lark 里报的。只认 author 与 reporter_*，机器人可能已经删了 -->
          <p v-if="reporterLine(data)" class="meta reporter">{{ reporterLine(data) }}</p>
          <!-- 待审核的条目带 claimed_by = 那位审核人正在采纳、落库中（落库占位，最多 10 分钟） -->
          <p v-if="data.claimed_by && data.status === 'pending'" class="meta claim">{{ data.claimed_by }} 正在采纳这条（落库中）</p>
          <p v-else-if="data.claimed_by" class="meta claim">认领人 {{ data.claimed_by }}<template v-if="data.claim_expires_at">（{{ when(data.claim_expires_at) }} 前不修就自动释放）</template></p>
        </header>

        <p v-if="data.target_basename && !data.target_exists" class="notice notice-warn has-icon">
          <TriangleAlert :size="16" aria-hidden="true" /><span>目标文档已不存在（被删除或改名了）：驳回并注明即可。</span>
        </p>

        <DraftOffer v-if="offer" :at="offer.saved_at" @restore="restore" @drop="discard" />

        <ContributionBody :c="data" />
        <TriageCard :t="data.triage" :triage-status="data.triage_status" />

        <section v-if="data.draft_diff" class="block" aria-label="草稿">
          <h3 class="lbl">草稿 diff</h3>
          <p v-if="data.draft_stale" class="notice notice-warn">
            草稿基于的版本已过期：文档在预处理之后被改过。可以重新预处理，或在最新版上手动编辑。
          </p>
          <ul v-if="data.triage?.warnings.length" class="warns">
            <li v-for="(w, i) in data.triage.warnings" :key="i" class="notice notice-warn has-icon">
              <TriangleAlert :size="16" aria-hidden="true" /><span>{{ w }}</span>
            </li>
          </ul>
          <DiffView :diff="data.draft_diff" />
          <div v-if="data.triage?.gate_report.length" class="block">
            <h4 class="lbl">闸门结论</h4>
            <GateReport :report="data.triage.gate_report" />
          </div>
        </section>

        <section v-if="editing" class="block editbox" aria-label="编辑">
          <p class="hint">
            {{ editing.mode === 'adopt' ? '改好之后点「采纳并落库」。' : '修好之后点「修复并落库」，这条反馈随即变成「已修复」。' }}
          </p>
          <div v-if="editing.loading" aria-busy="true">
            <div v-for="i in 5" :key="i" class="skeleton" :style="{ width: `${90 - i * 8}%` }" />
          </div>
          <SourceEditor v-else v-model="editing.text" class="editor-limit" :label="editorLabel" required :disabled="busy" />
        </section>
        <PreviousText v-if="previous !== null" :text="previous" />

        <section v-if="buttons.length || editing" class="acts" aria-label="审核">
          <label class="formfield">
            {{ editing ? '说明（选填，写进提交说明）' : '审核备注（驳回、判定无需修改时必填）' }}
            <textarea v-model="note" rows="2" maxlength="2000" />
          </label>
          <div class="btns">
            <template v-if="editing">
              <button type="button" class="primary" :disabled="busy || editing.loading" @click="submitEdit">
                {{ editing.mode === 'adopt' ? '采纳并落库' : '修复并落库' }}
              </button>
              <button type="button" class="ghost" :disabled="busy" @click="cancelEdit">取消编辑</button>
            </template>
            <template v-else>
              <button
                v-for="b in buttons"
                :key="b.action"
                type="button"
                :class="b.kind === 'primary' ? 'primary' : b.kind === 'danger' ? 'danger' : ''"
                :disabled="busy"
                @click="onButton(b)"
              >
                {{ b.label }}
              </button>
            </template>
          </div>
        </section>

        <div v-if="failure" class="failure" role="alert">
          <p class="notice notice-bad">{{ failure.message }}</p>
          <ul v-if="failure.problems.length" class="problems">
            <li v-for="(p, i) in failure.problems" :key="i">{{ p }}</li>
          </ul>
          <div v-if="failure.stale" class="btns">
            <button v-if="data.actions.includes('retriage')" type="button" @click="run('retriage', {})">重新预处理</button>
            <button type="button" @click="startEdit('adopt', true)">在最新版上手动编辑</button>
          </div>
          <!-- 「不会自动合并、先复制留底」后端那句话已经说了（STALE_EDIT），这里只给按钮 -->
          <div v-if="failure.conflict" class="btns">
            <button type="button" @click="loadLatest">载入最新版</button>
          </div>
          <!-- 另一位审核人正在采纳（LANDING_BUSY）：等一会儿再试，或刷新看最新状态 -->
          <div v-if="failure.retry" class="btns">
            <button type="button" :disabled="busy" @click="retryLast">重试</button>
            <button type="button" class="ghost" :disabled="busy" @click="refresh">刷新</button>
          </div>
          <GateReport v-if="failure.gates.length" :report="failure.gates" />
        </div>

        <section class="block">
          <h3 class="lbl">时间线</h3>
          <ContributionTimeline :events="data.events" />
        </section>
      </article>
    </AsyncBlock>
    <AskDialog ref="dialog" />
  </div>
</template>

<style scoped>
.cr {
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
.notice,
.hint {
  margin: 0;
}
.block {
  display: grid;
  gap: 0.45rem;
}
.lbl {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.warns {
  display: grid;
  gap: 0.35rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
/* 编辑器在右栏里限高、自己滚（SourceEditor 注释里写的做法）。这条落在它的根上：子组件根带着本组件的 scope 属性。 */
.editbox .editor-limit {
  max-height: 60vh;
  overflow-y: auto;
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
.problems {
  margin: 0;
  padding-left: 1.2rem;
  color: var(--fg-mid);
  font-size: 0.86rem;
  overflow-wrap: anywhere;
}
</style>
