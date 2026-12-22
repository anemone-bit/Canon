<script setup lang="ts">
import { computed, nextTick, onMounted, ref } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import BrandMark from '../components/BrandMark.vue'
import LoginCards from '../components/login/LoginCards.vue'
import { api, ApiError, NotFound } from '../api'
import { LARK_BIND_BOUND, LARK_BIND_CONFLICT, larkMessage, larkStartHref, withParam } from '../lib/larkLogin'
import { safeNext } from '../lib/safeNext'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { AuthMethods } from '../types'

/**
 * 登录：整页一块浅蓝底，左边 logo 和口号，右边登录卡；
 * 右半两张叠放的 400px 卡（见下），输入框与按钮 44–46px。
 *
 * 登录前一个字的库内容都不能露：左半只有 logo 和一句固定的话；进这个页面只发一个请求：取登录方式（`/api/auth/methods`，匿名）。
 *
 * 右半是两张叠放的卡（`LoginCards`）：Lark 生效且没有待绑定时，Lark 卡在前、密码卡藏在后面
 * 露一条边，点它或卡里的切换链接就换到前面；「用 Lark 登录」是普通链接，整页跳转。Lark 没开、或进了待绑定，就只有密码卡。
 * Lark 回跳带着 `?error=<代码>` 就显示固定文案并把它从地址栏去掉；带着「待绑定」口令（methods 回了 pending，**只看它**，
 * 不看地址栏里的 `lark=pending`）就在密码卡里多出一块提示，密码登录成功时顺手绑定。
 *
 * 取到登录方式之前（成功或失败）不画卡片：`LoginCards` 只在**首次渲染之后**才会把 `front` 的变化当成「换卡」播动画、挪焦点，
 * 所以 `face` 必须在它出现之前就是对的；也免得先闪一张密码卡再换成 Lark 卡。`face` 只由两处切换动作改，代码里不动它。
 */
const store = useSession()
const router = useRouter()
const route = useRoute()
const toast = useToast()

const username = ref('')
const password = ref('')
/** 密码登录 / 开通失败的提示（显示在密码卡上）。 */
const error = ref('')
/** Lark 回跳 `?error=` 带来的提示：叠放时显示在 Lark 卡上，只有密码卡时显示在密码卡上。 */
const larkError = ref('')
const busy = ref(false)
const usernameInput = ref<HTMLInputElement | null>(null)
const passwordInput = ref<HTMLInputElement | null>(null)
const larkLink = ref<HTMLAnchorElement | null>(null)
/** 叠放时哪一张在前面（Lark 卡里的切换链接、密码卡里的切换链接、卡后露边都会改它）。 */
const face = ref<'lark' | 'password'>('lark')
/** methods 回来了（或失败兜底了）才画卡片。 */
const methodsReady = ref(false)

/** 取不到登录方式（断网、旧后端）就当只有密码登录——页面照常能登。 */
const PASSWORD_ONLY: AuthMethods = { password: true, lark: false, self_provision: false }
const methods = ref<AuthMethods>(PASSWORD_ONLY)
const pending = computed(() => methods.value.pending ?? null)
const next = computed(() => safeNext(route.query.next))
/** 叠放只在 Lark 生效且没进待绑定时：已经在待绑定里了，再给一条回 Lark 的路只会重来一遍。 */
const mode = computed<'deck' | 'password'>(() => (methods.value.lark && !pending.value ? 'deck' : 'password'))

/** 自动预填进用户名框的值：用来在待绑定收起时只清掉自己填的，不动人打的字。 */
let prefilled = ''

async function loadMethods() {
  try {
    methods.value = await api.authMethods()
  } catch {
    methods.value = PASSWORD_ONLY
  }
  methodsReady.value = true
  const clash = methods.value.pending?.clash
  if (clash && !username.value) {
    // 撞上的老账号名原样预填（可能带大写，别转小写）。
    username.value = prefilled = clash
  } else if (!methods.value.pending && prefilled && username.value === prefilled) {
    username.value = ''
    prefilled = ''
  }
  // 只有密码卡时光标放进去（撞名了放密码框，其余放用户名框）；叠放时不抢焦点——Lark 卡在前，
  // 密码卡藏在后面，光标落进去既看不见也点不到。
  if (mode.value === 'password') {
    await nextTick()
    const target = clash ? passwordInput : usernameInput
    target.value?.focus()
  }
}

onMounted(() => {
  // Lark 回跳（整页加载）带来的失败：显示固定文案，再把 error 从地址栏去掉（next 等其它参数留着）。
  if (route.query.error !== undefined) {
    const message = larkMessage(route.query.error)
    if (message) larkError.value = message
    const { error: _gone, ...rest } = route.query
    void router.replace({ query: rest })
  }
  void loadMethods()
})

/** 密码卡上出了新结果：说这一句，Lark 回跳的旧提示让位。 */
function fail(message: string) {
  error.value = message
  larkError.value = ''
}

