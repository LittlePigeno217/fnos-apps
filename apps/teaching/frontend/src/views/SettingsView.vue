<script>
/**
 * 设置项状态摘要与状态灯 —— 唯一实现。
 * 设置页直接展示常用配置，各场景卡片沿用同一套状态口径，
 * 避免两处各抄一份后失步。
 */
import { ref, computed, watch, onMounted, onActivated, onDeactivated, nextTick, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { store, theme, toggleTheme, toast } from '../store'
import { RULE_PRESETS, TRIGGER_OPTIONS } from '../settings/meta'

export function usePanelSummary() {
  /** 配置不在 bootstrap 里，单独拉一次供摘要、状态灯与常用开关判定（失败按默认处理） */
  const proxyCfg = ref({ url: '' })
  const translateCfg = ref({ enabled: false, has_api_key: false })
  const scrapeCfg = ref({ enabled: false })
  const libraryCfg = ref({ enabled: false, providers: [], emby_api_key_configured: false })
  const javdbCfg = ref({ risk_mode: 'conservative', proxy: false })
  /** FE-26：配置并行拉取，KeepAlive 返回时按 5s 新鲜度刷新，避免重复挂载请求与旧摘要 */
  let cfgLoading = null
  let cfgLoadedAt = 0
  function loadPanelConfigs(force = false) {
    if (cfgLoading) return cfgLoading
    if (!force && Date.now() - cfgLoadedAt < 5000) return Promise.resolve()
    const safe = (p) => Promise.resolve(p).catch(() => null)
    cfgLoading = Promise.all([
      safe(api.proxy()),
      safe(api.translateCfg()),
      safe(api.scrape()),
      safe(api.libraryConfig()),
      safe(api.javdbSettings()),
    ]).then(([proxy, translate, scrape, library, javdb]) => {
      if (proxy) proxyCfg.value = proxy || {}
      if (translate) translateCfg.value = translate || {}
      if (scrape) scrapeCfg.value = scrape?.conf || {}
      if (library) libraryCfg.value = library?.conf || library || {}
      if (javdb) javdbCfg.value = javdb || {}
      cfgLoadedAt = Date.now()
    }).finally(() => { cfgLoading = null })
    return cfgLoading
  }
  onMounted(() => { void loadPanelConfigs() })
  onActivated(() => { void loadPanelConfigs() })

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
    const defaultDl = dls.find((d) => d.is_default)
    const downloaderText = dls.length
      ? `${dls.length} 个下载器${defaultDl ? ` · 默认 ${defaultDl.name}` : ' · 未设默认'}`
      : '未配置下载器'
    const triggerText = r.trigger === 'auto' ? '直接下载' : '等我确认'

    return {
      appearance: theme.value === 'light' ? '浅色' : '深色',
      downloader: downloaderText,
      download: `${ruleName} · ${dls.length ? `${dls.length} 个下载器` : '未配置下载器'}`,
      rules: `${triggerText} · ${ruleName}`,
      scrape: scrapeText,
      library: libraryText,
      translate: translateText,
      sites: `${siteText} · ${proxyText}`,
      system: javdbText,
      javdb: javdbText,
      update: store.version ? `v${store.version}` : '—',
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
   * + onMounted 单独拉取的 proxy/translate/scrape/library/javdb。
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
      appearance: 'ok',
      downloader: dlOk ? 'ok' : 'warn',
      download: dlOk && hasRule ? 'ok' : 'warn',
      rules: hasRule ? 'ok' : 'warn',
      scrape: scrapeOn ? 'ok' : 'idle',
      library: libraryOn || libraryCfg.value.emby_api_key_configured ? 'ok' : 'idle',
      translate: translateOn && !translateOk
        ? 'warn'
        : translateOk
          ? 'ok'
          : 'idle',
      sites: siteOk ? 'ok' : 'warn',
      system: javdbBanned ? 'warn' : javdbOk ? 'ok' : 'idle',
      javdb: javdbBanned ? 'warn' : javdbOk ? 'ok' : 'idle',
      update: store.version ? 'ok' : 'idle',
    }
  })

  return {
    summary,
    tone,
    proxyCfg,
    translateCfg,
    scrapeCfg,
    libraryCfg,
    javdbCfg,
    loadPanelConfigs,
  }
}
</script>

<script setup>
/**
 * 设置 — 全部配置收进场景卡片，常用项直接改，次要项入口直达原面板。
 *
 * 常用配置（外观、下载时机、挑片优先级、三个功能开关、JavDB 访问模式/登录态、功能热更）
 * 直接在设置页操作，改完即保存，失败提示并回弹；各场景卡片内直接列出原面板入口，
 * 点按进入原面板编辑，返回一次回到设置页。视觉语言（分组标题 / 卡片 / 状态灯 / 摘要 / 箭头）沿用原设计。
 */
