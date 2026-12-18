<script setup>
/**
 * 底部抽屉 — 手机上从底部升起，桌面上居中为对话框。
 *
 * 支持下滑关闭（手势，仅手机）；Esc 关闭；打开时锁 body 滚动。
 * 关闭按钮用文字「关闭」，不用裸 ✕ 图标 —— 语义比符号更清楚。
 */
import { ref, watch, onUnmounted, onMounted, nextTick } from 'vue'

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

/** 关闭动画期间保留 DOM；用 setTimeout 兜底，不依赖 rAF */
const leaving = ref(false)
let leaveTimer = null
let wasOpen = false
watch(
  () => props.modelValue,
  (v) => {
    if (leaveTimer) {
      clearTimeout(leaveTimer)
      leaveTimer = null
    }
    if (v) {
      wasOpen = true
      leaving.value = false
    } else if (wasOpen) {
      wasOpen = false
      leaving.value = true
      leaveTimer = setTimeout(() => { leaving.value = false }, 320)
    }
  },
  { immediate: true },
)
onUnmounted(() => {
  if (leaveTimer) clearTimeout(leaveTimer)
})

/** 焦点管理：打开时记住触发元素并把焦点移入弹层，关闭时归还 */
const sheetEl = ref(null)
let restoreEl = null
const FOCUSABLE =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

function focusables() {
  if (!sheetEl.value) return []
  return [...sheetEl.value.querySelectorAll(FOCUSABLE)].filter(
    (el) => el.offsetParent !== null || el === document.activeElement,
  )
}

function focusFirst() {
  const els = focusables()
  ;(els[0] || sheetEl.value)?.focus?.()
}

/** Tab 焦点圈在弹层内（WCAG 2.1.2 无键盘陷阱） */
function trapTab(e) {
  if (e.key !== 'Tab' || !props.modelValue) return
  const els = focusables()
  if (!els.length) {
    e.preventDefault()
    sheetEl.value?.focus?.()
    return
  }
  const first = els[0]
  const last = els[els.length - 1]
  const active = document.activeElement
  if (e.shiftKey && (active === first || !sheetEl.value.contains(active))) {
    e.preventDefault()
    last.focus()
  } else if (!e.shiftKey && (active === last || !sheetEl.value.contains(active))) {
    e.preventDefault()
    first.focus()
  }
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
  trapTab(e)
}

watch(
  () => props.modelValue,
  (v) => {
    document.body.style.overflow = v ? 'hidden' : ''
    if (v) {
      // 打开：记住触发元素（焦点归还用），等 DOM 渲染完把焦点移入弹层
      restoreEl = document.activeElement
      nextTick(() => {
        if (props.modelValue) focusFirst()
      })
    } else {
      // 关闭：焦点归还触发元素；元素已消失时归还 body
      nextTick(() => {
        if (restoreEl && document.contains(restoreEl)) restoreEl.focus()
        restoreEl = null
      })
    }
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
    <div v-if="modelValue || leaving" class="sheet-mask" :class="{ 'is-leaving': leaving }" @click="close"></div>
    <div
      v-if="modelValue || leaving"
      ref="sheetEl"
      class="sheet"
      :class="{ 'is-full': full, 'is-leaving': leaving }"
      role="dialog"
        aria-modal="true"
        tabindex="-1"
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
