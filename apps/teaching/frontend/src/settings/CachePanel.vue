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
import { ref, computed, onMounted, onBeforeUnmount } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { useDirty } from './useDirty'
import { pickDirectory } from './useDirPicker'

const loading = ref(true)
const loadError = ref('')
const saveError = ref('')
const saving = ref(false)
const busy = ref('')
const maxGb = ref(1)
const status = ref({ size: 0, size_text: '—', limit: 0, limit_text: '—', used_pct: 0 })
const roots = ref([])
const minGb = ref(0.1)
const cacheRoot = ref('')
const defaultCacheRoot = ref('/cache')
const confirmPurge = ref(false)

/** 目录迁移进度（保存新目录后后台搬迁，轮询显示） */
const migrate = ref({ running: false, from: '', to: '', moved: 0, error: '' })
let migrateTimer = null

function applyMigrate(m) {
  const wasRunning = migrate.value.running
  migrate.value = m || { running: false, moved: 0, error: '' }
  // 迁移刚开始 → 启动轮询；刚结束 → 刷一次占用并停轮询
  if (migrate.value.running && !wasRunning) {
    migrateTimer = setInterval(pollMigrate, 2000)
  } else if (!migrate.value.running && wasRunning) {
    clearInterval(migrateTimer)
    migrateTimer = null
    refreshStatus()
    if (migrate.value.error) toast(`缓存搬迁失败：${migrate.value.error}`)
    else if (migrate.value.moved) toast(`原有缓存已搬到新目录（${migrate.value.moved} 项）`)
  }
}

async function pollMigrate() {
  try {
    const d = await api.cache()
    applyMigrate(d.migrate)
    if (d.status) status.value = d.status
    if (d.roots) roots.value = d.roots
  } catch {
    /* 轮询失败静默，下轮再试 */
  }
}

/** 只刷占用和路径，不动输入框（避免覆盖用户正在编辑的内容） */
async function refreshStatus() {
  try {
    const d = await api.cache()
    if (d.status) status.value = d.status
    if (d.roots) roots.value = d.roots
  } catch { /* 静默 */ }
}

/** 占用由后台线程扫描：首屏可能拿到旧值/0（pending=true），扫描完成后要再拉一次 */
let pendingTimer = null
let pendingTries = 0
function stopPendingPoll() {
  if (pendingTimer) {
    clearInterval(pendingTimer)
    pendingTimer = null
  }
}
function startPendingPoll() {
  if (pendingTimer) return
  pendingTries = 0
  pendingTimer = setInterval(async () => {
    pendingTries++
    try {
      const d = await api.cache()
      if (d.status) status.value = d.status
      if (d.roots) roots.value = d.roots
      if (!d.status?.pending || pendingTries >= 8) stopPendingPoll()
    } catch {
      if (pendingTries >= 8) stopPendingPoll()
    }
  }, 1200)
}

onBeforeUnmount(() => {
  if (migrateTimer) clearInterval(migrateTimer)
  stopPendingPoll()
})

/** 占用百分比条：超 80% 变黄，超 95% 变红 */
const barTone = computed(() => {
  const p = status.value.used_pct || 0
  if (p >= 95) return 'is-danger'
  if (p >= 80) return 'is-warn'
  return ''
})

/** 条宽比例：占用 > 0 时最少给 2%，让「几乎空」也能看见一点；百分比文字仍显示真实值 */
const barScale = computed(() => {
  const p = Math.max(Number(status.value.used_pct) || 0, 0)
  const shown = p > 0 ? Math.max(p, 2) : 0
  return Math.min(shown, 100) / 100
})

/** 缓存路径按用途标注：把后端给的完整路径整理成「用途 + 路径」清单 */
const CACHE_DIR_LABELS = {
  images: '封面 / 剧照 / 长图',
  meta: '刮削元数据',
  detailcache: '详情缓存',
}
const pathItems = computed(() => {
  return (roots.value || []).map((raw) => {
    const path = String(raw)
    const name = path.split('/').filter(Boolean).pop() || ''
    const label = CACHE_DIR_LABELS[name] || '缓存数据'
    return { path, label }
  })
})

