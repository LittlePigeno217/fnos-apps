<script setup>
/**
 * 订阅 — 番号卡片墙 + 状态页签（全部 / 订阅中 / 已订阅）+ 定时检查。
 *
 * 设计约定（用户明确要求过）：
 *   · 订阅了就一定要出现在墙上，不管有没有种子（无种子出占位卡）
 *   · 卡片下面只显示番号 + 种子数，不显示体积/做种
 *   · 不显示顶部统计
 * 状态分组只看是否下载完成：订阅中＝还没下好，已订阅＝已下载完成。
 * 卡片/封面/详情复用广场那套：coverQueue 串行补图 + emit('open') → 详情抽屉。
 */
import { ref, computed, onMounted, onActivated, nextTick, watch } from 'vue'
import { api, imgUrl } from '../api'
import PickDialog from '../components/PickDialog.vue'
import LibraryBadge from '../components/LibraryBadge.vue'
import { covers as fillCovers } from '../composables/coverQueue'
import { confirmDialog } from '../components/confirm'
import { toast } from '../store'
import {
  useSubs,
  TAB_ALL,
  TAB_ACTIVE,
  TAB_DONE,
} from '../composables/useSubs'
import SubsSchedSheet from '../components/subs/SubsSchedSheet.vue'
import SubsManageSheet from '../components/subs/SubsManageSheet.vue'

const emit = defineEmits(['open'])

const {
  subs,
  loading,
  loadError,
  busy,
  checking,
  checkingIds,
  activeTab,
  enabled,
  autoCount,
  interval,
  perRound,
  lastRun,
  lastResult,
  cards,
  load,
  saveConf,
  toggleScheduler,
  removeSub,
  toggleAuto,
  checkOne,
  checkAll,
  updateSub,
  batchSubs,
} = useSubs()

const showSched = ref(false)
const showManage = ref(false)
const manageOpenId = ref('')

/** 墙面临时来源筛选（从订阅详情「在墙上查看」回来） */
const wallSource = ref('')

/** 封面加载失败记录：失败退回番号占位，不显示裂图 */
const brokenCovers = ref({})
function onCoverError(num) {
  brokenCovers.value = { ...brokenCovers.value, [String(num || '')]: true }
}

/** 封面：快照自带 → 补图队列（与广场同口径） */
function coverOf(c) {
  const own = c?.cover || ''
  if (own) return own
  return fillCovers.value[String(c?.number || '')] || ''
}

const emptyCopy = computed(() => {
  if (activeTab.value === TAB_ACTIVE) {
    return { title: '没有还在追的订阅', desc: '订阅的番号都下载完成了，去「已订阅」看看。' }
  }
  if (activeTab.value === TAB_DONE) {
    return { title: '还没有下载完成的订阅', desc: '番号下载完成后会自动归到这里。' }
  }
  return { title: '还没有订阅', desc: '在影片详情里点「订阅」，就会出现在这里；右上角齿轮可以设置定时检查，按规则提示或自动下载。' }
})

function openManage() {
  manageOpenId.value = ''
  showManage.value = true
}

/** 墙面临时来源筛选：只展示 sources 含该关键词的卡片。 */
const displayCards = computed(() => {
  const src = wallSource.value
  if (!src) return cards.value
  return cards.value.filter((c) => Array.isArray(c.sources) && c.sources.includes(src))
})

function clearWallSource() {
  wallSource.value = ''
}

function onManageNote(s, note) {
  updateSub(s.id, { note })
}

function onCardClick(c) {
  if (c?.empty) {
    openSubDetail(c)
    return
  }
  openMovie(c)
}

/** 占位卡点击 → 直接打开该订阅的管理详情。 */
function openSubDetail(c) {
  const kw = String(c?.number || '').trim()
  const s = subs.value.find((x) => String(x.keyword || '').trim() === kw)
  if (!s) return
  manageOpenId.value = s.id
  showManage.value = true
}

