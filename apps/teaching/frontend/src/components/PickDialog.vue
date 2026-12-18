<script setup>
/**
 * 同番号选种弹层 —— 照原插件 components/common/PtPickDialog.vue 的行为。
 *
 * 什么时候打开（原插件 PtSquareView.vue onDownload 的分流）
 * --------------------------------------------------------
 *   种子数 >= 2  → 弹这个框，让用户挑具体资源
 *   只有 1 条     → 直接下单，不弹（多一步没意义）
 *
 * 为什么必须有
 * ------------
 * 同一部片常有好几个版本：4K/1080p、有中字/无中字、破解/原版、
 * 几十 GB 到 1GB 的压制版。之前我们「点下载就推 best」，
 * 用户没得选，推下去的不是想要的还得去 qB 删。
 *
 * 三条约定（与原插件一致）
 * ------------------------
 * 1. 弹层不自己发请求：点行内「下载」只 emit('download', torrent)，
 *    由视图提交并决定提示文案；
 * 2. 行内转圈由 props 驱动（rowState），弹层不持有请求状态；
 * 3. 排序：高清优先 → 中字优先 → 体积大的优先（原插件的展示顺序）。
 *
 * 信息层级（影院档案设计系统）
 * ---------------------------
 * 每张资源卡从上到下：标题 → 来源/类型 + 规格徽标 + 促销 → 发丝线下的
 * 「体积 / 做种」两列可比数字（做种带热度色与相对占比条，最多做种会标出）。
 * 顶部只留番号、作品名、资源总数，并说明当前排序口径。
 */
import { computed, ref, watch } from 'vue'
import Sheet from './Sheet.vue'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  group: { type: Object, default: null },
  /** 每行的提交态：dlKey → 'busy' | 'done' */
  rowState: { type: Object, default: () => ({}) },
})
const emit = defineEmits(['update:modelValue', 'download'])

function close() {
  emit('update:modelValue', false)
}

/**
 * 分类：全部 / BT / PT。默认全部；
 * 「全部」按做种人数从多到少排（用户要求优先能看到活跃种子），
 * BT/PT 分类沿用原来的高清→中字→体积排序。
 */
const FILTERS = [
  { k: 'all', label: '全部' },
  { k: 'bt', label: 'BT' },
  { k: 'pt', label: 'PT' },
]
const filter = ref('all')

function kindOf(t) {
  if (t?._kind === 'bt' || t?._kind === 'pt') return t._kind
  // 发现页传磁力、广场页传 PT：没有显式标记时按字段推断
  if (t?.magnet || t?.hash) return 'bt'
  if (t?.site_id || t?.torrent_id) return 'pt'
  return 'bt'
}

const allRows = computed(() =>
  Array.isArray(props.group?.torrents) ? props.group.torrents : [],
)

const rows = computed(() => {
  let list = allRows.value.slice()
  if (filter.value !== 'all') list = list.filter((t) => kindOf(t) === filter.value)
  return list.sort((a, b) => {
    if (filter.value === 'all') {
      const bySeeders = (Number(b.seeders) || 0) - (Number(a.seeders) || 0)
      if (bySeeders) return bySeeders
    }
    if (!!a.hd !== !!b.hd) return a.hd ? -1 : 1
    if (!!a.has_sub !== !!b.has_sub) return a.has_sub ? -1 : 1
    return (Number(b.size) || 0) - (Number(a.size) || 0)
  })
})

const counts = computed(() => {
  const c = { all: 0, bt: 0, pt: 0 }
  for (const t of allRows.value) {
    c.all += 1
    c[kindOf(t)] += 1
  }
  return c
})

const filterLabel = computed(() => FILTERS.find((f) => f.k === filter.value)?.label || '')

const sortHint = computed(() =>
  filter.value === 'all' ? '做种多的排前面' : '高清、中字、大体积排前面',
)

const emptyTitle = computed(() =>
  filter.value === 'all' ? '这部作品还没有可下载的资源' : `没有 ${filterLabel.value} 资源`,
)

