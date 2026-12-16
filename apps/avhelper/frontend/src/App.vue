<script setup>
/**
 * 应用根组件。
 *
 * 移动端：底部 4 Tab（发现/搜索/下载/我的）
 * 桌面端：左侧边栏
 */
import { ref, computed, onMounted, nextTick } from 'vue'
import { store, bootstrap, toasts, toast } from './store'
import { saveSectionScroll, restoreSectionScroll } from './sectionScroll'
import { api, setToken, apiUrl, UI_HEADER } from './api'
import DiscoverView from './views/DiscoverView.vue'
import PtSquareView from './views/PtSquareView.vue'
import SearchView from './views/SearchView.vue'
import DownloadsView from './views/DownloadsView.vue'
import MineView from './views/MineView.vue'
import ActorsView from './views/ActorsView.vue'
import SubsView from './views/SubsView.vue'
import DetailSheet from './components/DetailSheet.vue'
import ConfirmHost from './components/ConfirmHost.vue'
import TabIcon from './components/TabIcon.vue'

const tab = ref('downloads')
/** 从详情点演员后，待演员页消费的名字（ActorsView 的 focus prop） */
const focusActor = ref('')

/**
 * 详情里点演员 —— 照原插件 DetailDrawer 的行为：
 * 先关掉详情抽屉，再切到「演员」栏。
 *
 * 原插件是 closeAll() + openActor(name)，会直接打开那个演员的作品史。
 * 我们这里先做到「切到演员栏」；演员页的自动定位后续再接。
 */
function onOpenActor(actor) {
  const name = String(actor?.name || '').trim()
  detailOpen.value = false
  tab.value = 'actors'
  if (name) focusActor.value = name
}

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
    case 'mine':
      return MineView
    default:
      return DiscoverView
  }
})
const detailOpen = ref(false)
const detailMovie = ref({})

// HIG tab-bars.md：单一词的标签，说明性而非操作性
const TABS = [
  { k: 'discover', label: '发现' },
  { k: 'ptsquare', label: '广场' },
  { k: 'actors', label: '演员' },
  { k: 'search', label: '搜索' },
  { k: 'subs', label: '订阅' },
  { k: 'downloads', label: '下载' },
  { k: 'mine', label: '我的' },
]

const currentTitle = computed(
  () => TABS.find((t) => t.k === tab.value)?.label || '下载',
)

/* 登录 */
const loginToken = ref('')
const loginBusy = ref(false)
const loginErr = ref('')

async function doLogin() {
  const t = loginToken.value.trim()
  if (!t) {
    loginErr.value = '请输入访问令牌'
    return
  }

  loginBusy.value = true
  loginErr.value = ''

  try {
    const r = await fetch(apiUrl('/bootstrap'), {
      headers: { Authorization: `Bearer ${t}`, [UI_HEADER]: '1' },
    })
    if (r.status === 401) {
      loginErr.value = '令牌无效'
      return
    }
    const d = await r.json()
    if (!d || d.success === false) {
      loginErr.value = d?.message || '登录失败'
      return
    }
    setToken(t)
    store.authed = true
    await bootstrap(true)
  } catch (e) {
    loginErr.value = e.message || '网络错误'
  } finally {
    loginBusy.value = false
  }
}

/* 详情 */
/**
 * 打开详情抽屉。
 *
 * ⚠️ 2026-12-08 统一在这里补「首帧种子」
 * ------------------------------------------------------------
 * 各视图传进来的形状不统一：
 *   · PtSquareView / ActorsView → { number, id, seed }
 *   · DiscoverView / SearchView → 直接传整个影片对象 m（没有 seed）
 *
 * 与其逐个改视图，不如在这里兜一次 —— 卡片对象本身就有
 * title/cover/date/actor 这些字段，直接挑出来当种子。
 * 已经有 seed 的不动（视图自己挑的更精确）。
 *
 * 意义：详情接口 5~6 秒，期间抽屉只剩一个番号很难看。
 * 带上卡片字段，首帧立刻有内容，详情回来原地替换。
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
    if (m.thumb) seed.thumb = m.thumb
    if (m.date) seed.date = m.date
    if (m.actor) seed.actor = m.actor
    if (m.lib) seed.lib = m.lib
    // 全空就别塞空对象，让 DetailSheet 走纯 loading 分支
    if (!Object.keys(seed).length) seed = null
  }

  detailMovie.value = { ...m, seed }
  detailOpen.value = true
}

/*
 * 切换 Tab：**记住每个栏目各自的滚动位置**，不是一律回顶部。
 *
 * ⚠️ 2026-12-05 修：原来这里写死 `scrollTo(0)`，切走再回来位置全丢，
 * 用户翻到第 40 条切个 Tab 就得从头翻。原插件用 sectionScroll.ts
 * 做同样的事（save → restore），这里照抄。
 */
const mainEl = ref(null)

function switchTab(k) {
  if (tab.value === k) return
  saveSectionScroll(tab.value, mainEl.value)
  tab.value = k
  nextTick(() => {
    restoreSectionScroll(k, mainEl.value)
  })
}

