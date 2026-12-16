<script setup>
/**
 * 缓存 — 上限配置、占用显示、清理。
 *
 * ⚠️ 2026-12-09 新增，对齐原插件 cache_max_gb
 * ------------------------------------------------------------
 * 原插件只有一个缓存配置项 `cache_max_gb`（默认 1GB），但底层治理很完整：
 *   三层清理：过期 → 孤儿 → 超上限按最旧淘汰
 *   白名单：只删 images/meta/cache，绝不碰 bin/ 和 teaching.db*
 *   体积统计放后台线程，热路径不等磁盘
 *
 * 这个面板就展示这三件事：上限怎么设、现在占多少、怎么清。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { useDirty } from './useDirty'
import { pickDirectory } from './useDirPicker'

const loading = ref(true)
const saving = ref(false)
const busy = ref('')
const maxGb = ref(1)
const status = ref({ size: 0, size_text: '—', limit: 0, limit_text: '—', used_pct: 0 })
const roots = ref([])
const minGb = ref(0.1)
const cacheRoot = ref('')
const defaultCacheRoot = ref('/cache')
const confirmPurge = ref(false)

/** 占用百分比条：超 80% 变黄，超 95% 变红 */
const barTone = computed(() => {
  const p = status.value.used_pct || 0
  if (p >= 95) return 'is-danger'
  if (p >= 80) return 'is-warn'
  return ''
})

/** 条宽：最少给 2%，让「几乎空」也能看见一点 */
const barWidth = computed(() => {
  const p = Math.max(Number(status.value.used_pct) || 0, 0)
  return `${Math.min(p, 100).toFixed(1)}%`
})

/** 缓存路径按用途标注：把后端给的完整路径整理成「用途 + 路径」清单 */
const CACHE_DIR_LABELS = {
  images: '封面 / 剧照 / 长图',
  meta: '番号元数据',
  cache: '详情缓存',
  detailcache: '长图地址缓存',
}
const pathItems = computed(() => {
  const cr = String(cacheRoot.value || '').replace(/\/+$/, '')
  return (roots.value || []).map((raw) => {
    const path = String(raw)
    const name = path.split('/').filter(Boolean).pop() || ''
    let label = CACHE_DIR_LABELS[name] || '缓存数据'
    // 图片缓存根目录（可更换的那一个）单独强调，和普通刮削目录区分开
    if (name === 'images' && cr && path === `${cr}/images`) {
      label = '图片缓存（可更换目录）'
    }
    return { path, label }
  })
})

const { dirty, markSaved } = useDirty(() => ({ maxGb: maxGb.value, cacheRoot: cacheRoot.value }))

async function load() {
  loading.value = true
  try {
    const d = await api.cache()
    maxGb.value = d.max_gb ?? 1
    status.value = d.status || status.value
    roots.value = d.roots || []
    minGb.value = d.min_gb ?? 0.1
    cacheRoot.value = String(d.cache_root || '')
    defaultCacheRoot.value = String(d.default_cache_root || '/cache')
    markSaved()
  } catch (e) {
    toast(e.message || '读取缓存状态失败')
  } finally {
    loading.value = false
  }
}

async function save() {
  const gb = Number(maxGb.value)
  if (!Number.isFinite(gb) || gb <= 0) {
    toast(`请填一个大于 0 的数字（最小 ${minGb.value} GB）`)
    return
  }
  if (gb < minGb.value) {
    toast(`上限不能小于 ${minGb.value} GB`)
    return
  }

  saving.value = true
  try {
    const d = await api.saveCache(gb, cacheRoot.value.trim())
    maxGb.value = d.max_gb
    status.value = d.status || status.value
    if (d.cache_root !== undefined) cacheRoot.value = String(d.cache_root || '')
    if (d.roots) roots.value = d.roots
    markSaved()
    toast(d.message || '已保存')
  } catch (e) {
    toast(e.message || '保存失败')
  } finally {
    saving.value = false
  }
}

async function browseCacheRoot() {
  const r = await pickDirectory('选择图片缓存目录')
  if (r.ok) cacheRoot.value = r.path
  else if (r.msg) toast(r.msg, 'err')
}

/** 清空缓存（危险：会把图片和元数据缓存全删） */
async function doPurge() {
  busy.value = 'purge'
  try {
    const d = await api.purgeCache()
    status.value = d.status || status.value
    toast(d.message || '已清理')
  } catch (e) {
    toast(e.message || '清理失败')
  } finally {
    busy.value = ''
    confirmPurge.value = false
  }
}

