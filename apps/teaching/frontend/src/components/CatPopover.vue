<script>
/**
 * 主分类子分类浮层（广场先用；发现页阶段三迁移）。
 *
 * 定位算法抽成纯函数导出，便于无 DOM 单测；
 * 组件本体内只做测量、焦点管理、键盘与关闭事件。
 */
export function computePopoverPosition({
  rect,
  vw,
  vh,
  tabbarH = 56,
  safeB = 0,
  safeTop = 0,
  maxWidth = 420,
  maxHeight = 360,
  gutter,
  gap = 6,
  measuredHeight = 0,
} = {}) {
  const r = rect || { left: 0, top: 0, bottom: 0 }
  const vWidth = Number(vw) || 0
  const vHeight = Number(vh) || 0
  const g = gutter == null ? (vWidth <= 480 ? 8 : 12) : gutter
  const width = Math.min(maxWidth, Math.max(120, vWidth - 2 * g))
  const maxLeft = Math.max(g, vWidth - width - g)
  const left = Math.min(Math.max(r.left, g), maxLeft)

  const topInset = 8 + (Number(safeTop) || 0)
  const bottomReserve = (Number(tabbarH) || 0) + (Number(safeB) || 0) + 8
  const bottomLimit = vHeight - bottomReserve
  const spaceBelow = bottomLimit - (r.bottom + gap)
  const spaceAbove = r.top - gap - topInset
  const ceiling = Math.min(vHeight * 0.6, maxHeight)
  const placeAbove = spaceBelow < 220 && spaceAbove > spaceBelow
  let maxH = Math.min(ceiling, Math.max(200, placeAbove ? spaceAbove : spaceBelow))
  let top
  if (placeAbove) {
    const h = measuredHeight > 0 ? Math.min(measuredHeight, maxH) : maxH
    top = Math.max(topInset, r.top - gap - h)
  } else {
    top = Math.min(r.bottom + gap, Math.max(topInset, bottomLimit - 1))
  }
  // 底部页签安全距：浮层下缘绝不越过 bottomLimit
  maxH = Math.max(0, Math.min(maxH, bottomLimit - top))
  return {
    left,
    top,
    width,
    maxHeight: maxH,
    placement: placeAbove ? 'above' : 'below',
    bottomLimit,
  }
}
</script>

<script setup>
import { ref, computed, watch, nextTick, onBeforeUnmount } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  /** 触发按钮元素（HTMLElement 或返回元素的函数） */
  anchor: { type: [Object, Function], default: null },
  /** 分组名（如「角色」）；标题渲染为「角色 · 53 个题材」 */
  title: { type: String, default: '' },
  /** 该组子分类条数；不传/0 时标题只显示分组名 */
  count: { type: Number, default: 0 },
  /** 说明行文案 */
  notice: { type: String, default: '' },
  /** 子分类选项：{ key, name }[] */
  options: { type: Array, default: () => [] },
  /** 当前选中的 key 数组 */
  selectedKeys: { type: Array, default: () => [] },
  /** 单选（广场）/ 多选（为发现页迁移预留） */
  single: { type: Boolean, default: false },
  clearable: { type: Boolean, default: true },
  dialogId: { type: String, default: 'cat-pop' },
})
const emit = defineEmits(['close', 'pick', 'clear'])

const panelEl = ref(null)
const pos = ref({ left: 8, top: 8, width: 320, maxHeight: 320 })
const selectedSet = computed(() => new Set(props.selectedKeys || []))
const hasSelection = computed(() => (props.selectedKeys || []).length > 0)
const titleId = computed(() => `${props.dialogId}-title`)
const noticeId = computed(() => `${props.dialogId}-notice`)

function anchorEl() {
  const a = props.anchor
  if (!a) return null
  if (typeof a === 'function') {
    try { return a() } catch { return null }
  }
  return a
}

function readVar(name, fallback) {
  if (typeof window === 'undefined' || !document?.documentElement) return fallback
  const raw = getComputedStyle(document.documentElement).getPropertyValue(name)
  const num = parseFloat(raw)
  return Number.isFinite(num) ? num : fallback
}

function updatePosition() {
  if (!props.open || typeof window === 'undefined') return
  const el = anchorEl()
  const rect = el?.getBoundingClientRect?.()
  if (!rect) return
  pos.value = computePopoverPosition({
    rect,
    vw: window.innerWidth || 360,
    vh: window.innerHeight || 640,
    tabbarH: readVar('--tabbar-h', 56),
    safeB: readVar('--safe-b', 0),
    safeTop: readVar('--safe-t', 0),
    measuredHeight: panelEl.value?.offsetHeight || 0,
  })
}

