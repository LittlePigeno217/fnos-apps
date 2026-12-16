<script setup>
/**
 * PT 广场 — 跨站浏览成人区最新发布，按番号聚合。
 *
 * 与「搜索」的区别：这里是**浏览最新**，不是找特定番号。
 * 数据：/api/pt-square（馒头 + Rousi 并发，约 2-3 秒）
 */
import { ref, computed, onMounted } from 'vue'
import { api, mediaUrl } from '../api'
import { toast } from '../store'
import TorrentDetail from '../components/TorrentDetail.vue'
import PickDialog from '../components/PickDialog.vue'
import { queueMissing, covers as fillCovers, resetCoverQueue } from '../composables/coverQueue'
// 下载状态语义/文案/配色与发现页共用一套（见 dlState.js）
// dlDisabled 别名 dlOff —— 本文件已有同名函数 dlDisabled(torrent, group)
import { dlMeta, dlDisabled as dlOff } from '../dlState'

/**
 * 点卡片 → 打开**影片详情**（不是种子详情）。
 *
 * 照原插件 PtSquareView.vue:518 的做法：
 *   emit('openMovie', { number, id: '', seed: seedFromCard(card) })
 * 即：广场只是入口，真正看内容走 javdb 的影片详情（封面大图、预览截图、
 * 演员、发行日、磁力列表），种子字段只用来让详情首帧不空白。
 */
const emit = defineEmits(['open'])

const items = ref([])
const sites = ref([])
/** 已加载数据缓存：筛选键 → 卡片数组。切走再回来不重新请求（原插件 squareCache 同逻辑）。 */
/**
 * 页面内数据缓存（切分类/切筛选时秒切，不打网络）。
 *
 * ⚠️ CACHE_VER 必须在「接口字段结构变化」时递增 ——
 *    否则用户浏览器里还留着旧结构的数据（比如没有 downloaded 字段的），
 *    界面按新字段渲染就会一片空白，看起来像「功能没生效」。
 *    实测踩过：加了 downloaded 字段但缓存还是旧的，按钮一直显示「下载」。
 */
const CACHE_VER = 4
const cache = new Map()
const loadingMore = ref(false)
const messages = ref([])
const loading = ref(false)
const error = ref('')
/** 每页条数（后端 limit=0 是不限制，必须显式传） */
const PAGE_SIZE = 40

const page = ref(1)
const hasMore = ref(false)
const kind = ref('all')
/** 只看 AI 破解（馒头 labels / 肉丝 LTX 提纯） */
const aiOnly = ref(false)
/** 只看免费种（discount_label === 'FREE'） */
const freeOnly = ref(false)
/** 只看中字（馒头 labels / 肉丝本地筛） */
const cnsubOnly = ref(false)
/** 只看 4K（馒头 labels="4k" / 肉丝本地筛） */
const res4k = ref(false)
const keyword = ref('')
const total = ref(0)
const isStale = ref(false)
const staleAge = ref(0)


/** 缓存键：所有筛选位都要在内，否则切换筛选会命中别的筛选的数据 */
function cacheKey(kindOverride) {
  return [
    kindOverride ?? kind.value,
    keyword.value,
    aiOnly.value ? 'ai' : '',
    freeOnly.value ? 'free' : '',
    cnsubOnly.value ? 'cnsub' : '',
    res4k.value ? '4k' : '',
  ].join('|')
}

const KINDS = [
  { k: 'all', label: '全部' },
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
]

/**
 * 同番号合并（照抄原插件 `ptSquareCache.ts::mergeSquareItems`）。
 *
 * ⚠️ 只用于「加载更多」把新一页并入已有卡片。
 * 刷新（↻ / 换分类）是**整体替换**，不做合并 —— 服务端已经给了完整的第一页，
 * 合并反而会留下用户不想看的旧条目。
 */
function mergeSquareItems(current, incoming) {
  const out = (current || []).slice()
  const index = new Map()
  out.forEach((card, position) => index.set(card.number, position))

  for (const card of incoming || []) {
    const key = card.number
    const position = index.get(key)
    if (position === undefined) {
      index.set(key, out.length)
      out.push(card)
      continue
    }
    const prev = out[position]
    out[position] = {
      ...prev,
      ...card,
      number: prev.number || card.number,
      cover: card.cover || prev.cover,
      torrents: mergeTorrents(prev.torrents, card.torrents),
      best: card.best || prev.best,
    }
  }
  return out
}

/** 种子级合并：按 torrent_id 去重。 */
function mergeTorrents(current, incoming) {
  const out = (current || []).slice()
  const seen = new Set(out.map((t) => t.torrent_id || t.id))
  for (const t of incoming || []) {
    const id = t.torrent_id || t.id
    if (id && seen.has(id)) continue
    seen.add(id)
    out.push(t)
  }
  return out
}

