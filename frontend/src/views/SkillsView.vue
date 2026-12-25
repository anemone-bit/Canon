<script setup lang="ts">
/**
 * 技能：团队共用的 agent 技能货架。
 *
 * 三个页签写在地址栏 ?tab=（全部是默认，不写）：全部 / 我上传的 /（admin）待审。结构照「使用与审计」——
 * `tab` 直接从 route.query 算出来，只有一个事实来源；非 admin 手敲 ?tab=pending 退回「全部」。
 *
 * 「全部」勾几个技能、点底部的「复制安装提示词」：先（勾着「顺带接入」时）签接入 token、拼出接入提示词，
 * 再向后端要一张 24 小时的下载票与安装提示词，两段按顺序合成一份放进剪贴板，粘给 agent 执行。
 * 接入 token 取不回明文，所以「顺带接入」每次都是重签——旁边写明「之前复制出去的接入配置会失效」。
 * 近期（14 天内）有 token 用过的人默认不勾（connected_hint），没用过的默认勾上。
 *
 * 复制失败分两种说法（同接入球）：签发失败（后端的话）与浏览器不让写剪贴板；前者说明提示词没拿到，后者说明
 * 拿到了但没进剪贴板，处置不同：后者把整段摆出来让人手动复制。
 */
import { Blocks, Inbox, Upload } from 'lucide-vue-next'
import { computed, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { api } from '../api'
import AsyncBlock from '../components/AsyncBlock.vue'
import CopyFallback from '../components/CopyFallback.vue'
import EmptyState from '../components/EmptyState.vue'
import UnderlineTabs from '../components/UnderlineTabs.vue'
import { isWriter } from '../lib/access'
import { copyText } from '../lib/clipboard'
import { connectPrompt } from '../lib/connectPrompt'
import { when } from '../lib/contributions'
import {
  SKILL_STATUS_LABEL,
  actionLabel,
  composePrompt,
  connectDefault,
  filterSkills,
  needsCanonWarning,
} from '../lib/skills'
import { tabId } from '../lib/tablist'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import { useUi } from '../stores/ui'
import type { MySkillVersion, SkillSummary, SkillVersionStatus, SkillsPayload } from '../types'

type Tab = 'all' | 'mine' | 'pending'

const route = useRoute()
const router = useRouter()
const store = useSession()
const toast = useToast()
const ui = useUi()

const { data, loading, error, reload } = useAsync<SkillsPayload>(() => api.skills())

const isAdmin = computed(() => store.session?.is_admin === true)
const tab = computed<Tab>(() => {
  if (route.query.tab === 'mine') return 'mine'
  if (route.query.tab === 'pending' && isAdmin.value) return 'pending'
  return 'all'
})
const tabs = computed(() => [
  { value: 'all', label: '全部' },
  { value: 'mine', label: '我上传的' },
  ...(isAdmin.value ? [{ value: 'pending', label: '待审', count: data.value?.pending.length ?? 0 }] : []),
])

function pick(value: string) {
  void router.replace({ path: route.path, query: value === 'all' ? {} : { tab: value } })
}

// ── 全部 ──
const q = ref('')
const items = computed(() => data.value?.items ?? [])
const shown = computed(() => filterSkills(items.value, q.value))

const picked = ref<string[]>([])
/** 按列表顺序取：提示词里技能的先后与页面上一致；过滤框藏起来的已选项仍算数。 */
const selected = computed(() => items.value.filter((s) => picked.value.includes(s.name)))

/** 「顺带接入」：没动过就用默认值（要等 connected_hint 随列表到了才知道）。 */
const connectChoice = ref<boolean | null>(null)
const withConnect = computed({
  get: () => connectChoice.value ?? connectDefault(data.value?.connected_hint ?? false),
  set: (v: boolean) => {
    connectChoice.value = v
  },
})
const canonWarning = computed(() => needsCanonWarning(selected.value, withConnect.value))

function labelOf(s: SkillSummary): string | null {
  return actionLabel(s, s.latest)
}
/** update / 已跳过是「有新版」的提示（蓝）；撤回、未上架、下架是「出问题了」的告知（黄）。 */
function labelTone(s: SkillSummary): 'info' | 'warn' {
  return s.action === 'update' || s.action === 'none' ? 'info' : 'warn'
}

const busy = ref(false)
const failed = ref('')
/** 复制不了时摆出来让人手动复制的整段：顺带接入的话里面有刚签的 token，别处看不到它的明文。 */
const manual = ref('')

/** 拿到提示词（build）、写进剪贴板。成功返回 null，失败返回给人看的一句话。 */
async function copyPrompt(build: () => Promise<string>): Promise<string | null> {
  let text: string
  try {
    text = await build()
  } catch (err) {
    return `签发失败：${err instanceof Error ? err.message : '请稍后重试'}`
  }
  if (!(await copyText(text))) return '浏览器不让写剪贴板，没复制成功。换个浏览器，或用 https / localhost 打开再试。'
  toast.push('已复制。粘给你的 agent 执行；下载链接 24 小时内有效。', 'ok')
  return null
}

async function copySelected() {
  if (busy.value || !selected.value.length) return
  busy.value = true
  failed.value = ''
  manual.value = ''
  let text = ''
  failed.value =
    (await copyPrompt(async () => {
      let connect: string | null = null
      if (withConnect.value) {
        // 接入 token 的槽位全站只有一个：沿用接入球里这个人的可写选择，别把配好的可写接入悄悄降成只读
        const want = isWriter(store.session) && ui.connectAllowWrite
        const issued = await api.quickstartToken(want)
        connect = connectPrompt({
          origin: location.origin,
          token: issued.secret,
          user: store.session?.user_id ?? undefined,
          canWrite: want,
          skillInstall: null,
        })
      }
      const out = await api.skillInstallPrompt(
        selected.value.map((s) => ({ name: s.name })),
        withConnect.value,
      )
      return (text = composePrompt(connect, out.prompt))
    })) ?? ''
  if (failed.value && text) {
    failed.value = '浏览器不让写剪贴板，请手动复制下面这段。'
    manual.value = text
  }
  busy.value = false
}

// ── 我上传的 ──
const mine = computed(() => data.value?.mine ?? [])
/** 正在动的那一行（丢弃 / 撤回 / 装给自己试）：同一行不能连点。 */
const acting = ref<number | null>(null)

function statusTone(status: SkillVersionStatus): 'ok' | 'warn' | 'bad' | 'unknown' {
  if (status === 'listed') return 'ok'
  if (status === 'rejected') return 'bad'
  if (status === 'pending' || status === 'draft') return 'warn'
  return 'unknown'
}
/** 驳回、撤回时写下的话；别的状态没有。 */
function noteOf(v: MySkillVersion): string | null {
  if (v.status === 'rejected') return v.review_note
  if (v.status === 'yanked') return v.yank_note
  return null
}

async function discard(v: MySkillVersion, done: string) {
  if (acting.value !== null) return
  acting.value = v.id
  try {
    await api.discardSkillDraft(v.id)
    toast.push(done, 'ok')
    await reload()
  } catch (err) {
    toast.push(err instanceof Error ? err.message : '操作失败', 'bad')
  } finally {
    acting.value = null
  }
}

async function tryOwn(v: MySkillVersion) {
  if (acting.value !== null || !v.version) return
  acting.value = v.id
  const version = v.version
  const problem = await copyPrompt(async () => (await api.skillInstallPrompt([{ name: v.skill, version }], false)).prompt)
  if (problem) toast.push(problem, 'bad')
  acting.value = null
}

// ── 待审 ──
const pending = computed(() => data.value?.pending ?? [])
</script>

<template>
  <div class="mdpage skillspage">
    <div class="headrow">
      <h1>技能</h1>
      <RouterLink class="button primary" to="/skills/upload"><Upload :size="15" aria-hidden="true" />上传技能</RouterLink>
    </div>
    <p class="lede">团队共用的 agent 技能。勾上要装的，复制提示词，粘给你的 agent 执行即可。</p>

    <UnderlineTabs :options="tabs" :model-value="tab" label="技能" panel="skills-panel" @update:model-value="pick" />

    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <div v-if="data" id="skills-panel" role="tabpanel" :aria-labelledby="tabId('skills-panel', tab)">
        <!-- 全部 -->
        <template v-if="tab === 'all'">
          <EmptyState v-if="!items.length" class="emptycard" :icon="Blocks" title="还没有技能。" text="点右上角「上传技能」，传第一个。" />
          <template v-else>
            <div class="filterrow">
              <input v-model="q" aria-label="过滤技能" placeholder="按名字或说明过滤" />
            </div>
            <EmptyState v-if="!shown.length" class="emptycard" :icon="Blocks" title="没有匹配的技能。" />
            <ul v-else class="skilllist" aria-label="全部技能">
              <li v-for="s in shown" :key="s.name" class="skillrow" data-testid="skill-row">
                <input
                  v-model="picked"
                  type="checkbox"
                  :value="s.name"
                  :disabled="!s.latest"
                  :aria-label="`选择 ${s.name}`"
                />
                <div class="main">
                  <div class="l1">
                    <RouterLink class="name" :to="{ name: 'skill', params: { name: s.name } }">{{ s.name }}</RouterLink>
                    <span v-if="s.needs_canon" class="tagchip">需要 canon</span>
                    <span v-if="labelOf(s)" class="badge" :class="`badge-${labelTone(s)}`">{{ labelOf(s) }}</span>
                  </div>
                  <p class="desc">{{ s.description }}</p>
                  <p class="meta num">
                    <span :class="{ none: !s.latest }">{{ s.latest ? `最新 ${s.latest}` : '暂无可装版本' }}</span>
                    <span>负责人 {{ s.owner }}</span>
                    <span>更新于 {{ when(s.updated_at) }}</span>
                  </p>
                </div>
              </li>
            </ul>
          </template>
        </template>

        <!-- 我上传的 -->
        <template v-else-if="tab === 'mine'">
          <EmptyState v-if="!mine.length" class="emptycard" :icon="Inbox" title="你还没有上传过技能。" />
          <ul v-else class="skilllist" aria-label="我上传的">
            <li v-for="v in mine" :key="v.id" class="skillrow" data-testid="skill-row">
              <div class="main">
                <div class="l1">
                  <RouterLink v-if="v.status === 'listed'" class="name" :to="{ name: 'skill', params: { name: v.skill } }">
                    {{ v.skill }}
                  </RouterLink>
                  <span v-else class="name">{{ v.skill }}</span>
                  <span class="num ver">{{ v.version ?? '未填' }}</span>
                  <span class="badge" :class="`badge-${statusTone(v.status)}`">{{ SKILL_STATUS_LABEL[v.status] }}</span>
                </div>
                <p v-if="noteOf(v)" class="desc">{{ noteOf(v) }}</p>
                <p class="meta num">
                  <span>上传于 {{ when(v.uploaded_at) }}</span>
                  <span v-if="v.status === 'draft' && v.expires_at">到期 {{ when(v.expires_at) }}</span>
                </p>
              </div>
              <div v-if="v.status === 'draft'" class="rowactions">
                <RouterLink class="button small" :to="`/skills/upload?draft=${v.id}`">继续填</RouterLink>
                <button class="small ghost danger" type="button" :disabled="acting !== null" @click="discard(v, '草稿已丢弃。')">
                  丢弃
                </button>
              </div>
              <div v-else-if="v.status === 'pending'" class="rowactions">
                <button class="small" type="button" :disabled="acting !== null" @click="tryOwn(v)">装给自己试</button>
                <button class="small ghost danger" type="button" :disabled="acting !== null" @click="discard(v, '已撤回。')">
                  撤回
                </button>
              </div>
            </li>
          </ul>
        </template>

        <!-- 待审（admin） -->
        <template v-else>
          <EmptyState v-if="!pending.length" class="emptycard" tone="ok" :icon="Inbox" title="没有待审的版本。" />
          <ul v-else class="skilllist" aria-label="待审">
            <li v-for="p in pending" :key="p.id" class="skillrow" data-testid="skill-row">
              <div class="main">
                <div class="l1">
                  <RouterLink class="name" :to="{ name: 'skill-review', params: { name: p.skill, version: p.version } }">
                    {{ p.skill }}
                  </RouterLink>
                  <span class="num ver">{{ p.version }}</span>
                  <span class="findings num" :class="{ bad: p.findings > 0 }">扫描命中 {{ p.findings }}</span>
                </div>
                <p class="meta num">
                  <span>上传者 {{ p.uploaded_by }}</span>
                  <span>{{ when(p.uploaded_at) }}</span>
                </p>
              </div>
            </li>
          </ul>
        </template>
      </div>
    </AsyncBlock>

    <!-- 底部操作栏：选了至少一个才出现 -->
    <section v-if="data && tab === 'all' && selected.length" class="actionbar" aria-label="安装所选技能">
      <div class="barrow">
        <strong class="num">已选 {{ selected.length }} 个</strong>
        <label class="connectopt">
          <input v-model="withConnect" type="checkbox" />
          <span>顺带接入 canon</span>
        </label>
        <small class="hint">会重签接入 token，之前复制出去的接入配置会失效</small>
        <button class="primary copybtn" type="button" :disabled="busy" @click="copySelected">
          {{ busy ? '签发中…' : '复制安装提示词' }}
        </button>
      </div>
      <p v-if="canonWarning" class="note warn">选中的技能要用 canon；没接过的话勾上『顺带接入』</p>
      <p v-if="failed" class="notice notice-bad note" role="alert">{{ failed }}</p>
      <CopyFallback v-if="manual" class="note" :text="manual" label="安装提示词" />
    </section>
  </div>
</template>

<style scoped>
.headrow {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
}
.headrow h1 {
  margin-bottom: 0.4rem;
}

.filterrow {
  margin-bottom: 0.9rem;
}
.filterrow input {
  width: min(24rem, 100%);
}

.skilllist {
  margin: 0;
  padding: 0;
  list-style: none;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
.skillrow {
  display: flex;
  align-items: flex-start;
  gap: 0.8rem;
  padding: 0.8rem 1rem;
}
.skillrow + .skillrow {
  border-top: 1px solid var(--line-soft);
}
.skillrow > input[type='checkbox'] {
  flex: none;
  margin-top: 0.3rem;
}
.main {
  flex: 1;
  min-width: 0;
}
.l1 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.45rem;
}
.name {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.ver {
  color: var(--fg-mid);
}
/* 说明最多两行，多的省略。 */
.desc {
  margin: 0.2rem 0 0;
  color: var(--fg-mid);
  font-size: 0.875rem;
  line-height: 1.6;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}
.meta {
  display: flex;
  flex-wrap: wrap;
  gap: 0.2rem 1rem;
  margin: 0.3rem 0 0;
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.meta .none {
  color: var(--warn);
}
.findings {
  font-size: 0.78rem;
  color: var(--fg-dim);
}
.findings.bad {
  color: var(--bad);
  font-weight: 500;
}
.rowactions {
  flex: none;
  display: flex;
  gap: 0.4rem;
}

/* 底部操作栏：贴在内容区底边，列表再长也看得见。 */
.actionbar {
  position: sticky;
  bottom: 1rem;
  z-index: 5;
  margin-top: 1.2rem;
  padding: 0.75rem 1rem;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
}
.barrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem 1rem;
}
.connectopt {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.875rem;
}
.hint {
  flex: 1;
  min-width: 12rem;
  color: var(--fg-dim);
  font-size: 0.75rem;
}
.copybtn {
  margin-left: auto;
}
.note {
  margin: 0.55rem 0 0;
  font-size: 0.8125rem;
}
.note.warn {
  color: var(--warn);
}
.note.notice {
  padding: 0.45rem 0.7rem;
}
</style>