/** 卡片底部状态文案：下载状态优先于「N 个种子」，手动下载后能立刻看出来。 */
function specOf(c) {
  if (c?.empty) return c.statusText
  const st = String(c?.dl_state || '')
  if (st === 'downloading' || st === 'queued' || st === 'pushing') return '下载中'
  if (st === 'paused') return '已暂停'
  if (st === 'completed') return '已下载'
  return `${c.torrents} 个种子`
}

/* ---------------- 卡片悬浮操作：搜索资源 / 取消订阅 ---------------- */

const pickOpen = ref(false)
const pickGroup = ref(null)
const pickRowState = ref({})
const resourceBusy = ref(false)

function resourceKey(t) {
  if (t?.site_id || t?.torrent_id || t?.download_url) {
    return `pt:${t.site_id || ''}:${t.torrent_id || t.download_url || ''}`
  }
  return `bt:${t?.hash || t?.magnet || t?.title || ''}`
}

/**
 * 搜索：和发现/广场页的下载按钮一样，按番号找 BT/PT 种子，
 * 弹资源列表让用户挑一个再推送。
 */
async function onSearchCard(c) {
  const num = String(c?.number || '').trim()
  if (!num || resourceBusy.value) return
  resourceBusy.value = true
  try {
    const [pt, bt, magnet] = await Promise.allSettled([
      api.detailPt(num),
      api.detailBt(num),
      api.detail(num, '', true),
    ])
    const found = new Map()
    const add = (t) => {
      const k = resourceKey(t || {})
      if (k && !found.has(k)) found.set(k, t)
    }
    for (const t of (pt.value?.items || [])) add({ ...t, _kind: 'pt' })
    for (const t of (bt.value?.items || [])) add({ ...t, _kind: 'bt' })
    const magnets = magnet.value?.data?.magnets || magnet.value?.magnets || []
    for (const m of magnets) {
      add({
        _kind: 'bt',
        hash: m.hash || '',
        magnet: m.magnet || m.link || '',
        size: (Number(m.size_mb) || 0) * 1024 ** 2,
        has_sub: !!m.cnsub,
        hd: !!m.hd,
        resolution: m.resolution || (m.hd ? 'hd' : ''),
        site_name: m.source || '磁力',
        seeders: m.seeders ?? 0,
        title: m.name || num,
      })
    }
    if (!found.size) {
      toast(`${num} 暂时没找到可下载资源`, 'warn', 3200)
      return
    }
    pickGroup.value = { number: num, title: c.title || num, torrents: [...found.values()] }
    pickRowState.value = {}
    pickOpen.value = true
  } catch (e) {
    toast(e.message || '搜索资源失败', 'err', 4000)
  } finally {
    resourceBusy.value = false
  }
}

