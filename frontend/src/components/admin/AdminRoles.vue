<script setup lang="ts">
import { Plus } from 'lucide-vue-next'
import { computed, nextTick, reactive, ref, watch } from 'vue'

import ScopeTree from '../ScopeTree.vue'
import UnderlineTabs from '../UnderlineTabs.vue'
import ZoneTile from '../ZoneTile.vue'
import { ApiError, api } from '../../api'
import {
  pickRole,
  previewCount,
  sameRules,
  savedRules,
  savedWriteRules,
  splitRules,
  visibleDirs,
  writableCount,
} from '../../lib/roleDraft'
import type { Rule } from '../../lib/scopes'
import { tabId } from '../../lib/tablist'
import { useToast } from '../../stores/toast'
import type { RoleGrant, RolesPayload, ScopeDir } from '../../types'

/**
 * 访问管理 · 角色与可见范围（主从两栏）。
 *
 * 左栏一行一个角色（名字、显示名、人数、篇数、全库放行 / 自建 / 未保存）+「新建角色」入口；
 * 右栏只放选中的那一个：卡头（统计、撤销 / 保存 / 删除）+ 目录树。从前每个角色一整棵展开的树
 * 从上到下排，翻很久才翻到下一个角色。
 *
 * 草稿按角色名存在这里（A-5）：换选中的角色、切到账号页签（父页面 v-show 挂着它）、保存别的角色、
 * 列表重拉，草稿都不丢；有草稿的角色在左栏挂「未保存」，不弹确认框——换角色本来就不丢东西。
 * 「有没有草稿」一律看 dirty()（草稿和已保存的不同），不看草稿键在不在：勾掉再勾回来，键还在，
 * 却等于原样（A-16）。
 *
 * 全库放行的角色也能在树上勾掉目录：勾掉后成为草稿，保存发 `*` + 扣掉。
 *
 * 可写范围：卡头下面一组下划线页签「可见范围 / 可写范围」。可写范围复用
 * ScopeTree，只列这个角色看得见的目录（按右栏现在显示的读规则算，含草稿）——可写 = 看得见 ∩ 写规则，从界面上
 * 就造不出无效规则。读、写两份草稿各记各的，「未保存」看任意一份，「保存」一次把改过的都存、「撤销」两份都丢。
 * admin 能写所有看得见的目录，不设写规则。页签换角色时不变：对比两个角色的可写范围时不必来回点。
 */
const props = defineProps<{
  roles: RolesPayload
  /** 全库目录树（管理员视角：要能勾到自己都没在看的目录）；还没拉到时是 null */
  dirs: ScopeDir[] | null
  /** 账号与角色一起重拉——建角色、改范围都会动到账号那边的人数与可见目录 */
  refresh: () => Promise<void>
  /** 选中的角色（v-model:selected）；null 或已经不存在的名字 → 第一个角色 */
  selected: string | null
  /**
   * 受保护目录（admin 那棵写树里 writable: false 的，由 AdminUsersView 取来）。
   * 可写范围树里锁住它们、现算「可写 N 个目录」时扣掉；没传就是没有。
   */
  blocked?: string[]
}>()
const emit = defineEmits<{ 'update:selected': [role: string | null] }>()

const toast = useToast()
/** 在途的请求，键是操作名（含角色名）：几个角色同时存着时互不覆盖。 */
const busy = reactive(new Set<string>())
/** 待保存的规则，键是角色名。 */
const drafts = reactive<Record<string, Rule[]>>({})
/** 待保存的写规则，键是角色名；与可见范围的草稿分开记、一起保存。 */
const writeDrafts = reactive<Record<string, Rule[]>>({})
/** 右栏看的是哪一套规则；换角色时不变。 */
const scope = ref<'read' | 'write'>('read')
const scopeTabs = [
  { value: 'read', label: '可见范围' },
  { value: 'write', label: '可写范围' },
]
/** admin 是唯一带特权语义的角色：能写所有看得见的目录，不设写规则。 */
const ADMIN_ROLE = 'admin'
/** 右栏正在显示「新建角色」表单。 */
const creating = ref(false)
const newRole = reactive({ role: '', label: '', allow: [] as string[] })
const detail = ref<HTMLElement | null>(null)

