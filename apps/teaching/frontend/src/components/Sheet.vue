<script>
/* 弹层实例序号（模块作用域，跨实例唯一，用于生成 aria-labelledby 的 id） */
let sheetSeq = 0
</script>

<script setup>
/**
 * 底部抽屉 — 手机上从底部升起，桌面上居中为对话框。
 *
 * 支持下滑关闭（手势，仅手机）；Esc 关闭；打开时锁 body 滚动并让背景 inert。
 * 关闭按钮用文字「关闭」，不用裸 ✕ 图标 —— 语义比符号更清楚。
 *
 * 结构分两层，避免动画、拖拽与桌面居中互相覆盖：
 *   .sheet        只负责固定定位与桌面居中（transform 恒为 translate(-50%,-50%)）
 *   .sheet-panel  负责背景/圆角，以及入场、离场、拖拽的 translateY
 * 入场动画不带 fill-mode，结束后交回行内 transform，手指拖动才跟手。
 */
import { ref, computed, watch, onUnmounted, onMounted, nextTick } from 'vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '' },
  /** 没有可见标题时给读屏用的对话框名称（如「选择资源」） */
  label: { type: String, default: '' },
  /** 桌面端铺满整个窗口（手机端仍为底部抽屉）。仅详情页用。 */
  full: { type: Boolean, default: false },
})
const emit = defineEmits(['update:modelValue'])
const uid = ++sheetSeq
const titleId = `sheet-title-${uid}`

const rootEl = ref(null)
const panelEl = ref(null)
/** 焦点落在抽屉内；sheetEl 与 panelEl 指向同一元素 */
const sheetEl = panelEl

const leaving = ref(false)
let leaveTimer = null
let wasOpen = false

/* ---------------------------------------------------------------
 * 弹层栈：与 ConfirmDialog / Lightbox 共享（Symbol 挂在 document 上），
 * 用来判断谁在最上层（只让最上层响应 Esc/Tab），并统一管理背景 inert。
 * --------------------------------------------------------------- */
const STACK_KEY = Symbol.for('teaching.modalStack')
function modalStack() {
  if (!document[STACK_KEY]) document[STACK_KEY] = []
  return document[STACK_KEY]
}
function syncModalLayers() {
  const stack = modalStack()
  const top = stack[stack.length - 1]
  for (const el of document.querySelectorAll('[data-modal-layer]')) {
    if (top && top.el && el === top.el) {
      el.removeAttribute('inert')
      el.removeAttribute('aria-hidden')
    } else {
      el.setAttribute('inert', '')
      el.setAttribute('aria-hidden', 'true')
    }
  }
  const app = document.querySelector('#app')
  if (app) {
    if (stack.length) {
      app.setAttribute('inert', '')
      app.setAttribute('aria-hidden', 'true')
    } else {
      app.removeAttribute('inert')
      app.removeAttribute('aria-hidden')
    }
  }
  document.body.style.overflow = stack.length ? 'hidden' : ''
}
let stackEntry = null
function openLayer() {
  if (stackEntry) return
  stackEntry = { token: Symbol('sheet'), el: null }
  modalStack().push(stackEntry)
  nextTick(() => {
    if (!stackEntry) return
    stackEntry.el = rootEl.value
    syncModalLayers()
  })
}
function closeLayer() {
  if (!stackEntry) return
  const i = modalStack().indexOf(stackEntry)
  if (i >= 0) modalStack().splice(i, 1)
  stackEntry = null
  syncModalLayers()
}

/** 退出动画结束再收起弹层栈并归还焦点，避免关闭瞬间切整页 inert/重排 */
function finishLeave() {
  leaveTimer = null
  leaving.value = false
  closeLayer()
  const el = restoreEl
  restoreEl = null
  if (el && document.contains(el)) {
    try { el.focus() } catch { /* 元素不可聚焦时忽略 */ }
  }
}
function isTopLayer() {
  const stack = modalStack()
  return !!stackEntry && stack[stack.length - 1] === stackEntry
}

/* ---------------------------------------------------------------
 * 拖拽关闭：仅手机（<768px）生效，位移夹在抽屉高度内
 * --------------------------------------------------------------- */
