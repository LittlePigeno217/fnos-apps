<script setup>
/**
 * PT 种子详情面板。
 *
 * 设计决策
 * --------
 * 不调站点的「详情接口」，只用列表已经返回的字段。原因：
 *   1. 馒头没有公开的详情 API —— 实测 `/api/torrent/detail` 存在但参数名未知
 *      （id / torrentId / tid / int / str 共 10 种组合全报「參數錯誤」），
 *      `/api/torrent/detailById` 直接 404。MP 自己的实现走网页 `detail/<id>`
 *      路由（mtorrent.py:40），要解析 HTML + 过 Cloudflare。
 *   2. 列表字段其实很全：副标题、文件数、演员、导演、促销、标签、封面都在。
 *   3. 真正缺的只有「文件列表明细」和「截图」，`page_url` 一点就过去了。
 *
 * 所以这里是一个「信息汇总 + 跳站点」面板，零维护、改版不怕。
 */
import { computed } from 'vue'
import Sheet from './Sheet.vue'
import { mediaUrl } from '../api'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  torrent: { type: Object, default: null },
  group: { type: Object, default: null },
})
const emit = defineEmits(['update:modelValue', 'download'])

const open = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})

const t = computed(() => props.torrent || {})
const parsed = computed(() => t.value.parsed || {})

function fmtSize(bytes) {
  const n = Number(bytes || 0)
  if (!n) return '—'
  if (n >= 1024 ** 4) return (n / 1024 ** 4).toFixed(2) + ' TB'
  if (n >= 1024 ** 3) return (n / 1024 ** 3).toFixed(2) + ' GB'
  if (n >= 1024 ** 2) return (n / 1024 ** 2).toFixed(0) + ' MB'
  return (n / 1024).toFixed(0) + ' KB'
}

/** 分辨率 + 编码 */
const resText = computed(() => {
  const r = parsed.value.resolution || ''
  const c = parsed.value.video_codec || ''
  return [r, c].filter(Boolean).join(' · ')
})

/** 文件数 */
const numFiles = computed(() => {
  const n = Number(parsed.value.num_files || 0)
  return n > 0 ? `${n} 个文件` : ''
})

/** 做种/下载/完成 */
const peers = computed(() => {
  const s = Number(t.value.seeders || 0)
  const l = Number(t.value.leechers || 0)
  const c = Number(t.value.completed || 0)
  return { s, l, c }
})

/** 促销剩余时间 */
const promoUntil = computed(() => {
  const p = t.value.promotion || {}
  return p.until || ''
})

/** 演员（馒头 dmmInfo.actressList 已解析进 parsed.actresses） */
const actresses = computed(() => {
  const a = parsed.value.actresses
  return Array.isArray(a) ? a.filter(Boolean) : []
})

const director = computed(() => parsed.value.director || '')

/** 标签：中字 / 4K / AI破解 / 无码 等 */
const tags = computed(() => {
  const out = []
  const p = parsed.value
  if (p.has_sub) out.push({ text: '中字', tone: 'green' })
  if (p.is_ai) out.push({ text: 'AI 破解', tone: 'purple' })
  if (p.is_uncensored) out.push({ text: '无码', tone: 'orange' })
  const r = String(p.resolution || '')
  if (r) out.push({ text: r.toUpperCase(), tone: 'blue' })
  if (p.video_codec) out.push({ text: String(p.video_codec).toUpperCase(), tone: 'gray' })
  return out
})

/** 评分理由（调试用，但也说明为什么推荐这个种） */
const reasons = computed(() => {
  const r = t.value.score_reasons
  return Array.isArray(r) ? r.slice(0, 5) : []
})

function openSite() {
  const u = t.value.page_url
  if (u) window.open(u, '_blank', 'noopener')
}

function doDownload() {
  emit('download', props.torrent, props.group)
  emit('update:modelValue', false)
}
</script>