/**
 * 拉取广场数据。
 *
 * @param {number} targetPage 页码
 * @param {boolean} fresh     跳过服务端缓存（只有用户点 ↻ 才 true）
 * @param {boolean} append    true = 加载更多（并入已有卡片）；false = 换一批
 *
 * ⚠️ 2026-12-05 按原插件 `PtSquareView.vue::fetchPage` 重写：
 *   - `seq` 令牌丢弃过期响应，防竞态
 *   - `fresh` 走**整体替换**，不合并
 *   - `ensure()` 有数据就什么都不做，**永不自动刷新**
 */
let seq = 0

async function fetchPage(targetPage, fresh, append) {
  const targetKey = cacheKey()

  const token = ++seq
  if (append) loadingMore.value = true
  else loading.value = true
  if (!append) error.value = ''

  try {
    const d = await api.ptSquare({
      page: targetPage,
      kind: kind.value,
      keyword: keyword.value,
      fresh: fresh ? 1 : 0,
      aiOnly: aiOnly.value ? 1 : 0,
      freeOnly: freeOnly.value ? 1 : 0,
      cnsubOnly: cnsubOnly.value ? 1 : 0,
      res4k: res4k.value ? 1 : 0,
      // 每页条数。
      // ⚠️ 2026-12-06 修：之前没传，后端 limit=0 表示「不限制」，
      //    于是首屏一次画 188 张卡（用户说的「显示双数」其实是全量渲染），
      //    分页也失去意义。固定 40，和「加载更多」配合。
      limit: PAGE_SIZE,
    })
    if (token !== seq) return

    const list = d.items || []

    // ---------------------------------------------------------------
    // 合并基准必须是「屏幕上现在这批」，不是缓存里的那批。
    // ---------------------------------------------------------------
    // ⚠️ 2026-12-06 修：原来 `append` 时拿 cache 里的值当基准。
    //    缓存里躺着上一版「一次性全量 188 条」的旧数据，
    //    点一次「加载更多」就变成 189 + 40 = 229 张，
    //    用户看到的就是「上方突然多出一堆影片」。
    //    现在只认 items.value —— 它就是用户当前看到的东西。
    items.value =
      append && items.value.length
        ? mergeSquareItems(items.value, list)
        : list
    cache.set(`${CACHE_VER}|${targetKey}`, items.value)
    // 缺图的番号排进串行补图队列（原插件 queueMissingThumbs 同逻辑）
    // 注意：只排本轮**首次出现**的，不阻塞渲染
    queueMissing(items.value)
    page.value = Number(d.page) || targetPage

    sites.value = d.sites || []
    messages.value = d.messages || []
    hasMore.value = !!d.has_more
    total.value = d.total || items.value.length

    isStale.value = !fresh && !!d.stale
    staleAge.value = d.age || 0

    // ⚠️ 这里不再 toast —— 刷新成功/无新内容的提示统一由 doRefresh 负责，
    //   否则会连弹两条（「列表已更新」+「已是最新」），互相打架。
    //   这里只在「加载更多」的场景下（append=true）不打扰用户。
  } catch (e) {
    if (token !== seq) return
    if (append) {
      toast('加载下一页失败：' + e.message, 'warn', 2500)
      page.value = Math.max(1, page.value - 1)
      return
    }
    if (items.value.length && !fresh) {
      toast('读取失败，显示上次数据', 'warn', 2200)
    } else {
      error.value = e.message
    }
  } finally {
    if (token === seq) {
      loading.value = false
      loadingMore.value = false
    }
  }
}

/**
 * 进入页面：有数据就什么都不做。
 *
 * ⚠️ 本次优化的核心（原插件 `ensure()` 同一逻辑）：
 * 之前「6 秒后自动 load(true,false)」会把列表清空重画，
 * 用户正在看的第 40 条瞬间跳走 —— 这就是「一刷新全部重新刷新」的原因。
 * 现在：**只有没数据时才发请求；要新数据靠用户点 ↻。**
 */
function ensure() {
  if (items.value.length) return
  void fetchPage(1, false, false)
}

async function load(reset = true, fresh = false) {
  if (loading.value || loadingMore.value) return
  if (reset) {
    await fetchPage(1, fresh, false)
  } else {
    await fetchPage(page.value + 1, false, true)
  }
}

function loadMore() {
  if (!hasMore.value || loading.value || loadingMore.value) return
  // load(false) 内部会 page+1，这里不要重复加
  void load(false)
}

/**
 * 统一切换某个筛选位。
 *
 * ⚠️ 参数必须是**字符串键名**，不能传 ref。
 *    Vue 模板里 `cnsubOnly` 会被自动解包成 boolean，
 *    `toggleFlag(cnsubOnly)` 传进去的是 `false` 而不是 ref，
 *    于是 `refObj.value = !refObj.value` 静默失败 ——
 *    按钮点了没反应（实测 active 一直是 false）。
 */
const FLAGS = { aiOnly, freeOnly, cnsubOnly, res4k }