const current = computed(() => pickRole(props.roles.roles, props.selected))
const grant = computed(() => props.roles.roles.find((r) => r.role === current.value))
const protectedRoles = computed(() => new Set(props.roles.protected))

// 实际显示的与 selected 不一致（selected 是 null、认不出、刚被删）：把实际选中的那个回写给父页面，
// 地址栏才不会一直留着 role=nope（A-7）。一致以后不再发，不会来回打转。
watch(
  [current, () => props.selected],
  ([shown, wanted]) => {
    if (shown !== wanted) emit('update:selected', shown)
  },
  { immediate: true },
)
/** 新建角色时只列顶层目录：子目录、扣掉某一块，建完之后在它的树里细调。 */
const topDirs = computed(() => (props.dirs ?? []).filter((d) => !d.dir.includes('/') && d.dir !== '.'))

function grantOf(role: string): RoleGrant | undefined {
  return props.roles.roles.find((r) => r.role === role)
}

function rulesFor(role: string): Rule[] {
  return drafts[role] ?? savedRules(grantOf(role))
}

function dirty(role: string): boolean {
  const draft = drafts[role]
  return !!draft && !sameRules(draft, savedRules(grantOf(role)))
}

function writeRulesFor(role: string): Rule[] {
  return writeDrafts[role] ?? savedWriteRules(grantOf(role))
}

function writeDirty(role: string): boolean {
  const draft = writeDrafts[role]
  return !!draft && !sameRules(draft, savedWriteRules(grantOf(role)))
}

/** 「未保存」「撤销」「保存」看两套规则里任意一套。 */
function anyDirty(role: string): boolean {
  return dirty(role) || writeDirty(role)
}

/**
 * 左栏第三行：可写 N 个目录。
 * - 两套规则都没草稿、后端给了 write_dir_count（已扣掉受保护目录）→ 用后端的数；
 * - 否则 admin 写「可写：全部看得见的」；其余按右栏现在显示的规则（含草稿）现算、同样扣掉拦着的目录；
 * - 目录树还没拉到、又没有后端的数时不写。
 */
function writeLine(role: string): string {
  const saved = grantOf(role)?.write_dir_count
  if (!dirty(role) && !writeDirty(role) && typeof saved === 'number') return `可写 ${saved} 个目录`
  if (role === ADMIN_ROLE) return '可写：全部看得见的'
  if (!props.dirs) return ''
  return `可写 ${writableCount(props.dirs, rulesFor(role), writeRulesFor(role), props.blocked ?? [])} 个目录`
}

/** 可写范围那棵树的目录：只列这个角色看得见的。 */
const writeDirs = computed(() =>
  grant.value && props.dirs ? visibleDirs(props.dirs, rulesFor(grant.value.role)) : [],
)

function pickScope(value: string) {
  scope.value = value === 'write' ? 'write' : 'read'
}

/**
 * 保存前先算一遍「这个角色最终看得到多少篇」，改错了当场看得出来。传 dirty() 而不是 `role in drafts`：
 * 全库放行的角色勾掉再勾回来，草稿键还在却等于原样，这时要用后端的数（它含树里还没有的新目录）。
 */
function countFor(role: string): number {
  // 目录树还没拉到（dirs 为 null）：先报后端算好的数。从前拿一棵空树现算，左栏先闪一排「0 篇」、
  // 树到了才跳成真数。
  if (!props.dirs) return grantOf(role)?.doc_count ?? 0
  return previewCount(grantOf(role), rulesFor(role), props.dirs, dirty(role))
}

async function run(tag: string, fn: () => Promise<void>) {
  busy.add(tag)
  try {
    await fn()
  } catch (err) {
    toast.push(err instanceof ApiError ? err.message : '操作失败', 'bad')
  } finally {
    busy.delete(tag)
  }
}

const list = ref<HTMLElement | null>(null)

/**
 * 两栏改成上下以后（列表在上、详情在下）：点完把详情滚进视野，不然看起来像没反应（A-6）。
 * 判断看两块实际的位置，不看视口宽——断点是按组件自己的宽度切的（@container）。
 */
