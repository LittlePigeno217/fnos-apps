<script setup>
/**
 * 分类栏共用骨架（发现页 / 广场共用）。
 *
 * 默认插槽放各页差异化的筛选 rows（发现页：浏览 + 类型；广场：站点 + 类型）；
 * #tag 放题材入口（tagPlacement='bar' 时渲染在栏内，'drawer' 时由父页放进 #more 抽屉）；
 * #more 为「更多筛选」抽屉内容。
 */
const props = defineProps({
  stuck: { type: Boolean, default: false },
  tagPlacement: { type: String, default: 'bar' },
  showMore: { type: Boolean, default: false },
  /** 是否显示刷新按钮（下载页自带轮询，不需要手动刷新） */
  showReload: { type: Boolean, default: true },
  moreActive: { type: Boolean, default: false },
  moreOpen: { type: Boolean, default: false },
  /** 更多筛选已选条件数：>0 时悬浮球显示数字角标 */
  moreCount: { type: Number, default: 0 },
  reloading: { type: Boolean, default: false },
  reloadDisabled: { type: Boolean, default: false },
  reloadLabel: { type: String, default: '刷新列表' },
  reloadBusyLabel: { type: String, default: '正在刷新' },
  /** 让最后一行分类铺满整行（如广场的类型行，tab 多需占满宽度） */
  typeRowFull: { type: Boolean, default: false },
})
import { ref, watch, nextTick, onMounted, onUnmounted } from 'vue'
const emit = defineEmits(['toggle-more', 'reload'])
/** 折叠（吸顶单行）态下的「展开」悬浮面板：挂在分类栏内、绝对定位贴栏底（top:100%），随栏伸缩自动贴合 */
const expandOpen = ref(false)
const morePanel = ref(null)
const expandPanel = ref(null)
const moreFab = ref(null)
let restoreMoreFocus = false

/** 抽屉内部关闭（完成/遮罩/Esc）：emit 后把焦点还给悬浮球；父页主动关闭不抢焦点 */
function closeMore() {
  restoreMoreFocus = true
  if (typeof emit === 'function') emit('toggle-more')
}

/** FE-24：弹层打开聚焦到面板，Esc 关闭，Tab 在面板内循环 */
function focusableIn(el) {
  if (!el || typeof el.querySelectorAll !== 'function') return []
  return [...el.querySelectorAll('button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])')]
    .filter((n) => !n.disabled && n.getAttribute('aria-hidden') !== 'true')
}
function focusFirstIn(el) {
  const list = focusableIn(el)
  ;(list[0] || el)?.focus?.()
}
function onKeydown(e) {
  if (e.key === 'Escape') {
    if (props.moreOpen && typeof emit === 'function') closeMore()
    else if (expandOpen.value) expandOpen.value = false
    return
  }
  if (e.key !== 'Tab') return
  const el = props.moreOpen ? morePanel.value : expandOpen.value ? expandPanel.value : null
  if (!el) return
  const list = focusableIn(el)
  if (!list.length) return
  const first = list[0]
  const last = list[list.length - 1]
  const active = typeof document !== 'undefined' ? document.activeElement : null
  if (e.shiftKey && (active === first || !el.contains(active))) {
    e.preventDefault()
    last.focus()
  } else if (!e.shiftKey && (active === last || !el.contains(active))) {
    e.preventDefault()
    first.focus()
  }
}
watch(() => props.moreOpen, (open, was) => {
  if (open) {
    restoreMoreFocus = false
    nextTick(() => focusFirstIn(morePanel.value))
  } else if (was) {
    const restore = restoreMoreFocus
    restoreMoreFocus = false
    if (restore) nextTick(() => moreFab.value?.focus?.())
  }
})
watch(expandOpen, (open) => {
  if (open) nextTick(() => focusFirstIn(expandPanel.value))
})
onMounted(() => {
  if (typeof document !== 'undefined') document.addEventListener('keydown', onKeydown)
})
onUnmounted(() => {
  if (typeof document !== 'undefined') document.removeEventListener('keydown', onKeydown)
})
</script>

