<script setup>
/**
 * 底部抽屉 — 移动端标准交互。
 * 支持下滑关闭（手势）。
 */
import { ref, watch, onUnmounted } from 'vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '' },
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
  if (dy > 0) {
    offset.value = dy
  }
}

function onTouchEnd() {
  if (!dragging.value) return
  dragging.value = false
  if (offset.value > 100) {
    close()
  }
  offset.value = 0
}

// 打开时锁 body 滚动
watch(
  () => props.modelValue,
  (v) => {
    document.body.style.overflow = v ? 'hidden' : ''
  },
)

onUnmounted(() => {
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="modelValue" class="sheet-mask" @click="close"></div>
    <div
      v-if="modelValue"
      class="sheet"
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
        <button class="sheet-close" @click="close">关闭</button>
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
