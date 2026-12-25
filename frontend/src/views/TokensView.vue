<script setup lang="ts">
/**
 * 自助 MCP token。
 *
 * 两件事这个页面必须说清楚，因为说不清楚就会有人把 token 弄丢或者弄漏：
 *
 * 1. **明文只出现这一次**。关掉就再也拿不到了——所以签发之后那块面板是
 *    整页最显眼的东西，而且不会自己消失，得手动关。
 * 2. **token 就是你本人**。它继承你当下的角色，不是签发时的快照。
 *
 * 版面：说明段限宽 640；「签发新 token」卡带额度条；列表空状态；
 * 吊销说明改成底部 info callout。
 */
import { Copy, Info, KeyRound, Plus } from 'lucide-vue-next'
import { computed, ref } from 'vue'

import AsyncBlock from '../components/AsyncBlock.vue'
import EmptyState from '../components/EmptyState.vue'
import { ApiError, api } from '../api'
import { isWriter } from '../lib/access'
import { copyText } from '../lib/clipboard'
import { useAsync } from '../lib/useAsync'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { IssuedToken, TokensPayload } from '../types'


const { data, loading, error, reload } = useAsync<TokensPayload>(() => api.myTokens())
const session = useSession()
const toast = useToast()

const name = ref('')
const busy = ref('')
const actionError = ref('')
/** 刚签出来的明文。只在内存里，不落 localStorage——那等于把它写到磁盘上。 */
const fresh = ref<IssuedToken | null>(null)
/** 有写权限才给「允许写入」；默认不勾，签完复位。 */
const canWrite = computed(() => isWriter(session.session))
const allowWrite = ref(false)
/** 刚签出来的那枚是不是可写的：明文那块要标出来。 */
const freshWrite = ref(false)

const full = computed(() => !!data.value && data.value.remaining <= 0)

/** 额度条：在用 / 上限。上限为 0（理论上不会）时不除零。 */
const quotaPct = computed(() => {
  const d = data.value
  if (!d || d.max <= 0) return 0
  return Math.min(100, Math.round((d.tokens.length / d.max) * 100))
})

const snippet = computed(() => {
  const secret = fresh.value?.secret ?? '<你的 token>'
  return JSON.stringify(
    {
      mcpServers: {
        canon: {
          type: 'http',
          url: `${location.origin}/mcp/`,
          headers: { Authorization: `Bearer ${secret}` },
        },
      },
    },
    null,
    2,
  )
})

/**
 * 备注框里按回车就签发。用 keydown 并跳过输入法组字：中文输入法用回车上屏候选词时，从前那一下
 * keyup 直接签出一枚 token。keyCode 229 是部分浏览器组字时的回车。
 */
function onEnter(event: KeyboardEvent) {
  // 按住回车的自动重复也不签：第一枚签完后的重复键会再签一枚，盖掉那份只出现一次的明文。
  if (event.repeat || event.isComposing || event.keyCode === 229) return
  void issue()
}

async function issue() {
  if (busy.value || full.value) return
  busy.value = 'issue'
  actionError.value = ''
  try {
    const write = canWrite.value && allowWrite.value
    const out = await api.issueMyToken(name.value.trim(), write)
    fresh.value = out
    freshWrite.value = write
    name.value = ''
    allowWrite.value = false
    await reload()
  } catch (err) {
    actionError.value = err instanceof ApiError ? err.message : '签发失败'
  } finally {
    busy.value = ''
  }
}

async function revoke(hash: string, label: string) {
  if (busy.value) return
  busy.value = hash
  actionError.value = ''
  try {
    await api.revokeMyToken(hash)
    if (fresh.value?.tokens.some((t) => t.hash === hash)) fresh.value = null
    toast.push(`已吊销「${label}」，用它的客户端会立刻掉线`)
    await reload()
  } catch (err) {
    actionError.value = err instanceof ApiError ? err.message : '吊销失败'
  } finally {
    busy.value = ''
  }
}

async function copy(text: string, what: string) {
  if (await copyText(text)) toast.push(`${what}已复制到剪贴板`)
  else toast.push('浏览器不让复制，手动选中吧', 'warn')
}

