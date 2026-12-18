<script>
/*
 * 弹窗实例序号（模块作用域）：用于生成稳定的 aria-labelledby / aria-describedby id。
 */
let dialogSeq = 0
</script>

<script setup>
/**
 * 居中确认框 — 替代浏览器原生 confirm()。
 *
 * 为什么不用原生 confirm：
 *   1. 样式无法定制，和 iOS 风格界面割裂
 *   2. 移动端可能被浏览器拦截或显示成地址栏提示
 *   3. 无法做「危险操作」红色强调
 *
 * 用法：
 *   <ConfirmDialog
 *     :model-value="show"
 *     title="删除站点"
 *     message="确定删除「馒头」？"
 *     confirm-text="删除"
 *     danger
 *     @update:model-value="show = $event"
 *     @confirm="doDelete"
 *   />
 */
import { ref, computed, watch, nextTick, onUnmounted } from 'vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  title: { type: String, default: '确认' },
  message: { type: String, default: '' },
  /** 次要说明，灰色小字 */
  detail: { type: String, default: '' },
  confirmText: { type: String, default: '确定' },
  cancelText: { type: String, default: '取消' },
  /** 危险操作：确认按钮变红 */
  danger: { type: Boolean, default: false },
  loading: { type: Boolean, default: false },
})

const emit = defineEmits(['update:modelValue', 'confirm', 'cancel'])

const uid = ++dialogSeq
const titleId = `cd-title-${uid}`
const msgId = `cd-msg-${uid}`
const detailId = `cd-detail-${uid}`
const describedBy = computed(() => {
  const ids = []
  if (props.message) ids.push(msgId)
  if (props.detail) ids.push(detailId)
  return ids.join(' ') || null
})

const maskEl = ref(null)
const boxEl = ref(null)
const cancelBtn = ref(null)