/** 容量治理：只淘汰到上限以内，不全删 */
async function doClean() {
  busy.value = 'clean'
  try {
    const d = await api.cleanCache()
    status.value = d.status || status.value
    toast(d.message || '已处理')
  } catch (e) {
    toast(e.message || '处理失败')
  } finally {
    busy.value = ''
  }
}

onMounted(load)
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <!-- 占用情况 -->
      <section class="sec">
        <div class="sec-title">缓存占用</div>

        <div class="card">
          <div class="usage">
            <div class="usage-head">
              <span class="usage-size">{{ status.size_text }}</span>
              <span class="usage-limit">/ {{ status.limit_text }}</span>
            </div>
            <div class="bar">
              <div class="bar-fill" :class="barTone" :style="{ width: barWidth }"></div>
            </div>
            <div class="usage-pct">{{ status.used_pct }}% 已用</div>
          </div>

          <div class="path-block">
            <div class="row-label">缓存路径</div>
            <ul class="path-list">
              <li v-for="item in pathItems" :key="item.path" class="path-item">
                <span class="path-label">{{ item.label }}</span>
                <code class="path-value">{{ item.path }}</code>
              </li>
              <li v-if="!pathItems.length" class="path-item path-empty">—</li>
            </ul>
          </div>
        </div>

        <p class="note">
          缓存包含影片封面、背景图、番号详情和长图地址，分几类存在上面的目录里。
          图片缓存目录可以更换；其余是刮削产生的中间文件，随应用数据目录走。
          体积统计在后台算，刚打开时可能显示上一次的数字。
        </p>
      </section>

      <!-- 上限 -->
      <section class="sec">
        <div class="sec-title">上限</div>

        <div class="card">
          <div class="field">
            <label class="field-label">图片缓存目录</label>
            <div class="input-row">
              <div class="dir-pick-row">
                <input
                  v-model="cacheRoot"
                  type="text"
                  class="input"
                  style="flex:1 1 auto;min-width:0"
                  :placeholder="defaultCacheRoot"
                  autocomplete="off"
                  spellcheck="false"
                />
                <button type="button" class="dir-browse" @click="browseCacheRoot">浏览</button>
              </div>
            </div>
            <span class="field-hint">
              留空使用默认 {{ defaultCacheRoot }}。只影响新下载的封面，
              旧缓存不会自动搬过去；要删旧文件请点下面的「清空全部缓存」。
              重启应用后设置依然有效。
            </span>
          </div>

          <div class="field">
            <label class="field-label">缓存上限（GB）</label>
            <div class="input-row">
              <input
                v-model="maxGb"
                type="number"
                class="input"
                :min="minGb"
                step="0.5"
                placeholder="1"
              />
              <span class="input-unit">GB</span>
            </div>
            <span class="field-hint">
              超过上限时按最旧的文件自动淘汰（每天凌晨跑一次）。
              最小 {{ minGb }} GB，留空按 1 GB 处理。实测长期占用不到 0.3 GB。
            </span>
          </div>
        </div>

        <div class="btn-row" data-savebar :class="{ 'dirty-dock': dirty }">
          <button class="btn-primary" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存' }}
          </button>
        </div>
      </section>

      <!-- 清理 -->
      <section class="sec">
        <div class="sec-title">清理</div>

        <div class="card">
          <button class="row-btn" :disabled="!!busy" @click="doClean">
            <span class="row-btn-text">
              <span class="row-label">清理超出上限的部分</span>
              <span class="row-hint">只删到上限以内，保留最近使用的缓存</span>
            </span>
            <span v-if="busy === 'clean'" class="spinner"></span>
            <svg v-else class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>

          <button class="row-btn is-danger" :disabled="!!busy" @click="confirmPurge = true">
            <span class="row-btn-text">
              <span class="row-label">清空全部缓存</span>
              <span class="row-hint">删除所有图片与元数据缓存，下次打开会重新抓取</span>
            </span>
            <span v-if="busy === 'purge'" class="spinner"></span>
            <svg v-else class="chev" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>

        <p class="note">
          清理不会动下载记录、站点配置和数据库。
          只是图片和元数据要重新抓，之后打开影片会慢一点。
        </p>
      </section>

      <ConfirmDialog
        v-model="confirmPurge"
        title="清空全部缓存？"
        :message="`将删除 ${status.size_text} 的图片与元数据缓存。`"
        detail="下载记录、站点配置、数据库都不受影响。清空后首次打开影片需要重新抓取，会慢一些。"
        confirm-text="清空"
        danger
        :loading="busy === 'purge'"
        @confirm="doPurge"
      />
    </template>
  </div>
