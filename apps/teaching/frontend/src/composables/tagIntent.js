/**
 * 详情页题材标签 → 发现页按题材搜索的一次性意图。
 * 用模块级 ref，避免为了一个跳转改路由/全局 store。
 */
import { ref } from 'vue'

export const tagIntent = ref(null)

export function openTagSearch(tag) {
  const id = String(tag?.id || '').trim()
  const name = String(tag?.name || '').trim()
  if (!id || !name) return
  // token 让连续点同一个标签也能触发（ref 值变化）
  tagIntent.value = { id, name, token: Date.now() }
}
