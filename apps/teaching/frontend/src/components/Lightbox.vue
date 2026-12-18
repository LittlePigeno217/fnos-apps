<script setup>
/**
 * 图片灯箱 —— 照原插件 detail/Lightbox.vue 的交互。
 *
 * 原插件的灯箱能力（老 ui/ui/lightbox.js 的 openLb / showLb / lbStep）：
 *   · 列表 = [封面, ...剧照]，点第 i 张从第 i 张开始
 *   · 左右箭头 / 方向键环形切换（首尾相接，不是到头禁用）
 *   · 计数 i / n
 *   · 点背景或 Esc 关闭
 *   · 滚轮以光标为锚点缩放，倍数夹在 [1, 8]
 *   · 放大后按住拖动平移
 *   · 双击：普通图放大到 2.5x，已放大则回到 1x
 *   · 图片加载失败只在图片区显示占位，不关灯箱
 *
 * 可访问性：role="dialog" + aria-modal，打开时聚焦关闭按钮并把 Tab 圈在灯箱内，
 * 关闭后焦点归还触发元素；与抽屉/确认框共享弹层栈，按一次 Esc 只关最上层。
 *
 * 这里保留全部交互，实现上做了两处简化（不影响手感）：
 *   1. 用固定定位 + Teleport，不引入第三方 overlay 库；
 *   2. 缩放/平移直接写 transform，不做矩阵运算 —— 单图场景足够，
 *      原插件那套 lightboxMath 是为了可单测，我们这里没有测试基建。
 *
 * 为什么必须有：剧照原图是 800×538 的实拍图，缩略图只有 200px 宽。
 * 不给放大，用户在手机上根本看不清内容。
 */
import { computed, ref, watch, onBeforeUnmount, nextTick } from 'vue'
import { imgUrl } from '../api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  /** 图片地址列表 */
  images: { type: Array, default: () => [] },
  /** 从第几张开始 */
  start: { type: Number, default: 0 },
})
const emit = defineEmits(['update:modelValue'])

const idx = ref(0)
const failed = ref(false)

/** 缩放与平移状态 */
const scale = ref(1)
const panX = ref(0)
const panY = ref(0)

/** 拖动过程状态 */
let dragging = false
let dragStartX = 0
let dragStartY = 0
let dragBaseX = 0
let dragBaseY = 0
/** 拖动距离超过阈值时，松手不当作点击（避免误关） */
let moved = false

const SCALE_MIN = 1
const SCALE_MAX = 8
const DOUBLE_CLICK_SCALE = 2.5
const DRAG_CLICK_TOLERANCE = 4

/** 关闭动画期间保留 DOM（用 setTimeout，不依赖 rAF） */
const leaving = ref(false)
let leaveTimer = null
function clearLeave() {
  if (leaveTimer) {
    clearTimeout(leaveTimer)
    leaveTimer = null
  }
}
/** 双指捏合：记录起始距离/锚点，move 时按比例缩放 */
const pointers = new Map()
let pinch = null

const list = computed(() => (Array.isArray(props.images) ? props.images.filter(Boolean) : []))
const total = computed(() => list.value.length)
const current = computed(() => list.value[idx.value] || '')
/** 所有图片地址统一走 imgUrl()（本地 /api/img 代理；外链也不直连） */
const currentSrc = computed(() => imgUrl(current.value))

const lbEl = ref(null)
const closeBtn = ref(null)
let restoreEl = null

/** 缩放时是否已放大（决定双击是放大还是复位） */
const zoomed = computed(() => scale.value > 1.01)

watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      // 下标越界回 0，负值取最后一张（原插件 lbStep 的环形语义）
      let i = Number(props.start) || 0
      if (i < 0) i = Math.max(0, total.value - 1)
      if (i >= total.value) i = 0
      idx.value = i
      failed.value = false
      resetZoom()
    }
  },
  { immediate: true },
)

watch(idx, () => {
  failed.value = false
  resetZoom()
})

function resetZoom() {
  scale.value = 1
  panX.value = 0
  panY.value = 0
}

