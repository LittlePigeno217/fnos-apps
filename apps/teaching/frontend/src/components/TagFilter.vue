<script setup>
/**
 * 题材筛选共用模组（发现页 / 广场 / 搜索共用）。
 *
 * 内部维护标签列表的读取状态与请求序号；入口按钮通过 TagEntry 复用同一份 state，
 * 云面板（标题行 + 加载/错误/空态 + TagCloud）只在 open 时以居中浮窗呈现，
 * 浮在页面之上，不替换下面的列表。
 * 选中题材后的内容差异留给父页处理（pick 事件 + 默认插槽）。
 */
import { reactive, computed, watch, onMounted, onBeforeUnmount, nextTick, ref } from 'vue'
import { api } from '../api'
import TagCloud from './TagCloud.vue'

const props = defineProps({
  catalog: { type: Object, default: null },
  /** 当前选中的题材 id（云里高亮） */
  active: { type: String, default: '' },
  /** 只显示该 CLI 分组标签（空串=全部分组） */
  group: { type: String, default: '' },
  /** 题材云是否展开（v-model:open） */
  open: { type: Boolean, default: false },
  /** 说明前缀，如「按题材浏览」/「按题材筛选」 */
  note: { type: String, default: '按题材浏览' },
  backLabel: { type: String, default: '关闭' },
})
const emit = defineEmits(['update:open', 'pick', 'open', 'close'])

const state = reactive({
  tags: [],
  tagsLoading: false,
  tagsError: '',
  tagsLoaded: false,
})
let tagsSeq = 0
watch(() => props.catalog, (value) => { if (value) void loadTags(true) })

async function loadTags(force = false) {
  if (props.catalog) {
    state.tags = Array.isArray(props.catalog.tags) ? props.catalog.tags : []
    state.tagsLoaded = true
    state.tagsError = ''
    return
  }
  if (state.tagsLoading) return
  if (state.tagsLoaded && !force) return
  const token = ++tagsSeq
  state.tagsLoading = true
  state.tagsError = ''
  try {
    const d = await api.tags()
    if (token !== tagsSeq) return
    state.tags = Array.isArray(d?.tags) ? d.tags : []
    state.tagsLoaded = true
  } catch (e) {
    if (token !== tagsSeq) return
    state.tags = []
    state.tagsLoaded = false
    state.tagsError = e?.message || '读取失败'
  } finally {
    if (token === tagsSeq) state.tagsLoading = false
  }
}

/** 按分组过滤后的标签（空 group 保留全部；「基本」组 8 个标签与源站一致，不再隐藏 z/k） */
const filteredTags = computed(() => {
  if (!props.group) return state.tags
  return state.tags.filter((t) => (t?.group || '其他') === props.group)
})

const cloudNote = computed(() => {
  if (state.tagsLoading) return '正在读取标签…'
  if (state.tagsError) return '标签读取失败'
  const head = props.group ? `${props.note} · ${props.group}` : props.note
  return `${head}，共 ${filteredTags.value.length} 个标签`
})

const dialogRef = ref(null)
const closeBtnRef = ref(null)
let restoreEl = null

function close() {
  emit('update:open', false)
}

function pick(t) {
  emit('pick', t)
  close()
}

function onKeydown(e) {
  if (e.key !== 'Escape' || !props.open) return
  e.preventDefault()
  close()
}

function bindKey() {
  window.addEventListener('keydown', onKeydown)
}

function unbindKey() {
  window.removeEventListener('keydown', onKeydown)
}

/** 打开时通知父页做各自的清理/回顶；失败或未读过时顺手重试读取 */
watch(
  () => props.open,
  (v, old) => {
    if (v && !old) {
      emit('open')
      if (!state.tagsLoaded && !state.tagsLoading) void loadTags()
      restoreEl = document.activeElement
      bindKey()
      nextTick(() => {
        if (!props.open) return
        ;(closeBtnRef.value || dialogRef.value)?.focus?.()
      })
    } else if (!v && old) {
      emit('close')
      unbindKey()
      nextTick(() => {
        if (restoreEl && document.contains(restoreEl)) {
          try { restoreEl.focus() } catch { /* 元素不可聚焦时忽略 */ }
        }
        restoreEl = null
      })
    }
  },
)