function when(iso: string | null) {
  if (!iso) return '从未使用'
  return iso.replace('T', ' ').slice(0, 16)
}
</script>

<template>
  <div class="tokenpage">
    <header class="pagehead">
      <div>
        <h1>MCP token</h1>
        <p class="lede">
          给 Claude Code、Cursor 这类 MCP 客户端用的凭证。它<strong>就是你本人</strong>：
          能看到的东西与你现在登录看到的一模一样，你的角色变了它跟着变。
          所以别贴到公开的地方，一台机器一枚，丢了就吊销。
        </p>
      </div>
    </header>

    <!-- 明文只有这一次。面板不会自己消失，也不做倒计时——人正在复制的时候
         东西突然没了是最糟的体验。 -->
    <section v-if="fresh" class="secret">
      <header>
        <strong>
          <KeyRound :size="16" aria-hidden="true" />新 token —— 只显示这一次
          <span v-if="freshWrite" class="badge badge-warn">可写</span>
        </strong>
        <button type="button" class="ghost small" @click="fresh = null">我已保存好</button>
      </header>
      <code class="plain">{{ fresh.secret }}</code>
      <div class="row">
        <button type="button" @click="copy(fresh.secret, 'token ')">
          <Copy :size="15" aria-hidden="true" />复制 token
        </button>
        <button type="button" class="ghost" @click="copy(snippet, 'MCP 配置')">复制 MCP 配置</button>
      </div>
      <details>
        <summary>怎么填进客户端</summary>
        <pre>{{ snippet }}</pre>
      </details>
    </section>

    <!-- 只在第一次加载时出骨架：签发 / 吊销之后重拉列表时不闪。 -->
    <AsyncBlock :loading="loading && !data" :error="error" @retry="reload">
      <template v-if="data">
        <div v-if="actionError" class="notice notice-bad">{{ actionError }}</div>

        <section class="formcard">
          <header class="issuehead">
            <h2>签发新 token</h2>
            <span class="quota" :class="{ full }">
              额度
              <span
                class="bar"
                role="progressbar"
                aria-label="token 额度"
                aria-valuemin="0"
                :aria-valuemax="data.max"
                :aria-valuenow="data.tokens.length"
              >
                <span class="qfill" :style="{ width: `${quotaPct}%` }" />
              </span>
              <span class="qn num">{{ data.tokens.length }} / {{ data.max }}</span>
            </span>
          </header>
          <div class="issuerow">
            <input
              v-model="name"
              type="text"
              aria-label="备注"
              placeholder="备注，如 claude-code / 办公室台式机"
              maxlength="64"
              :disabled="full"
              @keydown.enter="onEnter"
            />
            <button type="button" class="primary" :disabled="busy === 'issue' || full" @click="issue()">
              <Plus :size="16" aria-hidden="true" />{{ busy === 'issue' ? '签发中…' : '签发' }}
            </button>
          </div>
          <template v-if="canWrite">
            <label class="checkchip writechip" :class="{ on: allowWrite }">
              <input v-model="allowWrite" type="checkbox" :disabled="full" />允许写入
            </label>
            <p class="hint writehint">
              勾上后，这枚 token 能通过 MCP 直接修改你有写权限的目录（write_kb），也能审核那些目录的反馈与提案；
              不勾就是只读——能看、能反馈，改不了库。
            </p>
          </template>
          <p v-if="full" class="notice notice-warn">
            已经有 {{ data.max }} 枚在用了。吊销一枚再签——上限只数还有效的。
          </p>
          <p v-else class="hint">备注只给你自己认，随便写；不写也行。</p>
        </section>

        <div class="sechead">
          <h2>已签发 <span class="count">{{ data.tokens.length }}</span></h2>
        </div>
        <div v-if="data.tokens.length" class="tablewrap">
          <table class="table">
            <thead>
              <tr>
                <th>备注</th>
                <th>权限</th>
                <th>指纹</th>
                <th>签发</th>
                <th>最后使用</th>
                <th />
              </tr>
            </thead>
            <tbody>
              <tr v-for="t in data.tokens" :key="t.hash">
                <td class="tname">{{ t.name || '未命名' }}</td>
                <td>
                  <span class="badge" :class="t.can_write ? 'badge-warn' : 'badge-unknown'">{{ t.can_write ? '可写' : '只读' }}</span>
                </td>
                <td class="mono dim">{{ t.short }}…</td>
                <td class="num dim nowrap">{{ t.created_at?.slice(0, 10) }}</td>
                <td class="num dim nowrap">{{ when(t.last_used) }}</td>
                <td class="right">
                  <button
                    type="button"
                    class="small danger"
                    :disabled="busy === t.hash"
                    @click="revoke(t.hash, t.name || t.short)"
                  >
                    {{ busy === t.hash ? '吊销中…' : '吊销' }}
                  </button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <EmptyState
          v-else
          class="emptycard"
          :icon="KeyRound"
          title="还没有 token。"
          text="签一枚就能把知识库接进 MCP 客户端。"
        />

        <p class="notice has-icon foot">
          <Info :size="16" aria-hidden="true" />
          <span>
            吊销即时生效，且<strong>不再出现在这个列表里</strong>——留着一堆死 token
            只会让人分不清哪个还在用。谁在什么时候签发、吊销过什么，审计流水里都有。
            <template v-if="session.session">
              当前身份 <code>{{ session.session.user_id }}</code>，可见范围
              {{ session.session.scopes.length }} 条规则。
            </template>
          </span>
        </p>
      </template>
    </AsyncBlock>
  </div>
