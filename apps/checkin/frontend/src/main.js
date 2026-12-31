import { createApp } from 'vue'
import App from './App.vue'
import './styles/app.css'
import { initSdk } from './sdk'

initSdk()

createApp(App).mount('#app')