import SettingsSheet from '../settings/SettingsSheet.vue'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import UpdateSection from '../settings/UpdateSection.vue'
import { GROUPS } from '../settings/meta'
import { invalidateLibraryBadges } from '../composables/useLibraryBadges'
import { riskState } from '../composables/riskState.js'

/** 设置项摘要与四态状态灯（实现见上方 usePanelSummary） */
const {
  summary: panelSummary,
  tone: panelTone,
  translateCfg,
  scrapeCfg,
  libraryCfg,
  javdbCfg,
} = usePanelSummary()

/* ---------- 常用配置：直接读写，改完即保存 ---------- */
const RISK_MODES = [
  { v: 'conservative', label: '保守' },
  { v: 'balanced', label: '均衡' },
  { v: 'relaxed', label: '宽松' },
]

const ruleSaving = ref(false)
const switchBusy = ref('')
const javdbSaving = ref(false)

const currentTrigger = computed(() => (store.rule?.trigger === 'auto' ? 'auto' : 'notify'))
const activePresetId = computed(() => {
  const lines = Array.isArray(store.rule?.priority?.rules) ? store.rule.priority.rules : []
  const p = RULE_PRESETS.find(
    (x) => x.rules.length === lines.length && x.rules.every((v, i) => v === lines[i]),
  )
  return p ? p.id : ''
})

function setTheme(next) {
  if (theme.value !== next) toggleTheme()
}

async function setTrigger(v) {
  if (ruleSaving.value || currentTrigger.value === v) return
  const prev = store.rule
  ruleSaving.value = true
  store.rule = { ...store.rule, trigger: v }
  try {
    const d = await api.saveRule({ trigger: v })
    store.rule = { ...d }
    toast(v === 'auto' ? '找到就自动下载' : '找到后等你确认', 'ok')
  } catch (e) {
    store.rule = prev
    toast(e.message || '保存失败', 'err')
  } finally {
    ruleSaving.value = false
  }
}

async function pickPreset(p) {
  if (ruleSaving.value || activePresetId.value === p.id) return
  ruleSaving.value = true
  try {
    const d = await api.saveRule({ priority: { rules: [...p.rules] } })
    store.rule = { ...d }
    toast(`挑片优先级：${p.label}`, 'ok')
  } catch (e) {
    toast(e.message || '保存失败', 'err')
  } finally {
    ruleSaving.value = false
  }
}

async function toggleScrape(next, el) {
  if (switchBusy.value) return
  const prev = !!scrapeCfg.value.enabled
  scrapeCfg.value = { ...scrapeCfg.value, enabled: next }
  switchBusy.value = 'scrape'
  try {
    const cur = await api.scrape()
    const base = cur?.conf || scrapeCfg.value || {}
    const d = await api.saveScrape({ ...base, enabled: next })
    scrapeCfg.value = { ...base, ...(d?.conf || {}), enabled: next }
    toast(next ? '已开启刮削' : '已关闭刮削', 'ok')
  } catch (e) {
    scrapeCfg.value = { ...scrapeCfg.value, enabled: prev }
    if (el) el.checked = prev
    toast(e.message || '保存失败', 'err')
  } finally {
    switchBusy.value = ''
  }
}

async function toggleTranslate(next, el) {
  if (switchBusy.value) return
  const prev = !!translateCfg.value.enabled
  translateCfg.value = { ...translateCfg.value, enabled: next }
  switchBusy.value = 'translate'
  try {
    const cur = await api.translateCfg()
    const d = await api.saveTranslateCfg({
      enabled: next,
      provider: cur.provider || 'mymemory',
      base_url: cur.base_url || '',
      model: cur.model || '',
      timeout: cur.timeout || 40,
      api_key: '',
      mymemory_emails: Array.isArray(cur.mymemory_emails) ? cur.mymemory_emails : [],
      baidu_appid: cur.baidu_appid || '',
      baidu_secret: '',
    })
    translateCfg.value = { ...cur, ...d, enabled: next }
    toast(next ? '已开启翻译' : '已关闭翻译', 'ok')
  } catch (e) {
    translateCfg.value = { ...translateCfg.value, enabled: prev }
    if (el) el.checked = prev
    toast(e.message || '保存失败', 'err')
  } finally {
    switchBusy.value = ''
  }
}

async function toggleLibrary(next, el) {
  if (switchBusy.value) return
  const prev = !!libraryCfg.value.enabled
  libraryCfg.value = { ...libraryCfg.value, enabled: next }
  switchBusy.value = 'library'
  try {
    const d = await api.saveLibraryConfig({ enabled: next })
    const conf = d?.conf || {}
    libraryCfg.value = { ...libraryCfg.value, ...conf, enabled: conf.enabled ?? next }
    invalidateLibraryBadges()
    toast(next ? '已开启入库标记' : '已关闭入库标记', 'ok')
  } catch (e) {
    libraryCfg.value = { ...libraryCfg.value, enabled: prev }
    if (el) el.checked = prev
    toast(e.message || '保存失败', 'err')
  } finally {
    switchBusy.value = ''
  }
}

