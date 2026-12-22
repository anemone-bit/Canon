<script setup lang="ts">
import { CircleAlert, Plus } from 'lucide-vue-next'
import { computed, nextTick, reactive, ref, watch } from 'vue'

import AskDialog from '../AskDialog.vue'
import BotOptions from './BotOptions.vue'
import { api } from '../../api'
import {
  DELETE_WARNING,
  DROP_CONTEXT_WARNING,
  GROUP_WARNING,
  IDLE_DEFAULT,
  NAME_MISSING_HINT,
  PLATFORM_LABEL,
  SETUP_STEPS,
  canReconnect,
  changed,
  chatLabel,
  failText,
  formOf,
  listNote,
  missingText,
  monthDay,
  nameProblem,
  optionsProblem,
  rowBadge,
  statusLabel,
  statusLine,
  statusTone,
  switchOff,
  userLabel,
  wildcardRoles,
} from '../../lib/bots'
import type { BotForm } from '../../lib/bots'
import { useToast } from '../../stores/toast'
import type { BotChat, BotItem, BotUpdate, BotUser, BotsPayload, RolesPayload } from '../../types'

/**
 * 访问管理 · 机器人（版面照角色页的主从两栏）。
 *
 * 左栏一行一个机器人（状态点、名称、「Lark · 角色」、已停用 / 连接失败）+「添加机器人」；右栏只放选中的那一个，
 * 或添加表单。判断都在 lib/bots.ts（状态怎么说、名字合不合规、改了哪些字段），这里只管摆。
 *
 * **App Secret 不进页面**：详情里只写「已设置」；点「更换」才出现一个空的密码输入框（不预填），保存时才随 PUT 发出，
 * 存完就收起、输入框里的字随之没了。添加表单里的那个也一样，不回显、不进提示。后端的错误原因里本来就没有它。
 *
 * 右栏的改动（角色、两个开关、上下文存库 / 闲置时长 / 帮助文案 / 补充提示词）按机器人记草稿：换机器人、切页签、
 * 5 秒一次的重拉都不丢；「保存」只发变了的字段（changed），没变、或四项里有不合规的时是灰的。取消勾选「上下文存库」
 * 保存前先确认（已存的上下文会立即删），点取消什么都不发、草稿还在。
 */
const props = withDefaults(
  defineProps<{
    data: BotsPayload
    /** 角色清单：加角色的下拉、全库放行的提示都从它来 */
    roles: RolesPayload
    /** 重拉机器人列表（父页面接着会按状态决定要不要定时重拉） */
    refresh: () => Promise<void>
    /** 选中的机器人 id（v-model:selected）；null 或已经不存在的 id → 第一个机器人 */
    selected: number | null
    /** 页签开着没有：父页面用 v-show 把它常驻着，藏起来时不去拉群名单与使用者，切过来才拉 */
    active?: boolean
  }>(),
  { active: true },
)
const emit = defineEmits<{ 'update:selected': [id: number | null] }>()

const toast = useToast()
/** 在途的请求，键是操作名（含机器人 id）：几件事同时在做时互不覆盖。 */
const busy = reactive(new Set<string>())
const ask = ref<InstanceType<typeof AskDialog> | null>(null)
const list = ref<HTMLElement | null>(null)
const detail = ref<HTMLElement | null>(null)
/** 右栏正在显示「添加机器人」表单。 */
const creating = ref(false)

const current = computed<BotItem | null>(
  () => props.data.bots.find((b) => b.id === props.selected) ?? props.data.bots[0] ?? null,
)
const missing = computed(() => missingText(props.data.state))
/** 开关关着：顶上那句后面带一个去系统设置的链接（开关在那里改，改了立即生效）。 */
const toSettings = computed(() => switchOff(props.data.state))
const storeReady = computed(() => props.data.state.secret_store)
/** 能挂给机器人的角色：admin 不行（那样它能看见整个知识库）。 */
const roleNames = computed(() => props.roles.roles.map((r) => r.role).filter((r) => r !== 'admin'))

// 实际显示的与 selected 不一致（null、认不出、刚被删）：把实际选中的回写给父页面，地址栏才不留着 bot=99。
// 一致以后不再发，不会来回打转。
watch(
  [() => current.value?.id ?? null, () => props.selected],
  ([shown, wanted]) => {
    if (shown !== wanted) emit('update:selected', shown)
  },
  { immediate: true },
)

async function run(tag: string, fn: () => Promise<void>) {
  busy.add(tag)
  try {
    await fn()
  } catch (err) {
    toast.push(failText(err), 'bad')
  } finally {
    busy.delete(tag)
  }
}

// ── 选中与焦点 ──

