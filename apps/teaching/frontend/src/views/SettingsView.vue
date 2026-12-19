<script>
/**
 * 设置项状态摘要与状态灯 —— 唯一实现。
 * 设置总览（本文件）与旧分组页（GroupPage.vue）共用同一套规则，
 * 避免两处各抄一份后失步（分组页曾缺 scrape/proxy/translate/cache/log）。
 */
import { ref, computed, watch, onMounted, nextTick, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { store } from '../store'
import { RULE_PRESETS } from '../settings/meta'

export function usePanelSummary() {
  /** proxy/translate/scrape 配置不在 bootstrap 里，单独拉一次供摘要与状态灯判定（失败按未配置处理） */
  const proxyCfg = ref({ url: '' })
  const translateCfg = ref({ enabled: false, has_api_key: false })
  const scrapeCfg = ref({ enabled: false })
  const libraryCfg = ref({ enabled: false, providers: [], emby_api_key_configured: false })
  onMounted(() => {
    api.proxy().then((d) => { proxyCfg.value = d || {} }).catch(() => {})
    api.translateCfg().then((d) => { translateCfg.value = d || {} }).catch(() => {})
    api.scrape().then((d) => { scrapeCfg.value = d?.conf || {} }).catch(() => {})
    api.libraryConfig().then((d) => { libraryCfg.value = d?.conf || d || {} }).catch(() => {})
  })

  /** 每个设置项右侧的状态摘要（key 用面板 k），不点进去也能看出配没配好 */
  const summary = computed(() => {
    const r = store.rule || {}
    const sites = store.sites || []
    const usable = sites.filter((s) => s.has_apikey || s.has_cookie || s.available).length
    const dls = store.downloaders || []
    const j = store.javdb || {}
    const btList = store.btSources || []
    const btOn = btList.filter((s) => s.enabled).length
    const protos = [...new Set(btList.map((s) => s.protocol).filter(Boolean))]
    const protoLabel = protos.length === 1 ? protos[0] : ''

    const ruleLines = Array.isArray(r?.priority?.rules) ? r.priority.rules : []
    const rulePreset = RULE_PRESETS.find(
      (p) => p.rules.length === ruleLines.length && p.rules.every((x, i) => x === ruleLines[i]),
    )
    const ruleName = rulePreset ? rulePreset.label : ruleLines.length ? '自定义规则' : '默认规则'

    return {
      rule: [
        `${ruleName} · ${ruleLines.length} 条`,
      ]
        .filter(Boolean)
        .join(' · '),

      downloader: dls.length ? `${dls.length} 个` : '未配置',

      scrape: scrapeCfg.value.enabled ? '自动补封面和 NFO' : '已关闭',

      library: libraryCfg.value.enabled
        ? [
            (libraryCfg.value.providers || []).length
              ? `${libraryCfg.value.providers.length} 个来源`
              : '未选来源',
            libraryCfg.value.emby_api_key_configured ? 'Emby 已配置' : '',
          ]
            .filter(Boolean)
            .join(' · ')
        : libraryCfg.value.emby_api_key_configured
          ? '已关闭'
          : '未开启',

      sites: sites.length ? `${sites.length} 个 · ${usable} 可用` : '未配置',

      bt: !btList.length
        ? '未配置'
        : btOn
          ? `${btList.length} 个${protoLabel ? ' · ' + protoLabel : ''} · ${btOn} 启用`
          : `${btList.length} 个 · 全部关闭`,

      proxy: proxyCfg.value.url ? '已配置' : '未配置',

      general: j.auth?.ok
        ? 'JavDB 已登录'
        : j.banned
          ? 'JavDB 封禁中'
          : j.available
            ? 'JavDB 未登录'
            : 'JavDB 离线',

      // 已存过 API Key 但开关关着 = 已关闭；从没配过才是未配置（与刮削摘要一致）
      translate: translateCfg.value.enabled
        ? '已开启'
        : translateCfg.value.has_api_key
          ? '已关闭'
          : '未配置',

      cache: '可用',
    }
  })

  /**
   * 每个设置项前的状态灯 —— 四态语义，按该项配置页的实际配置判定：
   *   ok   = 已配置且可用（绿 --ok）
   *   warn = 核心项待配置 / 配置存在但异常（琥珀 --lamp），如未填下载器/站点、JavDB 封禁
   *   err  = 核心功能调用失败等真实错误（朱 --err）
   *   idle = 可选增强项未配置/已关闭，或尚无信息（低饱和 --tx-4）
   * 未配置的可选项（刮削、代理、BT、翻译）标 idle 而不是红色，避免全新安装满屏红点；
   * 数据来自 bootstrap（rule/javdb）+ store 异步加载（sites/downloaders/btSources）
   * + onMounted 单独拉取的 proxy/translate/scrape。
   */
  const tone = computed(() => {
    const r = store.rule || {}
    const j = store.javdb || {}
    const sites = store.sites || []
    const dls = store.downloaders || []
    const bt = store.btSources || []

    const hasRule = !!Object.keys(r).length
    const dlOk = dls.some((d) => d.enabled !== false && !!(d.host || d.url))
    const siteOk = sites.some(
      (s) => s.active !== false && (s.has_apikey || s.has_cookie),
    )
    const btOk = bt.some((s) => s.enabled !== false && !!s.url)
    const proxyOk = !!String(proxyCfg.value.url || '').trim()
    const javdbBanned = !!j.banned
    const javdbOk = !!j.auth?.ok && !javdbBanned
    const translateOn = !!translateCfg.value.enabled
    const translateOk = translateOn && !!translateCfg.value.has_api_key

    return {
      rule: hasRule ? 'ok' : 'idle',
      // 旧键保留：与 rule 同源（meta 已无独立 download 入口）
      download: hasRule ? 'ok' : 'idle',
      downloader: dlOk ? 'ok' : 'warn',
      scrape: scrapeCfg.value.enabled ? 'ok' : 'idle',
      library: libraryCfg.value.enabled ? 'ok' : 'idle',
      sites: siteOk ? 'ok' : 'warn',
      bt: btOk ? 'ok' : 'idle',
      proxy: proxyOk ? 'ok' : 'idle',
      general: javdbBanned ? 'warn' : javdbOk ? 'ok' : 'idle',
      translate: translateOk ? 'ok' : translateOn ? 'warn' : 'idle',
      cache: 'ok',
    }
  })

  return { summary, tone }
}
</script>

<script setup>
/**
 * 设置 — 运行状态 + 设置直达 + 账号操作。
 *
 * 2026-12-16 交互重做：设置项直接平铺在这里，点一下就进对应面板，
 * 返回一下就回「设置」。原来「设置 → 分组 → 分组页 → 面板」三级，
 * 现在压成「设置 → 面板」两级，少点两次、返回不用逐层退。
 * 视觉语言（分组标题 / 卡片 / 状态灯 / 摘要 / 箭头）沿用原设计，未重塑。
 */
import SettingsSheet from '../settings/SettingsSheet.vue'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import UpdateSection from '../settings/UpdateSection.vue'
import { logout as storeLogout } from '../store'
import { GROUPS } from '../settings/meta'
import { confirmDialog } from '../components/confirm'

/** 设置项摘要与四态状态灯（实现见上方 usePanelSummary，与 GroupPage 共用） */
const { summary: panelSummary, tone: panelTone } = usePanelSummary()
/** 页脚版本号 */
const version = computed(() => store.version)

const showSettings = ref(false)
/** 直接打开的面板 key（rule / download / sites / ...） */
const settingsInitial = ref('')
const settingsRef = ref(null)
onBeforeUnmount(() => {
  if (settingsLeaveTimer) clearTimeout(settingsLeaveTimer)
})
/** 设置浮层的系统返回层 id */
let settingsLayerId = null
/** 关闭动画期间保留浮层 DOM（320ms），用 setTimeout 兜底 */
const settingsLeaving = ref(false)
let settingsLeaveTimer = null
watch(showSettings, (v) => {
  if (settingsLeaveTimer) {
    clearTimeout(settingsLeaveTimer)
    settingsLeaveTimer = null
  }
  if (v) {
    settingsLeaving.value = false
  } else {
    settingsLeaving.value = true
    settingsLeaveTimer = setTimeout(() => { settingsLeaving.value = false }, 320)
  }
})

/**
 * 系统返回到设置浮层：交给浮层自己处理（未保存时先弹确认）。
 * 若浮层还在（取消确认 / 子弹窗拦截），补一层返回，保证下次返回仍是关它。
 */
function onSettingsBack() {
  // 系统返回已经把这一层历史退掉了，先清掉旧 id，确认还在时再补一层
  settingsLayerId = null
  settingsRef.value?.handleBack?.()
  nextTick(() => {
    if (showSettings.value && !settingsLayerId) settingsLayerId = pushBackLayer(onSettingsBack)
  })
}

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
    // 不要在前端做单位换算：后端 ban_text 已经是可读文案
    banText: j.ban_text || '',
  }
})

