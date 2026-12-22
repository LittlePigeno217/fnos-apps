<script setup>
/**
 * 应用根组件。
 *
 * 导航结构随窗口宽度变化（同一份 DOM，纯 CSS 切换）：
 *   <768px    底部索引条
 *   768–1023  左侧图标栏
 *   ≥1024     左侧索引栏（品牌 + 两字标签）
 *
 * ⚠️ 导航必须是 .app-body 的唯一兄弟节点，且排在它前面 ——
 *    桌面 row 布局下，三个平级节点会被当成三列，内容区被挤没。
 */
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import { store, bootstrap, toasts, toast, isErrorToast } from './store'
import { handleBackNavigation, pushBackLayer, popBackLayer } from './composables/mobileBack'
import { openTagSearch } from './composables/tagIntent'
import { api, setToken, apiUrl, setUnauthorizedHandler } from './api'
import DiscoverView from './views/DiscoverView.vue'
import PtSquareView from './views/PtSquareView.vue'
import SearchView from './views/SearchView.vue'
import DownloadsView from './views/DownloadsView.vue'
import SettingsView from './views/SettingsView.vue'
import ActorsView from './views/ActorsView.vue'
import SubsView from './views/SubsView.vue'
import DetailSheet from './components/DetailSheet.vue'
import ConfirmHost from './components/ConfirmHost.vue'
import TabIcon from './components/TabIcon.vue'
import UpdateNotesDialog from './components/UpdateNotesDialog.vue'

const tab = ref('settings')
/** 从详情点演员后，待演员页消费的名字（ActorsView 的 focus prop） */
const focusActor = ref('')
/**
 * 详情里点演员：先关掉详情抽屉，再切到「演员」栏并定位到那个人。
 * 照原插件 closeAll() + openActor(name) 的行为。
 */
function onOpenActor(actor) {
  const name = String(actor?.name || '').trim()
  const jid = String(actor?.id || actor?.jid || '').trim()
  // 详情页的演员对象自带 avatar_url / id：记下来，演员页首帧就能画头像并按源站 ID 取作品
  if (name) lastActor.value = { name, avatar: String(actor?.avatar_url || ''), jid }
  detailOpen.value = false
  switchTab('actors')
  if (name) focusActor.value = name
}

/** 最近一次从详情点进来的演员（首帧头像用） */
const lastActor = ref(null)

/** 当前 Tab 对应的视图组件（配合 KeepAlive 使用）。 */
const currentView = computed(() => {
  switch (tab.value) {
    case 'discover':
      return DiscoverView
    case 'ptsquare':
      return PtSquareView
    case 'actors':
      return ActorsView
    case 'search':
      return SearchView
    case 'subs':
      return SubsView
    case 'downloads':
      return DownloadsView
    case 'settings':
      return SettingsView
    default:
      return DiscoverView
  }
})
const detailOpen = ref(false)
const detailMovie = ref({})
const detailRef = ref(null)
/** 详情抽屉压的系统返回层 id；由 watch 统一压栈/出栈 */
let detailLayerId = null

/**
 * 详情打开时压一层返回：系统返回先关抽屉，不会把底层栏目跳走。
 * 抽屉内部还有灯箱，handleBack() 会先关灯箱。
 */
watch(detailOpen, (open) => {
  if (open) {
    detailLayerId = pushBackLayer(() => detailRef.value?.handleBack?.())
  } else if (detailLayerId) {
    popBackLayer(detailLayerId)
    detailLayerId = null
  }
})

/**
 * 系统返回到无 hash 的历史项时，回默认栏目而不是停在原地。
 */
function tabBack() {
  const k = tabFromHash() || 'settings'
  if (!location.hash || location.hash === '#/') {
    history.replaceState(null, '', '#settings')
  }
  if (k !== tab.value) switchTab(k)
}

const TABS = [
  { k: 'discover', label: '发现' },
  { k: 'search', label: '搜索' },
  { k: 'actors', label: '演员' },
  { k: 'ptsquare', label: '广场' },
  { k: 'subs', label: '订阅' },
  { k: 'downloads', label: '下载' },
  { k: 'settings', label: '设置' },
]

/** 栏目切换动画：短暂把视图类挂上，等定时器复位即淡入 */
const viewSwapping = ref(false)

const currentViewLabel = computed(
  () => TABS.find((t) => t.k === tab.value)?.label || '教材管理',
)