function toggleFlag(key) {
  const r = FLAGS[key]
  if (!r) return
  r.value = !r.value

  const hit = cache.get(`${CACHE_VER}|${cacheKey()}`)
  items.value = hit ? hit.slice() : []
  page.value = 1
  error.value = ''
  // 换筛选 = 换数据集：补图记忆作废，新一批重新排
  resetCoverQueue()
  if (hit) queueMissing(items.value)
  if (!hit) void fetchPage(1, false, false)
}

function switchKind(k) {
  if (kind.value === k) return
  kind.value = k
  // 换分类是换数据集：缓存里若有就直接用，没有才请求（全在内存，无额外网络）
  // ⚠️ 必须用 cacheKey(k) 而不是手写拼接 —— 手写漏了 cnsub/4k 两个位，
  //    会导致「开了中字筛选再切分类」命中未筛选的缓存。
  const hit = cache.get(`${CACHE_VER}|${cacheKey(k)}`)
  items.value = hit ? hit.slice() : []
  page.value = 1
  error.value = ''
  resetCoverQueue()
  if (hit) queueMissing(items.value)
  if (!hit) void fetchPage(1, false, false)
}

/**
 * 刷新。
 *
 * ⚠️ 2026-12-12 用户反馈「广场点刷新好像没反应」。
 *   实测原因不是没刷新，而是：
 *     1. fresh=1 要回源抓馒头 + Rousi，耗时 6-20 秒（缓存命中只要 0.05s）；
 *     2. PT 站「最新发布」本来就没变，刷新后前 5 个番号一模一样。
 *   用户等半天、数据没变 → 以为按钮坏了。
 *
 *   现在给足反馈：
 *     - 刷新期间按钮转圈（spinning）
 *     - 开始时 toast「正在抓取站点…」
 *     - 结束时对比刷新前后，明确告知「有 N 部新片」还是「已是最新」
 */
const refreshing = ref(false)

async function doRefresh() {
  if (refreshing.value) return

  // 记住刷新前的番号，用来判断到底有没有新内容
  const before = new Set(items.value.map((x) => String(x.number || '')))
  const pagesLoaded = Math.max(1, page.value)

  refreshing.value = true
  toast('正在抓取站点…', 'info', 2000)
  try {
    await fetchPage(1, true, false)
    if (error.value) return

    // 按原页数补齐（用户可能已经翻了好几页，别让他停在半空）
    for (let p = 2; p <= pagesLoaded; p++) {
      if (!hasMore.value) break
      await fetchPage(p, false, true)
    }

    // 对比出新增的条数
    const fresh = items.value.filter((x) => !before.has(String(x.number || ''))).length
    if (fresh > 0) {
      toast(`已更新，新增 ${fresh} 部`, 'ok', 2000)
    } else {
      toast('已是最新，站点暂无新发布', 'ok', 2000)
    }
  } finally {
    refreshing.value = false
  }
}

/** 下载某个种子 */
/**
 * 卡片直下的提交态 —— 按「站点+种子」记，互不阻塞。
 *
 * 照抄原插件 PtSquareView.vue:380-396：
 *   submitting[键]  →  ⏳ 提交中…（按钮转圈 + 禁用）
 *   submitted.has() →  ✅ 已提交（按钮变灰，防重复点）
 *
 * ⚠️ 为什么按「站点+种子」而不是只按番号：
 *    同一部片可能有多个站/多个版本，用户点第 2 个版本时
 *    不该被第 1 个的提交态卡住。原插件按番号是因为它一次只下
 *    代表种子；我们这里每个版本都有独立按钮，键必须更细。
 */
const submitting = ref({})
const submitted = ref(new Set())

// 种子详情面板
const tdOpen = ref(false)
/** 选种弹层（>=2 条种子时打开） */
const pickOpen = ref(false)
const pickGroup = ref(null)
const tdTorrent = ref(null)
const tdGroup = ref(null)

/**
 * 卡片封面：组封面 → 补图结果 → 最优种子封面（原插件 coverOf 同口径）。
 *
 * 补图结果由 composables/coverQueue.js 串行回填：
 * 接口只返回站点自带封面，缺的由前端按需补，补到一张就更新一张。
 */
function coverOf(g) {
  const own = g.cover || g.best?.cover_hint || ''
  if (own) return own
  const num = String(g.number || '')
  const filled = fillCovers.value[num]
  return filled || ''
}

/**
 * 卡片副标题：原插件 subOf 的口径。
 * 优选 description（站点副标题，如「LTX模型 AI画质增强破解 4k x265」），
 * 没有则退回完整标题去掉番号部分。
 */
function subOf(g) {
  const d = g.best?.description || ''
  if (d) return d
  const title = String(g.title || '')
  const num = String(g.number || '')
  const rest = num && title.startsWith(num) ? title.slice(num.length).trim() : title
  return rest || title
}

