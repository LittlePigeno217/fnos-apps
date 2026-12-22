<script setup>
/**
 * 系统 — 合并「运行状态」与「缓存管理」。
 * 顶部 SectionNav 提供锚点直达。
 */
import { ref } from 'vue'
import GeneralPanel from './GeneralPanel.vue'
import CachePanel from './CachePanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back', 'open-panel'])

const sections = [
  { label: 'JavDB 登录态', sel: '[data-anchor="javdb"]' },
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
.merged-panel { display: block; }
</style>
