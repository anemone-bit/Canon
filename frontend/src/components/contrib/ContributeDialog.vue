<script setup lang="ts">
/**
 * 反馈对话框（`ContributeDialog`）：任何登录用户对一篇文档说「哪里不对」。
 *
 * 只收原料，不要求成文：类型、引文（划词预填，可移除）、说明（必填）、建议写法（选填）；「缺了什么」时
 * 选挂在哪个目录。上方列出这篇尚未关闭的贡献，提交前就看得到别人是不是已经提过。
 *
 * 类型是分段控件的样子、单选组的语义（role=radiogroup）：它是表单里的一个选择，不是切换视图的页签；
 * 方向键在四项之间走（lib/tablist 的 stepTab，上下键当左右用）。
 * 用原生 <dialog>（与 AskDialog 同一个理由：Esc、焦点困在框里、背景不可点，浏览器都做好了）；
 * 点背景不关——说明写了一半，误点一下就没了。
 *
 * 「缺了什么」挂在哪个目录：选的是这篇所在的目录 → 挂在这篇上（只发 basename，目录由后端从文档取）；
 * 选了别的目录 → 只发 directory，不挂文档。审核权按目录判。
 *
 * 不挂文档的模式（知识缺口）：`basename` 为空串。标题区不写文档名、
 * 不列「这篇尚未关闭的贡献」，类型固定为「缺了什么」、目录必选（默认是 `dir`），不带引文，永远只发 directory。
 * `prefill.description` 预填说明；`hint` 是调用方想在标题下面说的一句话（问答里写「这段会提交给审核人」）。
 */
import { X } from 'lucide-vue-next'
import { computed, nextTick, ref, useId, watch } from 'vue'

import { ApiError, api } from '../../api'
import { TYPE_LABEL, TYPE_ORDER, TYPE_PLACEHOLDER, statusBadge, typeLabel } from '../../lib/contributions'
import { stepTab } from '../../lib/tablist'
import type { Prefill } from '../../stores/feedback'
import { useToast } from '../../stores/toast'
import type { ContributionType, OpenContribution } from '../../types'

/** 划词预填（引文）之外，还能预填说明文字。 */
export type DialogPrefill = Partial<Prefill> & { description?: string }

/** 说明框的字数上限（与 textarea 的 maxlength 同一个数；预填的长文本也按它截）。 */
const DESCRIPTION_MAX = 4000

const props = defineProps<{
  open: boolean
  /** 空串 = 不挂文档的模式 */
  basename: string
  /** 文档标题，写在对话框标题下面 */
  title: string
  /** 这篇所在的目录（库根是 '.'）；不挂文档时是默认选中的目录 */
  dir: string
  prefill: DialogPrefill | null
  /** 这篇尚未关闭的贡献 */
  openItems: OpenContribution[]
  /** 「缺了什么」时可选的目录：调用者看得见的目录 */
  dirs: string[]
  /** 不挂文档时，写在标题下面的一句话 */
  hint?: string
}>()
const emit = defineEmits<{ close: []; submitted: [id: number] }>()

const toast = useToast()
const dlg = ref<HTMLDialogElement | null>(null)
const descEl = ref<HTMLTextAreaElement | null>(null)
const typeGroup = ref<HTMLElement | null>(null)
const titleId = useId()
const typeId = useId()

const type = ref<ContributionType>('error')
const quote = ref('')
const section = ref('')
const truncated = ref(false)
const description = ref('')
const suggestion = ref('')
const directory = ref('.')
const busy = ref(false)
const error = ref('')

/** 不挂文档：类型固定为「缺了什么」，只发目录。 */
const noDoc = computed(() => props.basename === '')

/** 这篇所在的目录排第一，其余去重、排序。 */
const dirOptions = computed(() => [props.dir, ...[...new Set(props.dirs)].filter((d) => d !== props.dir).sort()])

function dirLabel(d: string): string {
  return d === '.' ? '根目录' : d
}

/** 每次打开都从头来：上一次没提交的半截不该带到另一篇上。 */
function reset() {
  type.value = noDoc.value ? 'missing' : 'error'
  // 不挂文档就没有「这一段」可引：预填里即使带了引文也不画
  quote.value = noDoc.value ? '' : (props.prefill?.quote ?? '')
  section.value = noDoc.value ? '' : (props.prefill?.section ?? '')
  truncated.value = !noDoc.value && props.prefill?.truncated === true
  description.value = (props.prefill?.description ?? '').slice(0, DESCRIPTION_MAX)
  suggestion.value = ''
  directory.value = props.dir
  error.value = ''
}

watch(
  () => props.open,
  async (now) => {
    if (now) {
      reset()
      await nextTick()
      if (dlg.value && !dlg.value.open) dlg.value.showModal()
      descEl.value?.focus()
    } else if (dlg.value?.open) {
      dlg.value.close()
    }
  },
  { immediate: true },
)