function openTorrent(t, g) {
  // 原插件行为：卡片点击 = 打开影片详情
  const num = (g && g.number) || ''
  if (!num) {
    // 没有番号（合集包）→ 没有影片可查，退化为种子信息面板
    tdTorrent.value = t
    tdGroup.value = g
    tdOpen.value = true
    return
  }
  // 带首帧种子（照原插件 seedFromCard）：封面 + 标题，
  // 详情接口回来前抽屉不会只剩一个番号
  const seed = {}
  if (g.cover) seed.cover = g.cover
  if (g.title) seed.title = g.title
  emit('open', { number: num, id: '', seed })
}

function dlKey(torrent) {
  return `${torrent.site_id || ''}:${torrent.torrent_id || ''}`
}

/**
 * 按钮文案。
 *
 * 优先级（照抄原插件 buttonLabel 的语义）：
 *   1. 台账说这个番号已经下过 → 「✅ 已下载」（跨会话有效，刷新不丢）
 *   2. 本次会话刚提交过      → 「✅ 已提交」
 *   3. 请求在飞              → 「⏳ 提交中…」
 *   4. 其余                  → 「下载」
 *
 * ⚠️ 「已下载」和「已提交」必须分开：
 *    已下载 = 台账里 completed，真的下完了
 *    已提交 = 刚点完还没同步到台账
 *    两者对用户的意义不同，混在一起会让人以为下完了实际还在排队。
 */
/**
 * 按钮文案 —— 统一走 dlState.js，和发现页同一套语义。
 *
 *   ✅ 已下载      台账 completed，还在盘里/做种
 *   ⏸ 已暂停      台账 paused，下过没下完
 *   ↺ 曾下载      台账 deleted，下过但被删了 —— **仍可重新下载**
 *   ⏬ 下载中      台账 downloading
 *   ✅ 已提交      本次会话刚点完，还没同步到台账
 *   ⏳ 提交中…     请求在飞
 *   下载           从没下过
 *
 * ⚠️ 2026-12-12 之前这里有 7 行 if-else 自己判一套，
 *    和发现页各写各的，容易漂。现在只负责决定「用哪个 key」，
 *    文案/图标/配色全从 dlState.js 取。
 */
function dlStateKey(torrent, group) {
  const k = dlKey(torrent)
  // 会话内的动作优先：刚提交完还没同步台账时，「已提交」要盖住旧状态
  if (submitted.value.has(k)) return 'done'
  if (submitting.value[k]) return 'busy'
  return group?.dl_state || ''
}

function dlLabel(torrent, group) {
  return dlMeta(dlStateKey(torrent, group)).label
}

/** 配色语义：ok 绿 / warn 黄 / muted 灰 / busy 蓝 / '' 默认 */
function dlTone(group) {
  return dlMeta(group?.dl_state || '').tone
}

function dlDisabled(torrent, group) {
  const k = dlKey(torrent)
  // 提交中 / 本次已提交 → 禁点
  if (submitting.value[k] || submitted.value.has(k)) return true
  // 其余按台账状态判断：completed/paused/deleted 都允许再下（洗版/重新下）
  return dlOff(group?.dl_state || '')
}

/**
 * 下载入口 —— 照原插件 PtSquareView.onDownload 的分流：
 *
 *   该番号聚合 >= 2 条种子 → 弹选种框，让用户挑
 *   只有 1 条             → 直接下单
 *
 * ⚠️ 之前不管几条都是「点下载就推 best」，用户没得选。
 *    同一部片常有 4K/1080p/中字/破解/压制版并存，推错了还得去 qB 删。
 */
function download(torrent, group) {
  const n = Array.isArray(group?.torrents) ? group.torrents.length : 0
  if (n >= 2) {
    pickGroup.value = group
    pickOpen.value = true
    return
  }
  return downloadOne(torrent, group)
}

/** 真正提交单条种子。 */
async function downloadOne(torrent, group) {
  const k = dlKey(torrent)
  // 双击保护：请求在飞时直接忽略
  if (submitting.value[k] || submitted.value.has(k)) return

  submitting.value = { ...submitting.value, [k]: true }
  try {
    const r = await api.ptSquareDownload({
      site_id: torrent.site_id,
      torrent_id: torrent.torrent_id,
      title: torrent.title,
      number: group.number,
      size: torrent.size,
    })
    submitted.value = new Set([...submitted.value, k])
    // 立刻在本地标一下，不用等下次刷新（用户马上就能看到反馈）
    if (group) group.pending = true
    // ⚠️ 2026-12-08：不要硬编码「已推送」。
    //   重新下载（之前 deleted/error）时后端会返回「重新开始下载（之前已删除）」，
    //   固定文案会让用户以为系统认为这颗已经下过了。
    toast(r?.message || `已推送：${group.number}`, 'ok')
  } catch (e) {
    toast(e.message, 'err', 4000)
  } finally {
    const next = { ...submitting.value }
    delete next[k]
    submitting.value = next
  }
}

