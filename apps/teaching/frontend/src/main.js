import { createApp } from 'vue'
import App from './App.vue'
import './styles/app.css'
import './styles/poster.css'
import { initTheme } from './store'
import { installStickyFallback } from './utils/stickyFallback'

initTheme()

createApp(App).use(installStickyFallback).mount('#app')