<template>
  <Sheet v-model="open" title="种子详情">
    <div v-if="torrent" class="td">
      <!-- 封面 -->
      <div v-if="t.cover_hint" class="td-cover">
        <img :src="mediaUrl(t.cover_hint)" :alt="t.title" />
      </div>

      <!-- 标题 -->
      <div class="td-head">
        <div class="td-num">{{ parsed.number || group?.number || '合集' }}</div>
        <div class="td-title">{{ t.title }}</div>
        <div v-if="t.description" class="td-desc">{{ t.description }}</div>
      </div>

      <!-- 标签 -->
      <div v-if="tags.length || t.discount_label" class="td-tags">
        <span v-if="t.discount_label" class="td-tag" :class="t.discount_label === 'FREE' ? 'tone-green' : 'tone-orange'">
          {{ t.discount_label }}
        </span>
        <span v-for="(g, i) in tags" :key="i" class="td-tag" :class="'tone-' + g.tone">{{ g.text }}</span>
      </div>

      <!-- 关键数据 -->
      <div class="td-stats">
        <div class="td-stat">
          <div class="td-stat-k">体积</div>
          <div class="td-stat-v">{{ fmtSize(t.size) }}</div>
        </div>
        <div class="td-stat">
          <div class="td-stat-k">做种</div>
          <div class="td-stat-v c-green">↑{{ peers.s }}</div>
        </div>
        <div class="td-stat">
          <div class="td-stat-k">下载</div>
          <div class="td-stat-v">{{ peers.l }}</div>
        </div>
        <div class="td-stat">
          <div class="td-stat-k">完成</div>
          <div class="td-stat-v">{{ peers.c }}</div>
        </div>
      </div>

      <!-- 明细表 -->
      <div class="td-kv">
        <div class="td-row">
          <span class="td-k">站点</span>
          <span class="td-v">{{ t.site_name }}</span>
        </div>
        <div v-if="resText" class="td-row">
          <span class="td-k">规格</span>
          <span class="td-v">{{ resText }}</span>
        </div>
        <div v-if="numFiles" class="td-row">
          <span class="td-k">文件</span>
          <span class="td-v">{{ numFiles }}</span>
        </div>
        <div v-if="t.created_at" class="td-row">
          <span class="td-k">发布</span>
          <span class="td-v">{{ t.created_at }}</span>
        </div>
        <div v-if="actresses.length" class="td-row">
          <span class="td-k">演员</span>
          <span class="td-v">{{ actresses.join('、') }}</span>
        </div>
        <div v-if="director" class="td-row">
          <span class="td-k">导演</span>
          <span class="td-v">{{ director }}</span>
        </div>
        <div v-if="promoUntil" class="td-row">
          <span class="td-k">促销至</span>
          <span class="td-v">{{ promoUntil }}</span>
        </div>
        <div v-if="t.torrent_id" class="td-row">
          <span class="td-k">种子 ID</span>
          <span class="td-v mono">{{ t.torrent_id }}</span>
        </div>
      </div>

      <!-- 推荐理由 -->
      <div v-if="reasons.length" class="td-reasons">
        <div class="td-r-title">为什么推荐</div>
        <div class="td-r-list">
          <span v-for="(r, i) in reasons" :key="i" class="td-r">{{ r }}</span>
        </div>
      </div>

      <!-- 说明 -->
      <p class="td-note">
        文件列表和截图请点「在站点打开」查看。馒头没有公开的详情接口，站内解析需要过 Cloudflare，容易失效，所以不在这里做。
      </p>

      <!-- 操作 -->
      <div class="td-actions">
        <button class="td-btn td-btn-ghost" @click="openSite" :disabled="!t.page_url">
          在站点打开
        </button>
        <button
                  class="td-btn td-btn-primary td-icon-btn"
                  @click="doDownload"
                  title="推送下载"
                  aria-label="推送下载"
                >
                  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
                    <path d="M12 3v12m0 0l-4-4m4 4l4-4" stroke-linecap="round" stroke-linejoin="round" />
                    <path d="M4 17v3h16v-3" stroke-linecap="round" stroke-linejoin="round" />
                  </svg>
                </button>
      </div>
    </div>

    <div v-else class="td-empty">没有种子数据</div>
  </Sheet>
</template>

<style scoped>
.td {
  padding: 4px 0 24px;
}

