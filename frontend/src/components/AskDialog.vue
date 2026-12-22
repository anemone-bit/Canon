<script setup lang="ts">
import { nextTick, ref, useId } from 'vue'

/**
 * 站内的确认 / 改名对话框，用来替掉 `window.confirm` 与 `window.prompt`。
 *
 * 那两个的问题不只是难看：标题栏顶着 `127.0.0.1:8000 显示`，按钮次序与措辞
 * 随浏览器和系统语言变，也没法把「删了就没了」这种要紧的话说清楚。
 *
 * 用原生 `<dialog>` 而不是自己糊一层遮罩：Esc 关闭、焦点困在框里、背景不可点，
 * 这三件事浏览器已经做好了，自己实现十有八九会漏掉键盘那部分。
 *
 * 调用方式刻意做成和 confirm/prompt 一样是「问一句、等一个答案」：
 *
 * ```ts
 * const ok = await dialog.value?.ask({ title: '删除会话', danger: true })
 * const name = await dialog.value?.ask({ title: '改名', input: current })
 * ```
 */

export interface AskOptions {
  title: string
  message?: string
  /** 给了就是改名框，返回填的内容；没给就是确认框，返回 true / false */
  input?: string
  placeholder?: string
  confirmLabel?: string
  cancelLabel?: string
  danger?: boolean
}

const root = ref<HTMLDialogElement | null>(null)
const field = ref<HTMLInputElement | null>(null)
const options = ref<AskOptions | null>(null)
const value = ref('')
let settle: ((result: string | boolean | null) => void) | null = null

function ask(next: AskOptions): Promise<string | boolean | null> {
  options.value = next
  value.value = next.input ?? ''
  return new Promise((resolve) => {
    settle = resolve
    void nextTick(() => {
      root.value?.showModal()
      // 改名框把光标放进去并全选：绝大多数改名是整个重写，不是补两个字
      if (next.input !== undefined) field.value?.select()
    })
  })
}

function close(result: string | boolean | null) {
  root.value?.close()
  options.value = null
  settle?.(result)
  settle = null
}

function confirm() {
  if (options.value?.input === undefined) return close(true)
  const text = value.value.trim()
  if (!text) return // 空名字不接受，也不用报错——按钮就是灰的
  close(text)
}

/** 对话框的名字与说明（从前读屏只念「对话框」，听不出要确认的是什么）。 */
const titleId = useId()
const messageId = useId()

defineExpose({ ask })
</script>

<template>
  <!-- cancel 事件覆盖 Esc 与点击 backdrop 关闭，两条路都要把 promise 收尾 -->
  <dialog
    ref="root"
    class="dlg"
    :aria-labelledby="options ? titleId : undefined"
    :aria-describedby="options?.message ? messageId : undefined"
    @cancel.prevent="close(null)"
    @click.self="close(null)"
  >
    <form v-if="options" method="dialog" @submit.prevent="confirm">
      <h2 :id="titleId">{{ options.title }}</h2>
      <p v-if="options.message" :id="messageId" class="msg">{{ options.message }}</p>

      <input
        v-if="options.input !== undefined"
        ref="field"
        v-model="value"
        type="text"
        :placeholder="options.placeholder"
        maxlength="120"
        @keydown.esc.prevent="close(null)"
      />

      <footer>
        <button type="button" class="ghost" @click="close(null)">
          {{ options.cancelLabel ?? '取消' }}
        </button>
        <!-- 确认键一律是主按钮；危险动作再叠 danger，整颗变红。红底用 base.css 里现成的
             button.primary.danger（--bad-solid），深色下也托得住白字；这里不再自己上色——
             以前读的是 --bad，深色下它是浅粉，白字看不清。 -->
        <button
          type="submit"
          class="primary"
          :class="{ danger: options.danger }"
          :disabled="options.input !== undefined && !value.trim()"
        >
          {{ options.confirmLabel ?? '确定' }}
        </button>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
/* 浮层：--surface 底、14px 圆角、浮层阴影。--shadow-lg 里自带一圈 1px 细边，
   深色下那圈是亮边，所以不再另画 border。 */
.dlg {
  border: 0;
  border-radius: var(--r-lg);
  background: var(--surface);
  color: var(--fg);
  padding: 0;
  box-shadow: var(--shadow-lg);
  width: min(26rem, calc(100vw - 2rem));
}
/* ::backdrop 在部分浏览器里拿不到页面上的 CSS 变量，遮罩色只能写死；和 AppShell 抽屉遮罩同一个色。 */
.dlg::backdrop {
  background: rgb(20 38 56 / 0.32);
  backdrop-filter: blur(2px);
}

form {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
  padding: 1.25rem 1.35rem 1.1rem;
}

h2 {
  margin: 0;
  font-size: 1.05rem;
  font-weight: 600;
}

.msg {
  margin: 0;
  color: var(--fg-mid);
  font-size: 0.9rem;
  line-height: 1.65;
}

input {
  width: 100%;
  font: inherit;
}

footer {
  display: flex;
  justify-content: flex-end;
  gap: 0.5rem;
  margin-top: 0.35rem;
}
</style>
