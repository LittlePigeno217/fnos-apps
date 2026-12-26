import { createApp } from 'vue'
import App from './App.vue'
import './styles/app.css'
import './styles/poster.css'
import { initTheme } from './store'

initTheme()

createApp(App).mount('#app')
