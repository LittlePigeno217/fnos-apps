import { createApp } from 'vue'
import { TrimApp } from '@trimjs/web-app'
import App from './App.vue'
import './styles/app.css'

// fnOS 宿主 JS SDK（@trimjs/web-app）：提供用户授权的文件/文件夹选择器
window.TrimApp = TrimApp
try {
  // 预建单例（SDK 构造时内部会做宿主握手，避免每次选择重复连接）
  window.trimApp = new TrimApp({ debug: false })
  window.dispatchEvent(new Event('trimapp-ready'))
} catch (e) {
  console.error('TrimApp 初始化失败:', e)
}

createApp(App).mount('#app')
