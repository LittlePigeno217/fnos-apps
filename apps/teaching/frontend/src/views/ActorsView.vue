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
import { ref, computed, onMounted, watch, nextTick } from 'vue'
import { api, mediaUrl } from '../api'
import { pushBackLayer, popBackLayer } from '../composables/mobileBack'
import { toast } from '../store'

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

const emit = defineEmits(['open'])

const props = defineProps({
  focus: { type: String, default: '' },
  /** 从详情页点演员时带过来的头像（详情接口的 avatar_url），首帧就用它 */
  focusAvatar: { type: String, default: '' },
})

/** 直接按名字打开某人的作品史（不要求他已被收藏）。 */
function openActorByName(name) {
  const nm = String(name || '').trim()
  if (!nm) return
  // 已在收藏里就带上头像和中文名；否则用详情页传来的头像。
  // 作品史首帧就有脸，不用等接口回来。
  const known = favs.value.find((f) => String(f.name || '').trim() === nm)
  openActor({
    ...(known || {}),
    name: nm,
    zh: known?.zh || '',
    avatar: known?.avatar || props.focusAvatar || '',
  })
}

watch(
  () => props.focus,
  (v) => {
    if (!v) return
    // 推迟一拍：组件刚挂载时 openActor 里的 loadWorks 会和首帧渲染抢，
    // 加上 KeepAlive 的激活时序，直接调用会拿到空列表。
    nextTick(() => openActorByName(v))
  },
  { immediate: true },
)

onMounted(loadFavs)