const emptyDesc = computed(() => {
  if (counts.value.all === 0) return '换个来源重新搜索试试。'
  if (filter.value === 'bt' && counts.value.pt > 0) {
    return `目前只有 ${counts.value.pt} 个 PT 资源，点上方「全部」查看。`
  }
  if (filter.value === 'pt' && counts.value.bt > 0) {
    return `目前只有 ${counts.value.bt} 个 BT 资源，点上方「全部」查看。`
  }
  return '点上方「全部」看看其它资源。'
})

const picked = ref('')

watch(
  () => props.modelValue,
  (v) => {
    if (v) {
      picked.value = ''
      filter.value = 'all'
    }
  },
)

function keyOf(t) {
  // ⚠️ 磁力种子没有 site_id/torrent_id（那是 PT 种子才有的字段），
  //    发现页传进来的是磁力，用 hash 兜底，否则所有行的 key 都是 ":" 撞在一起，
  //    提交态全部串台。
  if (t?.site_id || t?.torrent_id) return `${t.site_id || ''}:${t.torrent_id || ''}`
  return String(t?.hash || t?.magnet || '')
}

function stateOf(t) {
  return props.rowState[keyOf(t)] || ''
}

/**
 * 体积：后端给的 torrent.size 是**字节**（不是 MB）。
 *
 * ⚠️ 2026-12-06 修：这里原来按 MB 处理，
 *    5.68 GB 的种子显示成「5817.14 TB」——多除了两次 1024。
 *    和 PtSquareView 的 fmtSize 保持同一口径（字节 → GB/MB）。
 */
function fmtSize(bytes) {
  const n = Number(bytes)
  if (!Number.isFinite(n) || n <= 0) return '—'
  const gb = n / 1024 ** 3
  if (gb >= 1024) return (gb / 1024).toFixed(2) + ' TB'
  if (gb >= 1) return gb.toFixed(2) + ' GB'
  const mb = n / 1024 ** 2
  if (mb >= 10) return mb.toFixed(0) + ' MB'
  if (mb >= 1) return mb.toFixed(1) + ' MB'
  return (n / 1024).toFixed(0) + ' KB'
}

/** 资源标题：缺标题时退回番号，不要留空行。 */
function rowTitle(t) {
  return String(t?.title || '').trim() || props.group?.number || '未命名资源'
}

function siteOf(t) {
  return String(t?.site_name || '').trim()
}

/** 单条种子的规格徽标：沿用全局 .badge 语义色（中字/无码/AI/画质）。 */
function tagsOf(t) {
  const out = []
  const res = String(t?.resolution || '').toLowerCase().trim()
  if (res) {
    const text = res === '4k' ? '4K' : res === 'hd' ? 'HD' : res
    out.push({ text, cls: 'badge-site' })
  }
  if (t?.has_sub) out.push({ text: '中字', cls: 'badge-cnsub' })
  if (t?.is_ai) out.push({ text: 'AI 破解', cls: 'badge-crack' })
  else if (t?.is_uncensored) out.push({ text: '无码', cls: 'badge-uncensored' })
  return out
}

/** 种子促销标签（如 FREE / 50%），单独标在资源行上。 */
function promoOf(t) {
  return String(t?.discount_label || t?.promo || '').trim()
}

function isFree(t) {
  return promoOf(t).toUpperCase() === 'FREE'
}

/** 做种人数：缺数据与真实的 0 分开表达（缺数据给「—」）。 */
function seedNum(t) {
  const raw = t?.seeders
  if (raw === null || raw === undefined || raw === '') return null
  const n = Number(raw)
  if (!Number.isFinite(n) || n < 0) return null
  return Math.floor(n)
}

const maxSeeders = computed(() => {
  let max = 0
  for (const t of rows.value) {
    const n = seedNum(t)
    if (n !== null && n > max) max = n
  }
  return max
})

/** 只有「唯一最多且 > 0、且不是所有行并列」时才标「做种最多」。 */
const leaderSeed = computed(() => {
  const list = rows.value
  if (list.length < 2) return -1
  const max = maxSeeders.value
  if (max <= 0) return -1
  let hits = 0
  for (const t of list) if (seedNum(t) === max) hits += 1
  return hits === 1 ? max : -1
})

function isLeader(t) {
  return leaderSeed.value > 0 && seedNum(t) === leaderSeed.value
}

function seedText(t) {
  const n = seedNum(t)
  return n === null ? '—' : String(n)
}

