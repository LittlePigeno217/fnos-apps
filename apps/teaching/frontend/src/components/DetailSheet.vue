<script setup>
/**
 * 影片详情抽屉。
 *
 * 数据来源 /api/detail（javdb 网页通道），含封面、剧照、演员、磁力。
 *
 * 两个和窗口高度有关的设计决定：
 * 1. 主操作（订阅 / 一键下载）放在信息流末尾，随内容滚动，不悬浮遮挡；
 *    按钮带图标和文字，状态直接写在按钮上（无悬停提示也能看懂）。
 * 2. 长图默认折叠到 380px，点击展开；不展开时整页高度可控。
 */
import { riskState } from '../composables/riskState.js'
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { api, imgUrl } from '../api'
import {
  hasKana,
  normalizeTranslateSource,
  getCachedTitle,
  setCachedTitle,
  normalizeNumber,
  extractNumber,
  translateCfgReady,
  isRefusalTitle,
} from '../composables/posterTitle'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { toast } from '../store'
import {
  getDetail,
  isDetailFresh,
  requestDetail,
  requestDetailQuick,
} from '../composables/detailCache'
import { useLibraryBadges, ensureNumbers, LIB_PROVIDER_LABELS } from '../composables/useLibraryBadges'
import { ensureSubBadges } from '../composables/useSubBadges'
import {
  DL_STATES as DL_META,
  bumpDlRevision,
  dlRevision,
  normalizeState,
  ACTIVE_STATES,
  pct,
  fmtSize,
  fmtSpeedShort,
  canPauseTask,
  canResumeTask,
} from '../dlState'
import Sheet from './Sheet.vue'
import Lightbox from './Lightbox.vue'
import ConfirmDialog from './ConfirmDialog.vue'
import JavdbEntitySheet from './JavdbEntitySheet.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  number: { type: String, default: '' },
  mid: { type: String, default: '' },
  /**
   * 首帧种子：从列表卡片带过来的现成字段（封面/标题）。
   * 详情接口要 1.6~2.3 秒，期间抽屉只剩一个番号很难看。
   */
  seed: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue', 'download', 'openActor', 'openTag'])

const loading = ref(false)
const error = ref('')
const detail = ref(null)
const showAllPreviews = ref(false)
const acquiring = ref(false)

/* 实体跳转（番号前缀 / 系列 / 片商 / 导演）与嵌套详情 */
const entityOpen = ref(false)
const entityKind = ref('code')
const entityRef = ref('')
const nestedOpen = ref(false)
const nestedMovie = ref(null)

function openEntity(kind, refName) {
  const r = String(refName || '').trim()
  if (!kind || !r) return
  entityKind.value = kind
  entityRef.value = r
  entityOpen.value = true
}

function openNestedMovie(m) {
  if (!m || typeof m !== 'object') return
  nestedMovie.value = m
  nestedOpen.value = true
}

/** 从番号取前缀（SSIS-123 → SSIS；FC2 系列 → FC2），用于按前缀浏览同系列番号 */
const codePrefix = computed(() => {
  const s = String(number.value || '').trim().toUpperCase()
  if (!s) return ''
  if (/^FC2/i.test(s)) return 'FC2'
  const m = s.match(/^[A-Z]+/)
  return m ? m[0] : s.split(/[-_\s]/)[0]
})

/** 当前跟踪的下载任务（一键下载成功后用 key 拉真实状态、控制暂停/继续/取消） */
const activeKey = ref('')
const dlTask = ref(null)
const dlActionBusy = ref('')
const cancelOpen = ref(false)
const cancelDeleteFiles = ref(false)
const DL_POLL_MS = 2500
let dlPollTimer = 0
let dlReqSeq = 0
let dlMiss = 0
let dlLastState = ''

/* ---------------------------------------------------------------
 * 订阅
 * --------------------------------------------------------------- */
const subBusy = ref(false)

const subscribed = computed(() => !!detail.value?.subscribed)

/**
 * 一键下载按钮状态。
 *
 * 一键下载走后端 /tasks/acquire 按番号实时搜索并推送，不依赖前端已加载的
 * PT / BT / 磁力列表，所以按钮可用性不再按「无下载链接」判断；只有正在提交
 * 或台账状态本身不可再下（下载中/已提交/无磁力）时才禁用。
 */
const dlState = computed(() => {
  const t = dlTask.value
  if (t) {
    const ns = normalizeState(t)
    if (ns === 'completed') return 'completed'
    if (ns === 'paused') return 'paused'
    if (ns === 'deleted') return 'deleted'
    if (ACTIVE_STATES.includes(ns)) return 'downloading'
  }
  return String(detail.value?.dl_state || '')
})
const dlMeta = computed(() => DL_META[dlState.value] || DL_META[''])

/** 主按钮上的可见文案：状态一目了然，不依赖悬停提示与颜色 */
const acquireLabel = computed(() => {
  if (acquiring.value) return '推送中…'
  if (!dlState.value) return '一键下载'
  return (
    String(dlMeta.value.label || '')
      .replace(/^[^\p{L}\p{N}]+/u, '')
      .trim() || '一键下载'
  )
})

/** 进度条区域：有跟踪任务且处于进行中 / 失败态时替换主按钮 */
const dlNs = computed(() => (dlTask.value ? normalizeState(dlTask.value) : ''))
const showDlProgress = computed(
  () =>
    !!activeKey.value &&
    !!dlTask.value &&
    (ACTIVE_STATES.includes(dlNs.value) || dlNs.value === 'failed'),
)
const dlPct = computed(() => (dlTask.value ? pct(dlTask.value) : 0))
const dlStatusText = computed(() => {
  const map = {
    downloading: '下载中',
    queued: '排队中',
    pushing: '推送中',
    paused: '已暂停',
    failed: '下载失败',
  }
  return map[dlNs.value] || '下载中'
})
const dlSpeedText = computed(() => fmtSpeedShort(dlTask.value?.dl_speed))

/* ---------------------------------------------------------------
 * 长缩略图（剧情长条图）
 * --------------------------------------------------------------- */
/*
 * longSrc 只在预载成功后才赋值：直接设 src 的话，图还没到的那 5~20 秒
 * 会「既没图也没提示」，一片空白。先 new Image() 预载，onload 才写。
 */
const longSrc = ref('')
const longError = ref('')
const longLoading = ref(false)
const longFailedUrl = ref('')
const longExpanded = ref(false)
/** 换片令牌：旧图 onerror 可能在途，令牌不匹配就丢弃 */
let longLoadId = 0

/** 详情页题材标签：网页通道给 [{id,name}]，PT 兜底可能只给字符串，两种都接住 */
const detailTags = computed(() => {
  const out = []
  for (const t of detail.value?.tags || []) {
    const name = (typeof t === 'string' ? t : t?.name || '').trim()
    if (!name || out.some((x) => x.name === name)) continue
    out.push({ id: typeof t === 'string' ? '' : String(t?.id || ''), name })
  }
  return out
})

const title = computed(() => {
  const candidates = [
    detail.value?.title_zh,
    props.seed?.title_zh,
    detail.value?.title,
    detail.value?.origin_title,
    props.seed?.title,
  ].filter((s) => s && !isRefusalTitle(s))
  return candidates.find((s) => !hasKana(s)) || candidates[0] || ''
})

/**
 * 待翻译的原文 —— 必须是带日文原名、带番号的那一条。
 * javdb 详情缓存里的 title_ja 有时其实是中文（如「晚點在學校…」），
 * 直接拿它会把中文再翻一遍，还会丢掉番号和演员名。优先用列表卡片
 * 带过来的原始标题，其次再在详情字段里挑真正含假名的那条。
 */
const rawSourceTitle = computed(() => {
  const candidates = [
    props.seed?.title || '',
    detail.value?.title_ja || '',
    detail.value?.origin_title || '',
    detail.value?.title || '',
  ]
  return candidates.find((s) => hasKana(s)) || ''
})

/** 送翻译的原文与海报/刮削统一归一化（去番号、方括号、压缩空白），共享后端缓存键 */
const sourceTitle = computed(() => normalizeTranslateSource(rawSourceTitle.value))

/** 详情翻译身份的番号：显式番号优先，缺失时从原文标题 best-effort 提取 */
const translateNumber = computed(() => {
  const candidates = [
    detail.value?.number,
    props.number,
    props.seed?.number,
    props.seed?.code,
    props.seed?.display_number,
  ]
  for (const raw of candidates) {
    const n = normalizeNumber(raw)
    if (n) return n
  }
  return extractNumber(rawSourceTitle.value)
})

/** 只认假名；纯中文/纯英文/汉字标题不显示自动翻译 */
const canTranslate = computed(() => hasKana(sourceTitle.value))

const zhText = ref('')
const zhBusy = ref(false)
const zhErr = ref('')
const translateCfg = ref(null)

/** 保留原标题的番号前缀、演员名和分隔格式，只把中间的日文描述换成中文。 */
const formattedZh = computed(() => formatTranslatedTitle(rawSourceTitle.value, zhText.value))

/** 同步读 L1，打开/换片清空 zhText 后首帧仍显示中文。 */
const cachedZh = computed(() => getCachedTitle(sourceTitle.value, translateNumber.value, 'title'))
const formattedCachedZh = computed(() => formatTranslatedTitle(rawSourceTitle.value, cachedZh.value))

/** 标题行显示：有译文就替换原标题，不另起一行。 */
const displayTitle = computed(() => formattedZh.value || formattedCachedZh.value || title.value)

/** 换片/重译时让在途请求作废，避免上一部的译文写进这一部。 */
let translateSeq = 0
let autoKey = ''
let autoPendingKey = ''
let translateTimer = 0
let cfgPromise = null

function ensureTranslateCfg() {
  if (translateCfg.value) return Promise.resolve(translateCfg.value)
  if (!cfgPromise) {
    const task = api
      .translateCfg()
      .then((d) => {
        if (cfgPromise === task) translateCfg.value = d
        return d
      })
      .catch(() => null)
      .finally(() => {
        if (cfgPromise === task) cfgPromise = null
      })
    cfgPromise = task
  }
  return cfgPromise
}

function onTranslateCfgChanged() {
  translateCfg.value = null
  cfgPromise = null
  void ensureTranslateCfg()
}

/**
 * 首屏渲染完成后再启动自动翻译：配置请求和翻译请求都异步进行，
 * 不挂在详情加载链路里等待；译文未到之前标题一直显示原文。
 */
function scheduleAutoTranslate() {
  clearTimeout(translateTimer)
  translateTimer = setTimeout(() => {
    translateTimer = 0
    if (!props.modelValue) return
    void maybeAutoTranslate()
  }, 0)
}

/**
 * 开启标题翻译后，详情一打开就自动翻原标题。
 * 后端按「番号 + 字段」缓存，同一番号只翻译一次，第二次打开几乎零延迟；
 * 失败保留原标题，并提供可见的重试入口。
 */
async function maybeAutoTranslate() {
  const src = sourceTitle.value
  if (!src || !canTranslate.value || zhText.value || zhBusy.value) return
  const num = translateNumber.value
  // 列表/详情共享缓存：海报已翻过这个番号就直接用，零请求
  const cached = getCachedTitle(src, num, 'title')
  if (cached) {
    zhText.value = cached
    return
  }
  // 已有可用中文标题（title_zh 或计算后的 title 已是中文）就不再花额度自动翻
  const zhSeed = String(detail.value?.title_zh || props.seed?.title_zh || '').trim()
  if (zhSeed && !hasKana(zhSeed) && !isRefusalTitle(zhSeed)) return
  const cur = String(title.value || '').trim()
  if (cur && !hasKana(cur) && /[\u4e00-\u9fff]/.test(cur)) return
  const sig = `${num || ''}|${props.mid || ''}|${src}`
  if (autoKey === sig || autoPendingKey === sig) return
  autoPendingKey = sig

  try {
    const seq = translateSeq
    const cfg = await ensureTranslateCfg()
    if (seq !== translateSeq) return
    if (zhText.value || zhBusy.value || sourceTitle.value !== src) return
    autoKey = sig
    if (!translateCfgReady(cfg)) await doTranslateCacheOnly()
    else await doTranslate(false)
  } finally {
    if (autoPendingKey === sig) autoPendingKey = ''
  }
}