onMounted(() => {
  if (props.open) bindKey()
  void loadTags()
})

onBeforeUnmount(() => {
  unbindKey()
})

defineExpose({ state, loadTags })
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open"
      class="tag-modal-mask"
      @click.self="close"
    >
      <div
        ref="dialogRef"
        class="tag-modal"
        role="dialog"
        aria-modal="true"
        aria-label="题材"
        tabindex="-1"
      >
        <div class="tag-head">
          <button
            ref="closeBtnRef"
            class="btn btn-sm btn-ghost"
            type="button"
            @click="close"
          >
            {{ backLabel }}
          </button>
          <p class="view-note">{{ cloudNote }}</p>
        </div>
        <div class="tag-modal-body">
          <div v-if="state.tagsLoading" class="loading-row" aria-live="polite">
            <span class="spinner"></span>
            <span>读取标签…</span>
          </div>
          <div v-else-if="state.tagsError" class="errbar">
            <span>标签读取失败：{{ state.tagsError }}</span>
            <button class="btn btn-sm btn-ghost" type="button" @click="loadTags(true)">重试</button>
          </div>
          <div v-else-if="!filteredTags.length" class="empty">
            <p class="empty-title">暂无题材标签</p>
            <p class="empty-desc">标签列表为空，可以稍后重试。</p>
          </div>
          <TagCloud
            v-else
            :key="'cloud-' + state.tags.length + '-' + (group || 'all')"
            :tags="filteredTags"
            :group="group"
            :active="active"
            @pick="pick"
          />
        </div>
      </div>
    </div>
  </Teleport>
  <!-- 父页自定义「选中题材后的内容区」 -->
  <slot :active="active" :open="open" :tags="filteredTags" :loading="state.tagsLoading" :error="state.tagsError" />
</template>

<style scoped>
.tag-modal-mask {
  position: fixed;
  inset: 0;
  /* 高于吸顶筛选栏与普通弹层，确保浮窗始终可见 */
  z-index: calc(var(--z-popup) + 30);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: max(20px, env(safe-area-inset-top)) max(16px, env(safe-area-inset-right))
    max(20px, env(safe-area-inset-bottom)) max(16px, env(safe-area-inset-left));
  box-sizing: border-box;
  background: rgba(0, 0, 0, 0.55);
  backdrop-filter: blur(2px);
  -webkit-backdrop-filter: blur(2px);
}

.tag-modal {
  display: flex;
  flex-direction: column;
  width: 100%;
  max-width: min(92vw, 520px);
  max-height: 80vh;
  max-height: min(80vh, 80dvh);
  background: var(--bg-1);
  border: 1px solid var(--bd-2);
  border-radius: var(--r-xl);
  overflow: hidden;
  box-shadow: var(--sh-3);
  outline: none;
}

.tag-head {
  flex: 0 0 auto;
  display: flex;
  align-items: center;
  gap: 12px;
  margin: 0;
  padding: 14px 16px 10px;
  border-bottom: 1px solid var(--bd);
}
.tag-head .view-note {
  margin: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.tag-modal-body {
  flex: 1 1 auto;
  min-height: 0;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  overscroll-behavior: contain;
  padding: 12px 16px 18px;
}
.tag-modal-body .tag-browser {
  padding-bottom: 4px;
}

@media (prefers-reduced-motion: no-preference) {
  .tag-modal-mask {
    animation: tag-mask-in var(--t-micro) var(--ease) both;
  }
  .tag-modal {
    animation: tag-pop var(--t-fast) var(--ease-ios) both;
  }
}
@keyframes tag-mask-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes tag-pop {
  from { transform: translateY(4px) scale(0.95); opacity: 0; }
  to { transform: translateY(0) scale(1); opacity: 1; }
}
</style>