async function revealDetail() {
  await nextTick()
  const top = list.value?.getBoundingClientRect()
  const bottom = detail.value?.getBoundingClientRect()
  if (!top || !bottom || top.height === 0 || top.bottom > bottom.top) return
  detail.value?.scrollIntoView?.({ block: 'start' })
}

function pick(role: string) {
  creating.value = false
  emit('update:selected', role)
  void revealDetail()
}

/** 右栏换成新建表单：焦点进第一个输入框（从前焦点留在左栏那颗键上）。 */
async function startCreate() {
  creating.value = true
  void revealDetail()
  await nextTick()
  detail.value?.querySelector<HTMLInputElement>('.newform input')?.focus()
}

/** 「取消」：表单连同「取消」键一起没了，焦点还给「新建角色」，不掉到 <body>。 */
function cancelCreate() {
  creating.value = false
  void nextTick(() => list.value?.querySelector<HTMLButtonElement>('.newrole')?.focus())
}

/**
 * 焦点落到左栏的某一行：建完、删完，原来那颗键（表单里的「建角色」、卡头的「删除」）没了，
 * 焦点从前掉到 <body>，下一次 Tab 要从侧栏重新走起。名字认不出（列表还没重拉到）就落到第一行。
 * preventScroll：列表在上、详情在下的堆叠布局里，focus() 会把页面滚回列表，刚建好、要接着细调的那棵树
 * 被甩到下面去；页面留在详情上（revealDetail 只在堆叠时才滚），下一次 Tab 再把焦点所在的行滚进来。
 */
async function focusRow(role: string | null) {
  await nextTick()
  const rows = [...(list.value?.querySelectorAll<HTMLButtonElement>('.rolerow') ?? [])]
  ;(rows.find((b) => b.dataset.role === role) ?? rows[0])?.focus({ preventScroll: true })
  void revealDetail()
}

function setDraft(next: Rule[]) {
  if (grant.value) drafts[grant.value.role] = next
}

function setWriteDraft(next: Rule[]) {
  if (grant.value) writeDrafts[grant.value.role] = next
}

function resetCurrent() {
  if (!grant.value) return
  delete drafts[grant.value.role]
  delete writeDrafts[grant.value.role]
}

/** 存上了的那几份：重拉，等已保存的规则就位再丢草稿，中间不回落到旧规则（勾掉的框不闪回）。 */
async function settle(role: string, sentRead: Rule[] | null, sentWrite: Rule[] | null) {
  try {
    await props.refresh()
  } finally {
    if (sentRead && drafts[role] === sentRead) delete drafts[role]
    if (sentWrite && writeDrafts[role] === sentWrite) delete writeDrafts[role]
  }
}

function saveCurrent() {
  const role = grant.value?.role
  if (!role) return
  return run(`scopes:${role}`, async () => {
    // 发出去的那几份：请求在途时管理员还可能接着勾，回来只丢发出去的，后来的改动留着。
    const sentRead = dirty(role) ? rulesFor(role) : null
    const sentWrite = writeDirty(role) ? writeRulesFor(role) : null
    let readSaved = false
    try {
      if (sentRead) {
        const { allow, deny } = splitRules(sentRead)
        const out = await api.setRoleScopes(role, allow, deny)
        readSaved = true
        toast.push(`${role} 现在能看到 ${out.doc_count} 篇，已对在线用户即时生效`)
      }
      if (sentWrite) {
        await api.setRoleWriteScopes(
          role,
          sentWrite.map((r) => ({ prefix: r.prefix, allow: r.allow })),
        )
        toast.push(
          props.dirs
            ? `${role} 现在能写 ${writableCount(props.dirs, rulesFor(role), sentWrite, props.blocked ?? [])} 个目录`
            : `已保存 ${role} 的可写范围`,
        )
      }
    } catch (err) {
      // 可见范围那份已经存上、可写范围那份被拒（比如 403）：存上的照样重拉、丢掉它的草稿，
      // 不然「未保存」一直挂着；被拒的那份草稿留着，错误交给 run 报出来。
      if (readSaved) await settle(role, sentRead, null)
      throw err
    }
    await settle(role, sentRead, sentWrite)
  })
}