/** 未就绪只补缓存；miss/异常静默，旧片结果丢弃。 */
async function doTranslateCacheOnly() {
  const src = sourceTitle.value
  if (!src || zhBusy.value) return
  const num = translateNumber.value
  const seq = ++translateSeq
  zhBusy.value = true
  try {
    const d = await api.translateTitle(src, false, false, num, 'title', true)
    if (seq !== translateSeq) return
    if (d && d.ok && d.zh && !isRefusalTitle(d.zh)) {
      zhText.value = d.zh
      setCachedTitle(src, d.zh, num, 'title')
    }
  } catch {
    // 只读缓存未命中/异常不是翻译失败，不写 zhErr、不弹提示。
  } finally {
    if (seq === translateSeq) zhBusy.value = false
  }
}

const RETRY_COOLDOWN_MS = 6000
const retryCooling = ref(false)
let retryCooldownTimer = 0

function clearRetryCooldown() {
  clearTimeout(retryCooldownTimer)
  retryCooldownTimer = 0
  retryCooling.value = false
}

/** 重试默认 no_cache + force；首次手动翻译保留缓存，两者共用短冷却。 */
function onRetryClick(noCache = true) {
  if (zhBusy.value || retryCooling.value) return
  retryCooling.value = true
  clearTimeout(retryCooldownTimer)
  retryCooldownTimer = setTimeout(() => {
    retryCooldownTimer = 0
    retryCooling.value = false
  }, RETRY_COOLDOWN_MS)
  void doTranslate(noCache, true)
}

async function doTranslate(noCache = false, force = false) {
  const src = sourceTitle.value
  if (!src || zhBusy.value) return
  const num = translateNumber.value

  const seq = ++translateSeq
  zhBusy.value = true
  zhErr.value = ''
  try {
    // 自动流程永不传 no_cache；只有用户主动点重译/强制翻译才由按钮传 true
    // 显式重译走 no_cache + force；自动流程命中番号缓存时秒回
    const d = await api.translateTitle(src, noCache, force, num, 'title')
    if (seq !== translateSeq) return
    const zhOut = d && d.ok ? String(d.zh || '').trim() : ''
    if (zhOut && isRefusalTitle(zhOut)) {
      zhText.value = ''
      zhErr.value = '译文被上游内容审核拦截，未写入缓存，可重试或到设置页更换翻译来源'
      toast(zhErr.value, 'err', 3000)
      return
    }
    zhText.value = (d && d.zh) || ''
    // 写回共享缓存：详情翻过的番号，列表/下次打开详情都零请求
    if (zhText.value) setCachedTitle(src, zhText.value, num, 'title')
    if (!zhText.value) {
      zhErr.value = '未取到译文，稍后可重试'
      toast(zhErr.value, 'err', 3000)
    }
  } catch (e) {
    if (seq !== translateSeq) return
    zhErr.value = e.message || '翻译失败'
    toast(zhErr.value, 'err', 3000)
  } finally {
    if (seq === translateSeq) zhBusy.value = false
  }
}

function escapeRegExp(s) {
  return String(s).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}

/**
 * 把译文套回原标题的格式：保留番号前缀和原文演员名，只换中间的描述。
 * 例句：SNIS-778 ありなと… 橋本ありな → SNIS-778 晚点在学校… 橋本ありな
 */
function formatTranslatedTitle(src, zh) {
  const original = String(src || '').trim()
  let body = String(zh || '').trim()
  if (!original || !body) return body

  // 番号前缀（SNIS-778 / FC2-PPV-123 等）保持原文写法
  const codeMatch = original.match(/^([A-Z0-9]+(?:[-_][A-Z0-9]+)+)\s*/i)
  const code = codeMatch ? codeMatch[1] : ''
  if (code) {
    body = body.replace(new RegExp('^\\s*' + escapeRegExp(code) + '\\s*[-—:：·]?\\s*', 'i'), '')
  }

  // 演员名按原文保留，避免被翻译成别的写法
  const names = []
  const pushName = (n) => {
    const v = String(n || '').trim()
    if (v && !names.includes(v)) names.push(v)
  }
  for (const a of actors.value) pushName(typeof a === 'string' ? a : a?.name || '')
  String(props.seed?.actor || '')
    .split(/[、,，/]/)
    .forEach(pushName)
  const kept = names
    .filter((n) => original.includes(n))
    .sort((a, b) => original.indexOf(a) - original.indexOf(b))

  // 详情里的演员列表和标题里的演员偶尔对不上（标题写「橋本ありな」，演员栏写「新ありな」）。
  // 番号标题一般把演员放在最后一段，兜底保留这一段，避免译文把演员也翻掉。
  if (!kept.length) {
    const parts = original.replace(/^\s*[A-Z0-9]+(?:[-_][A-Z0-9]+)*\s*/i, '').split(/\s+/).filter(Boolean)
    const tail = parts[parts.length - 1] || ''
    if (parts.length >= 2 && /[぀-ヿ]/.test(tail) && tail.length <= 12) kept.push(tail)
  }

  if (kept.length && !kept.some((n) => body.includes(n))) {
    const actor = kept.join(' ')
    const punct = body.match(/^(.*[!！?？。．])\s*(\S+)$/)
    if (punct) {
      // 译文常把演员也翻出来（一般在最后一个中文标点后），换回原文写法
      body = `${punct[1]} ${actor}`
    } else {
      const parts = body.split(/\s+/).filter(Boolean)
      if (parts.length > 1) {
        // 没有标点时也常把演员放最后一段；只要和原文演员有共同字就替换它，
        // 否则直接补在后面，避免出现「有菜桥本 橋本ありな」这种重复。
        const last = parts[parts.length - 1]
        const shared = kept.some((n) => [...n].some((ch) => last.includes(ch)))
        parts[parts.length - 1] = shared ? actor : `${last} ${actor}`
        body = parts.join(' ')
      } else {
        body = `${body} ${actor}`
      }
    }
  }

  return `${code ? code + ' ' : ''}${body}`.trim()
}

const number = computed(() => detail.value?.number || props.number)
const baseCover = computed(() =>
  imgUrl(detail.value?.cover || props.seed?.cover || props.seed?.thumb || ''),
)

/* ---------------------------------------------------------------
 * 媒体库入库状态（只在面板右上角展示状态，不提供手动关联）
 * --------------------------------------------------------------- */
const {
  statusFor,
  refreshStatus,
  loadConfig: loadLibraryConfig,
  config: libraryCfg,
} = useLibraryBadges()
const libStatus = computed(() => statusFor(number.value))
const libProviderLabel = computed(
  () => LIB_PROVIDER_LABELS[libStatus.value?.provider] || libStatus.value?.provider || '媒体库',
)
// 手动取消关联会持久化覆盖自动扫描结果，文案要说清为什么仍显示未入库
const libStateLabel = computed(() => {
  const st = libStatus.value
  if (st?.in_library) return `已入库 · ${libProviderLabel.value}`
  if (st?.matched_by === 'manual_unlink') return '未入库 · 已手动取消关联'
  return '未入库'
})
const cover = computed(() => {
  if (baseCover.value) return baseCover.value
  const st = libStatus.value
  const allowPoster = libraryCfg.value ? libraryCfg.value.use_emby_poster !== false : true
  if (st?.in_library && allowPoster && st.poster_url) return imgUrl(st.poster_url)
  return ''
})

let libTimer = 0

/**
 * 媒体库配置 / 入库状态属于次要信息：等首屏这一帧画完再批量探一次，
 * 不阻塞标题、封面、番号、演员、发行日的渲染。
 */
function scheduleLibraryProbe(num) {
  clearTimeout(libTimer)
  if (!num) return
  libTimer = setTimeout(() => {
    libTimer = 0
    if (!props.modelValue) return
    // 每次打开详情都向后端要一次最新入库状态（后端缓存优先，开销小），
    // 其它页缓存的状态也一起更新，切回海报墙时角标不会停在上次的结果
    ensureNumbers([num])
    void refreshStatus(num, false)
    loadLibraryConfig()
  }, 0)
}

watch(
  () => [props.modelValue, number.value],
  ([open, num]) => {
    if (open && num) scheduleLibraryProbe(num)
    else clearTimeout(libTimer)
  },
  { immediate: true },
)

const previews = computed(() => detail.value?.preview_images || [])

/** 素材 URL 清单（CLI assets list，只读；点开按需加载） */
const assetsOpen = ref(false)
const assetsLoading = ref(false)
const assetsItems = ref([])
const assetsErr = ref('')

async function toggleAssets() {
  assetsOpen.value = !assetsOpen.value
  if (!assetsOpen.value || assetsItems.value.length) return
  assetsLoading.value = true
  assetsErr.value = ''
  try {
    const num = detail.value?.number || ''
    const r = await api.javdbAssets(num, 'image')
    const d = r?.data || r || {}
    const list = d.assets || d.items || d.urls || []
    assetsItems.value = list
      .map((x) => (typeof x === 'string' ? { url: x } : { url: x.url || x.link || '', type: x.type || '' }))
      .filter((x) => x.url)
    if (!assetsItems.value.length) assetsErr.value = '没有发现素材'
  } catch (e) {
    assetsErr.value = e.message || '素材读取失败'
  } finally {
    assetsLoading.value = false
  }
}
const actors = computed(() => detail.value?.actors || [])
const magnets = computed(() => detail.value?.magnets || [])

/* ---------------------------------------------------------------
 * PT 种子（二次请求补）
 * --------------------------------------------------------------- */
const ptSearched = ref([])
const ptLoading = ref(false)
const ptTorrents = computed(() => {
  const cached = detail.value?.pt_torrents || []
  const extra = ptSearched.value || []
  if (!extra.length) return cached
  if (!cached.length) return extra
  const seen = new Set(cached.map((t) => `${t.site_id || ''}::${t.torrent_id || ''}`))
  return [
    ...cached,
    ...extra.filter((t) => !seen.has(`${t.site_id || ''}::${t.torrent_id || ''}`)),
  ]
})

/** 一键下载按钮：只在有 PT 种子且不在加载中时显示 */
const showAcquire = computed(() => !ptLoading.value && ptTorrents.value.length > 0)

/* ---------------------------------------------------------------
 * 外部 BT 源（二次请求补）
 * --------------------------------------------------------------- */
const btTorrents = ref([])
const btLoading = ref(false)
const btError = ref('')

/** 正在换票的 PT 种子下标，防重复点击 */
const ptBusy = ref(-1)

function resLabel(r) {
  const s = String(r || '').toLowerCase()
  if (s === '4k') return '4K'
  if (s === '1080p') return '1080P'
  if (s === '720p') return '720P'
  return String(r || '')
}

function fmtBytes(bytes) {
  const n = Number(bytes) || 0
  if (!n) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1024) return (gb / 1024).toFixed(2) + ' TB'
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (n / 1024 ** 2).toFixed(0) + ' MB'
}

/** 下载 PT 种子 —— 直接推送到下载器，和磁力行为一致 */
async function downloadTorrent(t, i) {
  if (ptBusy.value >= 0) return
  ptBusy.value = i
  try {
    await api.ptSquareDownload({
      site_id: t.site_id,
      torrent_id: t.torrent_id,
      title: t.title || '',
      number: number.value || '',
      size: t.size || 0,
    })
    bumpDlRevision()
    toast('已加入下载队列，可关闭页面', 'ok', 2600)
  } catch (e) {
    toast(e.message || '加入队列失败', 'err', 4000)
  } finally {
    ptBusy.value = -1
  }
}

const btBusy = ref(-1)

