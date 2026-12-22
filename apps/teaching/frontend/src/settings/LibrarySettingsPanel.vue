<script setup>
/**
 * 媒体库关联 — 从「刮削与媒体库」拆出的独立入口。
 * 顶部 SectionNav 按分区顺序提供锚点直达。
 */
import LibraryPanel from './LibraryPanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back'])

const sections = [
  { label: '媒体库关联', sel: '[data-anchor="library"]' },
  { label: 'Emby', sel: '[data-anchor="library-emby"]' },
  { label: '媒体目录', sel: '[data-anchor="library-dirs"]' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <LibraryPanel @back="emit('back')" />
  </div>
</template>

<style scoped>
.merged-panel { display: block; }
</style>
