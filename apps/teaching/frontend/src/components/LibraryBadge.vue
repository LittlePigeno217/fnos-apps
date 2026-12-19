<script setup>
/**
 * 海报“已入库”小徽标。
 *
 * 只在有入库状态（in_library=true）时渲染，否则整个节点不出现、不占位。
 * 悬停 tooltip 显示来源与路径；点击优先打开 Emby 条目，folder/fnos 打开本地目录。
 */
import { computed, watch } from 'vue'
import { useLibraryBadges, LIB_PROVIDER_LABELS } from '../composables/useLibraryBadges'
import { openFolder } from '../settings/useDirPicker'
import { toast } from '../store'

const props = defineProps({
  number: { type: String, default: '' },
  /** 可选：外部已经拿到状态时直接传入，避免重复请求 */
  status: { type: Object, default: null },
})

const { statusFor, ensureNumbers } = useLibraryBadges()

const st = computed(() => props.status || statusFor(props.number))
const provider = computed(() => String(st.value?.provider || ''))
const providerLabel = computed(
  () => LIB_PROVIDER_LABELS[provider.value] || provider.value || '媒体库',
)
const tip = computed(() => {
  if (!st.value) return ''
  const parts = [`已入库 · ${providerLabel.value}`]
  if (st.value.path) parts.push(st.value.path)
  else if (st.value.title) parts.push(st.value.title)
  return parts.join('\n')
})

watch(
  () => props.number,
  (n) => {
    if (n) ensureNumbers([n])
  },
  { immediate: true },
)

async function onOpen(ev) {
  ev?.preventDefault?.()
  ev?.stopPropagation?.()
  const s = st.value
  if (!s || !s.in_library) return
  if (s.provider === 'emby') {
    if (s.open_url) {
      window.open(s.open_url, '_blank', 'noopener')
    } else {
      toast('没有配置 Emby 地址，无法打开条目', 'err')
    }
    return
  }
  if (s.path) {
    const r = await openFolder(s.path)
    if (!r.ok && r.msg) toast(r.msg, 'err')
  } else {
    toast('这条记录没有保存媒体路径', 'err')
  }
}
</script>

<template>
  <span
    v-if="st && st.in_library"
    class="lib-badge"
    role="button"
    tabindex="0"
    :title="tip"
    :aria-label="`已入库，来源 ${providerLabel}`"
    @click="onOpen"
    @keydown.enter.prevent="onOpen"
    @keydown.space.prevent="onOpen"
  >
    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
      <path d="M5 12.5l4.2 4.2L19 7" stroke-linecap="round" stroke-linejoin="round" />
    </svg>
    <span>已入库</span>
  </span>
</template>

<style scoped>
.lib-badge {
  position: absolute;
  left: 5px;
  bottom: 5px;
  z-index: 4;
  display: inline-flex;
  align-items: center;
  gap: 2px;
  height: 16px;
  padding: 0 5px 0 4px;
  border-radius: var(--r-full, 999px);
  background: rgba(245, 243, 240, 0.92);
  color: #1c1917;
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1;
  letter-spacing: 0;
  white-space: nowrap;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.28);
  pointer-events: auto;
  cursor: pointer;
  user-select: none;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast, 0.15s) var(--ease, ease),
    transform var(--t-fast, 0.15s) var(--ease, ease);
}
.lib-badge svg {
  width: 9px;
  height: 9px;
  flex: none;
  display: block;
}
.lib-badge:hover,
.lib-badge:focus-visible {
  background: #fff;
  outline: none;
}
.lib-badge:focus-visible {
  box-shadow: 0 0 0 2px var(--ac, #e3b341), 0 1px 4px rgba(0, 0, 0, 0.28);
}
@media (prefers-reduced-motion: no-preference) {
  .lib-badge:active {
    transform: scale(0.95);
  }
}
</style>
