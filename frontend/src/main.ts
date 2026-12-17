import { createPinia } from 'pinia'
import { createApp } from 'vue'

import { onUnauthorized } from './api/client'
import App from './App.vue'
import router from './router'
import { useAuthStore } from './stores/auth'
import { useThemeStore } from './stores/theme'
import './styles.css'

const app = createApp(App)
const pinia = createPinia()
app.use(pinia)
app.use(router)

useThemeStore(pinia).init()

// 启动即注入用户保存的「大号字」偏好，避免不进设置页时刷新回退
if (typeof localStorage !== 'undefined' && localStorage.getItem('keeper-font-size') === 'large') {
  document.documentElement.style.fontSize = '17px'
}

// 会话过期（401）统一回登录页。注册放在这里而不是 client.ts 里 import router：
// client 是最底层，反过来依赖路由会形成循环引用。
onUnauthorized(() => {
  useAuthStore().reset()
  // replace 而不是 push：别把过期页面留在后退栈里
  void router.replace({ name: 'login' })
})

app.mount('#app')