function heatTone(t) {
  const n = seedNum(t)
  if (n === null || n === 0) return 'is-cold'
  if (n < 5) return 'is-few'
  return 'is-hot'
}

function heatPct(t) {
  const n = seedNum(t)
  const max = maxSeeders.value
  if (!n || !max) return '0%'
  return `${Math.max(4, Math.round((n / max) * 100))}%`
}

function seedTip(t) {
  const n = seedNum(t)
  if (n === null) return '暂时没有做种数据'
  if (n === 0) return '暂时没人做种，下载可能很慢'
  if (n < 5) return '做种较少，下载可能偏慢'
  return '做种人数充足'
}

function btnText(t) {
  const state = stateOf(t)
  if (state === 'done') return '已推送'
  if (state === 'busy') return '推送中'
  return '下载'
}

function pick(t) {
  picked.value = keyOf(t)
}

function submit(t) {
  if (stateOf(t)) return
  emit('download', t, props.group)
}
</script>

<template>
  <Sheet :model-value="modelValue" label="选择资源" @update:model-value="close">
    <template #head>
      <span class="pk-title">选择资源</span>
    </template>

    <div class="pk-wrap">
      <div class="pk-head">
        <div class="pk-head-top">
          <span class="pk-num">{{ group?.number || '未命名作品' }}</span>
          <span class="pk-count">共 {{ counts.all }} 个资源</span>
        </div>
        <div v-if="group?.title" class="pk-sub">{{ group.title }}</div>
        <div class="pk-sort">{{ sortHint }}</div>
      </div>

      <div class="pk-tabs" role="tablist" aria-label="资源类型">
        <button
          v-for="f in FILTERS"
          :key="f.k"
          class="pk-tab"
          :class="{ active: filter === f.k }"
          type="button"
          role="tab"
          :aria-selected="filter === f.k"
          @click="filter = f.k"
        >
          <span>{{ f.label }}</span>
          <span class="pk-tab-n">{{ counts[f.k] }}</span>
        </button>
      </div>

      <div v-if="!rows.length" :key="'pk-empty-' + filter" class="pk-empty">
        <div class="pk-empty-title">{{ emptyTitle }}</div>
        <div class="pk-empty-desc">{{ emptyDesc }}</div>
      </div>

      <div v-else :key="'pk-list-' + filter" class="pk-list">
        <div
          v-for="t in rows"
          :key="keyOf(t)"
          class="pk-row"
          :class="{ 'is-picked': picked === keyOf(t), 'is-done': stateOf(t) === 'done' }"
          @click="pick(t)"
        >
          <div class="pk-row-main">
            <div class="pk-row-title">{{ rowTitle(t) }}</div>
            <div class="pk-row-sub">
              <span class="pk-source">
                <span class="pk-kind">{{ kindOf(t).toUpperCase() }}</span>
                <span v-if="siteOf(t)" class="pk-site">{{ siteOf(t) }}</span>
              </span>
              <span
                v-for="(tag, i) in tagsOf(t)"
                :key="i"
                class="badge"
                :class="tag.cls"
              >{{ tag.text }}</span>
              <span
                v-if="promoOf(t)"
                class="pk-promo"
                :class="{ 'is-free': isFree(t) }"
              >促销 {{ promoOf(t) }}</span>
            </div>
          </div>

          <button
            class="pk-btn"
            :class="{ 'is-done': stateOf(t) === 'done' }"
            type="button"
            :disabled="!!stateOf(t)"
            :aria-label="`${btnText(t)}：${rowTitle(t)}`"
            @click.stop="submit(t)"
          >
            <span
              v-if="stateOf(t) === 'busy'"
              class="spinner spinner-sm"
              aria-hidden="true"
            />
            {{ btnText(t) }}
          </button>

          <div class="pk-row-stats">
            <div class="pk-stat">
              <div class="pk-stat-top">
                <span class="pk-stat-k">体积</span>
              </div>
              <div class="pk-val-line">
                <span class="pk-stat-v">{{ fmtSize(t.size) }}</span>
              </div>
            </div>
            <div
              class="pk-stat pk-stat-seed"
              :class="heatTone(t)"
              :title="seedTip(t)"
            >
              <div class="pk-stat-top">
                <span class="pk-stat-k">做种</span>
                <span v-if="isLeader(t)" class="pk-leader">做种最多</span>
              </div>
              <div class="pk-val-line">
                <span class="pk-stat-v">{{ seedText(t) }}</span>
                <span class="pk-heat" aria-hidden="true">
                  <i :style="{ width: heatPct(t) }"></i>
                </span>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  </Sheet>
