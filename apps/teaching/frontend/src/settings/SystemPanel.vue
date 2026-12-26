<script setup>
/**
 * 系统 — 合并「运行状态」与「缓存管理」。
 * 顶部 SectionNav 提供 6 个锚点直达，共用一处底部留白。
 */
import GeneralPanel from './GeneralPanel.vue'
import CachePanel from './CachePanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back', 'open-panel'])

const sections = [
  { label: '访问保护', sel: '[data-anchor="risk"]' },
  { label: '登录态', sel: '[data-anchor="javdb"]' },
  { label: '命令行通道', sel: '[data-anchor="cli"]' },
  { label: '缓存占用', sel: '[data-anchor="cache-usage"]' },
  { label: '缓存设置', sel: '[data-anchor="cache-settings"]' },
  { label: '清理', sel: '[data-anchor="cache-clean"]' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <GeneralPanel @back="emit('back')" />
    <CachePanel @back="emit('back')" />
  </div>
</template>

<style scoped>
.merged-panel { display: block; padding-bottom: 24px; }
.merged-panel :deep(.panel) { padding-bottom: 0; }
</style>
