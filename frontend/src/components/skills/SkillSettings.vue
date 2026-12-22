<script setup lang="ts">
/**
 * 设置页签（admin）：可见角色（多选；一个都不选 = 所有登录用户可见）、
 * 负责人（下拉，只列 active 账号）、下架 / 重新上架。保存只发改过的字段：负责人没动就不带 owner——
 * 否则当前负责人已被停用时，改个角色也会被后端以「不是可用账号」拒掉。
 */
import { computed, ref, watch } from 'vue'

import { ApiError, api } from '../../api'
import { useAsync } from '../../lib/useAsync'
import { useSession } from '../../stores/session'
import { useToast } from '../../stores/toast'
import type { SkillDetail } from '../../types'
import AsyncBlock from '../AsyncBlock.vue'

const props = defineProps<{ detail: SkillDetail }>()
const emit = defineEmits<{ changed: [] }>()

const toast = useToast()
const session = useSession()

const { data, loading, error, reload } = useAsync(async () => {
  const [roles, users] = await Promise.all([api.adminRoles(), api.adminUsers()])
  return {
    roles: roles.roles.map((r) => r.role),
    owners: users.users.filter((u) => u.status === 'active').map((u) => u.username),
  }
})

const roles = ref<string[]>([...props.detail.roles])
const owner = ref(props.detail.owner)
watch(
  () => props.detail,
  (d) => {
    roles.value = [...d.roles]
    owner.value = d.owner
  },
)

/** 角色已被删掉但技能上还记着的，也列出来，免得保存时悄悄丢掉。 */
const roleOptions = computed(() => {
  const all = data.value?.roles ?? []
  return [...all, ...props.detail.roles.filter((r) => !all.includes(r))]
})
/** 当前负责人即便不在 active 里也要有一项，否则下拉会显示成空。 */
const ownerOptions = computed(() => {
  const all = data.value?.owners ?? []
  return all.includes(props.detail.owner) ? all : [props.detail.owner, ...all]
})

const rolesChanged = computed(
  () => roles.value.length !== props.detail.roles.length || roles.value.some((r) => !props.detail.roles.includes(r)),
)
const ownerChanged = computed(() => owner.value !== props.detail.owner)
const dirty = computed(() => rolesChanged.value || ownerChanged.value)

const busy = ref(false)
const problem = ref('')

async function apply(body: { roles?: string[]; owner?: string; status?: 'active' | 'archived' }, done: string) {
  if (busy.value) return
  busy.value = true
  problem.value = ''
  try {
    await api.updateSkill(props.detail.name, body)
    toast.push(done, 'ok')
    void session.refresh()
    emit('changed')
  } catch (err) {
    problem.value = err instanceof ApiError || err instanceof Error ? err.message : '操作失败'
  } finally {
    busy.value = false
  }
}

function save() {
  if (!dirty.value) return
  void apply(
    {
      ...(rolesChanged.value ? { roles: [...roles.value] } : {}),
      ...(ownerChanged.value ? { owner: owner.value } : {}),
    },
    '设置已保存。',
  )
}
</script>

<template>
  <AsyncBlock :loading="loading && !data" :error="error" width="none" @retry="reload">
    <div class="settings">
      <section class="block">
        <h3>可见角色</h3>
        <div class="roles">
          <label v-for="r in roleOptions" :key="r" class="role" data-testid="role-option">
            <input v-model="roles" type="checkbox" :value="r" />{{ r }}
          </label>
        </div>
        <p v-if="!roles.length" class="hint">一个都不选：所有登录用户都看得见这个技能。</p>
        <p v-else class="hint">只有勾选的角色、负责人和 admin 看得见这个技能。</p>
      </section>

      <section class="block">
        <h3>负责人</h3>
        <select v-model="owner" aria-label="负责人">
          <option v-for="u in ownerOptions" :key="u" :value="u">{{ u }}</option>
        </select>
      </section>

      <p v-if="problem" class="notice notice-bad" role="alert">{{ problem }}</p>
      <div class="actions">
        <button type="button" class="primary" :disabled="busy || !dirty" @click="save">保存</button>
      </div>

      <section class="block danger-zone">
        <h3>{{ detail.status === 'archived' ? '已下架' : '下架' }}</h3>
        <p class="hint">
          {{
            detail.status === 'archived'
              ? '这个技能已下架：不出现在列表里、不能再装；装了的人会看到「已下架」。'
              : '下架后不再出现在列表里、不能再装；已经装了的人会看到「已下架」。可以随时重新上架。'
          }}
        </p>
        <button
          v-if="detail.status === 'archived'"
          type="button"
          :disabled="busy"
          @click="apply({ status: 'active' }, '已重新上架。')"
        >
          重新上架
        </button>
        <button v-else type="button" class="danger" :disabled="busy" @click="apply({ status: 'archived' }, '已下架。')">
          下架
        </button>
      </section>
    </div>
  </AsyncBlock>
</template>

<style scoped>
.settings {
  display: grid;
  gap: 1.4rem;
  max-width: 40rem;
}
h3 {
  margin: 0 0 0.5rem;
  font-size: 0.95rem;
  font-weight: 500;
}
.roles {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem 1.2rem;
}
.role {
  display: inline-flex;
  align-items: center;
  gap: 0.35rem;
  font-size: 0.9rem;
}
.hint {
  margin: 0.5rem 0;
  color: var(--fg-dim);
  font-size: 0.8rem;
}
.danger-zone {
  padding-top: 1.2rem;
  border-top: 1px solid var(--line);
}
.actions {
  display: flex;
  gap: 0.6rem;
}
</style>
