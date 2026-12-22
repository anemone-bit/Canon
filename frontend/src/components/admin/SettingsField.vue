<script setup lang="ts">
import { computed, useId } from 'vue'

import { type FieldSpec, type FormState, secretPlaceholder } from '../../lib/settingsForm'
import type { SettingsGroup } from '../../types'

/**
 * 设置卡片里的一个字段（SettingsCard 的内部件）。表单状态（FormState）由卡片持有，这里直接改它的字段：
 * 它是卡片里一个 ref 的内容，不是外面传进来的东西。
 *
 * 密钥框永远是空串起头的密码框，值只留在这个输入框里，不会被画到别处。已设置的密钥旁边有「清除」：
 * 点了变「撤销」，同时清空并禁用输入框。输入框不写 type 的（普通文本）靠 base.css 的 input:where(:not([type])) 上样式。
 *
 * 角色多选（kind 'roles'）画成一排 checkchip，选项就是页面给的 roles；库里已存的角色要是不在选项里了（角色被删），
 * 也照样列出来、勾着，好让管理员取消勾选——它跟着「已存的值」走、不跟着勾选走，取消后不会从列表里消失。
 */
const props = withDefaults(
  defineProps<{ field: FieldSpec; group: SettingsGroup; form: FormState; disabled: boolean; roles?: string[] }>(),
  { roles: () => [] },
)

const id = useId()

const roleOptions = computed(() => {
  const saved = props.group.values[props.field.name]
  const gone = Array.isArray(saved) ? saved.filter((r) => !props.roles.includes(r)) : []
  return [...props.roles, ...gone]
})

function picked(role: string): boolean {
  const v = props.form.values[props.field.name]
  return Array.isArray(v) && v.includes(role)
}

function toggleClear() {
  const name = props.field.name
  const on = !props.form.cleared[name]
  props.form.cleared[name] = on
  if (on) props.form.secrets[name] = ''
}
</script>

<template>
  <div v-if="field.kind === 'bool'" class="boolfield">
    <label class="checkchip" :class="{ on: !!form.values[field.name] }">
      <input v-model="form.values[field.name]" type="checkbox" :disabled="disabled" />
      {{ field.label }}
    </label>
    <span v-if="field.hint" class="hint">{{ field.hint }}</span>
  </div>

  <!-- 不用 .formfield：它给里面所有 input 撑满宽度、定高 38px，勾选框要保持原样。 -->
  <div v-else-if="field.kind === 'roles'" class="boolfield">
    <span :id="id" class="fieldname">{{ field.label }}</span>
    <div class="rolepick" role="group" :aria-labelledby="id">
      <label v-for="r in roleOptions" :key="r" class="checkchip" :class="{ on: picked(r) }">
        <input v-model="form.values[field.name]" type="checkbox" :value="r" :disabled="disabled" />{{ r }}
      </label>
    </div>
    <span v-if="field.hint" class="hint">{{ field.hint }}</span>
  </div>

  <div v-else class="formfield">
    <label :for="id">{{ field.label }}</label>

    <select v-if="field.kind === 'select'" :id="id" v-model="form.values[field.name]" :disabled="disabled">
      <option v-for="o in field.options" :key="o.value" :value="o.value">{{ o.label }}</option>
    </select>

    <div v-else-if="field.kind === 'secret'" class="secretrow">
      <input
        :id="id"
        v-model="form.secrets[field.name]"
        type="password"
        autocomplete="new-password"
        :placeholder="secretPlaceholder(group, form, field.name)"
        :disabled="disabled || !!form.cleared[field.name]"
      />
      <button v-if="group.secrets[field.name]" type="button" class="small" :disabled="disabled" @click="toggleClear">
        {{ form.cleared[field.name] ? '撤销' : '清除' }}
      </button>
    </div>

    <input
      v-else
      :id="id"
      v-model="form.values[field.name]"
      :inputmode="field.kind === 'int' ? 'numeric' : undefined"
      autocomplete="off"
      :disabled="disabled"
    />

    <span v-if="field.hint" class="hint">{{ field.hint }}</span>
  </div>
</template>

<style scoped>
.formfield > label {
  font: inherit;
}
.boolfield {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 0.35rem;
}
.fieldname {
  color: var(--fg-mid);
  font-size: 0.8125rem;
  font-weight: 500;
}
.rolepick {
  display: flex;
  flex-wrap: wrap;
  gap: 0.5rem;
}
.secretrow {
  display: flex;
  gap: 0.5rem;
  align-items: center;
}
.secretrow input {
  flex: 1;
  min-width: 0;
}
.hint {
  font-weight: 400;
  font-size: 0.8125rem;
}
</style>
