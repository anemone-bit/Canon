<script setup lang="ts">
/**
 * 上传技能。两步，同一页：
 *
 * 1. 拖放区：一个 .zip，或一个文件夹（选择 / 拖进来，目录递归读）。文件夹先剔掉 .venv、node_modules
 *    之类（拖进来的目录读取时就剪掉、不下去读；选择文件夹的走 folderPayload），上传的只是剩下的，传上去就是一份草稿；`?draft=<id>` 进来则直接到第 2 步继续填。
 * 2. 预检结果（保留多少文件、剥掉了什么、扫描命中）+ 解析出的安装卡 + 表单。提交时统一存一次（updateSkillDraft）
 *    再提交（submitSkillDraft）；扫描有命中必须勾「我逐条看过了」才能提交。
 *
 * 路由：`/skills/upload`（新技能）与 `/skills/:name/upload`（传新版本，表单带 `for=<name>`）。
 * 页面上一直有「丢弃草稿」。422 的 problems 逐条列出来，不跳走。
 */
import { computed, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import { NotFound, api } from '../api'
import SkillCardView from '../components/skills/SkillCardView.vue'
import SkillFindings from '../components/skills/SkillFindings.vue'
import { UPLOAD_SKIP_DIRS, formatSize } from '../lib/skills'
import {
  buildUploadForm,
  pickedFromInput,
  problemsOf,
  readEntryTree,
  splitLines,
  splitWords,
  uploadProblems,
} from '../lib/skillUpload'
import type { FsEntryLike, UploadSource } from '../lib/skillUpload'
import { useSession } from '../stores/session'
import { useToast } from '../stores/toast'
import type { SkillDraft } from '../types'

const MAX_CHANGES = 500

const route = useRoute()
const router = useRouter()
const store = useSession()
const toast = useToast()

/** 传新版本的技能名（`/skills/:name/upload`）；新技能是 null。 */
const forName = computed(() => (typeof route.params.name === 'string' && route.params.name ? route.params.name : null))
const isAdmin = computed(() => store.session?.is_admin === true)

const draft = ref<SkillDraft | null>(null)
const busy = ref(false)
/** 正在读拖进来的目录（可能很慢）：这期间拖放区同样占着，不接第二次。 */
const reading = ref(false)
const locked = computed(() => busy.value || reading.value)
const dragging = ref(false)
const problems = ref<string[]>([])
const skipped = ref(0)

// ── 第 1 步 ──
const zipInput = ref<HTMLInputElement | null>(null)
const folderInput = ref<HTMLInputElement | null>(null)

/** pruned：读目录时就剪掉的目录个数（拖进来的目录才有），和 folderPayload 滤掉的文件合起来是「跳过」的项数。 */
async function start(source: UploadSource, pruned = 0) {
  const { form, kept, skipped: n } = buildUploadForm(source, forName.value)
  skipped.value = n + pruned
  if (!kept) {
    problems.value = ['没有可上传的文件（缓存 / 依赖目录已被跳过）。']
    return
  }
  busy.value = true
  problems.value = []
  try {
    const created = await api.uploadSkill(form)
    open(created)
    await router.replace({ path: route.path, query: { ...route.query, draft: String(created.id) } })
  } catch (err) {
    problems.value = uploadProblems(err)
  } finally {
    busy.value = false
  }
}

function onZip(e: Event) {
  const input = e.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (file && !locked.value) void start({ zip: file })
}

function onFolder(e: Event) {
  const input = e.target as HTMLInputElement
  const files = pickedFromInput(input.files ?? [])
  input.value = ''
  if (files.length && !locked.value) void start({ folder: files })
}

async function onDrop(e: DragEvent) {
  dragging.value = false
  const dt = e.dataTransfer
  if (!dt || locked.value) return
  // webkitGetAsEntry 只在事件处理期间有效：先同步把条目都取出来，再 await。
  const entries = Array.from(dt.items ?? [])
    .map((i) => i.webkitGetAsEntry?.() as FsEntryLike | null | undefined)
    .filter((x): x is FsEntryLike => !!x)
  const zipFile = entries.length ? null : Array.from(dt.files ?? []).find((f) => /\.zip$/i.test(f.name))
  const only = entries[0]
  const onlyIsFile = entries.length === 1 && only.isFile
  if (zipFile) return void start({ zip: zipFile })
  if (!entries.length || (onlyIsFile && !/\.zip$/i.test(only.name))) {
    problems.value = ['请拖一个 .zip，或者一个技能文件夹。']
    return
  }
  reading.value = true
  problems.value = []
  let source: UploadSource
  let pruned = 0
  try {
    const { files, skipped: n } = await readEntryTree(entries, { skipDirs: UPLOAD_SKIP_DIRS })
    pruned = n
    source = onlyIsFile ? { zip: files[0].file } : { folder: files }
  } catch {
    problems.value = ['读不了拖进来的文件夹，换成选择文件夹或传 zip 试试。']
    return
  } finally {
    reading.value = false
  }
  void start(source, pruned)
}

// ── 第 2 步 ──
const version = ref('')
const changes = ref('')
const requiresText = ref('')
const setup = ref('')
const check = ref('')
const todoText = ref('')
const recsText = ref('')
const needsCanon = ref(false)
const roles = ref<string[]>([])
const ack = ref(false)
const allRoles = ref<string[]>([])
let rolesLoaded = false

/** 草稿到手：表单按它预填（版本号用 card.version，空时用后端建议的）。 */
function open(d: SkillDraft) {
  draft.value = d
  version.value = d.card.version || d.suggested_version
  changes.value = d.card.changes
  requiresText.value = d.card.requires.join('\n')
  setup.value = d.card.setup
  check.value = d.card.check
  todoText.value = d.card.user_todo.join('\n')
  recsText.value = d.card.recommends.join(', ')
  needsCanon.value = d.card.needs_canon
  roles.value = [...d.roles]
  ack.value = d.findings_ack
  problems.value = []
  if (isAdmin.value && !rolesLoaded) {
    rolesLoaded = true
    api
      .adminRoles()
      .then((r) => (allRoles.value = r.roles.map((x) => x.role)))
      .catch(() => (rolesLoaded = false))
  }
}

/** 角色已被删掉但技能上还记着的，也列出来，免得提交时悄悄丢掉。 */
const roleOptions = computed(() => [...allRoles.value, ...(draft.value?.roles ?? []).filter((r) => !allRoles.value.includes(r))])

const changesLength = computed(() => Array.from(changes.value).length)
const blocked = computed(() => {
  const d = draft.value
  if (!d || busy.value) return true
  if (d.findings.length > 0 && !ack.value) return true
  return !version.value.trim() || !changes.value.trim() || changesLength.value > MAX_CHANGES
})

async function submit() {
  const d = draft.value
  if (!d || blocked.value) return
  busy.value = true
  problems.value = []
  try {
    draft.value = await api.updateSkillDraft(d.id, {
      version: version.value.trim(),
      card: {
        changes: changes.value.trim(),
        needs_canon: needsCanon.value,
        requires: splitLines(requiresText.value),
        setup: setup.value,
        check: check.value,
        user_todo: splitLines(todoText.value),
        recommends: splitWords(recsText.value),
      },
      findings_ack: ack.value,
      ...(isAdmin.value ? { roles: [...roles.value] } : {}),
    })
    const done = await api.submitSkillDraft(d.id)
    void store.refresh()
    if (done.status === 'listed') {
      toast.push('已上架。', 'ok')
      await router.push(`/skills/${encodeURIComponent(done.skill)}`)
    } else {
      toast.push('已提交，等管理员审。', 'ok')
      await router.push({ path: '/skills', query: { tab: 'mine' } })
    }
  } catch (err) {
    problems.value = problemsOf(err)
  } finally {
    busy.value = false
  }
}

async function discard() {
  const d = draft.value
  if (!d || busy.value) return
  busy.value = true
  problems.value = []
  try {
    await api.discardSkillDraft(d.id)
    await router.push({ path: '/skills', query: { tab: 'mine' } })
  } catch (err) {
    problems.value = problemsOf(err)
  } finally {
    busy.value = false
  }
}

// `?draft=<id>`：继续填一份已有的草稿（自己刚上传完把 id 写进地址栏时已经在手里，不重取）。
watch(
  () => route.query.draft,
  async (raw) => {
    const id = Number(Array.isArray(raw) ? raw[0] : raw)
    if (!raw || !Number.isInteger(id) || id === draft.value?.id) return
    busy.value = true
    try {
      open(await api.skillDraft(id))
    } catch (err) {
      draft.value = null
      problems.value = [err instanceof NotFound ? '草稿不存在或已过期，重新上传一份。' : problemsOf(err)[0]]
    } finally {
      busy.value = false
    }
  },
  { immediate: true },
)
</script>

<template>
  <div class="mdpage skillupload">
    <h1>{{ forName ? `传新版本：${forName}` : '上传技能' }}</h1>

    <!-- 第 1 步：拖放区 -->
    <template v-if="!draft">
      <div
        class="dropzone"
        :class="{ over: dragging, busy: locked }"
        data-testid="dropzone"
        @dragover.prevent="dragging = !locked"
        @dragleave="dragging = false"
        @drop.prevent="onDrop"
      >
        <p class="big">{{ reading ? '读取文件夹中……' : busy ? '上传中……' : '把 .zip 或技能文件夹拖到这里' }}</p>
        <p class="picks">
          <button type="button" :disabled="locked" @click="zipInput?.click()">选择 zip</button>
          <button type="button" :disabled="locked" @click="folderInput?.click()">选择文件夹</button>
        </p>
        <input
          ref="zipInput"
          type="file"
          accept=".zip,application/zip"
          hidden
          data-testid="zip-input"
          :disabled="locked"
          @change="onZip"
        />
        <input
          ref="folderInput"
          type="file"
          webkitdirectory
          multiple
          hidden
          data-testid="folder-input"
          :disabled="locked"
          @change="onFolder"
        />
      </div>
      <p class="tip">
        推荐在技能目录里跑 <code class="mono">git archive -o &lt;name&gt;.zip HEAD</code>
        再传 zip：按 .gitignore 排除、不带 .git、不带没提交的改动。
      </p>
      <p v-if="skipped > 0" class="notice notice-warn">
        已跳过 {{ skipped }} 个缓存 / 依赖目录或文件（.venv、node_modules 等）
      </p>
      <div v-if="problems.length" class="notice notice-bad" role="alert">
        <ul class="plain">
          <li v-for="(p, i) in problems" :key="i">{{ p }}</li>
        </ul>
      </div>
    </template>

    <!-- 第 2 步：预检 + 表单 -->
    <template v-else>
      <p class="which">
        <span class="mono">{{ draft.skill }}</span>
        <span class="badge badge-unknown">{{ draft.is_new_skill ? '新技能' : '新版本' }}</span>
      </p>

      <section class="block">
        <h2>预检</h2>
        <p class="kept">保留 {{ draft.files.length }} 个文件，共 {{ formatSize(draft.total_bytes) }}</p>
        <p v-if="skipped > 0" class="notice notice-warn">
          已跳过 {{ skipped }} 个缓存 / 依赖目录或文件（.venv、node_modules 等）
        </p>
        <SkillFindings :findings="draft.findings" :stripped="draft.stripped" />
        <label v-if="draft.findings.length" class="ack" data-testid="ack">
          <input v-model="ack" type="checkbox" />我逐条看过了，这些都不是真实凭据
        </label>
      </section>

      <section class="block">
        <h2>解析出的安装卡</h2>
        <SkillCardView :card="draft.card" />
      </section>

      <form class="formcard" @submit.prevent>
        <h2>这一版的信息</h2>
        <div class="fields">
          <label class="formfield version">
            版本号
            <input v-model="version" data-testid="version" placeholder="如 1.2.0" autocomplete="off" />
          </label>

          <label class="formfield">
            <span class="lbl">
              这一版改了什么（必填）
              <span
                class="num count"
                :class="{ bad: changesLength > MAX_CHANGES }"
                data-testid="changes-count"
                >{{ changesLength }}/{{ MAX_CHANGES }}</span
              >
            </span>
            <textarea v-model="changes" data-testid="changes" rows="3" />
          </label>

          <label class="formfield">
            依赖（每行一条）
            <textarea v-model="requiresText" data-testid="requires" rows="3" placeholder="如 python>=3.10" />
          </label>
          <label class="formfield">
            装后步骤
            <textarea v-model="setup" data-testid="setup" rows="3" />
          </label>
          <label class="formfield">
            自检
            <textarea v-model="check" data-testid="check" rows="2" placeholder="一条能跑的命令，如 python bin/x.py" />
          </label>
          <label class="formfield">
            要用户自己做的（每行一条）
            <textarea v-model="todoText" data-testid="user-todo" rows="3" />
          </label>
          <label class="formfield">
            建议同时装（逗号或空格分隔）
            <input v-model="recsText" data-testid="recommends" placeholder="多个用逗号隔开" autocomplete="off" />
          </label>
          <label class="check">
            <input v-model="needsCanon" type="checkbox" data-testid="needs-canon" />需要 canon
          </label>

          <fieldset v-if="isAdmin" class="roles">
            <legend>可见角色</legend>
            <label v-for="r in roleOptions" :key="r" class="check" data-testid="role-option">
              <input v-model="roles" type="checkbox" :value="r" />{{ r }}
            </label>
            <p class="hint">一个都不选：所有登录用户都看得见这个技能。</p>
          </fieldset>
        </div>

        <div v-if="problems.length" class="notice notice-bad" role="alert">
          <ul class="plain">
            <li v-for="(p, i) in problems" :key="i">{{ p }}</li>
          </ul>
        </div>
        <div class="formfoot">
          <button type="button" class="danger" :disabled="busy" @click="discard">丢弃草稿</button>
          <button type="button" class="primary" :disabled="blocked" @click="submit">提交</button>
        </div>
      </form>
    </template>
  </div>
</template>

<style scoped>
.dropzone {
  display: grid;
  justify-items: center;
  gap: 0.8rem;
  margin-top: 1rem;
  padding: 2.4rem 1rem;
  border: 2px dashed var(--line-strong);
  border-radius: var(--r-card);
  background: var(--bg-soft);
  text-align: center;
}
.dropzone.over {
  border-color: var(--accent, var(--fg-mid));
  background: var(--surface);
}
.dropzone.busy {
  opacity: 0.7;
}
.big {
  margin: 0;
  font-size: 1.05rem;
}
.picks {
  display: flex;
  gap: 0.6rem;
  margin: 0;
}
.tip {
  margin: 0.8rem 0;
  color: var(--fg-mid);
  font-size: 0.875rem;
}
.notice {
  margin: 0.6rem 0;
}
.which {
  display: flex;
  align-items: center;
  gap: 0.6rem;
  margin: 0 0 0.4rem;
}
.block {
  display: grid;
  gap: 0.8rem;
  margin-top: 1.4rem;
}
.block h2 {
  margin: 0;
  font-size: 1.05rem;
}
.kept {
  margin: 0;
}
.ack,
.check {
  display: inline-flex;
  align-items: center;
  gap: 0.4rem;
  font-size: 0.9rem;
}
.ack {
  font-weight: 500;
}
.formcard {
  margin-top: 1.6rem;
}
.fields {
  display: grid;
  gap: 0.9rem;
}
.lbl {
  display: flex;
  justify-content: space-between;
  gap: 1rem;
}
.count {
  color: var(--fg-dim);
  font-weight: 400;
}
.count.bad {
  color: var(--bad);
  font-weight: 500;
}
.version {
  max-width: 14rem;
}
.roles {
  display: flex;
  flex-wrap: wrap;
  gap: 0.4rem 1.2rem;
  margin: 0;
  padding: 0;
  border: 0;
}
.roles legend {
  margin-bottom: 0.4rem;
  font-size: 0.8125rem;
  font-weight: 500;
  color: var(--fg-mid);
}
.roles .hint {
  flex-basis: 100%;
  margin: 0;
}
.formfoot .danger {
  margin-right: auto;
}
</style>