async function loadFavs() {
  loading.value = true
  loadError.value = ''
  try {
    const d = await api.favs()
    favs.value = d.favs || []
  } catch (e) {
    loadError.value = e.message
  } finally {
    loading.value = false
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
 * mediaUrl() 负责补应用前缀；空串表示「没有头像」，模板走首字占位。
 */
function avatarOf(a) {
  return mediaUrl(a?.avatar || a?.avatar_url || '')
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
    toast(e.message || '演员榜抓取失败，稍后重试', 'err')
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
  await loadWorks(true)
}

function backToList() {
  picked.value = null
  works.value = []
  worksPage.value = 1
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
  if (!picked.value) return
  worksLoading.value = true
  worksError.value = ''
  try {
    const d = await api.actor(picked.value.name, worksPage.value, 30)
    const list = d.movies || []
    if (reset) {
      works.value = list
    } else {
      const seen = new Set(works.value.map((m) => m.number))
      works.value = works.value.concat(list.filter((m) => !seen.has(m.number)))
    }
    worksHasMore.value = !!d.hasMore
    // javdb 不返回总数，total 恒为 null —— 退回「已加载条数」显示
    worksTotal.value = d.total || works.value.length
    if (d.entity) {
      // 档案信息回填。字段名必须归一：接口给 avatar_url，模板读 avatar。
      const ent = d.entity
      picked.value = {
        ...picked.value,
        ...ent,
        name: ent.name || picked.value?.name || '',
        zh: ent.name_zht || picked.value?.zh || '',
        avatar: ent.avatar_url || picked.value?.avatar || '',
      }
    }
  } catch (e) {
    worksError.value = e.message
  } finally {
    worksLoading.value = false
  }
}

async function loadMore() {
  worksPage.value += 1
  await loadWorks(false)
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
</script>

<template>
  <div class="actors-view">
    <!-- ========== 作品史 ========== -->
    <template v-if="picked">
      <header class="av-head">
        <button class="av-back" @click="backToList">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" aria-hidden="true">
            <path d="M15 5l-7 7 7 7" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
          返回
        </button>
        <h2 class="av-title">{{ displayName(picked) }}</h2>
        <button
          class="av-fav"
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
            @error="onAvatarError(picked)"
          />
          <span v-else class="pf-ph">{{ displayName(picked).slice(0, 1) }}</span>
        </div>
        <div class="pf-info">
          <h3 class="pf-name">{{ picked.name }}</h3>
          <p v-if="picked.zh && picked.zh !== picked.name" class="pf-zh">{{ picked.zh }}</p>
          <dl class="pf-kv">
            <div><dt>作品</dt><dd>{{ worksTotal || works.length }}</dd></div>
            <div v-if="picked.age"><dt>年龄</dt><dd>{{ picked.age }}</dd></div>
            <div v-if="picked.height"><dt>身高</dt><dd>{{ picked.height }}cm</dd></div>
            <div v-if="picked.cup"><dt>罩杯</dt><dd>{{ picked.cup }}</dd></div>
          </dl>
        </div>
      </div>

      <!-- 作品列表 -->
      <div v-if="worksLoading && !works.length" class="loading-row">
        <span class="spinner"></span><span>正在抓取作品史…</span>
      </div>
      <div v-else-if="worksError" class="errbar">
        <span>{{ worksError }}</span>
        <button class="btn btn-sm btn-ghost" @click="loadWorks(true)">重试</button>
      </div>
      <div v-else-if="!works.length" class="empty">
        <p class="empty-title">没有作品记录</p>
        <p class="empty-desc">javdb 上没有这位演员的作品，或站点暂时不可达。</p>
      </div>
      <div v-else class="works">
        <button
          v-for="m in works"
          :key="m.number || m.id"
          class="work"
          type="button"
          @click="openFilm(m)"
        >
          <span class="wk-cover">
            <img
              v-if="m.cover || m.cover_url"
              :src="mediaUrl(m.cover || m.cover_url)"
              :alt="m.number"
              loading="lazy"
              referrerpolicy="no-referrer"
            />
            <span v-else class="wk-ph">{{ (m.number || '?').slice(0, 3) }}</span>

            <span v-if="m.cnsub" class="wk-badge">中字</span>

            <span class="wk-foot">
              <span class="wk-title clamp-2">{{ m.title || m.number }}</span>
              <span class="wk-num-row">
                <span class="wk-num">{{ m.number }}</span>
                <span v-if="m.date" class="wk-date">{{ m.date }}</span>
              </span>
            </span>
            </span>
            </button>
            </div>

      <button v-if="worksHasMore" class="btn btn-ghost av-more" :disabled="worksLoading" @click="loadMore">
        <span v-if="worksLoading" class="spinner spinner-sm" />
        {{ worksLoading ? '加载中…' : `加载更多（已显示 ${works.length}）` }}
      </button>
    </template>

    <!-- ========== 收藏列表 ========== -->
    <template v-else>
      <div v-if="loading" class="loading-row">
        <span class="spinner"></span><span>正在加载…</span>
      </div>

      <div v-else-if="loadError" class="errbar">
        <span>{{ loadError }}</span>
        <button class="btn btn-sm btn-ghost" @click="loadFavs">重试</button>
      </div>

      <div v-else-if="!favs.length" class="empty">
        <p class="empty-title">还没有收藏演员</p>
        <p class="empty-desc">
          收藏后可以在演员榜里挑人，也能从影片详情的演员头像直接收藏。
        </p>
        <button class="btn btn-primary" @click="openPicker">从演员榜挑选</button>
      </div>

      <template v-else>
        <div class="av-toolbar">
          <label class="av-search">
            <span class="sr-only">搜索演员</span>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-4-4" stroke-linecap="round" />
            </svg>
            <input v-model="keyword" type="search" class="input" placeholder="搜索演员" enterkeyhint="search" />
          </label>
          <span class="av-count">{{ favs.length }} 位</span>
          <button class="btn btn-sm btn-ghost" @click="openPicker">添加演员</button>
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

    <!-- ========== 挑选弹窗 ========== -->
    <Teleport to="body">
      <div v-if="pickerOpen" class="pk-mask" @click.self="pickerOpen = false">
        <div class="pk" role="dialog" aria-modal="true" aria-label="从演员榜挑选">
          <header class="pk-head">
            <h3 class="pk-title">从演员榜挑选</h3>
            <button class="pk-close" @click="pickerOpen = false">关闭</button>
          </header>

          <div class="pk-kinds" role="tablist" aria-label="演员分类">
            <button
              v-for="k in pickerKinds"
              :key="k.k"
              class="pk-kind"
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

          <div class="pk-body scroll-y">
            <div v-if="pickerLoading" class="loading-row">
              <span class="spinner"></span><span>正在抓取演员榜…</span>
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
                    referrerpolicy="no-referrer"
                    @error="onAvatarError(a)"
                  />
                  <span v-else class="av-face-ph">{{ displayName(a).slice(0, 1) }}</span>
                </span>
                <span class="av-name">{{ displayName(a) }}</span>
                <button
                  class="pk-add"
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
              :disabled="pickerLoading || pickerPage <= 1"
              aria-label="上一页"
              @click="gotoPage(pickerPage - 1)"
            >上一页</button>
            <span class="pk-page-info">第 {{ pickerPage }} 页<template v-if="pickerTotalPages > pickerPage"> / 共 {{ pickerTotalPages }} 页</template></span>
            <button
              class="pk-page"
              :disabled="pickerLoading || !pickerHasMore"
              aria-label="下一页"
              @click="gotoPage(pickerPage + 1)"
            >下一页</button>
          </footer>
        </div>
      </div>
    </Teleport>
  </div>
</template>

<style scoped>
.actors-view {
  padding: 12px 16px 32px;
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
}
.av-fav.is-on {
  border-color: rgba(227, 179, 65, 0.5);
  background: var(--ac-dim);
  color: var(--verd);
}
.av-fav:disabled {
  opacity: 0.6;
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
  font-size: 1.9rem;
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

/* ---------- 收藏列表 ---------- */
/* 吸顶工具栏：搜索框居中占满，右侧计数 + 添加按钮 */
.av-toolbar {
  position: sticky;
  top: 0;
  z-index: var(--z-sticky);
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 -16px 12px;
  padding: 8px 16px;
  background: var(--glass-1);
  backdrop-filter: saturate(140%) blur(16px);
  -webkit-backdrop-filter: saturate(140%) blur(16px);
  border-bottom: 1px solid var(--bd);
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
  height: 34px;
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
  font-size: 1.4rem;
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
  transition: opacity var(--t-fast), color var(--t-fast);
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

/* ---------- 作品网格 ---------- */
.works {
  display: grid;
  gap: 14px 10px; /* 与广场海报网格同款（行 14 / 列 10） */
  grid-template-columns: repeat(auto-fill, minmax(126px, 1fr));
}
.work {
  display: flex;
  flex-direction: column;
  min-width: 0;
  padding: 0;
  min-height: 0;
  text-align: left;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  overflow: hidden;
}
.work:active {
  border-color: var(--verd);
}
.wk-cover {
  position: relative;
  display: block;
  width: 100%;
  aspect-ratio: 377 / 538;
  overflow: hidden;
  background: var(--bg-3);
}
.wk-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  /* 贴右：取封套展开图的右半边（封面） */
  object-position: 100% 50%;
  display: block;
}
.wk-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
.wk-badge {
  position: absolute;
  top: 5px;
  left: 5px;
  padding: 1px 5px;
  font-size: 10px;
  font-weight: 600;
  border-radius: var(--r-s);
  background: var(--verd);
  color: var(--ink);
}
.wk-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 24px 7px 6px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  background: linear-gradient(to top, rgba(6, 8, 10, 0.94) 30%, transparent);
}
/* 融合式标题：白字压在海报渐变上（与广场/发现海报同语言） */
.wk-foot .wk-title {
  font-size: var(--fs-caption1);
  line-height: 1.35;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
}
.wk-num-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.wk-date {
  font-family: var(--font-code);
  font-size: 10px;
  color: rgba(255, 255, 255, 0.75);
  font-variant-numeric: tabular-nums;
}
.wk-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: #fff;
  letter-spacing: 0.02em;
}
.wk-title {
  font-size: var(--fs-caption1);
  line-height: 1.4;
  color: var(--tx-2);
}

.av-more {
  display: flex;
  margin: 18px auto 0;
  min-width: 160px;
}

/* ---------- 挑选弹窗 ---------- */
.pk-mask {
  position: fixed;
  inset: 0;
  z-index: var(--z-popup);
  background: rgba(6, 8, 10, 0.66);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.pk {
  width: 100%;
  max-width: 900px;
  max-height: 88dvh;
  display: flex;
  flex-direction: column;
  background: var(--bg-1);
  border: 1px solid var(--bd-2);
  border-radius: var(--r-l);
  overflow: hidden;
  box-shadow: var(--sh-3);
}
.pk-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 13px 16px;
  border-bottom: 1px solid var(--bd);
  flex: none;
}
.pk-title {
  font-size: var(--fs-headline);
  font-weight: 600;
}
.pk-close {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  font-size: var(--fs-footnote);
  color: var(--tx-2);
}
.pk-kinds {
  display: flex;
  gap: 8px; /* 触控目标间距 ≥8px */
  padding: 0 16px;
  flex: none;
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
  transition: color var(--t-fast), border-color var(--t-fast), background var(--t-fast);
}
.pk-kind.on {
  background: var(--ac-dim);
  border-color: rgba(227, 179, 65, 0.5);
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
  padding: 12px 16px;
  flex: none;
}
.pk-body {
  flex: 1;
  min-height: 0;
  padding: 0 16px 16px;
  overflow-y: auto;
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
/* 加号按钮尺寸恒定，内容只放图标 —— 状态靠颜色区分，宽度永不随状态变化 */
.pk-add {
  margin-top: 1px;
  width: 26px;
  height: 26px;
  min-width: 26px;
  min-height: 26px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid rgba(227, 179, 65, 0.6);
  background: transparent;
  color: var(--verd);
  font-size: 14px;
  line-height: 1;
}
.pk-add.on {
  background: var(--verd);
  border-color: var(--verd);
  color: var(--ink);
  cursor: default;
}
.pk-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 10px 16px;
  border-top: 1px solid var(--bd);
  flex: none;
}
.pk-page {
  min-height: 32px;
  padding: 0 12px;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-s);
  font-size: var(--fs-footnote);
  color: var(--tx-2);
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
  .actors-view {
    padding: 12px 16px 32px; /* 与全站统一（勿清零左右） */
  }
  .av-grid {
    grid-template-columns: repeat(auto-fill, minmax(108px, 1fr));
  }
  .works {
    gap: 22px 14px; /* 桌面档与广场同款 */
    grid-template-columns: repeat(auto-fill, minmax(138px, 1fr));
  }
  .pk {
    max-height: 90dvh;
  }
  .pk-grid {
    grid-template-columns: repeat(8, minmax(0, 1fr));
  }
}

@media (max-width: 420px) {
  .av-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
  .works {
    grid-template-columns: repeat(auto-fill, minmax(104px, 1fr));
  }
}

@media (max-width: 360px) {
  .pk-grid {
    grid-template-columns: repeat(3, minmax(0, 1fr));
  }
}
</style>