const { dirty, markSaved } = useDirty(() => ({ maxGb: maxGb.value, cacheRoot: cacheRoot.value }))

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const d = await api.cache()
    maxGb.value = d.max_gb ?? 1
    status.value = d.status || status.value
    roots.value = d.roots || []
    minGb.value = d.min_gb ?? 0.1
    cacheRoot.value = String(d.cache_root || '')
    defaultCacheRoot.value = String(d.default_cache_root || '/cache')
    if (d.migrate) applyMigrate(d.migrate)
    if (d.status?.pending) startPendingPoll()
    markSaved()
  } catch (e) {
    loadError.value = e.message || '读取缓存信息失败'
  } finally {
    loading.value = false
  }
}

async function save() {
  saveError.value = ''
  const gb = Number(maxGb.value)
  if (!Number.isFinite(gb) || gb <= 0) {
    saveError.value = `请填一个大于 0 的数字（最小 ${minGb.value} GB）`
    toast(saveError.value)
    return
  }
  if (gb < minGb.value) {
    saveError.value = `上限不能小于 ${minGb.value} GB`
    toast(saveError.value)
    return
  }

  saving.value = true
  try {
    const d = await api.saveCache(gb, cacheRoot.value.trim())
    maxGb.value = d.max_gb
    status.value = d.status || status.value
    if (d.cache_root !== undefined) cacheRoot.value = String(d.cache_root || '')
    if (d.roots) roots.value = d.roots
    if (d.migrate) applyMigrate(d.migrate)
    if (d.status?.pending) startPendingPoll()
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

/** 清空普通缓存，保留离线快照和影片记录。 */
async function doPurge() {
  busy.value = 'purge'
  try {
    const d = await api.purgeCache()
    status.value = d.status || status.value
    if (d.status?.pending) startPendingPoll()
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
    if (d.status?.pending) startPendingPoll()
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
    <div v-if="loading" class="loading-row" role="status"><span class="spinner"></span>正在读取缓存信息…</div>
    <div v-else-if="loadError" class="err-box" role="alert">
      <p>读取缓存信息失败：{{ loadError }}</p>
      <button class="btn btn-ghost" @click="load">重试</button>
    </div>

    <template v-else>
      <!-- 占用情况 -->
      <section class="sec">
        <div class="sec-title" data-anchor="cache-usage">缓存占用</div>

        <div class="card">
          <div class="usage">
            <div class="usage-head">
              <span class="usage-size">{{ status.size_text }}</span>
              <span class="usage-limit">/ {{ status.limit_text }}</span>
            </div>
            <div class="bar" role="progressbar" aria-label="缓存占用" :aria-valuenow="Math.min(100, Math.max(0, Number(status.used_pct) || 0))" aria-valuemin="0" aria-valuemax="100">
              <div class="bar-fill" :class="barTone" :style="{ transform: 'scaleX(' + barScale + ')' }"></div>
            </div>
            <div class="usage-pct">{{ status.used_pct }}% 已用</div>
          </div>

          <div class="path-block">
            <div class="row-label">存放位置</div>
            <ul class="path-list">
              <li v-for="item in pathItems" :key="item.path" class="path-item">
                <span class="path-label">{{ item.label }}</span>
                <code class="path-value">{{ item.path }}</code>
              </li>
              <li v-if="!pathItems.length" class="path-item path-empty">暂无缓存目录</li>
            </ul>
          </div>
        </div>

        <p class="note">
          封面、剧照和影片详情都缓存在这里，删了不影响影片记录。
        </p>

        <!-- 目录迁移进度：换了缓存文件夹后后台搬迁旧缓存 -->
        <div v-if="migrate.running" class="mig-bar" role="status">
          <span class="spinner spinner-sm"></span>
          正在搬迁原有缓存，期间可以正常使用…
        </div>
        <p v-else-if="migrate.moved" class="note">
          已搬迁原有缓存，共 {{ migrate.moved }} 项。
        </p>
      </section>

      <!-- 设置 -->
      <section class="sec">
        <div class="sec-title" data-anchor="cache-settings">缓存设置</div>

        <div class="card">
          <div class="field">
            <label class="field-label" for="cache-root">缓存文件夹</label>
            <div class="input-row">
              <div class="dir-pick-row">
                <input
                  id="cache-root"
                  v-model="cacheRoot"
                  type="text"
                  class="input"
                  placeholder="留空用应用自带目录"
                  autocomplete="off"
                  spellcheck="false"
                />
                <button type="button" class="dir-browse" @click="browseCacheRoot">浏览</button>
                <button
                  type="button"
                  class="dir-browse"
                  :disabled="!cacheRoot.trim()"
                  title="清空输入框，改回应用自带的缓存文件夹"
                  @click="cacheRoot = ''"
                >
                  恢复默认
                </button>
              </div>
            </div>
            <span class="field-hint">
              留空用应用自带目录；换目录保存后自动搬迁。
            </span>
          </div>

          <div class="field">
            <label class="field-label" for="cache-max-gb">最多占多少空间</label>
            <div class="input-row">
              <input
                id="cache-max-gb"
                v-model="maxGb"
                type="number"
                class="input"
                :min="minGb"
                step="0.5"
                placeholder="1"
                :aria-invalid="!!saveError"
                :aria-describedby="saveError ? 'cache-save-error' : undefined"
                @input="saveError = ''"
              />
              <span class="input-unit">GB</span>
            </div>
            <span class="field-hint">
              超过上限后每天凌晨自动删最旧。
            </span>
          </div>
        </div>

        <div v-if="saveError" id="cache-save-error" class="err-box" role="alert">{{ saveError }}</div>
        <div v-sticky-fallback class="btn-row" data-savebar :class="{ 'dirty-dock': dirty }">
          <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存设置' }}
          </button>
        </div>
      </section>

      <!-- 清理 -->
      <section class="sec">
        <div class="sec-title" data-anchor="cache-clean">清理</div>

        <div class="card">
          <button class="row-btn" :aria-busy="busy === 'clean'" :disabled="!!busy" @click="doClean">
            <span class="row-btn-text">
              <span class="row-label">腾出空间</span>
              <span class="row-hint">优先清理旧图片，保留离线内容</span>
            </span>
            <span v-if="busy === 'clean'" class="spinner"></span>
            <svg v-else class="chev" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>

          <button class="row-btn is-danger" :aria-busy="busy === 'purge'" :disabled="!!busy" @click="confirmPurge = true">
            <span class="row-btn-text">
              <span class="row-label">全部清空</span>
              <span class="row-hint">清空普通缓存，保留离线内容</span>
            </span>
            <span v-if="busy === 'purge'" class="spinner"></span>
            <svg v-else class="chev" aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2">
              <path d="M9 6l6 6-6 6" stroke-linecap="round" stroke-linejoin="round" />
            </svg>
          </button>
        </div>

        <p class="note">
          清理不影响离线内容、影片记录和账号。
        </p>
      </section>

      <ConfirmDialog
        v-model="confirmPurge"
        title="全部清空？"
        :message="`将清空 ${status.size_text} 的普通缓存；影片记录、站点账号和离线内容都不会受影响。`"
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
  margin-bottom: 16px;
}

.card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

/* ---- 占用条 ---- */
.usage {
  padding: 12px 14px;
}

.usage-head {
  display: flex;
  align-items: baseline;
  gap: 6px;
  margin-bottom: 10px;
}

.usage-size {
  font-size: var(--fs-title1);
  font-weight: 600;
  color: var(--tx-1);
  font-variant-numeric: tabular-nums;
}

.usage-limit {
  font-size: var(--fs-subhead);
  color: var(--tx-3);
}

.bar {
  height: var(--bar-h-lg);
  border-radius: var(--r-full);
  background: var(--bg-3);
  overflow: hidden;
}

.bar-fill {
  width: 100%;
  height: 100%;
  background: var(--verd);
  transform-origin: left center;
  transform: scaleX(0);
}
/* 占用 >= 80% 变琥珀，>= 95% 变朱（阈值见 barTone） */
.bar-fill.is-warn {
  background: var(--lamp);
}

.bar-fill.is-danger {
  background: var(--err);
}

@media (prefers-reduced-motion: no-preference) {
  .bar-fill {
    transition: transform var(--t-mid) var(--ease-out);
  }
}

.usage-pct {
  margin-top: 8px;
  font-size: var(--fs-subhead);
  color: var(--tx-2);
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
  flex: 0 0 150px;
  font-size: var(--fs-subhead);
  color: var(--tx-2);
}

.path-value {
  flex: 1;
  min-width: 0;
  font-family: var(--font-code);
  font-size: var(--fs-subhead);
  color: var(--tx-3);
  word-break: break-all;
  overflow-wrap: anywhere;
}

.path-empty {
  font-size: var(--fs-subhead);
  color: var(--tx-3);
}

@media (max-width: 480px) {
  .path-item {
    flex-direction: column;
    gap: 2px;
  }
  .path-label {
    flex-basis: auto;
  }
  .dir-pick-row { flex-wrap: wrap; }
  .dir-pick-row .input { flex: 1 1 100%; }
  .dir-pick-row .dir-browse { flex: 1 1 auto; }
}

.row-label {
  flex: none;
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
}

/* ---- 字段 ---- */
.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border-top: 1px solid var(--bd);
}
.field:first-child {
  border-top: none;
}

.field-label {
  display: block;
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-2);
}

.input-row {
  display: flex;
  align-items: center;
  gap: 8px;
}

/* 对齐全局 .input：--input-h 高、8px 圆角、发丝边、聚焦金边 + 提亮底 */
.input {
  flex: 1;
  min-width: 0;
  padding: 0 11px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
  color: var(--tx-1);
  font-variant-numeric: tabular-nums;
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}

.input:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}
.input:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 1px;
}