/** 推送外部 BT 源的种子（后端按 site_id 前缀分发） */
async function downloadBt(t, i) {
  if (btBusy.value >= 0) return
  btBusy.value = i
  try {
    await api.ptSquareDownload({
      site_id: t.site_id,
      torrent_id: t.download_url || t.torrent_id,
      title: t.title || '',
      number: number.value || '',
      size: t.size || 0,
    })
    bumpDlRevision()
    toast('已加入下载队列，可关闭页面', 'ok', 2600)
  } catch (e) {
    toast(e.message || '加入队列失败', 'err', 4000)
  } finally {
    btBusy.value = -1
  }
}

function openPage(url) {
  if (!url) return
  window.open(url, '_blank', 'noopener')
}

const cnsub = computed(() => !!detail.value?.cnsub)

const shownPreviews = computed(() =>
  showAllPreviews.value ? previews.value : previews.value.slice(0, 4),
)

/* ---------- 图片灯箱 ---------- */
/*
 * 灯箱列表 = [封面, ...剧照]。
 * 剧照必须用 large_url（800px 实拍图），thumb_url 只有 200px 宽，
 * 放大后全是马赛克。
 */
const lbOpen = ref(false)
const lbStart = ref(0)

/** 灯箱自己压一层返回：先关灯箱，再关详情抽屉 */
let lbLayerId = null
watch(lbOpen, (open) => {
  if (open) {
    lbLayerId = pushBackLayer(() => { lbOpen.value = false })
  } else if (lbLayerId) {
    popBackLayer(lbLayerId)
    lbLayerId = null
  }
})

/** 系统返回：由最上层调用，灯箱开着就先关灯箱 */
function handleBack() {
  if (lbOpen.value) {
    lbOpen.value = false
    return
  }
  emit('update:modelValue', false)
}
defineExpose({ handleBack })

const lbImages = computed(() => {
  const list = []
  const c = cover.value
  if (c) list.push(c)
  for (const p of previews.value) {
    const u = p?.large_url || p?.thumb_url || ''
    // 灯箱图片同样走 imgUrl()：本地 /api/img 补 /app/teaching 前缀，外链走本地代理。
    if (u) list.push(imgUrl(u))
  }
  return list
})

/** 长图需要单独看，用覆盖层：平时为 null，走 lbImages。 */
const lbOverride = ref(null)
const lbList = computed(() => lbOverride.value || lbImages.value)

/** 封面大图下标偏移：有封面时剧照从 1 开始 */
const previewOffset = computed(() => (cover.value ? 1 : 0))

function openPreview(i) {
  lbStart.value = i + previewOffset.value
  lbOpen.value = true
}

function openCover() {
  if (!cover.value) return
  lbStart.value = 0
  lbOpen.value = true
}

/** 预热刚拉回的完整详情在这个窗口内直接复用，避免点开时立刻重复请求。 */
const FULL_REFRESH_MIN_AGE = 30 * 1000
let loadSeq = 0
let ptReqSeq = 0
let btReqSeq = 0

function applyDetail(data) {
  if (!data || typeof data !== 'object') return
  detail.value = data
  error.value = ''
  loading.value = false
  scheduleAutoTranslate()
}

async function load() {
  if (!props.number && !props.mid) return

  const seq = ++loadSeq
  const num = props.number || ''
  const mid = String(props.mid || '').trim()

  // 先读本地缓存，命中就立刻画（详情冷查询要 5~6 秒），后台静默刷新
  const cached = getDetail(num, mid)
  let haveDetail = false
  let fullPromise = null

  if (cached) {
    haveDetail = true
    applyDetail(cached)
    if (!riskState.blocked && (!isDetailFresh(num, mid, FULL_REFRESH_MIN_AGE) || !Array.isArray(cached.magnets))) {
      fullPromise = requestDetail(num, mid, true)
    }
  } else {
    loading.value = true
    error.value = ''
    detail.value = null
    // 完整详情立即发起，不等 quick 返回
    fullPromise = requestDetail(num, mid, true)
  }

  // 分段读取第一段：只读后端内存缓存（含过期旧值），不触发 javdb 网络。
  // 与完整详情共用单飞请求；已启动 full 时直接复用，不重复请求 quick。
  let quickPromise = null
  if (!cached) {
    quickPromise = requestDetailQuick(num, mid, true)
      .then((quick) => {
        if (seq !== loadSeq || haveDetail) return
        if (quick?.hit && quick?.data) {
          haveDetail = true
          applyDetail(quick.data)
        }
      })
      .catch(() => {
        // 第一段失败就继续等完整请求，不加任何用户可见错误
      })
  }

  // PT 实时搜索 / BT 源 / 长缩略图各自独立请求，绝不等完整详情返回才发
  if (props.number) {
    const wantNum = props.number
    window.setTimeout(() => {
      if (seq !== loadSeq || !props.modelValue) return
      loadPt(wantNum)
      loadBt(wantNum)
      loadLong(wantNum)
    }, 0)
  }

  if (fullPromise) {
    try {
      const fresh = await fullPromise
      if (seq !== loadSeq) return
      if (fresh && typeof fresh === 'object') {
        haveDetail = true
        applyDetail(fresh)
      } else if (!haveDetail) {
        error.value = '详情数据异常'
      }
    } catch (e) {
      if (seq !== loadSeq) return
      // 完整请求失败时再看 quick 有没有命中，命中就继续显示缓存内容
      if (quickPromise) await quickPromise
      if (seq !== loadSeq) return
      // 有缓存时刷新失败不要弹错 —— 用户看到的是缓存内容
      if (!haveDetail) error.value = e.message || '详情加载失败'
    } finally {
      if (seq === loadSeq) loading.value = false
    }
  }
}

/** 异步补「按番号实时搜到的 PT 种子」。失败静默。 */
async function loadPt(num) {
  const seq = ++ptReqSeq
  ptSearched.value = []
  ptLoading.value = true
  try {
    const d = await api.detailPt(num)
    if (seq !== ptReqSeq) return
    ptSearched.value = (d && d.items) || []
  } catch (e) {
    if (seq !== ptReqSeq) return
    ptSearched.value = []
  } finally {
    if (seq === ptReqSeq) ptLoading.value = false
  }
}

/** 异步补外部 BT 源。失败静默。 */
async function loadBt(num) {
  const seq = ++btReqSeq
  btTorrents.value = []
  btError.value = ''
  btLoading.value = true
  try {
    const d = await api.detailBt(num)
    if (seq !== btReqSeq) return
    btTorrents.value = (d && d.items) || []
  } catch (e) {
    if (seq !== btReqSeq) return
    btError.value = 'BT 源暂时搜不到，稍后再试'
  } finally {
    if (seq === btReqSeq) btLoading.value = false
  }
}

/** 是否已有任意可展示的下载链接（PT / BT / 磁力） */
const hasLinks = computed(
  () => ptTorrents.value.length + magnets.value.length + btTorrents.value.length > 0,
)
const linksLoading = computed(() => ptLoading.value || btLoading.value)

/** 空态「重新搜索」：重新拉一遍 PT 与 BT 链接 */
function retryLinks() {
  if (!number.value || linksLoading.value) return
  loadPt(number.value)
  loadBt(number.value)
}

/* ---------------------------------------------------------------
 * 长缩略图
 * --------------------------------------------------------------- */

/** 重置长图状态（换片/重试时用）。令牌 +1 让在途回调作废。 */
function resetLong() {
  longLoadId++
  longSrc.value = ''
  longError.value = ''
  longLoading.value = false
  longFailedUrl.value = ''
  longExpanded.value = false
}

/**
 * 预载长图：拿到像素才画。
 * 所有图片地址统一走 imgUrl()（本地 /api/img 代理；外链也由代理取，不再直连图床）。
 */
function paintLong(url) {
  const raw = String(url || '')
  if (!raw) return

  const token = ++longLoadId
  longFailedUrl.value = raw
  longSrc.value = ''
  longError.value = ''
  longLoading.value = true

  // 后端 /api/longimage 返回 /api/img?... 代理地址（补 /app/teaching 前缀）；
  // 外链图床也经 imgUrl() 走本地代理，避免防盗链 403 与移动端直连流量。
  const target = imgUrl(raw)
  if (!target) {
    longLoading.value = false
    longFail('剧情长图没加载出来，点重试再试一次')
    return
  }

  const probe = new Image()
  probe.decoding = 'async'
  // 图床校验 Referer，带 Referer 一律 403
  probe.referrerPolicy = 'no-referrer'

  probe.onload = () => {
    if (token !== longLoadId) return
    longLoading.value = false
    longFailedUrl.value = ''
    // 必须存 target（本次真正预载成功的地址），存 raw 会导致渲染时又裂
    longSrc.value = target
  }

  probe.onerror = () => {
    if (token !== longLoadId) return
    longLoading.value = false
    longFail('剧情长图没加载出来，点重试再试一次')
  }

  probe.src = target
}

function longFail(text) {
  longError.value = text
  if (!longFailedUrl.value) longFailedUrl.value = longSrc.value
  // 原始地址只留在调试日志里，界面不向用户暴露技术细节
  if (longFailedUrl.value) console.warn('[longimage] 加载失败：', longFailedUrl.value)
  longSrc.value = ''
}

/**
 * 加载长图：先问后端要 URL（有 7 天缓存），再预载。
 * 令牌在 await 前捕获，回来后先比对，防长图串号。
 */
async function loadLong(num, force = false) {
  if (!num) return

  resetLong()
  const myToken = longLoadId
  const wantNum = String(num).trim().toUpperCase()
  longLoading.value = true

  try {
    const d = await api.longImage(num, force)

    if (myToken !== longLoadId) return
    const nowNum = String(props.number || '').trim().toUpperCase()
    if (nowNum && nowNum !== wantNum) return

    const url = (d && d.url) || ''
    if (!url) {
      // 两个源都没找到 —— 不是错误，只是这部片没有长图。静默不显示。
      longLoading.value = false
      return
    }
    paintLong(url)
  } catch (e) {
    if (myToken !== longLoadId) return
    longLoading.value = false
    console.warn('[longimage] 获取失败：', e)
    longFail('剧情长图没加载出来，点重试再试一次')
  }
}

function onLongClick() {
  if (!longExpanded.value) {
    longExpanded.value = true
    return
  }
  openLongLightbox()
}

function openLongLightbox() {
  if (!longSrc.value) return
  lbOverride.value = [longSrc.value]
  lbStart.value = 0
  lbOpen.value = true
}

/* ---------------------------------------------------------------
 * 影片评论：默认折叠不加载，用户点开才请求；手动翻页；纯文本渲染
 * --------------------------------------------------------------- */
const COMMENTS_PAGE_SIZE = 20
const commentsOpen = ref(false)
const comments = ref([])
const commentsPage = ref(1)
const commentsLoading = ref(false)
const commentsError = ref('')
const commentsLoaded = ref(false)
const commentsHasMore = ref(false)
let commentsReqSeq = 0

function resetComments() {
  commentsReqSeq++
  commentsOpen.value = false
  comments.value = []
  commentsPage.value = 1
  commentsLoading.value = false
  commentsError.value = ''
  commentsLoaded.value = false
  commentsHasMore.value = false
}

async function loadComments(page = 1) {
  const num = String(number.value || props.number || '').trim()
  if (!num) return
  const seq = ++commentsReqSeq
  commentsLoading.value = true
  commentsError.value = ''
  try {
    const d = await api.comments(num, page, COMMENTS_PAGE_SIZE)
    if (seq !== commentsReqSeq) return
    const list = Array.isArray(d?.comments) ? d.comments : []
    comments.value = list
    commentsPage.value = page
    commentsLoaded.value = true
    commentsHasMore.value =
      typeof d?.has_more === 'boolean' ? d.has_more : list.length >= COMMENTS_PAGE_SIZE
  } catch (e) {
    if (seq !== commentsReqSeq) return
    commentsError.value = e?.message || '评论加载失败'
    commentsLoaded.value = true
  } finally {
    if (seq === commentsReqSeq) commentsLoading.value = false
  }
}

function toggleComments() {
  if (commentsOpen.value) {
    commentsOpen.value = false
    return
  }
  commentsOpen.value = true
  if (!commentsLoaded.value) loadComments(1)
}