</template>

<style scoped>
/* 设置类页面 ≤ 880px，宽屏上居中。 */
.tokenpage {
  max-width: 880px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）字号再大一档，版心按列表页同样的 1.25 倍放到 1100，两侧不至于空出一大片
   。 */
@media (min-width: 2200px) {
  .tokenpage {
    max-width: 1100px;
  }
}

/* 刚签出来的明文：浅蓝底一整块，是整页最显眼的东西。 */
.secret {
  display: grid;
  gap: 0.7rem;
  margin: 0 0 1.4rem;
  padding: 1rem 1.1rem;
  border: 1px solid var(--accent-line);
  border-radius: var(--r-card);
  background: var(--accent-soft);
}
.secret header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 1rem;
}
.secret header strong {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  color: var(--fg);
}
.plain {
  display: block;
  padding: 0.6rem 0.7rem;
  border: 1px solid var(--line);
  border-radius: var(--r-sm);
  background: var(--surface);
  color: var(--fg);
  font-size: 0.9rem;
  word-break: break-all;
  user-select: all;
}
.secret .row {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.secret details pre {
  max-height: 16rem;
  margin: 0.5rem 0 0;
  overflow: auto;
}
.secret summary {
  cursor: pointer;
  color: var(--fg-mid);
  font-size: 0.85rem;
}

.issuehead {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem 1rem;
  margin-bottom: 0.9rem;
}
.issuehead h2 {
  margin: 0;
  font-size: 0.94rem;
}
.quota {
  display: inline-flex;
  align-items: center;
  gap: 0.6rem;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.bar {
  display: block;
  width: 120px;
  height: 6px;
  border-radius: var(--pill);
  background: var(--bg-sunken);
  overflow: hidden;
}
.qfill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--accent-solid);
}
.quota.full .qfill {
  background: var(--warn);
}
.qn {
  color: var(--fg);
  font-weight: 500;
}
.quota.full .qn {
  color: var(--warn);
}
.issuerow {
  display: flex;
  gap: 0.6rem;
}
.issuerow input {
  flex: 1;
  min-width: 0;
  height: 38px;
}
.formcard .hint,
.formcard .notice {
  margin: 0.7rem 0 0;
}
.writechip {
  margin-top: 0.7rem;
}
.writehint {
  max-width: 640px;
}

/* 没有空格的长备注在自己的格子里断行，不把表撑宽。 */
.tname {
  overflow-wrap: anywhere;
}
.right {
  text-align: right;
}
.foot {
  margin-top: 1.4rem;
  line-height: 1.7;
}
</style>