function fmtSize(b) {
  if (!b) return '—'
  const gb = b / 1024 ** 3
  return gb >= 1 ? gb.toFixed(1) + 'GB' : (b / 1024 ** 2).toFixed(0) + 'MB'
}

function fmtSeeds(n) {
  if (n >= 100) return '99+'
  return String(n || 0)
}

/** 缓存年龄：秒 → 「1 分钟前」 */
function fmtAge(sec) {
  const s = Number(sec) || 0
  if (s < 60) return '刚刚'
  if (s < 3600) return Math.floor(s / 60) + ' 分钟前'
  return Math.floor(s / 3600) + ' 小时前'
}

const isEmpty = computed(() => !loading.value && !items.value.length)

onMounted(() => {
  ensure()
})

/*
 * 已移除后台静默轮询（原每 3 分钟 fresh 拉第 1 页、把新片插到列表顶部）。
 *
 * 用户要求：新片不自动出现，等手动点 ↻ 刷新时才显示。
 * 顺带好处：不再每 3 分钟打一次站点接口。
 */
</script>

<template>
  <div class="view">
    <!-- 筛选 -->
    <div class="bar">
      <div class="chips">
        <button
          v-for="k in KINDS"
          :key="k.k"
          class="chip"
          :class="{ active: kind === k.k }"
          @click="switchKind(k.k)"
        >
          {{ k.label }}
        </button>
        <!--
          AI 破解筛选（对齐原插件 ai_only 参数）：
            馒头 → 服务端 labels=["AI破解"]
            肉丝 → keyword=LTX 提纯（1101 → 44 条）
        -->
        <button
          class="chip chip-ai"
          :class="{ active: aiOnly }"
          @click="toggleFlag('aiOnly')"
        >
          AI破解
        </button>
        <!-- 中字 / 4K / 免费：对齐原插件 cnsub / res4k / free 三个开关 -->
        <button
          class="chip"
          :class="{ active: cnsubOnly }"
          @click="toggleFlag('cnsubOnly')"
        >
          中字
        </button>
        <button
          class="chip"
          :class="{ active: res4k }"
          @click="toggleFlag('res4k')"
        >
          4K
        </button>
        <button
          class="chip chip-free"
          :class="{ active: freeOnly }"
          @click="toggleFlag('freeOnly')"
        >
          免费
        </button>
        <!--
          刷新按钮 —— 位置和发现页统一（放在 chips 行末尾）。
          2026-12-12 用户反馈「广场点刷新好像没反应」：
          实际是刷新成功但要回源抓站 6-20 秒，且 PT 站最新发布本来就没变，
          数据一模一样 → 用户以为没反应。
          现在：刷新中显示转圈 + toast 提示，回来后告知是否真有新内容。
        -->
        <button class="refresh" :class="{ spinning: refreshing }" :disabled="loading || refreshing" @click="doRefresh">
          ↻
        </button>
      </div>
    </div>

    <!-- 站点状态 -->
    <div v-if="sites.length" class="site-bar">
      <span v-for="s in sites" :key="s.name" class="site-pill">{{ s.name }}</span>
      <span class="site-total">{{ total }} 部</span>
    </div>

    <!-- 缓存提示：显示数据年龄，避免用户以为卡住 -->
    <div v-if="isStale" class="stale-bar">
      <span>数据{{ fmtAge(staleAge) }}，新版会自动出现在上方</span>
    </div>

    <!-- 加载 -->
    <div v-if="loading && !items.length" class="loading-row">
      <span class="spinner"></span>
      <span>正在浏览各站最新发布…</span>
    </div>

    <!-- 错误 -->
    <div v-else-if="error" class="errbar">{{ error }}</div>

    <!-- 空 -->
    <div v-else-if="isEmpty" class="empty">
      <div class="empty-icon">🗂</div>
      <div class="empty-title">暂无最新发布</div>
      <div class="empty-desc">{{ messages.join('；') || '稍后再试' }}</div>
    </div>

    <!-- 列表 -->
    <!-- 海报网格：照原插件 avh-pt__grid（auto-fill 172px，竖排平铺） -->
    <div v-else class="pt-grid">
      <div
        v-for="g in items"
        :key="g.number"
        class="pt-card"
        @click="openTorrent(g.best || (g.torrents || [])[0], g)"
      >
        <!-- 封面：377/538 竖版 + 贴右裁切（封套展开图取右半边） -->
        <div class="pt-cover">
          <img
            v-if="coverOf(g)"
            :src="mediaUrl(coverOf(g))"
            :alt="g.number"
            referrerpolicy="no-referrer"
            loading="lazy"
          />
          <div v-else class="pt-cover-ph">
            <span class="pt-ph-num">{{ g.number }}</span>
          </div>

          <!-- 左上：介质/字幕徽标 -->
          <div class="pt-badges">
            <span v-if="g.best?.has_sub" class="pt-badge pt-badge--cn">中字</span>
            <span v-if="g.best?.is_ai" class="pt-badge pt-badge--ai">AI</span>
            <span v-if="g.best?.is_uncensored" class="pt-badge pt-badge--unc">无码</span>
            <span
              v-if="(g.best?.resolution || '').toLowerCase() === '4k'"
              class="pt-badge pt-badge--4k"
            >4K</span>
          </div>

          <!-- 右上：版本数 -->
          <div class="pt-badges pt-badges--right">
            <span v-if="g.torrent_count > 1" class="pt-badge pt-badge--count">
              {{ g.torrent_count }} 版
            </span>
          </div>
        </div>

        <!-- 信息区 -->
        <div class="pt-info">
          <div class="pt-num-row">
            <span class="pt-num">{{ g.number }}</span>
            <span
              v-if="g.discount_label"
              class="pt-discount"
              :class="g.discount_label === 'FREE' ? 'is-free' : 'is-cut'"
            >{{ g.discount_label }}</span>
          </div>

          <div class="pt-sub" :title="g.title">{{ subOf(g) }}</div>

          <div class="pt-foot-row">
            <span class="pt-spec">{{ fmtSize(g.best?.size) }} · ↑{{ fmtSeeds(g.best?.seeders) }}</span>
            <button
              class="pt-dl-btn"
              :class="[
                'tone-' + (dlTone(g) || 'idle'),
                { 'is-busy': submitting[dlKey(g.best)], 'is-done': submitted.has(dlKey(g.best)) },
              ]"
              :disabled="dlDisabled(g.best, g)"
              @click.stop="download(g.best, g)"
            >
              <span v-if="submitting[dlKey(g.best)]" class="dl-spin" />
              {{ dlLabel(g.best, g) }}
            </button>
          </div>
        </div>
      </div>


      <!-- 加载更多 -->
      <div class="foot">
        <!--
          ⚠️ 原来这里用 `loading`，但「加载更多」置位的是 `loadingMore` ——
             点下去按钮毫无反应（用户看不到任何反馈），
             而首屏刷新时反倒错误地显示「加载中…」。
             现在用 loadingMore，并带一个转圈。
        -->
        <button
          v-if="hasMore"
          class="btn btn-ghost foot-btn"
          :disabled="loadingMore"
          @click="loadMore"
        >
          <span v-if="loadingMore" class="foot-spin" />
          {{ loadingMore ? '加载中…' : '加载更多' }}
        </button>
        <span v-else class="foot-end">已到底部</span>
      </div>
    </div>

    <!-- 种子详情面板 -->
    <TorrentDetail
      v-model="tdOpen"
      :torrent="tdTorrent"
      :group="tdGroup"
      @download="downloadOne"
    />

    <!-- 选种弹层：同番号 >= 2 条种子时让用户挑 -->
    <PickDialog
      v-model="pickOpen"
      :group="pickGroup"
      :row-state="submitting"
      @download="downloadOne"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px;
}