/** 两栏改成上下以后（列表在上、详情在下）：点完把详情滚进视野，不然看起来像没反应。看两块实际的位置，不看视口宽。 */
async function revealDetail() {
  await nextTick()
  const top = list.value?.getBoundingClientRect()
  const bottom = detail.value?.getBoundingClientRect()
  if (!top || !bottom || top.height === 0 || top.bottom > bottom.top) return
  detail.value?.scrollIntoView?.({ block: 'start' })
}

function pick(id: number) {
  if (creating.value) {
    // 离开添加表单：填了一半的（包括 Secret）一并丢掉，下次点「添加机器人」是空表单
    creating.value = false
    resetDraft()
  }
  emit('update:selected', id)
  void revealDetail()
}

/** 焦点落到左栏的某一行：建完、删完，原来那颗键没了，焦点不该掉到 <body>。认不出的 id 落到第一行。 */
async function focusRow(id: number | null) {
  await nextTick()
  const rows = [...(list.value?.querySelectorAll<HTMLButtonElement>('.botrow') ?? [])]
  ;(rows.find((b) => b.dataset.bot === String(id)) ?? rows[0])?.focus({ preventScroll: true })
  void revealDetail()
}

// ── 右栏：改角色与开关 ──

const drafts = reactive<Record<number, BotForm>>({})
const form = computed<BotForm>(() => {
  const b = current.value
  return b
    ? (drafts[b.id] ?? formOf(b))
    : {
        roles: [],
        group_enabled: false,
        link_sources: true,
        keep_context: false,
        idle_minutes: IDLE_DEFAULT,
        help_text: '',
        extra_prompt: '',
      }
})
/** App Secret：点「更换」才出现输入框；字只存在这个输入框里，保存时才发。 */
const replacing = ref(false)
const secret = ref('')
/** 保存被后端拒绝的原因（「Lark 不认这组凭据：…」「连不上 Lark…」）：原样留在表单上，改了东西、换机器人、存成功才收起。 */
const saveError = ref('')

const diff = computed<BotUpdate>(() => (current.value ? changed(current.value, form.value) : {}))
const payload = computed<BotUpdate>(() => {
  const text = secret.value.trim()
  return replacing.value && text ? { ...diff.value, app_secret: text } : diff.value
})
/** 四项里有不合规的（各自的话在 BotOptions 里字段下面）：不许保存。 */
const optionsBad = computed(() => optionsProblem(form.value) !== null)
const canSave = computed(() => Object.keys(payload.value).length > 0 && !optionsBad.value)
const rolesChanged = computed(() => diff.value.roles !== undefined)
const wild = computed(() => wildcardRoles(form.value.roles, props.roles))
/** 下拉里能加的角色：还没挂上的。 */
const addable = computed(() => roleNames.value.filter((r) => !form.value.roles.includes(r)))

function patch(next: Partial<BotForm>) {
  const b = current.value
  if (!b) return
  drafts[b.id] = { ...form.value, ...next }
  saveError.value = ''
}

function addRole(event: Event) {
  const el = event.target as HTMLSelectElement
  const role = el.value
  el.value = '' // 下拉只是个「加」的入口，选完回到占位项
  if (role && !form.value.roles.includes(role)) patch({ roles: [...form.value.roles, role] })
}

function dropRole(role: string) {
  patch({ roles: form.value.roles.filter((r) => r !== role) })
}

const checked = (event: Event) => (event.target as HTMLInputElement).checked

function openSecret() {
  replacing.value = true
}

function closeSecret() {
  replacing.value = false
  secret.value = ''
  saveError.value = ''
}

// 换机器人：没存的 Secret 不带到别的机器人上，上一个的错误也不留在这一个上
watch(() => current.value?.id, closeSecret)
// 在 Secret 输入框里改字（包括 closeSecret 清空它）：上一次的拒绝原因作废
watch(secret, () => {
  saveError.value = ''
})

async function save() {
  const b = current.value
  if (!b || !canSave.value) return
  const body = payload.value
  const sent = drafts[b.id]
  // 取消勾选「上下文存库」：库里已存的上下文会立即删掉，不能撤销，先问一句；取消 / 关掉对话框什么都不发（草稿还在）
  if (body.keep_context === false) {
    const ok = await ask.value?.ask({
      title: `关掉「${b.name}」的上下文存库？`,
      message: DROP_CONTEXT_WARNING,
      confirmLabel: '确定',
      danger: true,
    })
    if (ok !== true) return
  }
  return run(`save:${b.id}`, async () => {
    saveError.value = ''
    try {
      await api.updateBot(b.id, body)
    } catch (err) {
      // 原因留在表单上（与添加表单一致），不另弹提示；存的时候已经换了机器人就不贴到别人身上
      if (current.value?.id === b.id) saveError.value = failText(err, '保存失败')
      return
    }
    toast.push(`已保存 ${b.name}`)
    if (current.value?.id === b.id) closeSecret()
    await props.refresh()
    // 重拉回来、已保存的值就位以后再丢草稿，中间不回落到旧值；存的时候又改了的（草稿换了一份）留着
    if (drafts[b.id] === sent) delete drafts[b.id]
  })
}

