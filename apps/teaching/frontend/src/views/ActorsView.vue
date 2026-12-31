<script setup>
/**
 * 我的演员 — 收藏的演员列表 + 作品史。
 *
 * 数据源（契约不变）：
 *   GET    /api/favs         收藏列表（不是演员榜）
 *   POST   /api/favs         收藏
 *   DELETE /api/favs?name=   取消收藏
 *   GET    /api/actors       演员榜（挑选弹窗用）
 *   GET    /api/actor?name=&page=  作品史
 *
 * ⚠️ 字段归一（头像 bug 的关键之一）：
 *   favs 里叫 avatar，actor 接口 entity 里叫 avatar_url。
 *   不归一的话「从列表点进来有头像，从详情页跳进来没头像」。
 *   这里统一收进 avatarOf()，模板只读这一个函数。
 */
import { ref, computed, onMounted, onUnmounted, onActivated, onDeactivated, watch, nextTick } from 'vue'
import { api, imgUrl } from '../api'
import { pushBackLayer, popBackLayer, useBackLayer } from '../composables/mobileBack'
import { confirmDialog } from '../components/confirm'
import { toast } from '../store'
import { syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import Sheet from '../components/Sheet.vue'
import PickDialog from '../components/PickDialog.vue'
import PosterCard from '../components/PosterCard.vue'
import { ensureNumbers } from '../composables/useLibraryBadges'
import { ensureSubBadges } from '../composables/useSubBadges'

const rootEl = ref(null)
const worksHeadingEl = ref(null)
const listSearchEl = ref(null)

// ---------------- 收藏列表 ----------------
const favs = ref([])
const loading = ref(true)
const loadError = ref('')
const keyword = ref('')

// ---------------- 挑选弹窗 ----------------
const pickerOpen = ref(false)
const pickerLoading = ref(false)
const pickerError = ref('')
const pickerRows = ref([])
const pickerAdded = ref(new Set())
const pickerQuery = ref('')
// 演员库分页状态：按源站 /actors/<kind>?page=N 逐页浏览
const pickerPage = ref(1)
const pickerKind = ref('censored')
const pickerHasMore = ref(false)
const pickerTotalPages = ref(1)
const pickerKinds = [
  { k: 'censored', label: '有码' },
  { k: 'uncensored', label: '无码' },
  { k: 'western', label: '欧美' },
]

const pickerTabEls = []
function setPickerTabEl(el, idx) {
  pickerTabEls[idx] = el
}

function onPickerTabKey(e, idx) {
  const len = pickerKinds.length
  let next = -1
  if (e.key === 'ArrowRight') next = (idx + 1) % len
  else if (e.key === 'ArrowLeft') next = (idx - 1 + len) % len
  else if (e.key === 'Home') next = 0
  else if (e.key === 'End') next = len - 1
  else return
  e.preventDefault()
  const kind = pickerKinds[next]?.k
  if (!kind) return
  nextTick(() => pickerTabEls[next]?.focus())
  if (kind !== pickerKind.value) switchKind(kind)
}

/**
 * 搜索后的展示列表。只对**当前页**做本地过滤（零延迟、不耗额度），
 * 翻页由下方分页控件重新从源站抓对应页。同时匹配日文原名、中文名、id。
 */
const pickerShown = computed(() => {
  const q = pickerQuery.value.trim().toLowerCase()
  if (!q) return pickerRows.value
  return pickerRows.value.filter((a) => {
    const hay = [a.name, a.zh, a.id].filter(Boolean).join(' ').toLowerCase()
    return hay.includes(q)
  })
})

/**
 * 搜索词命中、但那人已经在收藏里的名字。
 * 弹窗只列「还没收藏的人」，搜一个已收藏的人会 0 结果 ——
 * 不提示的话用户会以为搜索坏了。
 */
const pickerAlreadyOwned = computed(() => {
  const q = pickerQuery.value.trim().toLowerCase()
  if (!q) return []
  return favs.value
    .filter((a) => {
      const hay = [a.name, a.zh, a.id].filter(Boolean).join(' ').toLowerCase()
      return hay.includes(q)
    })
    .map((a) => displayName(a))
})

// ---------------- 作品史 ----------------
const picked = ref(null)
const works = ref([])
const worksLoading = ref(false)
const worksError = ref('')
const worksPage = ref(1)
const worksHasMore = ref(false)
const worksTotal = ref(0)

watch(works, (list) => { syncPosterTitleScope(list || []) }, { immediate: true })
const activeTag = ref('')       // 源站题材筛选码
const actorHotTags = ref([])    // 源站标签云：{name, count, code}
let worksSeq = 0                // 请求序号：切演员/切筛选时丢弃过期响应

/** 热门标签优先用源站标签云；没有时退回作品自带标签。 */
const hotTags = computed(() => {
  if (actorHotTags.value.length) return actorHotTags.value
  const counts = new Map()
  for (const m of works.value || []) {
    for (const t of m.tags || []) {
      const name = String(t || '').trim()
      if (!name) continue
      counts.set(name, (counts.get(name) || 0) + 1)
    }
  }
  return [...counts.entries()]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .slice(0, 8)
    .map(([name, count]) => ({ name, count, code: name }))
})

const activeTagName = computed(() => {
  const code = activeTag.value
  if (!code) return ''
  return actorHotTags.value.find((t) => t.code === code)?.name || code
})

/** 带源站筛选码时结果已由接口过滤；没有筛选码才在前端按作品标签过滤。 */
const shownWorks = computed(() => {
  const code = activeTag.value
  if (!code) return works.value
  const fromSource = actorHotTags.value.some((t) => t.code === code)
  if (fromSource) return works.value
  return (works.value || []).filter((m) => (m.tags || []).includes(code))
})

function setTag(code) {
  const next = String(code || '').trim()
  if (next === activeTag.value) return
  activeTag.value = next
  if (!picked.value) return
  worksPage.value = 1
  works.value = []
  worksHasMore.value = false
  worksError.value = ''
  loadWorks(true)
}

function toggleTag(code) {
  setTag(activeTag.value === code ? '' : code)
}

function clearTag() {
  setTag('')
}

const emit = defineEmits(['open'])

const props = defineProps({
  focus: { type: String, default: '' },
  /** 从详情页点演员时带过来的头像（详情接口的 avatar_url），首帧就用它 */
  focusAvatar: { type: String, default: '' },
  /** 从详情页点演员时带过来的源站演员 ID，优先按 ID 取作品 */
  focusJid: { type: String, default: '' },
})

/** 直接按名字打开某人的作品史（不要求他已被收藏）。 */
function openActorByName(name) {
  const nm = String(name || '').trim()
  if (!nm) return
  // 已在收藏里就带上头像、中文名和源站 ID；否则用详情页传来的头像/ID。
  // 作品史首帧就有脸，不用等接口回来。
  const known = favs.value.find((f) => String(f.name || '').trim() === nm)
  const jid = known?.jid || props.focusJid || ''
  openActor({
    ...(known || {}),
    name: nm,
    zh: known?.zh || '',
    avatar: known?.avatar || props.focusAvatar || '',
    jid,
  })
}

watch(
  () => [props.focus, props.focusJid],
  ([v]) => {
    if (!v) return
    // 推迟一拍：组件刚挂载时 openActor 里的 loadWorks 会和首帧渲染抢，
    // 加上 KeepAlive 的激活时序，直接调用会拿到空列表。
    nextTick(() => openActorByName(v))
  },
  { immediate: true },
)

onMounted(() => {
  bindMainScroll()
  loadFavs()
})

let lastFavsAt = 0
async function loadFavs(silent = false) {
  if (!silent) loading.value = true
  if (!silent) loadError.value = ''
  try {
    const d = await api.favs()
    favs.value = d.favs || []
    loadError.value = ''
  } catch (e) {
    if (!silent || !favs.value.length) loadError.value = e.message
  } finally {
    if (!silent) loading.value = false
    lastFavsAt = Date.now()
  }
}

/** 本地搜索过滤（不打接口） */
const filtered = computed(() => {
  const k = keyword.value.trim().toLowerCase()
  if (!k) return favs.value
  return favs.value.filter(
    (a) =>
      (a.name || '').toLowerCase().includes(k) ||
      (a.zh || '').toLowerCase().includes(k),
  )
})

function displayName(a) {
  return a.zh || a.name || ''
}

/** 收藏演员卡第二行：优先作品总数，其次原名，兜底引导查看作品史。 */
function actorSubline(a) {
  const n = Number(a?.works_total ?? a?.works_count ?? a?.total ?? 0)
  if (Number.isFinite(n) && n > 0) return `${Math.floor(n)} 部作品`
  const name = String(a?.name || '').trim()
  const zh = String(a?.zh || '').trim()
  if (zh && zh !== name) return name
  return '查看作品史'
}

/** 档案别名行：去掉与主名相同的项后去重合并。 */
const aliasLine = computed(() => {
  const p = picked.value
  if (!p) return ''
  const main = String(displayName(p) || '').trim()
  const names = []
  const add = (v) => {
    const s = String(v || '').trim()
    if (!s || s === main) return
    if (!names.includes(s)) names.push(s)
  }
  add(p.name)
  add(p.zh)
  const aliases = p.aliases
  if (Array.isArray(aliases)) {
    for (const al of aliases) {
      if (typeof al === 'string') add(al)
      else if (al && typeof al === 'object') add(al.name || al.alias || al.zh || '')
    }
  } else if (typeof aliases === 'string') {
    add(aliases)
  }
  return names.join('、')
})

/**
 * 头像地址归一 —— 唯一入口。
 *
 * 后端可能给 avatar（收藏）或 avatar_url（档案/详情演员），
 * 两者都可能已经是 /api/img?... 或原始图床地址。
 * imgUrl() 负责补应用前缀并把外链包进本地 /api/img 代理；
 * 空串表示「没有头像」，模板走首字占位。
 */
function avatarOf(a) {
  return imgUrl(a?.avatar || a?.avatar_url || '')
}

/** 头像加载失败的记录：失败的退回首字占位，不显示裂图 */
const badAvatar = ref({})
function avatarSrc(a) {
  const url = avatarOf(a)
  if (!url) return ''
  if (badAvatar.value[String(a?.name || '')]) return ''
  return url
}
function onAvatarError(a) {
  badAvatar.value = { ...badAvatar.value, [String(a?.name || '')]: true }
}

// ---------------- 挑选弹窗 ----------------
// 挑选弹层接入系统返回层：返回键先关弹层，不把底层演员列表/栏目切走
useBackLayer(pickerOpen)

/** 作品卡角标由 composables/posterBadges.js 统一计算 */

async function openPicker() {
  pickerOpen.value = true
  pickerAdded.value = new Set()
  pickerQuery.value = ''
  pickerPage.value = 1
  pickerError.value = ''
  await loadRank(1)
}

async function loadRank(page = 1) {
  pickerLoading.value = true
  pickerError.value = ''
  try {
    const d = await api.actors(page, pickerKind.value)
    const rank = d.actors || []
    // 过滤已收藏
    const owned = new Set(favs.value.map((f) => f.name))
    pickerRows.value = rank.filter((a) => !owned.has(a.name))
    pickerPage.value = d.page || page
    pickerHasMore.value = !!d.has_more
    pickerTotalPages.value = d.total_pages || pickerPage.value
  } catch (e) {
    // 独立错误态：不清空 rows、不显示成「都已收藏」
    pickerError.value = e.message || ''
  } finally {
    pickerLoading.value = false
  }
}

async function retryRank() {
  await loadRank(Math.max(1, pickerPage.value || 1))
}

async function gotoPage(page) {
  if (page < 1 || page === pickerPage.value || pickerLoading.value) return
  pickerQuery.value = ''
  await loadRank(page)
}

async function switchKind(k) {
  if (k === pickerKind.value || pickerLoading.value) return
  pickerKind.value = k
  await loadRank(1)
}

async function addFav(a) {
  if (pickerAdded.value.has(a.name)) return
  try {
    // ⚠️ 提交**原始**头像地址，不要提交 mediaUrl() 补过前缀的版本 ——
    //    后端会再代理一次，补过前缀的地址存进库会造成双层代理 404。
    const d = await api.favAdd({
      name: a.name,
      zh: a.zh || '',
      // ⚠️ 传原始头像地址，不传 mediaUrl() 补过前缀的版本 ——
      //    后端 _proxy_url 会再包一层，双层代理会 404。
      //    演员榜返回 avatar（已代理），详情页返回 avatar_url（原始），两者都收。
      avatar: a.avatar || a.avatar_url || '',
      jid: a.id || a.jid || '',
    })
    favs.value = d.favs || favs.value
    pickerAdded.value.add(a.name)
    toast(`已收藏 ${displayName(a)}`, 'ok')
  } catch (e) {
    toast(e.message || '收藏失败', 'err')
  }
}

// ---------------- 作品史页的收藏按钮 ----------------

const favBusy = ref(false)

/**
 * 某演员是否已收藏，并返回命中的收藏记录。
 * 收藏主键是 javdb 原名，但作品史回填后 picked.name 会变成源站规范名
 * （如收藏「希島あいり」→ 实体「希島愛裏」），只按 name 比会误判未收藏；
 * 优先按源站 ID（jid）匹配，再按打开时的原收藏名与当前名匹配。
 */
function favMatch(a) {
  if (!a) return null
  const jid = String(a.jid || a.id || '').trim()
  if (jid) {
    const byJid = favs.value.find((f) => String(f.jid || '').trim() === jid)
    if (byJid) return byJid
  }
  const names = [lastOpenedName, a.name]
    .map((x) => String(x || '').trim())
    .filter(Boolean)
  return favs.value.find((f) => names.includes(String(f.name || '').trim())) || null
}

function isFav(a) {
  return !!favMatch(a)
}

async function toggleFav(a) {
  const match = favMatch(a)
  const key = String(match?.name || a?.name || '').trim()
  if (!key || favBusy.value) return

  favBusy.value = true
  try {
    if (match) {
      const d = await api.favDel(match.name)
      favs.value = d.favs || []
      toast(`已取消收藏 ${displayName(match)}`, 'ok')
    } else {
      const d = await api.favAdd({
        name: key,
        zh: a.zh || '',
        avatar: a.avatar || a.avatar_url || '',
        jid: a.jid || a.id || '',
      })
      favs.value = d.favs || favs.value
      toast(`已收藏 ${displayName(a)}`, 'ok')
    }
  } catch (e) {
    toast(e.message || '操作失败', 'err')
  } finally {
    favBusy.value = false
  }
}

async function removeFav(a) {
  try {
    const d = await api.favDel(a.name)
    favs.value = d.favs || []
    pickerRows.value = []
    toast(`已取消收藏 ${displayName(a)}`, 'ok')
  } catch (e) {
    toast(e.message || '取消收藏失败', 'err')
  }
}

/** 取消收藏：先确认再删除（列表卡底部常显文字按钮）。 */
async function cancelFav(a) {
  const key = String(a?.name || '').trim()
  if (!key) return
  const ok = await confirmDialog({
    title: '取消收藏',
    message: `将 ${displayName(a)} 从收藏演员移除？`,
    danger: true,
    okText: '取消收藏',
  })
  if (!ok) return
  await removeFav(a)
}

// ---------------- 作品史 ----------------

let savedListScrollTop = 0
let lastOpenedName = ''

async function openActor(a) {
  savedListScrollTop = mainScrollEl ? mainScrollEl.scrollTop : 0
  lastOpenedName = String(a?.name || '').trim()
  picked.value = a
  worksPage.value = 1
  works.value = []
  worksHasMore.value = false
  worksError.value = ''
  activeTag.value = ''
  actorHotTags.value = []
  worksTotal.value = 0
  if (mainScrollEl) mainScrollEl.scrollTop = 0
  nextTick(() => worksHeadingEl.value?.focus({ preventScroll: true }))
  await loadWorks(true)
}

function backToList() {
  worksSeq += 1
  worksLoading.value = false
  picked.value = null
  works.value = []
  worksPage.value = 1
  activeTag.value = ''
  actorHotTags.value = []
  worksTotal.value = 0
  worksHasMore.value = false
  worksError.value = ''
  // 打开作品史时后端会把源站作品总数回填到收藏表，回列表时静默刷新一次显示作品数
  void loadFavs(true)
  nextTick(() => {
    const cards = rootEl.value?.querySelectorAll('[data-actor-card]') || []
    const card = [...cards].find((el) => el.getAttribute('data-actor-card') === lastOpenedName)
    const target = card?.querySelector('.av-open') || listSearchEl.value
    if (target) target.focus({ preventScroll: true })
    if (mainScrollEl) mainScrollEl.scrollTop = savedListScrollTop
  })
}

/** 演员作品页的下钻层：系统返回先回演员列表，再退栏目 */
let actorLayerId = null
function actorBack() {
  actorLayerId = null
  backToList()
}
watch(picked, (a) => {
  if (a && !actorLayerId) actorLayerId = pushBackLayer(actorBack)
  else if (!a && actorLayerId) {
    const id = actorLayerId
    actorLayerId = null
    popBackLayer(id)
  }
})

async function loadWorks(reset = false) {
  if (!picked.value) return false
  const seq = ++worksSeq
  const filtered = !!activeTag.value
  // 只有源站标签云里的筛选码才发给源站；没有源站码时在前端按作品标签筛选。
  const serverTag =
    activeTag.value && actorHotTags.value.some((t) => t.code === activeTag.value)
      ? activeTag.value
      : ''
  const target = picked.value
  worksLoading.value = true
  worksError.value = ''
  try {
    const d = await api.actor(
      target.name,
      worksPage.value,
      30,
      serverTag,
      target.jid || target.id || '',
    )
    if (seq !== worksSeq) return true
    const list = d.movies || []
    if (!filtered && Array.isArray(d.hot_tags)) {
      actorHotTags.value = d.hot_tags
    }
    if (reset) {
      works.value = list
    } else {
      const keyOf = (m) => String(m?.number || m?.id || '')
      const seen = new Set(works.value.map(keyOf))
      const extra = list.filter((m) => {
        const k = keyOf(m)
        if (!k || seen.has(k)) return false
        seen.add(k)
        return true
      })
      works.value = works.value.concat(extra)
    }
    worksHasMore.value = !!(d.has_more ?? d.hasMore)
    // 头部总数只认源站「N 部影片」；筛选与翻页都不改写它。
    if (!filtered) {
      const t = Number(d.total || d.total_works || 0)
      if (t > 0) worksTotal.value = t
    }
    if (d.entity) {
      // 档案信息回填。字段名必须归一：接口给 avatar_url，模板读 avatar。
      const ent = d.entity
      const oldJid = String(target.jid || target.id || '').trim()
      const newJid = String(ent.id || oldJid || '').trim()
      picked.value = {
        ...picked.value,
        ...ent,
        jid: newJid,
        name: ent.name || picked.value?.name || '',
        zh: ent.name_zht || picked.value?.zh || '',
        avatar: ent.avatar_url || picked.value?.avatar || '',
      }
      // 老收藏缺少源站 ID：按姓名唯一匹配成功后，顺手把回填到的 ID 存回收藏，
      // 之后直接按 ID 取，避免以后再遇到同名串人。
      if (newJid && !oldJid) {
        const oldName = String(target.name || '').trim()
        const fav = favs.value.find((f) => String(f.name || '').trim() === oldName)
        if (fav) {
          api.favAdd({
            name: fav.name,
            zh: fav.zh || '',
            avatar: fav.avatar || '',
            jid: newJid,
          })
            .then((r) => {
              if (r?.favs) favs.value = r.favs
            })
            .catch(() => {})
        }
      }
    }
    return true
  } catch (e) {
    if (seq !== worksSeq) return true
    worksError.value = e.message
    return false
  } finally {
    if (seq === worksSeq) worksLoading.value = false
  }
}

async function loadMore() {
  if (worksLoading.value || !worksHasMore.value) return
  const next = worksPage.value + 1
  worksPage.value = next
  const ok = await loadWorks(false)
  if (!ok) worksPage.value = next - 1
}

// ---------------- 作品页下滑自动加载 ----------------
// 页面滚动容器是全站共用的 .app-main（参考 DiscoverView 的绑定写法）。
// 只在演员作品页、没有弹层遮挡、且没有失败提示时自动触发；
// 失败后由底部「加载更多」按钮手动重试，避免滚动时反复打接口。
const PAGE_SCROLL_THRESHOLD = 240
let mainScrollEl = null
let mainScrollBound = false
let lastScrollTs = 0

function onMainScroll() {
  if (!mainScrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) return
  lastScrollTs = now
  if (!picked.value || pickOpen.value || pickerOpen.value) return
  if (worksError.value || worksLoading.value || !worksHasMore.value) return
  const remain = mainScrollEl.scrollHeight - mainScrollEl.scrollTop - mainScrollEl.clientHeight
  if (remain < PAGE_SCROLL_THRESHOLD) loadMore()
}

function bindMainScroll() {
  if (mainScrollEl && !mainScrollEl.isConnected) mainScrollEl = null
  if (!mainScrollEl) mainScrollEl = document.querySelector('.app-main')
  if (!mainScrollEl || mainScrollBound) return
  mainScrollBound = true
  lastScrollTs = 0
  mainScrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}

function unbindMainScroll() {
  if (!mainScrollBound) return
  mainScrollBound = false
  if (mainScrollEl) mainScrollEl.removeEventListener('scroll', onMainScroll)
}

onActivated(() => {
  bindMainScroll()
  // 切回栏目时静默刷新收藏列表与海报角标（不动作品列表与滚动位置）
  if (!loading.value && Date.now() - lastFavsAt > 1500) void loadFavs(true)
  ensureNumbers(
    shownWorks.value.map((m) => m.number).filter(Boolean),
    true,
  )
})
onDeactivated(unbindMainScroll)
onUnmounted(() => {
  unbindMainScroll()
  mainScrollEl = null
})

function retryWorks() {
  worksPage.value = 1
  worksError.value = ''
  loadWorks(true)
}

function openFilm(m) {
  if (!m.number) return
  const seed = {}
  if (m.title) seed.title = m.title
  if (m.cover || m.cover_url) seed.cover = m.cover || m.cover_url
  if (m.thumb) seed.thumb = m.thumb
  if (m.date) seed.date = m.date
  if (m.actor) seed.actor = m.actor
  emit('open', { number: m.number, id: m.id || '', seed })
}

/* ---------------- 作品卡片悬浮操作：下载 / 订阅 ---------------- */

const pickOpen = ref(false)
const pickGroup = ref(null)
const pickRowState = ref({})
const pickBusy = ref(false)
const subBusy = ref(false)

function torrentKey(t) {
  if (t?.site_id || t?.torrent_id || t?.download_url) {
    return `pt:${t.site_id || ''}:${t.torrent_id || t.download_url || ''}`
  }
  return `bt:${t?.hash || t?.magnet || t?.title || ''}`
}

/** 下载：和发现/广场页一样，按番号找 BT/PT 种子，弹层让用户挑一个再推送。 */
async function downloadWork(m) {
  const num = String(m?.number || '').trim()
  if (!num || pickBusy.value) return
  pickBusy.value = true
  try {
    const [pt, bt, magnet] = await Promise.allSettled([
      api.detailPt(num),
      api.detailBt(num),
      api.detail(num, '', true),
    ])
    const found = new Map()
    const add = (t) => {
      const k = torrentKey(t || {})
      if (k && !found.has(k)) found.set(k, t)
    }
    for (const t of (pt.value?.items || [])) add({ ...t, _kind: 'pt' })
    for (const t of (bt.value?.items || [])) add({ ...t, _kind: 'bt' })
    const magnets = magnet.value?.data?.magnets || magnet.value?.magnets || []
    for (const x of magnets) {
      add({
        _kind: 'bt',
        hash: x.hash || '',
        magnet: x.magnet || x.link || '',
        size: (Number(x.size_mb) || 0) * 1024 ** 2,
        has_sub: !!x.cnsub,
        hd: !!x.hd,
        resolution: x.resolution || (x.hd ? 'hd' : ''),
        site_name: x.source || '磁力',
        seeders: x.seeders ?? 0,
        title: x.name || num,
      })
    }
    if (!found.size) {
      toast(`${num} 暂时没找到可下载资源`, 'warn', 3200)
      return
    }
    pickGroup.value = { number: num, title: m.title || num, torrents: [...found.values()] }
    pickRowState.value = {}
    pickOpen.value = true
  } catch (e) {
    toast(e.message || '查找资源失败', 'err', 4000)
  } finally {
    pickBusy.value = false
  }
}

async function onPickDownload(t, group) {
  const k = torrentKey(t)
  if (!k || pickRowState.value[k]) return
  pickRowState.value = { ...pickRowState.value, [k]: 'busy' }
  const num = group?.number || ''
  try {
    let r
    if (t?.magnet) {
      r = await api.magnetDownload({
        magnet: t.magnet,
        hash: t.hash || '',
        title: t.title || num,
        number: num,
        size_mb: Math.round((Number(t.size) || 0) / 1024 ** 2),
      })
    } else {
      r = await api.ptSquareDownload({
        site_id: t.site_id,
        torrent_id: t.download_url || t.torrent_id,
        title: t.title || '',
        number: num,
        size: t.size || 0,
      })
    }
    pickRowState.value = { ...pickRowState.value, [k]: 'done' }
    toast(r?.message || `已推送：${num}`, 'ok')
  } catch (e) {
    const next = { ...pickRowState.value }
    delete next[k]
    pickRowState.value = next
    toast(e.message || '推送失败', 'err', 4000)
  }
}

/** 订阅：把这个番号加入订阅，不自动下载。 */
async function subscribeWork(m) {
  const num = String(m?.number || '').trim()
  if (!num || subBusy.value) return
  subBusy.value = true
  try {
    const r = await api.addSub(num)
    void ensureSubBadges(true)
    const sub = r?.sub || r || {}
    toast(`已订阅 ${num}`, 'ok')
    if (sub?.id) {
      api.checkSub(sub.id)
        .then(() => toast(`${num} 已加入订阅`, 'ok'))
        .catch(() => {})
    }
  } catch (e) {
    toast(e.message || '订阅失败', 'err', 4000)
  } finally {
    subBusy.value = false
  }
}
</script>

<template>
  <div class="actors-view">
    <!-- ========== 作品史 ========== -->
    <template v-if="picked">
      <header v-sticky-fallback class="av-head sticky-bar">
        <button class="av-back" type="button" @click="backToList">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
            <path d="M15 5l-7 7 7 7" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          返回
        </button>
        <h1 ref="worksHeadingEl" class="av-wh1" tabindex="-1">作品史</h1>
        <button
          class="av-fav"
          type="button"
          :class="{ 'is-on': isFav(picked) }"
          :disabled="favBusy"
          :aria-pressed="isFav(picked)"
          @click="toggleFav(picked)"
        >
          <span v-if="favBusy" class="spinner spinner-sm" aria-hidden="true" />
          <template v-else>{{ isFav(picked) ? '已收藏' : '收藏' }}</template>
        </button>
      </header>

      <!-- 档案卡 -->
      <section class="profile" aria-label="演员档案">
        <div class="pf-avatar">
          <img
            v-if="avatarSrc(picked)"
            :src="avatarSrc(picked)"
            :alt="picked.name"
            referrerpolicy="no-referrer"
            fetchpriority="high"
            decoding="async"
            @error="onAvatarError(picked)"
          />
          <span v-else class="pf-ph">
            <span aria-hidden="true">{{ displayName(picked).slice(0, 1) }}</span>
            <span class="sr-only">无头像</span>
          </span>
        </div>
        <div class="pf-info">
          <h2 class="pf-name">{{ displayName(picked) }}</h2>
          <p v-if="aliasLine" class="pf-alias">别名：{{ aliasLine }}</p>
          <dl class="pf-kv">
            <div>
              <dt>作品总数</dt>
              <dd>
                <span class="pf-num">{{ worksTotal || '—' }}</span>
                <span v-if="worksTotal" class="pf-unit">部</span>
              </dd>
            </div>
            <div v-if="picked.age">
              <dt>年龄</dt>
              <dd><span class="pf-num">{{ picked.age }}</span><span class="pf-unit">岁</span></dd>
            </div>
            <div v-if="picked.height">
              <dt>身高</dt>
              <dd><span class="pf-num">{{ picked.height }}</span><span class="pf-unit">cm</span></dd>
            </div>
            <div v-if="picked.cup">
              <dt>罩杯</dt>
              <dd><span class="pf-num">{{ picked.cup }}</span></dd>
            </div>
          </dl>
        </div>
        <div v-if="hotTags.length" class="pf-tags" role="group" aria-label="热门题材">
          <span class="pf-tags-label">热门题材</span>
          <button
            v-for="t in hotTags"
            :key="t.code"
            class="pf-tag"
            type="button"
            :class="{ 'is-on': activeTag === t.code }"
            :aria-pressed="activeTag === t.code"
            @click="toggleTag(t.code)"
          >
            {{ t.name }}
          </button>
          <button v-if="activeTag" class="pf-tag pf-tag-clear" type="button" @click="clearTag">
            清除筛选
          </button>
        </div>
      </section>

      <!-- 筛选状态栏 -->
      <div v-if="activeTag" class="filter-state" role="status">
        <span>正在筛选：{{ activeTagName }} · 已显示 {{ shownWorks.length }} 部</span>
        <button class="fs-clear" type="button" @click="clearTag">清除筛选</button>
      </div>

      <!-- 作品区标题行 -->
      <div class="works-head">
        <h2 class="sec-title">{{ activeTag ? '筛选结果' : '代表作品' }}</h2>
        <span class="works-count">{{ activeTag ? `已显示 ${shownWorks.length} 部` : (worksTotal ? `共 ${worksTotal} 部` : `已显示 ${shownWorks.length} 部`) }}</span>
      </div>

      <!-- 作品区状态 -->
      <template v-if="worksLoading && !works.length">
        <p class="av-status" role="status">正在加载作品史…</p>
        <div class="works archive-grid" aria-busy="true" aria-label="正在加载作品史">
          <div v-for="n in 6" :key="n" class="work-skel" aria-hidden="true" />
        </div>
      </template>
      <div v-else-if="!works.length && worksError" class="errbar" role="alert">
        <span>作品史加载失败{{ worksError ? '：' + worksError : '' }}</span>
        <button class="btn btn-ghost av-btn" type="button" @click="retryWorks">重试</button>
      </div>
      <div v-else-if="!shownWorks.length" class="empty">
        <template v-if="activeTag">
          <h2 class="empty-title">没有匹配的作品</h2>
          <p class="empty-desc">当前题材下没有作品，清除筛选可查看全部。</p>
          <button class="btn btn-ghost av-btn" type="button" @click="clearTag">清除筛选</button>
        </template>
        <template v-else>
          <h2 class="empty-title">暂无作品记录</h2>
          <p class="empty-desc">javdb 上没有这位演员的作品记录。</p>
        </template>
      </div>
      <template v-else>
        <div class="works archive-grid">
        <PosterCard
          v-for="(m, i) in shownWorks"
          :key="m.number || m.id"
          tag="div"
          class="work has-acts"
          :movie="m"
          :cover="m.cover || m.cover_url"
          :eager="i < 6"
          :priority="i === 0"
          :show-badges="false"
          :badge-items="posterBadgeItems(m)"
          :promo="posterPromo(m)"
          title-fallback
          :date="m.date || ''"
          :show-duration="false"
          :aria-label="'查看 ' + m.number + ' 详情'"
          @tap="openFilm(m)"
        >
          <!-- 悬浮操作：下载（弹资源选择） / 订阅 -->
          <template #acts>
            <span class="poster-acts">
              <button
                class="poster-act"
                type="button"
                title="下载"
                :aria-label="'下载 ' + m.number"
                @click.stop="downloadWork(m)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                  <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                </svg>
              </button>
              <button
                class="poster-act"
                type="button"
                title="订阅"
                :aria-label="'订阅 ' + m.number"
                @click.stop="subscribeWork(m)"
              >
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                  <path d="M7 4h10v16l-5-3.2L7 20V4z" stroke-linejoin="round" />
                  <path d="M12 8v6m-3-3h6" stroke-linecap="round" />
                </svg>
              </button>
            </span>
          </template>
        </PosterCard>
        </div>

        <div v-if="worksError" class="errbar" role="alert">
          <span>加载更多作品失败{{ worksError ? '：' + worksError : '' }}</span>
          <button class="btn btn-ghost av-btn" type="button" @click="loadMore">重试</button>
        </div>
        <button v-else-if="worksHasMore" class="btn btn-ghost av-more" type="button" :disabled="worksLoading" @click="loadMore">
          <span v-if="worksLoading" class="spinner spinner-sm" aria-hidden="true" />
          {{ worksLoading ? '加载中…' : `加载更多作品（已显示 ${shownWorks.length} 部）` }}
        </button>
      </template>

      <PickDialog
        v-model="pickOpen"
        :group="pickGroup"
        :row-state="pickRowState"
        @download="onPickDownload"
      />
    </template>

    <!-- ========== 收藏列表 ========== -->
    <template v-else>
      <header class="av-page-head">
        <h1 class="av-h1">收藏演员</h1>
        <span v-if="!loading" class="av-count">共 {{ favs.length }} 位</span>
        <button class="btn btn-primary av-btn av-add" type="button" @click="openPicker">添加演员</button>
      </header>

      <div v-if="!loading && !loadError && favs.length" v-sticky-fallback class="av-toolbar sticky-bar">
        <div class="av-field">
          <label class="av-field-label" for="av-q">搜索演员</label>
          <span class="av-input-wrap">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-4-4" stroke-linecap="round" />
            </svg>
            <input
              id="av-q"
              ref="listSearchEl"
              v-model="keyword"
              type="search"
              class="input av-input"
              placeholder="输入日文名或中文名"
              aria-label="搜索演员"
              autocomplete="off"
              enterkeyhint="search"
              @keydown.esc="keyword = ''"
            />
          </span>
        </div>
        <button
          v-if="keyword"
          class="btn btn-ghost av-btn av-clear"
          type="button"
          aria-label="清空搜索"
          @click="keyword = ''"
        >
          清空搜索
        </button>
      </div>

      <div v-if="loading" aria-busy="true">
        <p class="av-status" role="status">正在加载收藏演员…</p>
        <div class="archive-grid">
          <div v-for="n in 8" :key="n" class="av-card av-skel" aria-hidden="true">
            <div class="av-skel-top">
              <span class="av-face" />
              <span class="av-skel-line" />
              <span class="av-skel-line short" />
            </div>
            <span class="av-skel-btn" />
          </div>
        </div>
      </div>

      <div v-else-if="loadError" class="errbar" role="alert">
        <span>收藏列表加载失败{{ loadError ? '：' + loadError : '' }}</span>
        <button class="btn btn-ghost av-btn" type="button" @click="loadFavs()">重试</button>
      </div>

      <div v-else-if="!favs.length" class="empty">
        <h2 class="empty-title">还没有收藏演员</h2>
        <p class="empty-desc">在演员榜挑人，或在影片详情点演员头像收藏。</p>
        <button class="btn btn-primary av-btn" type="button" @click="openPicker">从演员榜挑选</button>
      </div>

      <div v-else-if="!filtered.length" class="empty">
        <h2 class="empty-title">没有匹配的演员</h2>
        <p class="empty-desc">换一个日文名或中文名试试。</p>
        <button class="btn btn-ghost av-btn" type="button" @click="keyword = ''">清空搜索</button>
      </div>
      <ul v-else class="archive-grid">
        <li v-for="a in filtered" :key="a.name" class="av-card" :data-actor-card="a.name">
          <button class="av-open" type="button" :title="displayName(a)" @click="openActor(a)">
            <span class="av-face">
              <img
                v-if="avatarSrc(a)"
                :src="avatarSrc(a)"
                :alt="a.name"
                loading="lazy"
                decoding="async"
                referrerpolicy="no-referrer"
                @error="onAvatarError(a)"
              />
              <span v-else class="av-face-ph">
                <span aria-hidden="true">{{ displayName(a).slice(0, 1) }}</span>
                <span class="sr-only">无头像</span>
              </span>
            </span>
            <span class="av-name">{{ displayName(a) }}</span>
            <span class="av-sub">{{ actorSubline(a) }}</span>
          </button>
          <button
            class="av-cancel"
            type="button"
            :aria-label="`取消收藏 ${displayName(a)}`"
            @click="cancelFav(a)"
          >取消收藏</button>
        </li>
      </ul>
    </template>

    <!-- ========== 挑选弹层（统一 Sheet：返回层 / ESC / 焦点圈定 / 离场动画） ========== -->
    <Sheet v-model="pickerOpen" title="从演员榜挑选">
      <div class="pk">
        <div class="pk-kinds" role="tablist" aria-label="演员分类">
          <button
            v-for="(k, ki) in pickerKinds"
            :id="`pk-tab-${k.k}`"
            :key="k.k"
            :ref="(el) => setPickerTabEl(el, ki)"
            class="pk-kind"
            type="button"
            :class="{ on: pickerKind === k.k }"
            role="tab"
            :aria-selected="pickerKind === k.k"
            aria-controls="pk-panel"
            :tabindex="pickerKind === k.k ? 0 : -1"
            :disabled="pickerLoading"
            @click="switchKind(k.k)"
            @keydown="onPickerTabKey($event, ki)"
          >{{ k.label }}</button>
        </div>

        <div class="pk-search">
          <label class="pk-search-label" for="pk-q">搜索本页演员</label>
          <input
            id="pk-q"
            v-model="pickerQuery"
            class="input pk-q"
            type="search"
            placeholder="输入日文或中文名"
            autocomplete="off"
            enterkeyhint="search"
            @keydown.esc="pickerQuery = ''"
          />
        </div>

        <div
          id="pk-panel"
          class="pk-body"
          role="tabpanel"
          :aria-labelledby="`pk-tab-${pickerKind}`"
        >
          <div v-if="pickerLoading" class="pk-state pk-loading" aria-busy="true">
            <p class="pk-state-text" role="status">正在加载演员榜…</p>
            <div class="pk-grid" aria-hidden="true">
              <div v-for="n in 12" :key="n" class="pk-card pk-skel">
                <span class="av-face" />
                <span class="pk-skel-line" />
                <span class="pk-skel-btn" />
              </div>
            </div>
          </div>
          <div v-else-if="pickerError" class="pk-state" role="alert">
            <p class="pk-state-text">演员榜加载失败{{ pickerError ? '：' + pickerError : '' }}</p>
            <button class="btn btn-ghost av-btn pk-retry" type="button" @click="retryRank">重试</button>
          </div>
          <template v-else>
            <div v-if="pickerAlreadyOwned.length" class="pk-owned">
              已收藏：{{ pickerAlreadyOwned.join('、') }}
            </div>
            <div v-if="!pickerShown.length" class="pk-state">
              <p class="pk-state-text">
                <template v-if="pickerQuery.trim()">本页没有匹配「{{ pickerQuery.trim() }}」的演员，翻页可继续查找。</template>
                <template v-else>这一页的演员都已收藏。</template>
              </p>
            </div>
            <ul v-else class="pk-grid">
              <li v-for="a in pickerShown" :key="a.name" class="pk-card">
                <span class="av-face">
                  <img
                    v-if="avatarSrc(a)"
                    :src="avatarSrc(a)"
                    :alt="a.name"
                    loading="lazy"
                    decoding="async"
                    referrerpolicy="no-referrer"
                    @error="onAvatarError(a)"
                  />
                  <span v-else class="av-face-ph">
                    <span aria-hidden="true">{{ displayName(a).slice(0, 1) }}</span>
                    <span class="sr-only">无头像</span>
                  </span>
                </span>
                <span class="pk-name" :title="displayName(a)">{{ displayName(a) }}</span>
                <button
                  class="pk-add"
                  type="button"
                  :class="{ on: pickerAdded.has(a.name) }"
                  :disabled="pickerAdded.has(a.name)"
                  :aria-label="pickerAdded.has(a.name) ? `已收藏 ${displayName(a)}` : `收藏 ${displayName(a)}`"
                  @click="addFav(a)"
                >{{ pickerAdded.has(a.name) ? '已收藏' : '收藏' }}</button>
              </li>
            </ul>
          </template>
        </div>

        <footer class="pk-foot">
          <button
            class="pk-page"
            type="button"
            :disabled="pickerLoading || pickerPage <= 1"
            aria-label="上一页"
            @click="gotoPage(pickerPage - 1)"
          >上一页</button>
          <span class="pk-page-info">第 {{ pickerPage }} 页 / 共 {{ pickerTotalPages }} 页</span>
          <button
            class="pk-page"
            type="button"
            :disabled="pickerLoading || !pickerHasMore"
            aria-label="下一页"
            @click="gotoPage(pickerPage + 1)"
          >下一页</button>
        </footer>
      </div>
    </Sheet>
  </div>
</template>

<style scoped>
.actors-view {
  --av-face: 64px;
  --pk-face: 64px;
  --pf-av: 64px;
  --pf-pad: 14px;
  --pf-gap: 12px;
  --pf-name-fs: var(--fs-title2);
  --av-card-pad: 10px;
  padding: 12px 16px 32px;
}
@media (min-width: 480px) {
  .actors-view {
    --av-face: 72px;
    --pk-face: 72px;
    --pf-av: 80px;
    --pf-pad: 16px;
    --pf-gap: 16px;
    --pf-name-fs: var(--fs-title1);
    --av-card-pad: 12px;
  }
}
@media (min-width: 1024px) {
  .actors-view {
    --av-face: 84px;
    --pf-av: 96px;
    --pf-pad: 20px;
  }
}

@media (prefers-reduced-motion: no-preference) {
  .av-head,
  .profile,
  .works {
    animation: av-in var(--t-fast) var(--ease-out) both;
  }
  .archive-grid,
  .pk-grid {
    animation: av-in var(--t-view) var(--ease-out) both;
  }
  .av-skel,
  .pk-skel,
  .work-skel {
    animation: av-pulse 1.4s ease-in-out infinite;
  }
}
@keyframes av-in {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes av-pulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.55; }
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: 0;
  margin: -1px;
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  white-space: nowrap;
  border: 0;
}