const startY = ref(0)
const dragging = ref(false)
const offset = ref(0)

function canDrag() {
  return typeof window !== 'undefined' && window.matchMedia('(max-width: 767px)').matches
}

const panelStyle = computed(() =>
  offset.value > 0 ? { transform: `translateY(${offset.value}px)` } : null,
)

function onTouchStart(e) {
  if (!canDrag() || !props.modelValue || leaving.value) return
  startY.value = e.touches[0].clientY
  dragging.value = true
  offset.value = 0
}

function onTouchMove(e) {
  if (!dragging.value) return
  const dy = e.touches[0].clientY - startY.value
  const max = panelEl.value?.offsetHeight || window.innerHeight || 600
  offset.value = Math.max(0, Math.min(dy, max))
}

function onTouchEnd() {
  if (!dragging.value) return
  dragging.value = false
  const shouldClose = offset.value > 100
  offset.value = 0
  if (shouldClose) close()
}

function onTouchCancel() {
  if (!dragging.value) return
  dragging.value = false
  offset.value = 0
}

function close() {
  emit('update:modelValue', false)
}

/* ---------------------------------------------------------------
 * 焦点管理：打开时记住触发元素并把焦点移入弹层，关闭时归还
 * --------------------------------------------------------------- */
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

function onKey(e) {
  if (!props.modelValue) return
  // 更高层弹层（确认框/灯箱）在上面时不响应
  if (!isTopLayer()) return
  // 上层弹层已经处理过这次按键：不要重复关闭抽屉。
  if (e.defaultPrevented) return
  if (e.key === 'Escape') {
    close()
    return
  }
  trapTab(e)
}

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
      dragging.value = false
      offset.value = 0
      restoreEl = document.activeElement
      openLayer()
      // 等 DOM 渲染完再把焦点移入弹层
      nextTick(() => {
        if (!props.modelValue) return
        focusFirst()
        syncModalLayers()
      })
    } else if (wasOpen) {
      wasOpen = false
      leaving.value = true
      leaveTimer = setTimeout(() => {
        finishLeave()
      }, 320)
    }
  },
  { immediate: true },
)

