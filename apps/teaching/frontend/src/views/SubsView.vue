<script setup>
/**
 * 订阅 — 番号卡片墙 + 状态页签（订阅中 / 已完成 / 全部）+ 定时检查。
 *
 * 设计约定（用户明确要求过）：
 *   · 订阅了就一定要出现在墙上，不管有没有种子（无种子出占位卡）
 *   · 卡片下面只显示番号 + 种子数，不显示体积/做种
 *   · 不显示顶部统计
 * 状态分组只看是否下载完成：订阅中＝还没下好，已完成＝已下载完成。
 * 卡片/封面/详情复用广场那套：coverQueue 串行补图 + emit('open') → 详情抽屉。
 */
import { ref, computed, onMounted, onActivated, onDeactivated, onUnmounted, nextTick, watch } from 'vue'
import { api } from '../api'
import { syncPosterTitleScope } from '../composables/posterTitle'
import { posterBadgeItems, posterPromo } from '../composables/posterBadges'
import { syncStuckOnActivate, resolveStuckState } from '../composables/stickyStuck'
import FilterBar from '../components/FilterBar.vue'
import PickDialog from '../components/PickDialog.vue'
import PosterCard from '../components/PosterCard.vue'
import { covers as fillCovers } from '../composables/coverQueue'
import { ensureNumbers } from '../composables/useLibraryBadges'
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
  markRead,
} = useSubs()

const showSched = ref(false)
const showManage = ref(false)
const manageOpenId = ref('')

/** 墙面临时来源筛选（从订阅详情「在墙上查看」回来） */
const wallSource = ref('')

/** 与发现页一致的滑动悬浮吸顶状态 */
const subsStuck = ref(false)
let scrollEl = null
let lastScrollTop = 0
let lastScrollTs = 0
let scrollTrailTimer = null

function onMainScroll() {
  if (!scrollEl) return
  const now = Date.now()
  if (now - lastScrollTs < 50) {
    // 节流窗口内的滚动不能丢：惯性滚动最后一条常被节流吞掉，安排一次尾随补判
    if (!scrollTrailTimer) {
      scrollTrailTimer = setTimeout(() => {
        scrollTrailTimer = null
        applyMainScroll()
      }, 50)
    }
    return
  }
  lastScrollTs = now
  applyMainScroll()
}

function applyMainScroll() {
  if (!scrollEl) return
  const top = scrollEl.scrollTop
  const state = resolveStuckState(top)
  if (state !== null) subsStuck.value = state
  lastScrollTop = top
}

/** 滚动监听只在视图激活时挂到 .app-main 上 */
let scrollBound = false
let viewActive = false
function bindScroll() {
  if (!scrollEl) scrollEl = document.querySelector('.app-main')
  if (!scrollEl || scrollBound) return
  scrollBound = true
  lastScrollTop = scrollEl.scrollTop
  lastScrollTs = 0
  scrollEl.addEventListener('scroll', onMainScroll, { passive: true })
}
function unbindScroll() {
  if (!scrollBound) return
  scrollBound = false
  scrollEl?.removeEventListener('scroll', onMainScroll)
  if (scrollTrailTimer) {
    clearTimeout(scrollTrailTimer)
    scrollTrailTimer = null
  }
}

/** 封面：快照自带 → 补图队列（与广场同口径） */
function coverOf(c) {
  const own = c?.cover || ''
  if (own) return own
  return fillCovers.value[String(c?.number || '')] || ''
}

/** 左上角标由 composables/posterBadges.js 统一计算 */