onMounted(async () => {
  if (store.authed) {
    await bootstrap()
    /*
     * ⚠️ 只有**明确的鉴权失败**才退回登录页。
     *
     * 原逻辑是 `if (!store.booted) store.authed = false` —— 但 booted 在
     * 加载期间本来就是 false，网络慢/后端重启时会先闪一下登录页，
     * 网络错误也被当成登出。
     *
     * 现在 bootstrap() 只在 401 / unauthorized / auth_expired 时置
     * authFailed，网络错误保持登录态并已由 bootstrap 内部 toast 提示。
     */
    if (store.authFailed) {
      store.authed = false
    }
  }
})
</script>

<template>
  <!-- 登录页 -->
  <div v-if="!store.authed" class="login">
    <div class="login-card">
      <div class="login-logo">9K</div>
      <h1 class="login-title">媒体管理器（9KG）</h1>
      <p class="login-sub">独立版{{ store.version ? ' v' + store.version : '' }}</p>

      <input
        v-model="loginToken"
        type="password"
        class="input login-input"
        placeholder="粘贴访问令牌"
        @keyup.enter="doLogin"
      />

      <div v-if="loginErr" class="login-err">{{ loginErr }}</div>

      <button class="btn btn-primary login-btn" :disabled="loginBusy" @click="doLogin">
        {{ loginBusy ? '验证中…' : '进入' }}
      </button>

      <p class="login-hint">令牌在容器 /app/data/auth_token.txt</p>
    </div>
  </div>

  <!-- 主应用 -->
  <div v-else class="app">
    <!--
      导航：手机是底部 Tab，桌面是左侧栏。
      ⚠️ 必须放在 .app-body 之前，且 .app-body 是它唯一的兄弟 ——
         原先 topbar / tabbar / app-body 三个平级，桌面 row 布局把 topbar
         也当成一列，结果内容区被挤到最右边只剩 60px。
    -->
    <nav class="tabbar">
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

    <!-- 内容区：顶栏 + 主内容，两者在桌面一起右移 -->
    <div class="app-body">
      <!-- 顶部栏：图标 + 标题 -->
      <header class="topbar">
        <span class="topbar-icon">
          <TabIcon :name="tab" :filled="true" />
        </span>
        <h1 class="topbar-title">{{ currentTitle }}</h1>
      </header>

      <main class="app-main" ref="mainEl">
        <!--
          keep-alive 必须包住：否则每次切 Tab 都重新挂载视图，
          已加载的列表和滚动位置全部丢失（切回来又得重拉一次站点）。
          原插件用模块级缓存（squareCache）达到同样效果，这里用 keep-alive 更直接。
        -->
        <KeepAlive>
          <!--
            focusActor：详情页点演员后带给 ActorsView 的名字，
            让它直接进那个人的作品史（原插件 openActorFromDetail 的行为）。
            ⚠️ 之前这里是 `@open-actor="() => {}"` 空函数 ——
               视图里 emit 出去没人接，点了没反应。
          -->
          <component
            :is="currentView"
            :focus="focusActor"
            @open="openDetail"
            @open-actor="onOpenActor"
          />
        </KeepAlive>
      </main>
    </div>

    <!-- 详情抽屉 -->
    <DetailSheet
      v-model="detailOpen"
      :number="detailMovie.number || ''"
      :mid="detailMovie.id || ''"
      :seed="detailMovie.seed || null"
      @open-actor="onOpenActor"
    />

    <!-- 命令式确认弹窗宿主（confirmDialog() 用） -->
    <ConfirmHost />

    <!-- Toast -->
    <div class="toast-wrap">
      <div v-for="t in toasts" :key="t.id" class="toast" :class="t.kind">
        {{ t.text }}
      </div>
    </div>
  </div>
</template>

<style scoped>
/* 登录 */
.login {
  height: 100%;
  height: 100dvh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: radial-gradient(ellipse 80% 60% at 50% 0%, rgba(76, 141, 255, 0.1), transparent 65%);
}

.login-card {
  width: 100%;
  max-width: 330px;
  display: flex;
  flex-direction: column;
  align-items: center;
}

.login-logo {
  font-size: 52px;
  margin-bottom: 12px;
  filter: drop-shadow(0 6px 20px rgba(76, 141, 255, 0.3));
}

.login-title {
  font-size: var(--fs-title2);
  font-weight: 700;
  margin: 0 0 4px;
  letter-spacing: -0.02em;
}

.login-sub {
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  margin: 0 0 28px;
}

.login-input {
  height: 46px;
  font-size: var(--fs-subhead);
  text-align: center;
}

.login-err {
  width: 100%;
  margin-top: 10px;
  padding: 9px 12px;
  border-radius: var(--r-s);
  background: var(--err-dim);
  color: var(--err);
  font-size: var(--fs-footnote);
  text-align: center;
}

.login-btn {
  width: 100%;
  height: 46px;
  margin-top: 14px;
  font-size: var(--fs-subhead);
  font-weight: 600;
}

.login-hint {
  margin-top: 20px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  text-align: center;
  line-height: 1.6;
}
</style>
