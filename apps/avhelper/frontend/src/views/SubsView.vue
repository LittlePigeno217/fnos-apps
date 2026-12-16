<script setup>
/**
 * 订阅 — 番号卡片墙
 *
 * 2026-12-14 二次改版。
 *
 * ⚠️ 为什么不再按订阅分组
 * ------------------------------------------------------------
 * 第一版把每个订阅做成一个分组，里面放该订阅命中的卡片。但用户看的是
 * 『有哪些影片』，不是『哪个订阅出了几条』—— 同一个番号被多个订阅命中时
 * 还会重复出现两张卡。分组挡在中间纯属多余。
 *
 * 现在：所有命中按番号合并成一个卡片墙（同广场口径），一张卡 = 一个番号。
 * 订阅管理收到顶部一行摘要 + 弹层。
 *
 * ⚠️ 2026-12-14 用户明确要求（第二轮调整）：
 *   - 订阅了就要出现在墙上，不管有没有种子（无种子出占位卡）
 *   - 卡片下面只显示番号，不要体积/做种数/种子数
 *   - 不要顶部「N 个番号 · N 个种子」统计
 *
 * 卡片/封面/详情全部复用广场那套：
 *   - .pt-grid 视觉语言（3:4 竖版）
 *   - coverQueue.queueMissing() 串行补图
 *   - emit('open') → App.vue::openDetail → DetailSheet
 */
import { ref, computed, onMounted } from 'vue'
import { api, mediaUrl } from '../api'
import { toast } from '../store'
import { queueMissing, covers as fillCovers } from '../composables/coverQueue'
import ConfirmDialog from '../components/ConfirmDialog.vue'

const emit = defineEmits(['open'])

const subs = ref([])
const status = ref({ conf: {} })
const newKw = ref('')
const loading = ref(false)
const busy = ref(false)
const checking = ref(false)

/** 订阅管理弹层 */
const showManage = ref(false)
/** 待删除的订阅 */
const delTarget = ref(null)

const enabled = computed(() => !!status.value?.conf?.enabled)
const autoCount = computed(() => subs.value.filter((s) => s.auto_check).length)

/** 定时选项 */
const INTERVALS = [
  { v: 1800, label: '30 分钟' },
  { v: 3600, label: '1 小时' },
  { v: 10800, label: '3 小时' },
  { v: 21600, label: '6 小时' },
  { v: 43200, label: '12 小时' },
  { v: 86400, label: '24 小时' },
]
const PER_ROUND = [
  { v: 3, label: '3' },
  { v: 5, label: '5' },
  { v: 10, label: '10' },
  { v: 20, label: '全部' },
]

const interval = computed({
  get: () => Number(status.value?.conf?.interval || 21600),
  set: (v) => saveConf({ interval: Number(v) }),
})
const perRound = computed({
  get: () => Number(status.value?.conf?.max_per_round || 5),
  set: (v) => saveConf({ max_per_round: Number(v) }),
})

/**
 * 卡片墙数据源 —— 一张卡 = 一个番号。
 *
 * ⚠️ 2026-12-14 用户明确要求：**订阅了就一定要出现在订阅 tab 里，
 *    不要管有没有种子**。
 *
 *    所以走两步：
 *      1. 每个订阅至少生成一张卡（用 keyword 当番号），
 *         哪怕 items 是空的、哪怕还没检查过 —— 订阅本身就是可见事实。
 *      2. 有 items 的再按番号合并种子数（同番号多版本合成一张卡）。
 *
 *    之前只遍历 items，没有快照的订阅整条消失，用户以为订阅没成功。
 */