function commentsPrev() {
  if (commentsPage.value <= 1 || commentsLoading.value) return
  loadComments(commentsPage.value - 1)
}

function commentsNext() {
  if (!commentsHasMore.value || commentsLoading.value) return
  loadComments(commentsPage.value + 1)
}

/** 评论字段兼容 CLI 不同版本的键名；内容只作为纯文本展示，绝不解析 HTML */
function commentText(c) {
  if (!c || typeof c !== 'object') return String(c ?? '')
  return String(c.content ?? c.text ?? c.body ?? c.comment ?? '').trim()
}
function commentAuthor(c) {
  if (!c || typeof c !== 'object') return ''
  return String(c.author ?? c.username ?? c.user ?? c.nickname ?? '').trim()
}
function commentScore(c) {
  if (!c || typeof c !== 'object') return ''
  const s = c.score ?? c.rating ?? c.rate ?? ''
  return s === '' || s == null ? '' : String(s)
}
function commentTime(c) {
  if (!c || typeof c !== 'object') return ''
  return String(c.time ?? c.date ?? c.created_at ?? c.created ?? '').trim()
}

watch(
  () => [props.modelValue, props.number, props.mid],
  ([v]) => {
    if (v) {
      showAllPreviews.value = false
      resetComments()
      // 换片要清掉上一部的数据，否则会短暂显示上一部的内容。
      // 有缓存时 load() 会立刻填回来。
      detail.value = null
      stopDlPoll()
      dlReqSeq++
      activeKey.value = ''
      dlTask.value = null
      dlMiss = 0
      dlLastState = ''
      btTorrents.value = []
      btError.value = ''
      btLoading.value = false
      ptReqSeq++
      ptSearched.value = []
      ptLoading.value = false
      btReqSeq++
      translateSeq++
      clearTimeout(translateTimer)
      translateTimer = 0
      autoKey = ''
      autoPendingKey = ''
      zhText.value = ''
      zhErr.value = ''
      zhBusy.value = false
      clearRetryCooldown()
      resetLong()
      lbOverride.value = null
      load()
    }
  },
  { immediate: true },
)

/** FE-18：标题指纹变化（换片/详情补全后原文变化）时作废旧译文与在途请求 */
const titleTranslateFingerprint = computed(
  () => `${translateNumber.value}|${props.mid || ''}|${sourceTitle.value}`,
)
watch(titleTranslateFingerprint, (fp, prev) => {
  if (fp === prev || !props.modelValue) return
  translateSeq++
  clearTimeout(translateTimer)
  translateTimer = 0
  autoKey = ''
  autoPendingKey = ''
  zhText.value = ''
  zhErr.value = ''
  zhBusy.value = false
  clearRetryCooldown()
  scheduleAutoTranslate()
})

/** 打开详情 / 番号确定后同步一次真实下载状态；关闭时停轮询 */
watch(
  () => [props.modelValue, number.value],
  ([open, num]) => {
    if (open && num) {
      dlMiss = 0
      void refreshDlTask()
    } else if (!open) {
      stopDlPoll()
    }
  },
  { immediate: true },
)

/** 其它操作推送下载后（bumpDlRevision）详情页同步刷新 */
watch(dlRevision, () => {
  if (props.modelValue && !acquiring.value) void refreshDlTask()
})

function close() {
  emit('update:modelValue', false)
}

/* ---------------------------------------------------------------
 * 下载任务跟踪：按 key / 番号从 /downloads 拉真实状态
 * --------------------------------------------------------------- */
function stopDlPoll() {
  if (dlPollTimer) {
    clearInterval(dlPollTimer)
    dlPollTimer = 0
  }
}

function startDlPoll() {
  if (dlPollTimer || !props.modelValue || document.hidden) return
  if (!dlTask.value || !ACTIVE_STATES.includes(normalizeState(dlTask.value))) return
  dlPollTimer = window.setInterval(() => {
    if (!props.modelValue || document.hidden) return
    void refreshDlTask()
  }, DL_POLL_MS)
}

function taskDlState(ns) {
  if (ns === 'completed') return 'completed'
  if (ns === 'paused') return 'paused'
  if (ns === 'deleted') return 'deleted'
  if (ns === 'failed') return ''
  if (ACTIVE_STATES.includes(ns)) return 'downloading'
  return ''
}

/** 拉一次下载台账，把当前番号 / key 对应任务的真实状态同步到详情页。 */
async function refreshDlTask() {
  const num = String(number.value || props.number || '').trim()
  if (!num) return
  const seq = ++dlReqSeq
  try {
    const d = await api.downloads(200)
    if (seq !== dlReqSeq) return
    const list = d?.downloads || d?.items || []
    const want = num.toUpperCase()
    const isLive = (x) => {
      const ns = normalizeState(x)
      return ACTIVE_STATES.includes(ns) || ns === 'failed'
    }
    const mine = list.filter(
      (x) => String(x?.number || '').trim().toUpperCase() === want,
    )
    let it = null
    if (activeKey.value) {
      it = list.find((x) => String(x?.key || '') === activeKey.value) || null
      // 跟踪中的任务已结束 / 台账里查不到时，若同番号又有新的活跃任务则切过去
      if (it && !isLive(it)) {
        const live = mine.find(isLive)
        if (live) it = live
      }
    }
    if (!it) {
      it = mine.find(isLive) || mine[0] || null
    }
    if (it) {
      dlMiss = 0
      if (it.key) activeKey.value = String(it.key)
      dlTask.value = it
      const ns = normalizeState(it)
      if (detail.value) detail.value.dl_state = taskDlState(ns)
      if (dlLastState && dlLastState !== ns) {
        if (ns === 'completed') toast(`${num} 下载完成`, 'ok')
        else if (ns === 'failed') toast(`${num} 下载失败`, 'err', 4000)
      }
      dlLastState = ns
      if (ACTIVE_STATES.includes(ns)) startDlPoll()
      else stopDlPoll()
    } else if (activeKey.value) {
      // 台账连续两次查不到这条：任务已被外部清掉，停止跟踪并恢复主按钮
      dlMiss += 1
      if (dlMiss >= 2) {
        activeKey.value = ''
        dlTask.value = null
        dlLastState = ''
        dlMiss = 0
        if (detail.value && detail.value.dl_state === 'downloading') detail.value.dl_state = ''
        stopDlPoll()
      }
    } else {
      dlTask.value = null
      stopDlPoll()
    }
  } catch {
    // 轮询失败静默，下一轮再试
  }
}

function onDlVisibility() {
  if (!props.modelValue) return
  if (document.hidden) {
    stopDlPoll()
    return
  }
  if (dlTask.value && ACTIVE_STATES.includes(normalizeState(dlTask.value))) {
    void refreshDlTask()
    startDlPoll()
  }
}

onMounted(() => {
  document.addEventListener('visibilitychange', onDlVisibility)
  window.addEventListener('teaching:translate-cfg-changed', onTranslateCfgChanged)
})
onUnmounted(() => {
  stopDlPoll()
  dlReqSeq++
  clearRetryCooldown()
  document.removeEventListener('visibilitychange', onDlVisibility)
  window.removeEventListener('teaching:translate-cfg-changed', onTranslateCfgChanged)
})

async function pauseDl() {
  const key = activeKey.value
  const it = dlTask.value
  if (!key || !it || dlActionBusy.value) return
  dlActionBusy.value = 'pause'
  try {
    const d = await api.downloadsPause(key)
    dlTask.value = { ...it, state: 'paused', dl_speed: 0 }
    dlLastState = 'paused'
    toast(d?.message || '已暂停', 'ok')
    await refreshDlTask()
  } catch (e) {
    toast(e.message || '暂停失败', 'err')
  } finally {
    dlActionBusy.value = ''
  }
}

async function resumeDl() {
  const key = activeKey.value
  const it = dlTask.value
  if (!key || !it || dlActionBusy.value) return
  dlActionBusy.value = 'resume'
  try {
    const d = await api.downloadsResume(key)
    dlTask.value = { ...it, state: 'downloading', dl_speed: 0 }
    dlLastState = 'downloading'
    toast(d?.message || '已开始', 'ok')
    await refreshDlTask()
    startDlPoll()
  } catch (e) {
    toast(e.message || '继续失败', 'err')
  } finally {
    dlActionBusy.value = ''
  }
}

async function retryDl() {
  const key = activeKey.value
  const it = dlTask.value
  if (!key || !it || dlActionBusy.value) return
  dlActionBusy.value = 'retry'
  try {
    const d = await api.downloadsRetry(key)
    dlTask.value = { ...it, state: 'queued', dl_speed: 0 }
    dlLastState = 'queued'
    toast(d?.message || '已重新加入队列', 'ok')
    await refreshDlTask()
    startDlPoll()
  } catch (e) {
    toast(e.message || '重试失败', 'err')
  } finally {
    dlActionBusy.value = ''
  }
}

function cancelDl() {
  if (!activeKey.value || dlActionBusy.value) return
  cancelDeleteFiles.value = false
  cancelOpen.value = true
}

async function doCancelDl() {
  const key = activeKey.value
  if (!key || dlActionBusy.value) return
  dlActionBusy.value = 'remove'
  try {
    const d = await api.downloadsRemove(key, cancelDeleteFiles.value)
    toast(d?.message || '已取消下载', 'ok')
    cancelOpen.value = false
    activeKey.value = ''
    dlTask.value = null
    dlMiss = 0
    dlLastState = ''
    if (detail.value) detail.value.dl_state = ''
    stopDlPoll()
    bumpDlRevision()
  } catch (e) {
    toast(e.message || '取消失败', 'err')
  } finally {
    dlActionBusy.value = ''
  }
}

/** 一键最优下载：搜 PT 站 → 选最优 → 推下载器 */
async function acquire() {
  const num = number.value
  if (!num || acquiring.value) return

  acquiring.value = true
  try {
    const r = await api.acquire(num)
    bumpDlRevision()
    toast(`已推送：${r.picked?.site_name || '下载器'}`, 'ok')
    emit('download', r)
    // 推完立刻用返回的 key 跟踪真实任务；/downloads 回来前先占位显示「推送中」
    activeKey.value = r?.key ? String(r.key) : ''
    dlTask.value = {
      key: activeKey.value,
      number: num,
      state: 'pushing',
      progress: 0,
      last_progress: 0,
      size: Number(r?.picked?.size) || 0,
      downloader: r?.picked?.site_name || '',
      dl_speed: 0,
    }
    dlMiss = 0
    dlLastState = 'pushing'
    if (detail.value) detail.value.dl_state = 'downloading'
    await refreshDlTask()
    startDlPoll()
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    acquiring.value = false
  }
}

/**
 * 订阅 / 取消订阅当前番号。订阅只加入定期检查：规则设为「等我确认」时只提示，设为「直接下载」时按规则自动入队。
 * 订阅成功后立刻拉一次快照，否则订阅页卡片墙是空的。
 */
async function toggleSub() {
  const num = number.value
  if (!num || subBusy.value) return

  subBusy.value = true
  const wasSubscribed = subscribed.value
  try {
    if (wasSubscribed) {
      const sid = detail.value?.sub_id || ''
      if (sid) await api.delSub(sid)
      if (detail.value) {
        detail.value.subscribed = false
        detail.value.sub_id = ''
      }
      void ensureSubBadges(true)
      toast(`已取消订阅 ${num}`, 'ok')
    } else {
      const r = await api.addSub(num)
      const sub = r.sub || r
      if (detail.value) {
        detail.value.subscribed = true
        detail.value.sub_id = sub.id || ''
      }
      void ensureSubBadges(true)
      toast(`已订阅 ${num}，正在拉取种子…`, 'ok')

      if (sub.id) {
        api
          .checkSub(sub.id)
          .then(() => toast(`${num} 已加入订阅`, 'ok'))
          .catch(() => {
            // 拉取失败不影响订阅本身，订阅页点「全部检查」还能补
          })
      }
    }
  } catch (e) {
    // 失败回滚，别让按钮停在与实际不符的状态
    if (detail.value) detail.value.subscribed = wasSubscribed
    toast(e.message || '操作失败', 'err', 4000)
  } finally {
    subBusy.value = false
  }
}