/**
 * 待绑定收起、回到叠放（Lark 卡在前）之后：刚才点的那颗按钮随密码卡一起退到后面（inert）了，焦点会掉到页面顶，
 * 把它接到「用 Lark 登录」链接上。还是只有密码卡（mode 没变）就什么也不做。
 */
async function landOnLarkCard() {
  if (mode.value !== 'deck') return
  await nextTick()
  larkLink.value?.focus()
}

async function submit() {
  busy.value = true
  error.value = ''
  try {
    const session = await store.login(username.value, password.value)
    // 待绑定时登录成功，响应里带一次性的 lark_bind：绑上了 / 这个账号或这个 Lark 已经绑了别人。
    if (session?.lark_bind === 'bound') toast.push(LARK_BIND_BOUND)
    else if (session?.lark_bind === 'conflict') toast.push(LARK_BIND_CONFLICT, 'bad')
    await router.replace(next.value)
  } catch (err) {
    // 用户名错 / 密码错 / 账号停用——一律同一句话，别给出存在性探测的口子。
    fail(err instanceof ApiError ? err.message : '登录失败')
  } finally {
    busy.value = false
  }
}

/** 撞名后选「不是我的」：用别的用户名开通，直接登录，带 lark=welcome 回去（页面顶上会提示怎么改用老账号）。 */
async function provision() {
  busy.value = true
  error.value = ''
  try {
    store.adopt(await api.larkProvision())
    await router.replace(withParam(next.value, 'lark', 'welcome'))
  } catch (err) {
    // 404：待绑定过期了；409：现在开不了（设置变了 / 名字被占）。两种服务端的待绑定都可能变了，重取一遍看现状。
    fail(err instanceof NotFound ? '绑定已过期，请重新用 Lark 登录' : err instanceof ApiError ? err.message : '开通失败')
    if (err instanceof ApiError && (err.status === 404 || err.status === 409)) {
      await loadMethods()
      // 待绑定没了、回到叠放：提示原本在密码卡里，现在它退到后面（看不见、读屏也读不到），挪到前面的 Lark 卡上。
      // 重取回来还在待绑定（只有密码卡）就留在密码卡上。
      if (mode.value === 'deck') {
        larkError.value = error.value
        error.value = ''
        await landOnLarkCard()
      }
    }
  } finally {
    busy.value = false
  }
}

/** 「不绑了」：删掉待绑定记录，重取登录方式（待绑定那块收起，回到叠放、Lark 卡在前）。 */
async function dropPending() {
  busy.value = true
  error.value = ''
  larkError.value = ''
  try {
    await api.dropLarkPending()
  } catch {
    // 口令本来就没了（过期、服务重启）也一样：下面重取一遍就是现状。
  }
  await loadMethods()
  busy.value = false
  await landOnLarkCard()
}
</script>

<template>
  <div class="loginpage">
    <section class="brandside">
      <div class="brand">
        <BrandMark :size="40" />
        <span class="bname">Canon 知识库</span>
      </div>
      <p class="slogan">一份 Markdown，<br />人和 AI 都从这里读。</p>
    </section>

    <main class="formside">
      <h1 class="sr-only">登录</h1>

      <LoginCards v-if="methodsReady" v-model:front="face" :mode="mode">
        <template #lark>
          <span class="cicon" aria-hidden="true">
            <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
              <path d="M22 2 11 13" />
              <path d="M22 2 15 22l-4-9-9-4 20-7z" />
            </svg>
          </span>
          <div class="chead">
            <h2>用 Lark 登录</h2>
            <p class="sub">用 Lark 账号一键进入，不用记密码。</p>
          </div>
          <p v-if="larkError" class="notice notice-bad" role="alert">{{ larkError }}</p>
          <a ref="larkLink" class="button primary bigbtn" :href="larkStartHref(next)">用 Lark 登录</a>
          <p class="note">
            {{ methods.self_provision ? '第一次登录会自动为你开通账号' : '还没有知识库账号的，请先找管理员开通' }}
          </p>
          <button type="button" class="switch" @click="face = 'password'">用账号密码登录 →</button>
        </template>

        <template #password>
          <form class="loginbox" @submit.prevent="submit">
            <div class="chead">
              <h2>账号密码登录</h2>
              <p v-if="!pending" class="sub">账号由管理员开设，忘了密码请找管理员重置。</p>
              <div v-else class="pending">
                <template v-if="pending.clash">
                  <p>用户名「{{ pending.clash }}」已经有人用了，是你的吗？</p>
                  <p>是：输入它的密码，Lark 账号「{{ pending.name }}」就绑到它上面。</p>
                </template>
                <p v-else>
                  Lark 账号「{{ pending.name }}」还没有对应的知识库账号。已经有账号：用用户名密码登录一次就绑好了；没有账号请联系管理员开通。
                </p>
              </div>
            </div>

            <p v-if="error" class="notice notice-bad" role="alert">{{ error }}</p>
            <p v-else-if="larkError && mode === 'password'" class="notice notice-bad" role="alert">{{ larkError }}</p>

            <label>
              用户名
              <input ref="usernameInput" v-model="username" type="text" autocomplete="username" required />
            </label>
            <label>
              密码
              <input ref="passwordInput" v-model="password" type="password" autocomplete="current-password" required />
            </label>
            <button type="submit" class="primary bigbtn" :disabled="busy">
              {{ busy ? '登录中…' : pending ? '登录并绑定' : '登录' }}
            </button>

            <div v-if="pending" class="pendingacts">
              <template v-if="pending.can_provision">
                <span>不是我的 →</span>
                <button type="button" :disabled="busy" @click="provision">用别的用户名开通</button>
              </template>
              <button v-else type="button" class="ghost" :disabled="busy" @click="dropPending">不绑了</button>
            </div>

            <button v-if="mode === 'deck'" type="button" class="switch" @click="face = 'lark'">← 用 Lark 登录</button>
          </form>
        </template>
      </LoginCards>
    </main>
  </div>
