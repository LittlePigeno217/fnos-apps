import { ref, onMounted, onBeforeUnmount } from 'vue'
import { pageVisible } from './riskPolicy.js'

// 全部卡片/面板共用一个 document 监听；最后一个订阅者卸载时移除。
const visible = ref(pageVisible())
const subscribers = new Set()
let listeningDocument = null
function change() {
  visible.value = pageVisible()
  for (const subscriber of subscribers) {
    if (visible.value) subscriber.onShow()
    else subscriber.onHide()
  }
}
export function usePageVisibility(onHide = () => {}, onShow = () => {}) {
  const subscriber = { onHide, onShow }
  onMounted(() => {
    subscribers.add(subscriber)
    visible.value = pageVisible()
    if (!listeningDocument && typeof document !== 'undefined') {
      listeningDocument = document
      listeningDocument.addEventListener('visibilitychange', change)
    }
  })
  onBeforeUnmount(() => {
    subscribers.delete(subscriber)
    if (!subscribers.size && listeningDocument) {
      listeningDocument.removeEventListener('visibilitychange', change)
      listeningDocument = null
    }
  })
  return visible
}