function removeCurrent() {
  const role = grant.value?.role
  if (!role) return
  return run(`rmrole:${role}`, async () => {
    await api.deleteRole(role)
    delete drafts[role]
    toast.push(`已删除角色 ${role}`)
    // 删掉的是选中的那个：落回第一个角色（A-7）。
    emit('update:selected', null)
    await props.refresh()
    await focusRow(null)
  })
}

function createRole() {
  return run('newrole', async () => {
    const out = await api.createRole({
      role: newRole.role.trim(),
      label: newRole.label.trim(),
      allow: newRole.allow,
    })
    toast.push(`已建角色 ${out.role}，能看到 ${out.doc_count} 篇`)
    newRole.role = ''
    newRole.label = ''
    newRole.allow = []
    creating.value = false
    await props.refresh()
    // 建完直接选中它，好接着在树里细调。
    emit('update:selected', out.role)
    await focusRow(out.role)
  })
}
</script>

<template>
  <div class="roles">
    <p class="lede">
      这棵树就是<strong>运行期的硬墙</strong>：勾一个父目录 = 放行整棵，取消它下面的子目录
      = 在那一层记一条<strong>扣掉</strong>，判定按匹配到的<strong>最长前缀</strong>。
      改完连搜索、关系图、MCP 一起收窄，<strong>不必重新登录</strong>。
    </p>

    <div class="mdsplit">
      <!-- 左栏：角色列表 -->
      <!-- 一组按钮，不是导航（从前是装着按钮的 <nav>）。 -->
      <div ref="list" class="rolelist" role="group" aria-label="角色">
        <!-- 不是开关（再点一次不会收起），所以不带 aria-pressed；表单打开时列表里没有 aria-current 的行。 -->
        <button type="button" class="newrole" :class="{ on: creating }" @click="startCreate">
          <Plus :size="16" aria-hidden="true" />新建角色
        </button>
        <ul>
          <li v-for="r in roles.roles" :key="r.role">
            <button
              type="button"
              class="rolerow"
              :data-role="r.role"
              :class="{ on: !creating && r.role === current }"
              :aria-current="!creating && r.role === current ? 'true' : undefined"
              @click="pick(r.role)"
            >
              <span class="line1">
                <span class="rname">{{ r.role }}</span>
                <span v-if="r.unrestricted" class="badge badge-info">全库放行</span>
                <span v-if="!r.builtin" class="badge badge-info">自建</span>
                <span v-if="anyDirty(r.role)" class="badge badge-warn">未保存</span>
              </span>
              <span class="line2 num"><template v-if="r.label">{{ r.label }} · </template>{{ r.users }} 人 · {{ countFor(r.role) }} 篇</span>
              <span v-if="writeLine(r.role)" class="line3 num">{{ writeLine(r.role) }}</span>
            </button>
          </li>
        </ul>
      </div>

      <!-- 右栏：只放选中的那一个角色，或新建表单。表单打开时角色那一块只是藏起来（v-show），
           目录树不卸载，「取消」回来展开状态还在（A-4）。 -->
      <section ref="detail" class="detail">
        <form v-if="creating" class="newform" @submit.prevent="createRole">
          <h2>新建角色</h2>
          <div class="formgrid cols-2">
            <label class="formfield">
              角色名
              <input
                v-model="newRole.role"
                type="text"
                placeholder="小写字母开头，如 analyst"
                pattern="[a-z][a-z0-9_\-]{0,31}"
                autocomplete="off"
                required
              />
            </label>
            <label class="formfield">
              显示名
              <input v-model="newRole.label" type="text" placeholder="可空，如 数据分析" autocomplete="off" />
            </label>
          </div>
          <fieldset class="pick">
            <legend>先放行哪些顶层目录</legend>
            <div class="chips">
              <label
                v-for="d in topDirs"
                :key="d.dir"
                class="checkchip"
                :class="{ on: newRole.allow.includes(d.dir) }"
              >
                <input v-model="newRole.allow" type="checkbox" :value="d.dir" />
                <ZoneTile :zone="d.dir" :size="16" />{{ d.dir }}
                <span v-if="d.tier" class="tiertag" :data-tier="d.tier">{{ d.tier }}</span>
              </label>
            </div>
            <p class="hint">建完之后在它的目录树里细调（子目录、扣掉某一块）。</p>
          </fieldset>
          <div class="formfoot">
            <p class="hint">
              新角色只拿到可见范围，<strong>拿不到管理权</strong>——
              <code>admin</code> 是唯一带特权语义的角色。
            </p>
            <div class="btns">
              <button type="button" class="ghost" @click="cancelCreate">取消</button>
              <button type="submit" class="primary" :disabled="busy.has('newrole')">建角色</button>
            </div>
          </div>
        </form>

        <div v-if="grant" v-show="!creating" class="roleedit">
          <header class="dhead">
            <div class="dtitle">
              <h2>{{ grant.role }}</h2>
              <span v-if="grant.label" class="dim">{{ grant.label }}</span>
              <span v-if="!grant.builtin" class="badge badge-info">自建</span>
              <span v-if="grant.unrestricted" class="badge badge-info">全库放行</span>
              <span v-if="anyDirty(grant.role)" class="badge badge-warn">未保存</span>
            </div>
            <p class="meta num">{{ grant.users }} 人 · {{ countFor(grant.role) }} 篇<template v-if="dirty(grant.role)"> ← {{ grant.doc_count }}</template></p>
            <div class="dactions">
              <button
                type="button"
                class="ghost small"
                :disabled="!anyDirty(grant.role)"
                @click="resetCurrent"
              >
                撤销
              </button>
              <button
                type="button"
                class="primary small"
                :disabled="!anyDirty(grant.role) || busy.has(`scopes:${grant.role}`)"
                @click="saveCurrent"
              >
                保存
              </button>
              <button
                v-if="!protectedRoles.has(grant.role)"
                type="button"
                class="danger small"
                :disabled="grant.users > 0 || busy.has(`rmrole:${grant.role}`)"
                :title="grant.users > 0 ? '还有人挂着这个角色，先从账号上摘掉' : '删除这个角色'"
                @click="removeCurrent"
              >
                删除
              </button>
            </div>
          </header>

          <UnderlineTabs
            :options="scopeTabs"
            :model-value="scope"
            label="范围"
            panel="role-scope"
            @update:model-value="pickScope"
          />
          <div id="role-scope" role="tabpanel" :aria-labelledby="tabId('role-scope', scope)">
            <div v-if="!dirs" class="treeloading" aria-busy="true">
              <div v-for="i in 4" :key="i" class="skeleton" :style="{ width: `${80 - i * 10}%` }" />
            </div>
            <!-- 同一棵树、只换规则：换角色时展开状态留着（A-4）。切到可写范围时只是藏起来，切回来展开状态还在。 -->
            <ScopeTree
              v-else
              v-show="scope === 'read'"
              :dirs="dirs"
              :rules="rulesFor(grant.role)"
              :unrestricted="grant.unrestricted && !dirty(grant.role)"
              @update:rules="setDraft"
            />
            <template v-if="dirs && scope === 'write'">
              <p class="hint whint">可写 = 看得见且勾选；能写的人也能审这个目录的贡献与删除 / 移动提案。</p>
              <p v-if="grant.role === ADMIN_ROLE" class="notice">admin 能写所有看得见的目录，不用单独设。</p>
              <p v-else-if="!writeDirs.length" class="notice">这个角色什么都看不见，先在「可见范围」里放行目录。</p>
              <div v-else class="writetree">
                <ScopeTree
                  :dirs="writeDirs"
                  :rules="writeRulesFor(grant.role)"
                  kind="write"
                  :locked="blocked ?? []"
                  @update:rules="setWriteDraft"
                />
              </div>
            </template>
          </div>
        </div>
      </section>
    </div>

    <p class="hint foot">
      万一把 admin 的规则删光了，命令行能改回来：<code>uv run canon role reset</code>；
      排查"他为什么看不见某篇"用 <code>/api/admin/scopes/explain</code>。
    </p>
  </div>