.input-unit {
  flex: none;
  font-size: var(--fs-subhead);
  color: var(--tx-3);
}

.field-hint {
  display: block;
  font-size: var(--fs-subhead);
  color: var(--tx-3);
  line-height: 1.5;
}

/* ---- 按钮 ---- */
.btn-row {
  margin-top: 10px;
}
/* 保存按钮走全局 .btn .btn-primary .btn-block（纸白填充 + 墨色字），不再 scoped 自造样式 */

/* ---- 行按钮 ---- */
.row-btn {
  display: flex;
  align-items: center;
  gap: 12px;
  width: 100%;
  min-height: var(--row-h);
  padding: 10px 14px;
  border: none;
  border-bottom: 1px solid var(--bd);
  background: transparent;
  text-align: left;
  cursor: pointer;
  transition: background var(--t-fast) var(--ease);
}

.row-btn:last-child {
  border-bottom: none;
}

.row-btn:focus-visible { outline-offset: -2px; }

.row-btn:active {
  background: var(--bg-3);
}

.row-btn:disabled {
  opacity: 0.5;
  cursor: default;
}

.row-btn.is-danger .row-label {
  color: var(--err-text);
}

.row-btn-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
}

.row-hint {
  font-size: var(--fs-subhead);
  font-weight: 400;
  color: var(--tx-3);
  line-height: 1.5;
}

.chev {
  flex: none;
  width: 15px;
  height: 15px;
  color: var(--tx-3);
  opacity: 0.6;
}

/* 迁移提示：信息态用 --info 语义，不占强调金 */
.mig-bar {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 8px 2px 0;
  padding: 9px 12px;
  border-left: 2px solid var(--info-line);
  border-radius: var(--r-s);
  background: var(--info-dim);
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  line-height: 1.5;
}

.note {
  margin: 10px 2px 0;
  font-size: var(--fs-subhead);
  color: var(--tx-3);
  line-height: 1.55;
}
.err-box {
  margin: 10px 2px;
  padding: 10px 12px;
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  border-radius: var(--r-m);
  font-size: var(--fs-subhead);
  color: var(--tx-2);
  line-height: 1.5;
}
</style>