function close() {
  cancelTap()
  emit('update:modelValue', false)
}

/** 环形切换：首尾相接 */
function step(d) {
  if (!total.value) return
  idx.value = (idx.value + d + total.value) % total.value
}

/** 双击：放大到 2.5x，已放大则复位 */
let lastDoubleAt = 0
function applyDoubleZoom() {
  // 手机上部分内核不派发 dblclick，两次 click 自己处理；桌面 dblclick 随后到，别重复切换
  const now = Date.now()
  if (now - lastDoubleAt < 400) return
  lastDoubleAt = now
  if (zoomed.value) {
    resetZoom()
  } else {
    scale.value = DOUBLE_CLICK_SCALE
  }
}
function onDoubleClick() {
  applyDoubleZoom()
}

/**
 * 点图片关闭灯箱。
 * 双击要留给缩放，所以单击先延后一小会儿；第二下点到时取消关闭。
 * 拖动松手（moved）也不算点击，避免放大后平移误关。
 */
const SINGLE_TAP_DELAY = 280
let tapTimer = null
function cancelTap() {
  if (tapTimer) {
    clearTimeout(tapTimer)
    tapTimer = null
  }
}
function onImageClick() {
  if (leaving.value) return
  if (moved) {
    moved = false
    return
  }
  if (tapTimer) {
    // 第二次点击 = 双击缩放，不关灯箱
    cancelTap()
    applyDoubleZoom()
    return
  }
  tapTimer = setTimeout(() => {
    tapTimer = null
    close()
  }, SINGLE_TAP_DELAY)
}

/** 滚轮缩放：以光标位置为锚点 */
function onWheel(e) {
  e.preventDefault()
  const dir = e.deltaY < 0 ? 1 : -1
  const next = scale.value * (dir > 0 ? 1.15 : 1 / 1.15)
  const clamped = Math.min(SCALE_MAX, Math.max(SCALE_MIN, next))
  if (clamped <= 1.03) {
    resetZoom()
    return
  }
  // 以光标为锚点：光标处的图像点在缩放前后保持不动
  const rect = e.currentTarget.getBoundingClientRect()
  const cx = e.clientX - rect.left - rect.width / 2
  const cy = e.clientY - rect.top - rect.height / 2
  const ratio = clamped / scale.value
  panX.value = cx - (cx - panX.value) * ratio
  panY.value = cy - (cy - panY.value) * ratio
  scale.value = clamped
}

/** 拖动平移（只在放大后生效） */
let swipeStartX = 0
let swipeStartY = 0
let swipeActive = false
const SWIPE_MIN = 50
function onPointerDown(e) {
  if (leaving.value) return
  pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  moved = false
  if (pointers.size >= 2) {
    // 进入捏合：滑动手势和拖动手势都让位，松手不当成点击
    const [a, b] = [...pointers.values()]
    pinch = {
      dist: Math.hypot(a.x - b.x, a.y - b.y) || 1,
      scale: scale.value,
      cx: (a.x + b.x) / 2,
      cy: (a.y + b.y) / 2,
      panX: panX.value,
      panY: panY.value,
    }
    dragging = false
    swipeActive = false
    moved = true
    return
  }
  swipeStartX = e.clientX
  swipeStartY = e.clientY
  swipeActive = true
  if (!zoomed.value) return
  dragging = true
  dragStartX = e.clientX
  dragStartY = e.clientY
  dragBaseX = panX.value
  dragBaseY = panY.value
  e.currentTarget.setPointerCapture?.(e.pointerId)
}

function applyPinch(e) {
  const [a, b] = [...pointers.values()]
  const d = Math.hypot(a.x - b.x, a.y - b.y)
  const next = Math.min(SCALE_MAX, Math.max(SCALE_MIN, pinch.scale * (d / pinch.dist)))
  // 双指中点为锚点：缩放前后中点对应的图上位置不动
  const rect = e.currentTarget.getBoundingClientRect()
  const cx = pinch.cx - rect.left - rect.width / 2
  const cy = pinch.cy - rect.top - rect.height / 2
  if (next <= 1.03) {
    resetZoom()
    return
  }
  const ratio = next / pinch.scale
  panX.value = cx - (cx - pinch.panX) * ratio
  panY.value = cy - (cy - pinch.panY) * ratio
  scale.value = next
}

