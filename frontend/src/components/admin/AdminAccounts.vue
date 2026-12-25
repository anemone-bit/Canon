<script setup lang="ts">
import { Copy, KeyRound } from 'lucide-vue-next'
import { reactive, ref } from 'vue'

import AskDialog from '../AskDialog.vue'
import { ApiError, api } from '../../api'
import { copyText } from '../../lib/clipboard'
import { zoneColor } from '../../lib/zoneColor'
import { useToast } from '../../stores/toast'
import type { AdminPayload, AdminUser } from '../../types'

/**
 * 访问管理 · 账号（设计稿的 Users 画板）：「新建账号」卡（三个输入框三等分、
 * 带边框的角色复选 chip）+ 账号表（头像圆 + 用户名、状态徽章、角色 chip、可见范围、token 用量、
 * 「管理」次按钮）。展开的抽屉里四块（角色 / 密码与状态 / Lark 登录 / MCP token）。
 *
 * Lark 登录：绑定了的行上有「Lark」小标记（Lark 自助开通的写「Lark 自助开通」，
 * 好找出开通后遗留的重复账号去停用）；抽屉里「Lark 登录」一节看绑定、
 * 可解绑（没有密码的账号解了就登录不了，先确认）；「密码与状态」里标出没有密码的账号，已绑定的重置密码时可以
 * 顺手把 Lark 也解掉（怀疑账号被盗）。
 *
 * 从 AdminUsersView 拆出来（A-8）。签出来的一次性明文是它自己的状态：父页面用 v-show 挂着它、
 * 重拉时也不回骨架屏，所以切页签、建号后重拉列表，明文都还在。
 *
 * 输入框一律写 type="text"：初始密码、重置密码也是 text——它们是管理员当面看着的明文，
 * 不是登录框；再加 autocomplete="off"，免得浏览器把管理员自己的账号密码填进来。
 */
const props = defineProps<{
  data: AdminPayload
  /** 账号与角色一起重拉：建号、改角色都会动到角色页的人数 */
  refresh: () => Promise<void>
}>()

const toast = useToast()
const busy = ref('')
/** 明文只在签发那一刻出现一次，刷新就没了——只放在内存里。kicked：重置密码踢掉的目标会话数。 */
const secret = ref<{ who: string; value: string; kind: string; kicked?: number } | null>(null)
const expanded = ref<string | null>(null)
const draft = reactive({ username: '', display_name: '', password: '', roles: [] as string[] })
const ask = ref<InstanceType<typeof AskDialog> | null>(null)
const pending = reactive<
  Record<string, { password: string; tokenName: string; tokenWrite: boolean; alsoUnbind: boolean }>
>({})

function slot(username: string) {
  if (!pending[username]) pending[username] = { password: '', tokenName: '', tokenWrite: false, alsoUnbind: false }
  return pending[username]
}

/** 绑定方式的中文（后端 how 的四个值）；不认识的不写。 */
const LARK_HOW: Record<string, string> = {
  login: '登录页绑定',
  session: '已登录时绑定',
  provision: '自助开通',
  move: '改用老账号',
}

/** 带 +08:00 的 ISO 串 → 「2026-12-11 10:05」。 */
function boundAt(iso: string | null): string {
  return iso ? iso.slice(0, 16).replace('T', ' ') : ''
}

async function run(tag: string, fn: () => Promise<void>) {
  busy.value = tag
  try {
    await fn()
  } catch (err) {
    toast.push(err instanceof ApiError ? err.message : '操作失败', 'bad')
  } finally {
    busy.value = ''
  }
}

function createUser() {
  const password = draft.password || props.data.suggested_password
  return run('create', async () => {
    const out = await api.createUser({ ...draft, password })
    secret.value = { who: out.username, value: out.secret, kind: out.secret_kind }
    draft.username = ''
    draft.display_name = ''
    draft.password = ''
    draft.roles = []
    await props.refresh()
  })
}

function toggleRole(username: string, role: string, on: boolean, current: string[]) {
  const next = on ? [...new Set([...current, role])] : current.filter((r) => r !== role)
  return run(`roles:${username}`, async () => {
    await api.setRoles(username, next)
    await props.refresh()
  })
}

function toggleStatus(username: string, status: string) {
  const next = status === 'active' ? 'disabled' : 'active'
  return run(`status:${username}`, async () => {
    await api.setStatus(username, next)
    toast.push(next === 'disabled' ? `${username} 已停用，会话与 token 全部作废` : `${username} 已启用`)
    await props.refresh()
  })
}

function resetPassword(username: string) {
  const value = slot(username).password || props.data.suggested_password
  return run(`pw:${username}`, async () => {
    const out = await api.setPassword(username, value, slot(username).alsoUnbind)
    secret.value = {
      who: out.username,
      value: out.secret,
      kind: out.secret_kind,
      kicked: out.sessions_revoked,
    }
    slot(username).password = ''
    slot(username).alsoUnbind = false
    if (out.lark_unbound) toast.push('已同时解绑 Lark')
    await props.refresh()
  })
}

