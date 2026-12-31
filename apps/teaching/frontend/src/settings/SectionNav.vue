<script setup>
/**
 * 设置子页面的分区锚点导航。
 * 面板顶部一排横向 chip，点一下滚到对应配置区，长页面不用慢慢滑。
 * 吸顶在本面板的滚动容器（.nav-body）顶部，滚到哪都能快速跳。
 */
import { ref } from 'vue'

const props = defineProps({
  /** [{ label, sel?, match?, nth? }]：优先用 sel 定位，否则按 match 精确匹配标题，nth 消歧 */
  sections: { type: Array, required: true },
})
const emit = defineEmits(['go'])
const active = ref(0)
const rootNav = ref(null)

/** 导航未能测量时的高度兜底；实际偏移随导航实时高度计算。 */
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
  const navH = rootNav.value?.getBoundingClientRect().height || ANCHOR_OFFSET
  const behavior = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
  const scroller = panel?.closest('.nav-body')
  if (!scroller) {
    target.scrollIntoView({ behavior, block: 'start' })
    return
  }
  // sticky 位于滚动容器的内容起点，需计入边框与顶部内边距，避免标题被遮住。
  const scrollerInset = scroller.clientTop + (Number.parseFloat(window.getComputedStyle(scroller).paddingTop) || 0)
  const top =
    target.getBoundingClientRect().top -
    scroller.getBoundingClientRect().top +
    scroller.scrollTop -
    navH -
    scrollerInset -
    8
  scroller.scrollTo({ top: Math.max(0, top), behavior })
}
</script>

<template>
  <nav v-sticky-fallback ref="rootNav" class="section-nav" aria-label="分区导航">
    <div class="section-nav-track">
      <button
        v-for="(s, i) in sections"
        :key="s.label + '-' + i"
        type="button"
        class="section-nav-chip"
        :class="{ on: active === i }"
        :aria-current="active === i ? 'true' : undefined"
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
  /* 32px 视觉高度加上下 6px，避免滚动容器裁掉 44px 命中区。 */
  padding: 6px 0;
  overflow-x: auto;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.section-nav-track::-webkit-scrollbar { display: none; }
/* 与全站 .chip 同一套规格：32px 高、--r-m 圆角、--fs-caption1 字号、激活金边金字 */
.section-nav-chip {
  position: relative;
  flex: none;
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 500;
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.section-nav-chip:focus-visible { outline-offset: -2px; }
/* 仅纵向扩展，左右不跨入相邻 chip 的间距。 */
.section-nav-chip::after {
  content: '';
  position: absolute;
  left: 0;
  right: 0;
  top: 50%;
  height: var(--touch-min);
  transform: translateY(-50%);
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
}
</style>
