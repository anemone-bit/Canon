<script setup lang="ts">
import { CircleCheck, PowerOff, SearchX } from 'lucide-vue-next'
import { computed, ref, shallowRef, watch } from 'vue'

import AsyncBlock from '../AsyncBlock.vue'
import ContributeDialog from '../contrib/ContributeDialog.vue'
import EmptyState from '../EmptyState.vue'
import MoreRows from './MoreRows.vue'
import Segmented from '../Segmented.vue'
import { NotFound, api } from '../../api'
import { canReview, writebackOn } from '../../lib/access'
import { statusBadge, when } from '../../lib/contributions'
import { brokenTarget } from '../../lib/links'
import {
  channelsLabel,
  docLinkOfPath,
  gapDescription,
  qualifiedOpenCount,
  reportLink,
  splitResolved,
  visibleDirsOf,
} from '../../lib/gaps'
import { useLongList } from '../../lib/longList'
import { useAsync } from '../../lib/useAsync'
import { useNav } from '../../stores/nav'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { ContributionItem, GapItem, GapList, GapStatus } from '../../types'

/**
 * 库健康页的「缺口」页签：三栏各取各的，一栏失败不连累另外两栏。
 *
 *   搜不到的词        仅 admin（别人不请求、不画；后端也是 404）。打开清单时后端用查看者自己的范围现搜复核，
 *                     现在能搜到了的归到下方一组，可以整批清掉。每行：转成贡献（写回开着才有）/ 忽略 / 删除。
 *   被引用的不存在文档  断链按目标聚合，所有登录用户按各自可见范围。
 *   用户报的缺失       missing 类型、还没关闭的贡献；写回没开时是「写回未开启」的空态。
 *
 * 页签卡片上的数字由这里算好、用 count 事件报给 HealthView（三份数据不在 /api/health/all 里）。
 *
 * 取数的时机：不存在文档与用户报的缺失一挂上就取（便宜，卡片数字要用）；admin 的「搜不到的词」每次要后端复核最多
 * 100 条（100 次检索），所以**第一次亮出来才取**（`active` 第一次为真），之后只在它自己的切换 / 动作里重取。
 * 单独用、不传 `active` 时就是一直亮着，一挂上就取。没亮着的时候只取数、算数字，三栏都不画。
 */
const props = withDefaults(defineProps<{ active?: boolean }>(), { active: true })
const emit = defineEmits<{ count: [n: number] }>()

const session = useSession()
const nav = useNav()
const toast = useToast()

const admin = computed(() => session.session?.is_admin === true)
const wbOn = computed(() => writebackOn(session.session))
const reviewer = computed(() => canReview(session.session))
const me = computed(() => session.session?.user_id ?? null)

function errorText(err: unknown): string {
  return err instanceof Error && err.message ? err.message : '操作失败'
}

// ── 搜不到的词 ──────────────────────────────────────────────

const STATUS_OPTIONS = [
  { value: 'open', label: '待处理' },
  { value: 'dismissed', label: '已忽略' },
  { value: 'tracked', label: '已转成贡献' },
]
const status = ref<GapStatus>('open')
const showAll = ref(false)

const terms = useAsync<GapList>(() => api.adminGaps(status.value, showAll.value), {
  watch: [status, showAll],
  immediate: false,
})

/** 第一次亮出来才取，且只取这一次（切走再切回来不重取）。顺便把「挂在哪个目录」要用的文档清单备好（一般早就有了）。 */
let termsRequested = false
watch(
  () => props.active,
  (on) => {
    if (!on || termsRequested || !admin.value) return
    termsRequested = true
    void terms.reload()
    if (wbOn.value) void nav.load().catch(() => {})
  },
  { immediate: true },
)

const termGroups = computed(() => {
  const { open, resolved } = splitResolved(terms.data.value?.items ?? [])
  return [
    { key: 'open', rows: open },
    { key: 'resolved', rows: resolved },
  ].filter((g) => g.rows.length)
})
const hasTermRows = computed(() => termGroups.value.length > 0)

const truncatedText = computed(() => {
  const t = terms.data.value
  return t?.truncated ? `只显示了前 ${t.items.length} 条（共 ${t.total} 条）` : ''
})