/** 解绑 Lark（不踢会话）。没有密码的账号解了就进不来了：先问一句，原话说清后果。 */
async function unbindLark(u: AdminUser) {
  if (!u.has_password) {
    const ok = await ask.value?.ask({
      title: `解绑 ${u.username} 的 Lark？`,
      message: '解绑后这个人登录不了，除非你给他重置一个密码',
      confirmLabel: '解绑',
      danger: true,
    })
    if (ok !== true) return
  }
  return run(`unlark:${u.username}`, async () => {
    await api.adminUnbindLark(u.username)
    slot(u.username).alsoUnbind = false // 解绑已经做了：以后重新绑定，「同时解绑 Lark」不该带着勾出现
    toast.push(`${u.username} 的 Lark 已解绑`)
    await props.refresh()
  })
}

/** 代签也带写开关：默认只读、签完复位；对方有没有写权限由后端判。 */
function issueToken(username: string) {
  return run(`token:${username}`, async () => {
    const out = await api.issueToken(username, slot(username).tokenName, slot(username).tokenWrite)
    secret.value = { who: out.username, value: out.secret, kind: out.secret_kind }
    slot(username).tokenName = ''
    slot(username).tokenWrite = false
    await props.refresh()
  })
}

function revoke(hash: string) {
  return run(`revoke:${hash}`, async () => {
    await api.revokeToken(hash)
    await props.refresh()
  })
}

async function copySecret() {
  if (!secret.value) return
  if (await copyText(secret.value.value)) toast.push('已复制到剪贴板')
  else toast.push('浏览器不让复制，手动选中吧', 'warn')
}

/** 头像：用户名首字母。 */
function initial(username: string): string {
  return username.slice(0, 1).toUpperCase()
}
</script>

