<script setup>
/**
 * 我的演员 — 收藏的演员列表 + 作品史。
 *
 * 照原插件 frontend/src/components/views/ActorsView.vue 的**行为**实现：
 *
 * | 原插件 | 这里 |
 * | --- | --- |
 * | 空态「还没有收藏演员」+「➕ 从演员榜挑选」 | 同 |
 * | 非空：工具条「共 n 位」+「➕ 添加演员」，网格卡片 | 同 |
 * | 点卡片 → 同一视图内换成作品史（不是弹窗） | 同，顶部「← 返回」 |
 * | 挑选弹窗：抓演员榜，已收藏的标「✓ 已收藏」 | 同 |
 * | 加收藏成功 toast「已收藏」 | 同 |
 * | 作品史服务端分页，加载更多 | 同 |
 *
 * 数据源：
 *   GET    /api/favs         收藏列表（不是演员榜！）
 *   POST   /api/favs         收藏
 *   DELETE /api/favs?name=   取消收藏
 *   GET    /api/actors       演员榜（挑选弹窗用）
 *   GET    /api/actor?name=&page=  作品史
 *
 * ⚠️ 关键区别（原插件踩过的坑）：
 *    「演员榜」是外面有哪些人，「收藏」是我选了哪些人。
 *    两者数据源不同，之前我们错把榜当收藏，所以「我的演员」显示了 94 个没收藏过的人。
 */
import { ref, computed, onMounted, watch, nextTick } from 'vue'
import { api, mediaUrl } from '../api'
import { toast } from '../store'

// ---------------- 收藏列表 ----------------
const favs = ref([])
const loading = ref(true)
const keyword = ref('')

// ---------------- 挑选弹窗 ----------------
const pickerOpen = ref(false)
const pickerLoading = ref(false)
const pickerRows = ref([])        // 打开时的快照（过滤掉已收藏）
const pickerAdded = ref(new Set()) // 弹窗内已加的，就地翻成「已收藏」
const pickerQuery = ref('')        // 搜索词（本地过滤，不发请求）

/**
 * 搜索后的展示列表。
 *
 * 纯前端过滤：榜一次抓回来就是整页（94 人），本地筛零延迟、不耗 javdb 额度。
 * 同时匹配日文原名、中文名、以及 javdb 的 id —— 用户可能记得任何一个。
 * 大小写不敏感（英文名常见 Kawakita / kawakita 两种输入）。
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
 *
 * 为什么需要这个：弹窗只列「还没收藏的人」（pickerRows 已过滤掉已收藏）。
 * 用户搜一个已收藏的人 → 结果 0 → 显示「没有匹配」，会以为搜索坏了。
 * 实测就是这么被误会的（搜「桃」找不到桃園怜奈，因为她早就在收藏里）。
 * 现在单独提示「已在收藏中」，把话说明白。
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
const worksPage = ref(1)
const worksHasMore = ref(false)
const worksTotal = ref(0)

const emit = defineEmits(['open'])

/**
 * 从别处（详情页点演员）跳进来时要直接打开的人。
 *
 * 照原插件 Console.vue::openActorFromDetail 的行为：
 *   actorFocus = name → section = 'actors'
 * 然后 ActorsView 的 watch(focusActor) 调 openActor(name)，
 * 直接把这一视图换成该演员的作品史（不是停在列表让人再点一次）。
 */
const props = defineProps({
  focus: { type: String, default: '' },
})

/** 直接按名字打开某人的作品史（不要求他已被收藏）。 */
function openActorByName(name) {
  const nm = String(name || '').trim()
  if (!nm) return
  openActor({ name: nm, zh: '', avatar: '' })
}

