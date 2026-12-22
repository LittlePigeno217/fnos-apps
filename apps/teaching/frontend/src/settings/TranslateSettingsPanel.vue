<script setup>
/**
 * 标题翻译 — 从「刮削与媒体库」拆出的独立入口。
 * 顶部 SectionNav 按分区顺序提供锚点直达。
 */
import TranslatePanel from './TranslatePanel.vue'
import SectionNav from './SectionNav.vue'

const sections = [
  { label: '标题翻译', sel: '[data-anchor="translate"]' },
  { label: '翻译来源', sel: '[data-anchor="translate-provider"]' },
  { label: '接口', sel: '[data-anchor="translate-api"]' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <TranslatePanel />
  </div>
</template>

<style scoped>
.merged-panel { display: block; }
</style>
