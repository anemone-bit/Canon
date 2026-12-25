import { createApp } from 'vue'
import { createPinia } from 'pinia'

import App from './App.vue'
import BootError from './components/BootError.vue'
import { router } from './router'
import { setUnauthorizedHandler } from './api'
import { reloadOnStaleChunk } from './lib/staleChunk'
import { handleUnauthorized } from './lib/unauthorized'
import { forgetOnSwitch, forgetUser } from './stores/forgetUser'
import { useTheme } from './stores/theme'
import { useToast } from './stores/toast'

// 字体都从 npm 打进 bundle，不走公网：拉丁字母与数字用 Figtree，中文用思源黑体（Noto Sans SC），代码用
// JetBrains Mono。中文字体按 unicode-range 切成约一百个小文件，浏览器只下页面上用到的那几个。
import '@fontsource-variable/figtree'
import '@fontsource-variable/noto-sans-sc'
import '@fontsource/jetbrains-mono/latin-400.css'
import './styles/base.css'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)

// 外观（跟随系统 / 浅色 / 深色）一启动就接管：登录页没有外观开关，也要跟着系统、跟着别的标签页切。
useTheme(pinia)

// 会话过期时（比如管理员把号停了）任何一个请求都会回 401——统一踢回登录页，
// 而不是让每个页面自己去处理。
setUnauthorizedHandler(() => handleUnauthorized(router, () => forgetUser(pinia)))
forgetOnSwitch(pinia)

reloadOnStaleChunk(router, (text) => useToast(pinia).push(text, 'bad'))

app.use(router)

// 等路由守卫解析完第一条路由再挂载：否则首帧会先按「未知路由」渲染出应用外壳，
// 侧栏立刻去打 /api/nav，未登录时白白抛一个 401。
// 第一条路由没走通（多半是会话请求失败）就没有页面可画：说一句、给一颗重试，别留一张白纸。
void router.isReady().then(
  () => app.mount('#app'),
  () => createApp(BootError).mount('#app'),
)
