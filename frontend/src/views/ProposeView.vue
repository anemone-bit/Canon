<script setup lang="ts">
/**
 * 改一篇、新建、移动、删除共用的表单。
 *
 * - **改内容与新建：保存就落库**（`/api/save`，与 MCP 的 write_kb 同一条写路）。说明与依据都可以不填。
 *   打开之后别人先改过，后端按版本拒绝，不覆盖。写入规则没过时，admin 可以勾覆盖——覆盖走提案那一条
 *   （提交 → 通过 → commit），每次都记审计。
 * - **移动与删除影响大，走提案**：由另一位写权限者或 admin 审。admin 可以勾「直接执行」，走的还是
 *   那一条，只是不停在等人审那一步。
 * - 新建必须能选目录：只让人选分区，新文档就只能落在分区的最上面一层。目录用 datalist——既能从已有的
 *   里挑，也能直接敲一个新的（git 里没有空目录这回事，目录是文件路径的副产品）。
 *
 * 移动多一个「改名时一起改写指向它的链接」——能不能勾由后端判（全部反链所在文档都得是你能写的），
 * 不行就原话说明，前端不预判。没有任何写权限的人不给表单，指去「反馈问题」。
 *
 * 版面：左边全文编辑器（行号、frontmatter 与 wikilink 着色），右边 360px
 * 吸顶放说明、依据、管理员选项与提交键——必填项不再被 500px 高的文本框挤到首屏以下。
 * 删除没有正文与落点，退化成单栏、整页收窄。吸顶的右栏底下让出接入球（--fab-clear）。
 * SourceEditor 是通用的全文编辑器，这里只按它的 v-model / label / required 用，不往里塞本页的东西。
 *
 * 没保存的正文不丢（lib/useUnsaved）：走开先问，底稿留在这个标签页里，回来问要不要恢复；定下来之前编辑器锁着，
 * 免得新写的字盖掉它。这篇后来被人改过的，编辑器里给最新的，上次写的只读放在下面对照。
 */