const banText = computed(() => {
  const t = overview.value.banText
  return t ? `${t}后解封` : ''
})

/**
 * 连接状态色（P1-8 统一语义）：已登录=绿（--ok），封禁=琥珀（--lamp），
 * 离线/未登录=中性（--tx-4）。与设置行状态灯同一套语义色；状态用色，不用于动作。
 */
const javdbTone = computed(() => {
  const o = overview.value
  if (o.javdbBanned) return 'is-warn'
  if (o.javdbOk) return 'is-ok'
  return 'is-off'
})

const javdbLabel = computed(() => {
  const o = overview.value
  if (o.javdbBanned) return 'JavDB 封禁中'
  if (o.javdbOk) return 'JavDB 已登录'
  if (o.javdbAvailable) return 'JavDB 未登录'
  return 'JavDB 离线'
})

/** 直达面板：传面板 key，SettingsSheet 渲染对应面板，返回一次即关闭 */
function openPanel(k) {
  settingsInitial.value = k
  showSettings.value = true
  settingsLayerId = pushBackLayer(onSettingsBack)
}

function closeSettings() {
  showSettings.value = false
  settingsInitial.value = ''
  if (settingsLayerId) {
    popBackLayer(settingsLayerId)
    settingsLayerId = null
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
    <!-- 运行状态：数字统计条 + 独立连接状态条。数字与连接状态语义不同，分行各得其所。 -->
    <section class="overview" aria-label="运行状态">
      <div class="stat-strip">
        <div class="stat">
          <span class="stat-num">{{ overview.downloads }}</span>
          <span class="stat-label">已下载</span>
        </div>
        <div class="stat">
          <span class="stat-num">{{ overview.tasks }}</span>
          <span class="stat-label">任务</span>
        </div>
        <div class="stat">
          <span class="stat-num">{{ overview.queue }}</span>
          <span class="stat-label">队列</span>
        </div>
      </div>
      <div class="status-strip">
        <span class="status-mark" :class="javdbTone" aria-hidden="true"></span>
        <span class="status-name">{{ javdbLabel }}</span>
        <span class="status-note">{{ overview.javdbBanned && banText ? banText : 'JavDB 登录与刮削状态' }}</span>
      </div>
    </section>

    <!-- 设置项：按分组平铺，每一项点一下直达面板 -->
    <nav v-for="g in GROUPS" :key="g.slug" class="group" :aria-label="g.title">
      <p class="group-title">
        <span class="gt-mark" aria-hidden="true"></span>
        <span class="gt-name">{{ g.title }}</span>
        <span class="gt-line" aria-hidden="true"></span>
      </p>
      <div class="group-card">
        <button
          v-for="it in g.items"
          :key="it.k"
          class="row"
          @click="openPanel(it.k)"
        >
          <span class="tone" :class="'tone-' + panelTone[it.k]" aria-hidden="true"></span>
          <span class="row-label">{{ it.label }}</span>
          <span class="row-value">{{ panelSummary[it.k] }}</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </nav>

    <!-- 账号操作 -->
    <p class="group-title">
      <span class="gt-mark" aria-hidden="true"></span>
      <span class="gt-name">账户</span>
      <span class="gt-line" aria-hidden="true"></span>
    </p>
    <div class="menu">
      <button class="menu-item is-danger" @click="logout">
        <span class="menu-label">退出登录</span>
        <span class="menu-hint">清除本机保存的访问令牌</span>
        <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

    <!-- 功能热更：移到「设置」页底部，入口更显眼 -->
    <UpdateSection />

    <p class="foot">教材管理{{ version ? ' v' + version : '' }}</p>

    <SettingsSheet
      v-if="showSettings || settingsLeaving"
      :class="{ 'settings-sheet-leave': settingsLeaving }"
      ref="settingsRef"
      :initial="settingsInitial"
      @close="closeSettings"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
  max-width: 760px;
  margin: 0 auto;
}

/* ---------- 运行状态：档案柜统计条 + 连接状态条 ---------- */
.overview {
  margin-bottom: 20px; /* 与组间节奏统一（原 14px） */
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
/* 三个数字是这套界面的「字」：窄体等宽，发丝线竖向分隔。 */
.stat-strip {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.stat {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 10px 6px;
  min-width: 0;
}
.stat + .stat {
  border-left: 1px solid var(--bd);
}
.stat-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-title1);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1;
}
.stat-label {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  white-space: nowrap;
}
/* 连接状态单独一行：状态用色（绿/琥珀/中性），不混进数字里。 */
.status-strip {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 14px;
  border-top: 1px solid var(--bd);
  background: var(--bg-1);
}
.status-mark {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
  background: var(--tx-4);
}
.status-mark.is-ok {
  background: var(--ok);
}
.status-mark.is-warn {
  background: var(--lamp);
}
.status-mark.is-off {
  background: var(--tx-4);
}
.status-mark {
  transition: background var(--t-fast) var(--ease);
}
.status-name {
  font-size: var(--fs-subhead); /* 与 .row-label 主标签同阶（14px） */
  font-weight: 600;
  color: var(--tx-1);
  white-space: nowrap;
}
.status-note {
  margin-left: auto;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ---------- 分组 + 设置项 ---------- */
.group {
  margin-bottom: 20px;
}
.group-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 0 8px; /* 与卡片左缘完全对齐（原 2px 内缩） */
}
/* 档案索引感：竖条 marker + 分类名 + 右侧发丝线延伸到边缘。 */
.gt-mark {
  width: 3px;
  height: 13px; /* 与 gt-name(13px) 等高，比例协调 */
  border-radius: 1px;
  background: var(--verd);
  flex: none;
}
.gt-name {
  font-size: var(--fs-footnote); /* 12→13px，与状态名、卡片行标签的阶梯衔接 */
  color: var(--tx-3);
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.gt-line {
  flex: 1;
  height: 1px;
  background: var(--bd);
}
.group-card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 44px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease);
}
.row:last-child {
  border-bottom: none;
}
.row:active {
  background: var(--bg-3);
}
@media (hover: hover) {
  .row:hover {
    background: var(--bg-3);
  }
}