/* 筛选栏 */
.bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 10px;
}
.chips {
  flex: 1;
  display: flex;
  gap: 8px;
  overflow-x: auto;
  scrollbar-width: none;
}
.chips::-webkit-scrollbar {
  display: none;
}

/*
 * 刷新按钮 —— 与发现页 .reload-btn 完全同一套数值（2026-12-12 统一）。
 * 两边都是 32px 圆形、bg-2 底、tx-2 字，位置都在 chips 行末尾。
 */
.refresh {
  width: 32px;
  height: 32px;
  min-height: 32px;
  border-radius: var(--r-full);
  background: var(--bg-2);
  color: var(--tx-2);
  font-size: var(--fs-callout);
  flex-shrink: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 0;
  cursor: pointer;
}
.refresh:active {
  background: var(--bg-3);
}
.refresh:disabled {
  opacity: 0.4;
  cursor: default;
}

/* 刷新中：图标转圈，让用户知道在跑（6-20 秒的回源等待需要可见反馈） */
.refresh.spinning {
  animation: refresh-spin 0.9s linear infinite;
  opacity: 1;
}
@keyframes refresh-spin {
  to { transform: rotate(360deg); }
}
@media (prefers-reduced-motion: reduce) {
  .refresh.spinning { animation-duration: 2.5s; }
}

/* 站点状态 */
.site-bar {
  display: flex;
  align-items: center;
  gap: 6px;
  margin-bottom: 12px;
  font-size: var(--fs-caption1);
}
.site-pill {
  padding: 2px 8px;
  border-radius: var(--r-full);
  background: var(--ac-dim);
  color: var(--ac-2);
  font-weight: 500;
}
.site-total {
  margin-left: auto;
  color: var(--tx-4);
}

/* 缓存提示条 */
/* 促销徽章：FREE 走成功绿（和原插件 avh-pt__discount--free 同语义），折扣走警告黄 */
.pt-num-row {
  display: flex;
  align-items: center;
  gap: 6px;
  min-width: 0;
}

