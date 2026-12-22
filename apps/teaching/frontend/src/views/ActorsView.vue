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
import { toast } from '../store'
import { syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import Sheet from '../components/Sheet.vue'
import PickDialog from '../components/PickDialog.vue'
import PosterCard from '../components/PosterCard.vue'
import { ensureNumbers } from '../composables/useLibraryBadges'
import { ensureSubBadges } from '../composables/useSubBadges'

// ---------------- 收藏列表 ----------------
const favs = ref([])
const loading = ref(true)
const loadError = ref('')
const keyword = ref('')

// ---------------- 挑选弹窗 ----------------
const pickerOpen = ref(false)
const pickerLoading = ref(false)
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
  await loadRank(1)
}

async function loadRank(page = 1) {
  pickerLoading.value = true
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
    toast(e.message || '演员榜刷新失败，稍后重试', 'err')
    pickerRows.value = []
  } finally {
    pickerLoading.value = false
  }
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
 * 某演员是否已收藏。
 * 按 name 比对 —— 后端收藏主键就是 javdb 原名（不是中文名），
 * 中文名会变、也可能为空，拿它做 key 会漏判。
 */
function isFav(a) {
  const key = String(a?.name || '').trim()
  if (!key) return false
  return favs.value.some((f) => String(f.name || '').trim() === key)
}