/** 推送中的磁力 index，防重复点击 */
const pushing = ref(-1)

async function pushMagnet(m, i) {
  const link = m.magnet || m.link || ''
  if (!link) {
    toast('这条磁力缺少链接', 'err')
    return
  }
  if (pushing.value >= 0) return
  pushing.value = i
  try {
    await api.magnetDownload({
      magnet: link,
      hash: m.hash || '',
      title: m.name || number.value,
      number: number.value,
      size_mb: m.size_mb || 0,
    })
    bumpDlRevision()
    toast('已推送到下载器', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    pushing.value = -1
  }
}

async function copyMagnet(m) {
  const link = m.magnet || m.link || ''
  if (!link) return
  try {
    await navigator.clipboard.writeText(link)
    toast('磁力已复制', 'ok')
  } catch {
    toast('复制失败，请手动选中链接', 'err')
  }
}

/**
 * 演员头像加载失败 → 记下来，芯片退回纯名字。
 * 推导出来的头像地址对「没有头像的演员」会 403，这是预期内的，
 * 不能显示成裂图。
 */
const badAvatars = ref({})
function onActorImgError(name) {
  badAvatars.value = { ...badAvatars.value, [String(name || '')]: true }
}
function actorAvatar(a) {
  const url = String(a?.avatar_url || '')
  if (!url) return ''
  if (badAvatars.value[String(a?.name || '')]) return ''
  return url
}
</script>

<template>
  <Sheet
    :model-value="modelValue"
    full
    :label="number ? '影片详情 ' + number : '影片详情'"
    @update:model-value="close"
  >
    <template #head>
      <div class="d-head">
        <button
          v-if="codePrefix"
          class="d-num d-num-btn"
          type="button"
          :title="'查看 ' + codePrefix + ' 前缀的全部影片'"
          :aria-label="'查看 ' + codePrefix + ' 前缀的全部影片'"
          @click="openEntity('code', codePrefix)"
        >{{ number }}</button>
        <span v-else class="d-num">{{ number }}</span>
        <span class="d-lib-state" :class="{ 'is-in': libStatus?.in_library }">
          {{ libStateLabel }}
        </span>
      </div>
    </template>

    <!-- 纯 loading（没有种子） -->
    <div v-if="loading && !props.seed" class="loading-row">
      <span class="spinner"></span>
      <span>读取详情…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" :disabled="riskState.blocked" @click="load">重试</button>
    </div>

    <!-- 加载中 + 有种子：先画骨架 -->
    <div v-else-if="loading" class="d-wrap">
      <div class="d-top">
        <div class="d-cover">
          <img v-if="cover" :src="cover" :alt="number" referrerpolicy="no-referrer" />
          <div v-else class="d-noimg">{{ number }}</div>
        </div>
        <div class="d-info">
          <h2 class="d-title clamp-3">{{ title }}</h2>
          <dl v-if="props.seed?.date || props.seed?.actor" class="d-facts">
            <div v-if="props.seed?.date" class="d-fact">
              <dt>发行日</dt>
              <dd>{{ props.seed.date }}</dd>
            </div>
            <div v-if="props.seed?.actor" class="d-fact">
              <dt>演员</dt>
              <dd>{{ props.seed.actor }}</dd>
            </div>
          </dl>
          <div class="loading-row" style="padding: 10px 0 0">
            <span class="spinner"></span>
            <span>读取详情…</span>
          </div>
        </div>
      </div>
    </div>

    <!-- 放映厅 Hero：封面做背景 + 前景海报/信息 -->
    <div v-else-if="detail" class="d-wrap">
      <!-- 降级提示：javdb 查不到这个番号，只用 PT 站信息拼出来 -->
      <p v-if="detail.degraded" class="d-degraded">
        这部片暂时没取到详细资料，先显示种子信息
      </p>

      <!-- Hero 区：背景 = 封面放大模糊暗化；前景 = 大海报 + 信息流 -->
      <div class="d-top">
        <div class="d-hero-bg" aria-hidden="true">
          <img v-if="cover" :src="cover" alt="" referrerpolicy="no-referrer" />
          <span class="d-hero-shade"></span>
        </div>

        <button
          class="d-cover"
          type="button"
          :aria-label="cover ? '查看封面大图' : '无封面'"
          :disabled="!cover"
          @click="openCover"
        >
          <img v-if="cover" :src="cover" :alt="number" referrerpolicy="no-referrer" />
          <span v-else class="d-noimg">{{ number }}</span>
        </button>

        <div class="d-info">
          <!-- 译文直接替换原标题，保持同一行同一格式；悬停可看原文 -->
          <h2
            class="d-title clamp-3"
            :title="zhText ? rawSourceTitle : ''"
          >
            {{ displayTitle }}
            <span v-if="zhBusy" class="spinner spinner-sm d-title-mark" aria-label="自动翻译中"></span>
            <button
              v-else-if="formattedZh"
              class="d-title-retry"
              type="button"
              title="重新翻译标题"
              aria-label="重新翻译标题"
              :disabled="zhBusy || retryCooling"
              @click.stop="onRetryClick()"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M20 11a8 8 0 1 0-2.3 5.7" stroke-linecap="round" />
                <path d="M20 5v6h-6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </h2>

          <!-- 翻译关闭时的手动入口 -->
          <button
            v-if="canTranslate && translateCfg?.enabled === false && !formattedZh && !formattedCachedZh && !zhErr"
            class="btn btn-ghost d-zh-btn"
            type="button"
            :disabled="zhBusy || retryCooling"
            @click="onRetryClick(false)"
          >
            {{ zhBusy ? '翻译中…' : retryCooling ? '请稍后再翻译' : '译成中文' }}
          </button>

          <div v-if="zhErr && !zhBusy && !formattedZh && !formattedCachedZh" class="d-zh-error">
            <p>标题翻译失败：{{ zhErr }}</p>
            <button
              class="btn btn-ghost d-zh-btn"
              type="button"
              :disabled="zhBusy || retryCooling"
              @click="onRetryClick()"
            >
              {{ retryCooling ? '稍后重试翻译' : '重试翻译' }}
            </button>
          </div>

          <!-- 徽标：中字 / 破解 / 日期 / 时长 -->
          <ul v-if="cnsub || detail.crack || detail.date || detail.duration" class="d-badges">
            <li v-if="cnsub" class="badge badge-cnsub">中字</li>
            <li v-if="detail.crack" class="badge badge-crack">{{ detail.crack }}</li>
            <li v-if="detail.date" class="badge badge-site">{{ detail.date }}</li>
            <li v-if="detail.duration" class="badge badge-site">{{ detail.duration }} 分钟</li>
          </ul>

          <!-- 题材标签：小圆点浅色药丸，单行横滑不堆高 -->
          <ul v-if="detailTags.length" class="d-tags" aria-label="影片题材">
            <li v-for="(t, i) in detailTags" :key="t.id || t.name || i">
              <button
                v-if="t.id"
                type="button"
                class="d-tag d-tag-link"
                :title="'按「' + t.name + '」搜索'"
                :aria-label="'按题材搜索：' + t.name"
                @click="emit('openTag', t)"
              >{{ t.name }}</button>
              <span v-else class="d-tag">{{ t.name }}</span>
            </li>
          </ul>

          <!--
            演员芯片：头像 + 中文名。头像加载失败（演员本身没有头像）时
            退回纯名字，不显示裂图。
          -->
          <ul v-if="actors.length" class="d-actors" aria-label="演员">
            <li v-for="(a, i) in actors.slice(0, 6)" :key="a.id || a.name || i">
              <button class="d-actor" type="button" @click="emit('openActor', a)">
                <img
                  v-if="actorAvatar(a)"
                  class="d-actor-av"
                  :src="imgUrl(actorAvatar(a))"
                  :alt="''"
                  referrerpolicy="no-referrer"
                  loading="lazy"
                  decoding="async"
                  @error="onActorImgError(a.name)"
                />
                <span class="d-actor-nm">{{ a.name }}</span>
              </button>
            </li>
          </ul>

          <dl v-if="detail.studio || detail.series || detail.director" class="d-facts">
            <div v-if="detail.studio" class="d-fact">
              <dt>片商</dt>
              <dd>
                <button
                  type="button"
                  class="d-fact-link"
                  :title="'查看片商 ' + detail.studio + ' 的全部影片'"
                  @click="openEntity('maker', detail.studio)"
                >{{ detail.studio }}</button>
              </dd>
            </div>
            <div v-if="detail.series" class="d-fact">
              <dt>系列</dt>
              <dd>
                <button
                  type="button"
                  class="d-fact-link"
                  :title="'查看系列 ' + detail.series + ' 的全部影片'"
                  @click="openEntity('series', detail.series)"
                >{{ detail.series }}</button>
              </dd>
            </div>
            <div v-if="detail.director" class="d-fact">
              <dt>导演</dt>
              <dd>
                <button
                  type="button"
                  class="d-fact-link"
                  :title="'查看导演 ' + detail.director + ' 的全部影片'"
                  @click="openEntity('director', detail.director)"
                >{{ detail.director }}</button>
              </dd>
            </div>
          </dl>

          <!--
            主操作：订阅 + 一键下载，放在信息流末尾（跟随内容，不悬浮遮挡）。
            按钮带图标 + 文字：不依赖悬停提示，触屏也能直接看懂动作与状态。
          -->
          <div class="d-actions" role="group" aria-label="主操作">
            <button
              class="btn d-sub"
              :class="{ 'is-sub': subscribed }"
              :disabled="subBusy"
              :title="subscribed ? '已订阅 · 点击取消订阅' : '订阅后定期检查是否有新资源'"
              :aria-label="subscribed ? '取消订阅' : '订阅'"
              @click="toggleSub"
            >
              <span v-if="subBusy" class="spinner spinner-sm" />
              <svg v-else viewBox="0 0 24 24" :fill="subscribed ? 'currentColor' : 'none'" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M18 8a6 6 0 0 0-12 0c0 7-3 7-3 9h18c0-2-3-2-3-9" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M10 21h4" stroke-linecap="round" />
              </svg>
              <span>{{ subBusy ? '处理中…' : subscribed ? '已订阅' : '订阅' }}</span>
            </button>

            <!-- 已推送：与订阅按钮同高的一行进度条 + 暂停/继续/取消 -->
            <div
              v-if="showDlProgress"
              class="d-prog"
              :class="'is-' + dlNs"
              role="group"
              :aria-label="'下载任务：' + dlStatusText"
              :title="
                [dlStatusText, dlTask?.size ? fmtSize(dlTask.size) : '', dlNs !== 'paused' && dlNs !== 'failed' ? '↓ ' + dlSpeedText : '', dlTask?.downloader || '']
                  .filter(Boolean)
                  .join(' · ')
              "
            >
              <span class="d-prog-state">{{ dlStatusText }}</span>
              <div
                class="d-prog-track"
                role="progressbar"
                aria-valuemin="0"
                aria-valuemax="100"
                :aria-valuenow="dlPct"
                :aria-label="'下载进度 ' + dlPct + '%'"
              >
                <span
                  class="d-prog-fill"
                  :style="{ width: (dlNs === 'failed' ? 100 : dlPct) + '%' }"
                ></span>
              </div>
              <span class="d-prog-pct">{{ dlNs === 'failed' ? '失败' : dlPct + '%' }}</span>
              <span class="d-prog-meta">
                <span v-if="dlTask?.size" class="mono">{{ fmtSize(dlTask.size) }}</span>
                <span v-if="dlNs !== 'paused' && dlNs !== 'failed'" class="mono">
                  ↓ {{ dlSpeedText }}
                </span>
                <span v-if="dlTask?.downloader" class="d-prog-src">{{ dlTask.downloader }}</span>
              </span>
              <span class="d-prog-acts">
                <button
                  v-if="canPauseTask(dlTask)"
                  class="btn btn-sm d-prog-btn"
                  type="button"
                  :disabled="!!dlActionBusy"
                  title="暂停下载"
                  aria-label="暂停下载"
                  @click="pauseDl"
                >
                  <span v-if="dlActionBusy === 'pause'" class="spinner spinner-sm" />
                  <svg v-else viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <rect x="7" y="5" width="3.5" height="14" rx="1" />
                    <rect x="13.5" y="5" width="3.5" height="14" rx="1" />
                  </svg>
                </button>
                <button
                  v-if="canResumeTask(dlTask)"
                  class="btn btn-primary btn-sm d-prog-btn"
                  type="button"
                  :disabled="!!dlActionBusy"
                  title="继续下载"
                  aria-label="继续下载"
                  @click="resumeDl"
                >
                  <span v-if="dlActionBusy === 'resume'" class="spinner spinner-sm" />
                  <svg v-else viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
                    <path d="M8 5.5l10 6.5-10 6.5z" />
                  </svg>
                </button>
                <button
                  v-if="dlNs === 'failed'"
                  class="btn btn-primary btn-sm d-prog-btn"
                  type="button"
                  :disabled="!!dlActionBusy"
                  title="重新推送下载"
                  aria-label="重试下载"
                  @click="retryDl"
                >
                  <span v-if="dlActionBusy === 'retry'" class="spinner spinner-sm" />
                  <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <path d="M20 11a8 8 0 1 0-2.3 5.7" stroke-linecap="round" />
                    <path d="M20 5v6h-6" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </button>
                <button
                  class="btn btn-sm btn-ghost d-prog-btn"
                  type="button"
                  :disabled="!!dlActionBusy"
                  title="取消下载任务"
                  aria-label="取消下载任务"
                  @click="cancelDl"
                >
                  <span v-if="dlActionBusy === 'remove'" class="spinner spinner-sm" />
                  <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
                  </svg>
                </button>
              </span>
            </div>

            <button
              v-else-if="showAcquire"
              class="btn btn-primary d-acquire"
              :class="'tone-' + (dlMeta.tone || 'idle')"
              :disabled="acquiring || !dlMeta.canDownload"
              :title="dlMeta.hint"
              :aria-busy="acquiring || undefined"
              @click="acquire"
            >
              <span v-if="acquiring" class="spinner spinner-sm" />
              <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
              <span>{{ acquireLabel }}</span>
            </button>
          </div>
        </div>
      </div>

      <!-- 下载链接：PT 种子在前，BT 源其次，磁力最后 -->
      <section class="d-section">
        <header class="d-sec-head">
          <h3 class="sec-title d-sec-title">下载链接</h3>
          <span class="d-sec-count">{{ ptTorrents.length + magnets.length + btTorrents.length }}</span>
        </header>

        <!-- 已有链接：PT 搜索中只在列表顶部加行内提示，不替换已有列表 -->
        <div v-if="hasLinks" class="d-magnets">
          <p v-if="ptLoading && !ptTorrents.length" class="d-note d-note--inline">
            <span class="spinner spinner-sm" />正在搜索 PT 站点…
          </p>

          <!-- ① PT 站种子 -->
          <article v-for="(t, i) in ptTorrents" :key="'pt' + i" class="d-mag d-mag--pt">
            <div class="d-mag-main">
              <p class="d-mag-name clamp-2">{{ t.title || number }}</p>
              <ul class="d-mag-meta">
                <li class="d-tag d-tag--pt">{{ t.site_name }}</li>
                <li v-if="t.resolution" class="d-tag">{{ resLabel(t.resolution) }}</li>
                <li v-if="t.has_sub" class="d-tag d-tag--on">中字</li>
                <li v-if="t.is_uncensored" class="d-tag">无码</li>
                <li v-if="t.is_ai" class="d-tag">AI破解</li>
                <li v-if="t.discount_label" class="d-tag d-tag--promo">{{ t.discount_label }}</li>
                <li class="mono t3">{{ fmtBytes(t.size) }}</li>
                <li class="t3">↑{{ t.seeders || 0 }}</li>
              </ul>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary d-mini-icon"
                :disabled="ptBusy >= 0"
                :title="ptBusy === i ? '排队中' : '推送下载'"
                :aria-label="ptBusy === i ? '排队中' : '推送下载'"
                @click="downloadTorrent(t, i)"
              >
                <span v-if="ptBusy === i" class="spinner spinner-sm" />
                <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
              <button
                v-if="t.page_url"
                class="btn btn-sm btn-ghost d-mini-icon"
                :title="'打开站点页面'"
                aria-label="打开站点页面"
                @click="openPage(t.page_url)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M15 3h6v6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M10 14L21 3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>
          </article>

          <!-- ③ 外部 BT 源 -->
          <p v-if="btLoading" class="d-note d-note--inline">
            <span class="spinner spinner-sm" />BT 源搜索中…
          </p>
          <p v-else-if="btError" class="d-note d-note--inline">{{ btError }}</p>
          <header v-else-if="btTorrents.length" class="d-bt-head">
            <span class="d-tag d-tag--bt">BT 源</span>
            <span class="t3">{{ btTorrents.length }} 条</span>
          </header>
          <article
            v-for="(t, i) in btTorrents"
            :key="'bt' + i"
            class="d-mag d-mag--bt"
          >
            <div class="d-mag-main">
              <p class="d-mag-name clamp-2">{{ t.title || number }}</p>
              <ul class="d-mag-meta">
                <li class="d-tag d-tag--bt">{{ t.site_name }}</li>
                <li v-if="t.size" class="mono t3">{{ fmtBytes(t.size) }}</li>
                <li class="t3">↑{{ t.seeders || 0 }}</li>
              </ul>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary d-mini-icon"
                :disabled="btBusy >= 0"
                :title="btBusy === i ? '排队中' : '推送下载'"
                aria-label="下载"
                @click="downloadBt(t, i)"
              >
                <span v-if="btBusy === i" class="spinner spinner-sm" />
                <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
              <button
                v-if="t.page_url"
                class="btn btn-sm btn-ghost d-mini-icon"
                :title="'打开站点页面'"
                aria-label="打开站点页面"
                @click="openPage(t.page_url)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M15 3h6v6" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M10 14L21 3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>
          </article>

          <!-- ② 磁力 -->
          <article v-for="(m, i) in magnets" :key="'mg' + i" class="d-mag">
            <div class="d-mag-main">
              <p class="d-mag-name clamp-2">{{ m.name || m.title || '磁力' }}</p>
              <ul class="d-mag-meta">
                <li v-if="m.cnsub" class="d-tag d-tag--on">中字</li>
                <li v-if="m.hd" class="d-tag">高清</li>
                <li v-if="m.size" class="mono t3">{{ m.size }}</li>
                <li v-if="m.date" class="t3">{{ m.date }}</li>
              </ul>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary d-mini-icon"
                :disabled="pushing >= 0"
                :title="pushing === i ? '推送中' : '推送下载'"
                aria-label="下载"
                @click="pushMagnet(m, i)"
              >
                <span v-if="pushing === i" class="spinner spinner-sm" />
                <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
              <button
                class="btn btn-sm btn-ghost d-mini-icon"
                :title="'复制磁力链接'"
                aria-label="复制磁力链接"
                @click="copyMagnet(m)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <rect x="9" y="9" width="13" height="13" rx="2" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
            </div>
          </article>
        </div>

        <!-- 一个链接都没有：检索中显示进度，都搜完仍为空给「重新搜索」 -->
        <template v-else>
          <p v-if="linksLoading" class="d-note d-note--inline">
            <span class="spinner spinner-sm" />正在搜索下载资源…
          </p>
          <div v-else class="d-links-empty">
            <p class="d-note">暂无下载链接。PT 站和 BT 源都没搜到，可以重新搜索试试。</p>
            <p v-if="btError" class="d-note d-note--inline">{{ btError }}</p>
            <button class="btn btn-sm btn-ghost" type="button" @click="retryLinks">重新搜索</button>
          </div>
        </template>
      </section>


      <!-- 剧照 -->
      <section v-if="previews.length" class="d-section">
        <header class="d-sec-head">
          <h3 class="sec-title d-sec-title">剧照</h3>
          <span class="d-sec-count">{{ previews.length }}</span>
          <button
            v-if="previews.length > 4"
            class="d-sec-more"
            @click="showAllPreviews = !showAllPreviews"
          >
            {{ showAllPreviews ? '收起' : '看全部' }}
          </button>
        </header>
        <div class="d-previews">
          <button
            v-for="(p, i) in shownPreviews"
            :key="i"
            class="d-preview"
            type="button"
            :aria-label="`查看第 ${i + 1} 张剧照`"
            @click="openPreview(i)"
          >
            <img
              :src="imgUrl(p.thumb_url || p.large_url)"
              referrerpolicy="no-referrer"
              loading="lazy"
              decoding="async"
              alt=""
            />
          </button>
        </div>
      </section>

      <!-- 素材（CLI assets list，只读 URL 清单） -->
      <section v-if="detail?.number" class="d-section">
        <header class="d-sec-head">
          <button class="d-assets-toggle" type="button" :aria-expanded="assetsOpen" @click="toggleAssets">
            <h3 class="sec-title d-sec-title">素材 {{ assetsOpen ? '▾' : '▸' }}</h3>
          </button>
        </header>
        <div v-if="assetsOpen" class="d-assets-box">
          <div v-if="assetsLoading" class="d-hint">读取素材…</div>
          <div v-else-if="assetsErr" class="d-hint">{{ assetsErr }}</div>
          <template v-else>
            <a
              v-for="(a, i) in assetsItems"
              :key="'asset-' + i"
              class="d-asset-link"
              :href="a.url"
              target="_blank"
              rel="noopener noreferrer"
            >{{ a.url }}</a>
          </template>
        </div>
      </section>

      <!-- 剧情长图：默认折叠，点击展开 -->
      <section v-if="longSrc || longLoading || longError" class="d-section">
        <header class="d-sec-head">
          <h3 class="sec-title d-sec-title">剧情长图</h3>
          <button v-if="longSrc" class="d-sec-more" @click="onLongClick">
            {{ longExpanded ? '看大图' : '展开' }}
          </button>
        </header>

        <div v-if="longError" class="d-longerr">
          <p>{{ longError }}</p>
          <button class="btn btn-sm btn-ghost" type="button" @click="loadLong(number, true)">重试</button>
        </div>

        <p v-else-if="longLoading && !longSrc" class="d-note">正在获取剧情长图…</p>

        <div
          v-if="longSrc"
          class="d-longwrap"
          :class="{ 'is-collapsed': !longExpanded }"
          @click="onLongClick"
        >
          <img
            :src="longSrc"
            class="d-longimg"
            alt="剧情长图"
            referrerpolicy="no-referrer"
            decoding="async"
          />
          <span class="d-longfade" aria-hidden="true"></span>
          <span class="d-longhint" :aria-hidden="longExpanded ? 'true' : null">点击展开完整剧情图</span>
        </div>
      </section>


      <!-- 影片评论：默认折叠不请求，点开才加载；纯文本渲染 -->
      <section class="d-section">
        <header class="d-sec-head">
          <h3 class="sec-title d-sec-title">影片评论</h3>
          <span v-if="commentsLoaded && !commentsError" class="d-sec-count">{{ comments.length }}</span>
          <button
            class="d-sec-more"
            type="button"
            :aria-expanded="commentsOpen"
            @click="toggleComments"
          >
            {{ commentsOpen ? '收起' : '查看评论' }}
          </button>
        </header>
        <template v-if="commentsOpen">
          <div v-if="commentsLoading" class="d-note d-note--inline">
            <span class="spinner spinner-sm" aria-hidden="true"></span>
            <span>正在读取评论…</span>
          </div>
          <div v-else-if="commentsError" class="d-longerr">
            <p>{{ commentsError }}</p>
            <button class="btn btn-sm btn-ghost" type="button" @click="loadComments(commentsPage)">
              重试
            </button>
          </div>
          <template v-else>
            <p v-if="!comments.length" class="d-note">暂无评论</p>
            <ul v-else class="d-comment-list">
              <li v-for="(c, i) in comments" :key="i" class="d-comment">
                <div class="d-comment-head">
                  <span v-if="commentAuthor(c)" class="d-comment-author">{{ commentAuthor(c) }}</span>
                  <span v-if="commentScore(c)" class="d-comment-score">{{ commentScore(c) }}</span>
                  <span v-if="commentTime(c)" class="d-comment-time">{{ commentTime(c) }}</span>
                </div>
                <p class="d-comment-text">{{ commentText(c) }}</p>
              </li>
            </ul>
            <div v-if="commentsPage > 1 || commentsHasMore" class="d-comment-pager">
              <button
                class="btn btn-sm btn-ghost"
                type="button"
                :disabled="commentsPage <= 1 || commentsLoading"
                @click="commentsPrev"
              >
                上一页
              </button>
              <span class="d-comment-page">第 {{ commentsPage }} 页</span>
              <button
                class="btn btn-sm btn-ghost"
                type="button"
                :disabled="!commentsHasMore || commentsLoading"
                @click="commentsNext"
              >
                下一页
              </button>
            </div>
          </template>
        </template>
      </section>


    </div>
  </Sheet>

  <!-- 图片灯箱：封面 + 全部剧照，支持缩放/平移/切换 -->
  <Lightbox v-model="lbOpen" :images="lbList" :start="lbStart" />

  <ConfirmDialog
    v-model="cancelOpen"
    title="取消下载"
    :message="`确定取消 ${number} 这个下载任务？`"
    :detail="
      cancelDeleteFiles
        ? '会删除下载目录的文件 + 归档目录的整个文件夹（含 NFO、封面、演员头像），不可恢复'
        : '只从下载器移除任务，已下载的文件会保留（下载目录和归档目录都不动）。想彻底删除请勾选下面的选项'
    "
    confirm-text="取消任务"
    cancel-text="继续下载"
    danger
    :loading="dlActionBusy === 'remove'"
    @confirm="doCancelDl"
  >
    <label class="opt-row">
      <input v-model="cancelDeleteFiles" type="checkbox" />
      <span>同时删除文件</span>
    </label>
  </ConfirmDialog>

  <!-- 分类实体抽屉：番号前缀 / 系列 / 片商 / 导演 -->
  <JavdbEntitySheet
    v-model="entityOpen"
    :kind="entityKind"
    :ref-name="entityRef"
    @open="openNestedMovie"
  />

  <!-- 实体结果里点影片：叠一层详情，关闭后回到实体列表 -->
  <DetailSheet
    v-if="nestedOpen"
    v-model="nestedOpen"
    :number="String(nestedMovie?.number || '')"
    :mid="String(nestedMovie?.id || nestedMovie?.movie_id || '')"
    :seed="nestedMovie"
    @open-actor="emit('openActor', $event)"
    @open-tag="emit('openTag', $event)"
  />
</template>

<style scoped>
.d-head {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.d-num {
  font-family: var(--font-code);
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--verd);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
  white-space: nowrap;
}
.d-num-btn {
  position: relative;
  border: 0;
  background: transparent;
  padding: 0;
  margin: 0;
  cursor: pointer;
  text-decoration: underline dotted;
  text-underline-offset: 3px;
}
.d-num-btn:active {
  opacity: 0.7;
}

/* ---------- 放映厅 Hero（2026-12-17 全新设计）---------- */
.d-wrap {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
@media (prefers-reduced-motion: no-preference) {
  .d-wrap {
    animation: d-enter var(--t-fast) var(--ease-out) both;
  }
}
@keyframes d-enter {
  from {
    opacity: 0;
    transform: translateY(8px);
  }
  to {
    opacity: 1;
    transform: translateY(0);
  }
}

/*
 * Hero 区：封面放大铺满做背景（模糊+暗化渐变），前景左海报右信息。
 * 沉浸感来自背景与页面底色的无缝融合——不再有"弹窗里的卡片"感。
 */
.d-top {
  position: relative;
  display: flex;
  gap: 20px;
  align-items: flex-start;
  padding: 20px;
  border: 1px solid var(--bd);
  border-radius: var(--r-xl);
  background: linear-gradient(120deg, var(--bg-2), var(--bg-1));
  overflow: hidden;
  isolation: isolate;
}
/* 背景：封面放大 + 模糊 + 双层暗化渐变 */
.d-hero-bg {
  position: absolute;
  inset: 0;
  z-index: -1;
  overflow: hidden;
}
.d-hero-bg img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  filter: blur(34px) saturate(0.85);
  transform: scale(1.25);
}
.d-hero-shade {
  position: absolute;
  inset: 0;
  background: linear-gradient(
    to top,
    color-mix(in srgb, var(--bg-1) 88%, transparent) 0%,
    color-mix(in srgb, var(--bg-1) 62%, transparent) 55%,
    color-mix(in srgb, var(--bg-1) 38%, transparent) 100%
  );
}
/* 前景大海报：卡片无投影，靠发丝边与底色分层 */
.d-cover {
  width: 146px;
  flex-shrink: 0;
  align-self: flex-start;
  aspect-ratio: 2 / 3;
  padding: 0;
  min-height: 0;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-3);
  cursor: zoom-in;
  transition: transform var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.d-cover:disabled {
  cursor: default;
}
.d-cover img {
  display: block;
  width: 100%;
}
.d-noimg {
  display: flex;
  align-items: center;
  justify-content: center;
  min-height: 120px;
  font-family: var(--font-code);
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  padding: 16px;
}

.d-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.d-title {
  font-size: var(--fs-title2);
  line-height: 1.3;
  font-weight: 600;
  color: var(--tx-1);
  letter-spacing: 0;
}

/* ---------- 标题行内的译文标识：不另起一行 ---------- */
.d-title-mark {
  display: inline-block;
  margin-left: 8px;
  vertical-align: middle;
}
.d-title-retry {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  min-width: 0;
  min-height: 0;
  margin-left: 6px;
  padding: 0;
  border: 0;
  border-radius: 50%;
  background: transparent;
  color: var(--tx-4);
  vertical-align: middle;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    transform var(--t-fast) var(--ease);
}
.d-title-retry svg {
  width: 14px;
  height: 14px;
  display: block;
}
.d-title-retry:hover,
.d-title-retry:focus-visible {
  background: var(--bg-hover);
  color: var(--ac);
}
.d-title-retry:active {
  transform: rotate(60deg);
}
.d-title-retry:disabled {
  opacity: 0.45;
  cursor: default;
}

.d-zh-btn {
  align-self: flex-start;
  font-size: var(--fs-body);
}

.d-zh-error {
  font-size: var(--fs-body);
  color: var(--err-text);
}
.d-zh-error p {
  margin: 0 0 8px;
}

.d-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  list-style: none;
  padding: 0;
  margin: 0;
}