<template>
  <div v-sticky-fallback class="filters" :class="{ stuck, 'sticky-bar': stuck, 'expand-open': expandOpen }">
    <div class="filters-inner" :class="{ 'type-row-full': typeRowFull }">
      <slot />
    </div>
    <slot v-if="tagPlacement === 'bar'" name="tag" />
    <button
      v-if="stuck && showMore"
      class="bar-expand"
      :class="{ open: expandOpen }"
      type="button"
      :aria-label="expandOpen ? '收起分类栏' : '展开分类栏'"
      :aria-expanded="expandOpen"
      @click="expandOpen = !expandOpen"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <path d="M6 9l6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
    <Teleport to="body">
      <div v-if="expandOpen" class="bar-expand-mask" @click.self="expandOpen = false" />
      <button
        v-if="showMore"
        ref="moreFab"
        class="more-fab"
        :class="{ active: moreActive, open: moreOpen }"
        type="button"
        :aria-expanded="moreOpen"
        :aria-label="moreCount > 0 ? `更多筛选，已选 ${moreCount} 项` : '更多筛选'"
        @click="emit('toggle-more')"
      >
        <svg v-if="!moreOpen" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M4 6h16M7 12h10M10 18h4" stroke-linecap="round" />
        </svg>
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
        </svg>
        <span v-if="moreCount > 0" class="more-fab-badge" aria-hidden="true">{{ moreCount }}</span>
      </button>
      <div v-if="showMore && moreOpen" class="more-fab-mask" @click.self="closeMore()">
        <div ref="morePanel" class="more-fab-panel" role="dialog" aria-modal="true" aria-label="更多筛选" tabindex="-1">
          <div class="more-fab-head">
            <span class="more-fab-title">更多筛选</span>
            <button class="more-fab-done" type="button" @click="closeMore()">完成</button>
          </div>
          <slot name="more" />
        </div>
      </div>
    </Teleport>
    <button
      v-if="showReload"
      class="reload"
      :class="{ spinning: reloading }"
      type="button"
      :disabled="reloading || reloadDisabled"
      :aria-label="reloading ? reloadBusyLabel : reloadLabel"
      :title="reloading ? reloadBusyLabel : reloadLabel"
      @click="emit('reload')"
    >
      <span v-if="reloading" class="spinner spinner-sm" aria-hidden="true" />
      <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <path d="M20 11a8 8 0 1 0 -2.3 5.7" stroke-linecap="round" />
        <path d="M20 4v7h-7" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
    <div v-if="expandOpen" ref="expandPanel" class="bar-expand-drop" role="dialog" aria-modal="true" aria-label="分类筛选" tabindex="-1">
      <div class="filters-inner bar-expand-inner" :class="{ 'type-row-full': typeRowFull }">
        <slot />
      </div>
    </div>
  </div>

</template>

<style scoped>
/* ---------- 筛选栏骨架：下滑悬浮吸顶 ---------- */
.filters {
  position: sticky;
  /* 锚点：更多筛选按钮 absolute 悬浮在此 */
  /* 抵消 .app-main 顶部留白（--main-pt），滚动后真正贴到安全区下沿 */
  top: calc(-1 * var(--main-pt));
  z-index: var(--z-sticky);
  isolation: isolate; /* 独立层叠上下文：吸顶时永远压在海报之上，不被卡片角标盖住 */
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-block: 0 12px;
  padding-block: 4px;
  /* 与页面同色实底：sticky 在 scrollTop ~12 就生效，而 stuck 要 >60 才触发；
     这中间几十像素会「已粘住但没背景」，海报滚过来透出看起来像重叠 */
  background-color: var(--ink);
  border-bottom: 1px solid transparent;
  transition: padding var(--t-view) var(--ease-out),
    background-color var(--t-view) var(--ease-out),
    border-bottom-color var(--t-view) var(--ease-out);
}
.filters.sticky-bar {
  background: transparent;
  border-bottom-color: transparent;
}
.filters.stuck {
  padding-block: 8px;
  /* 实底（不透明）：fnOS WebView 可能不支持 backdrop-filter，用实底防止滚动的海报透出 */
  background-color: var(--bg-1);
  border-bottom-color: var(--bd);
  box-shadow: 0 6px 16px rgba(0, 0, 0, 0.18);
}
@media (prefers-reduced-motion: reduce) {
  .filters { transition: none; }
}
.filters-inner {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  overflow: hidden;
  padding-left: 13px;
  transition: opacity var(--t-fast) var(--ease-out), transform var(--t-fast) var(--ease-out);
}