</template>

<style scoped>
/* 两栏改上下按组件自己的宽度切：内容区比视口窄一截，看视口宽不准。 */
.roles {
  container-type: inline-size;
}

/* 主从两栏（A-3）：左 17rem 列表，右边只放选中的那一个角色。 */
.md {
  display: grid;
  grid-template-columns: 17rem minmax(0, 1fr);
  align-items: start;
  gap: 1.25rem;
}

/* ── 左栏：宽屏上吸顶、自己滚动，右栏的树再长也不用回头找列表 ── */
.rolelist {
  position: sticky;
  top: calc(var(--top-offset) + 1rem);
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  max-height: calc(var(--page-h) - 2rem);
  overflow-y: auto;
}
.newrole {
  justify-content: flex-start;
  width: 100%;
  border-style: dashed;
  color: var(--link);
  font-weight: 500;
}
.newrole:hover:not(:disabled),
.newrole.on {
  border-style: solid;
  border-color: var(--accent-line);
  background: var(--accent-soft);
  color: var(--link);
}
.rolelist ul {
  list-style: none;
  margin: 0;
  padding: 0;
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  overflow: hidden;
}
.rolelist li + li {
  border-top: 1px solid var(--line-soft);
}
/* 左栏是 overflow: auto、列表是 overflow: hidden：全站焦点环往外画 2px 会被裁掉左右两边，
   这里改成往里画，键盘用户看得全。 */
