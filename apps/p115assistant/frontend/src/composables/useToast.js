import { ref } from 'vue'

export const toasts = ref([])
let seq = 0

export function showToast(text, ok) {
  const id = ++seq
  toasts.value.push({ id, text: String(text == null ? '' : text), err: ok === false })
  setTimeout(() => {
    toasts.value = toasts.value.filter((t) => t.id !== id)
  }, 2600)
}
