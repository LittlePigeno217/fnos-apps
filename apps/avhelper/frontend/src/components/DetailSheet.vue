<script setup>
/**
 * 影片详情抽屉 — 从底部升起。
 *
 * 数据来源 /api/detail（javdb-cli），含封面、剧照、演员、磁力。
 */
import { ref, computed, watch } from 'vue'
import { api, mediaUrl, imgProxyUrl } from '../api'
import { toast } from '../store'
import { getDetail, putDetail } from '../composables/detailCache'
import { DL_STATES as DL_META } from '../dlState'
import Sheet from './Sheet.vue'
import Lightbox from './Lightbox.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  number: { type: String, default: '' },
  mid: { type: String, default: '' },
  /**
   * 首帧种子：从列表卡片带过来的现成字段（封面/标题）。
   *
   * 照原插件 composables/detailSeed.ts 的思路：详情接口要 1.6~2.3 秒，
   * 期间抽屉只剩一个番号很难看。带上卡片上的封面和标题，
   * 首帧立刻有内容，详情回来原地替换。
   */
  seed: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue', 'download', 'openActor'])

const loading = ref(false)
const error = ref('')
const detail = ref(null)
const showAllPreviews = ref(false)
const acquiring = ref(false)

// ---------------------------------------------------------------
// 订阅状态（2026-12-14）
// ---------------------------------------------------------------
// 后端 /api/detail 返回 subscribed / sub_id / dl_state。
//
// ⚠️ 详情有缓存（detailCache），老缓存里没有这些字段 ——
//    所以不能直接读 detail.value.subscribed，要给明确的默认值。
//    命中缓存时界面先按「未订阅」画，后台刷新回来后自动纠正。
const subBusy = ref(false)

const subscribed = computed(() => !!detail.value?.subscribed)

/**
 * 一键下载按钮状态：已下载过就不该再显示「一键下载」。
 *
 * 三个优先级（从高到低）：
 *   1. 全程没有任何可用下载源 → 灰掉，不能点（用户反馈：没下载链接还能点）
 *   2. 台账状态 completed / downloading → 按状态显示并禁用
 *   3. 其余 → 正常可点
 *
 * ⚠️ 下载源要等二次请求（PT 实时搜 / BT 源），所以判断必须带上
 *    ptLoading / btLoading —— 否则刚打开详情页时三个源都是空的，
 *    按钮会先灰一下再亮，闪一下反而像坏了。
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

// ---------------------------------------------------------------
// 长缩略图（剧情长条图）状态
// ---------------------------------------------------------------
// 照原插件 DetailDrawer.vue 的三态设计，但展示方式按我们自己的：
// 默认限高 400px + 底部渐隐 + 点击展开（原插件是整张铺开）。
//
// ⚠️ longSrc 只在**预载成功后**才赋值
// 原插件注释解释得很清楚：如果直接把 src 设上，图还没到的那 5~20 秒
// 会「既没图也没提示」，一片空白。所以先 new Image() 预载，
// onload 后才写 longSrc —— 这样 `v-if="longSrc"` 就等于「像素已在手」。
const longSrc = ref('')
const longError = ref('')
const longLoading = ref(false)
const longFailedUrl = ref('')
const longExpanded = ref(false)
/** 换片令牌：旧图 onerror 可能在途，令牌不匹配就丢弃 */
let longLoadId = 0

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
 * 待翻译的原文 —— 必须是**日文原名**，不能是 title。
 *
 * javdb 的 title 和 origin_title 是同一个日文串（它没有中文译名），
 * 所以这里取 title_ja（= origin_title）优先，语义更明确。
 */
const sourceTitle = computed(
  () =>
    detail.value?.title_ja ||
    detail.value?.origin_title ||
    detail.value?.title ||
    props.seed?.title ||
    '',
)

/**
 * 是否值得给「译」按钮。
 *
 * 纯英文/数字的标题（PT 站的发布名、合集包名）翻成中文没有意义，
 * 后端也会直接原样返回 —— 那种情况干脆不显示按钮。
 */
const canTranslate = computed(() => /[\u3040-\u30ff\u4e00-\u9fff]/.test(sourceTitle.value))

/** 译文与状态 */
const zhText = ref('')
const zhBusy = ref(false)
const zhErr = ref('')
const zhCached = ref(false)

async function doTranslate() {
  const src = sourceTitle.value
  if (!src || zhBusy.value) return

  zhBusy.value = true
  zhErr.value = ''
  try {
    // 已经有译文 = 用户想重译，绕过缓存重新生成
    const d = await api.translateTitle(src, !!zhText.value)
    zhText.value = d.zh || ''
    zhCached.value = !!d.cached
    if (!zhText.value) zhErr.value = '未取到译文'
  } catch (e) {
    zhErr.value = e.message || '翻译失败'
  } finally {
    zhBusy.value = false
  }
}
const number = computed(() => detail.value?.number || props.number)
const cover = computed(() => mediaUrl(detail.value?.cover || props.seed?.cover || ''))
const previews = computed(() => detail.value?.preview_images || [])
const actors = computed(() => detail.value?.actors || [])
const magnets = computed(() => detail.value?.magnets || [])

/**
 * PT 站种子 —— 和磁力放一起显示，排前面。
 *
 * ⚠️ 2026-12-07 改：不再从 detail.pt_torrents 直接 computed，改用独立 ref。
 *
 * 原来 /api/detail 内部会同步「按番号实时搜 PT 站」，Rousi 读超时卡满 46 秒，
 * 详情页直接 502。现在 /api/detail 只带广场缓存命中的种子（毫秒级），
 * 实时搜索的结果由 loadPt() 二次请求 /api/detail/pt 补进来。
 *
 * 两个来源合并去重（site_id + torrent_id 相同的只留一条），
 * 缓存命中的排在前面，用户不用等也能先看到能下的。
 */
const ptSearched = ref([])
const ptLoading = ref(false)
const ptTorrents = computed(() => {
  const cached = detail.value?.pt_torrents || []
  const extra = ptSearched.value || []
  if (!extra.length) return cached
  if (!cached.length) return extra
  const seen = new Set(
    cached.map((t) => `${t.site_id || ''}::${t.torrent_id || ''}`),
  )
  return [
    ...cached,
    ...extra.filter((t) => !seen.has(`${t.site_id || ''}::${t.torrent_id || ''}`)),
  ]
})

/**
 * 外部 BT 源结果（Prowlarr / Jackett）。
 *
 * 单独一个请求、异步补进来，不参与首屏：
 * 详情页先用缓存秒开（javdb 磁力 + PT 种子），
 * 这个请求回来后再把 BT 候选追加到列表末尾。
 *
 * 外部源单次要 2-6 秒，塞进 /api/detail 会把秒开拖成转圈。
 */
