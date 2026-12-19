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
import { ref, computed, watch } from 'vue'
import { api, imgUrl } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { toast } from '../store'
import { getDetail, putDetail } from '../composables/detailCache'
import { useLibraryBadges, LIB_PROVIDER_LABELS } from '../composables/useLibraryBadges'
import { DL_STATES as DL_META } from '../dlState'
import Sheet from './Sheet.vue'
import Lightbox from './Lightbox.vue'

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

/* ---------------------------------------------------------------
 * 订阅
 * --------------------------------------------------------------- */
const subBusy = ref(false)

const subscribed = computed(() => !!detail.value?.subscribed)

/**
 * 一键下载按钮状态。
 *   1. 全程没有任何可用下载源 → 灰掉
 *   2. 台账状态 completed / downloading → 按状态显示并禁用
 *   3. 其余 → 可点
 * 下载源要等二次请求（PT 实时搜 / BT 源），判断必须带上 loading，
 * 否则刚打开时按钮会先灰一下再亮，像坏了。
 */
const noSource = computed(() => {
  if (ptLoading.value || btLoading.value) return false
  return !magnets.value.length && !ptTorrents.value.length && !btTorrents.value.length
})

const dlState = computed(() => String(detail.value?.dl_state || ''))
const dlMeta = computed(() => {
  if (noSource.value) {
    return {
      label: '无下载链接',
      tone: 'muted',
      hint: '这个番号在 javdb / PT 站 / BT 源都没有可用链接',
      canDownload: false,
    }
  }
  return DL_META[dlState.value] || DL_META['']
})

/** 主按钮上的可见文案：状态一目了然，不依赖悬停提示与颜色 */
const acquireLabel = computed(() => {
  if (acquiring.value) return '推送中…'
  if (noSource.value) return '无下载链接'
  if (!dlState.value) return '一键下载'
  return (
    String(dlMeta.value.label || '')
      .replace(/^[^\p{L}\p{N}]+/u, '')
      .trim() || '一键下载'
  )
})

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

const title = computed(
  () =>
    detail.value?.title_zh ||
    props.seed?.title_zh ||
    detail.value?.title ||
    detail.value?.origin_title ||
    props.seed?.title ||
    '',
)

/**
 * 待翻译的原文 —— 必须是带日文原名、带番号的那一条。
 * javdb 详情缓存里的 title_ja 有时其实是中文（如「晚點在學校…」），
 * 直接拿它会把中文再翻一遍，还会丢掉番号和演员名。优先用列表卡片
 * 带过来的原始标题，其次再在详情字段里挑真正含假名的那条。
 */
const sourceTitle = computed(() => {
  const candidates = [
    props.seed?.title || '',
    detail.value?.title_ja || '',
    detail.value?.origin_title || '',
    detail.value?.title || '',
  ]
  return candidates.find((s) => /[぀-ヿ]/.test(s)) || candidates.find(Boolean) || ''
})

/** 纯英文/数字的标题翻成中文没有意义，干脆不显示按钮 */
const canTranslate = computed(() => /[぀-ヿ一-鿿]/.test(sourceTitle.value))

const zhText = ref('')
const zhBusy = ref(false)
const zhErr = ref('')
const translateCfg = ref(null)

/** 保留原标题的番号前缀、演员名和分隔格式，只把中间的日文描述换成中文。 */
const formattedZh = computed(() => formatTranslatedTitle(sourceTitle.value, zhText.value))

/** 标题行显示：有译文就替换原标题，不另起一行。 */
const displayTitle = computed(() => formattedZh.value || title.value)

/** 换片/重译时让在途请求作废，避免上一部的译文写进这一部。 */
let translateSeq = 0
let autoKey = ''
let cfgPromise = null

function ensureTranslateCfg() {
  if (translateCfg.value) return Promise.resolve(translateCfg.value)
  if (!cfgPromise) {
    cfgPromise = api
      .translateCfg()
      .then((d) => {
        translateCfg.value = d
        return d
      })
      .catch(() => null)
      .finally(() => {
        cfgPromise = null
      })
  }
  return cfgPromise
}

/**
 * 开启标题翻译后，详情一打开就自动翻原标题。
 * 后端按原文缓存，第二次打开几乎零延迟；失败只给轻提示，不挤占标题位置。
 */
