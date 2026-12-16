<script setup>
/**
 * 设置 — 运行状态 + 设置直达 + 账号操作。
 *
 * 2026-12-16 交互重做：设置项直接平铺在这里，点一下就进对应面板，
 * 返回一下就回「设置」。原来「设置 → 分组 → 分组页 → 面板」三级，
 * 现在压成「设置 → 面板」两级，少点两次、返回不用逐层退。
 * 视觉语言（分组标题 / 卡片 / 状态灯 / 摘要 / 箭头）沿用原设计，未重塑。
 */
import { ref, computed } from 'vue'
import SettingsSheet from '../settings/SettingsSheet.vue'
import UpdateSection from '../settings/UpdateSection.vue'
import { api } from '../api'
import { store, toast, logout as storeLogout } from '../store'
import { GROUPS } from '../settings/meta'
import { confirmDialog } from '../components/confirm'

const showSettings = ref(false)
/** 直接打开的面板 key（rule / download / sites / ...） */
const settingsInitial = ref('')

const overview = computed(() => {
  const s = store.stats || {}
  const j = store.javdb || {}
  return {
    downloads: s.downloads ?? 0,
    tasks: s.tasks ?? 0,
    queue: s.queue ?? 0,
    javdbOk: !!j.auth?.ok,
    javdbAvailable: !!j.available,
    javdbBanned: !!j.banned,
    // 不要在前端做单位换算：后端 ban_text 已经是可读文案
    banText: j.ban_text || '',
  }
})

const banText = computed(() => {
  const t = overview.value.banText
  return t ? `${t}后解封` : ''
})

const javdbLabel = computed(() => {
  const o = overview.value
  if (o.javdbOk) return 'JavDB 已登录'
  if (o.javdbBanned) return 'JavDB 封禁中'
  if (o.javdbAvailable) return 'JavDB 未登录'
  return 'JavDB 离线'
})

/** 每个设置项右侧的状态摘要（key 用面板 k），不点进去也能看出配没配好 */
const panelSummary = computed(() => {
  const r = store.rule || {}
  const sites = store.sites || []
  const usable = sites.filter((s) => s.has_apikey || s.has_cookie || s.available).length
  const dls = store.downloaders || []
  const j = store.javdb || {}
  const btList = store.btSources || []
  const btOn = btList.filter((s) => s.enabled).length
  const protos = [...new Set(btList.map((s) => s.protocol).filter(Boolean))]
  const protoLabel = protos.length === 1 ? protos[0] : ''

  return {
    rule: [
      r.res === 'only4k' ? '仅4K' : r.res || '—',
      `种${r.minSeeders ?? 0}+`,
      r.mustCnsub ? '必中字' : '',
    ]
      .filter(Boolean)
      .join(' · '),

    download: [
      (r.sites || []).length ? `限定${r.sites.length}站` : '全站搜索',
      r.btMode === 'off' ? '' : r.btMode === 'always' ? 'BT 同搜' : 'BT 兜底',
      r.downloader || '默认下载器',
    ]
      .filter(Boolean)
      .join(' · '),

    downloader: dls.length ? `${dls.length} 个` : '未配置',

    scrape: r.scrape === false ? '已关闭' : '自动生成 NFO',

    sites: sites.length ? `${sites.length} 个 · ${usable} 可用` : '未配置',

    bt: !btList.length
      ? '未配置'
      : btOn
        ? `${btList.length} 个${protoLabel ? ' · ' + protoLabel : ''} · ${btOn} 启用`
        : `${btList.length} 个 · 全部关闭`,

    proxy: '点击配置',

    general: j.auth?.ok
      ? 'JavDB 已登录'
      : j.banned
        ? 'JavDB 封禁中'
        : j.available
          ? 'JavDB 未登录'
          : 'JavDB 离线',

    translate: '点击配置',

    cache: '点击配置',

    about: store.version ? `v${store.version}` : '',
  }
})

/** 分组状态灯（沿用原语义），映射到组内每个设置项 */
const groupTone = computed(() => {
  const j = store.javdb || {}
  const sites = store.sites || []
  return {
    'g-download': store.rule?.res ? 'ok' : 'idle',
    'g-source': sites.length
      ? sites.some((s) => s.has_apikey || s.has_cookie)
        ? 'ok'
        : 'warn'
      : 'warn',
    'g-system': j.auth?.ok ? 'ok' : 'warn',
  }
})

const panelTone = computed(() => {
  // 这些面板没有可从 bootstrap 直接判断的独立状态，一律中性灯，
  // 不跟着同组别的面板变色（例如 JavDB 没登录不该让「缓存」亮警告黄灯）。
  const stateless = new Set(['proxy', 'translate', 'cache', 'about'])
  const map = {}
  for (const g of GROUPS) {
    for (const it of g.items) {
      map[it.k] = stateless.has(it.k) ? 'idle' : groupTone.value[g.slug]
    }
  }
  return map
})

/** 直达面板：传面板 key，SettingsSheet 只压一层栈，返回一次即关闭 */
function openPanel(k) {
  settingsInitial.value = k
  showSettings.value = true
}

function closeSettings() {
  showSettings.value = false
  settingsInitial.value = ''
}