onMounted(() => document.addEventListener('keydown', onKey))
onUnmounted(() => {
  document.removeEventListener('keydown', onKey)
  if (leaveTimer) clearTimeout(leaveTimer)
  closeLayer()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="modelValue || leaving" class="sheet-mask" :class="{ 'is-leaving': leaving }" @click="close"></div>
    <div
      v-if="modelValue || leaving"
      ref="rootEl"
      class="sheet"
      :class="{ 'is-full': full, 'is-leaving': leaving }"
      data-modal-layer
    >
      <div
        ref="panelEl"
        class="sheet-panel"
        :class="{ 'is-dragging': dragging }"
        role="dialog"
        aria-modal="true"
        tabindex="-1"
        :aria-label="title ? null : (label || '详情')"
        :aria-labelledby="title ? titleId : null"
        :style="panelStyle"
      >
        <div
          class="sheet-drag-area"
          @touchstart="onTouchStart"
          @touchmove="onTouchMove"
          @touchend="onTouchEnd"
          @touchcancel="onTouchCancel"
        >
          <div class="sheet-handle"></div>
        </div>

        <div v-if="title || $slots.head" class="sheet-head">
          <div :id="title ? titleId : null" class="sheet-title">{{ title }}</div>
          <slot name="head"></slot>
          <button class="sheet-close" type="button" @click="close">关闭</button>
        </div>

        <div class="sheet-body scroll-y">
          <slot></slot>
        </div>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.sheet-drag-area {
  cursor: grab;
  touch-action: none;
}
.sheet-drag-area:active {
  cursor: grabbing;
}

/* 外层 .sheet：只保留定位与桌面居中；视觉盒子交给 .sheet-panel。
   用 .sheet.sheet 提高优先级，确保覆盖 app.css 里的入场/离场动画与盒子样式。 */
.sheet.sheet {
  display: flex;
  flex-direction: column;
  max-height: none;
  padding-bottom: 0;
  background: transparent;
  border: none;
  border-radius: 0;
  box-shadow: none;
  animation: none;
}
/* 离场阶段：先隐藏重内容（剧照/长图/模糊背景）再收起容器，并去掉遮罩模糊 */
.sheet-mask.is-leaving {
  -webkit-backdrop-filter: none;
  backdrop-filter: none;
  pointer-events: none;
}
.sheet.sheet.is-leaving {
  animation: none;
  pointer-events: none;
}
.sheet.is-leaving .sheet-body {
  visibility: hidden;
}
.sheet.is-leaving .sheet-panel {
  will-change: transform;
  contain: layout paint style;
}

/* 内层 .sheet-panel：真正可见的抽屉面板，承担位移与动画 */
.sheet-panel {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
  max-height: 92dvh;
  background: var(--bg-1);
  border-top: 1px solid var(--bd-2);
  border-radius: var(--r-xl) var(--r-xl) 0 0;
  box-shadow: var(--sh-3);
  padding-bottom: var(--safe-b);
  outline: none;
  touch-action: pan-y;
}

/* 手机端：入场从下升起（无 fill-mode，结束后交回行内拖拽 transform）；
   离场原路滑出。只在允许动效时启用。 */
@media (prefers-reduced-motion: no-preference) {
  .sheet-panel {
    animation: sheet-slide-up var(--t-mid) var(--ease-ios);
    transition: transform var(--t-fast) var(--ease-ios);
  }
  .sheet-panel.is-dragging {
    transition: none;
  }
  .sheet.is-leaving .sheet-panel {
    animation: sheet-slide-down var(--t-view) var(--ease-ios) both;
    transition: none;
  }
}

@media (min-width: 768px) {
  /* 桌面：外层居中（transform 始终 translate(-50%,-50%)），内层只做淡入/微缩放 */
  .sheet.sheet {
    left: 50%;
    right: auto;
    bottom: auto;
    top: 50%;
    transform: translate(-50%, -50%);
    width: min(680px, 88vw);
  }
  .sheet-panel {
    width: 100%;
    max-height: 86dvh;
    border: 1px solid var(--bd-2);
    border-radius: var(--r-xl);
    padding-bottom: 0;
  }
  .sheet.sheet.is-full {
    inset: 18px;
    left: 18px;
    right: 18px;
    top: 18px;
    bottom: 18px;
    width: auto;
    height: auto;
    max-height: none;
    transform: none;
  }
  .sheet.is-full .sheet-panel {
    width: 100%;
    height: 100%;
    max-height: none;
  }
}

@media (min-width: 1024px) {
  .sheet.sheet {
    width: min(760px, 82vw);
  }
  .sheet.sheet.is-full {
    width: auto;
  }
}

@media (prefers-reduced-motion: no-preference) and (min-width: 768px) {
  .sheet-panel {
    animation: sheet-modal-in var(--t-view) var(--ease-out);
    transition: none;
  }
  .sheet.is-leaving .sheet-panel {
    animation: sheet-modal-out var(--t-fast) var(--ease-in) both;
  }
  .sheet.is-full .sheet-panel {
    animation: sheet-pop-in var(--t-mid) var(--ease-ios);
  }
  .sheet.is-full.is-leaving .sheet-panel {
    animation: sheet-pop-out var(--t-view) var(--ease-in) both;
  }
}

@keyframes sheet-slide-up {
  from { transform: translateY(100%); }
  to { transform: translateY(0); }
}
@keyframes sheet-slide-down {
  from { transform: translateY(0); }
  to { transform: translateY(100%); }
}
@keyframes sheet-modal-in {
  from { opacity: 0; transform: translateY(8px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes sheet-modal-out {
  from { opacity: 1; transform: translateY(0) scale(1); }
  to { opacity: 0; transform: translateY(6px) scale(0.98); }
}
@keyframes sheet-pop-in {
  from { opacity: 0; transform: translateY(10px) scale(0.985); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes sheet-pop-out {
  from { opacity: 1; transform: translateY(0) scale(1); }
  to { opacity: 0; transform: translateY(8px) scale(0.985); }
}
</style>