const EMPTY_TERMS: Record<GapStatus, string> = {
  open: '没有够格的搜不到的词',
  dismissed: '没有忽略的词',
  tracked: '还没有转成贡献的词',
}
const emptyTermsText = computed(() => {
  if (status.value !== 'open') return ''
  return showAll.value ? '' : '只列出现过两次以上、或隔天又出现的词；勾上「显示全部」看只出现过一次的。'
})

/**
 * 卡片上的数字只算「待处理」那份：不管此刻切到哪个状态、有没有勾「显示全部」，都以最近一次取到的待处理清单为准，
 * 行被忽略 / 删除 / 转成贡献之后就地少一个。
 */
const openSnapshot = shallowRef<GapItem[]>([])
watch(terms.data, (got) => {
  if (got?.status === 'open') openSnapshot.value = got.items
})

/** 动作成功后就地更新：当前清单与待处理快照里都去掉这些行。 */
function removeRows(ids: number[]) {
  const gone = new Set(ids)
  const cur = terms.data.value
  if (cur) {
    const items = cur.items.filter((i) => !gone.has(i.id))
    terms.data.value = { ...cur, items, total: Math.max(0, cur.total - (cur.items.length - items.length)) }
  }
  openSnapshot.value = openSnapshot.value.filter((i) => !gone.has(i.id))
}

/** 正在跑动作的那一行（按钮禁用，防连点）。 */
const acting = ref<number | null>(null)
const dismissing = ref<number | null>(null)
const dismissNote = ref('')
const confirming = ref<number | null>(null)

function startDismiss(id: number) {
  confirming.value = null
  dismissing.value = id
  dismissNote.value = ''
}

function startDelete(id: number) {
  dismissing.value = null
  confirming.value = id
}

async function confirmDismiss(item: GapItem) {
  if (acting.value !== null) return
  acting.value = item.id
  try {
    await api.gapDismiss(item.id, dismissNote.value.trim())
    removeRows([item.id])
    dismissing.value = null
  } catch (err) {
    toast.push(errorText(err), 'bad')
  } finally {
    acting.value = null
  }
}