const btTorrents = ref([])
const btLoading = ref(false)
const btError = ref('')

/** 正在换票的 PT 种子下标，防重复点击 */
const ptBusy = ref(-1)

/** 分辨率标签：4k→4K，1080p→1080P，其余原样 */
function resLabel(r) {
  const s = String(r || '').toLowerCase()
  if (s === '4k') return '4K'
  if (s === '1080p') return '1080P'
  if (s === '720p') return '720P'
  return String(r || '')
}

/** 字节 → 可读（后端 torrent.size 是字节） */
function fmtBytes(bytes) {
  const n = Number(bytes) || 0
  if (!n) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1024) return (gb / 1024).toFixed(2) + ' TB'
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  return (n / 1024 ** 2).toFixed(0) + ' MB'
}

/**
 * 下载 PT 种子 —— **直接推送到下载器**，和磁力行为一致。
 *
 * ⚠️ 2026-12-06 改：之前这里调 /torrent-file 换 .torrent 直链、
 *    再用 window.open 让浏览器下载文件，用户还得自己打开种子往 qB 里拖。
 *    而旁边的磁力一按就直接进下载器 —— 同一个详情页两套行为，很割裂。
 *
 *    正确做法：走 /pt-square/download（site_id + torrent_id），
 *    后端拿种子并用 qB API 提交，行为和磁力、广场卡片完全一致。
 *    原插件也是这么做的（submitPtDownload(api, torrent.token)）。
 */
