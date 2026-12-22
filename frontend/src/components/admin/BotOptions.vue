<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import { IDLE_MIN, TEXT_MAX, idleProblem, textLength, textProblem } from '../../lib/bots'
import type { BotForm } from '../../lib/bots'

/**
 * 机器人逐个可配的四项：上下文存库、闲置时长、帮助文案、补充提示词。
 * 详情右栏（改已有的）与「添加机器人」表单共用这一块，所以拆出来：字段在上头（草稿 / 表单）里，这里只管摆与当场校验，
 * 改了什么用 `patch` 往外说，不自己存状态——唯一的例外是闲置时长输入框里打的原文。
 *
 * 闲置时长是个文本框（数字框的上下箭头与滚轮在这里只会添乱，站里别处的数字也是文本框加 inputmode）。打到一半的
 * 「」「2.5」「3x」都不是数，往外说 NaN、同时留着原文：值不能原样回写给输入框，不然用户打的字会被重绘成「NaN」。
 * 外头把值换了（存成功丢草稿、重置）才跟着换原文。
 */
const props = defineProps<{
  value: Pick<BotForm, 'keep_context' | 'idle_minutes' | 'help_text' | 'extra_prompt'>
  /** 帮助文案留空时机器人用的默认正文，当占位符；老后端没有。 */
  helpDefault?: string
}>()
const emit = defineEmits<{ patch: [next: Partial<Pick<BotForm, 'keep_context' | 'idle_minutes' | 'help_text' | 'extra_prompt'>>] }>()

const parseIdle = (text: string): number => (/^\d+$/.test(text.trim()) ? Number(text.trim()) : Number.NaN)

const idleText = ref(Number.isNaN(props.value.idle_minutes) ? '' : String(props.value.idle_minutes))
watch(
  () => props.value.idle_minutes,
  (n) => {
    if (!Object.is(parseIdle(idleText.value), n)) idleText.value = Number.isNaN(n) ? '' : String(n)
  },
)

const idleMsg = computed(() => idleProblem(props.value.idle_minutes))
const helpMsg = computed(() => textProblem('帮助文案', props.value.help_text))
const extraMsg = computed(() => textProblem('补充提示词', props.value.extra_prompt))
const helpLen = computed(() => textLength(props.value.help_text))
const extraLen = computed(() => textLength(props.value.extra_prompt))

function onIdle(event: Event) {
  idleText.value = (event.target as HTMLInputElement).value
  emit('patch', { idle_minutes: parseIdle(idleText.value) })
}
</script>

<template>
  <dl class="opts">
    <dt>上下文</dt>
    <dd>
      <div class="switch">
        <label class="checkchip" :class="{ on: value.keep_context }">
          <input
            type="checkbox"
            :checked="value.keep_context"
            @change="emit('patch', { keep_context: ($event.target as HTMLInputElement).checked })"
          />上下文存库（加密保存，重启后接着聊）
        </label>
      </div>
      <p class="idle">
        闲置
        <input
          type="text"
          inputmode="numeric"
          name="idle-minutes"
          autocomplete="off"
          aria-label="闲置时长（分钟）"
          :value="idleText"
          :aria-invalid="idleMsg ? 'true' : undefined"
          @input="onIdle"
        />分钟算新会话<span class="dim">（{{ IDLE_MIN }} 分钟～7 天）</span>
      </p>
      <p v-if="idleMsg" class="fielderr">{{ idleMsg }}</p>
      <p class="hint">勾了之后，对话内容会加密存进知识库的数据库；取消勾选、停用或改角色都会立即删掉已存的。</p>
    </dd>

    <dt>帮助文案</dt>
    <dd>
      <textarea
        name="help-text"
        rows="5"
        aria-label="帮助文案"
        :placeholder="helpDefault"
        :value="value.help_text"
        :aria-invalid="helpMsg ? 'true' : undefined"
        @input="emit('patch', { help_text: ($event.target as HTMLTextAreaElement).value })"
      />
      <p class="foot">
        <span class="hint">末尾会自动加一句「存不存、存多久」。</span>
        <span class="count num" :class="{ over: helpLen > TEXT_MAX }">{{ helpLen }}/{{ TEXT_MAX }}</span>
      </p>
      <p v-if="helpMsg" class="fielderr">{{ helpMsg }}</p>
    </dd>

    <dt>补充提示词</dt>
    <dd>
      <textarea
        name="extra-prompt"
        rows="4"
        aria-label="补充提示词"
        :value="value.extra_prompt"
        :aria-invalid="extraMsg ? 'true' : undefined"
        @input="emit('patch', { extra_prompt: ($event.target as HTMLTextAreaElement).value })"
      />
      <p class="foot">
        <span class="hint">接在固定规则后面，冲突时以固定规则为准；从下一问起生效。</span>
        <span class="count num" :class="{ over: extraLen > TEXT_MAX }">{{ extraLen }}/{{ TEXT_MAX }}</span>
      </p>
      <p v-if="extraMsg" class="fielderr">{{ extraMsg }}</p>
    </dd>
  </dl>
</template>

<style scoped>
/* 与详情里的字段表（AdminBots 的 .kv）同一副格子：左边名字、右边内容。 */
.opts {
  display: grid;
  grid-template-columns: 6.5rem minmax(0, 1fr);
  gap: 0.9rem 1rem;
  /* 接在上一块（详情里的字段表、添加表单的开关）后面，隔一行的距离 */
  margin: 0.9rem 0 0;
}
.opts dt {
  padding-top: 0.3rem;
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.opts dd {
  min-width: 0;
  margin: 0;
}
.opts p {
  margin: 0.35rem 0 0;
}
.idle {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 0.35rem;
}
.idle input {
  width: 5.5rem;
  height: 32px;
  padding-block: 0;
  text-align: right;
}
.opts textarea {
  display: block;
  width: 100%;
  font-weight: 400;
}
.foot {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 0.2rem 1rem;
}
.count {
  margin-left: auto;
  color: var(--fg-dim);
  font-size: 0.8125rem;
}
.count.over {
  color: var(--bad);
}
.fielderr {
  color: var(--bad);
  font-size: 0.8125rem;
}

@container (max-width: 760px) {
  .opts {
    grid-template-columns: minmax(0, 1fr);
    gap: 0.3rem;
  }
  .opts dt {
    padding-top: 0.5rem;
  }
}
</style>