.rolerow:focus-visible,
.newrole:focus-visible {
  outline-offset: -2px;
}
/* 每行是一颗按钮：把全站 button 的横排、居中、不换行、描边都卸掉。 */
.rolerow {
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
.rolerow:hover:not(:disabled) {
  background: var(--hover);
}
/* 选中行：--bg-sunken 底 + 左侧 2px 蓝条（A-3；不用浅蓝底，免得多出新的对比度组合）。 */
.rolerow.on,
.rolerow.on:hover:not(:disabled) {
  background: var(--bg-sunken);
}
.rolerow.on::before {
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
.rname {
  font-weight: 500;
  overflow-wrap: anywhere;
}
.line2,
.line3 {
  color: var(--fg-dim);
  font-size: 0.78rem;
  overflow-wrap: anywhere;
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
  margin-bottom: 0.75rem;
  padding-bottom: 0.85rem;
  border-bottom: 1px solid var(--line);
}
.dtitle {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.5rem;
  min-width: 0;
}
.dtitle h2 {
  margin: 0;
  font-size: 1.06rem;
  overflow-wrap: anywhere;
}
.meta {
  margin: 0;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.dactions {
  display: flex;
  gap: 0.4rem;
  margin-left: auto;
}
.treeloading {
  padding: 0.5rem 0;
}
/* 可写范围：页签在卡头下面；提示与说明各占一行。 */
.roleedit :deep(.utabs) {
  margin-bottom: 0.75rem;
}
.whint {
  margin: 0 0 0.6rem;
}
#role-scope .notice {
  margin: 0;
}

.newform > h2 {
  margin: 0 0 0.9rem;
  font-size: 0.94rem;
}
.pick {
  margin: 1rem 0 0;
  padding: 0;
  border: 0;
}
.pick legend {
  margin-bottom: 0.5rem;
  padding: 0;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
  letter-spacing: 0;
}
.pick .hint {
  margin: 0.5rem 0 0;
}
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.btns {
  display: flex;
  gap: 0.5rem;
}

.foot {
  max-width: 60rem;
  margin-top: 1.4rem;
}

/* 超宽屏（≥2200px）字号再大一档、版心放到 1380px（A-19）：左栏跟着放宽，角色名和徽章少折行。 */
@media (min-width: 2200px) {
  .md {
    grid-template-columns: 18rem minmax(0, 1fr);
  }
}

/* 窄的时候（A-6）：列表在上、详情在下，列表不再吸顶。760px 是组件自己的宽度——
   扣掉 17rem 左栏与间距后，右栏再窄就放不下一行树（名称 + 角标 + 篇数 + 徽章）。 */
@container (max-width: 760px) {
  .md {
    grid-template-columns: minmax(0, 1fr);
  }
  .rolelist {
    position: static;
    max-height: none;
    overflow: visible;
  }
}
</style>