async function downloadTorrent(t, i) {
  if (ptBusy.value >= 0) return
  ptBusy.value = i
  try {
    const res = await api.ptSquareDownload({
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

/**
 * 推送外部 BT 源的种子。
 *
 * 和 PT 种子走同一个接口：后端按 site_id 前缀分发 ——
 * ``bt:xxx`` 走直推（磁力/直链交给 qB 自己拉），
 * 数字 id 走换票取种子字节。
 */
async function downloadBt(t, i) {
  if (btBusy.value >= 0) return
  btBusy.value = i
  try {
    const res = await api.ptSquareDownload({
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

/** 打开站点页面（原插件没有，但用户在站内直接看种子的需求很实在） */
function openPage(url) {
  if (!url) return
  window.open(url, '_blank')
}
/**
 * 标签 —— 后端给的是 [{id, name}, ...]，模板直接画会变成 [object Object]。
 * 这里归一成字符串数组；已经是字符串的原样保留。
 */
const tags = computed(() => {
  const raw = detail.value?.tags || []
  return raw
    .map((t) => (typeof t === 'string' ? t : t?.name || ''))
    .filter(Boolean)
})
const cnsub = computed(() => !!detail.value?.cnsub)

const shownPreviews = computed(() =>
  showAllPreviews.value ? previews.value : previews.value.slice(0, 4),
)

/* ---------- 图片灯箱 ---------- */
/*
 * 照原插件 DetailDrawer 的算法：
 *   灯箱列表 = [封面, ...剧照]（老实现的 `imgs`）
 *   点第 i 张剧照 → openAt(imgs, i + (封面存在 ? 1 : 0))
 *
 * 剧照必须用 large_url（800px 实拍图），thumb_url 只有 200px 宽，
 * 放大后全是马赛克 —— 之前我们就是用了 thumb_url。
 */
const lbOpen = ref(false)
const lbStart = ref(0)

/** 大图列表：封面 + 全部剧照 */
const lbImages = computed(() => {
  const list = []
  const c = cover.value
  if (c) list.push(c)
  for (const p of previews.value) {
    const u = p?.large_url || p?.thumb_url || ''
    if (u) list.push(u)
  }
  return list
})

/**
 * 灯箱实际用的图片列表。
 *
 * 长图需要单独看（它不在「封面+剧照」里），所以用一个覆盖层：
 * 平时为 null，走 lbImages；点长图时临时设成 [长图URL]。
 * 关闭灯箱时清空，恢复默认列表。
 */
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

  // ---------------------------------------------------------------
  // ⚠️ 2026-12-08 先读缓存，命中就立刻画（用户反馈「原插件很丝滑」）
  // ---------------------------------------------------------------
  // 原来这里无条件 `detail.value = null` 然后等接口，
  // 而 /api/detail 冷查询要 5~6 秒 —— 重复打开同一部片每次都在等。
  //
  // 现在照原插件 detailCache.ts 的做法：
  //   命中缓存 → 立刻有内容，**不显示 loading**，后台静默刷新
  //   未命中   → 走原来的 loading 流程
  //
  // 关键：命中后仍要发请求（后台刷新），否则数据永远停在缓存那一刻。
  // 但刷新期间不能把界面清空 —— 用 refreshing 而不是 loading。
  const cached = getDetail(num, mid)
  const hadCache = !!cached

  if (hadCache) {
    detail.value = cached
    loading.value = false
    error.value = ''
  } else {
    loading.value = true
    error.value = ''
    detail.value = null
  }

  try {
    const fresh = await api.detail(num, mid, true)
    detail.value = fresh
    putDetail(num, mid, fresh)
  } catch (e) {
    // 有缓存时刷新失败**不要弹错** —— 用户看到的是缓存内容，
    // 弹个「请求失败」只会困惑。静默保留缓存，下次再刷。
    if (!hadCache) {
      error.value = e.message
    }
  } finally {
    loading.value = false
  }

  // 详情已渲染，再异步补 PT 实时搜索 + BT 源 + 长缩略图
  // （都不 await，不阻塞首屏）
  if (props.number) {
    loadPt(props.number)
    loadBt(props.number)
    loadLong(props.number)
  }
}

/**
 * 异步补「按番号实时搜到的 PT 种子」。
 *
 * 后端 /api/detail/pt 内部并行搜各站，整体 12 秒预算，单站卡死不影响其它站。
 * 失败静默：缓存里已有的种子照常显示，不弹错误干扰用户。
 */
async function loadPt(num) {
  ptSearched.value = []
  ptLoading.value = true
  try {
    const d = await api.detailPt(num)
    ptSearched.value = (d && d.items) || []
  } catch (e) {
    // 静默：PT 是补充，失败就当没有
    ptSearched.value = []
  } finally {
    ptLoading.value = false
  }
}

/**
 * 异步补外部 BT 源。
 *
 * 失败静默：BT 是「有更好、没有也能用」的补充，
 * 弹错误提示只会干扰用户看磁力/PT 种子。
 * 状态通过 btLoading 在列表里显示一行「搜索中…」。
 */
async function loadBt(num) {
  btTorrents.value = []
  btError.value = ''
  btLoading.value = true
  try {
    // 详情页 BT 源补充走 /api/detail/bt（外部 Prowlarr/Jackett 源，按番号检索）
    const d = await api.detailBt(num)
    btTorrents.value = (d && d.items) || []
  } catch (e) {
    // 不再把 404/原始错误码抛给用户，只记一句可读的失败原因
    btError.value = 'BT 源暂时搜不到，稍后再试'
  } finally {
    btLoading.value = false
  }
}

// ---------------------------------------------------------------
// 长缩略图（剧情长条图）
// ---------------------------------------------------------------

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
 * 预载长图：**拿到像素才画**。
 *
 * 照原插件 paintLong 的核心设计 —— 不直接把 URL 塞给 <img>，
 * 而是先 new Image() 预载，onload 后才写 longSrc。
 * 这样模板里 `v-if="longSrc"` 就等于「图上已经有像素」，
 * 不会出现「设了 src 但图还没到」的空白期。
 *
 * @param url  长图地址
 * @param useProxy  是否走我们的图片代理（直连失败后的第二跳）
 */
function paintLong(url, useProxy = false) {
  const raw = String(url || '')
  if (!raw) return

  const token = ++longLoadId
  // 直连 → 代理两跳都失败时，错误块要能显示原链
  longFailedUrl.value = raw
  longSrc.value = ''
  longError.value = ''
  longLoading.value = true

  // ---------------------------------------------------------------
  // ⚠️ 2026-12-08 已知需要代理的图床，直接走代理，不要先试直连
  // ---------------------------------------------------------------
  // 旧实现是「先直连、失败再换代理」，因为运行在宿主容器里，
  // 部分图床直连是通的。但我们实测：images.projectjav.com 和
  // cf.javfree.me 从 NAS 直连一律 Connection reset（0.1 秒就断），
  // 每次都先失败一次纯属浪费 —— 用户会看到一次闪错再出图。
  //
  // 所以对这两个域名直接用代理；其它图床保持「先直连」的原逻辑。
  const needsProxy =
    !useProxy &&
    /(^https?:\/\/)?(images\.projectjav\.com|cf\.javfree\.me)\//i.test(raw)
  const viaProxy = useProxy || needsProxy

  const target = viaProxy ? proxySrcOf(raw) : raw
  if (!target) {
    longLoading.value = false
    longFail('长缩略图加载失败：直连与图片代理都没取到')
    return
  }

  const probe = new Image()
  probe.decoding = 'async'
  // ⚠️ 关键：图床校验 Referer，带 Referer 一律 403
  probe.referrerPolicy = 'no-referrer'

  probe.onload = () => {
    if (token !== longLoadId) return // 已换片/换地址，这次作废
    longLoading.value = false
    longFailedUrl.value = ''
    // ---------------------------------------------------------------
    // ⚠️ 2026-12-08 必须存 target，不能存 raw（这是长图裂图的真因）
    // ---------------------------------------------------------------
    // 原来这里写的是 `longSrc.value = raw`，存的是**原始图床地址**。
    // 而模板是 `<img :src="longSrc">` —— 浏览器拿原始地址直连，
    // 但 images.projectjav.com 从客户端直连是不通的（图床要 Referer，
    // 且部分网络被 reset），所以预载成功了、真正渲染时又裂了。
    //
    // 日志里的铁证：`/api/img?url=...jqj-013.jpg 200 OK`（代理成功），
    // 但页面上图是裂的 —— 因为 <img> 用的是原始 URL，没走代理。
    //
    // 存 target（本次真正预载成功的那个地址）才对：
    // 直连成功 → target === raw，行为不变；
    // 代理成功 → target === /api/img?url=...，渲染时也走代理。
    longSrc.value = target
  }

  probe.onerror = () => {
    if (token !== longLoadId) return
    // 直连失败 → 换代理地址再试一次；代理也失败才判失败（只回落一次）
    // 直连失败 → 换代理地址再试一次；已经走代理了就不再回落（否则死循环）
    if (!viaProxy && proxySrcOf(raw)) {
      paintLong(raw, true)
      return
    }
    longLoading.value = false
    longFail('长缩略图加载失败：直连与图片代理都没取到')
  }

  probe.src = target
}

function longFail(text) {
  longError.value = text
  if (!longFailedUrl.value) longFailedUrl.value = longSrc.value
  longSrc.value = ''
}

/** 图片代理地址（<img> 无法带 Authorization，走匿名 /api/img） */
function proxySrcOf(url) {
  const raw = String(url || '')
  if (!raw) return ''
  return imgProxyUrl(raw)
}

/**
 * 加载长图：先问后端要 URL（有 7 天缓存），再预载。
 *
 * @param num    番号
 * @param force  绕过后端缓存（「重试」按钮用）
 */
async function loadLong(num, force = false) {
  if (!num) return

  // ---------------------------------------------------------------
  // ⚠️ 2026-12-09 修复长图串号（用户反馈「长图对不上」）
  // ---------------------------------------------------------------
  // 原代码在这里没有捕获令牌，导致：
  //   打开 A（请求要 10 秒）→ 10 秒内打开 B → B 的长图先回来显示正确
  //   → A 的请求 10 秒后返回 → paintLong(A) 把 A 的图盖到 B 的页面上。
  //
  // resetLong() 只是把 longLoadId 加一，但 loadLong 自己没记住旧值，
  // 所以 await 回来后无法判断「我是不是已经过期了」。
  //
  // 修法：进来就记下自己的令牌，await 回来后先比对，过期直接丢弃。
  resetLong()
  const myToken = longLoadId
  const wantNum = String(num).trim().toUpperCase()
  longLoading.value = true

  try {
    const d = await api.longImage(num, force)

    // 过期检查：期间换了片（或又发起了一次 loadLong）就作废
    if (myToken !== longLoadId) return
    // 双保险：番号也核对一遍（props.number 可能已经变了）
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
    longFail(e.message || '长缩略图获取失败')
  }
}

/** 点击长图：未展开则展开，已展开则开灯箱看原图 */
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
      showAllPreviews.value = false
      // 换片要清掉上一部的数据，否则会短暂显示上一部的内容。
      // 有缓存时 load() 会立刻填回来，所以这里清空是安全的
      // （不会造成闪白 —— 缓存命中时 loading 是 false）。
      detail.value = null
      // 换片要清掉上一部的 BT 结果，否则会串到新片下面
      btTorrents.value = []
      btError.value = ''
      btLoading.value = false
      // PT 实时搜索结果同理，绝不能串到新片
      ptSearched.value = []
      ptLoading.value = false
      // 译文同理：上一部的译文绝不能留在新片标题下面
      zhText.value = ''
      zhErr.value = ''
      zhCached.value = false
      // 长缩略图同理：上一部的长图绝不能串到新片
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

/** 一键最优下载：搜 PT 站 → 选最优 → 推 qB */
async function acquire() {
  const num = number.value
  if (!num) return

  acquiring.value = true
  try {
    const r = await api.acquire(num)
    toast(`已推送：${r.picked?.site_name || '下载器'}`, 'ok')
    emit('download', r)
    // 推完立刻把按钮切成「下载中/已提交」，不然用户会连点
    if (detail.value) detail.value.dl_state = 'downloading'
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    acquiring.value = false
  }
}

/**
 * 订阅 / 取消订阅当前番号。
 *
 * 半自动：订阅只是加入定期检查，不会自动下载。
 *
 * ⚠️ 2026-12-14 修：订阅成功后必须**立刻拉一次快照**，否则订阅页
 *    卡片墙是空的 —— 卡片墙只渲染 items，没有 items 就显示「暂无影片快照」，
 *    用户会以为订阅没成功（实际库里已经有了）。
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

      // 建基线 + 存快照：不 await，失败也不该让订阅按钮回滚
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

/** 直接推送磁力到下载器 */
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

/** 复制磁力链接 */
async function copyMagnet(m) {
  const link = m.magnet || m.link || ''
  if (!link) return
  try {
    await navigator.clipboard.writeText(link)
    toast('磁力已复制', 'ok')
  } catch {
    toast('复制失败', 'err')
  }
}
</script>

<template>
  <Sheet :model-value="modelValue" @update:model-value="close">
    <template #head>
      <span class="d-num">{{ number }}</span>
    </template>

    <!--
      首帧骨架：加载中但带了 seed 时，先画封面 + 标题。
      原插件 detailSeed.ts 的同一个目的 —— 详情接口 1.6~2.3 秒，
      期间只有一个番号很难看。没有 seed 才退回纯 loading 行。
    -->
    <div v-if="loading && !props.seed" class="loading-row">
      <span class="spinner"></span>
      <span>读取详情…</span>
    </div>

    <div v-else-if="error" class="errbar">{{ error }}</div>

    <!-- 加载中 + 有 seed：先画骨架 -->
    <div v-else-if="loading" class="d-wrap">
      <div class="d-top">
        <div class="d-cover">
          <img v-if="cover" :src="cover" :alt="number" referrerpolicy="no-referrer" />
          <div v-else class="d-noimg">{{ number }}</div>
        </div>
        <div class="d-info">
          <div class="d-title clamp-3">{{ title }}</div>
          <!-- 种子带来的日期/演员先画上，详情回来后原地替换 -->
          <div v-if="props.seed?.date || props.seed?.actor" class="d-meta">
            <div v-if="props.seed?.date" class="d-line">
              <span class="d-k">发行日</span>
              <span class="d-v">{{ props.seed.date }}</span>
            </div>
            <div v-if="props.seed?.actor" class="d-line">
              <span class="d-k">演员</span>
              <span class="d-v">{{ props.seed.actor }}</span>
            </div>
          </div>
          <div class="loading-row" style="padding: 12px 0 0">
            <span class="spinner"></span>
            <span>读取详情…</span>
          </div>
        </div>
      </div>
    </div>

    <div v-else-if="detail" class="d-wrap">
      <!--
        降级提示：javdb 查不到这个番号（常见于合集包名字），
        详情只用 PT 站信息拼出来。不报警、不挡住内容，只说明一句。
      -->
      <div v-if="detail.degraded" class="d-degraded">
        <span class="d-degraded-ic">i</span>
        <span>{{ detail.degraded_reason || 'javdb 无此条目，仅显示 PT 站信息' }}</span>
      </div>

      <!-- 封面 + 基本信息 -->
      <div class="d-top">
        <div class="d-cover" @click="openCover">
          <img v-if="cover" :src="cover" :alt="number" referrerpolicy="no-referrer" />
          <div v-else class="d-noimg">{{ number }}</div>
        </div>

        <div class="d-info">
          <div class="d-title clamp-3">{{ title }}</div>

          <!--
            译文行 —— 小字号灰色，跟在标题下面。
            只有用户点了「译」才出现，不自动翻（详情页要秒开）。
          -->
          <div v-if="zhText || zhErr" class="d-zh">
            <span v-if="zhText" class="d-zh-text">{{ zhText }}</span>
            <span v-if="zhErr" class="d-zh-err">{{ zhErr }}</span>
            <button
              v-if="zhText"
              class="d-zh-retry"
              :disabled="zhBusy"
              title="重新翻译（忽略缓存）"
              @click="doTranslate"
            >
              {{ zhBusy ? '…' : '重译' }}
            </button>
          </div>

          <!-- 译按钮：只在标题含日文/汉字时出现，纯英文发布名没有翻译价值 -->
          <button
            v-else-if="canTranslate"
            class="d-zh-btn"
            :disabled="zhBusy"
            @click="doTranslate"
          >
            <span class="d-zh-ic">译</span>
            <span>{{ zhBusy ? '翻译中…' : '译成中文' }}</span>
          </button>

          <!-- 徽标：中字 / 破解 / 日期 / 时长 -->
          <div class="d-badges">
            <span v-if="cnsub" class="badge badge-cnsub">中字</span>
            <span v-if="detail.crack" class="badge badge-crack">{{ detail.crack }}</span>
            <span v-if="detail.date" class="badge badge-site">{{ detail.date }}</span>
            <span v-if="detail.duration" class="badge badge-site">
              {{ detail.duration }} 分钟
            </span>
          </div>

          <!--
            演员行 —— 照原插件 DetailDrawer 的 .actorchips：
            头像 + 中文名（主位）+ 原名（辅位，与中文名不同才显示）。
            原插件点演员会切到「我的演员」并打开该演员，我们这里同样 emit 出去。
          -->
          <div v-if="actors.length" class="d-actors">
            <button
              v-for="(a, i) in actors.slice(0, 4)"
              :key="a.id || a.name || i"
              class="d-actor"
              @click="emit('openActor', a)"
            >
              <img
                v-if="a.avatar_url"
                class="d-actor-av"
                :src="mediaUrl(a.avatar_url)"
                :alt="a.name"
                referrerpolicy="no-referrer"
                loading="lazy"
              />
              <!-- 没有头像：不画占位圆，直接显示名字（画首字会和名字重复，看着像「き きくま聖」） -->
              <span class="d-actor-nm">{{ a.name }}</span>
            </button>
          </div>

          <div v-if="detail.studio" class="d-line">
            <span class="d-k">片商</span>
            <span class="d-v">{{ detail.studio }}</span>
          </div>
          <div v-if="detail.series" class="d-line">
            <span class="d-k">系列</span>
            <span class="d-v">{{ detail.series }}</span>
          </div>
        </div>
      </div>

      <!-- 操作按钮：订阅 + 一键下载 并排 -->
      <div class="d-actions">
        <!--
          已订阅 = 灰色，点它就是取消订阅。
          用户 2026-12-14 明确确认这个交互没问题（之前那次两次删除是本人主动取消的）。
          灰只是「状态提示」，不是「不可点」——取消订阅最方便的地方就是这儿。
        -->
        <button
          class="btn d-sub"
          :class="{ 'is-sub': subscribed }"
          :disabled="subBusy"
          :title="subscribed ? '点击取消订阅' : '订阅后定期检查是否有新资源'"
          @click="toggleSub"
        >
          {{ subBusy ? '处理中…' : subscribed ? '✓ 已订阅' : '+ 订阅' }}
        </button>

        <button
          class="btn btn-primary d-acquire"
          :class="'tone-' + (dlMeta.tone || 'idle')"
          :disabled="acquiring || !dlMeta.canDownload"
          :title="dlMeta.hint"
          @click="acquire"
        >
          {{ acquiring ? '搜索中…' : dlState ? dlMeta.label : '⚡ 一键下载' }}
        </button>
      </div>

      <!-- 剧照 -->
      <div v-if="previews.length" class="d-section">
        <div class="d-sec-head">
          <span class="d-sec-title">剧照</span>
          <button
            v-if="previews.length > 4"
            class="d-sec-more"
            @click="showAllPreviews = !showAllPreviews"
          >
            {{ showAllPreviews ? '收起' : `全部 ${previews.length}` }}
          </button>
        </div>
        <!--
          剧照：缩略图用 thumb_url（省流量），但**点开放大必须用 large_url**。
          原插件点预览图的算法：openLb([封面, ...剧照], i + (有封面 ? 1 : 0))。
        -->
        <div class="d-previews">
          <div
            v-for="(p, i) in shownPreviews"
            :key="i"
            class="d-preview"
            @click="openPreview(i)"
          >
            <img
              :src="mediaUrl(p.thumb_url || p.large_url)"
              referrerpolicy="no-referrer"
              loading="lazy"
              alt=""
            />
          </div>
        </div>
      </div>

      <!-- 标签 -->
      <div v-if="tags.length" class="d-section">
        <div class="d-sec-head"><span class="d-sec-title">标签</span></div>
        <div class="d-tags">
          <span v-for="t in tags" :key="t" class="d-tag">{{ t }}</span>
        </div>
      </div>

      <!--
        长缩略图（剧情长条图）

        来源：projectjav / javfree 两个站解析出的剧情拼接长图
        （常见 1224×5817）。后端只给 URL，图片由浏览器直连。

        ⚠️ 三个关键点（照原插件踩过的坑）：
        1. referrerpolicy="no-referrer" —— 图床校验 Referer，带了一律 403
        2. 只在预载成功后才画（longSrc 非空 = 像素已在手），
           否则会出现「设了 src 但图没到」的空白期
        3. 直连失败 → 自动换图片代理重试一次 → 再失败才显示错误

        展示方式（与原文插件不同，按用户偏好改的）：
        默认限高 400px + 底部渐隐，点击展开看完整，再点开灯箱看原图。
        原插件是整张铺开（5800px 高，手机上要滑很久）。
      -->
      <div v-if="longSrc || longLoading || longError" class="d-section">
        <div class="d-sec-head">
          <span class="d-sec-title">剧情长图</span>
          <button v-if="longSrc" class="d-sec-more" @click="onLongClick">
            {{ longExpanded ? '看大图' : '展开' }}
          </button>
        </div>

        <!-- 失败态：给原链 + 重试 -->
        <div v-if="longError" class="d-longerr">
          <div>{{ longError }}</div>
          <div v-if="longFailedUrl" class="d-longerr-url">{{ longFailedUrl }}</div>
          <button class="d-longretry" @click="loadLong(number, true)">重试</button>
        </div>

        <!-- 加载中 -->
        <div v-else-if="longLoading && !longSrc" class="d-bt-loading">正在获取剧情长图…</div>

        <!-- 图片：未展开限高 400 + 渐隐 -->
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
          <div v-if="!longExpanded" class="d-longfade"></div>
          <div v-if="!longExpanded" class="d-longhint">点击展开完整剧情图</div>
        </div>
      </div>

      <!--
        下载链接 —— PT 种子在前，磁力在后（用户明确要求：融合一处显示，PT 优先）

        为什么 PT 在前：PT 站的种子有稳定做种，javdb 上的磁力很多年久失修；
        而且用户本来就有馒头/Rousi 账号，走 PT 不会断种。
      -->
      <div class="d-section">
        <div class="d-sec-head">
          <span class="d-sec-title">下载链接</span>
          <span class="d-sec-count">{{ ptTorrents.length + magnets.length + btTorrents.length }}</span>
        </div>

        <div
          v-if="!ptTorrents.length && !magnets.length && !btTorrents.length && !btLoading && !ptLoading"
          class="d-empty"
        >暂无下载链接</div>

        <!-- PT 实时搜索中：缓存没命中时后端在并行搜各站，最多 12 秒 -->
        <div v-else-if="ptLoading && !ptTorrents.length" class="d-bt-loading">正在搜索 PT 站点…</div>

        <div v-else class="d-magnets">
          <!-- ① PT 站种子 -->
          <div v-for="(t, i) in ptTorrents" :key="'pt' + i" class="d-mag d-mag--pt">
            <div class="d-mag-main">
              <div class="d-mag-name clamp-2">{{ t.title || number }}</div>
              <div class="d-mag-meta">
                <span class="d-tag d-tag--pt">{{ t.site_name }}</span>
                <span v-if="t.resolution" class="d-tag">{{ resLabel(t.resolution) }}</span>
                <span v-if="t.has_sub" class="d-tag d-tag--on">中字</span>
                <span v-if="t.is_uncensored" class="d-tag">无码</span>
                <span v-if="t.is_ai" class="d-tag">AI破解</span>
                <span v-if="t.discount_label" class="d-tag d-tag--promo">{{ t.discount_label }}</span>
                <span class="mono">{{ fmtBytes(t.size) }}</span>
                <span class="t3">↑{{ t.seeders || 0 }}</span>
              </div>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary"
                :disabled="ptBusy >= 0"
                @click="downloadTorrent(t, i)"
              >
                {{ ptBusy === i ? '排队中…' : '下载' }}
              </button>
              <button
                v-if="t.page_url"
                class="btn btn-sm btn-ghost"
                @click="openPage(t.page_url)"
              >
                站点
              </button>
            </div>
          </div>

          <!-- ③ 外部 BT 源（异步补，来源 Prowlarr / Jackett） -->
          <div v-if="btLoading" class="d-bt-loading">
            <span class="d-bt-spin" />
            <span>BT 源搜索中…</span>
          </div>
          <div v-else-if="btTorrents.length" class="d-bt-head">
            <span class="d-tag d-tag--bt">BT 源</span>
            <span class="t3">{{ btTorrents.length }} 条</span>
          </div>
          <div
            v-for="(t, i) in btTorrents"
            :key="'bt' + i"
            class="d-mag d-mag--bt"
          >
            <div class="d-mag-main">
              <div class="d-mag-name clamp-2">{{ t.title || number }}</div>
              <div class="d-mag-meta">
                <span class="d-tag d-tag--bt">{{ t.site_name }}</span>
                <span v-if="t.size" class="mono">{{ fmtBytes(t.size) }}</span>
                <span class="t3">↑{{ t.seeders || 0 }}</span>
              </div>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary"
                :disabled="btBusy >= 0"
                @click="downloadBt(t, i)"
              >
                {{ btBusy === i ? '排队中…' : '下载' }}
              </button>
              <button
                v-if="t.page_url"
                class="btn btn-sm btn-ghost"
                @click="openPage(t.page_url)"
              >
                站点
              </button>
            </div>
          </div>

          <!-- ② 磁力 -->
          <div v-for="(m, i) in magnets" :key="'mg' + i" class="d-mag">
            <div class="d-mag-main">
              <div class="d-mag-name clamp-2">{{ m.name || m.title || '磁力' }}</div>
              <div class="d-mag-meta">
                <span v-if="m.cnsub" class="d-tag d-tag--on">中字</span>
                <span v-if="m.hd" class="d-tag">高清</span>
                <span v-if="m.size" class="mono">{{ m.size }}</span>
                <span v-if="m.date" class="t3">{{ m.date }}</span>
              </div>
            </div>
            <div class="d-mag-actions">
              <button
                class="btn btn-sm btn-primary"
                :disabled="pushing >= 0"
                @click="pushMagnet(m, i)"
              >
                {{ pushing === i ? '推送中…' : '下载' }}
              </button>
              <button class="btn btn-sm btn-ghost" @click="copyMagnet(m)">复制</button>
            </div>
          </div>
        </div>
      </div>

    </div>
  </Sheet>

  <!-- 图片灯箱：封面 + 全部剧照，支持缩放/平移/切换 -->
  <Lightbox v-model="lbOpen" :images="lbList" :start="lbStart" />
</template>

<style scoped>
.d-num {
  font-size: var(--fs-footnote);
  font-weight: 700;
  color: var(--ac);
  font-variant-numeric: tabular-nums;
}

.d-wrap {
  display: flex;
  flex-direction: column;
  gap: 18px;
}

/* 顶部
 * ⚠️ 2026-12-12 最终版：徽标（日期/时长）和演员行都回到右侧 .d-info 里，
 *   封面与右侧信息区并排。封面用 align-self: flex-start 让高度随图片，
 *   不被右侧文字拉伸（否则横图下方会空出大片黑边）。
 *
 * ⚠️ 2026-12-13 手机端改为上下单列（见文件末尾 @media (max-width: 559px)）：
 *   手机屏窄，左封面 46vw + 右信息 167px 两栏都很局促。
 *   改成封面独占整宽（大图）、资料全部排在封面下方，桌面端（≥560px）不变。
 */
.d-top {
  display: flex;
  gap: 12px;
  align-items: flex-start;
}

/*
 * 详情封面 —— 对齐 MP 插件 `.avh-hero__big`（原实现）：
 *   width: min(420px, 46vw); flex: none;
 *   img { width: 100%; border-radius; }   ← 只设宽度，不设比例、不设 object-fit
 *
 * 为什么不锁定比例、不用 cover：
 *   封面源是 DVD 封套展开图（左封底 | 4px 折痕 | 右封面，800×538 那种）。
 *   原插件的做法是「整张图原样横着显示」—— 封面和封底都看得到，
 *   用户想看清封面就点开灯箱放大。
 *   一旦套上固定比例 + cover，横图会被裁掉大半，看起来像「不是这个番号的图」。
 *
 * 2026-12-12：原来是 108px + 3/4 + cover + center top，横图被裁成小竖块，
 * 只能看到封面顶部一角。改成对齐原插件的自然比例显示。
 */
/* 详情封面
 * ⚠️ 2026-12-12 手机端实测修正（390x844 视口）：
 *   改前 .d-cover 179x218、img 只有 177x119 → 下方 99px 黑边
 *   原因：flex 子项默认 align-items: stretch，盒子高度被右侧 .d-info(218px) 撑开，
 *         而横图按宽度缩放只有 119px 高，剩下的全是空。
 *   修法：给容器 align-self: flex-start，让高度由图片本身决定（179x120），
 *         不再被右侧文字拉伸。图仍按自然比例横显，不裁切。
 */
.d-cover {
  /* 手机端 390 宽：46vw ≈ 179px；剩 167px 给标题 + 译按钮，够用。
   * 桌面端封顶 420px，避免横图铺满整行。 */
  width: min(420px, 46vw);
  flex-shrink: 0;
  /* 关键：不要被 flex 容器拉伸到和右侧文字同高 */
  align-self: flex-start;
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-2);
  border: 1px solid var(--bd);
}
.d-cover {
  cursor: zoom-in;
}
.d-cover img {
  display: block;
  width: 100%;
  /* 不设 height / object-fit：图按自身比例渲染，横图完整横显、竖图完整竖显 */
  border-radius: inherit;
}
.d-noimg {
  width: 100%;
  height: 100%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

.d-info {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.d-title {
  font-size: var(--fs-subhead);
  line-height: 1.45;
  font-weight: 600;
  color: var(--tx-1);
}

/* ---------- 译文行（小字号） ---------- */
.d-zh {
  display: flex;
  align-items: flex-start;
  flex-wrap: wrap;
  gap: 6px;
  margin-top: -2px;
}
.d-zh-text {
  flex: 1 1 100%;
  font-size: var(--fs-footnote);
  line-height: 1.5;
  color: var(--tx-2);
}
.d-zh-err {
  flex: 1;
  font-size: var(--fs-caption2);
  line-height: 1.45;
  color: var(--danger, #ff453a);
  word-break: break-word;
}
.d-zh-retry {
  flex: none;
  padding: 2px 8px;
  border: 1px solid var(--bd);
  border-radius: 999px;
  background: transparent;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  -webkit-tap-highlight-color: transparent;
}
.d-zh-retry:active {
  opacity: 0.5;
}
.d-zh-retry:disabled {
  opacity: 0.4;
}

/* 「译成中文」按钮 —— 轻量、不抢标题和主按钮的视觉重量 */
.d-zh-btn {
  align-self: flex-start;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  margin-top: -2px;
  padding: 3px 10px 3px 4px;
  border: 1px solid var(--bd);
  border-radius: 999px;
  background: transparent;
  font-size: var(--fs-caption1);
  color: var(--ac);
  -webkit-tap-highlight-color: transparent;
}
.d-zh-btn:active {
  opacity: 0.5;
}
.d-zh-btn:disabled {
  opacity: 0.45;
}
.d-zh-ic {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 17px;
  height: 17px;
  border-radius: 50%;
  background: var(--ac);
  color: #fff;
  font-size: 11px;
  font-weight: 600;
  line-height: 1;
}

.d-badges {
  display: flex;
  flex-wrap: wrap;
  gap: 5px;
}

/* 演员行：头像 + 名字（照原插件 .actorchips 的观感） */
.d-actors {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  margin-top: 2px;
}
.d-actor {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 3px 10px;
  /* 有头像时左侧收紧（头像自带视觉重量） */
  padding-left: 10px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  color: var(--tx-1);
  cursor: pointer;
  /* 触控目标够大（iOS HIG 44pt 是理想值，这里 chip 视觉小但点击区已含 padding） */
  min-height: 30px;
}
.d-actor:active {
  background: var(--bg-3);
}
.d-actor:has(.d-actor-av) {
  padding-left: 3px;
}
.d-actor-av {
  width: 24px;
  height: 24px;
  border-radius: 50%;
  object-fit: cover;
  flex: none;
  background: var(--bg-3);
}
/* 没有头像时的首字占位 */
.d-actor-av--ph {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--tx-3);
}
.d-actor-nm {
  white-space: nowrap;
}

.d-line {
  display: flex;
  gap: 8px;
  font-size: var(--fs-footnote);
}
/* 骨架阶段的元信息块（seed 带来的日期/演员） */
.d-meta {
  display: flex;
  flex-direction: column;
  gap: 6px;
  margin-top: 10px;
}

/* ---------------------------------------------------------------
   剧情长图

   默认限高 400px + 底部渐隐，点击展开。
   为什么限高：长图常见 1224×5817，按手机宽度等比缩放后高度约 5800px
   —— 整张铺开用户要滑很久才能滑过，手机上体验很差。
   （原插件就是整张铺开，我们按用户偏好改成了折叠式。）
   --------------------------------------------------------------- */
.d-longwrap {
  position: relative;
  cursor: zoom-in;
  border-radius: 8px;
  overflow: hidden;
  background: var(--bg-2);
}
.d-longwrap.is-collapsed {
  max-height: 400px;
}
.d-longimg {
  display: block;
  width: 100%;
  height: auto;
}
/* 底部渐隐：暗示「下面还有内容」 */
.d-longfade {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 90px;
  pointer-events: none;
  background: linear-gradient(to bottom, transparent, var(--bg-1) 85%);
}
.d-longhint {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 8px;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  pointer-events: none;
}
/* 失败态 */
.d-longerr {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 12px;
  border-radius: 8px;
  background: var(--bg-2);
  font-size: var(--fs-footnote);
  color: var(--tx-2);
}
.d-longerr-url {
  font-size: 11px;
  color: var(--tx-4);
  word-break: break-all;
  line-height: 1.5;
}
.d-longretry {
  align-self: flex-start;
  padding: 5px 14px;
  border-radius: 6px;
  border: 1px solid var(--line-1);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  cursor: pointer;
}
.d-longretry:active {
  opacity: 0.6;
}
.d-k {
  color: var(--tx-4);
  flex-shrink: 0;
  width: 28px;
}
.d-v {
  color: var(--tx-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 操作 */
.d-actions {
  display: flex;
  gap: 8px;
}
.d-acquire {
  flex: 1;
  height: 42px;
  font-size: var(--fs-callout);
  font-weight: 600;
}

/* 订阅按钮：比一键下载窄一点，它是次要操作 */
.d-sub {
  flex: 0 0 auto;
  min-width: 96px;
  height: 42px;
  padding: 0 14px;
  font-size: var(--fs-callout);
  font-weight: 600;
  background: var(--bg-3);
  color: var(--tx-1);
}

/*
 * 已订阅：灰掉（但**仍然可点** —— 点它就是取消订阅）。
 *
 * ⚠️ 用户要求「已订阅就显示已订阅并灰色显示」，但不能真 disabled：
 *    那样用户就没法取消订阅了，只能跑去订阅页删，体验割裂。
 *    所以用描边 + 灰字做「灰色」，保留 cursor:pointer。
 */
.d-sub.is-sub {
  background: transparent;
  box-shadow: inset 0 0 0 1px var(--bd);
  color: var(--tx-3);
  font-weight: 500;
}
.d-sub.is-sub:active {
  background: var(--bg-2);
}
.d-sub:disabled {
  opacity: 0.55;
}

/*
 * 一键下载按台账状态配色（与广场 .pt-dl-btn 同一套语义）：
 *   tone-ok    绿  已下载 / 已提交
 *   tone-warn  黄  已暂停
 *   tone-muted 灰  曾下载
 *   tone-busy  蓝  下载中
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
  box-shadow: inset 0 0 0 1px var(--bd);
}
.d-acquire.tone-busy {
  background: var(--ac-dim);
  color: var(--ac);
}
.d-acquire:disabled {
  opacity: 0.55;
}

/* 区块 */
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
  font-weight: 650;
  color: var(--tx-1);
}
.d-sec-count {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  background: var(--bg-3);
  padding: 1px 6px;
  border-radius: var(--r-s);
}
.d-sec-more {
  margin-left: auto;
  font-size: var(--fs-caption1);
  color: var(--ac);
}

/* 剧照
 * ⚠️ 2026-12-12 手机端实测修正（390x844 视口）：
 *   改前 cols="358px" → 单列占满整行；剧照 natural 147x200 是竖图，
 *   塞进 358x201 的横框 → 左右各留 ~123px 空白，非常难看。
 *   原因：minmax(250px, 1fr) 在 358px 容器里只能放下 1 列（250*2+10=510 > 358）。
 *   修法：最小列宽降到 100px → 手机上 3 列（(358-20)/3 ≈ 112px），
 *         竖图 147x200 在 112x63 的 16:9 框里 contain 后不再有巨大横留白。
 *
 * 格子仍固定 16:9 + contain（原插件的纪律：固定比例 + cover 会把竖图裁掉一半）。
 * 留白由统一柔和暗底承担，不垫同图模糊层（原插件 1.1.7 踩过并回退）。
 */
.d-previews {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fill, minmax(100px, 1fr));
  margin-top: 6px;
}
.d-preview {
  position: relative;
  aspect-ratio: 16 / 9;
  overflow: hidden;
  cursor: zoom-in;
  border-radius: 8px;
  /* 统一柔和暗底：留白处不发黑，深浅主题都稳 */
  background: var(--bg-2);
  border: 1px solid var(--bd);
}
.d-preview img {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  /* contain：横图竖图都完整显示，不裁切 */
  object-fit: contain;
}

/* 标签 —— 规格照原插件 .avh-tag（10.5px / 圆角 4 / 1px 描边）
   ⚠️ 原来这里 .d-tag 定义了两次，后一份把影视题材标签也压成 10px 小字，
      两套视觉混在一起很乱。统一成一套，靠修饰类区分语义。 */
.d-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.d-tag {
  display: inline-block;
  padding: 1px 6px;
  font-size: 10.5px;
  line-height: 1.5;
  border-radius: 4px;
  border: 1px solid var(--bd);
  color: var(--tx-3);
  background: transparent;
  white-space: nowrap;
}

/* 中字 / 有该属性：绿色 */
.d-tag--on {
  border-color: rgba(48, 209, 88, 0.45);
  background: rgba(48, 209, 88, 0.18);
  color: var(--tx-1);
}

/* 站点名：蓝色，一眼区分 PT 与磁力 */
.d-tag--pt {
  border-color: rgba(10, 132, 255, 0.5);
  background: rgba(10, 132, 255, 0.18);
  color: var(--tx-1);
  font-weight: 600;
}

/* 促销（FREE / 50%）：橙色 */
.d-tag--promo {
  border-color: rgba(255, 149, 0, 0.5);
  background: rgba(255, 149, 0, 0.18);
  color: var(--tx-1);
  font-weight: 600;
}

/* PT 种子行：左侧色带 */
.d-mag--pt {
  border-left: 3px solid var(--ac);
}

/* BT 源区块：用青色区分 PT（蓝）和 javdb 磁力（灰） */
.d-tag--bt {
  background: rgba(45, 212, 191, 0.14);
  color: #2dd4bf;
  border-color: rgba(45, 212, 191, 0.34);
}

.d-mag--bt {
  border-left: 2px solid rgba(45, 212, 191, 0.5);
}

.d-bt-head {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 10px 0 4px;
  font-size: var(--fs-caption1);
}

.d-bt-loading {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 12px 0;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}

.d-bt-spin {
  width: 13px;
  height: 13px;
  border: 2px solid var(--bd);
  border-top-color: #2dd4bf;
  border-radius: 50%;
  animation: d-bt-rot 0.7s linear infinite;
  flex-shrink: 0;
}

@keyframes d-bt-rot {
  to {
    transform: rotate(360deg);
  }
}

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
  border-radius: var(--r-m);
}
.d-mag-main {
  /* min-width: 0 是关键：flex 子项默认 min-width:auto，
     长标签/长标题会把容器撑破，导致内容溢出到按钮上。 */
  flex: 1 1 auto;
  min-width: 0;
  overflow: hidden;
}
.d-mag-actions {
  /* flex: none —— 按钮区不吃主轴空间，标签多了让它换行，别把按钮挤变形 */
  flex: none;
  display: flex;
  gap: 6px;
  align-items: center;
  align-self: flex-start;
}
.d-mag-name {
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  line-height: 1.4;
}
.d-mag-meta {
  display: flex;
  /* ⚠️ 必须换行：手机 390 宽下 PT 种子有「馒头 4K 中字 无码 AI破解 50% 11.7GB ↑209」
     七八个标签，不换行会一路横溢，最后几个标签直接压到右侧「下载」按钮上。 */
  flex-wrap: wrap;
  align-items: center;
  gap: 6px 8px;
  margin-top: 4px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  /* 标签本身不压缩，宁可换行 */
  min-width: 0;
}

/*
  窄屏（手机）：PT 种子标签多的时候，把按钮整行落到下方，
  标签独占一行自由换行 —— 比在 390 宽里硬挤更清楚。
  用 400px 而不是 375：iPhone SE(375) / iPhone 14(390) / 安卓常见 360-412 都覆盖。
*/
@media (max-width: 400px) {
  .d-mag {
    flex-wrap: wrap;
  }
  .d-mag-actions {
    width: 100%;
    justify-content: flex-end;
    margin-top: 2px;
  }
}

/* ══════════════════════════════════════════════════════════════
 * 手机端：封面独占整行，资料全部排到封面下方
 * ══════════════════════════════════════════════════════════════
 * ⚠️ 2026-12-13 用户要求：「封面右边的资料全部放到封面下面，这样封面就能大一点」
 *
 * 断点用 559px（项目里 560px 是手机/桌面的分界，见 DiscoverView 的
 * @media (min-width: 560px)），桌面端 ≥560px 完全不受影响。
 *
 * 实现方式：桌面端 .d-top 是横向两栏（封面 | 资料），
 * 媒体查询里把它改成纵向单列 ——
 *   .d-top  flex-direction: column
 *     .d-cover   width: 100%     ← 封面吃满整宽，图自然放大
 *     .d-info    width: 100%     ← 标题/译/徽标/演员/片商依次排下来
 */
@media (max-width: 559px) {
  .d-top {
    flex-direction: column;
    align-items: stretch;
    gap: 10px;
  }
  /* 封面吃满整宽：横版封套展开图按宽度缩放，比 46vw 大得多 */
  .d-cover {
    width: 100%;
    align-self: stretch;
  }
  .d-info {
    width: 100%;
    /* 单列后右侧不再窄，标题不需要限太死；保持 clamp-3 不变 */
  }
}

/* 降级提示条（javdb 无此条目） */
.d-degraded {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  padding: 9px 11px;
  margin-bottom: 12px;
  border-radius: var(--r-s);
  background: rgba(255, 149, 0, 0.12);
  border: 1px solid rgba(255, 149, 0, 0.3);
  color: var(--tx-2);
  font-size: var(--fs-caption2);
  line-height: 1.45;
}
.d-degraded-ic {
  flex: none;
  width: 16px;
  height: 16px;
  border-radius: 50%;
  background: rgba(255, 149, 0, 0.85);
  color: #1c1c1e;
  font-size: 11px;
  font-weight: 700;
  text-align: center;
  line-height: 16px;
}

.d-empty {
  padding: 20px;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}
</style>