const cards = computed(() => {
  /** 番号 → 卡片 */
  const map = new Map()
  /** 只用来占位的订阅（没有快照）先记下来，稍后补 */
  const pending = []

  for (const s of subs.value) {
    const kw = String(s.keyword || '').trim()
    const isNew = (s.new_count || 0) > 0
    const items = (s.items || []).filter((it) => String(it?.number || '').trim())

    // 没有任何快照 -> 也要出一张卡，标成「待检查」
    if (!items.length) {
      if (kw) {
        pending.push({
          number: kw,
          title: '',
          size: 0,
          seeders: 0,
          resolution: '',
          has_sub: false,
          is_uncensored: false,
          cover: '',
          torrents: 0,
          empty: true,
          isNew: false,
          sources: [kw],
          last_check: s.last_check || '',
          hit: s.last_hit || 0,
        })
      }
      continue
    }

    for (const it of items) {
      const num = String(it.number).trim()

      const prev = map.get(num)
      if (!prev) {
        map.set(num, {
          ...it,
          number: num,
          torrents: 1,
          has_sub: !!it.has_sub,
          is_uncensored: !!it.is_uncensored,
          empty: false,
          sources: [kw],
          isNew,
        })
        continue
      }

      prev.torrents += 1
      prev.has_sub = prev.has_sub || !!it.has_sub
      prev.is_uncensored = prev.is_uncensored || !!it.is_uncensored
      prev.isNew = prev.isNew || isNew
      if (kw && !prev.sources.includes(kw)) prev.sources.push(kw)
      // 做种多的当主展示
      if (Number(it.seeders || 0) > Number(prev.seeders || 0)) {
        const t = prev.torrents
        const src = prev.sources
        const nw = prev.isNew
        map.set(num, {
          ...it,
          number: num,
          torrents: t,
          has_sub: prev.has_sub || !!it.has_sub,
          is_uncensored: prev.is_uncensored || !!it.is_uncensored,
          sources: src,
          isNew: nw,
          empty: false,
        })
      }
    }
  }

  // 合并：有快照的在前，占位卡在后
  const ready = [...map.values()]
  // 占位卡如果已经被其它订阅的快照覆盖（同番号），就不用再占一次
  const extra = pending.filter((p) => !map.has(p.number))

  ready.sort(
    (a, b) =>
      (b.isNew ? 1 : 0) - (a.isNew ? 1 : 0) ||
      Number(b.seeders || 0) - Number(a.seeders || 0),
  )
  return [...ready, ...extra]
})