/*
 * 弹层栈：与 Sheet / Lightbox 共享（Symbol 挂在 document 上），
 * 只有栈顶弹窗响应 Esc / Tab，并统一管理背景 inert 与 body 滚动锁。
 *
 * 键盘事件挂在 window 捕获阶段：比 document 捕获（Lightbox）和
 * document 冒泡（Sheet / SettingsSheet）都早；处理 Tab/Esc 时
 * preventDefault + stopImmediatePropagation，底层弹层和设置页的
 * 焦点陷阱都不会抢焦点。
 */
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
  stackEntry = { token: Symbol('confirm'), el: null }
  modalStack().push(stackEntry)
  nextTick(() => {
    if (!stackEntry) return
    stackEntry.el = maskEl.value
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
function isTopLayer() {
  const stack = modalStack()
  return !!stackEntry && stack[stack.length - 1] === stackEntry
}

const FOCUSABLE =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'

function focusables() {
  if (!boxEl.value) return []
  return [...boxEl.value.querySelectorAll(FOCUSABLE)].filter(
    (el) => el.offsetParent !== null || el === document.activeElement,
  )
}

/** Tab / Shift+Tab 在弹窗内循环（WCAG 2.1.2 无键盘陷阱） */
function trapTab(shiftKey) {
  const els = focusables()
  if (!els.length) {
    boxEl.value?.focus?.()
    return
  }
  let i = els.indexOf(document.activeElement)
  if (shiftKey) i = i <= 0 ? els.length - 1 : i - 1
  else i = i < 0 || i === els.length - 1 ? 0 : i + 1
  els[i].focus()
}

function onKey(e) {
  if (!props.modelValue) return
  if (!isTopLayer()) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopImmediatePropagation()
    // 忙时不可取消：拦住事件，但什么都不做（底层弹层也不该趁机关掉）
    if (props.loading) return
    close()
    return
  }
  if (e.key === 'Tab') {
    // 圈定焦点，同时拦住底层（Sheet / SettingsSheet）的 Tab 处理
    e.preventDefault()
    e.stopImmediatePropagation()
    trapTab(e.shiftKey)
  }
}

function bindKey() {
  window.addEventListener('keydown', onKey, true)
}

function unbindKey() {
  window.removeEventListener('keydown', onKey, true)
}

function close() {
  emit('update:modelValue', false)
  emit('cancel')
}

function onConfirm() {
  if (props.loading) return
  emit('confirm')
}

// 关闭动画期间保留 DOM；用定时器摘掉，不依赖 rAF（嵌入式窗口可能不产帧）
const leaving = ref(false)
let leaveTimer = null
let wasOpen = false
let restoreEl = null

function focusIntoDialog() {
  if (props.loading) {
    boxEl.value?.focus?.()
    return
  }
  const target = cancelBtn.value || focusables()[0] || boxEl.value
  target?.focus?.()
}

// 打开：锁 body / 注册弹层栈 / 移入焦点；关闭：解绑并归还焦点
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
      restoreEl = document.activeElement
      openLayer()
      bindKey()
      nextTick(() => {
        if (!props.modelValue) return
        syncModalLayers()
        focusIntoDialog()
      })
    } else if (wasOpen) {
      wasOpen = false
      unbindKey()
      closeLayer()
      leaving.value = true
      leaveTimer = setTimeout(() => { leaving.value = false }, 260)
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

// loading 时按钮会 disabled，焦点不能掉到弹窗外：收回容器
watch(
  () => props.loading,
  (v) => {
    if (!v || !props.modelValue) return
    nextTick(() => {
      if (!props.modelValue) return
      if (!boxEl.value?.contains(document.activeElement)) boxEl.value?.focus?.()
    })
  },
)

onUnmounted(() => {
  unbindKey()
  closeLayer()
  if (leaveTimer) clearTimeout(leaveTimer)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="modelValue || leaving"
      ref="maskEl"
      class="cd-mask"
      :class="{ 'is-leaving': leaving }"
      data-modal-layer
      @click.self="close"
    >
        <div
          ref="boxEl"
          class="cd-box"
          role="alertdialog"
          aria-modal="true"
          tabindex="-1"
          :aria-labelledby="titleId"
          :aria-describedby="describedBy"
        >
          <div class="cd-head">
            <h2 :id="titleId" class="cd-title">{{ title }}</h2>
            <p v-if="message" :id="msgId" class="cd-msg">{{ message }}</p>
            <p v-if="detail" :id="detailId" class="cd-detail">{{ detail }}</p>
            <!--
              ⚠️ 2026-12-10 加默认插槽
              删除下载任务需要「同时删除文件」勾选框。原来这个组件只有
              title/message/detail 三个文本位，塞不进表单控件。
              加插槽后不影响现有调用（不传 slot 时渲染为空）。
            -->
            <div v-if="$slots.default" class="cd-extra">
              <slot />
            </div>
          </div>
          <div class="cd-actions">
            <button
              ref="cancelBtn"
              type="button"
              class="cd-btn cd-cancel"
              :disabled="loading"
              @click="close"
            >
              {{ cancelText }}
            </button>
            <button
              type="button"
              class="cd-btn cd-ok"
              :class="{ 'is-danger': danger }"
              :disabled="loading"
              @click="onConfirm"
            >
              <span v-if="loading" class="cd-spin" />
              {{ loading ? '处理中…' : confirmText }}
            </button>
          </div>
        </div>
    </div>
  </Teleport>
</template>

<style scoped>
.cd-mask {
  position: fixed;
  inset: 0;
  /* 高于全屏页和抽屉，确保一定可见 */
  z-index: calc(var(--z-popup, 400) + 20);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(0, 0, 0, 0.55);
  backdrop-filter: blur(2px);
  -webkit-backdrop-filter: blur(2px);
}

.cd-box {
  width: 100%;
  max-width: 300px;
  background: var(--bg-1);
  border: 1px solid var(--bd-2);
  border-radius: var(--r-xl);
  overflow: hidden;
  box-shadow: var(--sh-3);
  outline: none;
}

.cd-head {
  padding: 22px 20px 18px;
  text-align: center;
}

.cd-title {
  margin: 0;
  font-size: var(--fs-headline);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1.35;
}

.cd-msg {
  margin: 8px 0 0;
  font-size: var(--fs-footnote);
  color: var(--tx-2);
  line-height: 1.5;
  word-break: break-word;
}

.cd-detail {
  margin: 6px 0 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.45;
}

/* 插槽区：给调用方塞表单控件（如「同时删除文件」勾选） */
.cd-extra {
  margin-top: 12px;
}

.cd-actions {
  display: flex;
  border-top: 1px solid var(--bd);
}

.cd-btn {
  flex: 1;
  min-height: 50px;
  border: none;
  background: transparent;
  font-family: inherit;
  font-size: var(--fs-body);
  color: var(--tx-2);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease);
}
.cd-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.cd-btn:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: -2px;
}

.cd-cancel {
  border-right: 1px solid var(--bd);
  font-weight: 500;
}
.cd-cancel:active {
  background: var(--bg-2);
}

/* 主操作：纸白填充 + 墨色字；危险操作用朱色强调 */
.cd-ok {
  background: var(--paper);
  color: var(--ink);
  font-weight: 650;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.cd-ok:active {
  opacity: 0.85;
}
.cd-ok.is-danger {
  background: var(--err);
  color: var(--paper);
}

.cd-spin {
  width: 12px;
  height: 12px;
  border: 1.6px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: cd-rotate 0.7s linear infinite;
}
@keyframes cd-rotate {
  to {
    transform: rotate(360deg);
  }
}

/* 过渡：进出场都走 CSS keyframes，离场 DOM 由 setTimeout 兜底摘掉 */
@media (prefers-reduced-motion: no-preference) {
  .cd-mask {
    animation: cd-mask-in 0.16s var(--ease) both;
  }
  .cd-mask.is-leaving {
    animation: cd-mask-out 0.18s var(--ease-in) both;
    pointer-events: none;
  }
  .cd-box {
    animation: cd-pop 0.22s var(--ease-ios) both;
  }
  .cd-mask.is-leaving .cd-box {
    animation: cd-pop-out 0.18s var(--ease-in) both;
  }
}
@keyframes cd-mask-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes cd-mask-out {
  from { opacity: 1; }
  to { opacity: 0; }
}
@keyframes cd-pop {
  from {
    transform: translateY(4px) scale(0.9);
    opacity: 0;
  }
  to {
    transform: translateY(0) scale(1);
    opacity: 1;
  }
}
@keyframes cd-pop-out {
  from {
    transform: translateY(0) scale(1);
    opacity: 1;
  }
  to {
    transform: translateY(3px) scale(0.94);
    opacity: 0;
  }
}
</style>