/* 登录 */
const loginToken = ref('')
const loginBusy = ref(false)
const loginErr = ref('')

// 运行中任意接口返回 401（会话失效/令牌被更换）→ 清令牌并退回登录页，
// 而不是留在主界面反复报错。
setUnauthorizedHandler(() => {
  store.authFailed = true
  store.booted = false
  store.authed = false
})

async function doLogin() {
  const t = loginToken.value.trim()
  if (!t) {
    loginErr.value = '请输入访问令牌'
    return
  }

  loginBusy.value = true
  loginErr.value = ''

  try {
    // 校验走专用端点：只带 Bearer，不带 X-Teaching-UI（否则后端会按免令牌放行，
    // 任意非空令牌都能通过，令牌校验形同虚设）。
    const r = await fetch(apiUrl('/auth/verify'), {
      headers: { Authorization: `Bearer ${t}` },
    })
    if (r.status === 401) {
      loginErr.value = '令牌无效，请检查后重试'
      return
    }
    let d = null
    try {
      d = await r.json()
    } catch {
      loginErr.value = `登录失败（HTTP ${r.status}）`
      return
    }
    if (!d || d.ok === false) {
      loginErr.value = d?.error?.message || '登录失败，请稍后重试'
      return
    }
    setToken(t)
    store.authFailed = false
    store.authed = true
    await bootstrap(true)
  } catch (e) {
    loginErr.value = e.message || '网络错误，请检查与 NAS 的连接'
  } finally {
    loginBusy.value = false
  }
}

/* 详情页点题材标签：关掉详情，去发现页按这个题材搜 */
function onOpenTag(tag) {
  detailOpen.value = false
  openTagSearch(tag)
  switchTab('discover')
}

/* 详情 */
/**
 * 打开详情抽屉。
 *
 * 各视图传进来的形状不统一（广场/演员传 { number, id, seed }，
 * 发现/搜索传整个影片对象）。这里统一兜一次：卡片上现成的
 * title/cover/date/actor 直接当首帧种子，详情接口 5~6 秒期间
 * 抽屉不会只剩一个番号。
 */
function openDetail(movie) {
  const m = movie || {}
  let seed = m.seed

  if (!seed) {
    seed = {}
    if (m.title) seed.title = m.title
    if (m.title_zh) seed.title_zh = m.title_zh
    if (m.cover) seed.cover = m.cover
    else if (m.cover_url) seed.cover = m.cover_url
    else if (m.thumb) seed.cover = m.thumb
    if (m.thumb) seed.thumb = m.thumb
    if (m.date) seed.date = m.date
    if (m.actor) seed.actor = m.actor
    if (m.lib) seed.lib = m.lib
    if (!Object.keys(seed).length) seed = null
  }

  detailMovie.value = { ...m, seed }
  detailOpen.value = true
}

/*
 * 切换 Tab：记住每个栏目各自的滚动位置，不是一律回顶部。
 * KeepAlive 只保留组件实例，滚动容器的 scrollTop 会丢，必须自己存取。
 */
const mainEl = ref(null)

/** 深链：用 hash（网关 /app/teaching/ 前缀下不能改 path），支持直接访问/刷新；
 *  栏目切换只 replaceState 当前记录（不往返回栈压条目），否则飞牛/系统返回要逐栏退完才能关页。 */
