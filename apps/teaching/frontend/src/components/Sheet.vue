<script setup>
/**
 * 底部抽屉 — 手机上从底部升起，桌面上居中为对话框。
 *
 * 支持下滑关闭（手势，仅手机）；Esc 关闭；打开时锁 body 滚动。
 * 关闭按钮用文字「关闭」，不用裸 ✕ 图标 —— 语义比符号更清楚。
 */
import { ref, watch, onUnmounted, onMounted } from 'vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '' },
  /** 桌面端铺满整个窗口（手机端仍为底部抽屉）。仅详情页用。 */
  full: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue'])

const startY = ref(0)
const dragging = ref(false)
const offset = ref(0)

function close() {
  emit('update:modelValue', false)
}

function onTouchStart(e) {
  startY.value = e.touches[0].clientY
  dragging.value = true
  offset.value = 0
}

function onTouchMove(e) {
  if (!dragging.value) return
  const dy = e.touches[0].clientY - startY.value
  if (dy > 0) offset.value = dy
}

function onTouchEnd() {
  if (!dragging.value) return
  dragging.value = false
  if (offset.value > 100) close()
  offset.value = 0
}

function onKey(e) {
  // 上层弹层（灯箱 / 确认框）已经处理过这次按键：不要重复关闭抽屉。
  // 它们都在捕获阶段或 document 冒泡里先 preventDefault，这里据此让路。
  if (e.defaultPrevented) return
  if (e.key === 'Escape' && props.modelValue) close()
}

watch(
  () => props.modelValue,
  (v) => {
    document.body.style.overflow = v ? 'hidden' : ''
  },
)

onMounted(() => document.addEventListener('keydown', onKey))
onUnmounted(() => {
  document.removeEventListener('keydown', onKey)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="modelValue" class="sheet-mask" @click="close"></div>
    <div
      v-if="modelValue"
      class="sheet"
      :class="{ 'is-full': full }"
      role="dialog"
      aria-modal="true"
      :aria-label="title || '详情'"
      :style="{ transform: offset ? `translateY(${offset}px)` : '' }"
    >
      <div
        class="sheet-drag-area"
        @touchstart="onTouchStart"
        @touchmove="onTouchMove"
        @touchend="onTouchEnd"
      >
        <div class="sheet-handle"></div>
      </div>

      <div v-if="title || $slots.head" class="sheet-head">
        <div class="sheet-title">{{ title }}</div>
        <slot name="head"></slot>
        <button class="sheet-close" type="button" @click="close">关闭</button>
      </div>

      <div class="sheet-body scroll-y">
        <slot></slot>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.sheet-drag-area {
  cursor: grab;
  touch-action: none;
}
</style>