/* ---------- 媒体库入库状态（面板右上角，只展示状态） ---------- */
.d-lib-state {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: none;
  height: 22px;
  padding: 0 9px;
  border-radius: var(--r-full);
  background: color-mix(in srgb, var(--tx-1) 8%, transparent);
  color: var(--tx-3);
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
}
.d-lib-state::before {
  content: '';
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--tx-4);
  flex: none;
}
.d-lib-state.is-in {
  background: var(--ok-dim);
  color: var(--ok);
}
.d-lib-state.is-in::before {
  background: var(--ok);
}

/* 题材标签可点：沿用标签外观，悬停/键盘聚焦反馈，按下轻微回弹 */
.d-tag-link {
  position: relative;
  font: inherit;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease);
}
.d-tag-link::before {
  transition: background var(--t-fast) var(--ease);
}
.d-tag-link:hover,
.d-tag-link:focus-visible {
  background: var(--ac-dim);
  color: var(--verd);
}
.d-tag-link:hover::before,
.d-tag-link:focus-visible::before {
  background: var(--verd);
}
@media (prefers-reduced-motion: no-preference) {
  .d-tag-link {
    transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
      transform var(--t-fast) var(--ease);
  }
  .d-tag-link:active {
    transform: scale(0.95);
  }
  .d-cover:active:not(:disabled),
  .d-preview:active {
    transform: scale(0.985);
  }
  .d-preview {
    transition: transform var(--t-fast) var(--ease);
  }
}