import { ExternalLink, Plus } from 'lucide-vue-next'
import { computed, nextTick, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import type { LocationQuery } from 'vue-router'

import AskDialog from '../components/AskDialog.vue'
import DraftOffer from '../components/DraftOffer.vue'
import GateList from '../components/GateList.vue'
import PreviousText from '../components/PreviousText.vue'
import SourceEditor from '../components/SourceEditor.vue'
import ZoneTile from '../components/ZoneTile.vue'
import { ApiError, Unauthorized, api } from '../api'
import { isWriter } from '../lib/access'
import { gateReportOf } from '../lib/contributions'
import { type Draft, sameText, withOlder } from '../lib/draft'
import { zoneLabel } from '../lib/layout'
import { useStillHere } from '../lib/stillHere'
import { type Editing, useUnsaved } from '../lib/useUnsaved'
import { useNav } from '../stores/nav'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { GateResult, ProposalKind, ZonesPayload } from '../types'

const route = useRoute()
const router = useRouter()
const session = useSession()
const toast = useToast()
const nav = useNav()

const basename = ref('')
const kind = ref<ProposalKind>('edit')
/** 从哪个目录点进来的新建。 */
const fromDir = ref('')
/** 每换一篇 +1：晚到的原文、保存结果认得出自己过期了。 */
let turn = 0
const visit = useStillHere(() => turn)
const loaded = ref(false)
const zonesPayload = ref<ZonesPayload | null>(null)
const busy = ref(false)
const error = ref('')
const errorEl = ref<HTMLElement | null>(null)
const formEl = ref<HTMLFormElement | null>(null)
const dialog = ref<InstanceType<typeof AskDialog> | null>(null)
const gates = ref<GateResult[]>([])
const docTitle = ref('')
const docPath = ref('')
const docZone = ref('')

const blank = () => ({
  target_zone: '',
  target_dir: '',
  target_filename: '',
  content: '',
  rationale: '',
  rewrite_links: false,
  evidence: [{ kind: 'source', value: '' }],
  apply: false,
  override_gates: false,
})
const form = reactive(blank())

const isAdmin = computed(() => !!session.session?.is_admin)
// 登录过期、正被送去登录页时会话是空的：表单先别收
const allowed = computed(() => !session.session || isWriter(session.session))
const zones = computed(() => zonesPayload.value?.zones ?? [])
const dirsForZone = computed(() => zonesPayload.value?.zone_dirs[form.target_zone] ?? [])
const zoneRoot = computed(() => zonesPayload.value?.zone_roots[form.target_zone] ?? '')

/** 需要落点的两种：新建，和移动。 */
const needsLanding = computed(() => kind.value === 'create' || kind.value === 'move')
const needsContent = computed(() => kind.value === 'create' || kind.value === 'edit')
/** 打开这篇时的版本：保存时带回去，中间被别人改过就会被拒绝。 */
const baseVersion = ref('')
/** 没动过的正文：改一篇时是载入的原文，新建时是替人起好的 frontmatter（还是它，换分区就跟着换）。 */
const pristine = ref('')
/** 上次没保存的那一份：等人决定恢复还是丢掉。 */
const offer = ref<Draft | null>(null)
/** 恢复出来、但这篇已经被人改过的那一份：只读对照。 */
const previous = ref<string | null>(null)
/** 没载入、没定下来要不要恢复：正文先锁着。 */
const locked = computed(() => needsContent.value && (!loaded.value || offer.value !== null))
/** 底稿记在谁名下。 */
const place = computed(() => (kind.value === 'edit' ? `edit:${basename.value}` : `create:${fromDir.value}`))
/** 有正文或落点要填才分两栏；删除只剩理由与提交，单栏就够。 */
const twoCol = computed(() => needsContent.value || needsLanding.value)
/** 目标卡上那个动词，沿用原来的写法。 */
const verb = computed(() => (kind.value === 'delete' ? '删除' : kind.value === 'move' ? '移动' : '改动'))

/** 实时把最终路径拼给人看——省得提交完才发现放错地方。 */
const preview = computed(() => {
  if (!needsLanding.value) return ''
  const typed = form.target_filename.trim()
  const file = typed ? (typed.endsWith('.md') ? typed : typed + '.md') : '<文件名>'
  const dir = form.target_dir.trim().replace(/^\/+/, '').replace(/\/+$/, '')
  return [zoneRoot.value, dir, file].filter(Boolean).join('/')
})

const TITLES: Record<ProposalKind, string> = {
  edit: '改一篇文档',
  create: '新建文档',
  delete: '删除文档',
  move: '移动 / 改名',
}

/** 闸门拦下来了，而且我是 admin —— 才给覆盖这个口子。 */
const blocked = computed(() => gates.value.filter((g) => !g.ok && g.level === 'error'))
const canOverride = computed(() => isAdmin.value && blocked.value.length > 0)

const unsaved = useUnsaved({
  current: editing,
  busy: () => busy.value,
  leaves: (to, from) => placeIn(to.query) !== placeIn(from.query),
  dialog,
})

/** 正在写的这一份；移动与删除没有正文，不留底。 */
function editing(): Editing | null {
  if (!needsContent.value || locked.value) return null
  const { target_zone, target_dir, target_filename, rationale } = form
  return {
    what: place.value,
    base: baseVersion.value,
    content: form.content,
    previous: previous.value,
    changed: !sameText(form.content, pristine.value),
    extra: { target_zone, target_dir, target_filename, rationale, evidence: form.evidence.map((e) => ({ ...e })) },
  }
}

/** 地址里定下「在改哪一处」的那几项。 */
function placeIn(query: LocationQuery): string {
  return JSON.stringify([query.basename, query.kind, query.dir].map((v) => String(v ?? '')))
}

/** 从头开一张表单：头一次打开，和组件原地换了一篇。 */
async function start() {
  turn += 1
  const here = visit()
  basename.value = String(route.query.basename ?? '')
  kind.value = (basename.value ? String(route.query.kind ?? '') || 'edit' : 'create') as ProposalKind
  fromDir.value = String(route.query.dir ?? '')
  Object.assign(form, blank())
  baseVersion.value = pristine.value = ''
  docTitle.value = docPath.value = docZone.value = ''
  offer.value = previous.value = null
  loaded.value = busy.value = false
  error.value = ''
  gates.value = []
  try {
    await loadPrefill(here)
  } catch (err) {
    if (here()) error.value = err instanceof ApiError ? err.message : '预填失败'
  }
}

async function loadPrefill(here: () => boolean) {
  // 表单不给（没有写权限）就什么都不拉：原文这种东西拉了也没地方放。
  if (!allowed.value) return
  const payload = await api.proposableZones()
  if (!here()) return
  zonesPayload.value = payload
  if (!basename.value) {
    landIn(fromDir.value)
    // 等分区那个 watch 把开头写好
    await nextTick()
    if (here()) ready()
    return
  }
  form.target_zone = zones.value[0] ?? ''
  const doc = await api.doc(basename.value)
  if (!here()) return
  docTitle.value = doc.title
  docPath.value = doc.provenance.path
  docZone.value = doc.zone
  if (kind.value === 'edit') {
    const raw = await api.docRaw(basename.value)
    if (!here()) return
    form.content = pristine.value = raw.raw
    baseVersion.value = raw.version
  }
  if (kind.value === 'move') {
    form.target_zone = doc.zone
    const rel = doc.provenance.path
    const root = zonesPayload.value?.zone_roots[doc.zone] ?? ''
    const parent = rel.includes('/') ? rel.slice(0, rel.lastIndexOf('/')) : ''
    form.target_dir = root && parent.startsWith(root + '/') ? parent.slice(root.length + 1) : ''
    form.target_filename = rel.slice(rel.lastIndexOf('/') + 1)
  }
  ready()
}

/** 载入完了：有上次没保存的就问一句。和现在的正文一样的不必问——那次其实存上了。 */
function ready() {
  loaded.value = true
  if (!needsContent.value) return
  const left = unsaved.find(place.value)
  if (left && left.previous === null && sameText(left.content, form.content)) unsaved.drop(place.value)
  else offer.value = left
}

/** 这篇在那之后被人改过。 */
const moved = computed(() => !!offer.value && offer.value.base !== baseVersion.value)

function restore() {
  const left = offer.value
  if (!left) return
  Object.assign(form, left.extra)
  if (moved.value) {
    previous.value = withOlder(left.content, left.previous)
  } else {
    form.content = left.content
    previous.value = left.previous
  }
  settle()
}

function discard() {
  unsaved.drop(place.value)
  settle()
}

/** 点过的那颗键没了，焦点交给编辑器；不滚动——光标在末尾，滚过去就到了整篇的底下。 */
function settle() {
  offer.value = null
  void nextTick(() => formEl.value?.querySelector<HTMLElement>('.editor textarea')?.focus({ preventScroll: true }))
}

/** 从某个目录点进来的新建：落点先选好。分区取包住这个目录的最长那个。 */
function landIn(dir: string) {
  const roots = zonesPayload.value?.zone_roots ?? {}
  const under = (root: string) => root !== '' && (dir === root || dir.startsWith(root + '/'))
  const zone = zones.value.filter((z) => under(roots[z] ?? '')).sort((a, b) => b.length - a.length)[0]
  form.target_zone = zone ?? (dir && zones.value.includes('.') ? '.' : zones.value[0]) ?? ''
  form.target_dir = zone ? dir.slice((roots[zone] ?? '').length + 1) : zones.value.includes('.') ? dir : ''
}

/** 新文档的开头：标题，加上这个分区必填的字段（日期填今天）。 */
function frontmatterFor(zone: string): string {
  const today = new Date().toLocaleDateString('sv-SE')
  const required = zonesPayload.value?.zone_required?.[zone] ?? []
  const lines = ['title', ...required.filter((f) => f !== 'title')].map((f) => `${f}: ${f === 'updated' ? today : ''}`.trimEnd())
  return ['---', ...lines, '---', '', ''].join('\n')
}

watch(
  () => form.target_zone,
  (zone) => {
    if (kind.value !== 'create' || form.content !== pristine.value) return
    form.content = pristine.value = zone ? frontmatterFor(zone) : ''
  },
)

watch(() => placeIn(route.query), start, { immediate: true })

function addEvidence() {
  form.evidence.push({ kind: 'source', value: '' })
}

/** 正文进了库（或进了提案）：不再算没保存，底稿也清掉。 */
function settled(what: string, here: () => boolean) {
  if (here()) {
    pristine.value = form.content
    previous.value = null
  }
  unsaved.drop(what)
}

/** 改内容 / 新建：直接保存，回到那一篇。 */
async function save(here: () => boolean) {
  const what = place.value
  const landing = [zoneRoot.value, form.target_dir.trim()].filter(Boolean).join('/')
  const saved = await api.saveDoc({
    ...(kind.value === 'edit'
      ? { basename: basename.value, base_version: baseVersion.value }
      : { directory: landing, filename: form.target_filename.trim() }),
    content: form.content,
    message: form.rationale.trim(),
    sources: form.evidence.filter((e) => e.value.trim()),
  })
  toast.push(saved.note ? `已保存。${saved.note}` : '已保存', saved.note ? 'warn' : 'ok', !!saved.note)
  settled(what, here)
  // 标题、目录可能变了：侧栏清单重拉
  void nav.refresh()
  if (here()) await router.push(`/doc/${saved.files[0].basename}`)
}

async function submit() {
  if (busy.value || locked.value) return
  const here = visit()
  const name = docTitle.value || basename.value || form.target_filename.trim()
  const doing = needsContent.value ? '保存' : '提交'
  busy.value = true
  error.value = ''
  // 先把覆盖意图定下来，再清闸门报告——canOverride 是从 gates 算出来的，
  // 反过来先清后算，勾了的「覆盖」永远发出去的是 false，撞同一道闸门撞到天荒地老。
  const override = canOverride.value && form.override_gates
  // 覆盖规则保存内容时借提案那一条走：它要理由与依据，没填就用一句话垫上
  const overriding = needsContent.value && override
  gates.value = []
  try {
    if (needsContent.value && !override) {
      await save(here)
      return
    }
    const what = place.value
    const why = form.rationale.trim() || (overriding ? '管理员覆盖写入规则' : '')
    const evidence = form.evidence.filter((e) => e.value.trim())
    const created = await api.propose({
      kind: kind.value,
      target_basename: basename.value || null,
      base_version: kind.value === 'edit' ? baseVersion.value : null,
      target_zone: needsLanding.value ? form.target_zone : null,
      target_dir: needsLanding.value ? form.target_dir.trim() || null : null,
      target_filename: needsLanding.value ? form.target_filename.trim() || null : null,
      content: needsContent.value ? form.content : '',
      rationale: why,
      evidence: overriding && !evidence.length ? [{ kind: 'note', value: why }] : evidence,
      apply: isAdmin.value && (form.apply || overriding),
      override_gates: override,
      rewrite_links: kind.value === 'move' && form.rewrite_links,
    })
    if (created.publish_error) {
      toast.push(`提案 #${created.id} 已通过，但还没完成：${created.publish_error}`, 'warn', true)
    } else if (form.apply || overriding) {
      toast.push(`已落库：${created.commit_sha?.slice(0, 10) ?? '完成'}`, 'ok')
    }
    if (overriding) settled(what, here)
    // 直接执行的已经落库：侧栏清单跟着变
    if (created.commit_sha) void nav.refresh()
    // 提案详情在「我的贡献」里（我发起的提案也列在那里）。
    if (here()) await router.push({ name: 'my-proposal', params: { id: String(created.id) } })
  } catch (err) {
    if (!here()) {
      // 会话没了的那一种不必说：人已经在登录页了
      if (err instanceof Unauthorized) return
      const why = err instanceof ApiError ? err.message : '提交失败'
      toast.push(`「${name}」没${doing}上：${why}`, 'bad', true)
      return
    }
    if (err instanceof ApiError) {
      error.value = err.message
      gates.value = gateReportOf(err.detail).flatMap((f) => f.results)
    } else {
      error.value = '提交失败'
    }
    // 两栏版常在长文档底下的吸顶右栏里点提交，出错条却在页顶：滚过去，不然点了像没反应。
    await nextTick()
    errorEl.value?.scrollIntoView?.({ block: 'start' })
  } finally {
    if (here()) busy.value = false
  }
}
</script>

<template>
  <div v-if="!allowed" class="proposepage narrow">
    <h1>{{ TITLES[kind] }}</h1>
    <p class="notice redirect">
      你没有写权限。在文档页右上角「⋯」里点「反馈问题」，说清哪里不对或缺了什么，会有人处理。
      <RouterLink v-if="basename" :to="`/doc/${basename}`">回到文档</RouterLink>
    </p>
  </div>
  <!-- 删除只剩理由与提交：整页收窄居中，不是只收表单。 -->
  <div v-else class="proposepage" :class="{ narrow: !twoCol }">
    <h1>{{ TITLES[kind] }}</h1>
    <p class="lede">
      <template v-if="kind === 'delete'">
        删除会一次性影响所有引用它的文档，所以提交前会先查一遍反链。
      </template>
      <template v-else-if="kind === 'move'">
        裸名链接按文件名解析，<strong>只换目录不会断链</strong>；改名会断，提交前会查。
      </template>
      <template v-else>
        保存就是知识库里的一个 commit。
      </template>
    </p>

    <div v-if="error" ref="errorEl" class="notice notice-bad" role="alert">{{ error }}</div>
    <!-- 闸门报告单独一张卡：原来嵌在红底的出错条里，「通过」那几行的绿字落在红底上读不清。
         卡片画在外面这一层：GateList 的根不带外观，往它根上挂类会和它自己的 scoped 规则打架。 -->
    <div v-if="gates.length" class="gatecard"><GateList :gates="gates" /></div>
    <DraftOffer
      v-if="offer"
      :at="offer.saved_at"
      :note="moved ? '这篇后来被人改过：恢复后放在编辑器下面，对照着改。' : ''"
      @restore="restore"
      @drop="discard"
    />

    <form ref="formEl" class="proposeform" :class="{ split: twoCol }" @submit.prevent="submit">
      <div v-if="basename" class="target">
        <ZoneTile :zone="docZone || null" :size="30" />
        <span class="what">{{ verb }} <strong>{{ docTitle || basename }}</strong></span>
        <code>{{ docPath }}</code>
        <!-- 开新标签页：对照着改，不离开编辑器 -->
        <RouterLink class="button ghost small view" :to="`/doc/${basename}`" target="_blank" rel="noopener">
          查看原文<ExternalLink :size="13" aria-hidden="true" />
        </RouterLink>
      </div>

      <div v-if="twoCol" class="main">
        <section v-if="needsLanding" class="landing">
          <label class="formfield">
            放到哪个分区
            <select v-model="form.target_zone" required>
              <option v-for="z in zones" :key="z" :value="z">{{ zoneLabel(z) }}</option>
            </select>
          </label>
          <label class="formfield">
            目录（可空＝直接放在分区目录下）
            <input
              v-model="form.target_dir"
              type="text"
              list="zone-dirs"
              placeholder="如 guides 或 orders/refund"
              autocomplete="off"
            />
            <datalist id="zone-dirs">
              <option v-for="d in dirsForZone" :key="d" :value="d" />
            </datalist>
            <span class="hint">
              <template v-if="dirsForZone.length">可以从已有的 {{ dirsForZone.length }} 个目录里挑，也可以写一个新的。</template>
              <template v-else>写一个新的也行，</template>目录会随文件一起建出来。
            </span>
          </label>
          <label class="formfield">
            文件名
            <input v-model="form.target_filename" type="text" placeholder="如 快速上手.md" required />
            <span class="hint">链接按文件名找文档，别和已有的重名。</span>
          </label>
          <p class="path">
            最终落点 <code>{{ preview }}</code>
          </p>
        </section>

        <SourceEditor
          v-if="needsContent"
          v-model="form.content"
          label="全文（含 frontmatter）"
          required
          :readonly="busy || locked"
        />
        <PreviousText v-if="previous !== null" :text="previous" />
      </div>

      <aside class="side">
        <section class="box">
          <label class="lbl" for="p-why">
            <template v-if="needsContent">改了什么（可不填）</template>
            <template v-else>为什么要{{ kind === 'delete' ? '删' : '移' }}（必填）</template>
          </label>
          <textarea id="p-why" v-model="form.rationale" rows="4" :required="!needsContent" />
          <p v-if="needsContent" class="hint">写进 commit 说明。</p>
        </section>

        <fieldset v-if="needsContent" class="box evidence">
          <legend>依据（可不填）</legend>
          <p class="hint">凭什么这么写。一起记进 commit，以后好核对。</p>
          <div v-for="(e, i) in form.evidence" :key="i" class="row">
            <select v-model="e.kind" :aria-label="`第 ${i + 1} 条依据的类型`">
              <option value="source">源码位置</option>
              <option value="commit">commit hash</option>
              <option value="db">数据查询</option>
              <option value="note">文字说明</option>
            </select>
            <input
              v-model="e.value"
              type="text"
              :aria-label="`第 ${i + 1} 条依据的内容`"
              placeholder="如 src/orders/create.py:120"
            />
          </div>
          <button type="button" class="ghost small addrow" @click="addEvidence">
            <Plus :size="14" aria-hidden="true" />再加一条
          </button>
        </fieldset>
        <p v-else class="hint box">
          提交前会查有没有别的文档还指着它。
        </p>

        <label v-if="kind === 'move'" class="box inline rewrite">
          <input v-model="form.rewrite_links" type="checkbox" />
          <span>
            改名时一起改写指向它的链接
            <span class="hint">只有指向它的文档你都能写时才行；有一处写不了，提交时会说明原因，请找管理员处理。</span>
          </span>
        </label>

        <fieldset v-if="isAdmin && (!needsContent || canOverride)" class="box adminbox">
          <legend>管理员</legend>
          <template v-if="!needsContent">
            <label class="inline">
              <input v-model="form.apply" type="checkbox" />
              直接执行，不等人审
            </label>
            <p class="hint">检查、署名、审计一样不少，只是不停在等人审这一步。</p>
          </template>
          <template v-if="canOverride">
            <label class="inline warn-text">
              <input v-model="form.override_gates" type="checkbox" />
              覆盖没过的 {{ blocked.length }} 条规则
            </label>
            <p class="hint">检查照跑、结论照记，只是不拦。每次覆盖都写审计。</p>
          </template>
        </fieldset>

        <button
          type="submit"
          class="primary submit"
          :class="{ danger: kind === 'delete' }"
          :disabled="busy || locked"
        >
          <template v-if="needsContent">{{ busy ? '保存中…' : '保存' }}</template>
          <template v-else>{{ busy ? '提交中…' : form.apply ? `直接${TITLES[kind]}` : '提交，等人审' }}</template>
        </button>
      </aside>
    </form>
    <AskDialog ref="dialog" />
  </div>
</template>

<style scoped>
.proposepage {
  max-width: 1240px;
  margin-inline: auto;
}
/* 删除（单栏）：整页收成 640 居中——只收表单的话，它会在 1240 宽的页面里靠左。 */
.proposepage.narrow {
  max-width: 640px;
}
/* 超宽屏（≥2200px）：两栏放到 1600（编辑器约 1200，和文档页超宽屏的正文同宽），单栏放到 800
   ——2560 宽屏上不留两大片空白。 */
@media (min-width: 2200px) {
  .proposepage {
    max-width: 1600px;
  }
  .proposepage.narrow {
    max-width: 800px;
  }
}

.gatecard {
  margin: -0.6rem 0 1.2rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}

/* 单栏（删除）：宽度由上面的 .narrow 管。 */
.proposeform {
  display: flex;
  flex-direction: column;
  gap: 1rem;
}
/* 两栏：左边编辑器 / 落点，右边 360px 吸顶放必填项。 */
.proposeform.split {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 360px;
  align-items: start;
  gap: 1.4rem;
}

.target {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
  padding: 0.75rem 1rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
.target code {
  min-width: 0;
  overflow-wrap: anywhere;
}
.target .view {
  margin-left: auto;
}

.main {
  display: flex;
  flex-direction: column;
  gap: 1rem;
  min-width: 0;
}
.landing {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  padding: 1.1rem 1.25rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
.landing .hint {
  font-weight: 400;
}
.path {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.875rem;
}

.side {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  min-width: 0;
}
.notice-bad {
  /* 滚进视野时别被吸顶的顶栏盖住。 */
  scroll-margin-top: calc(var(--top-offset) + 1rem);
}
.split .side {
  position: sticky;
  top: calc(var(--top-offset) + 1.25rem);
  /* 底下让出接入球那一角（--fab-clear；和文档页吸顶右栏同一个做法）：吸顶的右栏滚不走，
     不扣的话 1440 宽下球一直压着最底下的提交键。 */
  max-height: calc(var(--page-h) - 1.25rem - var(--fab-clear, 74px));
  overflow-y: auto;
  /* 滚动容器会把焦点环裁在自己的盒子里：四周垫 4px、再用负外边距抵回去，2px 环加 2px 偏移刚好放得下。 */
  padding: 4px;
  margin: -4px;
}
.box {
  margin: 0;
  padding: 0.9rem 1.05rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
}
section.box {
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
}
.lbl {
  font-size: 0.84rem;
  font-weight: 500;
}
.box textarea {
  width: 100%;
}
/* fieldset 的 legend 默认骑在边框线上：浮起来、占满一行，就落进卡片里了。 */
.box legend {
  float: left;
  width: 100%;
  margin: 0 0 0.2rem;
  padding: 0;
  color: var(--fg);
  font-size: 0.84rem;
  font-weight: 500;
  letter-spacing: 0;
}
.box legend + * {
  clear: both;
}
.evidence > * + * {
  margin-top: 0.5rem;
}
.evidence .hint {
  margin: 0;
  font-size: 0.8rem;
}
.evidence .row {
  display: flex;
  gap: 0.4rem;
}
.evidence .row select {
  flex: none;
  width: 8.5rem;
}
.evidence .row input {
  flex: 1;
  min-width: 0;
}
p.hint.box {
  font-size: 0.84rem;
}

.adminbox .inline {
  display: flex;
  align-items: center;
  gap: 0.45rem;
  font-size: 0.9rem;
}
.adminbox .hint {
  margin: 0.3rem 0 0.4rem 1.4rem;
  font-size: 0.8rem;
}

.submit {
  width: 100%;
  height: 44px;
  font-size: 0.95rem;
}

/* 移动的「一起改写反链」：勾选框在左，说明在下。 */
.rewrite {
  display: flex;
  align-items: flex-start;
  gap: 0.5rem;
  font-size: 0.9rem;
}
.rewrite input {
  margin-top: 0.3rem;
}
.rewrite .hint {
  display: block;
  margin-top: 0.2rem;
  font-size: 0.8rem;
}
.redirect {
  line-height: 1.75;
}

/* 内容区放不下「可用的编辑器 + 360px」时改单栏，右栏不再吸顶。 */
@media (max-width: 1180px) {
  .proposeform.split {
    grid-template-columns: minmax(0, 1fr);
  }
  .split .side {
    position: static;
    max-height: none;
    overflow: visible;
  }
  /* 单栏时编辑器不能随全文长到几千像素，把 rationale 与提交键挤到整篇原文后面：限高，
     由编辑器外框自己滚——镜像与 textarea 在同一个滚动容器里一起走，不会错位。
     这条落在 SourceEditor 的根上（子组件根带着本页的 scope 属性），(0,4,0) 盖得过它自己的
     .editor { overflow: hidden }（第二轮审查 Important 3）。 */
  .split .main .editor {
    max-height: 70vh;
    overflow-y: auto;
  }
}
</style>