const emptyCopy = computed(() => {
  if (activeTab.value === TAB_ACTIVE) {
    return { title: '没有还在追的订阅', desc: '订阅的番号都下载完成了，去「已完成」看看。' }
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

/** 终态 = 已下载完成或已入库（手动放入媒体库也算完成） */
function isDone(c) {
  return !!c.downloaded || !!c.in_library
}

const activeCards = computed(() => displayCards.value.filter((c) => !isDone(c)))
const doneCards = computed(() => displayCards.value.filter(isDone))

watch(displayCards, (list) => { syncPosterTitleScope(list || []) }, { immediate: true })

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
  void markRead(s.id)
  manageOpenId.value = s.id
  showManage.value = true
}

/** 卡片底部状态文案：下载状态优先于「N 个种子」，手动下载后能立刻看出来。 */
function specOf(c) {
  if (c?.in_library) return '已入库'
  // 空占位卡（订阅关键词无种子快照）：已下载照标「已下载」（占位卡没有 dl_state，直接看 downloaded 标志）
  if (c?.empty) return c?.downloaded ? '已下载' : c.statusText
  const st = String(c?.dl_state || '')
  if (st === 'downloading' || st === 'queued' || st === 'pushing') return '下载中'
  if (st === 'paused') return '已暂停'
  if (st === 'completed') return '已下载'
  if (st === 'deleted') return '↺ 曾下载'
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
    // 推完下载刷新一次订阅状态，卡片上的下载/暂停状态跟着变
    void load()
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
  const kw = String(c?.number || '').trim()
  const s = kw && subs.value.find((x) => String(x.keyword || '').trim() === kw)
  if (s) void markRead(s.id)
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
  viewActive = true
  bindScroll()
  nextTick(() => {
    syncStuckOnActivate(scrollEl, subsStuck, (top) => {
      lastScrollTop = top
    })
  })
  void load()
  // 海报「已入库」角标重新向后端要一次（后端缓存优先，开销小）
  ensureNumbers(
    displayCards.value.map((c) => c.number),
    true,
  )
})
onDeactivated(() => {
  viewActive = false
  unbindScroll()
})
onUnmounted(() => {
  unbindScroll()
  scrollEl = null
})
</script>

<template>
  <div class="subs">
    <!-- 顶部：状态页签 + 订阅设置 / 管理入口（共用吸顶筛选栏） -->
    <FilterBar :stuck="subsStuck" :show-reload="false">
      <div class="filters-row" role="group" aria-label="按下载状态筛选订阅">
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
          aria-label="已完成：已下载完成"
          :aria-pressed="activeTab === TAB_DONE"
          @click="activeTab = TAB_DONE"
        >
          已完成
        </button>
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
      </div>
      <template #tag>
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
      </template>
    </FilterBar>

    <p class="subs-note">订阅中＝订阅后还没下载好；已完成＝已下载完成；已入库＝媒体库里已有。</p>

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

    <!-- 卡片墙计数标题（对齐预览 view-subs） -->
    <h2 v-if="!loading && !loadError && displayCards.length" class="sec-title subs-count">{{ activeTab === TAB_ACTIVE ? '订阅中' : activeTab === TAB_DONE ? '已完成' : '全部' }} · {{ displayCards.length }} 部</h2>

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

    <template v-else>
    <ul
      v-if="(activeTab === TAB_ACTIVE || activeTab === TAB_ALL) && activeCards.length"
      :key="'active|' + activeTab + '|' + (wallSource || '')"
      class="pt-grid archive-grid"
    >
      <PosterCard
        v-for="(c, i) in activeCards"
        :key="c.number"
        tag="li"
        class="pt-card has-acts"
        :class="{ 'is-empty': c.empty }"
        :movie="c"
        :cover="coverOf(c)"
        eager
        :priority="i === 0"
        :show-badges="false"
        :badge-items="posterBadgeItems(c)"
        :promo="posterPromo(c)"
        :spec="specOf(c)"
        :use-library-title="true"
        :hide-lib-chip="true"
        :show-duration="false"
        :aria-label="c.empty ? '查看订阅 ' + c.number : '查看 ' + c.number + ' 详情'"
        @tap="onCardClick(c)"
      >
        <!-- 悬浮操作：鼠标悬停在该作品上才浮现（触屏始终显示） -->
        <template #acts>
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
        </template>
      </PosterCard>
    </ul>

    <!-- 已完成海报墙（与订阅中一致的海报格式，带「已完成」状态角标） -->
    <section v-if="(activeTab === TAB_DONE || activeTab === TAB_ALL) && doneCards.length" class="subs-done">
      <h2 class="sec-title">已完成</h2>
      <ul class="pt-grid archive-grid">
        <PosterCard
          v-for="(c, i) in doneCards"
          :key="'done-' + c.number"
          tag="li"
          class="pt-card has-acts"
          :movie="c"
          :cover="coverOf(c)"
          :eager="i < 6"
          :priority="i === 0"
          :show-badges="false"
          :badge-items="posterBadgeItems(c, { status: { text: '已完成', tone: 'st-ok' } })"
          :promo="posterPromo(c)"
          :spec="specOf(c)"
          :use-library-title="true"
          :hide-lib-chip="true"
          :show-duration="false"
          :aria-label="'查看 ' + c.number + ' 详情'"
          @tap="onCardClick(c)"
        >
          <template #acts>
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
          </template>
        </PosterCard>
      </ul>
    </section>
    </template>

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
.subs-note {
  margin: 0 0 10px;
  padding: 0 2px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.5;
}

/* ---------- 右上角订阅设置按钮 ---------- */
.head-icon {
  position: relative;
  flex: none;
  align-self: center;
  width: var(--touch-secondary);
  height: var(--touch-secondary);
  /* 全局 button 有 min-height:44，会把图标撑成 32x44；这里和 FilterBar 刷新按钮同为 32 */
  min-height: var(--touch-secondary);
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
.manage-btn {
  position: relative;
  align-self: center;
  /* 与 FilterBar 刷新按钮同尺寸：桌面 32px（不跟 .btn-sm 的 coarse 44px 走） */
  height: var(--touch-secondary);
  min-height: var(--touch-secondary);
}
@media (max-width: 767px) {
  /* 手机端筛选栏按钮统一 34px（对齐 FilterBar 的 .reload / .chip） */
  .head-icon {
    width: 34px;
    height: 34px;
    min-height: 34px;
  }
  .manage-btn {
    height: 34px;
    min-height: 34px;
    padding: 0 10px;
    font-size: var(--fs-caption1);
  }
}
@media (pointer: coarse) {
  .manage-btn::after {
    content: "";
    position: absolute;
    left: 50%;
    top: 50%;
    width: 100%;
    min-width: var(--touch-min);
    height: var(--touch-min);
    transform: translate(-50%, -50%);
  }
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

.pt-card.is-empty {
  border-style: dashed;
}
</style>
