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
  reloading: { type: Boolean, default: false },
  reloadDisabled: { type: Boolean, default: false },
  reloadLabel: { type: String, default: '刷新列表' },
  reloadBusyLabel: { type: String, default: '正在刷新' },
  /** 让最后一行分类铺满整行（如广场的类型行，tab 多需占满宽度） */
  typeRowFull: { type: Boolean, default: false },
})
import { ref, watch, nextTick } from 'vue'
const emit = defineEmits(['toggle-more', 'reload'])
/** 折叠（吸顶单行）态下的「展开」悬浮条：与吸顶时同一条横滑筛选，浮在吸顶栏正下方 */
const expandOpen = ref(false)
const barEl = ref(null)
const expandTop = ref(0)
function measureExpandTop() {
  const r = barEl.value?.getBoundingClientRect()
  expandTop.value = r ? Math.round(r.bottom + 6) : 0
}
function openExpand() {
  measureExpandTop()
  expandOpen.value = true
}
// 选筛选项会让列表回顶（stuck 变 false、吸顶栏恢复多行）：悬浮条跟随吸顶栏正下方
watch(() => props.stuck, () => {
  if (expandOpen.value) nextTick(() => requestAnimationFrame(measureExpandTop))
})
</script>

<template>
  <div ref="barEl" class="filters" :class="{ stuck, 'sticky-bar': stuck }">
    <div class="filters-inner" :class="{ 'type-row-full': typeRowFull }">
      <slot />
    </div>
    <slot v-if="tagPlacement === 'bar'" name="tag" />
    <button
      v-if="stuck && showMore"
      class="bar-expand"
      type="button"
      aria-label="展开分类栏"
      :aria-expanded="expandOpen"
      @click="openExpand"
    >
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
        <path d="M6 9l6 6 6-6" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
    </button>
    <Teleport to="body">
      <div v-if="expandOpen" class="bar-expand-mask" @click.self="expandOpen = false">
        <div
          class="bar-expand-drop"
          :style="{ top: expandTop + 'px' }"
          role="dialog"
          aria-label="分类筛选"
        >
          <div class="bar-expand-strip">
            <slot />
            <slot name="more" />
          </div>
        </div>
      </div>
      <button
        v-if="showMore"
        class="more-fab"
        :class="{ active: moreActive, open: moreOpen }"
        type="button"
        :aria-expanded="moreOpen"
        aria-label="更多筛选"
        @click="emit('toggle-more')"
      >
        <svg v-if="!moreOpen" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M4 6h16M7 12h10M10 18h4" stroke-linecap="round" />
        </svg>
        <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
        </svg>
      </button>
      <div v-if="showMore && moreOpen" class="more-fab-mask" @click.self="emit('toggle-more')">
        <div class="more-fab-panel" role="dialog" aria-label="更多筛选">
          <div class="more-fab-head">
            <span class="more-fab-title">更多筛选</span>
            <button class="more-fab-done" type="button" @click="emit('toggle-more')">完成</button>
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
  </div>

</template>

<style scoped>
/* ---------- 筛选栏骨架：下滑悬浮吸顶 ---------- */
.filters {
  position: sticky;
  /* 锚点：更多筛选按钮 absolute 悬浮在此 */
  top: var(--safe-t);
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
  color: var(--tx-4);
  font-weight: 600;
}

@media (max-width: 899px) {
  :deep(.filters-break) { display: none; }
  /* 手机端筛选栏按钮收小一档，减少占用高度 */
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
}
/* 吸顶合并：任何屏宽下，下滑悬浮态把分类栏压成一行横滑，回顶自动恢复两行。
   题材/更多/刷新固定在右侧不随滚动走。放在 media 外，桌面端同样生效。 */
.filters.stuck {
  align-items: center;
  overflow: visible;
}
.filters.stuck .filters-inner {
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
.filters.stuck .filters-inner::-webkit-scrollbar { display: none; }
.filters.stuck :deep(.filters-row) {
  flex: none;
  overflow: visible;
  max-width: none;
}
/* 吸顶时覆盖「类型行铺满」规则，让两行并排成一行横滑 */
.filters.stuck .filters-inner.type-row-full :deep(.filters-row:last-of-type) {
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
@media (max-width: 899px) and (prefers-reduced-motion: no-preference) {
  .filters.stuck .filters-inner {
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
}
.bar-expand svg { width: 16px; height: 16px; }
.bar-expand:active { background: var(--bg-3); color: var(--tx-1); }
.bar-expand-mask {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-sticky) + 3);
  background: rgba(0, 0, 0, 0.25);
}
.bar-expand-drop {
  position: absolute;
  left: 8px;
  right: 8px;
  padding: 6px 8px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: var(--bg-1);
  box-shadow: 0 10px 26px rgba(0, 0, 0, 0.35);
}
/* 与吸顶折叠态同一条：一行横滑全部筛选 */
.bar-expand-strip {
  display: flex;
  flex-wrap: nowrap;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
  mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
}
.bar-expand-strip::-webkit-scrollbar { display: none; }
.bar-expand-strip :deep(.filters-row) {
  flex: none;
  width: auto;
  max-width: none;
  flex-wrap: nowrap;
  overflow: visible;
}
.bar-expand-strip :deep(.filters-break) { display: none; }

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
.more-fab.active {
  color: var(--ac);
  border-color: var(--ac-dim, var(--ac));
}
.more-fab-mask {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-sticky) + 3);
  background: rgba(0, 0, 0, 0.4);
  display: flex;
  align-items: flex-end;
}
.more-fab-panel {
  width: 100%;
  max-height: 72vh;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  padding: 12px 16px calc(18px + env(safe-area-inset-bottom));
  background: var(--bg-1);
  border-top: 1px solid var(--bd);
  border-radius: var(--r-l) var(--r-l) 0 0;
  box-shadow: 0 -10px 30px rgba(0, 0, 0, 0.35);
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
  border: none;
  background: transparent;
  color: var(--ac);
  font-size: var(--fs-footnote);
  font-weight: 600;
  padding: 4px 8px;
  cursor: pointer;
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
  .filters :deep(.chip)::after {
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
  .more-entry::after {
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
</style>
