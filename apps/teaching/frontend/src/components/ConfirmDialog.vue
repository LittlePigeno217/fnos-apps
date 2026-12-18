<script>
/*
 * ESC 顶层栈：必须放普通 <script> 块（模块作用域），不能放 <script setup>。
 * <script setup> 的顶层代码每个组件实例都会执行一遍，栈会变成各管各的，
 * 叠着多个确认框时就无法判断谁在最上层。
 */
const dialogStack = []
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
import { ref, watch, onUnmounted } from 'vue'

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

/*
 * ESC 支持 + 顶层判定。
 *
 * 为什么用 window 捕获阶段：
 *   Sheet 的 keydown 挂在 document 冒泡阶段，Lightbox 挂在 document 捕获阶段。
 *   window 捕获阶段先于它们执行，这里 preventDefault + stopImmediatePropagation
 *   后，底层的抽屉/灯箱就不会跟着响应。
 *
 * 为什么用模块级栈（见上方 dialogStack）：
 *   同一时刻可能叠着多个 ConfirmDialog（设置页自带的 + ConfirmHost）。
 *   只有最后打开的那个（栈顶）响应 ESC，其余一律不处理。
 */
const uid = ++dialogSeq

function onKey(e) {
  if (e.key !== 'Escape') return
  if (dialogStack[dialogStack.length - 1] !== uid) return
  // 忙时不可取消：拦住事件，但什么都不做（底层弹层也不该趁机关掉）
  e.preventDefault()
  e.stopImmediatePropagation()
  if (props.loading) return
  close()
}

function bindKey() {
  if (!dialogStack.includes(uid)) dialogStack.push(uid)
  window.addEventListener('keydown', onKey, true)
}

function unbindKey() {
  const i = dialogStack.indexOf(uid)
  if (i >= 0) dialogStack.splice(i, 1)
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

// 打开时锁 body 滚动 + 监听 ESC
watch(
  () => props.modelValue,
  (v) => {
    if (leaveTimer) {
      clearTimeout(leaveTimer)
      leaveTimer = null
    }
    document.body.style.overflow = v ? 'hidden' : ''
    if (v) {
      wasOpen = true
      leaving.value = false
      bindKey()
    } else if (wasOpen) {
      wasOpen = false
      unbindKey()
      leaving.value = true
      leaveTimer = setTimeout(() => { leaving.value = false }, 260)
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  unbindKey()
  if (leaveTimer) clearTimeout(leaveTimer)
  document.body.style.overflow = ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="modelValue || leaving" class="cd-mask" :class="{ 'is-leaving': leaving }" @click.self="close">
        <div class="cd-box" role="alertdialog" aria-modal="true">
          <div class="cd-head">
            <div class="cd-title">{{ title }}</div>
            <div v-if="message" class="cd-msg">{{ message }}</div>
            <div v-if="detail" class="cd-detail">{{ detail }}</div>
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
            <button class="cd-btn cd-cancel" :disabled="loading" @click="close">
              {{ cancelText }}
            </button>
            <button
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
  background: var(--bg-1, #1c1c1e);
  border-radius: 16px;
  overflow: hidden;
  box-shadow: 0 16px 48px rgba(0, 0, 0, 0.5);
}

.cd-head {
  padding: 22px 20px 18px;
  text-align: center;
}

.cd-title {
  font-size: var(--fs-headline, 1rem);
  font-weight: 600;
  color: var(--tx-1, #fff);
  line-height: 1.35;
}

.cd-msg {
  margin-top: 8px;
  font-size: var(--fs-footnote, 0.82rem);
  color: var(--tx-2, #aeaeb2);
  line-height: 1.5;
  word-break: break-word;
}

.cd-detail {
  margin-top: 6px;
  font-size: var(--fs-caption1, 0.75rem);
  color: var(--tx-4, #8e8e93);
  line-height: 1.45;
}

/* 插槽区：给调用方塞表单控件（如「同时删除文件」勾选） */
.cd-extra {
  margin-top: 12px;
}

.cd-actions {
  display: flex;
  border-top: 1px solid var(--bd, rgba(255, 255, 255, 0.1));
}

.cd-btn {
  flex: 1;
  min-height: 50px;
  border: none;
  background: transparent;
  font-size: var(--fs-body, 1rem);
  color: var(--ac, #0a84ff);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.cd-btn:active {
  background: rgba(255, 255, 255, 0.06);
}
.cd-btn:disabled {
  opacity: 0.5;
}

.cd-cancel {
  border-right: 1px solid var(--bd, rgba(255, 255, 255, 0.1));
  font-weight: 400;
}

.cd-ok {
  font-weight: 600;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.cd-ok.is-danger {
  color: var(--err, #ff453a);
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
    animation: cd-mask-in 0.18s ease both;
  }
  .cd-mask.is-leaving {
    animation: cd-mask-out 0.2s ease both;
    pointer-events: none;
  }
  .cd-box {
    animation: cd-pop 0.22s cubic-bezier(0.2, 0.9, 0.3, 1.2) both;
  }
  .cd-mask.is-leaving .cd-box {
    animation: cd-pop-out 0.2s ease both;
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
    transform: scale(0.88);
    opacity: 0;
  }
  to {
    transform: scale(1);
    opacity: 1;
  }
}
@keyframes cd-pop-out {
  from {
    transform: scale(1);
    opacity: 1;
  }
  to {
    transform: scale(0.92);
    opacity: 0;
  }
}
</style>
