<script setup>
/**
 * 下载设置 — 合并「订阅规则」与「下载配置」。
 * DownloaderPanel 内已内嵌 DownloadPanel（下载偏好），这里只做组合。
 * 顶部 SectionNav 按分区顺序提供锚点直达。
 */
import RulePanel from './RulePanel.vue'
import DownloaderPanel from './DownloaderPanel.vue'
import SectionNav from './SectionNav.vue'

const emit = defineEmits(['back', 'open-panel'])

const sections = [
  { label: '下载器', sel: '[data-anchor="downloaders"]' },
  { label: '下载到哪', match: '下载到哪' },
  { label: '去哪找片', match: '去哪找片' },
  { label: 'BT 搜索', match: 'BT 补充搜索' },
  { label: '一键选择', match: '一键选择' },
  { label: '挑片优先级', match: '挑片优先级' },
  { label: '下载时机', match: '找到之后怎么办' },
]
</script>

<template>
  <div class="merged-panel">
    <SectionNav :sections="sections" />
    <DownloaderPanel @back="emit('back')" />
    <RulePanel @back="emit('back')" />
  </div>
</template>

<style scoped>
.merged-panel { display: block; }
</style>