</template>

<style scoped>
.pk-title {
  order: -1;
  flex: none;
  font-size: var(--fs-headline, 1.06rem);
  font-weight: 700;
}

.pk-wrap {
  padding: 0 0 8px;
}

/* ---------- 顶部：番号 + 总数 + 作品名 + 当前排序口径 ---------- */
.pk-head {
  padding: 2px 0 12px;
  border-bottom: 1px solid var(--line);
}
.pk-head-top {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 4px 10px;
}
.pk-num {
  font-family: var(--font-code);
  font-size: var(--fs-title3);
  font-weight: 700;
  line-height: 1.2;
  color: var(--verd);
  letter-spacing: 0.02em;
  font-variant-numeric: tabular-nums;
}
.pk-count {
  margin-left: auto;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  font-variant-numeric: tabular-nums;
}
.pk-sub {
  margin-top: 4px;
  font-size: var(--fs-footnote);
  line-height: 1.45;
  color: var(--tx-2);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
  overflow-wrap: anywhere;
}
.pk-sort {
  margin-top: 6px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

/* ---------- 分类：全部 / BT / PT（沿用 .pk-tab 胶囊语言，带数量） ---------- */
.pk-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 10px;
  padding: 10px 0 2px;
}
.pk-tab {
  position: relative;
  height: 32px;
  min-height: 0;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  border: 1px solid var(--line);
  border-radius: 999px;
  background: var(--bg-2);
  color: var(--tx-2);
  font-family: inherit;
  font-size: var(--fs-caption1);
  line-height: 1;
  cursor: pointer;
}
/* 视觉 32px，命中区撑到 44px */
.pk-tab::after {
  content: '';
  position: absolute;
  inset: -6px -4px;
}
.pk-tab.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--ac);
  font-weight: 600;
}
.pk-tab-n {
  font-family: var(--font-code);
  font-size: var(--fs-caption2);
  font-variant-numeric: tabular-nums;
  opacity: 0.72;
}
.pk-tab:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}

/* ---------- 空结果：给下一步方向 ---------- */
.pk-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 8px;
  padding: 36px 12px 28px;
  text-align: center;
}
.pk-empty-title {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-2);
}
.pk-empty-desc {
  max-width: 30ch;
  font-size: var(--fs-caption1);
  line-height: 1.6;
  color: var(--tx-3);
}

/* ---------- 资源卡：标题 → 来源/规格/促销 → 体积/做种 ---------- */
.pk-list {
  padding: 2px 0 0;
}
.pk-row {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto;
  grid-template-areas:
    'main action'
    'stats stats';
  column-gap: 12px;
  row-gap: 10px;
  margin-top: 10px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: var(--r-m);
  background: var(--bg-2);
  cursor: pointer;
}
.pk-row.is-picked {
  border-color: var(--ac);
}
.pk-row.is-done {
  opacity: 0.62;
}