function focusableIn(el) {
  if (!el || typeof el.querySelectorAll !== 'function') return []
  return [...el.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
    .filter((n) => !n.disabled && n.getAttribute('aria-hidden') !== 'true')
}

function optionEls() {
  const root = panelEl.value
  if (!root || typeof root.querySelectorAll !== 'function') return []
  return [...root.querySelectorAll('[data-cat-option]')]
}

function focusInitial() {
  const root = panelEl.value
  if (!root) return
  const opts = optionEls()
  const selected = opts.find((el) => el.getAttribute('aria-pressed') === 'true')
  ;(selected || opts[0] || root).focus?.()
}

function onKeydown(e) {
  if (!props.open) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopPropagation()
    emit('close', 'esc')
    return
  }
  if (e.key === 'Tab') {
    const root = panelEl.value
    if (!root) return
    const list = focusableIn(root)
    if (!list.length) {
      e.preventDefault()
      root.focus?.()
      return
    }
    const first = list[0]
    const last = list[list.length - 1]
    const active = document.activeElement
    if (e.shiftKey && (active === first || !root.contains(active))) {
      e.preventDefault()
      last.focus()
    } else if (!e.shiftKey && (active === last || !root.contains(active))) {
      e.preventDefault()
      first.focus()
    }
    return
  }
  if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', 'Home', 'End'].includes(e.key)) {
    const opts = optionEls()
    if (!opts.length) return
    const active = document.activeElement
    const idx = opts.indexOf(active)
    if (idx < 0) return
    e.preventDefault()
    let next = idx
    if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = opts.length - 1
    else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') next = idx <= 0 ? opts.length - 1 : idx - 1
    else next = idx >= opts.length - 1 ? 0 : idx + 1
    opts[next]?.focus?.()
  }
}

function closeForViewport() {
  if (props.open) emit('close', 'collapse')
}

function onWindowScroll(e) {
  if (!props.open) return
  const root = panelEl.value
  const target = e?.target
  if (root && target && typeof root.contains === 'function' && root.contains(target)) return
  // 焦点移动引起的文档级滚动不关闭浮层；页面滚动容器（.app-main）滚了才收起
  if (!target || target === document || target === window
      || target === document.documentElement || target === document.body) return
  closeForViewport()
}

let bound = false
function bindListeners() {
  if (bound || typeof window === 'undefined') return
  bound = true
  window.addEventListener('keydown', onKeydown, true)
  window.addEventListener('resize', closeForViewport)
  window.addEventListener('orientationchange', closeForViewport)
  window.addEventListener('scroll', onWindowScroll, true)
  window.visualViewport?.addEventListener?.('resize', closeForViewport)
}

function unbindListeners() {
  if (!bound || typeof window === 'undefined') return
  bound = false
  window.removeEventListener('keydown', onKeydown, true)
  window.removeEventListener('resize', closeForViewport)
  window.removeEventListener('orientationchange', closeForViewport)
  window.removeEventListener('scroll', onWindowScroll, true)
  window.visualViewport?.removeEventListener?.('resize', closeForViewport)
}

watch(
  () => props.open,
  (open, old) => {
    if (open && !old) {
      bindListeners()
      nextTick(() => {
        updatePosition()
        focusInitial()
        // 测量实际高度后按真实高度上翻/钳制
        nextTick(updatePosition)
      })
    } else if (!open && old) {
      unbindListeners()
      const el = anchorEl()
      nextTick(() => {
        if (el && typeof el.focus === 'function' && document.contains(el)) {
          try { el.focus() } catch { /* 元素不可聚焦时忽略 */ }
        }
      })
    }
  },
  { immediate: true },
)

watch(
  () => [props.anchor, props.title, props.options.length, props.count],
  () => {
    if (props.open) nextTick(updatePosition)
  },
)

onBeforeUnmount(() => {
  unbindListeners()
})
</script>

<template>
  <Teleport to="body">
    <div v-if="open" class="cat-pop-mask" @click.self="emit('close', 'mask')">
      <div
        :id="dialogId"
        ref="panelEl"
        class="cat-pop cat-pop-panel"
        role="dialog"
        aria-modal="true"
        :aria-labelledby="titleId"
        :aria-describedby="notice ? noticeId : undefined"
        tabindex="-1"
        :style="{
          left: pos.left + 'px',
          top: pos.top + 'px',
          width: pos.width + 'px',
          maxHeight: pos.maxHeight + 'px',
        }"
      >
        <div class="cat-pop-head">
          <span :id="titleId" class="cat-pop-title">
            {{ title }}<template v-if="count"> · {{ count }} 个题材</template>
          </span>
          <span class="cat-pop-actions">
            <button
              v-if="clearable && hasSelection"
              class="cat-pop-close"
              type="button"
              @click="emit('clear')"
            >
              清除
            </button>
            <button class="cat-pop-close" type="button" @click="emit('close', 'collapse')">收起</button>
          </span>
        </div>
        <p v-if="notice" :id="noticeId" class="cat-pop-notice">{{ notice }}</p>
        <div v-if="options.length" class="cat-pop-tags" role="group" aria-label="子分类">
          <button
            v-for="opt in options"
            :key="opt.key"
            type="button"
            class="chip"
            data-cat-option
            :class="{ active: selectedSet.has(opt.key) }"
            :aria-pressed="selectedSet.has(opt.key)"
            @click="emit('pick', opt)"
          >
            {{ opt.name }}
          </button>
        </div>
        <div v-else class="cat-pop-empty-wrap">
          <slot name="empty"><span class="cat-pop-empty">加载中…</span></slot>
        </div>
      </div>
    </div>
  </Teleport>
</template>
