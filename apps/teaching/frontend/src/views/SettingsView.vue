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

    const ruleLines = Array.isArray(r?.priority?.rules) ? r.priority.rules : []
    const rulePreset = RULE_PRESETS.find(
      (p) => p.rules.length === ruleLines.length && p.rules.every((x, i) => x === ruleLines[i]),
    )
    const ruleName = rulePreset ? rulePreset.label : ruleLines.length ? '自定义规则' : '默认规则'

    const scrapeText = scrapeCfg.value.enabled ? '刮削开启' : '刮削关闭'
    const libraryText = libraryCfg.value.enabled
      ? [
          (libraryCfg.value.providers || []).length
            ? `${libraryCfg.value.providers.length} 个来源`
            : '未选来源',
          libraryCfg.value.emby_api_key_configured ? 'Emby' : '',
        ]
          .filter(Boolean)
          .join(' · ')
      : libraryCfg.value.emby_api_key_configured
        ? '库关闭 · Emby'
        : '库未开启'
    const translateText = translateCfg.value.enabled
      ? '翻译开启'
      : translateCfg.value.has_api_key
        ? '翻译关闭'
        : '翻译未配置'
    const javdbText = j.auth?.ok
      ? 'JavDB 已登录'
      : j.banned
        ? 'JavDB 封禁中'
        : j.available
          ? 'JavDB 未登录'
          : 'JavDB 离线'
    const proxyText = proxyCfg.value.url ? '代理已配置' : '代理未配置'
    const siteText = sites.length ? `${sites.length} 个 · ${usable} 可用` : '未配置站点'

    return {
      download: `${ruleName} · ${dls.length ? `${dls.length} 个下载器` : '未配置下载器'}`,
      scrape: scrapeText,
      library: libraryText,
      translate: translateText,
      sites: `${siteText} · ${proxyText}`,
      system: javdbText,
    }
  })

  /**
   * 每个设置项前的状态灯 —— 四态语义，按该项配置页的实际配置判定：
   *   ok   = 已配置且可用（绿 --ok）
   *   warn = 核心项待配置 / 配置存在但异常（琥珀 --lamp），如未填下载器/站点、JavDB 封禁
   *   err  = 核心功能调用失败等真实错误（朱 --err）
   *   idle = 可选增强项未配置/已关闭，或尚无信息（低饱和 --tx-4）
   * 未配置的可选项（刮削、媒体库、翻译）标 idle 而不是红色，避免全新安装满屏红点；
   * 数据来自 bootstrap（rule/javdb）+ store 异步加载（sites/downloaders）
   * + onMounted 单独拉取的 proxy/translate/scrape。
   */
  const tone = computed(() => {
    const r = store.rule || {}
    const j = store.javdb || {}
    const sites = store.sites || []
    const dls = store.downloaders || []

    const hasRule = !!Object.keys(r).length
    const dlOk = dls.some((d) => d.enabled !== false && !!(d.host || d.url))
    const siteOk = sites.some(
      (s) => s.active !== false && (s.has_apikey || s.has_cookie),
    )
    const javdbBanned = !!j.banned
    const javdbOk = !!j.auth?.ok && !javdbBanned
    const scrapeOn = !!scrapeCfg.value.enabled
    const libraryOn = !!libraryCfg.value.enabled
    const translateOn = !!translateCfg.value.enabled
    const translateOk = translateOn && !!translateCfg.value.has_api_key

    return {
      download: dlOk && hasRule ? 'ok' : 'warn',
      scrape: scrapeOn ? 'ok' : 'idle',
      library: libraryOn || libraryCfg.value.emby_api_key_configured ? 'ok' : 'idle',
      translate: translateOn && !translateOk
        ? 'warn'
        : translateOk
          ? 'ok'
          : 'idle',
      sites: siteOk ? 'ok' : 'warn',
      system: javdbBanned ? 'warn' : javdbOk ? 'ok' : 'idle',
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
/** 直接打开的面板 key（download / scrape / sites / system） */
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
    <!-- 设置项：按 meta 的分组（下载 / 刮削 / 数据源 / 系统）分区，点一下直达面板 -->
    <nav class="groups" aria-label="设置">
      <section v-for="g in GROUPS" :key="g.slug" class="group">
        <div class="sec-title group-title">
          <span>{{ g.title }}</span>
        </div>
        <div class="group-card">
          <button
            v-for="it in g.items"
            :key="it.k"
            class="row"
            @click="openPanel(it.k)"
          >
            <span class="tone" :class="'tone-' + panelTone[it.k]" aria-hidden="true"></span>
            <span class="row-main">
              <span class="row-label">{{ it.label }}</span>
              <span class="row-value">{{ panelSummary[it.k] }}</span>
            </span>
            <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>
      </section>
    </nav>

    <!-- 功能热更：放在账户操作上方，检查/更新入口更顺手 -->
    <UpdateSection />

    <!-- 账号操作 -->
    <section class="account">
      <div class="sec-title group-title">
        <span>账户</span>
      </div>
      <div class="menu">
        <button class="menu-item is-danger" @click="logout">
          <span class="menu-label">退出登录</span>
          <span class="menu-hint">清除本机保存的访问令牌</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </section>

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

/* ---------- 分组 + 设置项（档案索引语言，与全站 .card / FilterBar 同一套变量） ---------- */
.groups {
  display: flex;
  flex-direction: column;
  gap: 20px;
}
.account {
  margin-top: 20px;
}
/* 档案索引标题：复用全局 .sec-title 的金条/发丝线几何 */
.group-title {
  padding-left: 0;
  padding-right: 0;
}
.group-card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: var(--row-h-lg);
  padding: 11px 14px;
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

/* 状态灯：四态语义，外圈同色微光让状态在深底上更易辨认 */
.tone {
  flex: none;
  width: 8px;
  height: 8px;
  border-radius: 50%;
  transition: background var(--t-fast) var(--ease);
}
.tone-ok {
  background: var(--ok); /* 已配置且可用 = 绿 */
  box-shadow: 0 0 0 3px var(--ok-dim);
}
.tone-warn {
  background: var(--lamp); /* 核心项待配置 / 配置异常 = 琥珀 */
  box-shadow: 0 0 0 3px var(--lamp-dim);
}
.tone-err {
  background: var(--err); /* 真实错误 = 朱 */
  box-shadow: 0 0 0 3px var(--err-dim);
}
.tone-idle {
  background: var(--tx-4); /* 可选增强项未配置 / 已关闭 = 低饱和 */
  box-shadow: 0 0 0 3px var(--bg-3);
}

.row-main {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.row-label {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
  line-height: 1.35;
}
.row-value {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.4;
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
  border-radius: var(--r-l);
  overflow: hidden;
}
.menu-item {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-rows: auto auto;
  column-gap: 10px;
  width: 100%;
  min-height: 54px;
  padding: 11px 14px;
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

</style>