</template>

<style scoped>
.loginpage {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  min-height: 100vh;
  background: var(--ground);
  /* 抽出动画的峰值里前卡会往右探出一截（平移 + 旋转），窄屏上会撑出横向滚动条一闪而过：横向裁掉（clip 不造滚动容器）。 */
  overflow-x: clip;
}

/* ── 左半：logo + 口号，和卡片一起浮在同一块浅蓝底上 ── */
.brandside {
  display: flex;
  flex-direction: column;
  justify-content: center;
  align-items: flex-end;
  padding: 56px clamp(2rem, 6vw, 7rem);
}
.brand,
.slogan {
  width: 100%;
  max-width: 420px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 12px;
}
.bname {
  color: var(--fg);
  font-size: 19px;
  font-weight: 600;
  letter-spacing: -0.01em;
}
.slogan {
  margin: 28px 0 0;
  color: var(--fg);
  font-size: 34px;
  font-weight: 500;
  line-height: 1.45;
  letter-spacing: -0.01em;
}

/* ── 右半：两张叠放的卡（外框、阴影、叠放与抽换动画都在 LoginCards，这里只管卡里的内容） ── */
.formside {
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 2rem 1rem;
}
.cicon {
  display: grid;
  place-items: center;
  width: 44px;
  height: 44px;
  border-radius: 12px;
  background: var(--accent-soft);
  color: var(--accent);
}
/* 标题 + 说明句（或待绑定提示块）：比卡里其它块之间的 18px 靠得更近。 */
.chead {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.chead h2 {
  margin: 0;
  font-size: 22px;
}
.sub {
  margin: 0;
  color: var(--fg-dim);
  font-size: 13px;
  line-height: 1.6;
}
.note {
  margin: -4px 0 0;
  color: var(--fg-dim);
  font-size: 12px;
  line-height: 1.6;
  text-align: center;
}
.loginbox {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.notice {
  margin: 0;
}
label {
  display: flex;
  flex-direction: column;
  gap: 6px;
  color: var(--fg-mid);
  font-size: 13px;
  font-weight: 500;
}
label input {
  height: 44px;
  font-size: 15px;
}
.bigbtn,
.pendingacts button {
  height: 46px;
  font-size: 15px;
}
.bigbtn {
  margin-top: 4px;
}
/* 卡里的切换链接：一颗没有边框底色的按钮，样式要盖过全局 button 的边框、底色与悬停色。 */
.switch {
  align-self: center;
  height: auto;
  min-height: 24px;
  padding: 2px 4px;
  border: 0;
  background: none;
  color: var(--accent);
  font-size: 13px;
  font-weight: 500;
}
.switch:hover:not(:disabled) {
  background: none;
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}
/* 待绑定提示块：浅蓝底，和整页的底同一个色系。 */
.pending {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 6px;
  padding: 12px 14px;
  border: 1px solid var(--accent-line);
  border-radius: var(--r);
  background: var(--accent-soft);
  color: var(--fg);
  font-size: 14px;
  line-height: 1.7;
}
.pending p {
  margin: 0;
}
.pendingacts {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  color: var(--fg-mid);
  font-size: 13.5px;
}
.pendingacts button {
  flex: 1 1 auto;
}

/* 超宽屏（≥2200px）：口号跟着大一档（叠放卡的宽度在 LoginCards 里同一断点放大）。左右两半本来就各占一半视口，
   不会留出空白带。 */
@media (min-width: 2200px) {
  .slogan {
    max-width: 560px;
    font-size: 44px;
  }
}
/* 窄屏：左右改上下，左半压成一条页头；叠放的卡宽跟着收（LoginCards 自己是 min(400px, 100%)）。 */
@media (max-width: 900px) {
  .loginpage {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto 1fr;
  }
  .brandside {
    align-items: stretch;
    padding: 28px 24px 32px;
  }
  .slogan {
    margin-top: 28px;
    font-size: 26px;
  }
  .brand,
  .slogan {
    max-width: none;
  }
}
/* 手机宽度：待绑定下面的操作按钮占满一行。 */
@media (max-width: 600px) {
  .pendingacts {
    flex-direction: column;
    align-items: stretch;
    gap: 8px;
  }
  .pendingacts span {
    text-align: center;
  }
}
</style>
