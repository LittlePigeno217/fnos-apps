<script setup>
/**
 * 刮削设置 — 从「刮削与媒体库」拆出的独立入口。
 * 只含刮削本身，标题翻译与媒体库关联各自独立成面板。
 * 顶部 SectionNav 按分区顺序提供锚点直达。
 */
import ScrapePanel from './ScrapePanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back', 'open-panel'])

const sections = [
  { label: '运行状态', sel: '[data-anchor="scrape-status"]' },
  { label: '刮削设置', sel: '[data-anchor="scrape-basic"]' },
  { label: '任务范围', sel: '[data-anchor="scrape-scope"]' },
  { label: '命名方案', sel: '[data-anchor="scrape-naming"]' },
  { label: '翻译联动', sel: '[data-anchor="scrape-translate"]' },
  { label: '资料来源', sel: '[data-anchor="scrape-sources"]' },
  { label: '试一个番号', sel: '[data-anchor="scrape-test"]' },
  { label: '最近处理', sel: '[data-anchor="scrape-recent"]' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <ScrapePanel @open-panel="emit('open-panel', $event)" />
  </div>
</template>

<style scoped>
.merged-panel { display: block; }
</style>