const riskMode = computed(() => javdbCfg.value?.risk_mode || 'conservative')

async function pickRiskMode(m) {
  if (javdbSaving.value || riskMode.value === m) return
  const prev = riskMode.value
  javdbSaving.value = true
  javdbCfg.value = { ...javdbCfg.value, risk_mode: m }
  try {
    const d = await api.saveJavdbSettings({ risk_mode: m })
    const mode = d?.risk_mode || m
    javdbCfg.value = { ...javdbCfg.value, ...d, risk_mode: mode }
    riskState.mode = mode
    await api.check().catch(() => null)
    toast('访问模式已更新', 'ok')
  } catch (e) {
    javdbCfg.value = { ...javdbCfg.value, risk_mode: prev }
    toast(e.message || '保存失败', 'err')
  } finally {
    javdbSaving.value = false
  }
}

/* ---------- 进入原面板 ---------- */
const showSettings = ref(false)
/** 直接打开的面板 key（download / scrape / library / translate / sites / system） */
const settingsInitial = ref('')
const settingsRef = ref(null)
onMounted(() => window.addEventListener('teaching:open-panel', onOpenPanelEvent))
onBeforeUnmount(() => {
  if (settingsLeaveTimer) clearTimeout(settingsLeaveTimer)
  window.removeEventListener('teaching:open-panel', onOpenPanelEvent)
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

function onOpenPanelEvent(e) {
  const k = String(e?.detail || '')
  if (k) openPanel(k)
}

function closeSettings() {
  showSettings.value = false
  settingsInitial.value = ''
  if (settingsLayerId) {
    popBackLayer(settingsLayerId)
    settingsLayerId = null
  }
}

/* ---------- 吸顶筛选栏：点击跳转分区 + 滚动时高亮当前分区 ---------- */
const activeSection = ref(GROUPS[0]?.key || '')
const filterBar = ref(null)
const filterRow = ref(null)
const showPrevArrow = ref(false)
const showNextArrow = ref(false)
/* sticky 兜底：bar 应钉在滚动容器顶部而不在时（旧内核不认 position:sticky），改用 fixed 定位 */
const filterBarFixed = ref(false)
const filterBarPosStyle = ref({})
const filterBarSlotH = ref(0)
let stickyProbeDone = false
let stickySupported = true
let pinFailStreak = 0 // 连续失钉计数：≥2 才启用 fixed 兜底

function stickySupportedOnce() {
  if (stickyProbeDone) return stickySupported
  stickyProbeDone = true
  try {
    const probe = document.createElement('i')
    probe.style.position = 'sticky'
    stickySupported = probe.style.position === 'sticky'
  } catch {
    stickySupported = false
  }
  return stickySupported
}

let filterBarSlotTop = 0 // bar 在滚动内容中的自然 top（相对 .app-main 内容顶）

function barNaturalTopInRoot(root) {
  // bar 被固定后不在文档流里，用占位槽的顶部作为自然位置
  const slot = document.querySelector('.settings-filterbar-slot')
  const rect = (filterBarFixed.value && slot ? slot : bar).getBoundingClientRect()
  return rect.top + root.scrollTop - root.getBoundingClientRect().top
}

function rootViewportTop(root) {
  // 滚动根是文档时，可视顶就是视口顶（0）；是元素容器时取容器 rect.top
  return root === document.scrollingElement || root === document.documentElement
    ? 0
    : root.getBoundingClientRect().top
}

function updateFilterBarPin() {
  const bar = filterBar.value
  if (!bar) return
  const root = getScrollRoot()
  if (!root) return
  const rootRect = { top: rootViewportTop(root) }
  if (filterBarFixed.value) {
    // fixed 模式：跟随容器左右位置；滚回自然位置以上时解除（兼容任意滚动源：
    // 比较占位槽的视口 top 与容器顶——槽顶回到容器可视顶之上即回原文档流）
    filterBarPosStyle.value = {
      position: 'fixed',
      top: rootRect.top + 'px',
      left: bar.getBoundingClientRect().left + 'px',
      width: bar.getBoundingClientRect().width + 'px',
    }
    const slot = document.querySelector('.settings-filterbar-slot')
    if (!slot) {
      releaseFixedBar()
      return
    }
    const slotTop = slot.getBoundingClientRect().top
    if (slotTop >= rootRect.top - 2) releaseFixedBar()
    return
  }
  if (stickySupportedOnce()) {
    // 原生 sticky：自检——bar 的自然位置已滚出容器可视顶（无论滚动源是 .app-main 还是
    // window/iframe 外层文档），bar 却远远没钉在容器顶 → 内核不认 sticky，启用 fixed 兜底
    const barRect = bar.getBoundingClientRect()
    // sticky 生效时 bar 应钉在容器可视顶附近（top 允许负的安全区偏移）
    // 兜底两形态：A) bar 停在钉点下方（半生效/未钉）；B) bar 完全随内容滚走（自然文档流）。
    // 只要 bar 自然位置已滚过可视顶且 bar 不在钉点附近，就接管为 fixed。
    const slotProbe = document.querySelector('.settings-filterbar-slot')
    const natViewportTop = (filterBarFixed.value && slotProbe ? slotProbe : bar).getBoundingClientRect().top
    const scrolledPast = natViewportTop < rootRect.top - 4
    const pinnedBand = barRect.top >= rootRect.top - 40 && barRect.top <= rootRect.top + 24
    // 需要连续两次判定都失钉才接管：避开布局切换瞬间（如 keep-alive 恢复、样式重算）的瞬时误判，
    // 保证原生 sticky 正常的环境永远不会被 fixed 兜底打扰
    if (scrolledPast && !pinnedBand) {
      pinFailStreak += 1
      if (pinFailStreak >= 2) engageFixedBar(bar, rootRect)
    } else {
      pinFailStreak = 0
    }
    return
  }
  engageFixedBar(bar, rootRect)
}

function engageFixedBar(bar, rootRect) {
  const rect = bar.getBoundingClientRect()
  filterBarFixed.value = true
  filterBarSlotH.value = bar.offsetHeight + 12 // 占位含 margin-bottom 12px，防跳动
  filterBarPosStyle.value = {
    position: 'fixed',
    top: rootRect.top + 'px',
    left: rect.left + 'px',
    width: rect.width + 'px',
  }
  // 栏刚切换为 fixed：本帧几何已变，等 Vue 渲染后重算卡片头钉挂
  requestAnimationFrame(() => requestAnimationFrame(updateCardHeadFallback))
}
// filterBarSlotTop 旧字段已由占位槽 rect 实时替代，保留变量避免外部引用报错

function releaseFixedBar() {
  filterBarFixed.value = false
  filterBarPosStyle.value = {}
  filterBarSlotH.value = 0
  pinFailStreak = 0
}

/* ---------- 分组卡片头 sticky 兜底（仅在不支持 sticky 的内核启用） ---------- */
/* 只钉「当前滚动到」的分区头：头部滚过筛选栏底且分区还没滚完时，以 fixed 钉在栏下方 */
const pinnedHeadKey = ref('')
const headPosStyle = ref({})
const pinnedHeadH = ref(0) // 被钉头部的高度，占位槽用

function updateCardHeadFallback() {
  // 触发条件：内核不支持 sticky，或 sticky 因滚动根错位失效（表现为筛选栏兜底已接管）。
  // 原生 sticky 正常的环境不做任何接管，并清掉可能残留的接管态。
  if (!filterBarFixed.value && stickySupportedOnce()) {
    if (pinnedHeadKey.value) {
      pinnedHeadKey.value = ''
      headPosStyle.value = {}
      pinnedHeadH.value = 0
    }
    return
  }
  const bar = filterBar.value
  if (!bar) return
  // 栏兜底刚接管的当帧，fixed 样式尚未渲染：直接用目标几何（视口顶 + 栏高），
  // 避免读到文档流里的旧位置导致头部晚一拍才钉住
  const barBottom = filterBarFixed.value
    ? rootViewportTop(getScrollRoot() || document.scrollingElement) + bar.offsetHeight
    : bar.getBoundingClientRect().bottom
  let desired = ''
  for (const g of GROUPS) {
    const sec = document.getElementById('sec-' + g.key)
    if (!sec) continue
    const head = sec.querySelector('.card-head')
    if (!head) continue
    const slot = sec.querySelector('.card-head-slot')
    const wasPinned = pinnedHeadKey.value === g.key
    const naturalTop = (wasPinned && slot ? slot : head).getBoundingClientRect().top
    const headH = head.offsetHeight
    const secBottom = sec.getBoundingClientRect().bottom
    // 头部自然位置已滚过栏底，且分区尾部还没把头部顶出去 → 该分区头部应钉住
    const shouldPin = naturalTop < barBottom - 1 && secBottom > barBottom + headH + 1
    if (shouldPin && !desired) {
      desired = g.key
      break
    }
  }
  if (desired !== pinnedHeadKey.value) {
    pinnedHeadKey.value = desired
    if (desired) {
      const sec = document.getElementById('sec-' + desired)
      const head = sec?.querySelector('.card-head')
      if (head) {
        const rect = head.getBoundingClientRect()
        pinnedHeadH.value = head.offsetHeight
        headPosStyle.value = {
          position: 'fixed',
          top: barBottom + 'px',
          left: rect.left + 'px',
          width: rect.width + 'px',
        }
      } else {
        pinnedHeadH.value = 0
        headPosStyle.value = {}
      }
    } else {
      pinnedHeadH.value = 0
      headPosStyle.value = {}
    }
  } else if (desired) {
    // 持续跟随栏底与卡片实时位置（栏兜底切换、旋转屏等都会改变几何）
    const sec = document.getElementById('sec-' + desired)
    const head = sec?.querySelector('.card-head')
    if (head) {
      const rect = head.getBoundingClientRect()
      headPosStyle.value = {
        position: 'fixed',
        top: barBottom + 'px',
        left: rect.left + 'px',
        width: rect.width + 'px',
      }
    }
  }
}

let scrollRoot = null
let boundRoot = null
let windowBound = false
let spyTimer = null
let spyLockTimer = null
let spyFallbackTimer = null
let spyLocked = false
let lastSpyAt = 0

function getScrollRoot() {
  // 滚动根动态判定：.app-main 可滚时用它；高度链被打断（老内核 100dvh 失效等）导致
  // body/文档成为真实滚动源时，改用文档滚动元素，保证 spy/跳转/吸顶都跟得上
  const main = scrollRoot || document.querySelector('.app-main')
  if (main && main.scrollHeight > main.clientHeight + 2) {
    scrollRoot = main
    return scrollRoot
  }
  const doc = document.scrollingElement || document.documentElement
  if (doc && doc.scrollHeight > (window.innerHeight || 0) + 2) {
    scrollRoot = doc
    return scrollRoot
  }
  scrollRoot = main
  return scrollRoot
}

function updateFilterArrows() {
  const row = filterRow.value
  if (!row) return
  showPrevArrow.value = row.scrollLeft > 4
  showNextArrow.value = row.scrollLeft + row.clientWidth < row.scrollWidth - 4
}

function scrollFilterChips(dir) {
  const row = filterRow.value
  if (!row) return
  row.scrollBy({ left: dir * Math.max(160, row.clientWidth * 0.6), behavior: 'smooth' })
}

function ensureActiveChipVisible() {
  const row = filterRow.value
  const el = row?.querySelector('.filter-chip.on')
  if (!row || !el) return
  const rr = row.getBoundingClientRect()
  const er = el.getBoundingClientRect()
  if (er.left < rr.left) row.scrollLeft -= rr.left - er.left + 8
  else if (er.right > rr.right) row.scrollLeft += er.right - rr.right + 8
  updateFilterArrows()
}

function updateActiveFromScroll() {
  const bar = filterBar.value
  if (!bar) return
  const barBottom = bar.getBoundingClientRect().bottom
  let cur = ''
  for (const g of GROUPS) {
    const sec = document.getElementById('sec-' + g.key)
    if (!sec) continue
    if (sec.getBoundingClientRect().top <= barBottom + 12) cur = g.key
  }
  const root = getScrollRoot()
  if (root && root.scrollHeight - root.scrollTop - root.clientHeight < 2) {
    cur = GROUPS[GROUPS.length - 1]?.key || cur
  }
  if (!cur) cur = GROUPS[0]?.key || ''
  if (cur && cur !== activeSection.value) {
    activeSection.value = cur
    ensureActiveChipVisible()
  }
}

function onSettingsScroll() {
  // 吸顶兜底必须在任何提前返回之前执行：滚动期间无论 spy 是否锁定都要保证 bar 钉住
  updateFilterBarPin()
  updateCardHeadFallback()
  if (spyLocked) {
    if (spyLockTimer) clearTimeout(spyLockTimer)
    spyLockTimer = setTimeout(() => {
      spyLockTimer = null
      spyLocked = false
      updateActiveFromScroll()
    }, 160)
    return
  }
  if (spyTimer) return
  const wait = Math.max(0, 80 - (Date.now() - lastSpyAt))
  spyTimer = setTimeout(() => {
    spyTimer = null
    lastSpyAt = Date.now()
    updateActiveFromScroll()
  }, wait)
}

function onSettingsResize() {
  updateFilterArrows()
  ensureActiveChipVisible()
  updateFilterBarPin()
  updateCardHeadFallback()
}

function jumpToSection(key) {
  if (!GROUPS.some((g) => g.key === key)) return
  const sec = document.getElementById('sec-' + key)
  if (!sec) return
  activeSection.value = key
  spyLocked = true
  if (spyTimer) {
    clearTimeout(spyTimer)
    spyTimer = null
  }
  if (spyLockTimer) clearTimeout(spyLockTimer)
  if (spyFallbackTimer) clearTimeout(spyFallbackTimer)
  spyFallbackTimer = setTimeout(() => {
    spyFallbackTimer = null
    spyLocked = false
  }, 1400)
  const barH = filterBar.value?.offsetHeight || 50
  const root = getScrollRoot()
  if (root) {
    const top = sec.getBoundingClientRect().top - root.getBoundingClientRect().top + root.scrollTop - barH - 4
    root.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
  } else {
    const top = sec.getBoundingClientRect().top + window.scrollY - barH - 4
    window.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
  }
  nextTick(ensureActiveChipVisible)
}

function bindSettingsScroll() {
  if (!windowBound) {
    window.addEventListener('scroll', onSettingsScroll, { passive: true })
    window.addEventListener('resize', onSettingsResize)
    windowBound = true
  }
  const root = getScrollRoot()
  if (root && boundRoot !== root) {
    if (boundRoot) boundRoot.removeEventListener('scroll', onSettingsScroll)
    root.addEventListener('scroll', onSettingsScroll, { passive: true })
    boundRoot = root
  }
}

function unbindSettingsScroll() {
  if (windowBound) {
    window.removeEventListener('scroll', onSettingsScroll)
    window.removeEventListener('resize', onSettingsResize)
    windowBound = false
  }
  if (boundRoot) {
    boundRoot.removeEventListener('scroll', onSettingsScroll)
    boundRoot = null
  }
  if (spyTimer) clearTimeout(spyTimer)
  if (spyLockTimer) clearTimeout(spyLockTimer)
  if (spyFallbackTimer) clearTimeout(spyFallbackTimer)
  spyTimer = spyLockTimer = spyFallbackTimer = null
  spyLocked = false
}

onMounted(() => {
  bindSettingsScroll()
  nextTick(() => {
    updateFilterArrows()
    updateActiveFromScroll()
    updateFilterBarPin()
  })
})
onActivated(() => {
  bindSettingsScroll()
  nextTick(() => {
    updateFilterArrows()
    updateActiveFromScroll()
    updateFilterBarPin()
  })
})
onDeactivated(unbindSettingsScroll)
onBeforeUnmount(unbindSettingsScroll)
</script>

<template>
  <div class="view">
    <!-- 吸顶筛选栏：9 个分类只做分区跳转，滚动时高亮当前分区 -->
    <!-- 部分安卓 WebView（X5 等）不支持 position:sticky，由 updateFilterBarPin() 以 fixed 定位兜底 -->
    <div v-show="filterBarSlotH > 0" class="settings-filterbar-slot" :style="{ height: filterBarSlotH + 'px' }"></div>
    <div ref="filterBar" class="settings-filterbar" :class="{ 'settings-filterbar-fixed': filterBarFixed }" :style="filterBarFixed ? filterBarPosStyle : null">
      <div class="settings-filter-inner">
        <button
          v-if="showPrevArrow"
          type="button"
          class="filter-arrow"
          aria-label="向左滚动分类"
          @click="scrollFilterChips(-1)"
        >‹</button>
        <div
          ref="filterRow"
          class="filter-row"
          role="tablist"
          aria-label="设置分类"
          @scroll.passive="updateFilterArrows"
        >
          <button
            v-for="g in GROUPS"
            :key="'chip-' + g.key"
            type="button"
            role="tab"
            class="filter-chip"
            :class="{ on: activeSection === g.key }"
            :aria-selected="activeSection === g.key"
            @click="jumpToSection(g.key)"
          >
            <span class="tone" :class="'tone-' + panelTone[g.key]" aria-hidden="true"></span>
            <span>{{ g.title }}</span>
          </button>
        </div>
        <button
          v-if="showNextArrow"
          type="button"
          class="filter-arrow"
          aria-label="向右滚动分类"
          @click="scrollFilterChips(1)"
        >›</button>
      </div>
    </div>

    <!-- 9 个分区纵向连排在一页，分区标题两层吸顶 -->
    <nav class="groups" aria-label="设置">
      <section
        v-for="g in GROUPS"
        :key="g.slug"
        :id="'sec-' + g.key"
        class="group scene"
        :data-section="g.key"
      >
        <div class="group-card">
          <div
            class="card-head-slot"
            v-show="pinnedHeadKey === g.key"
            :style="{ height: pinnedHeadH + 'px' }"
          ></div>
          <div
            class="card-head"
            :class="{ 'card-head-fixed': pinnedHeadKey === g.key }"
            :style="pinnedHeadKey === g.key ? headPosStyle : null"
          >
            <h2 class="card-title">{{ g.title }}</h2>
            <span class="tone" :class="'tone-' + panelTone[g.key]" aria-hidden="true"></span>
          </div>

          <!-- 常用控件：改完即保存 -->
          <template v-if="g.key === 'appearance'">
            <div class="row common-row">
              <span class="row-label">外观</span>
              <div class="seg" role="group" aria-label="外观">
                <button
                  type="button"
                  :class="{ on: theme === 'dark' }"
                  :aria-pressed="theme === 'dark'"
                  @click="setTheme('dark')"
                >深色</button>
                <button
                  type="button"
                  :class="{ on: theme === 'light' }"
                  :aria-pressed="theme === 'light'"
                  @click="setTheme('light')"
                >浅色</button>
              </div>
            </div>
          </template>

          <template v-else-if="g.key === 'rules'">
            <div class="row common-row">
              <span class="row-label">下载时机</span>
              <div class="seg" role="group" aria-label="下载时机">
                <button
                  v-for="t in TRIGGER_OPTIONS"
                  :key="t.v"
                  type="button"
                  :class="{ on: currentTrigger === t.v }"
                  :aria-pressed="currentTrigger === t.v"
                  :disabled="ruleSaving"
                  @click="setTrigger(t.v)"
                >{{ t.label }}</button>
              </div>
            </div>

            <div class="row common-col">
              <span class="row-label">挑片优先级</span>
              <div class="choice-row" role="group" aria-label="挑片优先级预设">
                <button
                  v-for="p in RULE_PRESETS"
                  :key="p.id"
                  type="button"
                  class="choice-chip"
                  :class="{ on: activePresetId === p.id }"
                  :aria-pressed="activePresetId === p.id"
                  :title="p.hint"
                  :disabled="ruleSaving"
                  @click="pickPreset(p)"
                >{{ p.label }}</button>
              </div>
            </div>
          </template>

          <template v-else-if="g.key === 'scrape'">
            <label class="row switch-row">
              <span class="row-main">
                <span class="row-label">启用刮削</span>
                <span class="row-value">{{ panelSummary.scrape }}</span>
              </span>
              <input
                class="sw"
                type="checkbox"
                :checked="!!scrapeCfg.enabled"
                :disabled="switchBusy !== ''"
                @change="toggleScrape($event.target.checked, $event.target)"
              />
            </label>
          </template>

          <template v-else-if="g.key === 'translate'">
            <label class="row switch-row">
              <span class="row-main">
                <span class="row-label">启用翻译</span>
                <span class="row-value">{{ panelSummary.translate }}</span>
              </span>
              <input
                class="sw"
                type="checkbox"
                :checked="!!translateCfg.enabled"
                :disabled="switchBusy !== ''"
                @change="toggleTranslate($event.target.checked, $event.target)"
              />
            </label>
          </template>

          <template v-else-if="g.key === 'library'">
            <label class="row switch-row">
              <span class="row-main">
                <span class="row-label">启用入库标记</span>
                <span class="row-value">{{ panelSummary.library }}</span>
              </span>
              <input
                class="sw"
                type="checkbox"
                :checked="!!libraryCfg.enabled"
                :disabled="switchBusy !== ''"
                @change="toggleLibrary($event.target.checked, $event.target)"
              />
            </label>
          </template>

          <template v-else-if="g.key === 'system'">
            <div class="row common-row">
              <span class="row-label">JavDB 访问模式</span>
              <div class="seg" role="group" aria-label="JavDB 访问模式">
                <button
                  v-for="m in RISK_MODES"
                  :key="m.v"
                  type="button"
                  :class="{ on: riskMode === m.v }"
                  :aria-pressed="riskMode === m.v"
                  :disabled="javdbSaving"
                  @click="pickRiskMode(m.v)"
                >{{ m.label }}</button>
              </div>
            </div>
          </template>

          <!-- 详细设置入口：打开对应面板 -->
          <template v-if="g.items.length">
            <button
              v-for="it in g.items"
              :key="it.k + '-' + g.key"
              type="button"
              class="row"
              @click="openPanel(it.k)"
            >
              <span class="tone" :class="'tone-' + panelTone[it.k]" aria-hidden="true"></span>
              <span class="row-main">
                <span class="row-label">{{ it.label }}</span>
                <span class="row-value">{{ panelSummary[it.summary || it.k] }}</span>
              </span>
              <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </template>

          <!-- 功能热更直接内嵌 -->
          <div v-if="g.key === 'update'" class="update-wrap">
            <UpdateSection />
          </div>
        </div>
      </section>
    </nav>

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
  --settings-filter-h: 50px;
  padding: 12px 16px 32px;
  max-width: 760px;
  margin: 0 auto;
}

/* ---------- 吸顶筛选栏：抵消 .app-main 顶部留白，滚动后贴安全区下沿 ---------- */
/* 按钮规格对齐全站 FilterBar 的 .chip：--touch-secondary 高、--r-m 圆角、--fs-caption1 字号 */
.settings-filterbar-slot {
  /* sticky 兜底占位：fixed 模式下补回 bar 的文档流高度，防内容跳动 */
  height: 0;
}
.settings-filterbar-fixed {
  /* fixed 兜底态：与 sticky 视觉一致，位置由 JS 每帧写入 */
  box-shadow: 0 4px 16px rgba(0, 0, 0, 0.12);
}
.settings-filterbar {
  position: sticky;
  /* 与全局 .sticky-bar 同口径：计入安全区，贴顶不压刘海 */
  top: calc(var(--safe-t) - var(--main-pt));
  z-index: var(--z-sticky);
  box-sizing: border-box;
  height: var(--settings-filter-h);
  margin-bottom: 12px;
  padding: 8px 10px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
}
.settings-filter-inner {
  display: flex;
  align-items: center;
  gap: 4px;
  height: var(--touch-secondary);
  min-width: 0;
}
.filter-arrow {
  position: relative;
  flex: none;
  width: var(--touch-secondary);
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0;
  border: 0;
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-title2);
  line-height: 1;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.filter-arrow:active {
  background: var(--bg-3);
}
.filter-row {
  flex: 1;
  min-width: 0;
  display: flex;
  align-items: center;
  gap: 8px;
  overflow-x: auto;
  overflow-y: hidden;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.filter-row::-webkit-scrollbar {
  display: none;
}
.filter-chip {
  flex: none;
  box-sizing: border-box;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    background var(--t-fast) var(--ease);
}
.filter-chip.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
@media (hover: hover) {
  .filter-chip:hover:not(.on) {
    background: var(--bg-3);
  }
}
/* 手机端与 FilterBar 同步放大一档到 34px；筛选栏内层与总高同步抬高，分区标题吸顶随之对齐 */
@media (max-width: 767px) {
  .view {
    --settings-filter-h: 52px;
  }
  .settings-filter-inner {
    height: 34px;
  }
  .filter-chip {
    height: 34px;
    padding: 0 9px;
  }
  .filter-arrow {
    width: 34px;
    height: 34px;
  }
}

/* ---------- 分组 + 设置项（档案索引语言，与全站 .card / FilterBar 同一套变量） ---------- */
.groups {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
/* 每个分区一张卡片：标题吸顶在筛选栏下，状态灯在卡头右侧 */
.group-card {
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: clip;
}
.card-head {
  position: sticky;
  top: calc(var(--settings-filter-h) + var(--safe-t) - var(--main-pt));
  z-index: 5;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 14px 16px;
  border-bottom: 1px solid var(--bd);
  background: var(--bg-2);
}
.card-head-slot {
  height: 0;
}
.card-head-fixed {
  box-shadow: 0 2px 10px rgba(0, 0, 0, 0.1);
}
.card-title {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-subhead);
  font-weight: 500;
  letter-spacing: 0.04em;
  color: var(--tx-3);
}

.row {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: var(--row-h);
  padding: 8px 16px;
  border: 0;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-1);
  text-align: left;
  font-size: var(--fs-subhead);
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
    background: var(--bg-2);
  }
  .seg button:hover:not(:disabled),
  .choice-chip:hover:not(:disabled) {
    color: var(--tx-1);
  }
}