/* 作品史页头 */
.av-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding-block: 8px;
  margin-bottom: 16px;
}
.av-back {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  flex: none;
  min-height: 36px;
  padding: 0 10px 0 8px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1;
  cursor: pointer;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.av-back svg {
  width: 16px;
  height: 16px;
}
.av-back:hover {
  color: var(--tx-1);
}
.av-wh1 {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-title2);
  font-weight: 600;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.av-fav {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 36px;
  padding: 0 14px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  font-weight: 600;
  line-height: 1;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease);
}
.av-fav.is-on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
}
.av-fav:disabled {
  opacity: 0.6;
}
.av-back:focus-visible,
.av-fav:focus-visible,
.av-btn:focus-visible,
.av-add:focus-visible,
.av-clear:focus-visible,
.av-more:focus-visible,
.pf-tag:focus-visible,
.pf-tag-clear:focus-visible,
.fs-clear:focus-visible,
.pk-kind:focus-visible,
.pk-add:focus-visible,
.pk-page:focus-visible,
.pk-retry:focus-visible {
  outline: 2px solid var(--ac-ring);
  outline-offset: 2px;
}

/* 档案卡 */
.profile {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: var(--pf-gap);
  align-items: start;
  padding: var(--pf-pad);
  margin-bottom: 16px;
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
}
.pf-avatar {
  width: var(--pf-av);
  height: var(--pf-av);
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  border-radius: var(--r-full);
  background: var(--bg-3);
  border: 1px solid var(--bd-2);
}
.pf-avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.pf-ph {
  font-size: var(--fs-title1);
  font-weight: 600;
  color: var(--tx-2);
}
.pf-info {
  min-width: 0;
}
.pf-name {
  margin: 0;
  font-size: var(--pf-name-fs);
  font-weight: 600;
  line-height: 1.3;
  color: var(--tx-1);
  overflow-wrap: anywhere;
}
.pf-alias {
  margin: 4px 0 0;
  font-size: var(--fs-body);
  line-height: 1.5;
  color: var(--tx-2);
  overflow-wrap: anywhere;
}
.pf-kv {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 8px 16px;
  margin: 10px 0 0;
}
.pf-kv > div {
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.pf-kv dt {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.4;
}
.pf-kv dd {
  margin: 0;
  display: flex;
  align-items: baseline;
  gap: 4px;
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  color: var(--tx-1);
}
.pf-num {
  font-size: var(--fs-title3);
  color: var(--tx-1);
}
.pf-unit {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
}
@media (min-width: 1024px) {
  .pf-kv {
    display: flex;
    flex-wrap: wrap;
    gap: 12px 24px;
  }
}
.pf-tags {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
  padding-top: 12px;
  margin-top: 12px;
  border-top: 1px solid var(--bd);
}
.pf-tags-label {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.4;
}
.pf-tag,
.pf-tag-clear {
  position: relative;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  color: var(--tx-2);
  font-size: var(--fs-body);
  font-weight: 500;
  line-height: 1.2;
  white-space: nowrap;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.pf-tag:hover {
  border-color: var(--ac-line);
}
.pf-tag.is-on {
  background: var(--bg-2);
  border-color: var(--verd);
  color: var(--verd);
  font-weight: 600;
}
.pf-tag-clear {
  background: transparent;
  border: 1px solid var(--bd-2);
  color: var(--tx-2);
}
.pf-tag-clear:hover {
  color: var(--tx-1);
}

/* 筛选状态栏 */
.filter-state {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px 12px;
  margin: 0 0 12px;
  padding: 10px 12px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.5;
}
.fs-clear {
  flex: none;
  min-height: 36px;
  padding: 0 12px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1;
  cursor: pointer;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.fs-clear:hover {
  color: var(--tx-1);
}

/* 作品区标题行 */
.works-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 10px;
  margin: 0 0 10px;
}
/* 标题沿用全局 .sec-title，仅去掉外层容器已提供的外边距 */
.works-head .sec-title {
  margin: 0;
}
.works-count {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-2);
}

/* 空态 / 错误条 */
.av-status {
  margin: 10px 0;
  font-size: var(--fs-headline);
  line-height: 1.5;
  color: var(--tx-2);
}
/* 错误条外观沿用全局 .errbar，这里只补演员页特有的按钮布局 */
.errbar {
  flex-wrap: wrap;
}
.errbar .av-btn {
  margin-left: auto;
  flex: none;
}
.av-btn {
  height: auto;
  min-height: 36px;
  padding: 0 14px;
  font-size: var(--fs-subhead);
}
.av-add {
  margin-left: auto;
  font-size: var(--fs-subhead);
}

/* 一级收藏列表 */
.av-page-head {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 10px;
  margin: 0 0 12px;
}
.av-h1 {
  margin: 0 auto 0 0;
  font-size: var(--fs-title1);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1.2;
}
.av-count {
  flex: none;
  font-size: var(--fs-headline);
  color: var(--tx-2);
  white-space: nowrap;
}
.av-toolbar {
  display: flex;
  align-items: flex-end;
  gap: 8px;
  padding-block: 8px;
  margin-block: 0 12px;
}
.av-field {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.av-field-label {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.3;
}
.av-input-wrap {
  position: relative;
  display: flex;
  align-items: center;
  min-width: 0;
}
.av-input-wrap svg {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  width: 16px;
  height: 16px;
  color: var(--tx-2);
  pointer-events: none;
}
/* 与全局 .input 同高度口径（--input-h），仅保留左侧图标让位；演员页文字保持正常字号与主题色 */
.av-input {
  width: 100%;
  height: var(--input-h);
  min-height: 0;
  padding: 0 11px 0 34px;
  font-size: var(--fs-headline);
  color: var(--tx-1);
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  box-sizing: border-box;
}
.av-input::placeholder {
  color: var(--tx-2);
  opacity: 0.75;
}
.av-clear {
  flex: none;
  font-size: var(--fs-subhead);
}

/* 演员卡网格沿用全局 .archive-grid，这里只保留卡片外观 */
.av-card {
  position: relative;
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: var(--av-card-pad);
  padding-bottom: 0;
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
  transition: border-color var(--t-fast) var(--ease);
}
.av-card:hover {
  border-color: var(--bd-2);
}
.av-card:focus-within {
  border-color: var(--verd);
}
.av-open {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  width: 100%;
  min-width: 0;
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  cursor: pointer;
}
.av-open:focus-visible {
  outline: 2px solid var(--ac-ring);
  outline-offset: 2px;
  border-radius: var(--r-m);
}
.av-face {
  width: var(--face, 64px);
  height: var(--face, 64px);
  flex: none;
  display: flex;
  align-items: center;
  justify-content: center;
  overflow: hidden;
  border-radius: var(--r-full);
  background: var(--bg-3);
  border: 1px solid var(--bd-2);
}
.av-open .av-face {
  --face: var(--av-face);
}
.pk-card .av-face {
  --face: var(--pk-face);
}
.av-face img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.av-face-ph {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-size: var(--fs-title1);
  font-weight: 600;
  line-height: 1;
  color: var(--tx-2);
}
.av-name {
  max-width: 100%;
  font-size: var(--fs-body);
  font-weight: 600;
  line-height: 1.35;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.av-sub {
  max-width: 100%;
  font-size: var(--fs-subhead);
  line-height: 1.35;
  color: var(--tx-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.av-cancel {
  display: block;
  width: calc(100% + 2 * var(--av-card-pad));
  margin: 10px calc(-1 * var(--av-card-pad)) 0;
  padding: 0 10px;
  min-height: 36px;
  border: 0;
  border-top: 1px solid var(--bd);
  border-radius: 0;
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1;
  text-align: center;
  cursor: pointer;
  transition: color var(--t-fast) var(--ease);
}
.av-cancel:hover,
.av-cancel:focus-visible {
  color: var(--err-text);
}
.av-cancel:focus-visible {
  outline: 2px solid var(--ac-ring);
  outline-offset: -2px;
}

/* 骨架 */
.av-skel {
  gap: 10px;
  padding-bottom: var(--av-card-pad);
}
.av-skel .av-face {
  --face: var(--av-face);
  background: var(--bg-2);
  border-color: var(--bd);
}
.av-skel-top {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
}
.av-skel-line {
  width: 70%;
  height: 12px;
  border-radius: var(--r-full);
  background: var(--bg-3);
}
.av-skel-line.short {
  width: 46%;
  height: 10px;
}
.av-skel-btn {
  display: block;
  width: 100%;
  height: 36px;
  border-radius: var(--r-m);
  background: var(--bg-3);
}
.work-skel {
  width: 100%;
  aspect-ratio: 377 / 538;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
}
.pk-skel-line {
  width: 70%;
  height: 12px;
  border-radius: var(--r-full);
  background: var(--bg-3);
}
.pk-skel-btn {
  display: block;
  width: 100%;
  height: 36px;
  border-radius: var(--r-m);
  background: var(--bg-3);
}

/* 作品墙（列数用全局 .archive-grid） */
.works {
  margin-top: 0;
}
.work {
  padding: 0;
  min-height: 0;
  min-width: 0;
  text-align: left;
}
.work:active {
  border-color: var(--verd);
}
.av-more {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 8px;
  margin: 18px auto 0;
  min-width: 160px;
  min-height: 36px;
  font-size: var(--fs-subhead);
}

/* 挑选弹层 */
.pk {
  padding-bottom: 4px;
}
.pk-kinds {
  display: flex;
  gap: 8px;
}
.pk-kind {
  flex: 1;
  min-height: 36px;
  padding: 0 8px;
  border: 1px solid var(--bd);
  border-radius: var(--r-full);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  font-weight: 500;
  line-height: 1;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.pk-kind.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
.pk-kind:disabled {
  opacity: 0.5;
}
.pk-search {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 0;
}
.pk-search-label {
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.3;
}
/* 与全局 .input 同口径（统一 --input-h），不再单独放大 */
.pk-q {
  width: 100%;
  height: var(--input-h);
  min-height: 0;
  padding: 0 11px;
  font-size: var(--fs-headline);
  color: var(--tx-1);
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  box-sizing: border-box;
}
.pk-q::placeholder {
  color: var(--tx-2);
  opacity: 0.75;
}
.pk-body {
  padding: 0 0 12px;
}
.pk-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 12px;
  padding: 24px 8px;
  text-align: center;
}
.pk-state-text {
  margin: 0;
  font-size: var(--fs-headline);
  line-height: 1.6;
  color: var(--tx-2);
}
.pk-loading {
  gap: 14px;
}
.pk-owned {
  margin: 0 0 12px;
  padding: 10px 12px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  font-size: var(--fs-headline);
  line-height: 1.5;
  color: var(--tx-2);
}
.pk-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 16px 10px;
  list-style: none;
  padding: 0;
  margin: 0;
}
@media (min-width: 361px) {
  .pk-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
@media (min-width: 480px) {
  .pk-grid {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
}
@media (min-width: 768px) {
  .pk-grid {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }
}
.pk-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  min-width: 0;
}
.pk-skel {
  gap: 8px;
}
.pk-skel .av-face {
  background: var(--bg-2);
  border-color: var(--bd);
}
.pk-name {
  max-width: 100%;
  font-size: var(--fs-headline);
  font-weight: 600;
  line-height: 1.35;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.pk-add {
  width: 100%;
  min-height: 36px;
  padding: 0 8px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-subhead);
  line-height: 1;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.pk-add.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
}
.pk-add:disabled {
  cursor: default;
}
.pk-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 0 0;
  border-top: 1px solid var(--bd);
}
.pk-page {
  flex: none;
  min-height: 44px;
  padding: 0 14px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1;
  cursor: pointer;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.pk-page:disabled {
  opacity: 0.4;
  cursor: default;
}
.pk-page-info {
  flex: 1;
  text-align: center;
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  white-space: nowrap;
}
.pk-retry {
  flex: none;
}

/* 触屏最小点击高度 */
@media (pointer: coarse) {
  .av-btn,
  .av-add,
  .av-clear,
  .av-back,
  .av-fav,
  .av-cancel,
  .fs-clear,
  .av-more,
  .pk-kind,
  .pk-add,
  .pk-page,
  .pk-retry {
    min-height: var(--touch-min);
  }
  /* 热门题材 chip 与全站一致：视觉 32px，命中区用 ::after 扩展 */
  .pf-tag,
  .pf-tag-clear {
    min-height: 0;
  }
  .pf-tag::after,
  .pf-tag-clear::after {
    content: "";
    position: absolute;
    inset: -6px -4px;
  }
}
</style>