</template>

<style scoped>
.panel {
  padding: 4px 0 24px;
}

.loading-row {
  display: flex;
  justify-content: center;
  padding: 40px 0;
}

.sec {
  margin-bottom: 22px;
}

.sec-title {
  padding: 0 2px 8px;
  font-size: var(--fs-caption);
  color: var(--tx-4);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

/* ---- 占用条 ---- */
.usage {
  padding: 16px 14px;
}

.usage-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 10px;
}

.usage-size {
  font-size: 24px;
  font-weight: 600;
  color: var(--tx-1);
  font-variant-numeric: tabular-nums;
}

.usage-limit {
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}

.bar {
  height: 8px;
  border-radius: 4px;
  background: var(--bg-3);
  overflow: hidden;
}

.bar-fill {
  height: 100%;
  border-radius: 4px;
  background: var(--accent, #0a84ff);
  transition: width 0.3s ease;
}

.bar-fill.is-warn {
  background: #ff9f0a;
}

.bar-fill.is-danger {
  background: #ff453a;
}

.usage-pct {
  margin-top: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}

/* ---- 缓存路径清单 ---- */
.path-block {
  padding: 12px 14px;
  border-top: 1px solid var(--bd);
}

.path-list {
  list-style: none;
  margin: 8px 0 0;
  padding: 0;
  display: flex;
  flex-direction: column;
  gap: 7px;
}

.path-item {
  display: flex;
  align-items: baseline;
  gap: 10px;
  min-width: 0;
}

.path-label {
  flex: none;
  min-width: 132px;
  font-size: var(--fs-footnote);
  color: var(--tx-2);
}

.path-value {
  flex: 1;
  min-width: 0;
  font-family: var(--font-mono, ui-monospace, monospace);
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  word-break: break-all;
}

.path-empty {
  color: var(--tx-4);
}

@media (max-width: 420px) {
  .path-item {
    flex-direction: column;
    gap: 2px;
  }
  .path-label {
    min-width: 0;
  }
}

/* ---- 静态行 ---- */
.row-static {
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 12px 14px;
  border-top: 1px solid var(--bd);
}

.row-label {
  flex: none;
  font-size: var(--fs-body);
  color: var(--tx-1);
}

.row-value {
  flex: 1;
  min-width: 0;
  text-align: right;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

/* ---- 字段 ---- */
.field {
  padding: 14px;
}

.field-label {
  display: block;
  margin-bottom: 8px;
  font-size: var(--fs-footnote);
  color: var(--tx-3);
}

.input-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

.input {
  flex: 1;
  min-width: 0;
  padding: 10px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  color: var(--tx-1);
  font-size: var(--fs-body);
  font-variant-numeric: tabular-nums;
}

.input:focus {
  outline: none;
  border-color: var(--accent, #0a84ff);
}

.input-unit {
  flex: none;
  font-size: var(--fs-footnote);
  color: var(--tx-4);
}

.field-hint {
  display: block;
  margin-top: 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.5;
}

/* ---- 按钮 ---- */
.btn-row {
  margin-top: 10px;
}

.btn-primary {
  width: 100%;
  padding: 12px;
  border: none;
  border-radius: var(--r-m);
  background: var(--accent, #0a84ff);
  color: #fff;
  font-size: var(--fs-body);
  font-weight: 500;
  cursor: pointer;
}

.btn-primary:disabled {
  opacity: 0.5;
  cursor: default;
}

/* ---- 行按钮 ---- */
.row-btn {
  display: flex;
  align-items: center;
  gap: 10px;
  width: 100%;
  padding: 13px 14px;
  border: none;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
}

.row-btn:last-child {
  border-bottom: none;
}

.row-btn:active {
  background: var(--bg-3);
}

.row-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.row-btn.is-danger .row-label {
  color: var(--danger, #ff453a);
}

.row-btn-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 3px;
}

.row-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}

.chev {
  flex: none;
  width: 15px;
  height: 15px;
  color: var(--tx-4);
  opacity: 0.6;
}

.note {
  margin: 8px 2px 0;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.6;
}

.spinner {
  display: inline-block;
  width: 14px;
  height: 14px;
  border: 2px solid var(--tx-4);
  border-top-color: transparent;
  border-radius: 50%;
  animation: spin 0.7s linear infinite;
}

@keyframes spin {
  to {
    transform: rotate(360deg);
  }
}
</style>