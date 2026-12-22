<script setup>
/**
 * 数据源 — 合并「PT 站点」与「代理设置」。
 * 顶部 SectionNav 提供锚点直达。
 */
import SitesPanel from './SitesPanel.vue'
import ProxyPanel from './ProxyPanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back', 'open-panel'])

const sections = [
  { label: 'PT 站点', sel: '[data-anchor="sites"]' },
  { label: '代理设置', sel: '[data-anchor="proxy"]' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <SitesPanel @back="emit('back')" />
    <ProxyPanel />
  </div>
</template>

<style scoped>
.merged-panel { display: block; }
</style>
