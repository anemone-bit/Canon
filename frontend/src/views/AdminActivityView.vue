<script setup lang="ts">
import { computed, reactive, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'

import UnderlineTabs from '../components/UnderlineTabs.vue'
import AuditLog from '../components/admin/AuditLog.vue'
import UsageBoard from '../components/admin/UsageBoard.vue'
import { tabId } from '../lib/tablist'

/**
 * 使用与审计：「使用概况」「审计流水」两个页签，
 * 结构照访问管理（下划线页签、面板配对、v-show 常驻）。
 *
 * 页签就是地址栏的 ?tab=audit（使用概况是默认，不写）：`tab` 直接从 route.query 算出来，只有一个事实来源。
 * 切页签用 router.replace 改它——不能像访问管理那样绕过 vue-router 直接改历史：人员表里点人名是一次真导航
 * （/admin/activity?tab=audit&actor=…），要是路由里还留着上一次的 query，再点同一个人会被当成「没动」，
 * 页签就切不过去。这一页的页签条在页面顶上，切换时本来就在顶部，router.replace 带的回到顶部与关侧栏抽屉不碍事。
 *
 * 两页都常驻（切走再切回来不重拉、不丢筛选与展开的行），但第一次点到才挂载——默认页签不为审计白拉两条请求。
 */
type Tab = 'usage' | 'audit'

const route = useRoute()
const router = useRouter()
/** 记下本页路径：路由离开本页时 query 会先变成别页的，那一轮不能当成「换页签」。 */
const here = route.path

const tab = computed<Tab>(() => (route.query.tab === 'audit' ? 'audit' : 'usage'))
const visited = reactive({ usage: tab.value === 'usage', audit: tab.value === 'audit' })
watch(tab, (t) => {
  if (route.path === here) visited[t] = true
})

const tabs = [
  { value: 'usage', label: '使用概况' },
  { value: 'audit', label: '审计流水' },
]

function pick(value: string) {
  const query: Record<string, string> = value === 'audit' ? { tab: 'audit' } : {}
  // 其余的键（审计流水的筛选）原样留着：切走再切回来，地址栏与页面是同一个筛选。
  for (const [k, v] of Object.entries(route.query)) {
    if (k !== 'tab' && typeof v === 'string') query[k] = v
  }
  void router.replace({ path: route.path, query })
}
</script>

<template>
  <div class="adminpage">
    <h1>使用与审计</h1>
    <UnderlineTabs
      :options="tabs"
      :model-value="tab"
      label="使用与审计"
      panel="activity-panel"
      @update:model-value="pick"
    />

    <!-- 页签配对的面板：两页都在里面、按页签 v-show。 -->
    <div id="activity-panel" role="tabpanel" :aria-labelledby="tabId('activity-panel', tab)">
      <UsageBoard v-if="visited.usage" v-show="tab === 'usage'" class="usagepane" />
      <AuditLog v-if="visited.audit" v-show="tab === 'audit'" class="auditpane" />
    </div>
  </div>
</template>

<style scoped>
/* 列表页 ≤ 1100px，宽屏上居中（与访问管理一致）。 */
.adminpage {
  max-width: 1100px;
  margin-inline: auto;
}
/* 超宽屏（≥2200px）版心跟着放宽。 */
@media (min-width: 2200px) {
  .adminpage {
    max-width: 1380px;
  }
}
.adminpage > h1 {
  margin-bottom: 0.9rem;
}
</style>