function tabFromHash() {
  const k = location.hash.replace(/^#\/?/, '').split('?')[0]
  return TABS.some((t) => t.k === k) ? k : ''
}
/* ---------- 前端热更新：切回应用 / 切页签时比对服务端 UI 指纹，变了就自动刷新 ---------- */
let uiHashBase = ''

async function checkUiUpdate() {
  try {
    const d = await api.uiVersion()
    const h = d && d.hash ? String(d.hash) : ''
    if (!h) return
    if (!uiHashBase) {
      uiHashBase = h
      return
    }
    if (h !== uiHashBase) window.location.reload()
  } catch {
    /* 网络/鉴权失败忽略：下次切回或切页签再试 */
  }
}

function onVisibilityChange() {
  if (document.visibilityState === 'visible') void checkUiUpdate()
}
function onWindowFocus() {
  void checkUiUpdate()
}

function switchTab(k) {
  if (tab.value === k) return
  tab.value = k
  if (location.hash !== '#' + k) history.replaceState(null, '', '#' + k)
  // 点页签切换后一律回顶（不再记住/恢复各栏目滚动位置）
  nextTick(() => {
    if (mainEl.value) mainEl.value.scrollTop = 0
    window.scrollTo(0, 0)
  })
  // 切页签时顺手比对一下前端包指纹：服务端已更新则自动刷新页面
  void checkUiUpdate()
  // 栏目切换的短暂过渡：用定时器摘掉类，不依赖 rAF。
  // 先摘类再下一拍挂上，快速连点多个 Tab 也能重新触发入场动画。
  const seq = ++swapSeq
  if (swapTimer) {
    clearTimeout(swapTimer)
    swapTimer = null
  }
  viewSwapping.value = false
  nextTick(() => {
    if (seq !== swapSeq) return
    viewSwapping.value = true
    swapTimer = setTimeout(() => {
      viewSwapping.value = false
      swapTimer = null
    }, 200)
  })
}
let swapTimer = null
let swapSeq = 0
function onPopState() {
  // 有弹层时先逐层退弹层；没有弹层才按 hash 切栏目
  handleBackNavigation(tabBack)
}

/* ---------- 更新后首次打开：展示本次更新内容 ---------- */
/** localStorage 键：应用名 + .seenVersion（已见功能版本） */
const SEEN_VERSION_KEY = String.fromCharCode(116, 101, 97, 99, 104, 105, 110, 103) + '.seenVersion'
const NOTES_URL_PREFIX = 'https://github.com/LittlePigeno217/fnos-apps/'
const VERSION_RE = /^(\d+)\.(\d+)\.(\d+)$/

function parseVersion(v) {
  const m = VERSION_RE.exec(String(v || '').trim())
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null
}
/** 版本比较只做数字语义比较，不按字符串排（避免 1.10 类问题） */
function cmpVersion(a, b) {
  const pa = parseVersion(a)
  const pb = parseVersion(b)
  if (!pa || !pb) return 0
  for (let i = 0; i < 3; i++) {
    if (pa[i] !== pb[i]) return pa[i] < pb[i] ? -1 : 1
  }
  return 0
}
function readSeenVersion() {
  try {
    return localStorage.getItem(SEEN_VERSION_KEY) || ''
  } catch {
    return ''
  }
}
function writeSeenVersion(v) {
  try {
    localStorage.setItem(SEEN_VERSION_KEY, String(v || ''))
  } catch {
    /* 本地存储不可用时忽略：下次启动最多再弹一次 */
  }
}
/** 外链只允许固定 GitHub 地址（其余一律丢弃） */
function safeNotesUrl(u) {
  const s = String(u || '').trim()
  if (!s.startsWith(NOTES_URL_PREFIX)) return ''
  if (/[\s\\]/.test(s)) return ''
  return s
}

const whatsNewOpen = ref(false)
const whatsNew = ref({ versions: [], fromVersion: '', toVersion: '', notesUrl: '' })
/** 每页只触发一次 */
let whatsNewChecked = false

async function maybeShowWhatsNew() {
  if (whatsNewChecked) return
  const current = String(store.version || '').trim()
  if (!parseVersion(current)) return
  whatsNewChecked = true
  const seen = String(readSeenVersion() || '').trim()
  if (!parseVersion(seen)) {
    // 无记录（新装/清缓存）或格式非法：记下当前版本，不弹窗
    writeSeenVersion(current)
    return
  }
  const diff = cmpVersion(seen, current)
  if (diff === 0) return
  if (diff > 0) {
    // 已见版本高于当前版本（手动回滚/恢复备份）：对齐当前版本，不弹窗
    writeSeenVersion(current)
    return
  }
  // seen < current：读取本机已应用说明，筛选 seen < version <= current 的条目
  try {
    const d = await api.updateAppliedNotes()
    if (!d?.available) {
      writeSeenVersion(current)
      return
    }
    const list = (Array.isArray(d?.notes) ? d.notes : [])
      .filter((n) => {
        if (!n || typeof n !== 'object' || typeof n.version !== 'string') return false
        if (!parseVersion(n.version)) return false
        return cmpVersion(seen, n.version) < 0 && cmpVersion(n.version, current) <= 0
      })
      .sort((a, b) => cmpVersion(b.version, a.version))
    if (!list.length) {
      writeSeenVersion(current)
      return
    }
    whatsNew.value = {
      versions: list,
      fromVersion: seen,
      toVersion: current,
      notesUrl: safeNotesUrl(d.notes_url),
    }
    whatsNewOpen.value = true
  } catch {
    // 读取失败不弹空窗，直接记为已读，避免每次打开反复打扰
    writeSeenVersion(current)
  }
}

/** 关闭（知道了 / 关闭按钮 / 遮罩 / Esc）都视为已读，写入当前版本 */
function closeWhatsNew() {
  whatsNewOpen.value = false
  const current = String(store.version || '').trim()
  if (parseVersion(current)) writeSeenVersion(current)
}

watch(
  () => store.version,
  (v) => {
    if (v) maybeShowWhatsNew()
  },
  { immediate: true },
)

onMounted(async () => {
  // 深链：初始 tab 取 hash（无 hash 保持默认 settings），并监听前进后退
  const initial = tabFromHash()
  // 没有 hash 时补一条基准记录，第一次按系统返回才有地方可退
  if (!initial) history.replaceState(null, '', '#settings')
  if (initial) tab.value = initial
  window.addEventListener('popstate', onPopState)
  if (store.authed) {
    await bootstrap()
    // 版本号可能在 setup 的 watcher 之后才由 bootstrap 填入；这里再显式触发一次，
    // whatsNewChecked 保证每页只弹一次。
    maybeShowWhatsNew()
    /*
     * 只有明确的鉴权失败才退回登录页。
     * booted 在加载期间本来就是 false，拿它判断会先闪一下登录页；
     * 网络错误也不该被当成登出。
     */
    if (store.authFailed) {
      store.authed = false
    }
  }
  // 前端热更新检测：记下基线指纹；切回应用（visibility/focus）时再比对
  void checkUiUpdate()
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('focus', onWindowFocus)
})

onUnmounted(() => {
  window.removeEventListener('popstate', onPopState)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('focus', onWindowFocus)
  swapSeq++
  if (swapTimer) {
    clearTimeout(swapTimer)
    swapTimer = null
  }
  viewSwapping.value = false
})
</script>

<template>
  <!-- 登录页 -->
  <div v-if="!store.authed" class="login">
    <main class="login-card">
      <div class="login-mark" aria-hidden="true">教</div>
      <h1 class="login-title">教材管理</h1>
      <p class="login-sub">
        独立版{{ store.version ? ' v' + store.version : '' }}
      </p>

      <form class="login-form" @submit.prevent="doLogin">
        <label class="login-label" for="login-token">访问令牌</label>
        <input
          id="login-token"
          v-model="loginToken"
          type="password"
          class="input login-input"
          placeholder="粘贴访问令牌"
          autocomplete="current-password"
          :aria-invalid="!!loginErr"
          aria-describedby="login-hint"
        />

        <p v-if="loginErr" class="login-err" role="alert">{{ loginErr }}</p>

        <button class="btn btn-primary login-btn" type="submit" :disabled="loginBusy">
          <span v-if="loginBusy" class="spinner spinner-sm" />
          {{ loginBusy ? '验证中…' : '进入' }}
        </button>
      </form>

      <p id="login-hint" class="login-hint">
        令牌在 NAS 的 data/auth_token。从飞牛桌面打开应用时通常无需输入。
      </p>
    </main>
  </div>

  <!-- 主应用 -->
  <div v-else class="app">
    <a class="skip-link" href="#main-content">跳到内容</a>

    <!-- 导航：手机底部索引条 / 平板图标栏 / 桌面索引栏 -->
    <nav class="tabbar" aria-label="主导航">
      <button
        v-for="t in TABS"
        :key="t.k"
        class="tab-item"
        :class="{ active: tab === t.k }"
        :aria-label="t.label"
        :aria-current="tab === t.k ? 'page' : undefined"
        @click="switchTab(t.k)"
      >
        <span class="tab-item-icon">
          <TabIcon :name="t.k" :filled="tab === t.k" />
        </span>
        <span class="tab-label">{{ t.label }}</span>
      </button>
    </nav>

    <!-- 内容区：顶栏已去掉（页名由导航高亮指示，数字在页面内容里），安全区移到 .app-main -->
    <div class="app-body">
      <main id="main-content" class="app-main" :class="{ 'is-swapping': viewSwapping }" ref="mainEl">
        <!-- sr-only 页标题：删顶栏后全站没有 h1，读屏需要结构锚点（视觉零变化） -->
        <h1 class="sr-only">{{ currentViewLabel }}</h1>
        <!--
          keep-alive 必须包住：否则每次切 Tab 都重新挂载视图，
          已加载的列表和滚动位置全部丢失。
        -->
        <KeepAlive>
            <component
              :is="currentView"
              :focus="focusActor"
              :focus-avatar="lastActor?.name === focusActor ? lastActor?.avatar || '' : ''"
              :focus-jid="lastActor?.name === focusActor ? lastActor?.jid || '' : ''"
              @open="openDetail"
              @open-actor="onOpenActor"
              @open-tag="onOpenTag"
            />
          </KeepAlive>
      </main>
    </div>

    <!-- 详情抽屉 -->
    <DetailSheet
      ref="detailRef"
      v-model="detailOpen"
      :number="detailMovie.number || ''"
      :mid="detailMovie.id || ''"
      :seed="detailMovie.seed || null"
      @open-actor="onOpenActor"
      @open-tag="onOpenTag"
    />

    <!-- 命令式确认弹窗宿主（confirmDialog() 用） -->
    <ConfirmHost />

    <!-- Toast -->
    <!--
      可达性：错误 toast 用 role="alert" 让读屏立即播报，容器语气随之切 assertive；
      普通提示保持 polite，不打断用户正在听的内容。
    -->
    <div
      class="toast-wrap"
      :aria-live="toasts.some((t) => isErrorToast(t.kind)) ? 'assertive' : 'polite'"
    >
      <div
        v-for="t in toasts"
        :key="t.id"
        class="toast"
        :class="[t.kind, { 'is-leaving': t.leaving }]"
        :role="isErrorToast(t.kind) ? 'alert' : undefined"
      >
        {{ t.text }}
      </div>
    </div>
  <UpdateNotesDialog
    v-model:open="whatsNewOpen"
    :versions="whatsNew.versions"
    :from-version="whatsNew.fromVersion"
    :to-version="whatsNew.toVersion"
    :notes-url="whatsNew.notesUrl"
    mode="whats-new"
    @close="closeWhatsNew"
  />
  </div>
</template>

<style scoped>
/* ---------- 跳到内容（键盘用户） ---------- */
.skip-link {
  position: absolute;
  left: 12px;
  top: calc(12px + var(--safe-t));
  z-index: var(--z-toast);
  padding: 10px 16px;
  background: var(--paper);
  color: var(--ink);
  font-size: var(--fs-footnote);
  font-weight: 600;
  border-radius: var(--r-m);
  transform: translateY(calc(-100% - 24px - var(--safe-t)));
  transition: transform var(--t-fast) var(--ease);
}
.skip-link:focus {
  transform: translateY(0);
}

/* ---------- 登录 ---------- */
.login {
  height: 100%;
  height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background:
    radial-gradient(ellipse 70% 50% at 50% -10%, rgba(227, 179, 65, 0.1), transparent 70%),
    var(--ink);
}

.login-card {
  width: 100%;
  max-width: 320px;
  display: flex;
  flex-direction: column;
  align-items: stretch;
}

.login-mark {
  width: 52px;
  height: 52px;
  display: flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--bd-2);
  border-radius: var(--r-m);
  font-family: var(--font-code);
  font-size: 1.5rem;
  font-weight: 700;
  color: var(--paper);
  margin-bottom: 22px;
}

.login-title {
  font-size: var(--fs-title1);
  font-weight: 650;
  letter-spacing: 0;
  margin-bottom: 4px;
}

.login-sub {
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  margin-bottom: 28px;
  font-family: var(--font-code);
}

.login-form {
  display: flex;
  flex-direction: column;
}

.login-label {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  margin-bottom: 7px;
}

.login-input {
  height: var(--touch-min);
}

.login-err {
  margin-top: 9px;
  padding: 8px 11px;
  border-radius: var(--r-s);
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  line-height: 1.5;
  animation: state-in var(--t-fast) var(--ease-out) both;
}

.login-btn {
  height: var(--touch-min);
  margin-top: 14px;
  font-size: var(--fs-subhead);
}

.login-hint {
  margin-top: 22px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.65;
  max-width: 34ch;
}
</style>