/* 插槽内容（各页 rows / 分隔 / 维度标签）：祖先带本组件 scope 属性，用 :deep 命中 */
:deep(.filters-row) {
  display: flex;
  flex: 0 1 auto;
  min-width: 0;
  max-width: 100%;
  gap: 8px;
  align-items: center;
  overflow-x: auto;
  scrollbar-width: none;
}
:deep(.filters-row::-webkit-scrollbar) { display: none; }
/* 最后一行分类铺满整行并换行（广场类型行 tab 多） */
.filters-inner.type-row-full :deep(.filters-row:last-of-type) {
  flex: 1 1 100%;
  width: 100%;
}
.filters-inner.type-row-full :deep(.filters-break) {
  display: none;
}
:deep(.filters-row > *) {
  scroll-snap-align: start;
}
:deep(.filters-break) {
  flex: none;
  align-self: center;
  width: 1px;
  height: 16px;
  background: var(--bd-2);
}
:deep(.dim-tag) {
  flex: none;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  font-weight: 500;
  padding-right: 2px;
  white-space: nowrap;
}

@media (max-width: 767px) {
  :deep(.filters-break) { display: none; }
  /* 手机端筛选栏按钮放大一档到 34px，便于点按（与设置页筛选栏同步） */
  .filters :deep(.chip) {
    height: 34px;
    min-height: 34px;
    padding: 0 9px;
    font-size: var(--fs-caption1);
  }
  .filters .more-entry {
    height: 34px;
    min-height: 34px;
    padding: 0 8px;
  }
  .filters .reload {
    width: 34px;
    min-width: 34px;
    height: 34px;
    min-height: 34px;
  }
  .filters .bar-expand {
    width: 34px;
    height: 34px;
    min-height: 34px;
  }
}
/* 吸顶合并：任何屏宽下，下滑悬浮态把分类栏压成一行横滑，回顶自动恢复两行。
   题材/更多/刷新固定在右侧不随滚动走。放在 media 外，桌面端同样生效。 */
.filters.stuck {
  align-items: center;
  overflow: visible;
}
.filters.stuck > .filters-inner {
  flex: 1;
  min-width: 0;
  width: auto;
  max-width: none;
  flex-wrap: nowrap;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
  mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
}
.filters.stuck > .filters-inner::-webkit-scrollbar { display: none; }
.filters.stuck > .filters-inner :deep(.filters-row) {
  flex: none;
  flex-wrap: nowrap;
  overflow: visible;
  max-width: none;
}
/* 吸顶时覆盖「类型行铺满」规则，让两行并排成一行横滑 */
.filters.stuck > .filters-inner.type-row-full :deep(.filters-row:last-of-type) {
  flex: none;
  width: auto;
}
.filters.stuck :deep(.filters-break) { display: none; }
.filters.stuck :deep(.tag-entry),
.filters.stuck .more-entry,
.filters.stuck .reload {
  flex: none;
  align-self: center;
}
/* 吸顶瞬间从两行切到单行时给内容一个轻微收拢，减少布局跳变感 */
@media (max-width: 767px) and (prefers-reduced-motion: no-preference) {
  .filters.stuck > .filters-inner {
    animation: filters-settle var(--t-view) var(--ease-out) both;
  }
}
@keyframes filters-settle {
  from { transform: translateY(-4px); }
  to { transform: translateY(0); }
}

