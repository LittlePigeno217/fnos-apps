<script setup>
/**
 * 设置首页 — 分组入口 + 运行状态摘要。
 *
 * 设计说明：设置总览已改为 views/SettingsView.vue 的平铺直达页，
 * 本组件不再被引用；保留仅作历史兼容，摘要/状态灯复用 SettingsView
 * 导出的 usePanelSummary()，不再另抄一套。
 */
import { computed } from 'vue'
import { GROUPS } from './meta'
import { store } from '../store'
import { usePanelSummary } from '../views/SettingsView.vue'

const emit = defineEmits(['open-group'])

/**
 * 分组摘要/状态灯 —— 复用 SettingsView 导出的唯一实现（usePanelSummary），
 * 不再另维护一套分组摘要规则。
 */
const { summary: panelSummary, tone: panelTone } = usePanelSummary()

const groupSummary = computed(() => ({
  'g-download': panelSummary.value.rule,
  'g-source': panelSummary.value.sites,
  'g-system': panelSummary.value.general,
}))

const groupTone = computed(() => {
  const pick = (keys) => {
    const vals = keys.map((k) => panelTone.value[k])
    if (vals.includes('err')) return 'err'
    if (vals.includes('warn')) return 'warn'
    if (vals.includes('ok')) return 'ok'
    return 'idle'
  }
  return {
    'g-download': pick(['rule', 'downloader']),
    'g-source': pick(['sites', 'bt', 'proxy']),
    'g-system': pick(['general', 'translate', 'cache']),
  }
})

/** 顶部总览 */
const overview = computed(() => {
  const s = store.stats || {}
  const j = store.javdb || {}
  return {
    downloads: s.downloads ?? 0,
    tasks: s.tasks ?? 0,
    queue: s.queue ?? 0,
    javdbOk: !!j.auth?.ok,
    javdbAvailable: !!j.available,
    javdbBanned: !!j.banned,
    banText: j.ban_text || '',
  }
})

/** 封禁剩余时间格式化 */
const banText = computed(() => {
  const t = overview.value.banText
  return t ? `${t}后解封` : ''
})
</script>

<template>
  <div class="settings-home">
    <!-- 运行状态总览 -->
    <div class="overview">
      <div class="ov-item">
        <span class="ov-num">{{ overview.downloads }}</span>
        <span class="ov-label">已下载</span>
      </div>
      <div class="ov-sep"></div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.tasks }}</span>
        <span class="ov-label">任务</span>
      </div>
      <div class="ov-sep"></div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.queue }}</span>
        <span class="ov-label">队列</span>
      </div>
      <div class="ov-sep"></div>
      <div class="ov-item">
        <span class="ov-javdb" :class="overview.javdbOk ? 'is-ok' : 'is-off'">
          <span class="dot"></span>
          {{ overview.javdbOk ? 'JavDB 在线' : overview.javdbBanned ? 'JavDB 封禁' : 'JavDB 未登录' }}
        </span>
        <span v-if="overview.javdbBanned && banText" class="ov-label">{{ banText }}</span>
        <span v-else class="ov-label">刮削来源</span>
      </div>
    </div>

    <!-- 分组入口 -->
    <div v-for="g in GROUPS" :key="g.slug" class="group">
      <div class="group-title">{{ g.title }}</div>
      <div class="group-card">
        <button class="row" @click="emit('open-group', g.slug)">
          <span class="tone" :class="'tone-' + groupTone[g.slug]"></span>
          <span class="row-label">{{ g.title }}</span>
          <span class="row-value">{{ groupSummary[g.slug] }}</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </div>
  </div>
</template>

<style scoped>
.settings-home {
  padding: 4px 0 20px;
}

/* 运行状态总览 */
.overview {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 9px 14px;
  margin-bottom: 18px;
  background: var(--bg-2);
  border-radius: var(--r-l);
}
.ov-item {
  flex: 1;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  min-width: 0;
}
.ov-num {
  font-size: var(--fs-title3, 1.25rem);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1.1;
}
.ov-label {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  white-space: nowrap;
}
.ov-sep {
  flex: none;
  width: 1px;
  height: 24px;
  background: var(--bd);
}
.ov-javdb {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  white-space: nowrap;
}
.ov-javdb .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}
.ov-javdb.is-ok {
  color: var(--ok);
}
.ov-javdb.is-off {
  color: var(--lamp);
}

/* 分组 */
.group {
  margin-bottom: 12px;
}
.group-title {
  padding: 0 2px 5px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
}
.group-card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 9px;
  width: 100%;
  min-height: 42px;
  padding: 9px 14px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease);
}
.row:active {
  background: var(--bg-3);
}

/* 状态灯 */
.tone {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.tone-ok {
  background: var(--ok);
}
.tone-err {
  background: var(--err);
}
.tone-warn {
  background: var(--lamp);
}
.tone-idle {
  background: var(--tx-4);
  opacity: 0.5;
}

.row-label {
  flex: none;
  font-size: var(--fs-body);
  color: var(--tx-1);
}
.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chev {
  flex: none;
  width: 15px;
  height: 15px;
  color: var(--tx-4);
  opacity: 0.6;
}
</style>