function onTypeKey(event: KeyboardEvent) {
  const key = event.key === 'ArrowDown' ? 'ArrowRight' : event.key === 'ArrowUp' ? 'ArrowLeft' : event.key
  const next = stepTab(TYPE_ORDER.length, TYPE_ORDER.indexOf(type.value), key)
  if (next === null) return
  event.preventDefault()
  type.value = TYPE_ORDER[next]
  void nextTick(() => typeGroup.value?.querySelector<HTMLElement>('[aria-checked="true"]')?.focus())
}

function removeQuote() {
  quote.value = ''
  section.value = ''
  truncated.value = false
  void nextTick(() => descEl.value?.focus())
}

async function submit() {
  if (busy.value) return
  const text = description.value.trim()
  if (!text) {
    error.value = '说明必填：说清楚哪里不对。'
    descEl.value?.focus()
    return
  }
  busy.value = true
  error.value = ''
  const onDoc = !noDoc.value && (type.value !== 'missing' || directory.value === props.dir)
  try {
    const out = await api.contribute({
      type: type.value,
      description: text,
      basename: onDoc ? props.basename : null,
      directory: onDoc ? null : directory.value,
      quote: quote.value || null,
      quote_section: quote.value ? section.value || null : null,
      suggestion: suggestion.value.trim() || null,
    })
    toast.push(`已提交反馈 #${out.id}，可以在「我的贡献」里看进度`, 'ok')
    emit('submitted', out.id)
    emit('close')
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '提交失败'
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <!-- cancel 事件就是 Esc：交给外面关（外面改 open）。不接 click.self：点背景不关。 -->
  <dialog ref="dlg" class="cdlg" :aria-labelledby="titleId" @cancel.prevent="emit('close')">
    <form v-if="open" class="cform" novalidate @submit.prevent="submit">
      <header class="chead">
        <div class="ctitle">
          <h2 :id="titleId">{{ noDoc ? '报个缺口' : '反馈问题' }}</h2>
          <p v-if="!noDoc" class="doc">{{ title }}</p>
          <p v-else-if="hint" class="doc">{{ hint }}</p>
        </div>
        <button type="button" class="ghost icon" aria-label="关闭" title="关闭" @click="emit('close')">
          <X :size="18" aria-hidden="true" />
        </button>
      </header>

      <section v-if="!noDoc && openItems.length" class="openlist" aria-label="这篇尚未处理完的反馈">
        <p class="hint">这篇已有 {{ openItems.length }} 条反馈还没处理完，先看看是不是同一件事：</p>
        <ul>
          <li v-for="o in openItems" :key="o.id">
            <span class="tagchip">{{ typeLabel(o.type) }}</span>
            <span class="badge" :class="`badge-${statusBadge(o.status).tone}`">{{ statusBadge(o.status).label }}</span>
            <span class="otext">{{ o.description }}</span>
          </li>
        </ul>
      </section>

      <div v-if="noDoc" class="field">
        <span class="lbl">类型</span>
        <span class="tagchip fixedtype">{{ TYPE_LABEL.missing }}</span>
      </div>
      <div v-else class="field">
        <span :id="typeId" class="lbl">类型</span>
        <div ref="typeGroup" class="typeseg" role="radiogroup" :aria-labelledby="typeId" @keydown="onTypeKey">
          <button
            v-for="t in TYPE_ORDER"
            :key="t"
            type="button"
            role="radio"
            class="segbtn"
            :aria-checked="type === t"
            :tabindex="type === t ? 0 : -1"
            @click="type = t"
          >
            {{ TYPE_LABEL[t] }}
          </button>
        </div>
      </div>

      <figure v-if="quote" class="quote">
        <figcaption>
          <span class="lbl">引文</span>
          <span v-if="section" class="sec">{{ section }}</span>
          <button type="button" class="ghost small" @click="removeQuote">移除引文</button>
        </figcaption>
        <!-- 长引文在框里滚动：可聚焦，键盘也滚得动 -->
        <blockquote tabindex="0">{{ quote }}</blockquote>
        <p v-if="truncated" class="hint">选得太长，只留了前 2000 字。</p>
      </figure>

      <label class="formfield">
        说明（必填）
        <textarea
          ref="descEl"
          v-model="description"
          rows="4"
          :maxlength="DESCRIPTION_MAX"
          required
          :placeholder="TYPE_PLACEHOLDER[type]"
        />
      </label>
      <label class="formfield">
        建议的写法（选填）
        <textarea
          v-model="suggestion"
          rows="3"
          maxlength="8000"
          placeholder="知道该怎么写就直接写上，审核人会优先用它"
        />
      </label>
      <label v-if="type === 'missing'" class="formfield">
        挂在哪个目录
        <select v-model="directory">
          <option v-for="d in dirOptions" :key="d" :value="d">{{ dirLabel(d) }}</option>
        </select>
        <span v-if="noDoc" class="hint">审核人按目录分工；拿不准就选根目录，由管理员分派。</span>
        <span v-else class="hint">审核人按目录分工；选这篇所在的目录，这条就挂在这篇上。</span>
      </label>

      <div v-if="error" class="notice notice-bad" role="alert">{{ error }}</div>

      <footer class="cfoot">
        <p class="hint">提交后由能写这个目录的人审核，进度在「我的贡献」里看。</p>
        <div class="btns">
          <button type="button" class="ghost" @click="emit('close')">取消</button>
          <button type="submit" class="primary" :disabled="busy">{{ busy ? '提交中…' : '提交' }}</button>
        </div>
      </footer>
    </form>
  </dialog>
</template>

<style scoped>
/* 浮层：--surface 底、圆角 14、浮层阴影；深色下阴影里自带一圈亮边。 */
.cdlg {
  width: min(36rem, calc(100vw - 2rem));
  max-height: calc(100dvh - 2rem);
  overflow-y: auto;
  padding: 0;
  border: 0;
  border-radius: var(--r-lg);
  background: var(--surface);
  color: var(--fg);
  box-shadow: var(--shadow-lg);
}
/* ::backdrop 拿不到页面上的 CSS 变量，遮罩色写死；与 AskDialog、导航抽屉同一个色。 */
.cdlg::backdrop {
  background: rgb(20 38 56 / 0.32);
  /* 全局 dialog::backdrop 带模糊，这里保持原样不模糊。 */
  backdrop-filter: none;
}
.cform {
  display: flex;
  flex-direction: column;
  gap: 0.9rem;
  padding: 1.1rem 1.3rem 1.2rem;
}
.chead {
  display: flex;
  align-items: flex-start;
  gap: 0.75rem;
}
.ctitle {
  flex: 1;
  min-width: 0;
}
.ctitle h2 {
  margin: 0;
  font-size: 1.05rem;
}
.doc {
  margin: 0.15rem 0 0;
  color: var(--fg-dim);
  font-size: 0.84rem;
  overflow-wrap: anywhere;
}
.openlist {
  padding: 0.7rem 0.85rem;
  border-radius: var(--r);
  background: var(--bg-sunken);
}
.openlist .hint {
  margin: 0 0 0.45rem;
  color: var(--fg-mid);
}
.openlist ul {
  display: grid;
  gap: 0.35rem;
  margin: 0;
  padding: 0;
  list-style: none;
}
.openlist li {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
  font-size: 0.84rem;
}
.otext {
  min-width: 0;
  color: var(--fg-mid);
  overflow-wrap: anywhere;
}
.field {
  display: flex;
  flex-direction: column;
  gap: 0.35rem;
}
.fixedtype {
  align-self: flex-start;
}
.lbl {
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
/* 分段控件的样子：--bg-sunken 底、选中项白底 + 一圈细线。 */
.typeseg {
  display: inline-flex;
  flex-wrap: wrap;
  align-self: flex-start;
  gap: 2px;
  padding: 3px;
  border-radius: var(--r);
  background: var(--bg-sunken);
}
.segbtn {
  height: 30px;
  padding: 0 0.75rem;
  border: 0;
  border-radius: var(--r-sm);
  background: transparent;
  color: var(--fg-mid);
  font-size: 0.84rem;
  font-weight: 500;
}
.segbtn:not([aria-checked='true']):hover {
  background: transparent;
  color: var(--fg);
}
.segbtn[aria-checked='true'] {
  background: var(--surface);
  color: var(--fg);
  font-weight: 500;
  box-shadow: 0 0 0 1px var(--line);
}
.quote {
  margin: 0;
}
.quote figcaption {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.4rem;
  margin-bottom: 0.35rem;
}
.sec {
  color: var(--fg-dim);
  font-size: 0.8rem;
  overflow-wrap: anywhere;
}
.quote figcaption button {
  margin-left: auto;
}
.quote blockquote {
  max-height: 9rem;
  margin: 0;
  overflow-y: auto;
  padding: 0.55rem 0.8rem;
  border-radius: var(--r);
  background: var(--bg-sunken);
  color: var(--fg-mid);
  font-size: 0.86rem;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.quote .hint {
  margin: 0.3rem 0 0;
}
.formfield .hint {
  font-weight: 400;
}
.cfoot {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 0.6rem 1rem;
}
.cfoot .hint {
  flex: 1 1 16rem;
  margin: 0;
}
.btns {
  display: flex;
  gap: 0.5rem;
  margin-left: auto;
}

@media (min-width: 2200px) {
  .cdlg {
    width: min(40rem, calc(100vw - 2rem));
  }
}
/* 手机：铺满宽、离边 0.5rem；单选项拉到 36 高，手指点得中。 */
@media (max-width: 900px) {
  .cdlg {
    width: calc(100vw - 1rem);
    max-height: calc(100dvh - 1rem);
  }
  .cform {
    padding: 1rem;
  }
  .segbtn {
    height: 36px;
  }
}
</style>