async function maybeAutoTranslate() {
  const src = sourceTitle.value
  if (!src || !canTranslate.value || zhText.value || zhBusy.value) return
  const sig = `${props.number || ''}|${props.mid || ''}|${src}`
  if (autoKey === sig) return

  const seq = translateSeq
  const cfg = await ensureTranslateCfg()
  if (seq !== translateSeq || !cfg || !cfg.enabled) return
  if (zhText.value || zhBusy.value || sourceTitle.value !== src) return
  autoKey = sig
  await doTranslate(false)
}

async function doTranslate(noCache = false) {
  const src = sourceTitle.value
  if (!src || zhBusy.value) return

  const seq = ++translateSeq
  zhBusy.value = true
  zhErr.value = ''
  try {
    // 已经有译文 = 用户想重译，绕过缓存重新生成
    const d = await api.translateTitle(src, noCache || !!zhText.value)
    if (seq !== translateSeq) return
    zhText.value = d.zh || ''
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
const baseCover = computed(() => imgUrl(detail.value?.cover || props.seed?.cover || ''))

/* ---------------------------------------------------------------
 * 媒体库入库状态 + 手动关联 / 取消关联
 * --------------------------------------------------------------- */
const {
  statusFor,
  ensureNumbers,
  setStatus,
  loadConfig: loadLibraryConfig,
  config: libraryCfg,
} = useLibraryBadges()
const libStatus = computed(() => statusFor(number.value))
const libProviderLabel = computed(
  () => LIB_PROVIDER_LABELS[libStatus.value?.provider] || libStatus.value?.provider || '媒体库',
)
const cover = computed(() => {
  if (baseCover.value) return baseCover.value
  const st = libStatus.value
  const allowPoster = libraryCfg.value ? libraryCfg.value.use_emby_poster !== false : true
  if (st?.in_library && allowPoster && st.poster_url) return imgUrl(st.poster_url)
  return ''
})

const linkOpen = ref(false)
const linkProvider = ref('emby')
const linkItemId = ref('')
const linkPath = ref('')
const linkBusy = ref(false)

watch(
  () => [props.modelValue, number.value],
  ([open, num]) => {
    if (open && num) {
      ensureNumbers([num])
      loadLibraryConfig()
    }
  },
  { immediate: true },
)

function openLinkForm() {
  linkProvider.value = 'emby'
  linkItemId.value = libStatus.value?.provider === 'emby' ? libStatus.value?.item_id || '' : ''
  linkPath.value = libStatus.value?.path || ''
  linkOpen.value = true
}

function closeLinkForm() {
  linkOpen.value = false
}

async function saveLink() {
  const num = number.value
  if (!num || linkBusy.value) return
  const provider = linkProvider.value
  const itemId = linkItemId.value.trim()
  const path = linkPath.value.trim()
  if (provider === 'emby' && !itemId) {
    toast('请填写 Emby 条目 ID', 'err')
    return
  }
  if (provider !== 'emby' && !path) {
    toast('请填写媒体路径', 'err')
    return
  }
  linkBusy.value = true
  try {
    const d = await api.libraryLink({
      number: num,
      provider,
      item_id: provider === 'emby' ? itemId : '',
      path,
      title: title.value || '',
    })
    if (d?.status) setStatus(num, d.status)
    linkOpen.value = false
    toast('已关联媒体库', 'ok')
  } catch (e) {
    toast(e.message || '关联失败', 'err')
  } finally {
    linkBusy.value = false
  }
}

async function doUnlink() {
  const num = number.value
  if (!num || linkBusy.value) return
  linkBusy.value = true
  try {
    const d = await api.libraryUnlink({ number: num })
    if (d?.status) setStatus(num, d.status)
    linkOpen.value = false
    toast('已取消关联', 'ok')
  } catch (e) {
    toast(e.message || '取消关联失败', 'err')
  } finally {
    linkBusy.value = false
  }
}
const previews = computed(() => detail.value?.preview_images || [])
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

async function load() {
  if (!props.number && !props.mid) return

  const num = props.number || ''
  const mid = num ? '' : props.mid || ''

  // 先读本地缓存，命中就立刻画（详情冷查询要 5~6 秒），后台静默刷新
  const cached = getDetail(num, mid)
  let hadCache = !!cached

  if (hadCache) {
    detail.value = cached
    loading.value = false
    error.value = ''
    maybeAutoTranslate()
  } else {
    loading.value = true
    error.value = ''
    detail.value = null
    // 分段读取第一段：只读后端内存缓存（含过期旧值），不走 javdb 网络。
    // 命中就先把首屏画出来，完整详情随后再补，冷启动也不会比原来更慢。
    try {
      const quick = await api.detailQuick(num, mid, true)
      if (quick?.hit && quick?.data) {
        detail.value = quick.data
        loading.value = false
        putDetail(num, mid, quick.data)
        hadCache = true
        maybeAutoTranslate()
      }
    } catch (e) {
      // 第一段失败就继续等完整请求，不加任何用户可见错误
    }
  }

  try {
    const fresh = await api.detail(num, mid, true)
    detail.value = fresh
    putDetail(num, mid, fresh)
    maybeAutoTranslate()
  } catch (e) {
    // 有缓存时刷新失败不要弹错 —— 用户看到的是缓存内容
    if (!hadCache) error.value = e.message
  } finally {
    loading.value = false
  }

  // 详情已渲染，再异步补 PT 实时搜索 + BT 源 + 长缩略图（都不 await）
  if (props.number) {
    loadPt(props.number)
    loadBt(props.number)
    loadLong(props.number)
  }
}

/** 异步补「按番号实时搜到的 PT 种子」。失败静默。 */
async function loadPt(num) {
  ptSearched.value = []
  ptLoading.value = true
  try {
    const d = await api.detailPt(num)
    ptSearched.value = (d && d.items) || []
  } catch (e) {
    ptSearched.value = []
  } finally {
    ptLoading.value = false
  }
}

/** 异步补外部 BT 源。失败静默。 */
async function loadBt(num) {
  btTorrents.value = []
  btError.value = ''
  btLoading.value = true
  try {
    const d = await api.detailBt(num)
    btTorrents.value = (d && d.items) || []
  } catch (e) {
    btError.value = 'BT 源暂时搜不到，稍后再试'
  } finally {
    btLoading.value = false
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

watch(
  () => [props.modelValue, props.number, props.mid],
  ([v]) => {
    if (v) {
      if (props.number) {
        ensureNumbers([props.number])
        loadLibraryConfig()
      }
      showAllPreviews.value = false
      // 换片要清掉上一部的数据，否则会短暂显示上一部的内容。
      // 有缓存时 load() 会立刻填回来。
      detail.value = null
      btTorrents.value = []
      btError.value = ''
      btLoading.value = false
      ptSearched.value = []
      ptLoading.value = false
      translateSeq++
      autoKey = ''
      zhText.value = ''
      zhErr.value = ''
      zhBusy.value = false
      resetLong()
      lbOverride.value = null
      load()
    }
  },
  { immediate: true },
)

function close() {
  emit('update:modelValue', false)
}

/** 一键最优下载：搜 PT 站 → 选最优 → 推下载器 */
async function acquire() {
  const num = number.value
  if (!num) return

  acquiring.value = true
  try {
    const r = await api.acquire(num)
    toast(`已推送：${r.picked?.site_name || '下载器'}`, 'ok')
    emit('download', r)
    // 推完立刻切成「下载中/已提交」，不然用户会连点
    if (detail.value) detail.value.dl_state = 'downloading'
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    acquiring.value = false
  }
}

/**
 * 订阅 / 取消订阅当前番号。半自动：订阅只是加入定期检查，不会自动下载。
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
      toast(`已取消订阅 ${num}`, 'ok')
    } else {
      const r = await api.addSub(num)
      const sub = r.sub || r
      if (detail.value) {
        detail.value.subscribed = true
        detail.value.sub_id = sub.id || ''
      }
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
      <span class="d-num">{{ number }}</span>
    </template>

    <!-- 纯 loading（没有种子） -->
    <div v-if="loading && !props.seed" class="loading-row">
      <span class="spinner"></span>
      <span>读取详情…</span>
    </div>

    <div v-else-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" @click="load">重试</button>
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
            :title="zhText ? sourceTitle : ''"
          >
            {{ displayTitle }}
            <span v-if="zhBusy" class="d-title-mark" aria-label="自动翻译中"></span>
            <button
              v-else-if="formattedZh"
              class="d-title-retry"
              type="button"
              title="重新翻译标题"
              aria-label="重新翻译标题"
              :disabled="zhBusy"
              @click.stop="doTranslate(true)"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                <path d="M20 11a8 8 0 1 0-2.3 5.7" stroke-linecap="round" />
                <path d="M20 5v6h-6" stroke-linecap="round" stroke-linejoin="round" />
              </svg>
            </button>
          </h2>

          <!-- 翻译关闭时的手动入口 -->
          <button
            v-if="canTranslate && translateCfg?.enabled === false && !formattedZh"
            class="d-zh-btn"
            :disabled="zhBusy"
            @click="doTranslate(false)"
          >
            {{ zhBusy ? '翻译中…' : '译成中文' }}
          </button>

          <!-- 翻译失败只给轻提示，不占标题位置 -->
          <p v-if="zhErr && !zhBusy" class="sr-only">{{ zhErr }}</p>

          <!-- 徽标：中字 / 破解 / 日期 / 时长 -->
          <ul v-if="cnsub || detail.crack || detail.date || detail.duration" class="d-badges">
            <li v-if="cnsub" class="badge badge-cnsub">中字</li>
            <li v-if="detail.crack" class="badge badge-crack">{{ detail.crack }}</li>
            <li v-if="detail.date" class="badge badge-site">{{ detail.date }}</li>
            <li v-if="detail.duration" class="badge badge-site">{{ detail.duration }} 分钟</li>
          </ul>

          <!-- 媒体库入库状态 + 手动关联 / 取消关联 -->
          <div class="d-lib">
            <div class="d-lib-row">
              <span class="d-lib-state" :class="{ 'is-in': libStatus?.in_library }">
                {{ libStatus?.in_library ? `已在 ${libProviderLabel}` : '未入库' }}
              </span>
              <span
                v-if="libStatus?.in_library && libStatus.path"
                class="d-lib-path"
                :title="libStatus.path"
              >{{ libStatus.path }}</span>
              <span class="d-lib-actions">
                <button
                  class="d-lib-btn"
                  type="button"
                  :disabled="linkBusy"
                  @click="linkOpen ? closeLinkForm() : openLinkForm()"
                >{{ linkOpen ? '收起' : '关联媒体库' }}</button>
                <button
                  v-if="libStatus?.in_library"
                  class="d-lib-btn is-quiet"
                  type="button"
                  :disabled="linkBusy"
                  @click="doUnlink"
                >取消关联</button>
              </span>
            </div>

            <form v-if="linkOpen" class="d-lib-form" @submit.prevent="saveLink">
              <select v-model="linkProvider" class="d-lib-inp" aria-label="媒体库来源">
                <option value="emby">Emby</option>
                <option value="folder">网盘媒体库</option>
                <option value="fnos">飞牛影视</option>
              </select>
              <input
                v-if="linkProvider === 'emby'"
                v-model="linkItemId"
                class="d-lib-inp"
                type="text"
                placeholder="Emby 条目 ID"
                autocapitalize="off"
                spellcheck="false"
              />
              <input
                v-else
                v-model="linkPath"
                class="d-lib-inp d-lib-inp-wide"
                type="text"
                placeholder="媒体目录路径，如 /媒体库/小电影归档/SSIS-334"
                autocapitalize="off"
                spellcheck="false"
              />
              <button class="d-lib-btn is-primary" type="submit" :disabled="linkBusy">
                {{ linkBusy ? '保存中…' : '保存' }}
              </button>
              <button class="d-lib-btn is-quiet" type="button" :disabled="linkBusy" @click="closeLinkForm">
                取消
              </button>
            </form>
          </div>

          <!-- 题材标签：JavDB 详情页「類別」，没有就整行不显示 -->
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
          <ul v-if="actors.length" class="d-actors">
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

          <dl v-if="detail.studio || detail.series" class="d-facts">
            <div v-if="detail.studio" class="d-fact">
              <dt>片商</dt>
              <dd>{{ detail.studio }}</dd>
            </div>
            <div v-if="detail.series" class="d-fact">
              <dt>系列</dt>
              <dd>{{ detail.series }}</dd>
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

            <button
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

      <!-- 剧照 -->
      <section v-if="previews.length" class="d-section">
        <header class="d-sec-head">
          <h3 class="d-sec-title">剧照</h3>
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

      <!-- 剧情长图：默认折叠，点击展开 -->
      <section v-if="longSrc || longLoading || longError" class="d-section">
        <header class="d-sec-head">
          <h3 class="d-sec-title">剧情长图</h3>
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

      <!-- 下载链接：PT 种子在前，BT 源其次，磁力最后 -->
      <section class="d-section">
        <header class="d-sec-head">
          <h3 class="d-sec-title">下载链接</h3>
          <span class="d-sec-count">{{ ptTorrents.length + magnets.length + btTorrents.length }}</span>
        </header>

        <!-- 已有链接：PT 搜索中只在列表顶部加行内提示，不替换已有列表 -->
        <div v-if="hasLinks" class="d-magnets">
          <p v-if="ptLoading && !ptTorrents.length" class="d-note d-note--inline">
            <span class="d-bt-spin d-pt-spin" />正在搜索 PT 站点…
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
            <span class="d-bt-spin" />BT 源搜索中…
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
            <span class="d-bt-spin" />正在搜索下载资源…
          </p>
          <div v-else class="d-links-empty">
            <p class="d-note">暂无下载链接。PT 站和 BT 源都没搜到，可以重新搜索试试。</p>
            <p v-if="btError" class="d-note d-note--inline">{{ btError }}</p>
            <button class="btn btn-sm btn-ghost" type="button" @click="retryLinks">重新搜索</button>
          </div>
        </template>
      </section>

    </div>
  </Sheet>

  <!-- 图片灯箱：封面 + 全部剧照，支持缩放/平移/切换 -->
  <Lightbox v-model="lbOpen" :images="lbList" :start="lbStart" />
</template>

<style scoped>
.d-num {
  font-family: var(--font-code);
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--verd);
  font-variant-numeric: tabular-nums;
  letter-spacing: 0.02em;
}

/* ---------- 放映厅 Hero（2026-12-17 全新设计）---------- */
.d-wrap {
  display: flex;
  flex-direction: column;
  gap: 20px;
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
  gap: 22px;
  align-items: flex-end;
  padding: 26px 26px 22px;
  border-radius: var(--r-l);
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
/* 前景大海报：悬浮卡，阴影托起 */
.d-cover {
  width: min(300px, 38vw);
  flex-shrink: 0;
  align-self: flex-start;
  padding: 0;
  min-height: 0;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-2);
  box-shadow: 0 18px 44px rgba(0, 0, 0, 0.45);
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
  gap: 10px;
}

.d-title {
  font-size: var(--fs-title3);
  line-height: 1.45;
  font-weight: 600;
  color: var(--tx-1);
  letter-spacing: 0;
  text-shadow: 0 1px 8px rgba(0, 0, 0, 0.35);
}

/* ---------- 标题行内的译文标识：不另起一行 ---------- */
.d-title-mark {
  display: inline-block;
  width: 12px;
  height: 12px;
  margin-left: 8px;
  border: 2px solid var(--bd-2);
  border-top-color: var(--ac);
  border-radius: 50%;
  vertical-align: middle;
  animation: d-title-spin 0.8s linear infinite;
}
@keyframes d-title-spin {
  to { transform: rotate(360deg); }
}
.d-title-retry {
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
  transition: background var(--t-fast), color var(--t-fast), transform var(--t-fast);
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
  min-height: 30px;
  padding: 0 12px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  background: transparent;
  font-size: var(--fs-caption1);
  color: var(--verd);
}
.d-zh-btn:disabled {
  opacity: 0.5;
}

.d-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
  list-style: none;
  padding: 0;
  margin: 0;
}

/* ---------- 媒体库入库状态 ---------- */
.d-lib {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.d-lib-row {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
}
.d-lib-state {
  display: inline-flex;
  align-items: center;
  height: 20px;
  padding: 0 8px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  color: var(--tx-3);
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
}
.d-lib-state.is-in {
  background: var(--ok-dim);
  color: var(--ok);
}
.d-lib-path {
  min-width: 0;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.d-lib-actions {
  display: inline-flex;
  gap: 6px;
  margin-left: auto;
}
.d-lib-btn {
  min-height: 26px;
  padding: 0 10px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-caption2);
  cursor: pointer;
  white-space: nowrap;
  transition: border-color var(--t-fast), color var(--t-fast), background var(--t-fast);
}
.d-lib-btn:hover:not(:disabled),
.d-lib-btn:focus-visible {
  border-color: var(--ac-line);
  color: var(--verd);
}
.d-lib-btn:disabled {
  opacity: 0.5;
  cursor: default;
}
.d-lib-btn.is-quiet {
  color: var(--tx-3);
}
.d-lib-btn.is-primary {
  border-color: var(--ac-line);
  color: var(--verd);
  background: var(--ac-dim);
}
.d-lib-form {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  padding: 8px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: var(--bg-2);
}
.d-lib-inp {
  min-width: 0;
  min-height: 30px;
  padding: 0 8px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  background: var(--bg-1);
  color: var(--tx-1);
  font-size: var(--fs-caption1);
}
.d-lib-inp-wide {
  flex: 1 1 180px;
}
@media (pointer: coarse) {
  .d-lib-btn {
    min-height: var(--touch-min);
  }
  .d-lib-inp {
    min-height: var(--touch-min);
  }
}

/* 题材标签可点：沿用标签外观，仅补按钮基线与按下反馈 */
.d-tag-link {
  font: inherit;
  cursor: pointer;
  transition: border-color var(--t-fast), color var(--t-fast), background var(--t-fast);
}
.d-tag-link:hover {
  background: var(--ac-dim);
  color: var(--verd);
}
.d-tag-link:hover::before {
  background: var(--verd);
}
@media (prefers-reduced-motion: no-preference) {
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

/* ---------- 演员芯片 ---------- */
.d-actors {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  list-style: none;
  padding: 0;
  margin: 0;
}
.d-actor {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: 32px;
  padding: 2px 11px 2px 3px;
  border: 1px solid var(--bd);
  border-radius: var(--r-full);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  color: var(--tx-1);
  cursor: pointer;
  max-width: 100%;
  transition: background var(--t-fast) var(--ease);
}
.d-actor:active {
  background: var(--bg-3);
}
/* 没有头像时左侧不留空 */
.d-actor:not(:has(.d-actor-av)) {
  padding-left: 11px;
}
.d-actor-av {
  width: 26px;
  height: 26px;
  border-radius: 50%;
  object-fit: cover;
  flex: none;
  background: var(--bg-3);
}
.d-actor-nm {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------- 事实行 ---------- */
.d-facts {
  display: flex;
  flex-direction: column;
  gap: 5px;
  margin: 0;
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
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.d-sec-count {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.d-sec-more {
  margin-left: auto;
  min-height: 26px;
  font-size: var(--fs-caption1);
  color: var(--verd);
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

/* ---------- 标签 ---------- */
.d-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  list-style: none;
  padding: 0;
  margin: 0;
}
.d-tag {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 3px 9px;
  font-size: var(--fs-caption2);
  line-height: 1.5;
  border: 0;
  border-radius: 999px;
  color: var(--tx-2);
  background: var(--bg-3);
  white-space: nowrap;
}
.d-tag::before {
  content: '';
  width: 4px;
  height: 4px;
  border-radius: 50%;
  background: var(--tx-4);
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
.d-pt-spin {
  border-top-color: var(--verd);
}

/* ---------- 种子行 ---------- */
.d-magnets {
  display: flex;
  flex-direction: column;
  gap: 7px;
}
.d-mag {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 12px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
}
.d-mag--pt {
  border-left: 2px solid var(--verd);
}
.d-mag--bt {
  border-left: 2px solid rgba(156, 143, 214, 0.6);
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
  font-size: var(--fs-caption1);
  color: var(--tx-2);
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
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  min-width: 0;
}
.d-bt-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 8px 0 2px;
  font-size: var(--fs-caption1);
}
.d-bt-spin {
  width: 12px;
  height: 12px;
  border: 2px solid var(--bd);
  border-top-color: var(--purple);
  border-radius: 50%;
  animation: d-bt-rot 0.7s linear infinite;
  flex-shrink: 0;
}
@keyframes d-bt-rot {
  to {
    transform: rotate(360deg);
  }
}

/* 窄屏：种子标签多时按钮整行落到下方 */
@media (max-width: 400px) {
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
  gap: 8px;
  margin-top: 6px;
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
  .d-mini-icon { min-width: var(--touch-min); width: var(--touch-min); }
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

/* ---------- 手机：Hero 纵排，背景仍融进页面 ---------- */
@media (max-width: 559px) {
  .d-top {
    flex-direction: column;
    align-items: stretch;
    gap: 14px;
    padding: 18px 14px;
  }
  .d-cover {
    width: min(64vw, 280px);
    align-self: center;
  }
  .d-info {
    width: 100%;
  }
  .d-title {
    font-size: var(--fs-headline);
  }
  .d-hero-bg img {
    filter: blur(26px) saturate(0.85);
  }
}

</style>