function fmtTime(v) {
  if (!v) return '从未'
  try {
    const d = new Date(String(v).replace(' ', 'T'))
    if (isNaN(d.getTime())) return String(v).slice(0, 16)
    const p = (n) => String(n).padStart(2, '0')
    return `${d.getMonth() + 1}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
  } catch {
    return String(v).slice(0, 16)
  }
}

/** 封面：快照自带 → 补图队列（与广场同口径） */
function coverOf(c) {
  const own = c?.cover || ''
  if (own) return own
  return fillCovers.value[String(c?.number || '')] || ''
}

async function load() {
  loading.value = true
  try {
    const [d, st] = await Promise.all([api.listSubs(), api.subsStatus()])
    subs.value = d.subs || []
    status.value = st || { conf: {} }

    // 补封面：有快照的用快照项，没快照的也要补 ——
    // 封面是按番号查的（javdb），跟有没有种子无关，
    // 之前只排 items，导致「订阅了但没种子」的卡连封面都没有，很空。
    const all = []
    for (const s of subs.value) {
      const items = (s.items || []).filter((it) => String(it?.number || '').trim())
      if (items.length) {
        all.push(...items)
      } else if (s.keyword) {
        all.push({ number: String(s.keyword).trim(), cover: '' })
      }
    }
    queueMissing(all)
  } catch (e) {
    toast(e.message || '读取订阅失败', 'error')
  } finally {
    loading.value = false
  }
}

async function saveConf(patch) {
  busy.value = true
  try {
    await api.saveSubsConf(patch)
    await load()
  } catch (e) {
    toast(e.message || '保存失败', 'error')
  } finally {
    busy.value = false
  }
}

async function toggleScheduler() {
  await saveConf({ enabled: !enabled.value })
  toast(enabled.value ? '已开启定时检查' : '已关闭定时检查', 'success')
}

async function add() {
  const k = newKw.value.trim()
  if (!k || busy.value) return
  busy.value = true
  try {
    await api.addSub(k)
    newKw.value = ''
    toast(`已订阅 ${k}`, 'success')
    await load()
  } catch (e) {
    toast(e.message || '添加失败', 'error')
  } finally {
    busy.value = false
  }
}

async function doRemove() {
  const s = delTarget.value
  if (!s) return
  busy.value = true
  try {
    await api.delSub(s.id)
    toast(`已删除 ${s.keyword}`, 'success')
    delTarget.value = null
    await load()
  } catch (e) {
    toast(e.message || '删除失败', 'error')
  } finally {
    busy.value = false
  }
}

async function toggleAuto(s) {
  const next = !s.auto_check
  s.auto_check = next ? 1 : 0
  try {
    await api.setSubAuto(s.id, next)
    await load()
  } catch (e) {
    s.auto_check = next ? 0 : 1
    toast(e.message || '操作失败', 'error')
  }
}

/** 单个订阅立即检查 */
async function checkOne(s) {
  if (checking.value) return
  checking.value = true
  try {
    const r = await api.checkSub(s.id)
    const total = r.total || 0
    if (r.new > 0) {
      toast(`${s.keyword}：发现 ${r.new} 条新资源`, 'success', 4000)
    } else if (r.first) {
      toast(`${s.keyword}：命中 ${total} 条（首次检查，作为基线）`, 'info')
    } else {
      toast(`${s.keyword}：命中 ${total} 条，无新增`, 'info')
    }
    await load()
  } catch (e) {
    toast(e.message || '检查失败', 'error')
  } finally {
    checking.value = false
  }
}

/** 全部检查 */
async function checkAll() {
  if (checking.value) return
  checking.value = true
  try {
    const r = await api.checkSubs()
    toast(
      `检查 ${r.checked || 0} 个，命中 ${r.hit || 0} 个` +
        (r.new ? `，${r.new} 个有新资源` : ''),
      r.hit ? 'success' : 'info',
      4000,
    )
    await load()
  } catch (e) {
    toast(e.message || '检查失败', 'error')
  } finally {
    checking.value = false
  }
}

/** 点卡片 → 进影片详情 */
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

onMounted(load)
</script>

<template>
  <div class="subs">
    <!-- 定时条 -->
    <div class="sched" :class="{ on: enabled }">
      <div class="sched-head">
        <div class="sched-main">
          <span class="dot" />
          <span class="sched-title">{{ enabled ? '定时检查已开启' : '定时检查已关闭' }}</span>
          <span v-if="enabled" class="sched-ter">每 {{ (INTERVALS.find(i => i.v === interval) || {}).label || '6 小时' }}</span>
        </div>
        <div class="sched-btns">
          <button class="btn btn-sm" :disabled="checking || !subs.length" @click="checkAll">
            {{ checking ? '检查中' : '全部检查' }}
          </button>
          <button class="btn btn-sm" :disabled="busy" @click="toggleScheduler">
            {{ enabled ? '关闭' : '开启' }}
          </button>
        </div>
      </div>

      <div class="sched-opts" :class="{ off: !enabled }">
        <label class="opt">
          <span>每</span>
          <select v-model="interval" class="sel" :disabled="!enabled || busy">
            <option v-for="o in INTERVALS" :key="o.v" :value="o.v">{{ o.label }}</option>
          </select>
        </label>
        <label class="opt">
          <span>每轮</span>
          <select v-model="perRound" class="sel" :disabled="!enabled || busy">
            <option v-for="o in PER_ROUND" :key="o.v" :value="o.v">{{ o.label }}</option>
          </select>
          <span>个</span>
        </label>
        <span class="opt-ter">{{ autoCount }} 个参与</span>
      </div>
    </div>

    <!-- 添加 + 管理入口 -->
    <div class="add">
      <input v-model="newKw" class="input" placeholder="输入番号或关键词" @keyup.enter="add" />
      <button class="btn btn-primary" :disabled="!newKw.trim() || busy" @click="add">订阅</button>
      <!--
        管理按钮不加 btn-sm：.btn-sm 是 32px，而 .btn / .input 都是
        var(--touch-min) 44px，混用会矮一截、上下不齐。
        同一行里三个控件统一用默认 .btn 高度。
      -->
      <button class="btn manage-btn" @click="showManage = true">
        管理 {{ subs.length }}
      </button>
    </div>

    <!-- 卡片墙 -->
    <div v-if="loading" class="empty">读取中…</div>

    <div v-else-if="!subs.length" class="empty">
      <div class="empty-icon">📌</div>
      <p>还没有订阅</p>
      <p class="text-xs">订阅番号后可以定期检查是否有新资源</p>
    </div>

    <div v-else class="pt-grid">
      <div
        v-for="c in cards"
        :key="c.number"
        class="pt-card"
        :class="{ 'is-empty': c.empty }"
        @click="openMovie(c)"
      >
        <div class="pt-cover">
          <img
            v-if="coverOf(c)"
            :src="mediaUrl(coverOf(c))"
            :alt="c.number"
            referrerpolicy="no-referrer"
            loading="lazy"
          />
          <div v-else class="pt-cover-ph">
            <span class="pt-ph-num">{{ c.number }}</span>
          </div>

          <div class="pt-badges">
            <span v-if="c.has_sub" class="pt-badge b-cn">中字</span>
            <span v-if="c.is_uncensored" class="pt-badge b-unc">无码</span>
            <span
              v-else-if="(c.resolution || '').toLowerCase() === '4k'"
              class="pt-badge b-4k"
            >4K</span>
          </div>

          <div class="pt-badges right">
            <span v-if="c.isNew" class="pt-badge b-new">NEW</span>
          </div>
        </div>

        <div class="pt-info">
          <div class="pt-num">{{ c.number }}</div>
          <!--
            种子数：这张卡背后有几条种子（同番号多版本合并计数）。
            体积/做种数用户不要，只要「几个种子」。
            0 条就写 0，不留空 —— 用户要能看出这个订阅还没命中。
          -->
          <div class="pt-cnt">{{ c.torrents }} 个种子</div>
        </div>
      </div>
    </div>

    <!-- ============== 订阅管理弹层 ============== -->
    <div v-if="showManage" class="sheet-mask" @click.self="showManage = false">
      <div class="sheet">
        <div class="sheet-head">
          <span class="sheet-title">订阅管理</span>
          <button class="sheet-close" @click="showManage = false">✕</button>
        </div>

        <div class="sheet-body">
          <div v-if="!subs.length" class="empty-sm">还没有订阅</div>

          <div v-for="s in subs" :key="s.id" class="row">
            <div class="row-main">
              <div class="row-kw">{{ s.keyword }}</div>
              <div class="row-meta">
                <template v-if="s.items && s.items.length">{{ s.items.length }} 条快照</template>
                <template v-else>无快照</template>
                · 查过 {{ s.check_count || 0 }} 次 · {{ fmtTime(s.last_check) }}
              </div>
            </div>

            <div class="row-right">
              <label class="sw" :title="s.auto_check ? '参与定时检查' : '不参与'">
                <input type="checkbox" :checked="!!s.auto_check" @change="toggleAuto(s)" />
                <span>定时</span>
              </label>
              <button class="btn btn-sm" :disabled="checking" @click="checkOne(s)">检查</button>
              <button class="btn btn-sm btn-ghost" :disabled="busy" @click="delTarget = s">
                删除
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- 删除确认（用项目自有 ConfirmDialog，不用原生 confirm） -->
    <ConfirmDialog
      :model-value="!!delTarget"
      title="删除订阅"
      :message="`确定删除订阅「${delTarget?.keyword || ''}」？`"
      detail="只删订阅记录，已下载的文件不受影响"
      confirm-text="删除"
      danger
      :loading="busy"
      @update:model-value="(v) => { if (!v) delTarget = null }"
      @confirm="doRemove"
    />
  </div>
</template>

<style scoped>
.subs {
  padding: 12px 14px calc(14px + var(--safe-b, 0px));
  max-width: 900px;
  margin: 0 auto;
}

/* ---------- 定时条 ---------- */
.sched {
  border-radius: 14px;
  background: var(--card, #1a1a1c);
  border: 1px solid var(--line, #2c2c2e);
  margin-bottom: 9px;
  overflow: hidden;
}

.sched.on {
  border-color: var(--ac, #4a9eff);
}

.sched-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 11px 13px;
}

.sched-main {
  display: flex;
  align-items: center;
  gap: 7px;
  min-width: 0;
  flex-wrap: wrap;
}

.dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #6e6e73;
  flex: 0 0 auto;
}

.sched.on .dot {
  background: #32d74b;
  box-shadow: 0 0 7px #32d74b;
}

.sched-title {
  font-size: 13.5px;
  font-weight: 600;
}

.sched-ter {
  font-size: 11px;
  color: var(--tx-3, #8e8e93);
}

.sched-btns {
  display: flex;
  gap: 6px;
  flex: 0 0 auto;
}

.sched-opts {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 0 13px 11px;
  font-size: 12px;
  color: var(--tx-3, #8e8e93);
}

.sched-opts.off {
  opacity: 0.45;
}

.opt {
  display: flex;
  align-items: center;
  gap: 5px;
}

.sel {
  height: 28px;
  padding: 0 6px;
  border-radius: 8px;
  border: 1px solid var(--line, #2c2c2e);
  background: var(--bg-1, #0d0d0f);
  color: var(--tx-1, #f5f5f7);
  font-size: 12px;
}

.sel:disabled {
  opacity: 0.6;
}

.opt-ter {
  margin-left: auto;
}

/* ---------- 添加 ---------- */
.add {
  display: flex;
  gap: 8px;
  margin-bottom: 9px;
  /* 输入框和按钮都是固定高度，显式居中避免基线对齐造成上下错位 */
  align-items: center;
}

.add .input {
  flex: 1;
  min-width: 0;
}

.manage-btn {
  flex: 0 0 auto;
  white-space: nowrap;
}

.empty {
  text-align: center;
  padding: 46px 0;
  color: var(--tx-3, #8e8e93);
  font-size: 13px;
}

.empty-icon {
  font-size: 30px;
  margin-bottom: 8px;
}

.empty-sm {
  padding: 26px 0;
  text-align: center;
  font-size: 12px;
  color: var(--tx-3, #8e8e93);
}

.text-xs {
  font-size: 11.5px;
  margin-top: 4px;
}

/* 空态里的「立即检查」按钮 */
.check-now {
  margin-top: 16px;
}

/* 没种子的订阅占位卡：只降边框饱和度，封面照常显示 */
.pt-card.is-empty .pt-cover {
  box-shadow: inset 0 0 0 1px var(--bd);
}

/* ---------- 卡片墙（与广场同一视觉语言） ---------- */
.pt-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(105px, 1fr));
  gap: 11px 9px;
}

.pt-card {
  cursor: pointer;
  transition: transform 0.12s ease;
}

.pt-card:active {
  transform: scale(0.97);
}

.pt-cover {
  position: relative;
  aspect-ratio: 377 / 538;
  border-radius: 9px;
  overflow: hidden;
  background: var(--bg-2, #1c1c1e);
}

.pt-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  /*
   * 贴右：javdb 的封面是「封套展开图」，左边是封底/书脊，
   * 右边才是正面封面。不贴右会取到中间一条，看着像被裁歪了。
   * 与广场 PtSquareView 的 .pt-cover img 完全一致。
   */
  object-position: 100% 50%;
  display: block;
}

.pt-cover-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 6px;
  text-align: center;
}

.pt-ph-num {
  font-size: 11px;
  font-weight: 700;
  color: var(--tx-3);
  word-break: break-all;
  line-height: 1.3;
}

.pt-badges {
  position: absolute;
  top: 4px;
  left: 4px;
  display: flex;
  gap: 3px;
}

.pt-badges.right {
  left: auto;
  right: 4px;
}

.pt-badge {
  font-size: 9px;
  padding: 1px 4px;
  border-radius: 4px;
  font-weight: 600;
  line-height: 1.4;
}

.b-cn {
  background: rgba(48, 209, 88, 0.92);
  color: #000;
}

.b-4k {
  background: rgba(191, 90, 242, 0.92);
  color: #fff;
}

.b-unc {
  background: rgba(255, 159, 10, 0.92);
  color: #000;
}

.b-new {
  background: #32d74b;
  color: #000;
}

.pt-info {
  padding: 5px 1px 0;
}

.pt-num {
  font-size: 13px;
  font-weight: 700;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* 种子数：番号下面一行小字，和广场的 pt-sub 同口径 */
.pt-cnt {
  margin-top: 2px;
  font-size: 11px;
  color: var(--tx-3);
  font-variant-numeric: tabular-nums;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

/* ---------- 管理弹层 ---------- */
.sheet-mask {
  position: fixed;
  inset: 0;
  z-index: 200;
  background: rgba(0, 0, 0, 0.55);
  display: flex;
  align-items: flex-end;
  justify-content: center;
}

.sheet {
  width: 100%;
  max-width: 620px;
  max-height: 78vh;
  display: flex;
  flex-direction: column;
  background: var(--bg-1, #131315);
  border-radius: 18px 18px 0 0;
  padding-bottom: var(--safe-b, 0px);
}

.sheet-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 14px 16px 10px;
  border-bottom: 0.5px solid var(--bd, #2c2c2e);
}

.sheet-title {
  font-size: 15px;
  font-weight: 600;
}

.sheet-close {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  background: var(--bg-2, #1c1c1e);
  color: var(--tx-3, #8e8e93);
  font-size: 13px;
  display: flex;
  align-items: center;
  justify-content: center;
}

.sheet-body {
  overflow-y: auto;
  padding: 4px 16px 16px;
}

.row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 11px 0;
  border-bottom: 0.5px solid var(--bd, #2c2c2e);
}

.row:last-child {
  border-bottom: none;
}

.row-main {
  min-width: 0;
  flex: 1;
}

.row-kw {
  font-size: 13.5px;
  font-weight: 600;
  word-break: break-all;
}

.row-meta {
  font-size: 11px;
  color: var(--tx-3, #8e8e93);
  margin-top: 3px;
}

.row-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: 0 0 auto;
}

.sw {
  display: flex;
  align-items: center;
  gap: 3px;
  cursor: pointer;
  user-select: none;
  font-size: 11px;
  color: var(--tx-3, #8e8e93);
}

.sw input {
  width: 15px;
  height: 15px;
  cursor: pointer;
}

@media (min-width: 560px) {
  .pt-grid {
    grid-template-columns: repeat(auto-fill, minmax(135px, 1fr));
    gap: 14px 12px;
  }
  .sheet {
    border-radius: 18px;
    margin-bottom: 8vh;
  }
  .sheet-mask {
    align-items: center;
  }
}
</style>