function toggleEnabled() {
  const b = current.value
  if (!b) return
  return run(`enable:${b.id}`, async () => {
    await api.updateBot(b.id, { enabled: !b.enabled })
    toast.push(b.enabled ? `已停用 ${b.name}` : `已启用 ${b.name}，正在连接`)
    await props.refresh()
  })
}

function reconnect() {
  const b = current.value
  if (!b) return
  return run(`reconnect:${b.id}`, async () => {
    await api.reconnectBot(b.id)
    toast.push(`正在重连 ${b.name}`)
    await props.refresh()
  })
}

async function remove() {
  const b = current.value
  if (!b) return
  const ok = await ask.value?.ask({
    title: `删除机器人「${b.name}」？`,
    message: DELETE_WARNING,
    confirmLabel: '删除',
    danger: true,
  })
  if (ok !== true) return
  return run(`delete:${b.id}`, async () => {
    await api.deleteBot(b.id)
    delete drafts[b.id]
    toast.push(`已删除 ${b.name}`)
    // 选中的已经不在重拉回来的列表里，自动落到第一个并回写
    await props.refresh()
    await focusRow(null)
  })
}

// ── 群（开了群聊才有） ──

/** 「谁的」跟着 id 记：换机器人时上一个的名单不会闪在新的底下。 */
const chatsBox = ref<{ id: number; chats: BotChat[]; error: string } | null>(null)
const chatsHere = computed(() => (chatsBox.value && chatsBox.value.id === current.value?.id ? chatsBox.value : null))
let chatSeq = 0

async function loadChats() {
  const b = current.value
  if (!b || !b.group_enabled || !props.active) return
  const mine = ++chatSeq
  try {
    const out = await api.botChats(b.id)
    if (mine === chatSeq) chatsBox.value = { id: b.id, chats: out.chats, error: '' }
  } catch (err) {
    if (mine === chatSeq) chatsBox.value = { id: b.id, chats: [], error: failText(err, '群名单没拉到') }
  }
}

// 待开通数变了（有人在群里 @ 了、列表重拉了）也重拉名单
watch(
  [() => current.value?.id, () => current.value?.group_enabled, () => current.value?.pending_chats, () => props.active],
  () => void loadChats(),
  { immediate: true },
)

function chatAction(c: BotChat, text: string, call: (id: number) => Promise<unknown>) {
  const b = current.value
  if (!b) return
  return run(`chat:${b.id}:${c.chat_id}`, async () => {
    await call(b.id)
    toast.push(text)
    await Promise.all([loadChats(), props.refresh()])
  })
}

/** 这一行的请求在途：连点不会重复发（第二次的 DELETE 会 404）。 */
const chatBusy = (c: BotChat) => busy.has(`chat:${current.value?.id}:${c.chat_id}`)
const allowChat = (c: BotChat) => chatAction(c, '已开通', (id) => api.allowBotChat(id, c.chat_id))
const dropChat = (c: BotChat, text: string) => chatAction(c, text, (id) => api.removeBotChat(id, c.chat_id))

// ── 使用者 ──

const days = ref<7 | 30 | 90>(30)
const ranges = [7, 30, 90] as const
const usersBox = ref<{ id: number; days: number; users: BotUser[]; error: string } | null>(null)
const usersHere = computed(() => {
  const box = usersBox.value
  return box && box.id === current.value?.id && box.days === days.value ? box : null
})
let userSeq = 0

async function loadUsers() {
  const b = current.value
  if (!b || !props.active) return
  const range = days.value
  const mine = ++userSeq
  try {
    const out = await api.botUsers(b.id, range)
    if (mine === userSeq) usersBox.value = { id: b.id, days: range, users: out.users, error: '' }
  } catch (err) {
    if (mine === userSeq) usersBox.value = { id: b.id, days: range, users: [], error: failText(err, '使用者没拉到') }
  }
}

watch([() => current.value?.id, days, () => props.active], () => void loadUsers(), { immediate: true })

// ── 添加 ──

