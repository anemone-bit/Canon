<script setup lang="ts">
import { nextTick, ref, watch } from 'vue'

import { focusables } from '../../lib/focusTrap'

/**
 * 登录页右侧的叠放卡片：Lark 卡与密码卡叠在一起，后面那张在底边露出一条，
 * 点这条就被抽到前面。只管叠放这套机制，卡里放什么由两个插槽（#lark / #password）决定。
 *
 * - `mode="password"`：只有一张卡（密码卡），没有露边按钮——待绑定时用，这时不该有第二条路可点。`front` 不起作用。
 * - `mode="deck"`：两张卡放进同一个 grid 格子，容器高度取较高那张（两张一样高，不写死高度）。前卡 `front`，
 *   后卡 `behind`：往下错开、微斜、内容淡出，并且 `inert`——后卡里的输入框 / 链接既点不到也 Tab 不到。
 * - 露边按钮在卡片**外面**（兄弟元素）：放进 inert 的卡里它自己也成了 inert，就点不了了。
 * - `front` 变了（不含首次渲染，只在 deck 模式）：新前卡抽出一次（`lift`），之后焦点进新前卡的第一个可操作元素。
 *   `front` 由父组件 `v-model:front` 管，露边按钮只发 `update:front`。
 *
 * 颜色 / 圆角 / 阴影全用站里的 token。
 */
type Face = 'lark' | 'password'

const props = defineProps<{ mode: 'deck' | 'password'; front: Face }>()
const emit = defineEmits<{ 'update:front': [Face] }>()

/** 露边按钮上的名字；前面的「↑」是装饰（见模板里的 aria-hidden），读屏只读这几个字。 */
const PEEK_TEXT: Record<Face, string> = {
  lark: '用 Lark 登录',
  password: '账号密码登录',
}

const root = ref<HTMLElement | null>(null)
/** 正在播抽出动画的那张（播完 / 换模式就清掉，免得回到 deck 时重放）。 */
const lifting = ref<Face | null>(null)

/** 这一面现在是不是前卡：password 模式下那唯一一张密码卡就是前卡。 */
function isFront(face: Face): boolean {
  return props.mode === 'password' ? face === 'password' : props.front === face
}

function other(face: Face): Face {
  return face === 'lark' ? 'password' : 'lark'
}

function onLiftEnd(event: AnimationEvent) {
  // 卡片里插槽内容自己的动画（比如转圈）也会冒泡上来，只认卡片自己的
  if (event.target === event.currentTarget) lifting.value = null
}

watch(
  () => props.mode,
  () => {
    lifting.value = null
  },
)

watch(
  () => props.front,
  async (face) => {
    if (props.mode !== 'deck') return
    lifting.value = face
    // 等 inert 摘掉、DOM 换完再聚焦：inert 里的元素聚焦不了
    await nextTick()
    const card = root.value?.querySelector<HTMLElement>('.logincard.front')
    if (card) focusables(card)[0]?.focus()
  },
)
</script>

<template>
  <div ref="root" class="logincards" :class="{ deck: mode === 'deck' }">
    <section
      v-if="mode === 'deck'"
      class="logincard lark"
      :class="{ front: isFront('lark'), behind: !isFront('lark'), lift: lifting === 'lark' }"
      :inert="!isFront('lark') || undefined"
      @animationend="onLiftEnd"
    >
      <div class="cardbody"><slot name="lark" /></div>
    </section>
    <!-- 密码卡在两种模式下是同一个元素：待绑定与回到叠放之间切换时，输入框的内容与焦点不丢 -->
    <section
      class="logincard password"
      :class="{ front: isFront('password'), behind: !isFront('password'), lift: lifting === 'password' }"
      :inert="!isFront('password') || undefined"
      @animationend="onLiftEnd"
    >
      <div class="cardbody"><slot name="password" /></div>
    </section>
    <button v-if="mode === 'deck'" type="button" class="peek" @click="emit('update:front', other(front))">
      <span aria-hidden="true">↑</span> {{ PEEK_TEXT[other(front)] }}
    </button>
  </div>
</template>

<style scoped>
/* 宽度跟着窄屏收（900px 单栏断点也照样叠放），不写死高度：两张卡共用一个格子，高度取较高的那张。 */
.logincards {
  position: relative;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  width: min(400px, 100%);
}
/* 底部给露边那一条留位置（后卡往下错开约 30px，按钮 32px 高压在上面）。 */
.logincards.deck {
  padding-bottom: 40px;
}

.logincard {
  grid-area: 1 / 1;
  /* 竖排 flex：两张卡同高（取较高的那张），较矮的卡里内容靠 .cardbody 的 flex: 1 + 居中撑开，不在底部留一截空白。 */
  display: flex;
  flex-direction: column;
  /* 内边距与原来的单张登录卡一致；圆角 / 阴影 / 底色都是站里的 token（--shadow-lg 自带一圈 1px 细边）。 */
  padding: 36px 36px 30px;
  border-radius: var(--r-lg);
  background: var(--surface);
  box-shadow: var(--shadow-lg);
  /* z-index 的切换延后 .25s：抽出动画到 45% 时新前卡已经飘到另一张上面，这时才换层，不会穿帮。 */
  transition:
    transform 0.55s cubic-bezier(0.2, 0.75, 0.2, 1),
    z-index 0s 0.25s;
}
.logincard.front {
  z-index: 2;
}
.logincard.behind {
  z-index: 1;
  transform: translate(8px, 38px) rotate(1.6deg) scale(0.96);
}
.logincard.lift {
  animation: lift 0.55s cubic-bezier(0.2, 0.75, 0.2, 1);
}
@keyframes lift {
  0% {
    transform: translate(8px, 38px) rotate(1.6deg) scale(0.96);
  }
  45% {
    transform: translate(24px, -36px) rotate(4deg) scale(0.98);
  }
  100% {
    transform: none;
  }
}

/* 卡里的内容：同一套竖排间距；后卡的内容淡出（卡面与阴影留着，只露一条边）。
   插槽内容属于父组件的 scoped，这里只能给这层包装设样式。 */
.cardbody {
  display: flex;
  flex: 1;
  flex-direction: column;
  justify-content: center;
  gap: 18px;
  transition: opacity 0.3s 0.15s;
}
.logincard.behind .cardbody {
  opacity: 0;
  transition-delay: 0s;
}

/* 露边按钮：压在后卡露出的那条边上（z-index 比两张卡都高），样式要盖过全局 button 的边框、底色与悬停色。 */
.peek {
  position: absolute;
  right: 0;
  bottom: 8px;
  left: 0;
  z-index: 3;
  height: 32px;
  padding: 0;
  border: 0;
  background: none;
  color: var(--accent);
  gap: 4px;
  font-size: 12px;
  font-weight: 500;
  line-height: 1;
}
.peek:hover:not(:disabled) {
  background: none;
  color: var(--accent);
  text-decoration: underline;
  text-underline-offset: 3px;
}

/* 窄屏（与登录页单栏断点同一条）：卡片内边距收一档，原来单张登录卡就是这么收的。 */
@media (max-width: 900px) {
  .logincard {
    padding: 28px 22px 24px;
  }
}
/* 超宽屏（≥2200px）：卡宽跟着大一档，与口号放大同步。 */
@media (min-width: 2200px) {
  .logincards {
    width: min(440px, 100%);
  }
}

@media (prefers-reduced-motion: reduce) {
  .logincard,
  .cardbody {
    transition: none;
  }
  .logincard.lift {
    animation: none;
  }
}
</style>