function onPointerMove(e) {
  if (pointers.has(e.pointerId)) pointers.set(e.pointerId, { x: e.clientX, y: e.clientY })
  if (pinch && pointers.size >= 2) {
    applyPinch(e)
    return
  }
  // 横向滑过阈值就先标记为滑动，松手后不当成单击关闭
  if (swipeActive && !zoomed.value) {
    const dx = e.clientX - swipeStartX
    const dy = e.clientY - swipeStartY
    if (Math.abs(dx) > 8 && Math.abs(dx) > Math.abs(dy)) moved = true
  }
  if (!dragging) return
  const dx = e.clientX - dragStartX
  const dy = e.clientY - dragStartY
  if (Math.abs(dx) > DRAG_CLICK_TOLERANCE || Math.abs(dy) > DRAG_CLICK_TOLERANCE) {
    moved = true
  }
  panX.value = dragBaseX + dx
  panY.value = dragBaseY + dy
}

function onPointerUp(e) {
  const had = pointers.delete(e.pointerId)
  if (pinch) {
    // 捏合松手：清状态，不再走滑动/拖动收尾
    if (pointers.size < 2) pinch = null
    moved = true
    return
  }
  if (had && swipeActive) {
    const dx = e.clientX - swipeStartX
    const dy = e.clientY - swipeStartY
    // 未放大时左右滑切换图片；放大后同一手势留给平移
    if (!zoomed.value && Math.abs(dx) >= SWIPE_MIN && Math.abs(dx) > Math.abs(dy) * 1.2) {
      step(dx < 0 ? 1 : -1)
    }
    swipeActive = false
  }
  if (!dragging) return
  dragging = false
  e.currentTarget.releasePointerCapture?.(e.pointerId)
}

function onPointerCancel(e) {
  pointers.delete(e.pointerId)
  if (pointers.size < 2) pinch = null
  swipeActive = false
  dragging = false
}

/** 点背景关闭；拖动松手不算点击 */
function onBackdropClick() {
  if (leaving.value) return
  if (moved) {
    moved = false
    return
  }
  close()
}

/* ---------------------------------------------------------------
 * 弹层栈（与 Sheet / ConfirmDialog 共享，Symbol 挂在 document 上）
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
  stackEntry = { token: Symbol('lightbox'), el: null }
  modalStack().push(stackEntry)
}
function closeLayer() {
  if (!stackEntry) return
  const i = modalStack().indexOf(stackEntry)
  if (i >= 0) modalStack().splice(i, 1)
  stackEntry = null
  syncModalLayers()
}
function isTopLayer() {
  const stack = modalStack()
  return !!stackEntry && stack[stack.length - 1] === stackEntry
}

const FOCUSABLE = 'button:not([disabled]),[href],[tabindex]:not([tabindex="-1"])'
function trapTab(shiftKey) {
  const els = lbEl.value
    ? [...lbEl.value.querySelectorAll(FOCUSABLE)].filter((el) => el.offsetParent !== null)
    : []
  if (!els.length) {
    lbEl.value?.focus?.()
    return
  }
  let i = els.indexOf(document.activeElement)
  if (shiftKey) i = i <= 0 ? els.length - 1 : i - 1
  else i = i < 0 || i === els.length - 1 ? 0 : i + 1
  els[i].focus()
}

/**
 * 键盘：Esc 关闭，左右切换，Tab 圈定焦点。
 *
 * ⚠️ 监听挂在 **document 的捕获阶段**：
 *   - 底层 Sheet 的 keydown 在 document 冒泡阶段，捕获先于冒泡，
 *     这里先 preventDefault，Sheet 开头检查 e.defaultPrevented 就会让路；
 *   - 更高层的 ConfirmDialog 监听 window 捕获阶段，比这里更早，
 *     它已处理并阻止传播时本函数根本不会执行。
 *   - 弹层栈再兜一层：不是最上层时一律不响应。
 */