async function cleanCache() {
  try {
    const d = await api.cleanCache()
    const n = Number(d?.files ?? d?.cleaned ?? d?.cleared ?? 0)
    toast(n > 0 ? `已清理 ${n} 个文件` : d?.message || '缓存已处理', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  }
}

async function logout() {
  const ok = await confirmDialog({
    title: '退出登录',
    message: '退出后需要重新输入访问令牌才能进入。',
    okText: '退出',
    danger: true,
  })
  if (!ok) return
  storeLogout()
}
</script>

<template>
  <div class="view">
    <!-- 运行状态 -->
    <section class="overview" aria-label="运行状态">
      <div class="ov-item">
        <span class="ov-num">{{ overview.downloads }}</span>
        <span class="ov-label">已下载</span>
      </div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.tasks }}</span>
        <span class="ov-label">任务</span>
      </div>
      <div class="ov-item">
        <span class="ov-num">{{ overview.queue }}</span>
        <span class="ov-label">队列</span>
      </div>
      <div class="ov-item ov-status">
        <span class="ov-javdb" :class="overview.javdbOk ? 'is-ok' : 'is-off'">
          <span class="dot" aria-hidden="true" />
          {{ javdbLabel }}
        </span>
        <span class="ov-label">{{ overview.javdbBanned && banText ? banText : '刮削来源' }}</span>
      </div>
    </section>

    <!-- 设置项：按分组平铺，每一项点一下直达面板 -->
    <nav v-for="g in GROUPS" :key="g.slug" class="group" :aria-label="g.title">
      <p class="group-title">{{ g.title }}</p>
      <div class="group-card">
        <button
          v-for="it in g.items"
          :key="it.k"
          class="row"
          @click="openPanel(it.k)"
        >
          <span class="tone" :class="'tone-' + panelTone[it.k]" aria-hidden="true"></span>
          <span class="row-label">{{ it.label }}</span>
          <span class="row-value">{{ panelSummary[it.k] }}</span>
          <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
            <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
          </svg>
        </button>
      </div>
    </nav>

    <!-- 账号操作 -->
    <div class="menu">
      <button class="menu-item" @click="cleanCache">
        <span class="menu-label">清理缓存</span>
        <span class="menu-hint">删掉图片和元数据缓存，下次浏览会重新下载</span>
        <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
      <button class="menu-item is-danger" @click="logout">
        <span class="menu-label">退出登录</span>
        <span class="menu-hint">清除本机保存的访问令牌</span>
        <svg class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
      </button>
    </div>

    <!-- 功能热更：移到「设置」页底部，入口更显眼 -->
    <UpdateSection />

    <p class="foot">教材管理{{ store.version ? ' v' + store.version : '' }}</p>

    <SettingsSheet
      v-if="showSettings"
      :initial="settingsInitial"
      @close="closeSettings"
    />
  </div>
</template>

<style scoped>
.view {
  padding: 12px 16px 32px;
  max-width: 760px;
  margin: 0 auto;
}

/* ---------- 运行状态 ---------- */
.overview {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 1px;
  margin-bottom: 24px;
  background: var(--bd);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.ov-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 3px;
  padding: 14px 6px;
  background: var(--bg-2);
  min-width: 0;
}
.ov-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-title2);
  font-weight: 600;
  color: var(--tx-1);
  line-height: 1.1;
}
.ov-label {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  max-width: 100%;
}
.ov-status {
  gap: 4px;
}
.ov-javdb {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: var(--fs-caption1);
  font-weight: 600;
  white-space: nowrap;
  max-width: 100%;
  overflow: hidden;
  text-overflow: ellipsis;
}
.ov-javdb .dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
  flex: none;
}
.ov-javdb.is-ok {
  color: var(--verd);
}
.ov-javdb.is-off {
  color: var(--lamp);
}

/* ---------- 分组 + 设置项 ---------- */
.group {
  margin-bottom: 20px;
}
.group-title {
  padding: 0 2px 8px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}
.group-card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  min-height: 52px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.row:last-child {
  border-bottom: none;
}
.row:active {
  background: var(--bg-3);
}
@media (hover: hover) {
  .row:hover {
    background: var(--bg-3);
  }
}

.tone {
  flex: none;
  width: 7px;
  height: 7px;
  border-radius: 50%;
}
.tone-ok {
  background: var(--verd);
}
.tone-warn {
  background: var(--lamp);
}
.tone-idle {
  background: var(--tx-4);
}

.row-label {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}
.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.chev {
  flex: none;
  width: 15px;
  height: 15px;
  color: var(--tx-4);
}

/* ---------- 账号操作 ---------- */
.menu {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.menu-item {
  display: grid;
  grid-template-columns: 1fr auto;
  grid-template-rows: auto auto;
  column-gap: 10px;
  width: 100%;
  min-height: 50px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
  text-align: left;
  background: transparent;
}
.menu-item:last-child {
  border-bottom: none;
}
.menu-item:active {
  background: var(--bg-3);
}
.menu-label {
  grid-column: 1;
  font-size: var(--fs-subhead);
  color: var(--tx-1);
}
.menu-hint {
  grid-column: 1;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  margin-top: 2px;
}
.menu-item .chev {
  grid-column: 2;
  grid-row: 1 / span 2;
  align-self: center;
}
.menu-item.is-danger .menu-label {
  color: var(--err);
}

.foot {
  margin-top: 28px;
  text-align: center;
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

@media (max-width: 560px) {
  .overview {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
</style>