/* 下载按钮三态：转圈 / 已提交变灰 */
.dl-btn {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 72px;
  justify-content: center;
  flex-shrink: 0;        /* ← 文案完整可读，不允许被挤压 */
  white-space: nowrap;   /* ← 「⏳ 提交中…」不许折成两行 */
  transition: opacity 0.15s ease;
}

.dl-btn.is-done {
  opacity: 0.6;
  cursor: default;
}

.dl-btn:disabled {
  cursor: default;
}

/* 转圈：只用 CSS，不引图标库 */
.dl-spin {
  width: 10px;
  height: 10px;
  flex: none;
  border: 1.5px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: dl-rotate 0.7s linear infinite;
}

@keyframes dl-rotate {
  to { transform: rotate(360deg); }
}

@media (prefers-reduced-motion: reduce) {
  .dl-spin { animation-duration: 2s; }
}

.pt-discount {
  flex: none;
  padding: 1px 6px;
  border-radius: 4px;
  font-size: var(--fs-caption2);
  font-weight: 600;
  letter-spacing: 0.02em;
  line-height: 1.5;
}

.pt-discount.is-free {
  background: var(--ok-dim, rgba(48, 209, 88, 0.16));
  color: var(--ok, #30d158);
}

.pt-discount.is-cut {
  background: var(--warn-dim, rgba(255, 159, 10, 0.16));
  color: var(--warn, #ff9f0a);
}

.pt-discount-sm {
  padding: 0 4px;
  font-size: 10px;
}

.chip-free.active {
  background: var(--ok, #30d158);
  color: #fff;
  border-color: transparent;
}

.chip-ai.active {
  background: var(--accent, #0a84ff);
  color: #fff;
  border-color: transparent;
}

.stale-bar {
  margin-bottom: 10px;
  padding: 6px 10px;
  border-radius: var(--r-s);
  background: var(--fill-2, rgba(120, 120, 128, 0.12));
  color: var(--text-2, #8e8e93);
  font-size: var(--fs-caption2);
  display: flex;
  align-items: center;
  gap: 6px;
}

/* ================= 海报网格（照原插件 avh-pt__grid） ================= */
/*
 * 原插件规格：
 *   grid         auto-fill minmax(172px, 1fr)，gap 14px
 *   card         flex column，竖排：封面在上、信息在下
 *   cover        aspect-ratio 377/538（竖版海报，不是横图）
 *   meta         padding 8px 9px 10px
 *
 * 我们之前是「一行一张横卡」（88px 封面 + 右侧信息），
 * 视觉上是列表不是海报墙，扫片效率差很多。
 */
.pt-grid {
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
}

.pt-card {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  cursor: pointer;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-2);
  transition: transform 0.22s var(--ease-ios, ease), border-color 0.2s;
}
.pt-card:active {
  transform: scale(0.98);
  border-color: var(--ac);
}

/* ---------- 封面 ---------- */
/* ⚠️ 2026-12-12 严格对齐原插件：377/538 竖版 + cover + 贴右裁切。
 *
 * 图源实测（vision 逐张确认）：dmm xxxpl.jpg 是 **DVD 封套展开图** ——
 *   左半边 = 封底（截图墙 / 剧情简介 / 条形码 / 价格标签）
 *   右半边 = 封面（女优画面 + 标题 + 厂牌 Logo）
 *   中间约 4px 竖折痕（书脊折边）
 *
 * 必须贴右裁切切出右半边封面。居中（默认 50%）会正好切在折痕上，
 * 看到「半张封底 + 半张封面」——这是原插件 2026-10-13 实测 61 张
 * 封面滑窗比对得出的结论（59/61 最佳窗口就是最右那一条）。
 *
 * 裁切计算（800×538 那档）：
 *   盒子宽 = 538 × (377/538) = 377；图高 538 = 盒子高，缩放 1:1
 *   横向溢出 800-377 = 423；贴右显示 [423, 800]
 *   折痕 [419, 422] → 左缘 423 正好在折痕右侧，封面完整
 */
.pt-cover {
  position: relative;
  aspect-ratio: 377 / 538;
  overflow: hidden;
  background: linear-gradient(145deg, var(--bg-3), var(--bg-2));
  display: flex;
  align-items: center;
  justify-content: center;
}
.pt-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  /* 贴右：取封套展开图的右半边（封面） */
  object-position: 100% 50%;
  display: block;
}
.pt-cover-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 6px;
  text-align: center;
}
.pt-ph-num {
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: var(--tx-3);
  word-break: break-all;
  line-height: 1.3;
}

/* ---------- 封面上的徽标 ---------- */
.pt-badges {
  position: absolute;
  top: 6px;
  left: 6px;
  right: 6px;
  display: flex;
  align-items: flex-start;
  justify-content: flex-start;
  gap: 4px;
  flex-wrap: wrap;
  pointer-events: none;
}
.pt-badges--right {
  justify-content: flex-end;
}
.pt-badge {
  padding: 1px 6px;
  font-size: 10px;
  font-weight: 500;
  line-height: 1.5;
  border-radius: 4px;
  background: rgba(0, 0, 0, 0.66);
  backdrop-filter: blur(4px);
  -webkit-backdrop-filter: blur(4px);
  color: #fff;
}
.pt-badge--cn {
  background: rgba(48, 209, 88, 0.9);
}
.pt-badge--ai {
  background: rgba(10, 132, 255, 0.9);
}
.pt-badge--4k {
  background: rgba(255, 159, 10, 0.9);
}
/* 无码：洋红，和 4K 的橙色区分开（原来误用 --4k 类，两者同色） */
.pt-badge--unc {
  background: rgba(255, 55, 95, 0.9);
}
.pt-badge--count {
  background: rgba(0, 0, 0, 0.72);
  font-variant-numeric: tabular-nums;
}

/* ---------- 信息区 ---------- */
.pt-info {
  padding: 8px 9px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.pt-num-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pt-num {
  font-size: 13px;
  font-weight: 700;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-sub {
  font-size: 11px;
  line-height: 1.45;
  color: var(--tx-3);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pt-foot-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-top: 2px;
}
.pt-spec {
  font-size: 11px;
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  font-variant-numeric: tabular-nums;
}

/* ---------- 促销标 ---------- */
.pt-discount {
  flex: none;
  padding: 0 5px;
  font-size: 10px;
  font-weight: 700;
  line-height: 16px;
  border-radius: 4px;
  font-variant-numeric: tabular-nums;
}
.pt-discount.is-free {
  background: var(--ok);
  color: #000;
}
.pt-discount.is-cut {
  background: var(--warn, #ff9f0a);
  color: #000;
}

/* ---------- 卡片上的下载按钮 ---------- */
.pt-dl-btn {
  flex: none;
  padding: 3px 9px;
  font-size: 11px;
  font-weight: 600;
  border: 0;
  border-radius: 6px;
  cursor: pointer;
  background: var(--ac);
  color: #fff;
  white-space: nowrap;
  min-height: 24px;
}

/*
 * tone 配色 —— 与发现页圆形按钮（PosterCard .pcard-dl）完全对应，
 * 两边共用 dlState.js 的 tone 语义：
 *   tone-idle  蓝   下载 / 可再下
 *   tone-ok    绿   已下载 / 已提交
 *   tone-warn  黄   已暂停
 *   tone-muted 灰   曾下载 / 无磁力
 *   tone-busy  蓝   下载中 / 提交中
 *
 * ⚠️ 2026-12-12 之前模板挂的是 dl-completed / dl-deleted 等类，
 *    但 CSS 写成 .dl-btn.dl-xxx —— 按钮上只有 pt-dl-btn，类名对不上，
 *    这些规则一条都没生效，「↺ 曾下载」和「下载」长得一模一样。
 *    现在改成 .pt-dl-btn.tone-xxx，真正匹配上了。
 */
.pt-dl-btn.tone-ok {
  background: var(--ok-dim, rgba(48, 209, 88, 0.18));
  color: var(--ok, #30d158);
}

.pt-dl-btn.tone-warn {
  background: var(--warn-dim, rgba(255, 214, 10, 0.16));
  color: var(--warn, #ffd60a);
}

/* 曾下载：灰色描边不填色 —— 比「已下载」淡，但和「从没下过」仍能区分 */
.pt-dl-btn.tone-muted {
  background: transparent;
  color: var(--tx-3, #8e8e93);
  box-shadow: inset 0 0 0 1px var(--bd, rgba(255, 255, 255, 0.16));
}

.pt-dl-btn.tone-busy {
  background: var(--ac-dim, rgba(10, 132, 255, 0.16));
  color: var(--ac, #0a84ff);
}

.pt-dl-btn:disabled {
  cursor: default;
  opacity: 0.55;
}
.pt-dl-btn.is-busy {
  opacity: 0.7;
}

/*
 * 「加载更多」横跨整个网格并居中。
 *
 * ⚠️ 2026-12-06 修：.foot 是 .pt-grid 的直接子元素，而 grid 会给每个子元素
 *    分配一个网格单元 —— 结果按钮被塞进 176px 宽的一列里，看起来偏左。
 *    grid-column: 1 / -1 让它横跨全部列，text-align:center 才真正生效。
 */
.foot {
  grid-column: 1 / -1;
  width: 100%;
  padding: 18px 0 8px;
  text-align: center;
}
.foot-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 7px;
  min-width: 120px;
}
.foot-spin {
  width: 13px;
  height: 13px;
  border: 2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: foot-rotate 0.7s linear infinite;
  flex: none;
}
@keyframes foot-rotate {
  to {
    transform: rotate(360deg);
  }
}
.foot-end {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

</style>