const draft = reactive({
  name: '',
  platform: 'lark' as 'lark' | 'feishu',
  app_id: '',
  app_secret: '',
  roles: [] as string[],
  group_enabled: false,
  link_sources: true,
  keep_context: false,
  idle_minutes: IDLE_DEFAULT,
  help_text: '',
  extra_prompt: '',
})
const platforms = ['lark', 'feishu'] as const
const nameTouched = ref(false)
const createError = ref('')
/** 名称不合规当场提示：填过东西或离开过输入框才说，一进表单不先红一片。 */
const nameHint = computed(() => (nameTouched.value || draft.name !== '' ? nameProblem(draft.name) : null))
const draftWild = computed(() => wildcardRoles(draft.roles, props.roles))
/** 四项不合规（话在字段下面）：「添加」灰着。 */
const draftOptionsBad = computed(() => optionsProblem(draft) !== null)

function resetDraft() {
  draft.name = ''
  draft.platform = 'lark'
  draft.app_id = ''
  draft.app_secret = ''
  draft.roles = []
  draft.group_enabled = false
  draft.link_sources = true
  draft.keep_context = false
  draft.idle_minutes = IDLE_DEFAULT
  draft.help_text = ''
  draft.extra_prompt = ''
  nameTouched.value = false
  createError.value = ''
}

/** 右栏换成添加表单：焦点进第一个输入框。 */
async function startCreate() {
  closeSecret()
  creating.value = true
  void revealDetail()
  await nextTick()
  detail.value?.querySelector<HTMLInputElement>('.addform input')?.focus()
}

/** 「取消」：表单连同「取消」键一起没了，焦点还给「添加机器人」；填了一半的（包括 Secret）一并丢掉。 */
function cancelCreate() {
  creating.value = false
  resetDraft()
  void nextTick(() => list.value?.querySelector<HTMLButtonElement>('.newbot')?.focus())
}

async function submitCreate() {
  if (busy.has('create')) return
  nameTouched.value = true
  if (nameProblem(draft.name) !== null || draftOptionsBad.value) return
  createError.value = ''
  busy.add('create')
  try {
    let out: BotItem
    try {
      out = await api.createBot({
        name: draft.name.trim(),
        platform: draft.platform,
        app_id: draft.app_id.trim(),
        app_secret: draft.app_secret.trim(),
        roles: [...draft.roles],
        group_enabled: draft.group_enabled,
        link_sources: draft.link_sources,
        keep_context: draft.keep_context,
        idle_minutes: draft.idle_minutes,
        help_text: draft.help_text,
        extra_prompt: draft.extra_prompt,
      })
    } catch (err) {
      // 后端的原因原样放在表单里（「Lark 不认这组凭据：…」这类话要让人看见，不只是一闪而过的提示）；已填的留着好改了重试
      createError.value = failText(err, '添加失败')
      return
    }
    toast.push(`已添加 ${out.name}，正在连接`)
    draft.app_secret = '' // 建好了，Secret 不再留在输入框里
    await props.refresh()
    // 先等列表里有了它再选：不然「认不出的 id 落到第一个」会把它顶掉
    emit('update:selected', out.id)
    creating.value = false
    resetDraft()
    await focusRow(out.id)
  } finally {
    busy.delete('create')
  }
}
</script>