<template>
  <div class="accounts">
    <!-- 播报区一直在，明文插进来时读屏才会念（容器和内容同时插入，有的读屏软件不播报；A-12）。 -->
    <div class="secretslot" role="status">
      <div v-if="secret" class="secret notice notice-warn has-icon">
        <KeyRound :size="18" aria-hidden="true" />
        <div class="secret-text">
          <strong>{{ secret.who }} 的新{{ secret.kind === 'token' ? ' MCP token' : '密码' }}</strong>
          <span>
            只显示这一次，刷新就没了——请立刻转交本人。<template v-if="secret.kicked"
              >TA 的 {{ secret.kicked }} 个会话已下线，需要重新登录。</template
            >
          </span>
          <code>{{ secret.value }}</code>
        </div>
        <div class="secret-actions">
          <button type="button" class="small" @click="copySecret">
            <Copy :size="14" aria-hidden="true" />复制
          </button>
          <!-- 普通小号次按钮（白底）：幽灵按钮会让正文色直接落在 --warn-bg 上，那一对不在 tokens.spec 里。 -->
          <button type="button" class="small" @click="secret = null">知道了</button>
        </div>
      </div>
    </div>

    <p class="lede">管理员建号。无自助注册、无邮箱验证、无找回密码——密码只能在这里重置。</p>

    <form class="formcard" @submit.prevent="createUser">
      <h2>新建账号</h2>
      <div class="formgrid">
        <label class="formfield">
          用户名
          <input v-model="draft.username" type="text" placeholder="拼音或英文" autocomplete="off" required />
        </label>
        <label class="formfield">
          显示名
          <input v-model="draft.display_name" type="text" placeholder="可空" autocomplete="off" />
        </label>
        <label class="formfield">
          初始密码
          <input
            v-model="draft.password"
            type="text"
            class="mono"
            :placeholder="data.suggested_password"
            autocomplete="off"
          />
        </label>
      </div>
      <fieldset class="pick">
        <legend>角色</legend>
        <div class="chips">
          <label
            v-for="r in data.roles"
            :key="r"
            class="checkchip"
            :class="{ on: draft.roles.includes(r) }"
          >
            <input v-model="draft.roles" type="checkbox" :value="r" />{{ r }}
          </label>
        </div>
      </fieldset>
      <div class="formfoot">
        <p class="hint">留空密码就用上面那串随机值。角色决定能看见哪些目录，可在「角色与可见范围」里调。</p>
        <button type="submit" class="primary" :disabled="busy === 'create'">建号</button>
      </div>
    </form>

    <div class="tablewrap">
      <table class="table users">
        <thead>
          <tr>
            <th>用户</th>
            <th>状态</th>
            <th>角色</th>
            <th>可见范围</th>
            <th>MCP token</th>
            <th />
          </tr>
        </thead>
        <tbody>
          <template v-for="u in data.users" :key="u.username">
            <tr :class="{ off: u.status !== 'active' }">
              <td>
                <span class="who">
                  <span class="avatar" aria-hidden="true">{{ initial(u.username) }}</span>
                  <span class="whotext">
                    <span class="nameline">
                      <strong>{{ u.username }}</strong>
                      <span v-if="u.lark.bound" class="badge badge-info larkmark">{{
                        u.created_by === 'lark' ? 'Lark 自助开通' : 'Lark'
                      }}</span>
                    </span>
                    <span v-if="u.display_name && u.display_name !== u.username" class="sub">
                      {{ u.display_name }}
                    </span>
                  </span>
                </span>
              </td>
              <td>
                <span class="badge" :class="u.status === 'active' ? 'badge-ok' : 'badge-unknown'">
                  {{ u.status === 'active' ? '在用' : '已停用' }}
                </span>
              </td>
              <td>
                <span class="rolechips">
                  <span v-for="r in u.roles" :key="r" class="tagchip">{{ r }}</span>
                  <span v-if="!u.roles.length" class="dim">无角色</span>
                </span>
              </td>
              <td>
                <span class="scope">
                  <span class="zonedots" aria-hidden="true">
                    <i v-for="z in u.scopes" :key="z" :style="{ background: zoneColor(z) }" :title="z" />
                  </span>
                  <span class="count">{{ u.scopes.length }} 条可见范围</span>
                </span>
              </td>
              <td class="num">{{ u.tokens.length }} / {{ data.token_max }}</td>
              <td class="right">
                <button
                  type="button"
                  class="small"
                  :aria-expanded="expanded === u.username"
                  @click="expanded = expanded === u.username ? null : u.username"
                >
                  {{ expanded === u.username ? '收起' : '管理' }}
                </button>
              </td>
            </tr>

            <tr v-if="expanded === u.username" class="drawer">
              <td colspan="6">
                <div class="panelgrid">
                  <section>
                    <h3>角色</h3>
                    <div class="chips">
                      <label
                        v-for="r in data.roles"
                        :key="r"
                        class="checkchip"
                        :class="{ on: u.roles.includes(r) }"
                      >
                        <input
                          type="checkbox"
                          :checked="u.roles.includes(r)"
                          :disabled="busy === `roles:${u.username}`"
                          @change="
                            toggleRole(
                              u.username,
                              r,
                              ($event.target as HTMLInputElement).checked,
                              u.roles,
                            )
                          "
                        />{{ r }}
                      </label>
                    </div>
                    <p class="hint">可见目录：{{ u.scopes.join(' · ') || '无' }}</p>
                  </section>

                  <section>
                    <h3>密码与状态</h3>
                    <p v-if="!u.has_password" class="nopwrow">
                      <span class="badge badge-warn nopw">无密码（Lark 开通）</span>
                    </p>
                    <div class="row">
                      <input
                        v-model="slot(u.username).password"
                        type="text"
                        class="mono"
                        :placeholder="data.suggested_password"
                        autocomplete="off"
                      />
                      <button
                        type="button"
                        :disabled="busy === `pw:${u.username}`"
                        @click="resetPassword(u.username)"
                      >
                        重置密码
                      </button>
                      <label
                        v-if="u.lark.bound"
                        class="checkchip unbindchip"
                        :class="{ on: slot(u.username).alsoUnbind }"
                      >
                        <input v-model="slot(u.username).alsoUnbind" type="checkbox" />同时解绑 Lark（怀疑账号被盗时勾上）
                      </label>
                      <button
                        type="button"
                        :class="u.status === 'active' ? 'danger' : ''"
                        :disabled="busy === `status:${u.username}`"
                        @click="toggleStatus(u.username, u.status)"
                      >
                        {{ u.status === 'active' ? '停用' : '启用' }}
                      </button>
                    </div>
                    <p class="hint">两者都会把该用户立刻踢下线。</p>
                    <p v-if="u.created_by" class="hint createdby">
                      创建人：{{ u.created_by === 'lark' ? 'Lark 自助开通' : u.created_by }}
                    </p>
                  </section>

                  <section>
                    <h3>Lark 登录</h3>
                    <template v-if="u.lark.bound">
                      <div class="row">
                        <strong>{{ u.lark.name || '（没有显示名）' }}</strong>
                        <button
                          type="button"
                          class="small danger"
                          :disabled="busy === `unlark:${u.username}`"
                          @click="unbindLark(u)"
                        >
                          解绑
                        </button>
                      </div>
                      <p class="hint">
                        <template v-if="u.lark.bound_at">绑定于 {{ boundAt(u.lark.bound_at) }}</template>
                        <template v-if="u.lark.how && LARK_HOW[u.lark.how]">
                          <template v-if="u.lark.bound_at"> · </template>方式：<span class="larkhow">{{
                            LARK_HOW[u.lark.how]
                          }}</span>
                        </template>
                      </p>
                    </template>
                    <p v-else class="hint">未绑定</p>
                  </section>

                  <section class="wide">
                    <h3>MCP token</h3>
                    <div class="row">
                      <input
                        v-model="slot(u.username).tokenName"
                        type="text"
                        placeholder="备注，如 claude-code"
                        autocomplete="off"
                      />
                      <label class="checkchip writechip" :class="{ on: slot(u.username).tokenWrite }">
                        <input v-model="slot(u.username).tokenWrite" type="checkbox" />允许写入
                      </label>
                      <button
                        type="button"
                        :disabled="busy === `token:${u.username}` || u.tokens.length >= data.token_max"
                        @click="issueToken(u.username)"
                      >
                        签发
                      </button>
                    </div>
                    <p class="hint">
                      每人最多 {{ data.token_max }} 枚（{{ u.tokens.length }} 枚在用）。
                      用户自己也能在「token」页签发与吊销。
                    </p>
                    <ul v-if="u.tokens.length" class="tokens">
                      <li v-for="t in u.tokens" :key="t.hash">
                        <code>{{ t.short }}…</code>
                        <span class="badge" :class="t.can_write ? 'badge-warn' : 'badge-unknown'">{{ t.can_write ? '可写' : '只读' }}</span>
                        <span class="dim">{{ t.name || '未命名' }}</span>
                        <span class="dim num">{{ t.created_at?.slice(0, 10) }}</span>
                        <button
                          type="button"
                          class="small danger"
                          :disabled="busy === `revoke:${t.hash}`"
                          @click="revoke(t.hash)"
                        >
                          吊销
                        </button>
                      </li>
                    </ul>
                    <p v-else class="hint">还没有有效的 token。吊销掉的不再列出。</p>
                  </section>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>

    <AskDialog ref="ask" />
  </div>