/** 输入法组字时的回车（选候选词）不算确认。 */
function onNoteEnter(event: KeyboardEvent, item: GapItem) {
  if (event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void confirmDismiss(item)
}

async function confirmDelete(item: GapItem) {
  if (acting.value !== null) return
  acting.value = item.id
  try {
    await api.gapDelete(item.id)
    removeRows([item.id])
    confirming.value = null
  } catch (err) {
    toast.push(errorText(err), 'bad')
  } finally {
    acting.value = null
  }
}

const clearing = ref(false)

async function clearResolved() {
  if (clearing.value) return
  clearing.value = true
  try {
    const { deleted } = await api.gapsClearResolved()
    toast.push(`已清掉 ${deleted} 条现在能搜到的词`, 'ok')
    // 后端只清「够格展示、且现在搜得到」的那一批；清单上还剩什么、数字是多少，以重取为准，不在本地猜
    await terms.reload()
  } catch (err) {
    toast.push(errorText(err), 'bad')
  } finally {
    clearing.value = false
  }
}

// ── 转成贡献 ────────────────────────────────────────────────

/** 「挂在哪个目录」的候选：侧栏文档清单里自己看得见的目录。 */
const dirs = computed(() => visibleDirsOf(nav.docs))

const NO_ITEMS: never[] = []

/** 对话框正为哪一行开着；null = 关着。 */
const converting = ref<GapItem | null>(null)
const prefill = computed(() => (converting.value ? { description: gapDescription(converting.value) } : null))

/**
 * 贡献已经提交、但还没关联上这条缺口的：贡献不能重提（会重复），只重调 track。
 * 贡献一提交成功就登记（track 请求发出**之前**），所以这一行没有哪一刻是「还开着、不在待关联、按钮还能点」的：
 * `busy` = track 请求在途（行里写「正在关联…」）；`reason` 空 = 还没失败过，不画失败提示。
 */
interface PendingLink {
  gap: GapItem
  contributionId: number
  reason: string
  busy: boolean
}
const pendingLinks = ref<PendingLink[]>([])

const pendingById = computed(() => new Map(pendingLinks.value.map((p) => [p.gap.id, p])))
/** 这一行有没有「已提交、待关联」的贡献（v-for 用它拿别名；至多一条）。 */
function pendingOf(id: number): PendingLink[] {
  const p = pendingById.value.get(id)
  return p ? [p] : []
}
/** 当前清单里有的行；待关联的贡献若不在其中（切到别的状态了），提示放回这一栏上方。 */
const shownIds = computed(() => new Set((terms.data.value?.items ?? []).map((i) => i.id)))
const strayPending = computed(() => pendingLinks.value.filter((p) => p.reason && !shownIds.value.has(p.gap.id)))

/** 失败原因后面还要接「）。」：先去掉它自己的句末标点，免得出现「。）。」。 */
function reasonText(reason: string): string {
  return reason.replace(/[\s。.!！?？]+$/u, '')
}

/** 已经提交过一条、还没关联上的行不许再转（再点就会提出第二条，第一条成孤儿）。 */
function startConvert(item: GapItem) {
  if (pendingById.value.has(item.id)) return
  converting.value = item
}

/** 对话框先发 submitted 再发 close：这时 converting 还是这一行。 */
function onSubmitted(contributionId: number) {
  const gap = converting.value
  if (!gap) return
  // 先登记、再发请求：track 被写锁拖住时（后端在 busy timeout 里等）这一行也已经不能再转，第二条贡献提不出来
  pendingLinks.value = [
    ...pendingLinks.value.filter((p) => p.gap.id !== gap.id),
    { gap, contributionId, reason: '', busy: true },
  ]
  void link(gap, contributionId)
}

async function link(gap: GapItem, contributionId: number) {
  try {
    await api.gapTrack(gap.id, contributionId)
    pendingLinks.value = pendingLinks.value.filter((p) => p.gap.id !== gap.id)
    removeRows([gap.id])
    toast.push(`已转成贡献 #${contributionId}`, 'ok')
  } catch (err) {
    if (err instanceof NotFound) {
      // 这条缺口已经被清掉了（别人删了、或自动清理）：没什么可关联的，别留一条永远点不通的提示
      pendingLinks.value = pendingLinks.value.filter((p) => p.gap.id !== gap.id)
      toast.push(`贡献 #${contributionId} 已提交；那条缺口已经不在清单里了`, 'warn')
      return
    }
    const entry = pendingLinks.value.find((p) => p.gap.id === gap.id)
    if (entry) {
      entry.contributionId = contributionId
      entry.reason = errorText(err)
      entry.busy = false
    } else {
      pendingLinks.value = [...pendingLinks.value, { gap, contributionId, reason: errorText(err), busy: false }]
    }
  }
}

async function retryLink(p: PendingLink) {
  if (p.busy) return
  p.busy = true
  await link(p.gap, p.contributionId)
}

/** 「已转成贡献」里的行指向审核台里那条贡献（这一栏只有 admin 看得到）。写回没开时审核台不存在，只写编号。 */
function contributionHref(id: number): string | null {
  return reviewer.value ? `/review/c/${id}` : null
}

// ── 被引用的不存在文档 / 用户报的缺失 ────────────────────────

const targets = useAsync(() => api.missingTargets())
/** 另外两栏后端各限一百条，只有这一栏没有上限。 */
const targetList = useLongList(() => targets.data.value?.items ?? [])
/** 写回没开时不请求：后端回的也是空表，这一栏画「写回未开启」。 */
const reports = useAsync<{ items: ContributionItem[] }>(async () =>
  wbOn.value ? api.missingReports() : { items: [] },
)

function dirLabel(dir: string): string {
  return !dir || dir === '.' ? '根目录' : dir
}

// ── 页签卡片上的数字 ─────────────────────────────────────────

const total = computed(
  () =>
    (targets.data.value?.items.length ?? 0) +
    (reports.data.value?.items.length ?? 0) +
    (admin.value ? qualifiedOpenCount(openSnapshot.value) : 0),
)
watch(total, (n) => emit('count', n), { immediate: true })
</script>

<template>
  <div class="gaps" :class="{ noterms: !admin }">
    <template v-if="active">
      <!-- ── 搜不到的词（仅 admin） ── -->
      <section v-if="admin" class="gcol gterms" data-col="terms" aria-labelledby="gaps-terms">
        <header class="ghead">
          <h2 id="gaps-terms">搜不到的词</h2>
          <p class="hint">
            近来被搜过、却没有结果的词，只有管理员看得到。打开时按你自己的可见范围现搜一遍：现在能搜到的不算缺口。
          </p>
        </header>

        <div class="gtools">
          <Segmented v-model="status" :options="STATUS_OPTIONS" label="状态" />
          <label class="showall"><input v-model="showAll" type="checkbox" />显示全部</label>
        </div>

        <!-- 待关联的提示贴在各自那一行下面；这里只放当前清单里找不到那一行的（比如切到了别的状态） -->
        <div v-for="p in strayPending" :key="p.gap.id" class="notice notice-warn linkfail" role="alert">
          <span>
            贡献 #{{ p.contributionId }} 已提交，但关联这条缺口失败（{{ reasonText(p.reason) }}）。
          </span>
          <button type="button" class="small" :disabled="p.busy" @click="retryLink(p)">重试关联</button>
        </div>

        <AsyncBlock :loading="terms.loading.value" :error="terms.error.value" width="none" :rows="3" @retry="terms.reload">
          <p v-if="truncatedText" class="hint trunc">{{ truncatedText }}</p>
          <div v-if="hasTermRows" class="tablewrap">
            <table class="table gtable">
              <thead>
                <tr>
                  <th>词</th>
                  <th>次数</th>
                  <th>天数</th>
                  <th>渠道</th>
                  <th>最近一次</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody v-for="g in termGroups" :key="g.key">
                <tr v-if="g.key === 'resolved'" class="grouphead">
                  <td colspan="6">
                    <div class="gh">
                      <span class="gtitle">现在能搜到了</span>
                      <span class="hint">（{{ g.rows.length }} 条，不算缺口）</span>
                      <button type="button" class="small" :disabled="clearing" @click="clearResolved">清掉已解决</button>
                    </div>
                  </td>
                </tr>
                <template v-for="item in g.rows" :key="item.id">
                  <tr :data-gap="item.id" :class="{ resolvedrow: item.resolved }">
                    <td class="termcell">
                      <span class="termtext">{{ item.text }}</span>
                      <span v-if="item.kind === 'term'" class="tagchip">单词</span>
                      <span v-if="item.resolved" class="sub">现在命中 {{ item.hits }} 篇</span>
                      <span v-if="item.note" class="sub">备注：{{ item.note }}</span>
                    </td>
                    <td class="num">{{ item.n }}</td>
                    <td class="num">{{ item.days }}</td>
                    <td>{{ channelsLabel(item.channels) || '—' }}</td>
                    <td class="num nowrap">{{ when(item.last_at) }}</td>
                    <td class="rowacts">
                      <template v-if="confirming === item.id">
                        <button type="button" class="small danger" :disabled="acting !== null" @click="confirmDelete(item)">
                          确认删除
                        </button>
                        <button type="button" class="small ghost" @click="confirming = null">取消</button>
                      </template>
                      <template v-else>
                        <template v-if="item.status === 'tracked' && item.contribution_id">
                          <RouterLink v-if="contributionHref(item.contribution_id)" :to="contributionHref(item.contribution_id)!">
                            贡献 #{{ item.contribution_id }}
                          </RouterLink>
                          <span v-else>贡献 #{{ item.contribution_id }}</span>
                        </template>
                        <span v-for="p in pendingOf(item.id)" :key="p.gap.id" class="pendingnote">
                          贡献 #{{ p.contributionId }} 已提交，{{ p.busy ? '正在关联…' : '待关联' }}
                        </span>
                        <button
                          v-if="wbOn && item.status === 'open' && !item.resolved && !pendingById.has(item.id)"
                          type="button"
                          class="small"
                          :disabled="acting !== null"
                          @click="startConvert(item)"
                        >
                          转成贡献
                        </button>
                        <button
                          v-if="item.status === 'open' && !item.resolved"
                          type="button"
                          class="small"
                          :disabled="acting !== null"
                          @click="startDismiss(item.id)"
                        >
                          忽略
                        </button>
                        <button type="button" class="small ghost danger" :disabled="acting !== null" @click="startDelete(item.id)">
                          删除
                        </button>
                      </template>
                    </td>
                  </tr>
                  <template v-for="p in pendingOf(item.id).filter((q) => q.reason)" :key="p.gap.id">
                    <tr class="linkfailrow">
                      <td colspan="6">
                        <div class="notice notice-warn linkfail" role="alert">
                          <span>
                            贡献 #{{ p.contributionId }} 已提交，但关联这条缺口失败（{{ reasonText(p.reason) }}）。
                          </span>
                          <button type="button" class="small" :disabled="p.busy" @click="retryLink(p)">重试关联</button>
                        </div>
                      </td>
                    </tr>
                  </template>
                  <tr v-if="dismissing === item.id" class="inlineform">
                    <td colspan="6">
                      <input
                        v-model="dismissNote"
                        class="notebox"
                        maxlength="200"
                        aria-label="忽略的备注"
                        placeholder="备注（可空），比如：这是别的系统的词"
                        autocomplete="off"
                        @keydown.enter="onNoteEnter($event, item)"
                      />
                      <button type="button" class="small primary" :disabled="acting !== null" @click="confirmDismiss(item)">
                        确认忽略
                      </button>
                      <button type="button" class="small ghost" @click="dismissing = null">取消</button>
                    </td>
                  </tr>
                </template>
              </tbody>
            </table>
          </div>
          <EmptyState
            v-else
            class="emptycard"
            :icon="SearchX"
            :title="EMPTY_TERMS[terms.data.value?.status ?? status]"
            :text="emptyTermsText"
          />
        </AsyncBlock>
      </section>

      <!-- ── 被引用的不存在文档 ── -->
      <section class="gcol gtargets" data-col="targets" aria-labelledby="gaps-targets">
        <header class="ghead">
          <h2 id="gaps-targets">被引用的不存在文档</h2>
          <p class="hint">多篇文档都链向、却还没有的名字：写文档的人认为「这里该有一篇」。</p>
        </header>
        <AsyncBlock :loading="targets.loading.value" :error="targets.error.value" width="none" :rows="3" @retry="targets.reload">
          <div v-if="targets.data.value?.items.length" class="tablewrap">
            <table class="table gtable">
              <thead>
                <tr>
                  <th>目标</th>
                  <th>被引用</th>
                  <th>来源</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="t in targetList.rows" :key="t.target">
                  <td><code class="bad">{{ brokenTarget(t.target) }}</code></td>
                  <td class="num">{{ t.count }}</td>
                  <td class="srcs">
                    <template v-for="(s, i) in t.sources" :key="s.path">
                      <RouterLink :to="docLinkOfPath(s.path)" :title="s.path">{{ s.title || s.path }}</RouterLink
                      ><span v-if="i < t.sources.length - 1">、</span>
                    </template>
                    <span v-if="t.count > t.sources.length" class="sub"> 等 {{ t.count }} 篇</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <EmptyState v-else class="emptycard" :icon="CircleCheck" tone="ok" title="没有被引用的不存在文档" />
          <MoreRows v-if="targetList.rest" :rest="targetList.rest" @more="targetList.more" />
        </AsyncBlock>
      </section>

      <!-- ── 用户报的缺失 ── -->
      <section class="gcol greports" data-col="reports" aria-labelledby="gaps-reports">
        <header class="ghead">
          <h2 id="gaps-reports">用户报的缺失</h2>
          <p class="hint">文档页与问答里报的「缺了什么」，还没处理完的。</p>
        </header>
        <EmptyState
          v-if="!wbOn"
          class="emptycard"
          :icon="PowerOff"
          title="写回未开启"
          text="开启写回后，用户报的缺失会列在这里。"
        />
        <AsyncBlock v-else :loading="reports.loading.value" :error="reports.error.value" width="none" :rows="3" @retry="reports.reload">
          <div v-if="reports.data.value?.items.length" class="tablewrap">
            <table class="table gtable">
              <thead>
                <tr>
                  <th>编号</th>
                  <th>目录</th>
                  <th>说明</th>
                  <th>状态</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="r in reports.data.value.items" :key="r.id">
                  <td class="num nowrap">
                    <RouterLink v-if="reportLink(r, me, reviewer)" :to="reportLink(r, me, reviewer)!">#{{ r.id }}</RouterLink>
                    <template v-else>#{{ r.id }}</template>
                  </td>
                  <td>
                    <code>{{ dirLabel(r.dir) }}</code>
                  </td>
                  <td class="sum">{{ r.summary }}</td>
                  <td>
                    <span class="badge" :class="`badge-${statusBadge(r.status).tone}`">{{ statusBadge(r.status).label }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          <EmptyState v-else class="emptycard" :icon="CircleCheck" tone="ok" title="没有用户报的缺失" />
        </AsyncBlock>
      </section>
    </template>

    <!-- 不挂文档的反馈对话框：类型固定「缺了什么」、说明预填缺口描述、目录在自己看得见的目录里选（默认根目录） -->
    <ContributeDialog
      v-if="admin && wbOn"
      :open="converting !== null"
      basename=""
      title=""
      dir="."
      :prefill="prefill"
      :open-items="NO_ITEMS"
      :dirs="dirs"
      @close="converting = null"
      @submitted="onSubmitted"
    />
  </div>
</template>

<style scoped>
/* 窄屏纵向堆叠。宽屏上「搜不到的词」列多（词、次数、天数、渠道、最近一次、三个动作），自己占一整行；
   另外两栏在它下面并排（非 admin 没有第一栏，就只有这两栏并排）。表格再窄也只是自己横向滚。 */
.gaps {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 1.8rem;
  align-items: start;
}
@media (min-width: 1280px) {
  .gaps {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .gterms {
    grid-column: 1 / -1;
  }
}

.gcol {
  min-width: 0;
}
.ghead h2 {
  margin: 0 0 0.25rem;
  font-size: 1.05rem;
}
.ghead .hint {
  margin: 0 0 0.8rem;
}

.gtools {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.6rem 1rem;
  margin-bottom: 0.8rem;
}
.showall {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  color: var(--fg-mid);
  font-size: 0.875rem;
}
.trunc {
  margin: 0 0 0.5rem;
}

.linkfail {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.8rem;
  margin: 0 0 0.8rem;
}
.linkfail span {
  flex: 1 1 14rem;
}
/* 贴在行下面的那一条：去掉独立提示条的下外边距，底色与表格行区分开 */
.linkfailrow td {
  background: var(--bg-soft);
}
.linkfailrow .linkfail {
  margin: 0.2rem 0;
}
.pendingnote {
  color: var(--warn);
  font-size: 0.8rem;
}

/* 词、说明这类长文字可以在任何位置换行；渠道、目录、数字不拆开。 */
.gtable td {
  height: auto;
  min-height: 52px;
}
.termcell,
.sum {
  overflow-wrap: anywhere;
}
.gtable td:not(.termcell):not(.sum):not(.srcs) {
  white-space: nowrap;
}
.srcs {
  min-width: 9rem;
}
.termcell {
  min-width: 10rem;
}
.termtext {
  margin-right: 0.4rem;
  font-weight: 500;
}
.sub {
  display: block;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.srcs .sub {
  display: inline;
}
.sum {
  min-width: 10rem;
  color: var(--fg-mid);
}
.bad {
  color: var(--bad);
}

.rowacts {
  white-space: nowrap;
}
.rowacts > * + * {
  margin-left: 0.3rem;
}
.resolvedrow .termtext {
  color: var(--fg-mid);
}
.grouphead td {
  background: var(--bg-sunken);
  font-size: 0.85rem;
}
.grouphead .gtitle {
  font-weight: 500;
}
.gh {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.2rem 0.5rem;
}
.gh button {
  margin-left: 0.4rem;
}
.inlineform td {
  background: var(--bg-soft);
}
.notebox {
  width: min(24rem, 100%);
  margin-right: 0.4rem;
}
</style>
