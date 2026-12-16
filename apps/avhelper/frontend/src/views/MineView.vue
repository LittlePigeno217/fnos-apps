<script setup>
/**
 * 我的 — 演员收藏 + 设置分组 + 账号操作。
 *
 * 层级（已取消「设置」这一层）：
 *   我的 → [下载 | 数据源 | 媒体库 | 系统] → 具体面板
 *
 * 分组直接铺在这里，每组右侧显示真实状态，一眼看出哪里没配好。
 */
import { ref, computed } from 'vue'
import SettingsSheet from '../settings/SettingsSheet.vue'
import { api } from '../api'
import { store, toast, logout as storeLogout } from '../store'
import { GROUPS } from '../settings/meta'
import { confirmDialog } from '../components/confirm'

const showSettings = ref(false)
/** 打开时直接落到哪个分组 / 面板 */
const settingsInitial = ref('')

/** 运行状态总览：下载统计 + JavDB 登录态 */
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
    // ⚠️ 不要在前端做单位换算。
    //    后端 ban_left_sec 是秒，曾经被当分钟再除以 60，
    //    86340 秒显示成「1440 小时」。现在直接用后端给的可读文案。
    banText: j.ban_text || '',
    banUntil: j.ban_until || '',
  }
})

/** 封禁剩余时间：后端已格式化，这里只加前缀 */
const banText = computed(() => {
  const t = overview.value.banText
  if (!t) return ''
  return `${t}后解封`
})

/** 每个分组右侧的状态摘要（key 必须用 GROUPS 的 slug：g-download / g-source / g-system） */
const groupSummary = computed(() => {
  const r = store.rule || {}
  const sites = store.sites || []
  const usable = sites.filter((s) => s.has_apikey || s.has_cookie || s.available).length
  const j = store.javdb || {}

  return {
    'g-download': [
      r.res === 'only4k' ? '仅4K' : r.res || '—',
      `种${r.minSeeders ?? 0}+`,
      r.trigger === 'auto' ? '自动下单' : '待确认',
    ]
      .filter(Boolean)
      .join(' · '),

    'g-source': sites.length ? `${sites.length} 个站点 · ${usable} 可用` : '未配置站点',

    'g-system': j.auth?.ok
      ? 'JavDB 已登录'
      : j.banned
        ? 'JavDB 封禁中'
        : j.available
          ? 'JavDB 未登录'
          : 'JavDB 离线',
  }
})

/** 分组状态灯 */
const groupTone = computed(() => {
  const j = store.javdb || {}
  const sites = store.sites || []
  return {
    'g-download': store.rule?.res ? 'ok' : 'idle',
    'g-source': sites.length ? (sites.some((s) => s.has_apikey || s.has_cookie) ? 'ok' : 'warn') : 'warn',
    'g-system': j.auth?.ok ? 'ok' : 'warn',
  }
})

/** 打开某个分组 */
function openGroup(slug) {
  settingsInitial.value = slug
  showSettings.value = true
}

function closeSettings() {
  showSettings.value = false
  settingsInitial.value = ''
}

async function cleanCache() {
  try {
    const d = await api.cleanCache()
    const n = Number(d?.files ?? d?.cleaned ?? d?.cleared ?? 0)
    toast(n > 0 ? `已清理 ${n} 个文件` : (d?.message || '缓存已处理'), 'ok')
  } catch (e) {
    toast(e.message, 'err')
  }
}

async function logout() {
  const ok = await confirmDialog({
    title: '退出登录',
    message: '退出后需要重新输入访问令牌才能进入。',
    okText: '退出',
    danger: true,
  })
  if (!ok) return
  storeLogout()
}
</script>

<template>
  <div class="view">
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
      <div class="ov-item ov-javdb-cell">
        <span class="ov-javdb" :class="overview.javdbOk ? 'is-ok' : 'is-off'">
          <span class="dot"></span>
          {{ overview.javdbOk ? 'JavDB 在线' : overview.javdbBanned ? 'JavDB 封禁' : 'JavDB 未登录' }}
        </span>
        <span v-if="overview.javdbBanned && banText" class="ov-label">{{ banText }}</span>
        <span v-else class="ov-label">刮削来源</span>
      </div>
    </div>

    <!-- 设置分组（直接铺开，不再套一层「设置」） -->
    <div v-for="g in GROUPS" :key="g.slug" class="group">
      <div class="group-title">{{ g.title }}</div>
      <div class="group-card">
        <button class="row" @click="openGroup(g.slug)">
          <span class="tone" :class="'tone-' + groupTone[g.slug]"></span>
          <span class="row-label">{{ g.title }}</span>
          <span class="row-value">{{ groupSummary[g.slug] }}</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </div>

    <!-- 账号操作 -->
    <div class="menu">
      <button class="menu-item" @click="cleanCache">
        <span class="menu-icon">🧹</span>
        <span class="menu-label">清理缓存</span>
        <span class="menu-arrow">›</span>
      </button>
      <button class="menu-item" @click="logout">
        <span class="menu-icon">🚪</span>
        <span class="menu-label">退出登录</span>
        <span class="menu-arrow">›</span>
      </button>
    </div>

    <div class="foot">媒体管理器（9KG）{{ store.version ? ' v' + store.version : '' }} · 独立版</div>

    <!-- 分组 / 面板 -->
    <SettingsSheet
      v-if="showSettings"
      :initial="settingsInitial"
      @close="closeSettings"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 4px 0 24px;
}

/* 运行状态总览 */
.overview {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 12px 14px;
  margin-bottom: 20px;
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
.ov-javdb-cell {
  gap: 3px;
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
  color: var(--warn, #ff9f0a);
}

/* 分组 */
.group {
  margin-bottom: 18px;
}
.group-title {
  padding: 0 4px 7px;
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
  min-height: 52px;
  padding: 12px 14px;
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.row:active {
  background: var(--bg-3);
}

.tone {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.tone-ok {
  background: var(--ok);
}
.tone-warn {
  background: var(--warn, #ff9f0a);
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

/* 账号操作 */
.menu {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}
.menu-item {
  display: flex;
  align-items: center;
  gap: 11px;
  width: 100%;
  min-height: 50px;
  padding: 13px 14px;
  border-bottom: 1px solid var(--bd);
  text-align: left;
  background: transparent;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.menu-item:last-child {
  border-bottom: none;
}
.menu-item:active {
  background: var(--bg-3);
}
.menu-icon {
  font-size: var(--fs-subhead);
  width: 20px;
  text-align: center;
  flex: none;
}
.menu-label {
  flex: 1;
  font-size: var(--fs-body);
  color: var(--tx-1);
}
.menu-arrow {
  flex: none;
  color: var(--tx-4);
  font-size: var(--fs-body);
  opacity: 0.5;
}

.foot {
  margin-top: 24px;
  text-align: center;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
</style>
