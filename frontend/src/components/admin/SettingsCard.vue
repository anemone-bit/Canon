<script setup lang="ts">
import { computed, ref, watch } from 'vue'

import AskDialog from '../AskDialog.vue'
import LarkLoginInfo from './LarkLoginInfo.vue'
import SettingsField from './SettingsField.vue'
import { ApiError, api } from '../../api'
import {
  type FieldSpec,
  type FormState,
  type GroupSpec,
  canSave,
  destinationNotice,
  initialForm,
  plainHttp,
  saveLabel,
  sourceBadge,
  testFailureText,
  toBody,
} from '../../lib/settingsForm'
import { useToast } from '../../stores/toast'
import type { SettingsGroup, SettingsPayload, SettingsTestOk } from '../../types'

/**
 * 「系统设置」页的一张卡片：一组设置的表单、测试、保存、恢复。
 *
 * 表单状态在这里，纯逻辑（要不要禁用、请求体长什么样、来源标记写什么）在 lib/settingsForm.ts。
 * 卡片自己留一份「当前这一组」：保存或恢复成功后按后端返回的新样子重置表单（密钥框清空、按钮回到禁用），
 * 同时 emit saved 让页面把这一组换掉——页面换了之后 props.group 变成同一个对象，再重置一次无妨。
 *
 * 三个按钮任何一个在进行中（含「等确认」），另外两个也禁用，函数入口再挡一道，不发第二个请求。
 * 测试的结果在表单被改之后就不算数了：清掉；回来得晚的那一个丢掉。
 *
 * 「Lark 登录」那一张多两样东西，都由页面从 GET 的结果里转交：`roles` 是角色多选字段的选项，
 * `larkLogin` 是字段上方信息块（回调地址、生效与否……）的数据；后端没给就不画信息块、勾选框列表为空。
 */
const props = defineProps<{
  group: SettingsGroup
  spec: GroupSpec
  readOnly: boolean
  roles?: string[]
  larkLogin?: SettingsPayload['lark_login']
}>()
const emit = defineEmits<{ saved: [group: SettingsGroup] }>()

const toast = useToast()
const ask = ref<InstanceType<typeof AskDialog> | null>(null)

const current = ref<SettingsGroup>(props.group)
const form = ref<FormState>(initialForm(props.spec, props.group))

const busy = ref<'' | 'test' | 'save' | 'reset'>('')
/** 确认框开着的时候（它是模态的，点不到别的，但函数入口不靠这个）。 */
const asking = ref(false)
const locked = computed(() => busy.value !== '' || asking.value)

const testResult = ref<{ ok: boolean; text: string } | null>(null)
const actionError = ref('')

/** 表单改了几次：测试发出去时记一个，回来时对不上就丢。 */
let epoch = 0
watch(
  form,
  () => {
    epoch++
    testResult.value = null
    actionError.value = ''
  },
  { deep: true },
)

watch(
  () => props.group,
  (g) => {
    current.value = g
    form.value = initialForm(props.spec, g)
  },
)

const badge = computed(() => sourceBadge(current.value))
const notice = computed(() => destinationNotice(props.spec, current.value, form.value))
const showEnvNote = computed(() => current.value.source === 'db' && current.value.env_present)
const showPlain = computed(() => props.spec.key === 'llm' && plainHttp(form.value))
const saveEnabled = computed(() => canSave(props.spec, current.value, form.value, props.readOnly))

const mainFields = computed(() => props.spec.fields.filter((f) => !f.advanced))
const advFields = computed(() => props.spec.fields.filter((f) => f.advanced))

function advValue(f: FieldSpec): string {
  const v = form.value.values[f.name]
  // 上下文窗口 0 = 关
  if (f.name === 'context_tokens' && String(v ?? '').trim() === '0') return '关'
  if (f.kind === 'bool') return v ? '开' : '关'
  // 空着的文本框（限定企业）写「未填」，别让摘要里留一个空洞
  if (f.kind === 'text' && String(v ?? '').trim() === '') return '未填'
  return String(v ?? '')
}
const advSummary = computed(() => advFields.value.map((f) => `${f.label} ${advValue(f)}`).join(' · '))

function okText(r: SettingsTestOk): string {
  // 「检查应用」什么都没发出去，只是拿 App ID / Secret 换了一次令牌
  if (props.spec.key === 'lark_login') return 'App ID 与 App Secret 对得上'
  if (props.spec.key !== 'llm') return '已发出，去 Lark 里看一眼'
  return ['连接正常', r.model, r.ms !== undefined ? `${r.ms} 毫秒` : ''].filter(Boolean).join(' · ')
}

async function runTest() {
  if (locked.value || notice.value !== null) return
  busy.value = 'test'
  testResult.value = null
  actionError.value = ''
  const mine = epoch
  try {
    const r = await api.testSettings(props.spec.key, toBody(props.spec, form.value))
    if (mine === epoch) testResult.value = { ok: true, text: okText(r) }
  } catch (err) {
    if (mine === epoch) testResult.value = { ok: false, text: testFailureText(err instanceof ApiError ? err.detail : null) }
  } finally {
    busy.value = ''
  }
}

/** 保存或恢复成功后：这一组换成后端返回的，表单按它重置，再告诉页面。 */
function adopt(saved: SettingsGroup, message: string) {
  current.value = saved
  form.value = initialForm(props.spec, saved)
  toast.push(message, 'ok')
  emit('saved', saved)
}

