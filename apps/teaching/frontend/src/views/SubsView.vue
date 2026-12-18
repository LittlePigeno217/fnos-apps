<script setup>
/**
 * 订阅 — 番号卡片墙 + 定时检查。
 *
 * 设计约定（用户明确要求过）：
 *   · 订阅了就一定要出现在墙上，不管有没有种子（无种子出占位卡）
 *   · 卡片下面只显示番号 + 种子数，不显示体积/做种
 *   · 不显示顶部统计
 * 卡片/封面/详情复用广场那套：coverQueue 串行补图 + emit('open') → 详情抽屉。
 */
import { ref, computed, onMounted } from 'vue'
import { api, imgUrl } from '../api'
import { toast } from '../store'
import { queueMissing, covers as fillCovers } from '../composables/coverQueue'
import { useBackLayer } from '../composables/mobileBack'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import Sheet from '../components/Sheet.vue'

const emit = defineEmits(['open'])

const subs = ref([])
const status = ref({ conf: {} })
const newKw = ref('')
const loading = ref(true)
const loadError = ref('')
const busy = ref(false)
const checking = ref(false)

const showManage = ref(false)
const delTarget = ref(null)
// 订阅管理弹层接入系统返回：返回键先关弹层，不把底层栏目切走
useBackLayer(showManage)

/** 封面加载失败记录：失败退回番号占位，不显示裂图 */
const brokenCovers = ref({})
function onCoverError(num) {
  brokenCovers.value = { ...brokenCovers.value, [String(num || '')]: true }
}

const enabled = computed(() => !!status.value?.conf?.enabled)
const autoCount = computed(() => subs.value.filter((s) => s.auto_check).length)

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
 * 两步：
 *   1. 每个订阅至少生成一张卡（用 keyword 当番号），哪怕还没检查过。
 *      订阅本身就是可见事实，不能因为没快照就消失。
 *   2. 有 items 的再按番号合并种子数。
 */