/* ---------- 「更多筛选」入口按钮 ---------- */
.more-entry {
  /* 文档流占位：与行内容同排（第一行右端），行滚动内容不会从按钮下穿过 */
  position: relative;
  align-self: flex-start;
  display: flex;
  align-items: center;
  gap: 4px;
  height: 32px;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 600;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.more-entry:hover {
  background: var(--bg-3);
  border-color: var(--bd-2);
  color: var(--tx-1);
}
.more-entry.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
.more-entry svg {
  width: 14px;
  height: 14px;
}
@media (prefers-reduced-motion: reduce) {
  .more-entry { transition: none; }
}

/* ---------- 吸顶折叠态：最右侧「展开」按钮 + 悬浮全量面板 ---------- */
.bar-expand {
  position: relative;
  flex: none;
  align-self: center;
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-2);
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.bar-expand:not(.open):hover {
  background: var(--bg-3);
  border-color: var(--bd-2);
  color: var(--tx-1);
}
.bar-expand svg { width: 16px; height: 16px; transition: transform var(--t-fast) var(--ease-out); }
.bar-expand.open {
  background: var(--bg-3);
  color: var(--tx-1);
}
.bar-expand.open svg { transform: rotate(180deg); }
.bar-expand:active { background: var(--bg-3); color: var(--tx-1); }
.bar-expand-mask {
  position: fixed;
  inset: 0;
  /* 在吸顶栏（z-sticky）之下：吸顶栏不被压暗，与展开面板同色拼成一个整体 */
  z-index: calc(var(--z-sticky) - 1);
  background: rgba(0, 0, 0, 0.25);
}
.bar-expand-drop {
  /* 展开面板：占据折叠栏位置，从第一行筛选开始显示 */
  position: absolute;
  top: 0;
  left: 0;
  right: 0;
  z-index: 1;
  max-height: 70vh;
  max-height: min(70vh, calc(100dvh - var(--safe-t) - 64px));
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 4px 0 8px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  box-shadow: 0 12px 24px rgba(0, 0, 0, 0.25);
}
/* 展开时折叠栏整行让位：面板从第一行筛选直接开始显示（避免「浏览」等重复行） */
.filters.expand-open {
  padding-block: 0;
  background: transparent;
  border-bottom-color: transparent;
  box-shadow: none;
}
.filters.expand-open > .filters-inner,
.filters.expand-open > .bar-expand {
  display: none;
}
/* 展开内容 = 分类栏原始三行排版（不挤页面空间，悬浮盖在页面之上） */
.bar-expand-inner {
  padding-right: 13px;
}

/* ---------- 更多筛选悬浮球（右下角） ---------- */
.more-fab {
  position: fixed;
  right: calc(14px + env(safe-area-inset-right));
  /* 页签栏（--tabbar-h 56px + 安全区）上方，不与页签重叠 */
  bottom: calc(var(--tabbar-h) + var(--safe-b) + 14px);
  z-index: calc(var(--z-sticky) + 2);
  width: 52px;
  height: 52px;
  min-height: 52px;
  padding: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 50%;
  border: 1px solid var(--bd-2);
  background: var(--bg-1);
  color: var(--tx-2);
  box-shadow: 0 6px 18px rgba(0, 0, 0, 0.28);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.more-fab svg { width: 22px; height: 22px; }
.more-fab-badge {
  position: absolute;
  top: 2px;
  right: 2px;
  min-width: 18px;
  height: 18px;
  padding: 0 4px;
  box-sizing: border-box;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border-radius: 9px;
  background: var(--verd);
  color: var(--ink);
  font-size: var(--fs-caption1);
  font-weight: 700;
  line-height: 1;
  pointer-events: none;
}
.more-fab.active {
  color: var(--ac);
  border-color: var(--ac-dim, var(--ac));
}
.more-fab:not(.active):hover {
  background: var(--bg-3);
  border-color: var(--bd-2);
  color: var(--tx-1);
}
.more-fab-mask {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-sticky) + 3);
  background: rgba(0, 0, 0, 0.4);
  display: flex;
  align-items: flex-end;
  justify-content: center;
}
.more-fab-panel {
  width: 100%;
  max-width: 640px;
  max-height: 72vh;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 12px 16px calc(18px + env(safe-area-inset-bottom));
  background: var(--bg-1);
  border-top: 1px solid var(--bd);
  border-radius: var(--r-l) var(--r-l) 0 0;
  box-shadow: 0 -10px 30px rgba(0, 0, 0, 0.35);
  box-sizing: border-box;
}
.more-fab-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 10px;
}
.more-fab-title {
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
}
.more-fab-done {
  position: relative;
  border: none;
  background: transparent;
  color: var(--ac);
  font-size: var(--fs-footnote);
  font-weight: 600;
  padding: 4px 8px;
  cursor: pointer;
}
.more-fab-done:hover {
  color: var(--tx-1);
}
.more-fab-panel :deep(.filters-row) {
  flex: none;
  width: 100%;
  flex-wrap: wrap;
  overflow-x: auto;
}