function onKey(e) {
  if (!props.modelValue || leaving.value) return
  if (!isTopLayer()) return
  // 已有更高层弹层处理过这次按键：不再重复处理
  if (e.defaultPrevented) return
  if (e.key === 'Escape') {
    e.preventDefault()
    close()
  } else if (e.key === 'ArrowLeft') {
    e.preventDefault()
    step(-1)
  } else if (e.key === 'ArrowRight') {
    e.preventDefault()
    step(1)
  } else if (e.key === 'Tab') {
    e.preventDefault()
    trapTab(e.shiftKey)
  }
}

function bindKey() {
  document.addEventListener('keydown', onKey, true)
}
function unbindKey() {
  document.removeEventListener('keydown', onKey, true)
}

// 只在打开时挂监听，关闭即摘掉，避免常驻全局
let lbWasOpen = false
watch(
  () => props.modelValue,
  (v) => {
    clearLeave()
    if (v) {
      lbWasOpen = true
      leaving.value = false
      bindKey()
      restoreEl = document.activeElement
      if (total.value) openLayer()
      nextTick(() => {
        if (!props.modelValue || !total.value) return
        if (stackEntry) stackEntry.el = lbEl.value
        syncModalLayers()
        ;(closeBtn.value || lbEl.value)?.focus?.()
      })
    } else if (lbWasOpen) {
      lbWasOpen = false
      unbindKey()
      closeLayer()
      // 关闭动画只走 320ms；不靠 rAF，用定时器兜底摘掉 DOM
      leaving.value = true
      leaveTimer = setTimeout(() => { leaving.value = false }, 320)
      nextTick(() => {
        if (restoreEl && document.contains(restoreEl)) {
          try { restoreEl.focus() } catch { /* 元素不可聚焦时忽略 */ }
        }
        restoreEl = null
      })
    }
  },
  { immediate: true },
)
onBeforeUnmount(() => {
  unbindKey()
  cancelTap()
  clearLeave()
  closeLayer()
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="(modelValue || leaving) && total"
      ref="lbEl"
      class="lb"
      :class="{ 'is-leaving': leaving }"
      role="dialog"
      aria-modal="true"
      aria-label="图片查看器"
      tabindex="-1"
      data-modal-layer
      @click.self="onBackdropClick"
    >
      <!-- 图片区 -->
      <div
        class="lb-stage"
        @click="onImageClick"
        @wheel="onWheel"
        @dblclick="onDoubleClick"
        @pointerdown="onPointerDown"
        @pointermove="onPointerMove"
        @pointerup="onPointerUp"
        @pointercancel="onPointerCancel"
      >
        <img
          v-if="current && !failed"
          :key="idx"
          :src="currentSrc"
          class="lb-img"
          :alt="`第 ${idx + 1} 张 / 共 ${total} 张`"
          :style="{
            transform: `translate(${panX}px, ${panY}px) scale(${scale})`,
            cursor: zoomed ? (dragging ? 'grabbing' : 'grab') : 'zoom-in',
          }"
          referrerpolicy="no-referrer"
          draggable="false"
          @error="failed = true"
        />
        <div v-else class="lb-fail">图片加载失败</div>
      </div>

      <!-- 计数（失败提示已在上方显示，这里不重复） -->
      <div class="lb-ctr">{{ idx + 1 }} / {{ total }}</div>

      <!-- 左右切换：多张时才显示 -->
      <template v-if="total > 1">
        <button type="button" class="lb-nav lb-prev" aria-label="上一张" @click.stop="step(-1)">‹</button>
        <button type="button" class="lb-nav lb-next" aria-label="下一张" @click.stop="step(1)">›</button>
      </template>

      <!-- 关闭 -->
      <button ref="closeBtn" type="button" class="lb-close" aria-label="关闭" @click.stop="close">✕</button>

      <!-- 操作提示：按输入方式区分触屏与桌面 -->
      <div class="lb-hint lb-hint--touch">点图片关闭 · 左右滑切换 · 双击或捏合缩放</div>
      <div class="lb-hint lb-hint--fine">滚轮缩放 · 拖动平移 · ← → 切换 · Esc 关闭</div>
    </div>
  </Teleport>
</template>

<style scoped>
:global(:root) {
  --z-lightbox: 500;
}

.lb {
  position: fixed;
  inset: 0;
  z-index: var(--z-lightbox, 500);
  background: rgba(0, 0, 0, 0.94);
  display: flex;
  align-items: center;
  justify-content: center;
  /* 移动端不允许页面跟着滚 */
  overscroll-behavior: contain;
  touch-action: none;
  outline: none;
}

.lb-stage {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  /* 顶部让出关闭按钮 + 刘海安全区，底部让出计数/提示 + 底部安全区 */
  padding: calc(44px + var(--safe-t)) calc(8px + env(safe-area-inset-right, 0px))
    calc(72px + var(--safe-b)) calc(8px + env(safe-area-inset-left, 0px));
  box-sizing: border-box;
}

.lb-img {
  max-width: 100%;
  max-height: 100%;
  object-fit: contain;
  /* 缩放时保持像素锐利：不加 transition，避免拖拽延迟 */
  will-change: transform;
  user-select: none;
  -webkit-user-drag: none;
}
@media (prefers-reduced-motion: no-preference) {
  .lb-img {
    animation: lb-img-in 0.18s var(--ease-out) both;
  }
}
@keyframes lb-img-in {
  from { opacity: 0; }
  to { opacity: 1; }
}

.lb-fail {
  color: rgba(255, 255, 255, 0.72);
  font-size: var(--fs-footnote);
}

.lb-ctr {
  position: absolute;
  bottom: calc(56px + var(--safe-b));
  left: 50%;
  transform: translateX(-50%);
  padding: 4px 12px;
  border-radius: 999px;
  background: rgba(0, 0, 0, 0.6);
  color: #fff;
  font-size: var(--fs-caption1);
  font-variant-numeric: tabular-nums;
}

.lb-nav {
  position: absolute;
  top: 50%;
  transform: translateY(-50%);
  width: 44px;
  height: 44px;
  border: 0;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.14);
  color: #fff;
  font-size: 1.7rem;
  line-height: 1;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
@media (prefers-reduced-motion: no-preference) {
  .lb-nav:active {
    transform: translateY(-50%) scale(0.94);
  }
  .lb-close:active {
    transform: scale(0.94);
  }
}
.lb-nav:active {
  background: rgba(255, 255, 255, 0.28);
}
.lb-prev {
  left: calc(10px + env(safe-area-inset-left, 0px));
}
.lb-next {
  right: calc(10px + env(safe-area-inset-right, 0px));
}

.lb-close {
  position: absolute;
  top: calc(12px + var(--safe-t));
  right: calc(12px + env(safe-area-inset-right, 0px));
  width: 44px;
  height: 44px;
  border: 0;
  border-radius: 50%;
  background: rgba(255, 255, 255, 0.16);
  color: #fff;
  font-size: 1.05rem;
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: background var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.lb-close:focus-visible,
.lb-nav:focus-visible {
  outline: 2px solid var(--paper);
  outline-offset: 2px;
}

.lb-hint {
  position: absolute;
  bottom: calc(14px + var(--safe-b));
  left: 50%;
  transform: translateX(-50%);
  width: max-content;
  max-width: calc(100vw - 32px);
  color: rgba(255, 255, 255, 0.64);
  font-size: var(--fs-caption1);
  line-height: 1.5;
  text-align: center;
  white-space: normal;
  pointer-events: none;
}
/* 触屏与桌面各显示对应输入方式的提示 */
.lb-hint--fine {
  display: none;
}
@media (pointer: fine) {
  .lb-hint--touch {
    display: none;
  }
  .lb-hint--fine {
    display: block;
  }
}

@media (pointer: coarse) {
  .lb-close {
    min-width: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
}
</style>