.tone {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  transition: background var(--t-fast) var(--ease);
}
.tone-ok {
  background: var(--ok); /* 已配置且可用 = 绿 */
}
.tone-warn {
  background: var(--lamp); /* 核心项待配置 / 配置异常 = 琥珀 */
}
.tone-err {
  background: var(--err); /* 真实错误 = 朱 */
}
.tone-idle {
  background: var(--tx-4); /* 可选增强项未配置 / 已关闭 = 低饱和 */
}

.row-label {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}
.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-caption1);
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
}

/* ---------- 账号操作 ---------- */
.menu {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.menu-item {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-rows: auto auto;
  column-gap: 10px;
  width: 100%;
  min-height: 50px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
  text-align: left;
  background: transparent;
  transition: background var(--t-fast) var(--ease);
}
.menu-item:last-child {
  border-bottom: none;
}
.menu-item:active {
  background: var(--bg-3);
}
.menu-label {
  grid-column: 1;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}
.menu-hint {
  grid-column: 1;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  margin-top: 2px;
}
.menu-item .chev {
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: center;
}
.menu-item.is-danger .menu-label {
  color: var(--err);
}

.foot {
  margin-top: 28px;
  text-align: center;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

@media (max-width: 560px) {
  .stat-num {
    font-size: var(--fs-title2);
  }
  .stat {
    padding: 8px 4px;
  }
  .status-note {
    font-size: var(--fs-caption2);
  }
}
</style>