<template>
  <div class="bots">
    <p v-if="missing" class="notice notice-warn has-icon topnote" role="status">
      <CircleAlert :size="16" aria-hidden="true" /><span
        >{{ missing }}<template v-if="toSettings">。<RouterLink to="/admin/settings">去系统设置打开</RouterLink></template></span
      >
    </p>

    <div class="mdsplit">
      <!-- 左栏：机器人列表。一组按钮，不是导航。 -->
      <div ref="list" class="botlist" role="group" aria-label="机器人">
        <button type="button" class="newbot" :class="{ on: creating }" :disabled="!storeReady" @click="startCreate">
          <Plus :size="16" aria-hidden="true" />添加机器人
        </button>
        <p v-if="!storeReady" class="hint">要先在部署里配 CANON_SECRET_KEY</p>
        <ul v-if="data.bots.length">
          <li v-for="b in data.bots" :key="b.id">
            <button
              type="button"
              class="botrow"
              :data-bot="b.id"
              :class="{ on: !creating && b.id === current?.id }"
              :aria-current="!creating && b.id === current?.id ? 'true' : undefined"
              @click="pick(b.id)"
            >
              <span class="line1">
                <span class="dot" :class="`tone-${statusTone(b.status.state)}`" aria-hidden="true" />
                <!-- 读屏只听一遍状态：有徽标（已停用 / 连接失败）时徽标说，没有时才由这段隐藏文字说 -->
                <span v-if="!rowBadge(b)" class="sr-only">{{ statusLabel(b.status.state) }}</span>
                <span class="bname">{{ b.name }}</span>
                <span v-if="rowBadge(b)" class="badge" :class="`badge-${rowBadge(b)?.tone}`">{{ rowBadge(b)?.text }}</span>
              </span>
              <span class="line2 bnote">{{ listNote(b) }}</span>
            </button>
          </li>
        </ul>
      </div>

      <!-- 右栏：添加表单，或选中的那一个机器人；接入步骤两种情况下都在底下。 -->
      <section ref="detail" class="detail">
        <form v-if="creating" class="addform" @submit.prevent="submitCreate">
          <h2>添加机器人</h2>
          <div class="formgrid cols-2">
            <label class="formfield">
              名称
              <input
                v-model="draft.name"
                type="text"
                name="bot-name"
                placeholder="如 客服知识库助手"
                autocomplete="off"
                :aria-invalid="nameHint ? 'true' : undefined"
                @blur="nameTouched = true"
              />
              <span v-if="nameHint" class="fielderr">{{ nameHint }}</span>
            </label>
            <fieldset class="formfield platform">
              <legend>平台</legend>
              <div class="chips">
                <label v-for="p in platforms" :key="p" class="checkchip" :class="{ on: draft.platform === p }">
                  <input v-model="draft.platform" type="radio" name="bot-platform" :value="p" />{{ PLATFORM_LABEL[p] }}
                </label>
              </div>
            </fieldset>
            <label class="formfield">
              App ID
              <input v-model="draft.app_id" type="text" name="app-id" placeholder="cli_…" autocomplete="off" required />
            </label>
            <label class="formfield">
              App Secret
              <input
                v-model="draft.app_secret"
                type="password"
                name="app-secret"
                autocomplete="new-password"
                required
              />
            </label>
          </div>
          <fieldset class="pick">
            <legend>角色</legend>
            <div class="chips">
              <label
                v-for="r in roleNames"
                :key="r"
                class="checkchip rolepick"
                :class="{ on: draft.roles.includes(r) }"
              >
                <input v-model="draft.roles" type="checkbox" :value="r" />{{ r }}
              </label>
            </div>
          </fieldset>
          <p v-if="draftWild.length" class="notice notice-warn wild">
            {{ draftWild.join('、') }} 放行全库：这个机器人能答出库里的任何内容
          </p>
          <div class="switches">
            <div class="switch">
              <label class="checkchip" :class="{ on: draft.group_enabled }">
                <input v-model="draft.group_enabled" type="checkbox" />允许在群里 @ 使用
              </label>
              <p class="hint">{{ GROUP_WARNING }}</p>
            </div>
            <div class="switch">
              <label class="checkchip" :class="{ on: draft.link_sources }">
                <input v-model="draft.link_sources" type="checkbox" />回答的出处带知识库链接
              </label>
            </div>
          </div>
          <BotOptions
            :value="draft"
            :help-default="data.help_default"
            @patch="(next) => Object.assign(draft, next)"
          />
          <p v-if="createError" class="notice notice-bad" role="alert">{{ createError }}</p>
          <div class="formfoot">
            <span />
            <div class="btns">
              <button type="button" class="ghost" @click="cancelCreate">取消</button>
              <button type="submit" class="primary" :disabled="busy.has('create') || draftOptionsBad">添加</button>
            </div>
          </div>
        </form>

        <div v-else-if="current" class="botedit">
          <header class="dhead">
            <div class="dtitle">
              <h2>{{ current.name }}</h2>
            </div>
            <div class="dactions">
              <button type="button" class="small" :disabled="busy.has(`enable:${current.id}`)" @click="toggleEnabled">
                {{ current.enabled ? '停用' : '启用' }}
              </button>
              <button type="button" class="danger small" :disabled="busy.has(`delete:${current.id}`)" @click="remove">
                删除
              </button>
            </div>
          </header>

          <p class="statusline">
            <span class="dot" :class="`tone-${statusTone(current.status.state)}`" aria-hidden="true" />
            <span class="stext">{{ statusLine(current.status) }}</span>
            <button
              v-if="canReconnect(current.status.state)"
              type="button"
              class="small"
              :disabled="busy.has(`reconnect:${current.id}`)"
              @click="reconnect"
            >
              重连
            </button>
          </p>

          <dl class="kv">
            <dt>平台</dt>
            <dd>{{ PLATFORM_LABEL[current.platform] }}</dd>

            <dt>App ID</dt>
            <dd><code>{{ current.app_id }}</code></dd>

            <dt>App Secret</dt>
            <dd class="secretrow">
              <template v-if="!replacing">
                <span>已设置</span>
                <button type="button" class="small" :disabled="!storeReady" @click="openSecret">更换</button>
                <span v-if="!storeReady" class="hint">要先在部署里配 CANON_SECRET_KEY</span>
              </template>
              <template v-else>
                <input
                  v-model="secret"
                  type="password"
                  name="app-secret"
                  autocomplete="new-password"
                  placeholder="新的 App Secret"
                  aria-label="新的 App Secret"
                />
                <button type="button" class="ghost small" @click="closeSecret">取消</button>
              </template>
            </dd>

            <dt>角色</dt>
            <dd>
              <div class="rolebox">
                <ul class="chips">
                  <li v-for="r in form.roles" :key="r" class="rolechip" :class="{ dead: current.dead_roles.includes(r) }">
                    <span class="rname">{{ r }}</span>
                    <span v-if="current.dead_roles.includes(r)" class="badge badge-warn">已删除</span>
                    <button type="button" class="rm" :aria-label="`移除角色 ${r}`" @click="dropRole(r)">×</button>
                  </li>
                </ul>
                <select v-if="addable.length" class="addrole" aria-label="加角色" @change="addRole">
                  <option value="">+ 加角色</option>
                  <option v-for="r in addable" :key="r" :value="r">{{ r }}</option>
                </select>
                <span class="visible dim num">{{ rolesChanged ? '可见篇数保存后更新' : `可见 ${current.visible_docs} 篇` }}</span>
              </div>
              <p v-if="wild.length" class="notice notice-warn wild">
                {{ wild.join('、') }} 放行全库：这个机器人能答出库里的任何内容
              </p>
            </dd>

            <dt>群聊</dt>
            <dd class="switch">
              <label class="checkchip" :class="{ on: form.group_enabled }">
                <input type="checkbox" :checked="form.group_enabled" @change="patch({ group_enabled: checked($event) })" />允许在群里 @ 使用
              </label>
              <p class="hint">{{ GROUP_WARNING }}</p>
            </dd>

            <dt>出处链接</dt>
            <dd class="switch">
              <label class="checkchip" :class="{ on: form.link_sources }">
                <input type="checkbox" :checked="form.link_sources" @change="patch({ link_sources: checked($event) })" />回答的出处带知识库链接
              </label>
            </dd>
          </dl>

          <!-- 换机器人时重建：闲置时长输入框里没打完的原文不带到别的机器人上 -->
          <BotOptions
            :key="current.id"
            :value="form"
            :help-default="data.help_default"
            @patch="patch"
          />

          <p v-if="saveError" class="notice notice-bad saveerr" role="alert">{{ saveError }}</p>
          <div class="formfoot">
            <span />
            <button type="button" class="primary" :disabled="!canSave || busy.has(`save:${current.id}`)" @click="save">
              保存
            </button>
          </div>

          <section v-if="current.group_enabled" class="chats">
            <h3>群</h3>
            <p v-if="chatsHere?.error" class="notice notice-bad" role="alert">{{ chatsHere.error }}</p>
            <ul v-else-if="chatsHere?.chats.length" class="chatlist">
              <li v-for="c in chatsHere.chats" :key="c.chat_id" class="chatrow">
                <span class="badge" :class="c.status === 'pending' ? 'badge-warn' : 'badge-ok'">
                  {{ c.status === 'pending' ? '待开通' : '已开通' }}
                </span>
                <span class="clabel">{{ chatLabel(c) }}</span>
                <span class="cacts">
                  <template v-if="c.status === 'pending'">
                    <button type="button" class="primary small" :disabled="chatBusy(c)" @click="allowChat(c)">开通</button>
                    <button type="button" class="small" :disabled="chatBusy(c)" @click="dropChat(c, '已忽略')">忽略</button>
                  </template>
                  <button v-else type="button" class="small" :disabled="chatBusy(c)" @click="dropChat(c, '已取消开通')">
                    取消
                  </button>
                </span>
              </li>
            </ul>
            <p v-else-if="chatsHere" class="hint">还没有人在群里 @ 过这个机器人。</p>
          </section>

          <section class="users">
            <div class="sechead">
              <h3>使用者</h3>
              <select v-model.number="days" class="range" aria-label="统计区间">
                <option v-for="n in ranges" :key="n" :value="n">近 {{ n }} 天</option>
              </select>
            </div>
            <p v-if="usersHere?.error" class="notice notice-bad" role="alert">{{ usersHere.error }}</p>
            <table v-else-if="usersHere?.users.length" class="table">
              <thead>
                <tr>
                  <th>姓名</th>
                  <th>提问</th>
                  <th>报告</th>
                  <th>首次</th>
                  <th>最近</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="u in usersHere.users" :key="u.open_id">
                  <td>
                    {{ userLabel(u) }}
                    <span v-if="!u.name.trim()" class="noname dim" :title="NAME_MISSING_HINT">未取到姓名</span>
                  </td>
                  <td class="num">{{ u.asks }}</td>
                  <td class="num">{{ u.reports }}</td>
                  <td class="num">{{ monthDay(u.first_at) }}</td>
                  <td class="num">{{ monthDay(u.last_at) }}</td>
                </tr>
              </tbody>
            </table>
            <p v-else-if="usersHere" class="hint">这段时间还没有人用过</p>
          </section>
        </div>

        <p v-else class="empty">还没有机器人。点左边的「添加机器人」，填 App ID 和 App Secret 就能接上。</p>

        <details class="steps">
          <summary>接入步骤</summary>
          <ol>
            <li v-for="s in SETUP_STEPS" :key="s">{{ s }}</li>
          </ol>
        </details>
      </section>
    </div>

    <AskDialog ref="ask" />
  </div>
