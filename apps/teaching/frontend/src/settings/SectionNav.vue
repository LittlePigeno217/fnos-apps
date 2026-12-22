<script setup>
/**
 * 设置子页面的分区锚点导航。
 * 面板顶部一排横向 chip，点一下滚到对应配置区，长页面不用慢慢滑。
 * 吸顶在本面板的滚动容器（.nav-body）顶部，滚到哪都能快速跳。
 */
import { ref } from 'vue'

const props = defineProps({
  /** [{ label, match, nth? }]：match 为分区标题精确文本，nth 用于同名分区消歧 */
  sections: { type: Array, required: true },
})
const emit = defineEmits(['go'])
const active = ref(0)
const rootNav = ref(null)

/** 吸顶导航高度补偿：nav 的 padding 8+8 + chip 36 + border ≈ 53px */
const ANCHOR_OFFSET = 58

function pick(i) {
  const section = props.sections[i]
  active.value = i
  emit('go', section)
  const panel = rootNav.value?.closest('.merged-panel')
  const scope = panel || document
  // 优先用 CSS 选择器定位（给没有标准标题的区用），否则按标题文本匹配
  const target = section.sel
    ? scope.querySelector(section.sel)
    : [...scope.querySelectorAll('.sec-title, .merged-title')]
        .filter((t) => t.textContent.trim() === section.match)[section.nth || 0]
  if (!target) return
  const scroller = panel?.closest('.nav-body')
  if (!scroller) {
    target.scrollIntoView({ behavior: 'smooth', block: 'start' })
    return
  }
  const top =
    target.getBoundingClientRect().top -
    scroller.getBoundingClientRect().top +
    scroller.scrollTop -
    ANCHOR_OFFSET
  scroller.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
}
</script>

<template>
  <nav ref="rootNav" class="section-nav" aria-label="分区导航">
    <div class="section-nav-track">
      <button
        v-for="(s, i) in sections"
        :key="s.label + '-' + i"
        type="button"
        class="section-nav-chip"
        :class="{ on: active === i }"
        @click="pick(i)"
      >{{ s.label }}</button>
    </div>
  </nav>
</template>

<style scoped>
.section-nav {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  /* 与全站 FilterBar 同款吸顶玻璃条：横向通栏到 nav-body 边缘，内容对齐 */
  margin: 0 -16px 12px;
  padding: 8px 16px;
  background: var(--glass-1);
  backdrop-filter: saturate(140%) blur(16px);
  -webkit-backdrop-filter: saturate(140%) blur(16px);
  border-bottom: 1px solid var(--bd);
}
@supports not ((backdrop-filter: blur(1px)) or (-webkit-backdrop-filter: blur(1px))) {
  .section-nav { background: var(--bg-0); }
}
.section-nav-track {
  display: flex;
  gap: 6px;
  overflow-x: auto;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.section-nav-track::-webkit-scrollbar { display: none; }
/* 与全站 .chip 同一套筛选语言：直角小圆角、发丝骨、激活金边金字 */
.section-nav-chip {
  position: relative;
  flex: none;
  min-height: 32px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-footnote);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.section-nav-chip.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
@media (hover: hover) {
  .section-nav-chip:not(.on):hover {
    background: var(--bg-3);
    color: var(--tx-2);
  }
}
@media (pointer: coarse) {
  .section-nav { padding: 6px 16px; }
  .section-nav-track { padding: 4px 0; }
  .section-nav-chip { min-height: 36px; }
  /* 视觉仍紧凑，命中区上下扩到 44px */
  .section-nav-chip::after {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    top: 50%;
    height: var(--touch-min);
    transform: translateY(-50%);
  }
}
</style>