const cards = computed(() => {
  const map = new Map()
  const pending = []

  for (const s of subs.value) {
    const kw = String(s.keyword || '').trim()
    const isNew = (s.new_count || 0) > 0
    const items = (s.items || []).filter((it) => String(it?.number || '').trim())

    if (!items.length) {
      if (kw) {
        pending.push({
          number: kw,
          title: '',
          seeders: 0,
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

  const ready = [...map.values()]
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
  loadError.value = ''
  try {
    const [d, st] = await Promise.all([api.listSubs(), api.subsStatus()])
    subs.value = d.subs || []
    status.value = st || { conf: {} }

    // 补封面：有快照的用快照项，没快照的也补 ——
    // 封面按番号查（javdb），跟有没有种子无关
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
    loadError.value = e.message || '读取订阅失败'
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
    toast(e.message || '保存失败', 'err')
  } finally {
    busy.value = false
  }
}

async function toggleScheduler() {
  await saveConf({ enabled: !enabled.value })
  toast(enabled.value ? '已开启定时检查' : '已关闭定时检查', 'ok')
}

async function add() {
  const k = newKw.value.trim()
  if (!k || busy.value) return
  busy.value = true
  try {
    await api.addSub(k)
    newKw.value = ''
    toast(`已订阅 ${k}`, 'ok')
    await load()
  } catch (e) {
    toast(e.message || '添加失败', 'err')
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
    toast(`已删除 ${s.keyword}`, 'ok')
    delTarget.value = null
    await load()
  } catch (e) {
    toast(e.message || '删除失败', 'err')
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
    toast(e.message || '操作失败', 'err')
  }
}

async function checkOne(s) {
  if (checking.value) return
  checking.value = true
  try {
    const r = await api.checkSub(s.id)
    const total = r.total || 0
    if (r.new > 0) {
      toast(`${s.keyword}：发现 ${r.new} 条新资源`, 'ok', 4000)
    } else if (r.first) {
      toast(`${s.keyword}：命中 ${total} 条（首次检查，作为基线）`, 'info')
    } else {
      toast(`${s.keyword}：命中 ${total} 条，无新增`, 'info')
    }
    await load()
  } catch (e) {
    toast(e.message || '检查失败', 'err')
  } finally {
    checking.value = false
  }
}

async function checkAll() {
  if (checking.value) return
  checking.value = true
  try {
    const r = await api.checkSubs()
    toast(
      `检查 ${r.checked || 0} 个，命中 ${r.hit || 0} 个` +
        (r.new ? `，${r.new} 个有新资源` : ''),
      r.hit ? 'ok' : 'info',
      4000,
    )
    await load()
  } catch (e) {
    toast(e.message || '检查失败', 'err')
  } finally {
    checking.value = false
  }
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

onMounted(load)
</script>

<template>
  <div class="subs">
    <!-- 定时条 -->
    <section class="sched" :class="{ on: enabled }" aria-label="定时检查">
      <div class="sched-head">
        <p class="sched-title">
          <span class="dot" aria-hidden="true" />
          {{ enabled ? '定时检查已开启' : '定时检查已关闭' }}
        </p>
        <div class="sched-btns">
          <button class="btn btn-sm btn-ghost" type="button" :disabled="checking || !subs.length" @click="checkAll">
            <span v-if="checking" class="spinner spinner-sm" />
            {{ checking ? '检查中' : '全部检查' }}
          </button>
          <button class="btn btn-sm" type="button" :disabled="busy" @click="toggleScheduler">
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
          <span>每轮查</span>
          <select v-model="perRound" class="sel" :disabled="!enabled || busy">
            <option v-for="o in PER_ROUND" :key="o.v" :value="o.v">{{ o.label }}</option>
          </select>
          <span>个</span>
        </label>
        <span class="opt-ter">{{ autoCount }} 个参与</span>
      </div>
    </section>

    <!-- 添加 + 管理 -->
    <form class="add" @submit.prevent="add">
      <label class="sr-only" for="sub-kw">番号或关键词</label>
      <input
        id="sub-kw"
        v-model="newKw"
        class="input"
        type="text"
        placeholder="输入番号或关键词"
        autocomplete="off"
      />
      <button class="btn btn-primary" type="submit" :disabled="!newKw.trim() || busy">
        {{ busy ? '处理中' : '订阅' }}
      </button>
      <button class="btn btn-ghost manage-btn" type="button" @click="showManage = true">
        管理 {{ subs.length }}
      </button>
    </form>

    <!-- 卡片墙 -->
    <div v-if="loading" class="loading-row">
      <span class="spinner"></span><span>读取中…</span>
    </div>

    <div v-else-if="loadError" class="errbar">
      <span>{{ loadError }}</span>
      <button class="btn btn-sm btn-ghost" type="button" @click="load">重试</button>
    </div>

    <div v-else-if="!subs.length" class="empty">
      <p class="empty-title">还没有订阅</p>
      <p class="empty-desc">订阅番号后，可以定期检查有没有新的种子。订阅不会自动下载。</p>
    </div>

    <ul v-else class="pt-grid archive-grid">
      <li v-for="(c, i) in cards" :key="c.number" class="pt-card" :class="{ 'is-empty': c.empty }">
        <button
          class="pt-hit"
          type="button"
          :aria-label="'查看 ' + c.number + ' 详情'"
          @click="openMovie(c)"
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
            <span v-else class="pt-cover-ph">{{ c.number }}</span>

            <span class="pt-badges">
              <span v-if="c.has_sub" class="pt-badge b-cn">中字</span>
              <span v-if="c.is_uncensored" class="pt-badge b-unc">无码</span>
            </span>

            <span class="pt-badges right">
              <span v-if="c.isNew" class="pt-badge b-new">NEW</span>
            </span>

            <!-- 底部信息浮层：标题 / 番号 / 种子数（与广场海报一致） -->
            <span class="pt-overlay">
              <span v-if="c.title" class="pt-title clamp-2" :title="c.title">{{ c.title }}</span>
              <span class="pt-num-row">
                <span class="pt-num">{{ c.number }}</span>
              </span>
              <span class="pt-foot-row">
                <span class="pt-spec">{{ c.empty ? '待检查' : `${c.torrents} 个种子` }}</span>
              </span>
            </span>
          </span>
        </button>
      </li>
    </ul>

    <!-- ============== 订阅管理弹层（统一 Sheet：返回层 / ESC / 焦点圈定 / 离场动画） ============== -->
    <Sheet v-model="showManage" title="订阅管理">
      <div class="mgr">
        <p v-if="!subs.length" class="mgr-empty">还没有订阅</p>

        <ul v-else class="mgr-list">
          <li v-for="s in subs" :key="s.id" class="mgr-row">
            <div class="mgr-main">
              <p class="mgr-kw">{{ s.keyword }}</p>
              <p class="mgr-meta">
                {{ s.items && s.items.length ? `${s.items.length} 条快照` : '无快照' }}
                · 查过 {{ s.check_count || 0 }} 次 · {{ fmtTime(s.last_check) }}
              </p>
            </div>

            <div class="mgr-right">
              <label class="auto-toggle" :title="s.auto_check ? '参与定时检查' : '不参与定时检查'">
                <input
                  type="checkbox"
                  class="sw"
                  :checked="!!s.auto_check"
                  :aria-label="`定时检查 ${s.keyword}`"
                  @change="toggleAuto(s)"
                />
                <span class="auto-label">定时</span>
              </label>
              <button class="btn btn-sm btn-ghost" type="button" :disabled="checking" @click="checkOne(s)">
                检查
              </button>
              <button class="btn btn-sm btn-danger" type="button" :disabled="busy" @click="delTarget = s">
                删除
              </button>
            </div>
          </li>
        </ul>
      </div>
    </Sheet>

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
  padding: 12px 16px 32px;
  max-width: 900px;
  margin: 0 auto;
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

/* ---------- 定时条 ---------- */
.sched {
  border-radius: var(--r-m);
  background: var(--bg-2);
  border: 1px solid var(--bd);
  margin-bottom: 10px;
  overflow: hidden;
}
.sched.on {
  border-color: var(--ac-dim-strong);
  box-shadow: inset 0 1px 0 rgba(227, 179, 65, 0.08);
}

.sched-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  padding: 11px 13px;
  flex-wrap: wrap;
}

.sched-title {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--tx-4);
  flex: none;
}
.sched.on .dot {
  background: var(--verd);
}

.sched-btns {
  display: flex;
  gap: 6px;
  flex: none;
}

.sched-opts {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  padding: 0 13px 12px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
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
  height: 30px;
  padding: 0 6px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: var(--bg-1);
  color: var(--tx-1);
  font-size: var(--fs-caption1);
}
.sel:disabled {
  opacity: 0.6;
}
.opt-ter {
  margin-left: auto;
  font-family: var(--font-code);
}

/* ---------- 添加 ---------- */
.add {
  display: flex;
  gap: 8px;
  margin-bottom: 16px;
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

/* ---------- 卡片墙：融合式海报（与广场一致，列数统一走全局 .archive-grid） ---------- */
.pt-grid {
  list-style: none;
  padding: 0;
  margin: 0;
}
.pt-card {
  position: relative;
  min-width: 0;
  border-radius: var(--r-m);
  background: var(--bg-3);
  overflow: hidden;
  box-shadow: var(--sh-1);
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
.pt-cover {
  position: relative;
  display: block;
  width: 100%;
  aspect-ratio: 377 / 538;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
  background: var(--bg-2);
}
.pt-card.is-empty .pt-cover {
  border-style: dashed;
}
.pt-cover img {
  width: 100%;
  height: 100%;
  object-fit: cover;
  /* 贴右：取封套展开图的右半边（封面） */
  object-position: 100% 50%;
  display: block;
}
.pt-cover-ph {
  position: absolute;
  inset: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 30px 10px 60px; /* 避开顶部角标和底部信息浮层 */
  text-align: center;
  font-family: var(--font-code);
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-4);
  word-break: break-all;
  line-height: 1.35;
}
.pt-badges {
  position: absolute;
  z-index: 3;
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
  font-size: var(--fs-caption2);
  padding: 1px 4px;
  border-radius: var(--r-s);
  font-weight: 600;
  line-height: 1.5;
}
.b-cn {
  background: var(--verd);
  color: var(--ink);
}
.b-unc {
  background: var(--lamp);
  color: var(--ink);
}
.b-new {
  background: var(--lamp);
  color: var(--ink);
}
/* 底部信息浮层：标题/番号/种子数叠在封面上 */
.pt-overlay {
  position: absolute;
  inset: 0;
  z-index: 2;
  padding: 20px 6px 6px;
  display: flex;
  flex-direction: column;
  justify-content: flex-end;
  pointer-events: none;
}
.pt-overlay::before {
  content: "";
  position: absolute;
  left: 0;
  right: 0;
  bottom: 0;
  height: 96px;
  background: linear-gradient(to top, rgba(4, 5, 7, 0.94) 0%, rgba(4, 5, 7, 0.78) 42%, transparent 100%);
  pointer-events: none;
}
.pt-title {
  position: relative;
  font-size: var(--fs-caption1);
  line-height: 1.35;
  color: #fff;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.55);
}
.pt-num-row {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pt-num {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption1);
  font-weight: 700;
  color: #fff;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-shadow: 0 1px 2px rgba(0, 0, 0, 0.5);
}
.pt-foot-row {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.pt-spec {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  font-size: var(--fs-caption2);
  color: rgba(255, 255, 255, 0.9);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---------- 管理弹层内容（外框/遮罩/动能由 Sheet 统一提供） ---------- */
.mgr {
  padding-bottom: 4px;
}
.mgr-empty {
  padding: 30px 0;
  text-align: center;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}

.mgr-list {
  list-style: none;
  padding: 0;
  margin: 0;
}
.mgr-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  padding: 12px 0;
  border-bottom: 1px solid var(--bd);
  flex-wrap: wrap;
}
.mgr-row:last-child {
  border-bottom: none;
}
.mgr-main {
  min-width: 0;
  flex: 1 1 160px;
}
.mgr-kw {
  font-family: var(--font-code);
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
  word-break: break-all;
}
.mgr-meta {
  margin-top: 3px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.5;
}
.mgr-right {
  display: flex;
  align-items: center;
  gap: 6px;
  flex: none;
  flex-wrap: wrap;
}

/* 定时开关：复用全局 .sw 胶囊开关（48×28 滑块），整行 label 可点、触屏 ≥44px */
.auto-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  min-height: var(--touch-secondary);
  padding: 0 2px;
  cursor: pointer;
  user-select: none;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.auto-label {
  line-height: 1;
}
.auto-toggle .sw:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
@media (pointer: coarse) {
  .auto-toggle {
    min-height: var(--touch-min);
  }
}
@media (prefers-reduced-motion: reduce) {
  .auto-toggle .sw,
  .auto-toggle .sw::after {
    transition: none;
  }
}
</style>