/* ---------- 更多筛选抽屉 ---------- */
.more-panel {
  /* 高于 .filters（z-sticky=100，含悬浮的更多按钮 z=2）：吸顶滚动时面板从按钮下方穿过，避免重叠 */
  position: relative;
  z-index: 101;
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: -4px 0 12px;
  padding: 10px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--glass-1);
}
.more-panel :deep(.filters-row) {
  flex: none;
  width: 100%;
  flex-wrap: wrap;
  overflow-x: auto;
}

/* ---------- 刷新按钮 ---------- */
.reload {
  position: relative;
  flex: none;
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  display: flex;
  align-items: center;
  justify-content: center;
  transition: color var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.reload svg {
  width: 15px;
  height: 15px;
}
.reload:active {
  color: var(--tx-1);
}
.reload:disabled {
  opacity: 0.45;
  cursor: default;
}
.reload.spinning {
  color: var(--verd);
}
@media (prefers-reduced-motion: no-preference) {
  .reload:active {
    transform: scale(0.94);
  }
}
@media (pointer: coarse) {
  /* 触屏命中区 44px：视觉高度保持 34px，容器留出隐形余量避免 overflow 裁掉伪元素 */
  .filters-inner,
  :deep(.filters-row) {
    padding-block: 5px;
    margin-block: -5px;
  }
  .filters :deep(.chip)::after,
  .more-fab-panel :deep(.chip)::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
  .reload {
    height: var(--touch-min);
    min-height: var(--touch-min);
    width: var(--touch-min);
    min-width: var(--touch-min);
    box-sizing: border-box;
  }
  .more-entry {
    height: var(--touch-min);
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
  .reload::after,
  .more-entry::after,
  .bar-expand::after,
  .more-fab-done::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

/* ---------- 桌面/平板宽屏断点：筛选栏布局与悬浮控件 ---------- */
@media (min-width: 768px) {
  .more-fab {
    right: calc(20px + env(safe-area-inset-right));
    width: 48px;
    height: 48px;
    min-height: 48px;
  }
  /* 桌面宽屏才允许行内换行（手机/平板保留原单行横滑排版） */
  .filters-inner :deep(.filters-row),
  .bar-expand-drop :deep(.filters-row) {
    flex-wrap: wrap;
    overflow-x: visible;
    max-width: 100%;
    row-gap: 8px;
  }
  .more-fab-mask {
    padding: 0 24px 24px;
    box-sizing: border-box;
  }
  .more-fab-panel {
    max-width: 640px;
    max-height: min(72vh, calc(100dvh - 48px));
    border: 1px solid var(--bd);
    border-radius: var(--r-l);
  }
}

/* 桌面端指针悬停态（触屏不触发） */
@media (hover: hover) and (pointer: fine) {
  .filters-inner :deep(.chip:not(.active):hover),
  .more-fab-panel :deep(.chip:not(.active):hover) {
    background: var(--bg-3);
    border-color: var(--bd-2);
    color: var(--tx-1);
  }
}
</style>