/* 封面 */
.td-cover {
  width: 100%;
  max-height: 220px;
  overflow: hidden;
  border-radius: 10px;
  background: var(--bg-2, #1c1c1e);
  margin-bottom: 14px;
  display: flex;
  justify-content: center;
}
.td-cover img {
  max-height: 220px;
  object-fit: contain;
}

/* 标题 */
.td-head {
  margin-bottom: 12px;
}
.td-num {
  font-size: 0.82rem;
  font-weight: 700;
  color: var(--blue, #0a84ff);
  letter-spacing: 0.3px;
}
.td-title {
  font-size: 0.94rem;
  line-height: 1.4;
  margin-top: 4px;
  word-break: break-word;
}
.td-desc {
  font-size: 0.78rem;
  color: var(--text-2, #8e8e93);
  margin-top: 6px;
  line-height: 1.45;
}

/* 标签 */
.td-tags {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  margin-bottom: 14px;
}
.td-tag {
  font-size: 0.68rem;
  padding: 3px 8px;
  border-radius: 5px;
  font-weight: 600;
  line-height: 1.4;
}
.tone-green {
  background: rgba(48, 209, 88, 0.15);
  color: #30d158;
}
.tone-blue {
  background: rgba(10, 132, 255, 0.15);
  color: #0a84ff;
}
.tone-orange {
  background: rgba(255, 159, 10, 0.15);
  color: #ff9f0a;
}
.tone-purple {
  background: rgba(191, 90, 242, 0.15);
  color: #bf5af2;
}
.tone-gray {
  background: rgba(142, 142, 147, 0.15);
  color: #8e8e93;
}

/* 关键数据 */
.td-stats {
  display: grid;
  grid-template-columns: repeat(4, 1fr);
  gap: 8px;
  margin-bottom: 16px;
}
.td-stat {
  background: var(--bg-2, #1c1c1e);
  border-radius: 9px;
  padding: 10px 6px;
  text-align: center;
}
.td-stat-k {
  font-size: 0.66rem;
  color: var(--text-2, #8e8e93);
  margin-bottom: 3px;
}
.td-stat-v {
  font-size: 0.82rem;
  font-weight: 600;
}
.c-green {
  color: #30d158;
}

/* 明细 */
.td-kv {
  border-top: 1px solid var(--line, #2c2c2e);
}
.td-row {
  display: flex;
  gap: 12px;
  padding: 9px 0;
  border-bottom: 1px solid var(--line, #2c2c2e);
  font-size: 0.8rem;
  align-items: baseline;
}
.td-k {
  flex: none;
  width: 62px;
  color: var(--text-2, #8e8e93);
}
.td-v {
  flex: 1;
  min-width: 0;
  word-break: break-word;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 0.76rem;
}

/* 理由 */
.td-reasons {
  margin-top: 16px;
}
.td-r-title {
  font-size: 0.72rem;
  color: var(--text-2, #8e8e93);
  margin-bottom: 6px;
}
.td-r-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.td-r {
  font-size: 0.68rem;
  padding: 3px 8px;
  border-radius: 5px;
  background: var(--bg-2, #1c1c1e);
  color: var(--text-2, #8e8e93);
}

/* 说明 */
.td-note {
  font-size: 0.7rem;
  color: var(--text-2, #8e8e93);
  line-height: 1.5;
  margin: 16px 0 20px;
  opacity: 0.8;
}

/* 操作 */
.td-actions {
  display: flex;
  gap: 10px;
}
.td-btn {
  flex: 1;
  min-height: 44px;
  border-radius: 10px;
  font-size: 0.88rem;
  font-weight: 500;
  cursor: pointer;
  border: 0;
}
.td-icon-btn {
  flex: 0 0 48px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  padding: 0;
}
.td-icon-btn svg {
  width: 18px;
  height: 18px;
  display: block;
}
.td-btn-ghost {
  background: var(--bg-2, #1c1c1e);
  color: var(--blue, #0a84ff);
}
.td-btn-ghost:disabled {
  color: var(--text-2, #8e8e93);
  cursor: default;
}
.td-btn-primary {
  background: var(--blue, #0a84ff);
  color: #fff;
}

.td-empty {
  text-align: center;
  padding: 40px;
  color: var(--text-2, #8e8e93);
  font-size: 0.86rem;
}

@media (max-width: 360px) {
  .td-stats {
    grid-template-columns: repeat(2, 1fr);
  }
}
</style>