watch(
  () => props.focus,
  (v) => {
    if (!v) return
    // 详情页点进来的：直接进作品史。
    //
    // 用 nextTick 而不是立即调用：这个 watch 是 immediate 的，
    // 组件刚挂载时 openActor 里的 loadWorks 会和首帧渲染抢，
    // 加上 KeepAlive 的激活时序，直接调用会拿到空列表。
    // 原插件靠 `:key="actors:nonce"` 强制重建组件绕开这个问题，
    // 我们这里推迟一拍就够。
    nextTick(() => openActorByName(v))
  },
  { immediate: true },
)

onMounted(loadFavs)

async function loadFavs() {
  loading.value = true
  try {
    const d = await api.favs()
    favs.value = d.favs || []
  } catch (e) {
    toast(e.message, 'err')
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

// ---------------- 挑选弹窗 ----------------

async function openPicker() {
  pickerOpen.value = true
  pickerAdded.value = new Set()
  pickerQuery.value = ''
  if (pickerRows.value.length) return // 有缓存直接用
  await loadRank()
}

async function loadRank() {
  pickerLoading.value = true
  try {
    const d = await api.actors()
    const rank = d.actors || []
    // 过滤已收藏（照原插件：paint 时过滤一次）
    const owned = new Set(favs.value.map((f) => f.name))
    pickerRows.value = rank.filter((a) => !owned.has(a.name))
  } catch (e) {
    toast(e.message, 'err')
    pickerRows.value = []
  } finally {
    pickerLoading.value = false
  }
}

async function addFav(a) {
  if (pickerAdded.value.has(a.name)) return
  try {
    const d = await api.favAdd({
      name: a.name,
      zh: a.zh || '',
      avatar: a.avatar || '',
    })
    favs.value = d.favs || favs.value
    pickerAdded.value.add(a.name)
    toast(`已收藏 ${displayName(a)}`, 'ok')
  } catch (e) {
    toast(e.message || '收藏失败', 'err')
  }
}

// ---------------- 作品史页的收藏按钮 ----------------

/** 收藏请求进行中（禁用按钮防连点） */
const favBusy = ref(false)

/**
 * 某演员是否已收藏。
 *
 * 按 name 比对 —— 后端的收藏主键就是 javdb 原名（不是中文名），
 * 中文名会变、也可能为空，拿它做 key 会漏判。
 */
function isFav(a) {
  const key = String(a?.name || '').trim()
  if (!key) return false
  return favs.value.some((f) => String(f.name || '').trim() === key)
}

/**
 * 收藏 / 取消收藏当前演员。
 *
 * 收藏时把已拿到的档案字段一并提交（zh / avatar），
 * 免得后端再查一次演员榜回填中文名 —— 数据就在手上。
 */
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
        avatar: a.avatar || '',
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
    // 从挑选快照里恢复该演员（取消收藏后榜里应该又能看到）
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
  await loadWorks(true)
}

function backToList() {
  picked.value = null
  works.value = []
  worksPage.value = 1
}

async function loadWorks(reset = false) {
  if (!picked.value) return
  worksLoading.value = true
  try {
    const d = await api.actor(picked.value.name, worksPage.value, 30)
    const list = d.movies || []
    if (reset) {
      works.value = list
    } else {
      // 按番号去重后追加
      const seen = new Set(works.value.map((m) => m.number))
      works.value = works.value.concat(list.filter((m) => !seen.has(m.number)))
    }
    worksHasMore.value = !!d.hasMore
    // javdb-cli 不返回总数，total 恒为 null —— 退回「已加载条数」显示，
    // 不要显示成 0 或 undefined
    worksTotal.value = d.total || works.value.length
    if (d.entity) {
      // 档案信息回填（中文名、作品数、头像）
      //
      // ⚠️ 字段名要归一：接口给的是 avatar_url，视图模板读的是 picked.avatar。
      //    不归一的话，从列表点进来有头像（favs 里叫 avatar），
      //    从详情页跳进来就没有（entity 里叫 avatar_url）—— 正是之前的现象。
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
    toast(e.message, 'err')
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
  // ⚠️ 2026-12-08 带首帧种子：卡片上现成的封面/标题/日期，
  // 详情接口回来前抽屉不会只剩一个番号（照原插件 detailSeed.ts）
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
    <!-- ========== 作品史（同一视图内切换，不弹窗） ========== -->
    <template v-if="picked">
      <header class="av-head">
        <button class="back" @click="backToList">← 返回</button>
        <h2 class="av-title">{{ displayName(picked) }}</h2>
        <!--
          收藏按钮 —— 从影片详情点演员头像进来时，这里是最自然的收藏入口
          （用户找不到「我的演员」里那个挑选弹窗）。
          已收藏显示 ✓，再点取消；请求中禁用防连点。
        -->
        <button
          class="fav-toggle"
          :class="{ 'is-on': isFav(picked) }"
          :disabled="favBusy"
          :title="isFav(picked) ? '取消收藏' : '收藏演员'"
          @click="toggleFav(picked)"
        >
          <span v-if="favBusy" class="fav-spin" />
          <template v-else>{{ isFav(picked) ? '✓ 已收藏' : '＋ 收藏' }}</template>
        </button>
      </header>

      <!-- 档案卡 -->
      <div class="profile">
        <div class="pf-avatar">
          <img v-if="picked.avatar" :src="mediaUrl(picked.avatar)" :alt="picked.name" referrerpolicy="no-referrer" />
          <span v-else class="pf-ph">{{ displayName(picked).slice(0, 1) }}</span>
        </div>
        <div class="pf-info">
          <div class="pf-name">
            {{ picked.name }}
            <span v-if="picked.zh && picked.zh !== picked.name" class="pf-zh">{{ picked.zh }}</span>
          </div>
          <div class="pf-kv">
            <span>作品 {{ worksTotal || works.length }}</span>
            <span v-if="picked.age">{{ picked.age }} 岁</span>
            <span v-if="picked.height">{{ picked.height }}cm</span>
            <span v-if="picked.cup">{{ picked.cup }} 罩杯</span>
          </div>
        </div>
      </div>

      <!-- 作品列表 —— 网格卡片，和广场页 pt-grid 同一套布局 -->
      <div v-if="worksLoading && !works.length" class="hint">正在抓取作品史…</div>
      <div v-else-if="!works.length" class="hint">这个演员没有作品记录</div>
      <div v-else class="works">
        <button
          v-for="m in works"
          :key="m.number || m.id"
          class="work"
          @click="openFilm(m)"
        >
          <!-- 封面：竖版海报比例，和广场页 .pt-cover 一致 -->
          <div class="wk-cover">
            <img
              v-if="m.cover || m.cover_url"
              :src="mediaUrl(m.cover || m.cover_url)"
              :alt="m.number"
              loading="lazy"
              referrerpolicy="no-referrer"
            />
            <span v-else class="wk-ph">{{ (m.number || '?').slice(0, 3) }}</span>

            <!-- 左上徽标：中字 -->
            <span v-if="m.cnsub" class="wk-badge">中字</span>

            <!-- 底部渐变：番号压在图上，和广场页一致 -->
            <div class="wk-foot">
              <span class="wk-num">{{ m.number }}</span>
            </div>
          </div>

          <!-- 图下信息：标题 + 日期/磁力 -->
          <div class="wk-body">
            <div class="wk-title clamp-2">{{ m.title || m.number }}</div>
            <div class="wk-meta">
              <span v-if="m.date" class="wk-date">{{ m.date }}</span>
              <span class="wk-mag">🧲 {{ m.magnets || 0 }}</span>
            </div>
          </div>
        </button>
      </div>

      <!-- 加载更多：放在网格外面，横跨整行 -->
      <button v-if="worksHasMore" class="more" :disabled="worksLoading" @click="loadMore">
        {{ worksLoading ? '加载中…' : `加载更多（已显示 ${works.length}）` }}
      </button>
    </template>

    <!-- ========== 收藏列表 ========== -->
    <template v-else>
      <!-- 空态 -->
      <div v-if="loading" class="hint">正在加载…</div>
      <div v-else-if="!favs.length" class="empty">
        <div class="empty-icon">👤</div>
        <p>还没有收藏演员</p>
        <button class="btn-add" @click="openPicker">➕ 从演员榜挑选</button>
      </div>

      <!-- 非空 -->
      <template v-else>
        <div class="toolbar">
          <span class="count">共 {{ favs.length }} 位</span>
          <button class="btn-add-sm" @click="openPicker">➕ 添加演员</button>
        </div>

        <input v-model="keyword" class="search" type="search" placeholder="搜索演员" />

        <div v-if="!filtered.length" class="hint">没有匹配的演员</div>
        <div v-else class="grid">
          <div v-for="a in filtered" :key="a.name" class="card" @click="openActor(a)">
            <div class="c-avatar">
              <img v-if="a.avatar" :src="mediaUrl(a.avatar)" :alt="a.name" loading="lazy" />
              <span v-else class="c-ph">{{ displayName(a).slice(0, 1) }}</span>
            </div>
            <div class="c-name">{{ displayName(a) }}</div>
            <button class="c-del" @click.stop="removeFav(a)" title="取消收藏">✕</button>
          </div>
        </div>
      </template>
    </template>

    <!-- ========== 挑选弹窗 ========== -->
    <div v-if="pickerOpen" class="picker-mask" @click.self="pickerOpen = false">
      <div class="picker">
        <header class="pk-head">
          <h3>从演员榜挑选</h3>
          <button class="pk-close" @click="pickerOpen = false">关闭</button>
        </header>

        <!--
          搜索框 —— 在已抓到的演员榜里本地过滤，不发请求。
          榜是整页抓回来的（94 人），本地过滤即时生效且不耗 javdb 额度。
          支持日文原名 + 中文名 + 假名，大小写不敏感。
        -->
        <div class="pk-search">
          <input
            v-model="pickerQuery"
            class="pk-input"
            type="search"
            placeholder="搜索演员名（日文 / 中文）"
            autocomplete="off"
            enterkeyhint="search"
          />
          <button
            v-if="pickerQuery"
            class="pk-clear"
            aria-label="清空搜索"
            @click="pickerQuery = ''"
          >✕</button>
        </div>

        <div v-if="pickerLoading" class="hint">正在抓取演员榜…</div>
        <template v-else-if="!pickerShown.length">
          <!-- 搜到了但那人已在收藏里：说清楚，别让人以为搜索坏了 -->
          <div v-if="pickerAlreadyOwned.length" class="hint">
            「{{ pickerQuery }}」已收藏：{{ pickerAlreadyOwned.join('、') }}
          </div>
          <div v-else-if="pickerQuery" class="hint">没有匹配「{{ pickerQuery }}」的演员</div>
          <div v-else class="hint">演员榜里的人都已收藏。</div>
        </template>
        <div v-else class="pk-grid">
          <div v-for="a in pickerShown" :key="a.name" class="pk-card">
            <div class="c-avatar">
              <img v-if="a.avatar" :src="mediaUrl(a.avatar)" :alt="a.name" loading="lazy" />
              <span v-else class="c-ph">{{ displayName(a).slice(0, 1) }}</span>
            </div>
            <div class="c-name">{{ displayName(a) }}</div>
            <!--
              按钮尺寸恒定 28×28，内容只放图标 —— 状态靠颜色区分。
              之前放「✓ 已收藏」四个字会把列宽撑破，手机上横向溢出要左右滑。
            -->
            <button
              class="pk-add"
              :class="{ on: pickerAdded.has(a.name) }"
              :disabled="pickerAdded.has(a.name)"
              :aria-label="pickerAdded.has(a.name) ? `已收藏 ${displayName(a)}` : `收藏 ${displayName(a)}`"
              :title="pickerAdded.has(a.name) ? '已收藏' : '收藏'"
              @click="addFav(a)"
            >
              {{ pickerAdded.has(a.name) ? '✓' : '＋' }}
            </button>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>
.actors-view {
  padding-bottom: 80px;
}

/* ---------- 头部 ---------- */
.av-head {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 8px 16px 12px;
}
.back {
  background: none;
  border: 0;
  color: var(--blue, #0a84ff);
  font-size: 0.94rem;
  padding: 6px 0;
  cursor: pointer;
}
.av-title {
  flex: 1;
  min-width: 0;
  font-size: 1.06rem;
  font-weight: 600;
  margin: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* 收藏按钮：44pt 触控高（iOS HIG），右对齐，不随标题挤压 */
.fav-toggle {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  min-width: 82px;
  min-height: 32px;
  padding: 0 12px;
  border-radius: 16px;
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-2);
  font-size: 0.82rem;
  font-weight: 500;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background 0.15s, color 0.15s, border-color 0.15s;
}
.fav-toggle.is-on {
  background: rgba(10, 132, 255, 0.16);
  border-color: rgba(10, 132, 255, 0.5);
  color: var(--blue, #0a84ff);
}
.fav-toggle:disabled {
  opacity: 0.6;
  cursor: default;
}
.fav-spin {
  width: 12px;
  height: 12px;
  border: 2px solid currentColor;
  border-top-color: transparent;
  border-radius: 50%;
  animation: fav-rotate 0.7s linear infinite;
}
@keyframes fav-rotate {
  to {
    transform: rotate(360deg);
  }
}

/* ---------- 空态 ---------- */
.empty {
  text-align: center;
  padding: 60px 24px;
}
.empty-icon {
  font-size: 3rem;
  opacity: 0.3;
  margin-bottom: 12px;
}
.empty p {
  color: var(--text-2, #8e8e93);
  margin: 0 0 20px;
  font-size: 0.94rem;
}
.btn-add {
  background: var(--blue, #0a84ff);
  color: #fff;
  border: 0;
  border-radius: 10px;
  padding: 11px 22px;
  font-size: 0.94rem;
  font-weight: 500;
  min-height: 44px;
  cursor: pointer;
}

/* ---------- 工具条 ---------- */
.toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 4px 16px 10px;
}
.count {
  font-size: 0.82rem;
  color: var(--text-2, #8e8e93);
}
.btn-add-sm {
  background: var(--blue, #0a84ff);
  color: #fff;
  border: 0;
  border-radius: 8px;
  padding: 7px 14px;
  font-size: 0.82rem;
  min-height: 32px;
  cursor: pointer;
}
.search {
  display: block;
  width: calc(100% - 32px);
  margin: 0 16px 14px;
  padding: 9px 12px;
  border-radius: 10px;
  border: 1px solid var(--line, #2c2c2e);
  background: var(--bg-2, #1c1c1e);
  color: inherit;
  font-size: 0.88rem;
}

/* ---------- 网格 ---------- */
.grid {
  display: grid;
  /* 同 .pk-grid：minmax(0,1fr) 才真正等分，1fr 会被子项 min-content 撑破 */
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px 10px;
  padding: 0 16px;
}
.card {
  position: relative;
  text-align: center;
  min-width: 0;
  cursor: pointer;
}
.c-avatar {
  width: 100%;
  aspect-ratio: 1;
  border-radius: 50%;
  overflow: hidden;
  background: var(--bg-2, #1c1c1e);
  display: flex;
  align-items: center;
  justify-content: center;
}
.c-avatar img {
  width: 100%;
  height: 100%;
  object-fit: cover;
}
.c-ph {
  font-size: 1.4rem;
  color: var(--text-2, #8e8e93);
}
.c-name {
  margin-top: 6px;
  font-size: 0.72rem;
  line-height: 1.3;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.c-del {
  position: absolute;
  top: -2px;
  right: -2px;
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 0;
  background: rgba(255, 69, 58, 0.9);
  color: #fff;
  font-size: 11px;
  line-height: 1;
  cursor: pointer;
  opacity: 0;
  transition: opacity 0.15s;
}
.card:hover .c-del {
  opacity: 1;
}

/* ---------- 档案卡 ---------- */
.profile {
  display: flex;
  gap: 14px;
  padding: 0 16px 16px;
  align-items: center;
}
.pf-avatar {
  width: 76px;
  height: 76px;
  flex: none;
  border-radius: 50%;
  overflow: hidden;
  background: var(--bg-2, #1c1c1e);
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
  font-size: 1.8rem;
  color: var(--text-2, #8e8e93);
}
.pf-name {
  font-size: 0.94rem;
  font-weight: 600;
}
.pf-zh {
  font-weight: 400;
  color: var(--text-2, #8e8e93);
  margin-left: 6px;
  font-size: 0.86rem;
}
.pf-kv {
  display: flex;
  gap: 10px;
  margin-top: 6px;
  font-size: 0.75rem;
  color: var(--text-2, #8e8e93);
  flex-wrap: wrap;
}

/* ---------- 作品：网格卡片（照抄广场页 pt-grid / pt-card / pt-cover） ---------- */
.works {
  padding: 0 16px;
  display: grid;
  gap: 14px;
  /* 与广场页 .pt-grid 完全一致 */
  grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
}

.work {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  cursor: pointer;
  border: 1px solid var(--line, rgba(255, 255, 255, 0.1));
  border-radius: 10px;
  background: var(--bg-2, #1c1c1e);
  padding: 0;
  text-align: left;
  color: inherit;
  transition: transform 0.12s ease;
}
.work:active {
  transform: scale(0.98);
}

/* 封面：竖版海报比例（与广场页 .pt-cover 一致）
 * ⚠️ 2026-12-12 严格对齐原插件：377/538 + cover + 贴右裁切。
 * 图源是 dmm xxxpl.jpg 的 DVD 封套展开图（左封底 | 4px 折痕 | 右封面），
 * 贴右裁切取右半边封面；居中会切在折痕上，看到「半张封底 + 半张封面」。 */
.wk-cover {
  position: relative;
  width: 100%;
  aspect-ratio: 377 / 538;
  overflow: hidden;
  background: var(--bg-3, #2c2c2e);
  display: flex;
  align-items: center;
  justify-content: center;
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
  font-size: 0.7rem;
  color: var(--text-2, #8e8e93);
}

/* 中字徽标 */
.wk-badge {
  position: absolute;
  top: 6px;
  left: 6px;
  padding: 2px 6px;
  font-size: 10px;
  font-weight: 600;
  border-radius: 4px;
  background: rgba(48, 209, 88, 0.92);
  color: #fff;
}

/* 底部渐变 + 番号（与广场页一致） */
.wk-foot {
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  padding: 16px 7px 7px;
  background: linear-gradient(to top, rgba(0, 0, 0, 0.82), transparent);
  display: flex;
  align-items: flex-end;
  justify-content: space-between;
}
.wk-num {
  font-size: 0.72rem;
  font-weight: 600;
  color: #fff;
  letter-spacing: 0.02em;
}

/* 图下信息区 */
.wk-body {
  padding: 7px 8px 8px;
}
.wk-title {
  font-size: 0.72rem;
  line-height: 1.35;
  color: var(--tx-1, #fff);
  /* 两行截断 */
  overflow: hidden;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
}
.wk-meta {
  display: flex;
  gap: 8px;
  margin-top: 5px;
  font-size: 0.68rem;
  color: var(--text-2, #8e8e93);
  align-items: center;
}
.wk-date {
  color: var(--text-2, #8e8e93);
}
.wk-mag {
  color: var(--blue, #0a84ff);
}

.more {
  display: block;
  width: calc(100% - 32px);
  margin: 16px auto;
  padding: 11px;
  background: var(--bg-2, #1c1c1e);
  border: 1px solid var(--line, #2c2c2e);
  border-radius: 10px;
  color: var(--blue, #0a84ff);
  font-size: 0.86rem;
  min-height: 44px;
  cursor: pointer;
}

.hint {
  text-align: center;
  padding: 40px 24px;
  color: var(--text-2, #8e8e93);
  font-size: 0.86rem;
}

/* ---------- 挑选弹窗 ---------- */
.picker-mask {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.6);
  z-index: var(--z-popup, 400);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 20px;
}
.picker {
  background: var(--bg-1, #000);
  border-radius: 14px;
  width: 100%;
  max-width: 420px;
  max-height: 78vh;
  display: flex;
  flex-direction: column;
  overflow: hidden;
}
.pk-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px;
  border-bottom: 1px solid var(--line, #2c2c2e);
  flex: none;
}
.pk-head h3 {
  margin: 0;
  font-size: 0.94rem;
  font-weight: 600;
}
.pk-close {
  background: none;
  border: 0;
  color: var(--blue, #0a84ff);
  font-size: 0.86rem;
  cursor: pointer;
  padding: 4px;
}
.pk-grid {
  display: grid;
  /*
   * 1fr 的隐含下限是 min-content，子项有固定宽度时会把列撑破 → 弹窗横向溢出。
   * minmax(0, 1fr) 强制列宽可压缩到 0，才真正等分。
   * 另加 overflow-x: hidden 兜底，任何子项都不许把容器顶宽。
   */
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px 10px;
  padding: 16px;
  overflow-y: auto;
  overflow-x: hidden;
}
.pk-card {
  text-align: center;
  position: relative;
  /* 允许收缩，避免内部固定宽度元素撑破网格列 */
  min-width: 0;
}
/*
 * 加号按钮。
 *
 * ⚠️ 两个坑，先后踩过：
 *   1. 原来 `width:26px; height:26px; border-radius:50%` —— 未收藏是正圆，
 *      点完内容变成「✓ 已收藏」四个字，宽度被撑到 ~70px、高度还是 26px，
 *      50% 圆角就渲染成**椭圆**。
 *   2. 改成 `min-width:92px` 胶囊后形状是平了，但网格是 `repeat(4, 1fr)`，
 *      390 宽屏每列只有 ~78px，92px 硬撑破了列宽 → 整个弹窗横向溢出，
 *      手机上必须左右滑动才看得全。
 *
 * 现在的做法：**尺寸恒定 28×28 正圆，内容只用图标**。
 * 收藏状态靠背景色区分（未收藏蓝描边 / 已收藏绿实心），不靠文字，
 * 所以宽度永远不随状态变化，也不会撑破 4 列网格。
 */
.pk-add {
  margin: 4px auto 0;
  /*
   * 必须给 flex + align-self:center。
   * .pk-card 是普通块，但父级 .pk-grid 是 grid → 按钮作为 grid item
   * 会被 stretch 拉满整行高度（实测 h:44 而 w:28，成了竖椭圆）。
   * align-self 让它回到内容高度，配合固定 w/h 才是正圆。
   */
  align-self: center;
  flex: none;
  width: 28px;
  height: 28px;
  min-width: 28px;
  min-height: 28px;
  padding: 0;
  border-radius: 50%;
  border: 1px solid var(--blue, #0a84ff);
  background: transparent;
  color: var(--blue, #0a84ff);
  font-size: 14px;
  line-height: 1;
  display: flex;
  align-items: center;
  justify-content: center;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.pk-add.on {
  background: var(--green, #30d158);
  border-color: var(--green, #30d158);
  color: #fff;
  cursor: default;
}

@media (min-width: 768px) {
  .grid,
  .pk-grid {
    grid-template-columns: repeat(8, 1fr);
  }
}
</style>