async function toggleFav(a) {
  const key = String(a?.name || '').trim()
  if (!key || favBusy.value) return

  favBusy.value = true
  try {
    if (isFav(a)) {
      const d = await api.favDel(key)
      favs.value = d.favs || []
      toast(`已取消收藏 ${displayName(a)}`, 'ok')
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

// ---------------- 作品史 ----------------

async function openActor(a) {
  picked.value = a
  worksPage.value = 1
  works.value = []
  worksHasMore.value = false
  worksError.value = ''
  activeTag.value = ''
  actorHotTags.value = []
  worksTotal.value = 0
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
      <header class="av-head">
        <button class="av-back" type="button" @click="backToList">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
            <path d="M15 5l-7 7 7 7" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          返回
        </button>
        <h2 class="av-title">{{ displayName(picked) }}</h2>
        <button
          class="av-fav"
          type="button"
          :class="{ 'is-on': isFav(picked) }"
          :disabled="favBusy"
          :aria-pressed="isFav(picked)"
          @click="toggleFav(picked)"
        >
          <span v-if="favBusy" class="spinner spinner-sm" />
          <template v-else>{{ isFav(picked) ? '已收藏' : '收藏' }}</template>
        </button>
      </header>

      <!-- 档案卡 -->
      <div class="profile">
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
          <span v-else class="pf-ph">{{ displayName(picked).slice(0, 1) }}</span>
        </div>
        <div class="pf-info">
          <h3 class="pf-name">{{ picked.name }}</h3>
          <p v-if="picked.zh && picked.zh !== picked.name" class="pf-zh">{{ picked.zh }}</p>
          <dl class="pf-kv">
            <div><dt>作品</dt><dd>{{ worksTotal || '—' }}</dd></div>
            <div v-if="picked.age"><dt>年龄</dt><dd>{{ picked.age }}</dd></div>
            <div v-if="picked.height"><dt>身高</dt><dd>{{ picked.height }}cm</dd></div>
            <div v-if="picked.cup"><dt>罩杯</dt><dd>{{ picked.cup }}</dd></div>
          </dl>
        </div>
        <div v-if="hotTags.length" class="pf-tags" aria-label="热门题材">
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
          <button v-if="activeTag" class="pf-tag-clear" type="button" @click="clearTag">
            清除筛选
          </button>
        </div>
      </div>

      <!-- 作品列表 -->
      <div v-if="activeTag" class="filter-note">
        正在筛选：{{ activeTagName }} · 已显示 {{ shownWorks.length }} 部
      </div>
      <div v-if="worksLoading && !works.length" class="loading-row">
        <span class="spinner"></span><span>正在加载作品史…</span>
      </div>
      <div v-else-if="worksError" class="errbar">
        <span>{{ worksError }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="retryWorks">重试</button>
      </div>
      <div v-else-if="!shownWorks.length" class="empty">
        <p class="empty-title">{{ activeTag ? '没有匹配的作品' : '没有作品记录' }}</p>
        <p class="empty-desc">
          {{ activeTag ? '换个标签，或点「清除筛选」看全部。' : 'javdb 上没有这位演员的作品，或站点暂时不可达。' }}
        </p>
      </div>
      <div v-else class="works archive-grid">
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

      <PickDialog
        v-model="pickOpen"
        :group="pickGroup"
        :row-state="pickRowState"
        @download="onPickDownload"
      />

      <button v-if="worksHasMore" class="btn btn-ghost av-more" type="button" :disabled="worksLoading" @click="loadMore">
        <span v-if="worksLoading" class="spinner spinner-sm" />
        {{ worksLoading ? '加载中…' : `加载更多（已显示 ${shownWorks.length}）` }}
      </button>
    </template>

    <!-- ========== 收藏列表 ========== -->
    <template v-else>
      <div v-if="loading" class="loading-row">
        <span class="spinner"></span><span>正在加载…</span>
      </div>

      <div v-else-if="loadError" class="errbar">
        <span>{{ loadError }}</span>
        <button class="btn btn-sm btn-ghost" type="button" @click="loadFavs">重试</button>
      </div>

      <div v-else-if="!favs.length" class="empty">
        <p class="empty-title">还没有收藏演员</p>
        <p class="empty-desc">
          收藏后可以在演员榜里挑人，也能从影片详情的演员头像直接收藏。
        </p>
        <button class="btn btn-primary" type="button" @click="openPicker">从演员榜挑选</button>
      </div>

      <template v-else>
        <div class="av-toolbar sticky-bar">
          <label class="av-search">
            <span class="sr-only">搜索演员</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-4-4" stroke-linecap="round" />
            </svg>
            <input v-model="keyword" type="search" class="input" placeholder="搜索演员" enterkeyhint="search" />
          </label>
          <span class="av-count">{{ favs.length }} 位</span>
          <button class="btn btn-sm btn-ghost" type="button" @click="openPicker">添加演员</button>
        </div>

        <div v-if="!filtered.length" class="empty">
          <p class="empty-title">没有匹配的演员</p>
          <p class="empty-desc">试试日文原名，或清空搜索词看全部 {{ favs.length }} 位。</p>
        </div>
        <ul v-else class="av-grid">
          <li v-for="a in filtered" :key="a.name" class="av-card">
            <button class="av-hit" type="button" @click="openActor(a)">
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
                <span v-else class="av-face-ph">{{ displayName(a).slice(0, 1) }}</span>
              </span>
              <span class="av-name">{{ displayName(a) }}</span>
            </button>
            <button
              class="av-del"
              type="button"
              :aria-label="`取消收藏 ${displayName(a)}`"
              @click="removeFav(a)"
            >
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" aria-hidden="true">
                <path d="M6 6l12 12M18 6L6 18" stroke-linecap="round" />
              </svg>
            </button>
          </li>
        </ul>
      </template>
    </template>

    <!-- ========== 挑选弹层（统一 Sheet：返回层 / ESC / 焦点圈定 / 离场动画） ========== -->
    <Sheet v-model="pickerOpen" title="从演员榜挑选">
      <div class="pk">
        <div class="pk-kinds" role="tablist" aria-label="演员分类">
          <button
            v-for="k in pickerKinds"
            :key="k.k"
            class="pk-kind"
            type="button"
            :class="{ on: pickerKind === k.k }"
            role="tab"
            :aria-selected="pickerKind === k.k"
            :disabled="pickerLoading"
            @click="switchKind(k.k)"
          >{{ k.label }}</button>
        </div>

        <div class="pk-search">
          <label class="sr-only" for="pk-q">搜索演员名</label>
          <input
            id="pk-q"
            v-model="pickerQuery"
            class="input"
            type="search"
            placeholder="搜索演员名（日文 / 中文）"
            autocomplete="off"
            enterkeyhint="search"
          />
        </div>

        <div class="pk-body">
          <div v-if="pickerLoading" class="loading-row">
            <span class="spinner"></span><span>正在加载演员榜…</span>
          </div>
          <template v-else-if="!pickerShown.length">
            <p v-if="pickerAlreadyOwned.length" class="pk-note">
              「{{ pickerQuery }}」已收藏：{{ pickerAlreadyOwned.join('、') }}
            </p>
            <p v-else-if="pickerQuery" class="pk-note">没有匹配「{{ pickerQuery }}」的演员</p>
            <p v-else class="pk-note">演员榜里的人都已收藏。</p>
          </template>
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
                <span v-else class="av-face-ph">{{ displayName(a).slice(0, 1) }}</span>
              </span>
              <span class="av-name">{{ displayName(a) }}</span>
              <button
                class="pk-add"
                type="button"
                :class="{ on: pickerAdded.has(a.name) }"
                :disabled="pickerAdded.has(a.name)"
                :aria-label="pickerAdded.has(a.name) ? `已收藏 ${displayName(a)}` : `收藏 ${displayName(a)}`"
                @click="addFav(a)"
              >
                {{ pickerAdded.has(a.name) ? '✓' : '+' }}
              </button>
            </li>
          </ul>
        </div>

        <footer class="pk-foot">
          <button
            class="pk-page"
            type="button"
            :disabled="pickerLoading || pickerPage <= 1"
            aria-label="上一页"
            @click="gotoPage(pickerPage - 1)"
          >上一页</button>
          <span class="pk-page-info">第 {{ pickerPage }} 页<template v-if="pickerTotalPages > pickerPage"> / 共 {{ pickerTotalPages }} 页</template></span>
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
  padding: 12px 16px 32px;
}
@media (prefers-reduced-motion: no-preference) {
  .av-head,
  .profile,
  .works {
    animation: av-in var(--t-fast) var(--ease-out) both;
  }
  .av-grid,
  .pk-grid {
    animation: av-in var(--t-view) var(--ease-out) both;
  }
}
@keyframes av-in {
  from { opacity: 0; transform: translateY(8px); }
  to { opacity: 1; transform: translateY(0); }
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

/* ---------- 作品史头部 ---------- */
.av-head {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-bottom: 16px;
}
.av-back {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  min-height: 36px;
  padding: 0 10px 0 6px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  flex: none;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease);
}
.av-back svg {
  width: 16px;
  height: 16px;
}
.av-title {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-headline);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.av-fav {
  flex: none;
  min-height: 36px;
  padding: 0 14px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  font-weight: 600;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease);
}
.av-fav.is-on {
  border-color: var(--ac-line);
  background: var(--ac-dim);
  color: var(--verd);
}
.av-fav:disabled {
  opacity: 0.6;
}
@media (pointer: coarse) {
  /* 视觉高度保持 36px，命中区用伪元素扩到 44px */
  .av-back,
  .av-fav {
    position: relative;
  }
  .av-back::after,
  .av-fav::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

/* ---------- 档案卡 ---------- */
.profile {
  display: flex;
  gap: 16px;
  align-items: center;
  padding: 16px;
  margin-bottom: 20px;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
}
.pf-avatar {
  width: 84px;
  height: 84px;
  flex: none;
  border-radius: 50%;
  overflow: hidden;
  background: var(--bg-3);
  border: 1px solid var(--bd);
  display: flex;
  align-items: center;
  justify-content: center;
}
.pf-avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.pf-ph {
  font-size: var(--fs-title1);
  color: var(--tx-3);
}
.pf-info {
  min-width: 0;
}
.pf-name {
  font-size: var(--fs-title3);
  font-weight: 600;
}
.pf-zh {
  margin-top: 2px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}
.pf-kv {
  display: flex;
  flex-wrap: wrap;
  gap: 6px 16px;
  margin: 10px 0 0;
}
.pf-kv div {
  display: flex;
  align-items: baseline;
  gap: 5px;
}
.pf-kv dt {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.pf-kv dd {
  margin: 0;
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-footnote);
  color: var(--tx-2);
}
.pf-tags {
  display: flex;
  flex-wrap: wrap;
  justify-content: flex-end;
  gap: 6px;
  margin-left: auto;
  max-width: 52%;
}
.pf-tag,
.pf-tag-clear {
  position: relative;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-height: 24px;
  padding: 0 9px;
  border: 0;
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: var(--fs-caption2);
  line-height: 1;
  white-space: nowrap;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.pf-tag::before {
  content: '';
  width: 4px;
  height: 4px;
  flex: none;
  border-radius: 50%;
  background: var(--tx-4);
  transition: background var(--t-fast) var(--ease);
}
.pf-tag:hover,
.pf-tag.is-on {
  background: var(--ac-dim);
  color: var(--verd);
}
.pf-tag.is-on {
  box-shadow: inset 0 0 0 1px var(--ac-line);
}
.pf-tag.is-on::before,
.pf-tag:hover::before {
  background: var(--verd);
}
.pf-tag-clear {
  color: var(--tx-3);
  background: transparent;
  border: 1px solid var(--bd);
}
.filter-note {
  margin: 0 0 12px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}
@media (max-width: 767px) {
  .profile {
    flex-wrap: wrap;
  }
  .pf-tags {
    flex: 1 1 100%;
    max-width: 100%;
    margin-left: 0;
    flex-wrap: nowrap;
    justify-content: flex-start;
    overflow-x: auto;
    padding-bottom: 2px;
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
    mask-image: linear-gradient(to right, #000 calc(100% - 18px), transparent 100%);
  }
  .pf-tag,
  .pf-tag-clear {
    flex: none;
  }
}
@media (pointer: coarse) {
  /* 题材标签视觉 24px 不变：容器上下留隐形余量，伪元素把命中区扩到 44px */
  .pf-tags {
    padding-block: 10px;
    margin-block: -10px;
  }
  .pf-tag::after,
  .pf-tag-clear::after {
    content: '';
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
}

/* ---------- 收藏列表 ---------- */
/* 吸顶工具栏：位置/安全区/通栏留白/玻璃底由全局 .sticky-bar 提供，这里只管内部排版 */
.av-toolbar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-block: 0 12px;
  padding-block: 8px;
}
.av-search {
  flex: 1;
  min-width: 0;
  position: relative;
  display: flex;
  align-items: center;
  margin: 0;
}
.av-search svg {
  position: absolute;
  left: 11px;
  top: 50%;
  transform: translateY(-50%);
  width: 15px;
  height: 15px;
  color: var(--tx-4);
  pointer-events: none;
}
.av-search .input {
  width: 100%;
  padding-left: 33px;
}
.av-count {
  flex: none;
  font-family: var(--font-code);
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  white-space: nowrap;
}

.av-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(96px, 1fr));
  gap: 16px 12px;
  list-style: none;
  padding: 0;
  margin: 0;
}
.av-card {
  position: relative;
  min-width: 0;
}
.av-hit {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 7px;
  width: 100%;
  padding: 0;
  min-height: 0;
  text-align: center;
}
.av-face {
  width: 100%;
  aspect-ratio: 1;
  border-radius: 50%;
  overflow: hidden;
  background: var(--bg-2);
  border: 1px solid var(--bd);
  display: flex;
  align-items: center;
  justify-content: center;
}
.av-face img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.av-face-ph {
  font-size: var(--fs-title2);
  color: var(--tx-3);
}
.av-name {
  font-size: var(--fs-caption1);
  line-height: 1.35;
  color: var(--tx-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  max-width: 100%;
}

/* 取消收藏：默认隐藏，聚焦/悬停/触摸设备上常显 */
.av-del {
  position: absolute;
  top: -3px;
  right: -3px;
  width: 24px;
  height: 24px;
  min-height: 24px;
  border-radius: 50%;
  background: var(--bg-3);
  border: 1px solid var(--bd-2);
  color: var(--tx-3);
  opacity: 0;
  transition: opacity var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
/* 舒适型：视觉保持小叉，触屏命中区扩到 44px */
@media (pointer: coarse) {
  .av-del::after {
    content: '';
    position: absolute;
    top: 50%;
    left: 50%;
    width: 44px;
    height: 44px;
    transform: translate(-50%, -50%);
  }
}
.av-del svg {
  width: 12px;
  height: 12px;
}
.av-card:hover .av-del,
.av-del:focus-visible {
  opacity: 1;
}
@media (hover: none) {
  .av-del {
    opacity: 1;
  }
}
.av-del:hover {
  color: var(--err);
  border-color: rgba(206, 95, 102, 0.5);
}

/* ---------- 作品网格（列数/间距统一用全局 .archive-grid） ---------- */
.works {
  /* 列数断点见 app.css .archive-grid */
}
/* 卡片/封面/占位/浮层/操作键外观由 components/PosterCard.vue + poster.css 提供 */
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
  margin: 18px auto 0;
  min-width: 160px;
}

/* ---------- 挑选弹层内容（外框/遮罩/动能由 Sheet 统一提供） ---------- */
.pk {
  padding-bottom: 4px;
}
.pk-kinds {
  display: flex;
  gap: 8px; /* 触控目标间距 ≥8px */
}
.pk-kind {
  flex: 1;
  min-height: 32px;
  padding: 0 8px;
  border: 1px solid var(--bd);
  border-radius: var(--r-full); /* 胶囊 */
  font-size: var(--fs-caption1);
  font-weight: 500;
  color: var(--tx-3);
  background: transparent;
  transition: color var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    background var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
@media (prefers-reduced-motion: no-preference) {
  .pk-kind:active:not(:disabled) {
    transform: scale(0.96);
  }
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
/* 舒适型：触屏命中区 44px */
@media (pointer: coarse) {
  .pk-kind {
    min-height: 44px;
    box-sizing: border-box;
  }
}
.pk-search {
  padding: 12px 0;
}
.pk-body {
  padding: 0 0 12px;
}
.pk-note {
  padding: 20px 0;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  line-height: 1.6;
}
.pk-grid {
  display: grid;
  /* minmax(0,1fr)：1fr 的隐含下限是 min-content，子项会撑破列宽 */
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 16px 10px;
  list-style: none;
  padding: 0;
  margin: 0;
}
.pk-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 5px;
  min-width: 0;
}
/* 加号按钮尺寸恒定，内容只放图标 —— 状态靠颜色区分，宽度永不随状态变化；
   默认是普通动作（中性描边），已收藏的选中态才用金色强调 */
.pk-add {
  margin-top: 1px;
  width: 32px;
  height: 32px;
  min-width: 32px;
  min-height: 32px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid var(--bd-2);
  background: transparent;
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
  cursor: default;
}
@media (pointer: coarse) {
  .pk-add {
    width: var(--touch-min);
    height: var(--touch-min);
    min-width: var(--touch-min);
    min-height: var(--touch-min);
  }
}
.pk-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 0 0;
  border-top: 1px solid var(--bd);
}
.pk-page {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  font-size: var(--fs-footnote);
  color: var(--tx-2);
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    opacity var(--t-fast) var(--ease);
}
.pk-page:disabled {
  opacity: 0.4;
}
.pk-page-info {
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}

/* ---------- 响应式 ---------- */
@media (min-width: 768px) {
  .av-grid {
    grid-template-columns: repeat(auto-fill, minmax(108px, 1fr));
  }
  .pk-grid {
    grid-template-columns: repeat(6, minmax(0, 1fr));
  }
}

@media (max-width: 420px) {
  .av-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}

@media (max-width: 359px) {
  .pk-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