</template>

<style scoped>
/* 两栏改上下按组件自己的宽度切：内容区比视口窄一截，看视口宽不准。 */
.bots {
  container-type: inline-size;
}
.topnote {
  margin-bottom: 1rem;
}

/* ── 左栏：宽屏上吸顶、自己滚动，右栏再长也不用回头找列表 ── */
.botlist {
  position: sticky;
  top: calc(var(--top-offset) + 1rem);
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  max-height: calc(var(--page-h) - 2rem);
  overflow-y: auto;
}
.newbot {
  justify-content: flex-start;
  width: 100%;
  border-style: dashed;
  color: var(--link);
  font-weight: 500;
}
.newbot:hover:not(:disabled),
.newbot.on {
  border-style: solid;
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--link);
}
.botlist > .hint {
  margin: 0;
}
.botlist ul {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  overflow: hidden;
}
.botlist li + li {
  border-top: 1px solid var(--line-soft);
}
/* 左栏是 overflow: auto、列表是 overflow: hidden：焦点环往外画会被裁掉，改成往里画。 */
.botrow:focus-visible,
.newbot:focus-visible {
  outline-offset: -2px;
}
/* 每行是一颗按钮：把全站 button 的横排、居中、不换行、描边都卸掉。 */
.botrow {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: stretch;
  justify-content: flex-start;
  gap: 0.15rem;
  width: 100%;
  padding: 0.6rem 0.85rem 0.6rem 1rem;
  border: 0;
  border-radius: 0;
  background: none;
  color: var(--fg);
  font-weight: 400;
  text-align: left;
  white-space: normal;
}
.botrow:hover:not(:disabled) {
  background: var(--hover);
}
.botrow.on,
.botrow.on:hover:not(:disabled) {
  background: var(--bg-sunken);
}
.botrow.on::before {
  content: '';
  position: absolute;
  top: 0.5rem;
  bottom: 0.5rem;
  left: 0;
  width: 2px;
  border-radius: 2px;
  background: var(--accent);
}
.line1 {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
}
.bname {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.line2 {
  color: var(--fg-dim);
  font-size: 0.78rem;
  overflow-wrap: anywhere;
}

/* 状态点：颜色之外，左栏另有一段 .sr-only 文字给读屏；停用画成空心。 */
.dot {
  flex: none;
  width: 0.5rem;
  height: 0.5rem;
  border-radius: 50%;
  background: var(--fg-dim);
}
.dot.tone-ok {
  background: var(--ok);
}
.dot.tone-warn {
  background: var(--warn);
}
.dot.tone-bad {
  background: var(--bad);
}
.dot.tone-muted {
  background: transparent;
  box-shadow: inset 0 0 0 1.5px var(--fg-dim);
}

/* ── 右栏 ── */
.detail {
  min-width: 0;
  padding: 1rem 1.2rem 1.2rem;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  /* 窄屏上滚进视野时别被吸顶的顶栏盖住。 */
  scroll-margin-top: calc(var(--top-offset) + 1rem);
}
.dhead {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 1rem;
  margin-bottom: 0.6rem;
}
.dtitle {
  min-width: 0;
}
.dtitle h2,
.addform > h2 {
  margin: 0;
  font-size: 1.06rem;
  overflow-wrap: anywhere;
}
.addform > h2 {
  margin-bottom: 0.9rem;
  font-size: 0.94rem;
}
.dactions {
  display: flex;
  gap: 0.4rem;
  margin-left: auto;
}
.statusline {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  margin: 0 0 1rem;
  padding-bottom: 0.85rem;
  border-bottom: 1px solid var(--line);
  color: var(--fg-mid);
  font-size: 0.9rem;
}
.stext {
  min-width: 0;
  overflow-wrap: anywhere;
}
.statusline button {
  margin-left: auto;
}

/* 字段表：左边名字、右边内容。 */
.kv {
  display: grid;
  grid-template-columns: 6.5rem minmax(0, 1fr);
  gap: 0.9rem 1rem;
  margin: 0;
}
.kv dt {
  padding-top: 0.3rem;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.kv dd {
  min-width: 0;
  margin: 0;
}
.secretrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
}
.secretrow input {
  flex: 1;
  min-width: 12rem;
}
.rolebox {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.rolechip {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  height: 28px;
  padding: 0 0.25rem 0 0.65rem;
  border: 1px solid var(--accent-line);
  border-radius: var(--r);
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.8125rem;
  font-weight: 500;
}
/* 已删除的角色：画删除线、换灰底；保存角色改动时会自动把它去掉（后端不收已不存在的角色） */
.rolechip.dead {
  border-color: var(--line-strong);
  background: var(--bg-sunken);
  color: var(--fg-dim);
}
.rolechip.dead .rname {
  text-decoration: line-through;
}
.rm {
  height: 22px;
  padding: 0 0.4rem;
  border: 0;
  background: none;
  color: inherit;
  font-size: 1rem;
  line-height: 1;
}
.rm:hover:not(:disabled) {
  background: var(--hover);
}
.addrole {
  height: 30px;
  padding-block: 0;
  font-size: 0.8125rem;
}
.visible {
  font-size: 0.8125rem;
}
.wild {
  margin: 0.6rem 0 0;
}
.saveerr {
  margin: 1rem 0 0;
}
.switch .hint {
  margin: 0.35rem 0 0;
}
.switches {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  margin-top: 1rem;
}
.switches .switch .hint {
  margin-top: 0.35rem;
}

/* ── 群、使用者 ── */
.chats,
.users {
  margin-top: 1.4rem;
  padding-top: 1rem;
  border-top: 1px solid var(--line);
}
.chats h3,
.users h3 {
  margin: 0;
  font-size: 0.94rem;
}
.chats h3 {
  margin-bottom: 0.6rem;
}
.sechead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin-bottom: 0.6rem;
}
.range {
  height: 32px;
  padding-block: 0;
  font-size: 0.8125rem;
}
.chatlist {
  margin: 0;
  padding: 0;
  list-style: none;
}
.chatrow {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem 0.75rem;
  padding: 0.45rem 0;
}
.chatrow + .chatrow {
  border-top: 1px solid var(--line-soft);
}
.clabel {
  flex: 1;
  min-width: 8rem;
  overflow-wrap: anywhere;
}
.cacts {
  display: flex;
  gap: 0.4rem;
}
.users table {
  width: 100%;
}
.users p {
  margin: 0;
}
/* 姓名没取到：名字格还是「…末 4 位」，旁边一行小字，悬停看原因 */
.noname {
  margin-left: 0.3rem;
  font-size: 0.75rem;
  cursor: help;
}

/* ── 添加表单 ── */
.addform .formfield {
  min-width: 0;
}
/* 平台单选：fieldset 的默认边框与内边距卸掉，样子与 label 字段对齐 */
.addform fieldset {
  margin: 0;
  padding: 0;
  border: 0;
}
.addform legend {
  margin-bottom: 0.35rem;
  padding: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.addform .platform .chips {
  height: 38px;
  align-items: center;
}
.addform .pick {
  margin-top: 1rem;
}
.fielderr {
  color: var(--bad);
  font-weight: 400;
}
.addform .wild {
  margin-top: 0.75rem;
}
.addform .notice-bad {
  margin: 1rem 0 0;
}
.btns {
  display: flex;
  gap: 0.5rem;
}

.empty {
  margin: 0;
  color: var(--fg-dim);
}

/* 接入步骤：折叠着，放在右栏最底下 */
.steps {
  margin-top: 1.4rem;
  padding-top: 0.9rem;
  border-top: 1px solid var(--line);
}
.steps summary {
  cursor: pointer;
  color: var(--fg-mid);
  font-size: 0.875rem;
  font-weight: 500;
}
.steps ol {
  margin: 0.7rem 0 0;
  padding-left: 1.3rem;
  color: var(--fg-mid);
  font-size: 0.875rem;
  line-height: 1.7;
}
.steps li + li {
  margin-top: 0.35rem;
}

/* 窄的时候：列表在上、详情在下，列表不再吸顶；字段表也改成上下排。 */
@container (max-width: 760px) {
  .mdsplit {
    grid-template-columns: minmax(0, 1fr);
  }
  .botlist {
    position: static;
    max-height: none;
    overflow: visible;
  }
  .kv {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.3rem;
  }
  .kv dt {
    padding-top: 0.5rem;
  }
}
</style>
