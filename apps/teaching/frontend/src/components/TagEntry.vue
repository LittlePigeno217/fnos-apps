<script setup>
/**
 * 「题材」入口按钮（发现页 / 广场 / 搜索共用）。
 * 状态由 TagFilter 内部维护，父页通过 :state="tagFilterRef?.state" 传入展示所需信息。
 */
import { computed } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  active: { type: Boolean, default: false },
  state: { type: Object, default: () => ({}) },
  label: { type: String, default: '题材' },
})
const emit = defineEmits(['toggle'])

const tags = computed(() => (Array.isArray(props.state.tags) ? props.state.tags : []))
const loading = computed(() => !!props.state.tagsLoading)
const error = computed(() => props.state.tagsError || '')

const title = computed(() => {
  if (props.open) return '收起题材'
  if (error.value) return '标签读取失败，点击重试'
  if (loading.value) return '正在读取标签…'
  return `按题材筛选（${tags.value.length} 个标签）`
})
</script>

<template>
  <button
    class="tag-entry"
    :class="{ active: open || active }"
    type="button"
    :title="title"
    :aria-expanded="open"
    @click="emit('toggle')"
  >
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L4 14V4h10l6.6 6.6a2 2 0 0 1 0 2.8z" stroke-linecap="round" stroke-linejoin="round" />
      <path d="M9 9h.01" stroke-linecap="round" />
    </svg>
    <span>{{ open ? '收起' : label }}</span>
  </button>
</template>

<style scoped>
.tag-entry {
  position: relative;
  flex: none;
  align-self: flex-start;
  display: flex;
  align-items: center;
  gap: 4px;
  height: 32px;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 600;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.tag-entry:hover {
  background: var(--bg-3);
  border-color: var(--bd-2);
  color: var(--tx-1);
}
.tag-entry.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
.tag-entry svg {
  width: 14px;
  height: 14px;
}
@media (prefers-reduced-motion: reduce) {
  .tag-entry { transition: none; }
}
@media (max-width: 899px) {
  .filters .tag-entry {
    height: 34px;
    min-height: 34px;
    padding: 0 8px;
  }
}
.more-panel .tag-entry {
  height: 30px;
  min-height: 30px;
}
@media (pointer: coarse) {
  .tag-entry {
    height: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
  .tag-entry::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}
</style>