/* ---------- 演员芯片：等高、居中对齐、反馈克制 ---------- */
.d-actors {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  min-width: 0;
  list-style: none;
  padding: 0;
  margin: 0;
}
/* 紧凑演员芯片：视觉 34px，触屏命中区由 .d-actor::after 扩到 44px */
.d-actor {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 34px;
  min-height: 34px;
  padding: 0 10px 0 5px;
  border: 1px solid var(--bd);
  border-radius: var(--r-full);
  background: color-mix(in srgb, var(--tx-1) 4%, transparent);
  font-size: var(--fs-caption1);
  font-weight: 500;
  line-height: 1;
  color: var(--tx-1);
  cursor: pointer;
  max-width: 100%;
  box-sizing: border-box;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
/* 没有头像时左侧不留空 */
.d-actor:not(:has(.d-actor-av)) {
  padding-left: 10px;
}
.d-actor:hover,
.d-actor:focus-visible {
  background: var(--bg-3);
  border-color: var(--bd-2);
}
@media (prefers-reduced-motion: no-preference) {
  .d-actor:active {
    background: var(--bg-3);
    border-color: var(--bd-2);
    transform: scale(0.97);
  }
}
.d-actor-av {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  object-fit: cover;
  flex: none;
  display: block;
  background: var(--bg-3);
}
.d-actor-nm {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  line-height: 1;
}

/* ---------- 事实行 ---------- */
.d-facts {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 0;
  font-size: var(--fs-footnote);
  line-height: 1.9;
  color: var(--tx-3);
}
.d-fact {
  display: flex;
  gap: 10px;
  font-size: var(--fs-caption1);
  line-height: 1.5;
}
.d-fact dt {
  flex: none;
  width: 3em;
  color: var(--tx-4);
}
.d-fact dd {
  margin: 0;
  min-width: 0;
  color: var(--tx-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.d-fact-link {
  position: relative;
  max-width: 100%;
  border: 0;
  background: transparent;
  padding: 0;
  margin: 0;
  color: var(--tx-2);
  font: inherit;
  line-height: inherit;
  text-align: left;
  text-decoration: underline dotted;
  text-underline-offset: 3px;
  cursor: pointer;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  display: inline-block;
  vertical-align: bottom;
}
.d-fact-link:active {
  color: var(--tx-1);
}

/* ---------- 区块 ---------- */
.d-section {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.d-sec-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.d-sec-title {
  flex: 1;
  min-width: 0;
  margin: 0;
  padding: 0 2px;
  color: var(--tx-1);
}
.d-sec-count {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
/* 紧凑「更多」文字按钮：视觉 26px 高，触屏命中区由 .d-sec-more::after 扩到 44px */
.d-sec-more {
  position: relative;
  margin-left: auto;
  min-height: 26px;
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  transition: color var(--t-fast) var(--ease);
}
.d-sec-more:hover {
  color: var(--tx-1);
}

/* ---------- 剧照 ---------- */
.d-previews {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
}
.d-preview {
  position: relative;
  aspect-ratio: 16 / 9;
  padding: 0;
  min-height: 0;
  overflow: hidden;
  cursor: zoom-in;
  border-radius: var(--r-s);
  background: var(--bg-2);
  border: 1px solid var(--bd);
  transition: transform var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.d-preview img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  /* contain：横图竖图都完整显示，不裁切 */
  object-fit: contain;
}

/* ---------- 标签：小圆点浅色药丸，单行横滑不堆高 ---------- */
.d-tags {
  display: flex;
  flex-wrap: nowrap;
  gap: 5px;
  list-style: none;
  padding: 2px 0;
  margin: -2px 0;
  overflow-x: auto;
  overscroll-behavior-x: contain;
  -webkit-overflow-scrolling: touch;
  scrollbar-width: none;
  -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
  mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
}
.d-tags::-webkit-scrollbar {
  display: none;
}
.d-tags > li {
  flex: none;
}
/* 紧凑标签规格：桌面 24px、触屏 28px（信息密度优先，视觉小于全站 chip 32px）；
   触屏命中区由 .d-tag-link::after 扩到 44px（见下方 coarse 规则）。 */
.d-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  flex: none;
  height: 24px;
  min-height: 24px;
  padding: 0 8px;
  font-size: var(--fs-caption2);
  line-height: 1;
  border: 0;
  border-radius: var(--r-s);
  color: var(--tx-2);
  background: color-mix(in srgb, var(--tx-1) 8%, transparent);
  white-space: nowrap;
}
@media (pointer: coarse) {
  .d-tag {
    height: 28px;
    min-height: 28px;
  }
}
.d-tag::before {
  content: '';
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--tx-4);
  flex: none;
}
.d-tag--on {
  color: var(--verd);
  background: var(--ac-dim);
}
.d-tag--on::before {
  background: var(--verd);
}
.d-tag--pt {
  color: var(--verd);
  background: var(--ac-dim);
  font-weight: 600;
}
.d-tag--promo {
  color: var(--lamp);
  background: var(--ac-dim);
  font-weight: 600;
}
.d-tag--bt {
  color: var(--purple);
  background: var(--ac-dim);
}

/* ---------- 长图 ---------- */
.d-longwrap {
  position: relative;
  cursor: zoom-in;
  border-radius: var(--r-s);
  overflow: hidden;
  background: var(--bg-2);
}
.d-longwrap.is-collapsed {
  max-height: 380px;
}
.d-longimg {
  display: block;
  width: 100%;
  height: auto;
}
.d-longfade {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 90px;
  pointer-events: none;
  background: linear-gradient(to bottom, transparent, var(--bg-1) 88%);
  opacity: 1;
  transition: opacity var(--t-fast) var(--ease);
}
.d-longhint {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 8px;
  text-align: center;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  pointer-events: none;
  opacity: 1;
  transition: opacity var(--t-fast) var(--ease);
}
.d-longwrap:not(.is-collapsed) .d-longfade,
.d-longwrap:not(.is-collapsed) .d-longhint {
  opacity: 0;
}
.d-longerr {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
  padding: 12px;
  border-radius: var(--r-s);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  color: var(--tx-2);
}

/* ---------- 影片评论 ---------- */
.d-comment-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  margin: 0;
  padding: 0;
  list-style: none;
}
.d-comment {
  padding: 10px 12px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
}
.d-comment-head {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 4px;
}
.d-comment-author {
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-2);
}
.d-comment-score {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}
.d-comment-time {
  margin-left: auto;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.d-comment-text {
  margin: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  line-height: 1.6;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.d-comment-pager {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 12px;
  padding-top: 4px;
}
.d-comment-page {
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}

/* ---------- 说明行 ---------- */
.d-note {
  padding: 10px 0;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.6;
}
.d-note--inline {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0;
}
.d-links-empty {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 8px;
}
/* ---------- 种子行 ---------- */
.d-magnets {
  display: flex;
  flex-direction: column;
  gap: 7px;
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.d-mag {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 56px;
  padding: 12px 16px;
  border: 0;
  border-bottom: 1px solid var(--bd);
  border-radius: 0;
  background: transparent;
}
.d-mag:last-child {
  border-bottom: 0;
}
.d-mag-main {
  /* min-width: 0 是关键：flex 子项默认 min-width:auto，
     长标签/长标题会把容器撑破，内容溢出到按钮上。 */
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
}
.d-mag-actions {
  flex: none;
  display: flex;
  gap: 6px;
  align-items: center;
  align-self: flex-start;
}
.d-mag-name {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
  line-height: 1.45;
}
.d-mag-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 7px;
  margin: 5px 0 0;
  padding: 0;
  list-style: none;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  min-width: 0;
}
.d-bt-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0 2px;
  font-size: var(--fs-caption1);
}
/* 窄屏：种子标签多时按钮整行落到下方 */
@media (max-width: 480px) {
  .d-mag {
    flex-wrap: wrap;
  }
  .d-mag-actions {
    width: 100%;
    justify-content: flex-end;
  }
}

/* ---------- 降级提示 ---------- */
.d-degraded {
  padding: 9px 11px;
  border-radius: var(--r-s);
  background: var(--warn-dim);
  border-left: 2px solid var(--lamp);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  line-height: 1.55;
}

/* ---------- 主操作条：信息流末尾的通栏按钮组（不悬浮、不遮挡内容） ---------- */
.d-actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 6px;
}
.d-actions .btn-primary {
  background: var(--verd);
  color: #1c1917;
  border-color: var(--verd);
  font-weight: 600;
}
.d-sub {
  flex: 0 0 auto;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: var(--touch-min);
  padding: 0 14px;
  background: transparent;
  color: var(--tx-2);
  border: 1px solid var(--bd-2);
}
.d-sub svg {
  width: 16px;
  height: 16px;
  display: block;
  flex: none;
}
.d-mini-icon {
  min-width: 28px;
  width: 28px;
  height: 28px;
  min-height: 28px;
  padding: 0;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.d-mini-icon svg {
  width: 14px;
  height: 14px;
  display: block;
}
/* 触屏命中区仍达标 */
@media (pointer: coarse) {
  .d-mini-icon {
    min-width: var(--touch-min);
    width: var(--touch-min);
    height: var(--touch-min);
    min-height: var(--touch-min);
  }
}
/*
 * 已订阅：描边 + 金边（视觉上「已完成」），但**仍然可点** ——
 * 点它就是取消订阅。真 disabled 的话用户只能跑去订阅页删。
 */
.d-sub.is-sub {
  color: var(--verd);
  border-color: var(--ac-line);
  background: var(--ac-dim);
}
.d-sub:disabled {
  opacity: 0.55;
}
.d-acquire {
  flex: 1 1 auto;
  min-height: var(--touch-min);
  height: var(--touch-min);
  padding: 0 16px;
  font-size: var(--fs-subhead);
  font-weight: 650;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
}
.d-acquire svg {
  width: 16px;
  height: 16px;
  display: block;
  flex: none;
}

/*
 * 一键下载按台账状态配色（与广场同一套语义）：
 *   tone-ok 绿 已下载 / 已提交 · tone-warn 黄 已暂停
 *   tone-muted 灰 曾下载 · tone-busy 铜绿 下载中
 */
.d-acquire.tone-ok {
  background: var(--ok-dim);
  color: var(--ok);
}
.d-acquire.tone-warn {
  background: var(--warn-dim);
  color: var(--warn);
}
.d-acquire.tone-muted {
  background: transparent;
  color: var(--tx-3);
  border: 1px solid var(--bd-2);
}
.d-acquire.tone-busy {
  background: var(--ac-dim);
  color: var(--verd);
}
.d-acquire:disabled {
  opacity: 0.55;
}

/* ---------- 下载进度条：一键推送后替换主按钮位置 ----------
 * 视觉语言对齐订阅按钮 .d-sub：透明底 + 发丝描边 + --r-m 圆角；
 * 单行 44px（--touch-min），与订阅按钮并排平齐。
 */
.d-prog {
  flex: 1 1 auto;
  min-width: 0;
  display: flex;
  flex-direction: row;
  align-items: center;
  gap: 6px;
  height: var(--touch-min);
  min-height: var(--touch-min);
  padding: 0 8px 0 10px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: transparent;
}
.d-prog-state {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-1);
  white-space: nowrap;
}
.d-prog-state::before {
  content: '';
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--verd);
  flex: none;
}
.d-prog.is-paused .d-prog-state::before {
  background: var(--warn);
}
.d-prog.is-failed .d-prog-state::before {
  background: var(--err);
}
.d-prog-pct {
  flex: none;
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  font-weight: 700;
  font-variant-numeric: tabular-nums;
  line-height: 1;
  color: var(--verd);
  white-space: nowrap;
}
.d-prog.is-paused .d-prog-pct {
  color: var(--warn);
}
.d-prog.is-failed .d-prog-pct {
  color: var(--err);
}
.d-prog-track {
  flex: 1 1 auto;
  display: block;
  min-width: 28px;
  height: var(--bar-h-lg);
  border-radius: var(--r-m);
  background: var(--bd);
  overflow: hidden;
}
.d-prog-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--verd);
  transition: width var(--t-mid) var(--ease-out);
}
.d-prog.is-paused .d-prog-fill {
  background: repeating-linear-gradient(
    45deg,
    color-mix(in srgb, var(--warn) 65%, transparent) 0 6px,
    color-mix(in srgb, var(--warn) 32%, transparent) 6px 12px
  );
}
.d-prog.is-failed .d-prog-fill {
  background: var(--err);
}
.d-prog-meta {
  flex: 0 1 auto;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
  overflow: hidden;
  font-size: var(--fs-caption2);
  color: var(--tx-3);
  white-space: nowrap;
  text-overflow: ellipsis;
}
.d-prog-meta .mono {
  flex: none;
}
.d-prog-src {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  padding: 0 5px;
  border-radius: var(--r-s);
  background: var(--bd);
}
.d-prog-acts {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
}
/* 与订阅按钮同一胶囊语言：透明底 / 发丝描边 / --r-m 圆角；
   主操作（继续、重试）用纸白底墨字主按钮体系，金色只留给选中与强调。
   单行内只留 28px 纯图标按钮，文字进 title / aria-label。 */