/* 常用行：控件在右，整行不高亮为可点击（开关行除外） */
.common-row {
  cursor: default;
}
.common-row > .row-label {
  flex: 1;
  min-width: 0;
}
.common-col {
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
  cursor: default;
}
.switch-row {
  cursor: pointer;
}

/* 分段与点选 chip：对齐全站 .seg / .chip 规格（桌面 28px 分段钮 / 32px chip），
   触屏命中区由全局 coarse 规则与 ::after 扩展保证 */
.seg button {
  cursor: pointer;
}
.choice-row {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.choice-chip {
  position: relative;
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 500;
  cursor: pointer;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    background var(--t-fast) var(--ease);
}
.choice-chip.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
.choice-chip:disabled,
.seg button:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.switch-row:has(input:disabled) {
  opacity: 0.65;
  cursor: not-allowed;
}

/* 功能热更收进系统与维护卡片内，去掉内层重复卡片边框 */
.update-wrap {
  padding: 2px 0 8px;
}
.update-wrap :deep(.update) {
  margin-top: 0;
}
.update-wrap :deep(.update > .sec-title) {
  display: none;
}
.update-wrap :deep(.update-card) {
  border: 0;
  border-radius: 0;
  background: transparent;
}

/* 状态灯：四态语义 */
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
  overflow-wrap: anywhere;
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

/* 与全站 chip 一致：触屏端只扩命中区，不放大视觉（视觉规格桌面/触屏一致） */
@media (pointer: coarse) {
  .choice-chip::after,
  .filter-arrow::after {
    content: "";
    position: absolute;
    inset: -8px -4px;
  }
  .filter-arrow::after {
    left: 50%;
    top: 50%;
    width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

/* 窄屏：摘要不再省略号截断，允许自然换行；内边距收紧避免挤压 */
@media (max-width: 480px) {
  .row {
    gap: 10px;
    padding: 11px 12px;
  }
  .card-head {
    gap: 4px;
    padding: 12px;
  }
  .row-value {
    white-space: normal;
    overflow: visible;
    text-overflow: clip;
    overflow-wrap: anywhere;
  }
  .common-row {
    flex-wrap: wrap;
  }
}
</style>