async function onPickDownload(t, group) {
  const k = resourceKey(t)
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

/** 卡片悬浮操作：取消订阅（删除该作品对应的订阅记录）。 */
async function onUnsubCard(c) {
  const num = String(c?.number || '').trim()
  const names = new Set([num, ...(Array.isArray(c?.sources) ? c.sources : [])])
  const targets = subs.value.filter((s) => names.has(String(s.keyword || '').trim()))
  if (!targets.length) {
    toast('没有找到对应的订阅', 'warn')
    return
  }
  const label = targets.map((s) => s.keyword).join('、')
  const ok = await confirmDialog({
    title: '取消订阅',
    message: targets.length === 1 ? `确定取消订阅「${label}」？` : `确定取消订阅「${label}」这 ${targets.length} 个订阅？`,
    detail: '只删订阅记录，已下载的文件不受影响',
    okText: '取消订阅',
    cancelText: '再想想',
    danger: true,
  })
  if (!ok) return
  await batchSubs(targets.map((s) => s.id), 'delete')
}

function openMovie(c) {
  emit('open', {
    number: c.number,
    id: '',
    seed: {
      cover: coverOf(c),
      title: c.title || '',
      title_zh: c.title || '',
    },
  })
}

/** 详情「在墙上查看」→ 关管理、切全部、按来源筛选。 */
function onViewOnWall(keyword) {
  const kw = String(keyword || '').trim()
  showManage.value = false
  manageOpenId.value = ''
  activeTab.value = TAB_ALL
  wallSource.value = kw
}

/** 管理列表「去开启」→ 先关管理弹层，再开订阅设置。 */
async function onGoSettings() {
  showManage.value = false
  manageOpenId.value = ''
  await nextTick()
  showSched.value = true
}

watch(showManage, (v) => {
  if (!v) manageOpenId.value = ''
})

onMounted(load)
// KeepAlive 缓存：切回订阅页时重新拉一次，用户在别处手动下载后状态能跟着更新
onActivated(() => {
  void load()
})
</script>

<template>
  <div class="subs">
    <!-- 顶部一行：状态页签 + 订阅设置 / 管理入口 -->
    <div class="top-row">
      <nav class="status-bar" aria-label="按下载状态筛选订阅">
        <button
          class="chip"
          :class="{ active: activeTab === TAB_ALL }"
          type="button"
          aria-label="全部订阅"
          :aria-pressed="activeTab === TAB_ALL"
          @click="activeTab = TAB_ALL"
        >
          全部
        </button>
        <button
          class="chip"
          :class="{ active: activeTab === TAB_ACTIVE }"
          type="button"
          aria-label="订阅中：还没下载好"
          :aria-pressed="activeTab === TAB_ACTIVE"
          @click="activeTab = TAB_ACTIVE"
        >
          订阅中
        </button>
        <button
          class="chip"
          :class="{ active: activeTab === TAB_DONE }"
          type="button"
          aria-label="已订阅：已下载完成"
          :aria-pressed="activeTab === TAB_DONE"
          @click="activeTab = TAB_DONE"
        >
          已订阅
        </button>
      </nav>
      <div class="top-actions">
        <button
          class="head-icon"
          type="button"
          :class="{ on: enabled }"
          aria-label="订阅设置"
          title="订阅设置"
          :aria-expanded="showSched"
          @click="showSched = true"
        >
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z" /><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1.03 1.56V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.11-1.56 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.7 1.7 0 0 0 4.6 15a1.7 1.7 0 0 0-1.56-1.03H3a2 2 0 1 1 0-4h.09A1.7 1.7 0 0 0 4.6 8.94a1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.7 1.7 0 0 0 8.96 4.6a1.7 1.7 0 0 0 1.03-1.56V3a2 2 0 1 1 4 0v.09A1.7 1.7 0 0 0 15.06 4.6a1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.7 1.7 0 0 0 19.4 8.96v.01A1.7 1.7 0 0 0 20.96 10H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.51 1Z" /></svg>
        </button>
        <button class="btn btn-ghost btn-sm manage-btn" type="button" @click="openManage">
          管理 {{ subs.length }}
        </button>
      </div>
    </div>

    <!-- 检查进行中：无论从哪打开弹层，墙面都保持可见反馈 -->
    <div v-if="checking" class="checking-bar" role="status">
      <span class="spinner spinner-sm" aria-hidden="true"></span>
      <span>正在检查订阅…</span>
    </div>

    <!-- 临时来源筛选（从订阅详情「在墙上查看」回来） -->
    <div v-if="wallSource" class="wall-source">
      <button
        class="chip active wall-source-chip"
        type="button"
        aria-label="清除来源筛选，显示全部"
        title="清除来源筛选"
        @click="clearWallSource"
      >
        只看『{{ wallSource }}』
      </button>
      <button class="btn btn-sm btn-ghost" type="button" @click="clearWallSource">
        看全部
      </button>
    </div>

    <!-- 卡片墙 -->
    <div v-if="loading" class="loading-row">
      <span class="spinner"></span><span>读取中…</span>
    </div>

    <div v-else-if="loadError" class="errbar">
      <span>{{ loadError || '读取订阅失败' }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="load">重试</button>
    </div>

    <div v-else-if="!subs.length" class="empty">
      <p class="empty-title">还没有订阅</p>
      <p class="empty-desc">在影片详情里点「订阅」，就会出现在这里；右上角齿轮可以设置定时检查，按规则提示或自动下载。</p>
    </div>

    <div v-else-if="!displayCards.length" class="empty">
      <p class="empty-title">{{ emptyCopy.title }}</p>
      <p class="empty-desc">{{ emptyCopy.desc }}</p>
      <button
        v-if="wallSource"
        class="btn btn-sm btn-ghost"
        type="button"
        @click="clearWallSource"
      >
        看全部
      </button>
      <button
        v-else-if="activeTab !== TAB_ALL"
        class="btn btn-sm btn-ghost"
        type="button"
        @click="activeTab = TAB_ALL"
      >
        查看全部订阅
      </button>
    </div>

    <ul v-else :key="activeTab + '|' + (wallSource || '')" class="pt-grid archive-grid">
      <li v-for="(c, i) in displayCards" :key="c.number" class="pt-card poster-card has-acts" :class="{ 'is-empty': c.empty }">
        <button
          class="pt-hit"
          type="button"
          :aria-label="c.empty ? '查看订阅 ' + c.number : '查看 ' + c.number + ' 详情'"
          @click="onCardClick(c)"
        >
          <span class="pt-cover">
            <img
              v-if="coverOf(c) && !brokenCovers[c.number]"
              :src="imgUrl(coverOf(c))"
              :alt="c.number"
              referrerpolicy="no-referrer"
              :loading="i < 6 ? 'eager' : 'lazy'"
              :fetchpriority="i === 0 ? 'high' : null"
              decoding="async"
              @error="onCoverError(c.number)"
            />
            <span v-else class="pt-cover-ph poster-ph">{{ c.number }}</span>

            <span class="poster-badges">
              <span v-if="c.has_sub" class="badge badge-cnsub">中字</span>
              <span v-if="c.is_uncensored" class="badge badge-uncensored">无码</span>
            </span>

            <span class="poster-badges right">
              <span v-if="c.isNew" class="badge badge-new">NEW</span>
            </span>

            <!-- 底部信息浮层：标题 / 番号 / 种子数（与广场海报一致） -->
            <span class="poster-overlay">
              <span v-if="c.title" class="poster-title clamp-2" :title="c.title">{{ c.title }}</span>
              <span class="poster-num-row">
                <span class="poster-num">{{ c.number }}</span>
              </span>
              <span class="poster-foot">
                <span class="poster-spec">{{ specOf(c) }}</span>
              </span>
            </span>

            <LibraryBadge :number="c.number || ''" />
          </span>
        </button>

        <!-- 悬浮操作：鼠标悬停在该作品上才浮现（触屏始终显示） -->
        <span class="poster-acts">
          <button
            class="poster-act"
            type="button"
            title="搜索资源"
            :aria-label="'搜索 ' + c.number + ' 的资源'"
            @click.stop="onSearchCard(c)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <circle cx="11" cy="11" r="7" />
              <path d="M20 20l-4.2-4.2" stroke-linecap="round" />
            </svg>
          </button>
          <button
            class="poster-act"
            type="button"
            title="取消订阅"
            :aria-label="'取消订阅 ' + c.number"
            @click.stop="onUnsubCard(c)"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
              <path d="M7 4h10v16l-5-3.2L7 20V4z" stroke-linejoin="round" />
              <path d="M10 9.5l4 4m0-4l-4 4" stroke-linecap="round" />
            </svg>
          </button>
        </span>
      </li>
    </ul>

    <!-- 两个弹层：各自接入 useBackLayer，系统返回先关最上层 -->
    <SubsSchedSheet
      v-model="showSched"
      :enabled="enabled"
      :interval="interval"
      :per-round="perRound"
      :auto-count="autoCount"
      :busy="busy"
      :checking="checking"
      :has-subs="subs.length > 0"
      :last-run="lastRun"
      :last-result="lastResult"
      @toggle-enabled="toggleScheduler"
      @save-conf="saveConf"
      @check-all="checkAll"
    />

    <SubsManageSheet
      v-model="showManage"
      :open-sub-id="manageOpenId"
      :enabled="enabled"
      :subs="subs"
      :busy="busy"
      :checking="checking"
      :checking-ids="checkingIds"
      @update:open-sub-id="manageOpenId = $event"
      @check-one="checkOne"
      @toggle-auto="toggleAuto"
      @update-note="onManageNote"
      @delete-sub="removeSub"
      @batch="batchSubs"
      @view-on-wall="onViewOnWall"
      @go-settings="onGoSettings"
    />

    <PickDialog
      v-model="pickOpen"
      :group="pickGroup"
      :row-state="pickRowState"
      @download="onPickDownload"
    />
  </div>
</template>

<style scoped>
.subs {
  padding: 12px 16px 32px;
}

/* ---------- 顶部一行：状态页签 + 设置 / 管理 ---------- */
.top-row {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
}
.top-actions {
  flex: none;
  display: flex;
  align-items: center;
  gap: 6px;
}

/* ---------- 右上角订阅设置按钮 ---------- */
.head-icon {
  position: relative;
  flex: none;
  width: var(--touch-secondary);
  height: var(--touch-secondary);
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 0;
  background: transparent;
  color: var(--tx-2);
  cursor: pointer;
  transition: color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.head-icon.on { color: var(--ac); }
.head-icon::after {
  content: "";
  position: absolute;
  inset: -6px;
}
.head-icon svg {
  width: 18px;
  height: 18px;
  fill: none;
  stroke: currentColor;
  stroke-width: 1.6;
  stroke-linecap: round;
  stroke-linejoin: round;
}
.head-icon:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
  border-radius: var(--r-s);
}

/* ---------- 状态页签条 ---------- */
.status-bar {
  flex: 1;
  min-width: 0;
  display: flex;
  gap: 8px;
  overflow-x: auto;
  padding: 2px 0;
  scrollbar-width: none;
  -webkit-overflow-scrolling: touch;
}
.status-bar::-webkit-scrollbar {
  display: none;
}
.status-bar .chip {
  flex: none;
}

/* ---------- 检查中状态条 ---------- */
.checking-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 10px;
  padding: 6px 10px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: var(--bg-2);
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  line-height: 1.4;
}

/* ---------- 临时来源筛选 ---------- */
.wall-source {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin: 0 0 10px;
}
.wall-source-chip {
  cursor: pointer;
}

.empty-actions {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: center;
  gap: 8px;
}

.subs .empty {
  padding: 48px 16px;
}

/* 卡片墙整批进场：切状态页签/来源筛选时柔和接上 */
@media (prefers-reduced-motion: no-preference) {
  .pt-grid {
    animation: subs-grid-in var(--t-view) var(--ease-out) both;
  }
  .checking-bar,
  .wall-source {
    animation: subs-grid-in var(--t-fast) var(--ease-out) both;
  }
}
@keyframes subs-grid-in {
  from { opacity: 0; transform: translateY(6px); }
  to { opacity: 1; transform: translateY(0); }
}

/* 卡片外观/封面由 poster.css 的 poster-card + .poster-card .pt-cover 提供 */
.pt-card.is-empty {
  border-style: dashed;
}
/* 整张封面可点开详情 */
.pt-hit {
  position: relative;
  display: block;
  width: 100%;
  padding: 0;
  min-height: 0;
  border: 0;
  background: none;
  color: inherit;
  text-align: left;
}
/* 右侧徽标组：贴右对齐 */
.poster-badges.right {
  left: auto;
}
</style>