.d-prog .d-prog-btn {
  position: relative;
  width: 28px;
  height: 28px;
  min-height: 28px;
  padding: 0;
  gap: 0;
  font-size: var(--fs-caption1);
  border-radius: var(--r-m);
  background: transparent;
  color: var(--tx-2);
  border: 1px solid var(--bd-2);
}
.d-prog .d-prog-btn.btn-primary {
  background: var(--paper);
  color: var(--ink);
  border-color: var(--paper);
}
.d-prog-btn svg {
  width: 14px;
  height: 14px;
  display: block;
  flex: none;
}
/* 窄屏：体积/速度/来源收进容器 title，不再占用一行宽度 */
@media (max-width: 640px) {
  .d-prog-meta {
    display: none;
  }
}
@media (max-width: 480px) {
  .d-prog {
    gap: 5px;
    padding: 0 6px 0 8px;
  }
  .d-prog-state {
    font-size: var(--fs-caption2);
    gap: 4px;
  }
}

/* ---------- 手机：Hero 纵排，背景仍融进页面 ---------- */
@media (max-width: 640px) {
  .d-wrap {
    gap: 14px;
  }
  .d-top {
    flex-direction: column;
    align-items: stretch;
    gap: 14px;
    padding: 16px;
  }
  .d-cover {
    width: 120px;
    align-self: center;
  }
  .d-info {
    width: 100%;
  }
  .d-hero-bg img {
    filter: blur(26px) saturate(0.85);
  }
}


.opt-row {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  cursor: pointer;
}

/* 触屏命中区 44px：视觉尺寸保持紧凑，用伪元素扩展点按范围 */
@media (pointer: coarse) {
  .d-title-retry::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 50%;
    width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
  .d-sec-more::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
  .d-tags {
    padding-block: 8px;
    margin-block: -8px;
  }
  .d-tag-link::after {
    content: '';
    position: absolute;
    left: -2px;
    right: -2px;
    top: 50%;
    height: var(--touch-min);
    transform: translateY(-50%);
  }
  .d-actor::after {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    top: 50%;
    height: var(--touch-min);
    transform: translateY(-50%);
  }
  .d-prog .d-prog-btn::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 50%;
    width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

.d-assets-toggle {
  display: flex; align-items: center; width: 100%;
  padding: 0; border: none; background: transparent;
  cursor: pointer; text-align: left;
}
.d-assets-box { display: flex; flex-direction: column; gap: 6px; margin-top: 6px; }
.d-asset-link {
  font-size: var(--fs-caption1); color: var(--tx-2);
  word-break: break-all; text-decoration: none;
}

</style>