async function confirmAsk(options: Parameters<InstanceType<typeof AskDialog>['ask']>[0]): Promise<boolean> {
  asking.value = true
  try {
    return (await ask.value?.ask(options)) === true
  } finally {
    asking.value = false
  }
}

async function save() {
  if (locked.value || !saveEnabled.value) return
  if (current.value.source !== 'db') {
    const ok = await confirmAsk({
      title: '保存到后台？',
      message: '保存后这一组由后台说了算，部署配置里的不再生效；可以随时恢复。',
    })
    if (!ok) return
  }
  busy.value = 'save'
  actionError.value = ''
  try {
    adopt(await api.saveSettings(props.spec.key, toBody(props.spec, form.value)), '已保存，立即生效')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err.message : '保存失败'
  } finally {
    busy.value = ''
  }
}

async function reset() {
  if (locked.value) return
  // 没有密钥字段的组（机器人问答、通知选项、其它）不提「密钥会删掉」：它们本来就没有
  const hasSecret = props.spec.fields.some((f) => f.kind === 'secret')
  const ok = await confirmAsk({
    title: '恢复为部署配置？',
    message: hasSecret ? '这一组会回到环境变量里那份，后台存的密钥会删掉。' : '这一组会回到环境变量里那份。',
    danger: true,
  })
  if (!ok) return
  busy.value = 'reset'
  actionError.value = ''
  try {
    adopt(await api.resetSettings(props.spec.key), '已恢复为部署配置')
  } catch (err) {
    actionError.value = err instanceof ApiError ? err.message : '恢复失败'
  } finally {
    busy.value = ''
  }
}
</script>

<template>
  <section class="formcard" :aria-label="spec.label">
    <header class="cardhead">
      <h2>{{ spec.label }}</h2>
      <span class="badge" :class="`badge-${badge.tone}`">{{ badge.text }}</span>
    </header>

    <LarkLoginInfo v-if="spec.key === 'lark_login' && larkLogin" :info="larkLogin" />

    <div class="formgrid one">
      <SettingsField
        v-for="f in mainFields"
        :key="f.name"
        :field="f"
        :group="current"
        :form="form"
        :disabled="readOnly"
        :roles="roles"
      />
    </div>

    <details v-if="advFields.length" class="adv">
      <summary>高级（{{ advSummary }}）</summary>
      <div class="formgrid one">
        <SettingsField
          v-for="f in advFields"
          :key="f.name"
          :field="f"
          :group="current"
          :form="form"
          :disabled="readOnly"
          :roles="roles"
        />
      </div>
    </details>

    <div class="cardnotes">
      <p v-if="current.state === 'unreadable'" class="notice notice-bad" role="alert">
        后台存的密钥读不出来（主密钥变了或没配）。这一组现在按没配处理：<template v-if="readOnly">可以恢复为部署配置；要重填密钥，先在部署里配好 <code>CANON_SECRET_KEY</code>。</template><template v-else>重新填写密钥后保存，或恢复为部署配置。</template>
      </p>
      <p v-if="showEnvNote" class="notice">部署配置里也有一份，当前未使用。</p>
      <p v-if="notice" class="notice notice-warn destnote">{{ notice }}</p>
      <p v-if="showPlain" class="notice notice-warn">这个地址是明文传输（http），API key 会不加密地发出去。</p>
      <p v-if="testResult" class="notice testresult" :class="testResult.ok ? 'notice-ok' : 'notice-bad'" role="status">
        {{ testResult.text }}
      </p>
      <p v-if="actionError" class="notice notice-bad" role="alert">{{ actionError }}</p>
    </div>

    <!-- 只读（没配主密钥）时只剩「恢复为部署配置」：删行不需要主密钥，读不出来的组要靠它出来。 -->
    <div v-if="!readOnly || current.source === 'db'" class="formfoot">
      <!-- 检查应用只验 App ID / Secret；重定向地址登记没登记，服务端看不见，写在按钮旁边免得误会 -->
      <p v-if="!readOnly && spec.key === 'lark_login'" class="hint">重定向地址有没有登记，这里测不出来</p>
      <div class="btns">
        <button
          v-if="!readOnly && spec.testLabel"
          type="button"
          title="用表单里现在的值试一次，不保存"
          :disabled="locked || notice !== null"
          @click="runTest"
        >
          {{ busy === 'test' ? '测试中…' : spec.testLabel }}
        </button>
        <button v-if="!readOnly" type="button" class="primary" :disabled="locked || !saveEnabled" @click="save">
          {{ busy === 'save' ? '保存中…' : saveLabel(current) }}
        </button>
        <button v-if="current.source === 'db'" type="button" :disabled="locked" @click="reset">
          恢复为部署配置
        </button>
      </div>
    </div>

    <AskDialog ref="ask" />
  </section>
</template>

<style scoped>
.cardhead {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 0.75rem;
  margin: 0 0 0.9rem;
}
.cardhead h2 {
  margin: 0;
  font-size: 0.94rem;
}
/* 一行一个字段：base.css 的 .formgrid 默认三列、.cols-2 两列，没有单列的变体。 */
.formgrid.one {
  grid-template-columns: minmax(0, 1fr);
}
.adv {
  margin-top: 0.9rem;
}
.adv > summary {
  cursor: pointer;
  color: var(--fg-mid);
  font-size: 0.875rem;
  margin-bottom: 0.7rem;
}
.cardnotes .notice {
  margin: 0.9rem 0 0;
}
.btns {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
  margin-left: auto;
}
</style>