.pk-row-main {
  grid-area: main;
  min-width: 0;
}
.pk-row-title {
  font-size: var(--fs-callout);
  font-weight: 600;
  line-height: 1.42;
  color: var(--tx-1);
  overflow-wrap: anywhere;
  word-break: break-word;
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.pk-row-sub {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 5px 6px;
  margin-top: 6px;
}
.pk-source {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  min-width: 0;
  max-width: 100%;
  margin-right: 2px;
}
.pk-kind {
  flex: none;
  display: inline-flex;
  align-items: center;
  height: 17px;
  padding: 0 5px;
  border-radius: var(--r-s);
  background: var(--bg-4);
  color: var(--tx-2);
  font-size: var(--fs-caption2);
  font-weight: 700;
  line-height: 1;
  letter-spacing: 0.02em;
}
.pk-site {
  min-width: 0;
  font-size: var(--fs-caption1);
  font-weight: 500;
  color: var(--tx-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
/* 促销专属：与普通规格徽标区分开，FREE 用成功色、折扣用琥珀色 */
.pk-promo {
  display: inline-flex;
  align-items: center;
  height: 17px;
  padding: 0 6px;
  border: 1px solid var(--warn-line);
  border-radius: var(--r-s);
  background: var(--warn-dim);
  color: var(--warn);
  font-size: var(--fs-caption2);
  font-weight: 700;
  line-height: 1;
  white-space: nowrap;
}
.pk-promo.is-free {
  border-color: var(--ok-line);
  background: var(--ok-dim);
  color: var(--ok);
}

/* ---------- 动作按钮：纸白填充 + 墨色字（金色只留给选中态） ---------- */
.pk-btn {
  grid-area: action;
  align-self: center;
  flex: none;
  min-width: 66px;
  min-height: var(--touch-secondary);
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--paper);
  color: var(--ink);
  font-family: inherit;
  font-size: var(--fs-footnote);
  font-weight: 650;
  line-height: 1;
  white-space: nowrap;
  cursor: pointer;
}
.pk-btn:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
.pk-btn:disabled {
  cursor: default;
  opacity: 0.62;
}
.pk-btn.is-done {
  background: var(--ok-dim);
  color: var(--ok);
  border-color: var(--ok-line);
}

/* ---------- 可比数字：体积 / 做种（两列对齐，跨卡纵向好比较） ---------- */
.pk-row-stats {
  grid-area: stats;
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1.5fr);
  gap: 8px 16px;
  padding-top: 10px;
  border-top: 1px solid var(--line);
}
.pk-stat {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
}
.pk-stat-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
  min-height: 17px;
}
.pk-stat-k {
  font-size: var(--fs-caption2);
  line-height: 1;
  color: var(--tx-4);
}
.pk-val-line {
  display: flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.pk-stat-v {
  font-family: var(--font-code);
  font-size: var(--fs-callout);
  font-weight: 600;
  line-height: 1.2;
  color: var(--tx-1);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
}

/* 做种热度：数字为主，色只编码冷热，条表示相对占比 */
.pk-stat-seed.is-hot .pk-stat-v {
  color: var(--ok);
}
.pk-stat-seed.is-few .pk-stat-v {
  color: var(--warn);
}
.pk-stat-seed.is-cold .pk-stat-v {
  color: var(--tx-4);
}
.pk-heat {
  flex: 1 1 40px;
  min-width: 28px;
  max-width: 140px;
  height: 4px;
  border-radius: var(--r-full);
  background: var(--bg-4);
  overflow: hidden;
  align-self: center;
}
.pk-heat i {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--tx-4);
}
.pk-stat-seed.is-hot .pk-heat i {
  background: var(--ok);
}
.pk-stat-seed.is-few .pk-heat i {
  background: var(--warn);
}
.pk-stat-seed.is-cold .pk-heat i {
  background: var(--tx-4);
}
.pk-leader {
  display: inline-flex;
  align-items: center;
  height: 17px;
  padding: 0 5px;
  border-radius: var(--r-s);
  background: var(--ac-dim);
  color: var(--ac);
  font-size: var(--fs-caption2);
  font-weight: 600;
  line-height: 1;
  white-space: nowrap;
}

@media (pointer: coarse) {
  .pk-btn {
    min-height: var(--touch-min);
  }
}

@media (prefers-reduced-motion: no-preference) {
  .pk-row,
  .pk-btn,
  .pk-tab {
    transition: transform var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
      border-color var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
      opacity var(--t-fast) var(--ease);
  }
  .pk-row:active {
    transform: scale(0.995);
  }
  .pk-btn:active:not(:disabled) {
    transform: scale(0.97);
  }
  .pk-tab:active {
    transform: scale(0.96);
  }
  .pk-list,
  .pk-empty {
    animation: pk-in var(--t-fast) var(--ease-out) both;
  }
}
@keyframes pk-in {
  from { opacity: 0; transform: translateY(4px); }
  to { opacity: 1; transform: translateY(0); }
}

@media (prefers-reduced-motion: reduce) {
  .pk-btn .spinner {
    animation-duration: 2s;
  }
}
</style>
