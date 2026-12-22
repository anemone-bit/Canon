<script setup lang="ts">
import { computed, useAttrs } from 'vue'
import type { StyleValue } from 'vue'

import { highlightSource } from '../lib/sourceHighlight'

/**
 * 全文编辑器（行号、frontmatter 与 wikilink 着色）。提交补充页先用；知识库写回的
 * 「编辑后采纳」「待修复网页修复」也复用它，所以这里只认 modelValue / label /
 * required 与 update:modelValue，不读路由、不读 store、不假设外面是什么版面。
 *
 * 做法（不加依赖）：一层着色的「镜像」在下面撑出高度、画行号与颜色，
 * 一个文字透明的原生 textarea 严丝合缝地叠在上面接管输入。两层同字体、同字号、同行高、
 * 同左右内边距、同样软换行，所以每个字落在同一个位置；编辑器随内容长高、自己不滚动，
 * 也就不必同步滚动。输入法、撤销、拼写、浏览器查找、required 校验都还是原生 textarea 的。
 *
 * 行号写在镜像每一行的块里：一行被软换行折成两行显示时，行号只标在它的第一行。
 * 空行在镜像里什么字都没有、撑不出行高，只给它垫一个零宽空格；有字的行不垫——垫在行尾的话，
 * 恰好写满一行、或以空格结尾的行会被软换行多折出一行，底下的颜色就比上面的字多出一行。
 * 着色只换颜色、不换字重——等宽字体的粗体字宽不保证一样，换了光标就和字错开。
 *
 * 宿主要限高：给根（.editor）设 max-height + overflow-y: auto——镜像与 textarea 在同一个滚动
 * 容器里一起走，不会错位（提交补充单栏时就这么做；写回的审核台右栏也用得上）。
 */
defineOptions({ inheritAttrs: false })

const props = defineProps<{ modelValue: string; label: string; required?: boolean }>()
const emit = defineEmits<{ 'update:modelValue': [value: string] }>()

/**
 * 没声明成 prop 的属性：class / style 留在根 section 上（宿主摆版面、限高用），其余——disabled、
 * readonly、id、aria-describedby……——落到 textarea 上。宿主要在提交中锁住编辑器、给它挂说明，
 * 直接写在 <SourceEditor> 上，不必给这里加 prop（接口定死）。
 * useAttrs() 总是最新的，但不是响应式的，所以不进 computed，每次渲染现取。
 */
const attrs = useAttrs()
function rootClass() {
  return attrs.class
}
function rootStyle() {
  return attrs.style as StyleValue
}
function inputAttrs() {
  return Object.fromEntries(Object.entries(attrs).filter(([name]) => name !== 'class' && name !== 'style'))
}

const lines = computed(() => highlightSource(props.modelValue))

function onInput(event: Event) {
  emit('update:modelValue', (event.target as HTMLTextAreaElement).value)
}

/**
 * textarea 永远不该自己滚：它和镜像一样高。偶尔在镜像长高之前的那一瞬间，浏览器为了让光标
 * 可见把它滚了一下，这里拉回来，免得透明的字和底下的颜色错开一行。
 */
function pin(event: Event) {
  const el = event.target as HTMLTextAreaElement
  if (el.scrollTop || el.scrollLeft) {
    el.scrollTop = 0
    el.scrollLeft = 0
  }
}
</script>

<template>
  <section class="editor" :class="rootClass()" :style="rootStyle()">
    <header class="edhead">{{ label }}</header>
    <div class="edbody">
      <div class="mirror" aria-hidden="true">
        <!-- v-memo 的前提：每行的着色只取决于 text 与 frontmatter；着色若将来依赖上下文，要同步改这个键。 -->
        <div
          v-for="(line, i) in lines"
          :key="i"
          v-memo="[line.text, line.frontmatter]"
          class="ln"
          :class="{ fm: line.frontmatter }"
        >
          <span class="no">{{ i + 1 }}</span>
          <span class="code"><span v-for="(part, j) in line.parts" :key="j" :class="part.kind">{{ part.text }}</span><template v-if="!line.text">&#8203;</template></span>
        </div>
      </div>
      <textarea
        v-bind="inputAttrs()"
        :value="modelValue"
        :aria-label="label"
        :required="required"
        spellcheck="false"
        autocapitalize="off"
        autocomplete="off"
        @input="onInput"
        @scroll="pin"
      />
    </div>
  </section>
</template>

<style scoped>
.editor {
  border: 1px solid var(--line);
  border-radius: var(--r-card);
  background: var(--surface);
  overflow: hidden;
}
.editor:focus-within {
  border-color: var(--accent);
  box-shadow: 0 0 0 3px color-mix(in srgb, var(--accent) 18%, transparent);
}
.edhead {
  display: flex;
  align-items: center;
  height: 44px;
  padding: 0 1rem;
  border-bottom: 1px solid var(--line);
  font-size: 0.84rem;
  font-weight: 500;
}
/* 空的时候也有一块像样的编辑区（新建文档时内容为空，只剩一行约 45px）；宿主要别的高度就设
   --editor-min-h。textarea 是 inset: 0 盖满这一块的，点空白处也落得进光标。 */
.edbody {
  --gutter: 3.4rem;
  position: relative;
  min-height: var(--editor-min-h, 24rem);
}

/* 两层共用的排版：一个像素都不能差，否则光标和字错位。 */
.mirror,
.edbody textarea {
  font-family: var(--mono);
  font-size: 13px;
  font-weight: 400;
  line-height: 1.75;
  letter-spacing: 0;
  tab-size: 4;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  word-break: normal;
  /* 字形排布也得一样：body 上的 text-rendering: optimizeLegibility 会被镜像继承（开字距与连字），
     textarea 却是 auto——同一行字宽不一样，行尾就错开。两层一律关掉。 */
  text-rendering: auto;
  font-kerning: none;
  font-variant-ligatures: none;
  font-feature-settings: normal;
}

/* 右内边距不放在这一层、放在每行的 .code 上：frontmatter 那几行的浅底才铺得到编辑器右缘。
   正文的可用宽度不变，和 textarea 的 1rem 右内边距仍然对齐。 */
.mirror {
  padding: 0.5rem 0 0.9rem 0;
  color: var(--fg);
}
.ln {
  display: flex;
}
.ln.fm {
  background: var(--bg-soft);
}
.no {
  flex: none;
  width: var(--gutter);
  padding-right: 0.75rem;
  color: var(--fg-dim);
  text-align: right;
  font-variant-numeric: tabular-nums;
  user-select: none;
}
.code {
  flex: 1;
  min-width: 0;
  padding-right: 1rem;
}
.delim {
  color: var(--fg-dim);
}
.key {
  color: var(--fg-mid);
}
.link {
  color: var(--link);
}

/* 真正接管输入的 textarea：盖在镜像上、文字透明、只留光标与选区。 */
.edbody textarea {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0.5rem 1rem 0.9rem var(--gutter);
  border: 0;
  border-radius: 0;
  background: transparent;
  color: transparent;
  caret-color: var(--fg);
  resize: none;
  overflow: hidden;
}
.edbody textarea:focus {
  outline: none;
  box-shadow: none;
}
.edbody textarea::selection {
  background: color-mix(in srgb, var(--accent) 24%, transparent);
  color: transparent;
}
</style>