</template>

<style scoped>
/* ── 一次性明文：黄色 callout，文字都是 --warn 色（落在 --warn-bg 上；A-12）。 ── */
.secret {
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.8rem;
  margin: 0 0 1.4rem;
  padding: 0.85rem 1.1rem;
}
.secret-text {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 0.2rem;
  min-width: 0;
}
/* 明文放在白底小块里，一眼看得出从哪到哪（原来还有一条不起作用的 border-color，去掉）。 */
.secret code {
  align-self: flex-start;
  max-width: 100%;
  padding: 0.3rem 0.55rem;
  border-radius: var(--r-sm);
  background: var(--surface);
  color: var(--fg);
  font-size: 1.05rem;
  word-break: break-all;
  user-select: all;
}
.secret-actions {
  display: flex;
  gap: 0.4rem;
}

/* ── 新建账号 ── */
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
.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}

/* ── 账号表：行高 ≥ 52 只落在这张表上 ── */
.users td {
  height: 52px;
  vertical-align: middle;
}
.who {
  display: flex;
  align-items: center;
  gap: 0.65rem;
}
.avatar {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--link);
  font-size: 0.8125rem;
  font-weight: 600;
}
.whotext {
  display: flex;
  flex-direction: column;
  min-width: 0;
}
.nameline {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
}
.sub {
  color: var(--fg-dim);
  font-size: 0.78rem;
}
.users tr.off .avatar {
  background: var(--bg-sunken);
  color: var(--fg-dim);
}
.users tr.off strong {
  color: var(--fg-dim);
}
.rolechips {
  display: inline-flex;
  flex-wrap: wrap;
  gap: 0.25rem;
}
.rolechips .tagchip {
  height: 1.5rem;
}
.scope {
  display: inline-flex;
  align-items: center;
  gap: 0.45rem;
  white-space: nowrap;
}
.zonedots {
  display: inline-flex;
  gap: 2px;
}
.zonedots i {
  display: block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.right {
  text-align: right;
}

.users .drawer td {
  height: auto;
  padding: 1rem 1.1rem 1.2rem;
  background: var(--bg-soft);
}
.panelgrid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(19rem, 1fr));
  gap: 1.2rem 2rem;
}
.panelgrid .wide {
  grid-column: 1 / -1;
}
.panelgrid h3 {
  margin: 0 0 0.5rem;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem;
  align-items: center;
}
.row input:not([type='checkbox']) {
  flex: 1 1 10rem;
  min-width: 0;
}
.nopwrow {
  margin: 0 0 0.5rem;
}
.tokens {
  list-style: none;
  margin: 0.6rem 0 0;
  padding: 0;
  font-size: 0.82rem;
}
.tokens li {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  padding: 0.2rem 0;
  border-bottom: 1px solid var(--line-soft);
}
.tokens li:last-child {
  border-bottom: 0;
}
</style>
