<script setup>
/**
 * 刮削 — 下载完成的影片自动生成 Emby/Kodi 的 NFO + 封面，并归档。
 *
 * ⚠️ 2026-12-09 新增（移植自 seaside111/jav-search 的刮削能力）
 * ------------------------------------------------------------
 * 干什么：
 *   监听下载器（qB）→ 任务完成 → 按 content_path 定位视频 → 识别番号
 *   → 多源刮削（javbus/javdb/avsox/avmoo）→ 翻译标题简介
 *   → 生成 NFO + poster.jpg + fanart.jpg → 归档到 归档目录/YYYYMM/番号/
 *
 * 为什么分两段（先测试再开总开关）：
 *   刮削要打十几个境外站点，源可用性受网络/代理影响很大。
 *   让用户先「测试一个番号」确认能刮到，再开总开关，
 *   避免开了之后整批失败还找不到原因。
 */
import { riskState, updateRisk } from '../composables/riskState.js'
import { ref, computed, onMounted, nextTick } from 'vue'
import { api } from '../api'
import { toast } from '../store'
import { useDirty } from './useDirty'
import ConfirmDialog from '../components/ConfirmDialog.vue'
import { confirmDialog } from '../components/confirm'
import { pickDirectory } from './useDirPicker'

const emit = defineEmits(['open-panel'])

const loading = ref(true)
const saving = ref(false)
const running = ref(false)
/** 当前手动扫描模式：'' | 'check' | 'force'（驱动按钮加载文案） */
const runMode = ref('')
/** 最近一次手动扫描结果：{ ok, text } */
const runResult = ref(null)
const testing = ref(false)
const testNum = ref('')
const testResult = ref(null)
/** 「移动」模式的二次确认弹窗 */
const confirmMove = ref(false)
/** 命名模板输入框：点下方占位符时把文字插到光标处 */
const tplInput = ref(null)
/** 标题翻译联动状态（从 GET /scrape 返回，不含密钥） */
const translateInfo = ref({
  enabled: false,
  provider: '',
  provider_name: '',
  model: '',
  configured: false,
  ready: false,
  reason: '',
})

const form = ref({
  enabled: false,
  archive: false,
  archive_mode: 'hardlink',
  download_dir: '',
  archive_dir: '',
  sidecar_dir: '',
  actor_thumb_base: '',
  interval: 60,
  folder_naming: 'template',
  naming_template: '{code} {title}',
  folder_title_zh: true,
  folder_actor_mode: 'first',
  translate: true,
  sources: [],
  proxy: '',
  javdb_fs_url: '',
  fc2_fs_url: '',
  fs_use_proxy: true,
  missav_enabled: false,
  missav_base: '',
  keep_on_fail: true,
})

const status = ref({ enabled: false, running: false, done: 0, failed: 0, partial: 0, pending: 0, last_run: {} })
const recent = ref([])

/** 可选刮削源（顺序即优先级） */
const ALL_SOURCES = [
  { k: 'javbus', label: 'JavBus', hint: '主力源，稳定' },
  { k: 'javdb', label: 'JavDB', hint: '需 FlareSolverr 过盾' },
  { k: 'avsox', label: 'AVSOX', hint: '无码/流出' },
  { k: 'avmoo', label: 'AVMOO', hint: '有码补充' },
  { k: 'fc2', label: 'FC2', hint: 'FC2-PPV 专用，需 FlareSolverr' },
  { k: 'dmm', label: 'DMM/FANZA', hint: '官方源' },
]

/** 以前 5 种固定命名：老配置载入时自动换成等价模板，统一走自定义模板 */
const LEGACY_TEMPLATE = {
  code: '{code}',
  code_title: '{code} {title}',
  code_actor: '{code} {actor}',
  code_title_actor: '{code} {title} {actor}',
  actor: '{actor}/{code}',
}

/** 命名模板可用占位符（与后端 render_naming_template 对齐） */
const TEMPLATE_TOKENS = [
  { k: '{code}', label: '番号（永不翻译）' },
  { k: '{title}', label: '片名' },
  { k: '{actor}', label: '演员' },
  { k: '{year}', label: '年份' },
  { k: '{tags}', label: '标签' },
]

/**
 * 归档落盘方式。
 *
 * ⚠️ 为什么默认 hardlink：
 * qB 做种依赖下载目录里那个文件还在。move 会把文件挪走 → 种子立刻报
 * 「文件丢失」→ 做种中断 → 分享率掉。硬链接让同一份数据同时出现在
 * 两个目录，零额外空间，做种完全不受影响。
 */
const ARCHIVE_MODES = [
  {
    v: 'hardlink',
    label: '硬链接（推荐）',
    hint: '不占额外空间，qB 可继续做种。仅同一块盘可用',
    danger: false,
  },
  {
    v: 'copy',
    label: '复制',
    hint: '占 2 份空间，qB 可继续做种。跨盘时自动用这个',
    danger: false,
  },
  {
    v: 'move',
    label: '移动',
    hint: '⚠️ 源文件消失，qB 做种会中断，分享率会掉',
    danger: true,
  },
]

onMounted(load)

const { dirty, markSaved } = useDirty(() => form.value)

/** 点下面的占位符：把文字插到输入框光标处（没聚焦就追加到末尾） */
function insertTemplateToken(tok) {
  const el = tplInput.value
  const cur = String(form.value.naming_template || '')
  if (el && typeof el.selectionStart === 'number') {
    const start = el.selectionStart
    const end = el.selectionEnd
    form.value.naming_template = cur.slice(0, start) + tok + cur.slice(end)
    nextTick(() => {
      el.focus()
      const pos = start + tok.length
      if (typeof el.setSelectionRange === 'function') el.setSelectionRange(pos, pos)
    })
  } else {
    form.value.naming_template = cur + tok
  }
}

async function load() {
  loading.value = true
  try {
    const d = await api.scrape()
    updateRisk(d.budget?.javdb)
    const c = d.conf || {}
    form.value = {
      enabled: !!c.enabled,
      archive: !!c.archive,
      archive_mode: c.archive_mode || 'hardlink',
      download_dir: c.download_dir || '',
      archive_dir: c.archive_dir || '',
      sidecar_dir: c.sidecar_dir || '',
      actor_thumb_base: c.actor_thumb_base || '',
      interval: c.interval ?? 60,
      folder_naming: 'template',
      naming_template:
        (c.folder_naming === 'template' ? c.naming_template : LEGACY_TEMPLATE[c.folder_naming]) ||
        c.naming_template ||
        '{code} {title}',
      folder_title_zh: c.folder_title_zh !== false,
      folder_actor_mode: c.folder_actor_mode || 'first',
      translate: c.translate !== false,
      sources: Array.isArray(c.sources) && c.sources.length
        ? [...c.sources]
        : ['javbus', 'javdb', 'avsox', 'avmoo'],
      proxy: c.proxy || '',
      javdb_fs_url: c.javdb_fs_url || '',
      fc2_fs_url: c.fc2_fs_url || '',
      fs_use_proxy: c.fs_use_proxy !== false,
      missav_enabled: !!c.missav_enabled,
      missav_base: c.missav_base || '',
      keep_on_fail: c.keep_on_fail !== false,
    }
    status.value = d.status || status.value
    recent.value = d.recent || []
    translateInfo.value = d.translate || translateInfo.value
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

async function save() {
  // 移动模式会破坏做种 —— 保存前再确认一次，避免误选
  if (form.value.archive && form.value.archive_mode === 'move') {
    confirmMove.value = true
    return
  }
  await doSave()
}

async function doSave() {
  saving.value = true
  try {
    const d = await api.saveScrape(form.value)
    const c = d.conf || {}
    form.value.enabled = !!c.enabled
    form.value.archive = !!c.archive
    toast('已保存', 'ok')
    await load()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function browseArchiveDir() {
  const r = await pickDirectory('选择归档目录')
  if (r.ok) form.value.archive_dir = r.path
  else if (r.msg) toast(r.msg, 'err')
}

async function browseSidecarDir() {
  const r = await pickDirectory('选择刮削文件镜像目录')
  if (r.ok) form.value.sidecar_dir = r.path
  else if (r.msg) toast(r.msg, 'err')
}

/** 从 /api/scrape/run 返回体里取统计对象（兼容直接 stats 或 {stats} 包装）。 */
function pickRunStats(d) {
  if (d && typeof d === 'object') {
    if (d.stats && typeof d.stats === 'object') return d.stats
    if (d.data && typeof d.data === 'object' && d.data.stats && typeof d.data.stats === 'object') {
      return d.data.stats
    }
    return d
  }
  return {}
}

function pickRunError(d) {
  if (!d || typeof d !== 'object') return ''
  if (typeof d.error === 'string' && d.error) return d.error
  if (d.error && typeof d.error === 'object' && d.error.message) return String(d.error.message)
  if (d.success === false && d.message) return String(d.message)
  return ''
}

function summarizeRun(d, force) {
  const root = d && typeof d === 'object' ? d : {}
  const s = pickRunStats(d)
  if (s.skipped) return s.reason || '刮削未启用，本次未扫描'
  const processed = Number(s.processed || 0)
  const partial = Number(s.partial || 0)
  const failed = Number(s.failed || 0)
  const deferred = Number(s.deferred || 0)
  const skippedDone = Number(s.skipped_done || 0)
  const skippedFailed = Number(s.skipped_failed || 0)
  const skippedWait = Number(s.skipped_retry_wait || 0)
  const applied = Array.isArray(root.applied) ? root.applied.length : 0
  const pending = Number(root.pending ?? s.pending ?? 0)
  const parts = []
  if (applied) parts.push(`已处理 ${applied} 个`)
  if (processed) parts.push(`补资料 ${processed} 个`)
  if (partial) parts.push(`未归档 ${partial} 个`)
  if (failed) parts.push(`失败 ${failed} 个`)
  if (deferred) parts.push(`另有 ${deferred} 个留待下轮`)
  if (pending) parts.push(`待处理 ${pending} 个`)
  if (!parts.length) {
    if (skippedDone) parts.push(`已刮过 ${skippedDone} 个，无新增`)
    else parts.push('没有需要处理的已完成任务')
    if (skippedFailed) parts.push(`已放弃 ${skippedFailed} 个`)
    if (skippedWait) parts.push(`等待重试 ${skippedWait} 个`)
  }
  return `${force ? '重新处理' : '检查'}完成：${parts.join('，')}`
}

async function runNow(force = false) {
  if (running.value) return
  if (force) {
    const ok = await confirmDialog({
      title: '强制重新刮削',
      message: '会重新处理已刮过的文件（含已归档的），可能覆盖同名 NFO。继续？',
      okText: '继续',
      danger: true,
    })
    if (!ok) return
  }
  running.value = true
  runMode.value = force ? 'force' : 'check'
  runResult.value = null
  try {
    const d = await api.runScrape(force)
    const errText = pickRunError(d)
    if (errText) throw new Error(errText)
    const s = pickRunStats(d)
    const hasIssue = Number(s.failed || 0) > 0 || Number(s.partial || 0) > 0
    const text = summarizeRun(d, force)
    runResult.value = { ok: !hasIssue, text }
    toast(d?.message || text, hasIssue ? 'err' : 'ok', 5000)
    await load()
  } catch (e) {
    const msg = e?.message || '扫描失败，请稍后重试'
    runResult.value = { ok: false, text: msg }
    toast(msg, 'err', 6000)
  } finally {
    running.value = false
    runMode.value = ''
  }
}

async function testScrape() {
  const num = testNum.value.trim().toUpperCase()
  if (!num) {
    toast('请填番号', 'err')
    return
  }
  testing.value = true
  testResult.value = null
  try {
    const d = await api.testScrape(num)
    testResult.value = {
      ok: true,
      code: d.code,
      title: d.title,
      source: d.source,
      date: d.release_date,
      duration: d.duration,
      studio: d.studio,
      score: d.score,
      actors: d.actors || [],
      tags: d.tags || [],
      hasCover: d.has_cover,
      samples: d.samples,
    }
  } catch (e) {
    testResult.value = { ok: false, text: e.message }
  } finally {
    testing.value = false
  }
}

async function forget(path) {
  try {
    await api.forgetScrape(path)
    toast('已删除记录，下次扫描会重新处理', 'ok')
    await load()
  } catch (e) {
    toast(e.message, 'err')
  }
}

/** 切换某个源 */
function toggleSource(k) {
  const i = form.value.sources.indexOf(k)
  if (i >= 0) form.value.sources.splice(i, 1)
  else form.value.sources.push(k)
}

async function browseDownloadDir() {
  const r = await pickDirectory('选择下载目录')
  if (r.ok) form.value.download_dir = r.path
  else if (r.msg) toast(r.msg, 'err')
}

/* ---------------------------------------------------------------
 * 命名实时预览（与后端 scrape.py 的命名算法保持一致）
 * --------------------------------------------------------------- */
const UNSAFE_CHARS = /[\\/:*?"<>|\x00-\x1f]/g
function safeName(name) {
  const s = String(name || '')
    .replace(UNSAFE_CHARS, '')
    .trim()
    .replace(/^\.+|\.+$/g, '')
  return s || 'untitled'
}
function cleanNameText(text) {
  return String(text || '')
    .replace(UNSAFE_CHARS, '')
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^\.+|\.+$/g, '')
}
function utf8Len(text) {
  return new TextEncoder().encode(String(text || '')).length
}
function truncateUtf8(text, maxBytes) {
  if (maxBytes <= 0) return ''
  const s = String(text || '')
  if (utf8Len(s) <= maxBytes) return s
  let out = ''
  for (const ch of s) {
    if (utf8Len(out + ch) > maxBytes) break
    out += ch
  }
  return out.replace(/[ .]+$/g, '')
}
function escapeRegExp(text) {
  return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
}
function stripCodePrefix(title, code) {
  if (!title) return ''
  let t = String(title).trim()
  if (code) {
    const pat = new RegExp(
      '^\\s*' + escapeRegExp(code) + '[\\s:：\\-_]*',
      'i',
    )
    t = t.replace(pat, '')
  }
  return t.trim()
}
function composeTitle(code, zh, orig) {
  let name = String(zh || orig || '').trim()
  name = stripCodePrefix(name, code)
  if (code && name && name.toUpperCase() !== code.toUpperCase()) {
    return `${code} ${name}`
  }
  return code
}
function selectActors(movie, conf) {
  let names = []
  for (const a of movie.actors || []) {
    const nm = String((a && typeof a === 'object' ? a.name : a) || '').trim()
    if (nm && !names.includes(nm)) names.push(nm)
  }
  return conf.folder_actor_mode === 'all' ? names.slice(0, 7) : names.slice(0, 1)
}
function renderTemplate(tpl, code, movie, conf) {
  const LIMIT = 200
  const safeCode = safeName(code || '')
  const raw = String(tpl || '').trim() || '{code} {title}'
  const rawSegments = raw
    .split('/')
    .map((s) => s.trim())
    .filter((s) => s && s !== '.' && s !== '..')
  if (!rawSegments.length) rawSegments.push('{code}')
  const lastRaw = rawSegments[rawSegments.length - 1]
  if (!/^\s*\{\s*code\s*\}/i.test(lastRaw)) {
    const rest = lastRaw.replace(/\{\s*code\s*\}/gi, ' ').trim()
    rawSegments[rawSegments.length - 1] = rest ? `{code} ${rest}` : '{code}'
  }
  const useZh = conf.folder_title_zh !== false
  const rawTitle = useZh && movie.titleZh ? movie.titleZh : (movie.title || '')
  let title = stripCodePrefix(rawTitle, code)
  if (title.toUpperCase() === safeCode.toUpperCase()) title = ''
  const actors = selectActors(movie, conf).join(' ')
  let year = ''
  for (const cand of [movie.date, movie.year]) {
    const m = String(cand || '').match(/(19|20)\d{2}/)
    if (m) {
      year = m[0]
      break
    }
  }
  const tags = (movie.tags || [])
    .map((x) => cleanNameText(x && typeof x === 'object' ? x.name : x))
    .filter(Boolean)
    .slice(0, 3)
    .join(' ')
  const tokens = {
    code: safeCode,
    title: cleanNameText(title),
    actor: cleanNameText(actors),
    year,
    tags: cleanNameText(tags),
  }
  const segments = []
  for (const seg of rawSegments) {
    const segTpl = seg.replace(/\\/g, ' ')
    let rendered = cleanNameText(
      segTpl.replace(/\{([a-zA-Z_]+)\}/g, (_, k) => tokens[k.toLowerCase()] ?? ''),
    )
    if (!rendered || rendered === '.' || rendered === '..') continue
    rendered = truncateUtf8(rendered, LIMIT)
    if (!rendered || rendered === '.' || rendered === '..') continue
    segments.push(rendered)
  }
  if (utf8Len(safeCode) >= LIMIT) {
    const codeOnly = truncateUtf8(safeCode, LIMIT) || 'unknown'
    if (segments.length) {
      segments[segments.length - 1] = codeOnly
      return segments.join('/')
    }
    return codeOnly
  }
  if (!segments.length) return safeCode
  const last = segments.length - 1
  if (!segments[last].toUpperCase().startsWith(safeCode.toUpperCase())) {
    segments[last] =
      truncateUtf8(cleanNameText(`${safeCode} ${segments[last]}`), LIMIT) || safeCode
  }
  return segments.join('/')
}

const previewScenarios = computed(() => {
  const conf = form.value
  const actual = testResult.value
  const list = []
  if (actual && actual.ok && actual.code) {
    list.push({
      label: `测试结果 ${actual.code}`,
      code: actual.code,
      title: actual.title || '',
      titleZh: actual.title || '',
      actors: actual.actors || [],
      date: actual.date || '',
      tags: actual.tags || [],
    })
  }
  const examples = [
    {
      label: '中文片名',
      code: 'SSIS-334',
      title: 'SSIS-334 新人NO.1STYLE 三上悠亜',
      titleZh: '新人出道作品',
      actors: ['三上悠亚'],
      date: '2024-05-01',
      tags: ['剧情', '高清', '单体'],
    },
    {
      label: '多演员',
      code: 'IPX-123',
      title: 'IPX-123 共演作品',
      titleZh: '共演作品',
      actors: ['演员甲', '演员乙', '演员丙'],
      date: '2023-08-12',
      tags: ['共演', '剧情'],
    },
    {
      label: '无演员长片名',
      code: 'SDDE-700',
      title: 'SDDE-700 とても長いタイトル',
      titleZh:
        '一个特别长的中文片名用来测试文件系统长度上限不会被截断到丢失番号还要继续写长一点再长一点',
      actors: [],
      date: '2022-11-30',
      tags: ['长片名'],
    },
  ]
  if (!(actual && actual.ok)) list.push(examples[0])
  list.push(examples[1], examples[2])
  return list.slice(0, 3).map((m) => {
    const folder = renderTemplate(conf.naming_template, m.code, m, conf)
    const folderParts = folder.split('/')
    const stem = folderParts[folderParts.length - 1]
    return {
      label: m.label,
      folder,
      folderParts,
      video: `${stem}.mp4`,
      nfo: composeTitle(m.code, m.titleZh, m.title),
    }
  })
})

const lastRunText = computed(() => {
  const r = status.value.last_run || {}
  if (!r.at) return '还没检查过'
  const d = new Date(r.at * 1000)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  if (r.error) return `${hh}:${mm} 失败：${r.error}`
  if (r.skipped) return `${hh}:${mm} 未扫描：${r.reason || '刮削未启用'}`
  const parts = []
  if (r.processed) parts.push(`补资料 ${r.processed}`)
  if (r.partial) parts.push(`未归档 ${r.partial}`)
  if (r.failed) parts.push(`失败 ${r.failed}`)
  if (!parts.length) parts.push(`已完成任务 ${r.tasks ?? r.done ?? 0} 个，无新增`)
  return `${hh}:${mm} 完成：${parts.join(' · ')}`
})

/** 文件名取末尾两段，避免路径太长撑破布局 */
function shortPath(p) {
  const parts = String(p || '').split('/')
  return parts.slice(-2).join('/')
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <!-- 运行状态：状态与主操作置顶 -->
      <section class="sec">
        <p class="risk-status" v-if="riskState.blocked || riskState.queue_len">{{ riskState.reason_text || 'JavDB 请求排队中' }}；剩余 {{ Math.ceil(riskState.left_sec / 60) }} 分钟，排队 {{ riskState.queue_len }} 个。</p>
        <div class="sec-title" data-anchor="scrape-status">运行状态</div>
        <div class="card status-card">
          <div class="status-top">
            <span class="status-left">
              <span class="dot" :class="status.running ? 'is-on' : 'is-off'"></span>
              <span class="status-label">{{ status.running ? '正在监控' : '没在运行' }}</span>
            </span>
            <span class="status-time">{{ lastRunText }}</span>
          </div>
          <div class="stat-row">
            <span class="stat-chip">已处理 {{ status.done }}</span>
            <span v-if="status.partial" class="stat-chip is-warn">未归档 {{ status.partial }}</span>
            <span v-if="status.failed" class="stat-chip is-err">失败 {{ status.failed }}</span>
            <span v-if="status.pending" class="stat-chip is-dim">待处理 {{ status.pending }}</span>
          </div>

          <div class="btn-row">
            <button
              class="btn btn-secondary"
              :disabled="running"
              :aria-busy="running && runMode === 'check'"
              @click="runNow(false)"
            >
              {{ running && runMode === 'check' ? '检查中…' : '现在检查' }}
            </button>
            <button
              class="btn btn-ghost"
              :disabled="running"
              :aria-busy="running && runMode === 'force'"
              @click="runNow(true)"
            >
              {{ running && runMode === 'force' ? '重处理中…' : '重新处理全部' }}
            </button>
          </div>
          <div
            v-if="runResult"
            class="run-result"
            :class="runResult.ok ? 'is-ok' : 'is-err'"
            role="status"
          >
            {{ runResult.text }}
          </div>
        </div>
      </section>

      <!-- 刮削设置 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-basic">刮削设置</div>
        <div class="card">
          <label class="switch-row">
            <input v-model="form.enabled" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">启用刮削</span>
              <span class="switch-hint">下载完成后自动补封面和 NFO。</span>
            </span>
          </label>

          <label class="switch-row">
            <input v-model="form.archive" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">归档到媒体库</span>
              <span class="switch-hint">关掉就只在原目录写封面和 NFO，视频不动。</span>
            </span>
          </label>

          <!-- 归档方式常显：未开归档时整组置灰并提示，不依赖 v-if -->
          <div class="field">
            <label class="field-label">归档方式</label>
            <div class="radio-list">
              <label
                v-for="m in ARCHIVE_MODES"
                :key="m.v"
                class="radio-row"
                :class="{ 'is-danger': m.danger, 'is-off': !form.archive }"
              >
                <input
                  v-model="form.archive_mode"
                  type="radio"
                  :value="m.v"
                  :disabled="!form.archive"
                />
                <span class="radio-text">
                  <span class="radio-name">{{ m.label }}</span>
                  <span class="radio-eg">{{ m.hint }}</span>
                </span>
              </label>
            </div>
            <span v-if="!form.archive" class="field-hint">
              需先打开「归档到媒体库」。
            </span>
          </div>

          <label class="switch-row">
            <input v-model="form.keep_on_fail" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">图片不全就先不归档</span>
              <span class="switch-hint">封面或背景图失败时保留源文件，避免残缺目录。</span>
            </span>
          </label>
        </div>
      </section>

      <!-- 任务范围与目录 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-scope">任务范围</div>
        <div class="card">
          <div class="field">
            <label class="field-label">刮削范围</label>
            <div class="scope-box">
              <div class="scope-row">
                <span class="scope-icon">✓</span>
                <span>只处理：本项目推送到下载器的任务</span>
              </div>
              <div class="scope-row is-off">
                <span class="scope-icon">✕</span>
                <span>不处理：手动加进下载器的种子、手动拷进来的文件</span>
              </div>
            </div>
            <span class="field-hint">
              按下载台账自动处理，原文件保留做种。
            </span>
          </div>

          <div class="field">
            <label class="field-label">检查间隔（秒）</label>
            <input v-model.number="form.interval" class="inp" type="number" min="10" max="86400" />
            <span class="field-hint">
              多久查一次已完成任务，默认 60 秒。
            </span>
          </div>

          <div class="field">
            <label class="field-label">下载目录</label>
            <div class="dir-pick-row">
              <input
                v-model="form.download_dir"
                class="inp"
                style="flex:1 1 auto;min-width:0"
                type="text"
                placeholder="/媒体库/小电影"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <button type="button" class="dir-browse" @click="browseDownloadDir">浏览</button>
            </div>
            <span class="field-hint">
              认不出番号时，往下找最多 3 层文件夹名。
            </span>
          </div>
        </div>

        <div class="card">
          <div class="field">
            <label class="field-label">片库目录</label>
            <div class="dir-pick-row">
              <input
                v-model="form.archive_dir"
                class="inp"
                style="flex:1 1 auto;min-width:0"
                type="text"
                placeholder="/媒体库/小电影归档"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <button type="button" class="dir-browse" @click="browseArchiveDir">浏览</button>
            </div>
            <span class="field-hint">
              按命名方案建子目录，需挂载进容器。
            </span>
          </div>

          <div class="field">
            <label class="field-label">海报镜像目录（可选）</label>
            <div class="dir-pick-row">
              <input
                v-model="form.sidecar_dir"
                class="inp"
                style="flex:1 1 auto;min-width:0"
                type="text"
                placeholder="留空 = 不启用，例如 /媒体库/Strm/低俗电影"
                autocapitalize="off"
                autocorrect="off"
                spellcheck="false"
              />
              <button type="button" class="dir-browse" @click="browseSidecarDir">浏览</button>
            </div>
            <span class="field-hint">
              只放图片、NFO 和演员头像，<b>不放视频</b>；给 STRM 用，留空关闭。
            </span>
          </div>

          <div class="field">
            <label class="field-label">演员头像外链前缀（可选）</label>
            <input
              v-model="form.actor_thumb_base"
              class="inp"
              type="text"
              placeholder="例如 http://192.168.1.10:18780/app/teaching"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              留空写 actors/演员名.jpg；填了写 http(s) 地址。
            </span>
          </div>
        </div>
      </section>

      <!-- 命名方案 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-naming">命名方案</div>
        <div class="card">
          <div class="field">
            <label class="field-label">命名模板</label>
            <input
              ref="tplInput"
              v-model="form.naming_template"
              class="inp"
              type="text"
              placeholder="{actor}/{code} {title}"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <div class="token-list">
              <button
                v-for="t in TEMPLATE_TOKENS"
                :key="t.k"
                type="button"
                class="token-chip"
                @click="insertTemplateToken(t.k)"
              >
                {{ t.k }} {{ t.label }}
              </button>
              <button type="button" class="token-chip" @click="insertTemplateToken('/')">/ 分目录</button>
            </div>
            <span class="field-hint">
              用 / 分文件夹；番号总在最前且不翻译，太长从末尾截断。
            </span>
          </div>

          <label class="switch-row">
            <input v-model="form.folder_title_zh" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">用中文片名</span>
              <span class="switch-hint">有中文片名就用中文，没有就用原名。</span>
            </span>
          </label>

          <div class="field">
            <label class="field-label">多名演员时</label>
            <div class="seg">
              <button
                :class="['seg-btn', form.folder_actor_mode === 'first' ? 'is-on' : '']"
                @click="form.folder_actor_mode = 'first'"
              >
                只取第一个
              </button>
              <button
                :class="['seg-btn', form.folder_actor_mode === 'all' ? 'is-on' : '']"
                @click="form.folder_actor_mode = 'all'"
              >
                全取（最多 7 个）
              </button>
            </div>
          </div>

          <div class="field">
            <label class="field-label">命名预览</label>
            <div class="preview-list">
              <div v-for="p in previewScenarios" :key="p.label" class="pv-item">
                <div class="pv-title">{{ p.label }}</div>
                <div class="pv-line">
                  <span class="pv-k">文件夹</span>
                  <span class="pv-v pv-path">
                    <template v-for="(seg, i) in p.folderParts" :key="i">
                      <span class="pv-seg">{{ seg }}</span>
                      <span v-if="i < p.folderParts.length - 1" class="pv-sep">/</span>
                    </template>
                  </span>
                </div>
                <div class="pv-line"><span class="pv-k">视频文件</span><span class="pv-v">{{ p.video }}</span></div>
                <div class="pv-line"><span class="pv-k">NFO 标题</span><span class="pv-v">{{ p.nfo }}</span></div>
              </div>
            </div>
            <span class="field-hint">
              实时预览，实际以刮削资料为准。
            </span>
          </div>
        </div>
      </section>

      <!-- 标题翻译联动 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-translate">标题翻译</div>
        <div class="card">
          <label class="switch-row">
            <input v-model="form.translate" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">翻译标题和简介</span>
              <span class="switch-hint">
                用「标题翻译」里配的接口翻片名和简介，写进 NFO 和文件名；翻过的直接复用；番号不翻。
              </span>
            </span>
          </label>
          <div class="tr-link" :class="form.translate && translateInfo.ready ? 'is-ok' : 'is-warn'">
            <div class="tr-link-head">
              <span class="dot" :class="form.translate && translateInfo.ready ? 'is-on' : 'is-off'"></span>
              <span class="tr-link-text">
                <template v-if="!form.translate">刮削翻译已关闭，NFO 和文件名都用原文。</template>
                <template v-else-if="translateInfo.ready">
                  已接入「标题翻译」：{{ translateInfo.provider_name }}<template v-if="translateInfo.model">（{{ translateInfo.model }}）</template>
                </template>
                <template v-else>
                  还不能翻译：{{ translateInfo.reason || '标题翻译不可用' }}
                </template>
              </span>
            </div>
            <button type="button" class="link-btn" @click="emit('open-panel', 'translate')">
              去设置标题翻译
            </button>
          </div>
        </div>
      </section>

      <!-- 资料来源与代理 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-sources">资料来源</div>
        <div class="card">
          <div class="source-grid">
            <label
              v-for="s in ALL_SOURCES"
              :key="s.k"
              class="source-row"
              :class="{ 'is-on': form.sources.includes(s.k) }"
            >
              <input
                type="checkbox"
                class="sw"
                :checked="form.sources.includes(s.k)"
                @change="toggleSource(s.k)"
              />
              <span class="switch-text">
                <span class="switch-label">{{ s.label }}</span>
                <span class="switch-hint">{{ s.hint }}</span>
              </span>
            </label>
          </div>
          <div class="card-note">
            按顺序用第一个成功的源；JavDB / FC2 需过盾服务。
          </div>

          <div class="card-head">代理与过盾</div>

          <div class="field">
            <label class="field-label">专用代理</label>
            <input
              v-model="form.proxy"
              class="inp"
              type="text"
              placeholder="留空 = 用全局代理"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">
              只给刮削用；留空用全局代理。
            </span>
          </div>

          <label class="switch-row">
            <input v-model="form.fs_use_proxy" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">过盾服务也走代理</span>
              <span class="switch-hint">过盾请求复用上面的代理；关掉则直连。</span>
            </span>
          </label>

          <div class="field">
            <label class="field-label">JavDB 过盾服务</label>
            <input
              v-model="form.javdb_fs_url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.100:8191"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">留空则 JavDB 源不可用。</span>
          </div>

          <div class="field">
            <label class="field-label">FC2 过盾服务</label>
            <input
              v-model="form.fc2_fs_url"
              class="inp"
              type="text"
              placeholder="http://192.168.1.100:8191"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
            <span class="field-hint">留空则 FC2 源不可用。</span>
          </div>

          <label class="switch-row">
            <input v-model="form.missav_enabled" type="checkbox" class="sw" />
            <span class="switch-text">
              <span class="switch-label">启用 MissAV 备用源</span>
              <span class="switch-hint">FC2 主源失败时换 MissAV 再试一次。</span>
            </span>
          </label>

          <div v-if="form.missav_enabled" class="field">
            <label class="field-label">MissAV 自定义域名</label>
            <input
              v-model="form.missav_base"
              class="inp"
              type="text"
              placeholder="留空 = 使用默认域名"
              autocapitalize="off"
              autocorrect="off"
              spellcheck="false"
            />
          </div>

          <div class="tr-link">
            <div class="tr-link-head">
              <span class="tr-link-text">全局代理在「数据源」的代理设置里统一改。</span>
            </div>
            <button type="button" class="link-btn" @click="emit('open-panel', 'sites')">
              去设置全局代理
            </button>
          </div>
        </div>
      </section>

      <!-- 测试 -->
      <section class="sec">
        <div class="sec-title" data-anchor="scrape-test">试一个番号</div>
        <div class="card">
          <div class="field">
            <label class="field-label">番号</label>
            <div class="test-row">
              <input
                v-model="testNum"
                class="inp"
                type="text"
                placeholder="SSIS-334"
                autocapitalize="characters"
                autocorrect="off"
                spellcheck="false"
                @keyup.enter="testScrape"
              />
              <button class="btn btn-secondary btn-sm test-go" :disabled="testing || !testNum.trim()" @click="testScrape">
                {{ testing ? '查询中' : '查一下' }}
              </button>
            </div>
            <span class="field-hint">只查资料不写文件，用来验证数据源与代理。</span>
          </div>

          <div v-if="testResult" class="test-result" :class="testResult.ok ? 'is-ok' : 'is-err'">
            <template v-if="testResult.ok">
              <div class="tr-head">✓ {{ testResult.code }} · 来源：{{ testResult.source }}</div>
              <div class="tr-line">{{ testResult.title }}</div>
              <div class="tr-meta">
                <span v-if="testResult.date">{{ testResult.date }}</span>
                <span v-if="testResult.duration">{{ String(testResult.duration).replace(/[^0-9]/g, '') }} 分钟</span>
                <span v-if="testResult.studio">{{ testResult.studio }}</span>
                <span v-if="testResult.score">评分 {{ testResult.score }}</span>
              </div>
              <div v-if="testResult.actors.length" class="tr-meta">
                演员：{{ testResult.actors.join('、') }}
              </div>
              <div v-if="testResult.tags.length" class="tr-meta">
                标签：{{ testResult.tags.join('、') }}
              </div>
              <div class="tr-meta">
                封面 {{ testResult.hasCover ? '✓' : '✗' }} · 样品图 {{ testResult.samples }} 张
              </div>
            </template>
            <template v-else>
              ✗ {{ testResult.text }}
            </template>
          </div>
        </div>
      </section>

      <!-- 处理记录 -->
      <section v-if="recent.length" class="sec" data-anchor="scrape-recent">
        <div class="sec-title">最近处理（{{ recent.length }} 条）</div>
        <div class="card">
          <div v-for="r in recent" :key="r.path" class="rec-row">
            <div class="rec-main">
              <span class="rec-code">{{ r.code || '?' }}</span>
              <span
                class="rec-badge"
                :class="
                  r.state === 'done'
                    ? 'is-ok'
                    : r.state === 'partial'
                      ? 'is-warn'
                      : r.state === 'skipped'
                        ? 'is-dim'
                        : 'is-err'
                "
              >
                {{
                  r.state === 'done'
                    ? '成功'
                    : r.state === 'partial'
                      ? '未归档'
                      : r.state === 'skipped'
                        ? '没番号'
                        : '失败'
                }}
              </span>
            </div>
            <div class="rec-path">{{ shortPath(r.path) }}</div>
            <div v-if="r.error" class="rec-err">
              {{ r.error }}
              <span v-if="r.exhausted">（已尝试 {{ r.attempts || 0 }} 次，停止自动重试）</span>
            </div>
            <button class="rec-forget" @click="forget(r.path)">重来一次</button>
          </div>
        </div>
      </section>

      <div v-sticky-fallback class="save-bar" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </template>

    <ConfirmDialog
      v-model="confirmMove"
      title="确认使用「移动」？"
      message="移动会把视频从下载目录挪走，qB 里的种子会立刻变成「文件丢失」。"
      detail="做种会中断，分享率会掉，PT 站可能因此警告。如果这个站要求保种，请改用「硬链接」。"
      confirm-text="仍要移动"
      danger
      @confirm="doSave"
    />
  </div>
</template>

<style scoped>
.panel {
  display: flex;
  flex-direction: column;
  gap: 16px;
  padding: 4px 0 24px;
}

.sec {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}

/* 卡片内相邻行统一发丝线分隔 */
.card > .switch-row + .switch-row,
.card > .field + .field,
.card > .switch-row + .field,
.card > .field + .switch-row,
.card > .rec-row + .rec-row {
  border-top: 1px solid var(--bd);
}

/* 开关行：文字在左、全局 .sw 开关在右（row-reverse 让 DOM 里的 input 落在右侧） */
.switch-row {
  display: flex;
  flex-direction: row-reverse;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  min-height: var(--row-h);
  padding: 10px 14px;
  box-sizing: border-box;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.switch-text {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
.switch-label {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
  line-height: 1.35;
}
.switch-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
}
.field-label {
  font-size: var(--fs-footnote);
  font-weight: 500;
  color: var(--tx-2);
}
/* 对齐全局 .input：--input-h 高、8px 圆角、发丝边、聚焦金边 + 提亮底 */
.inp {
  width: 100%;
  padding: 0 11px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-caption1);
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.inp:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}
.field-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.45;
}

/* 运行状态 */
.status-card {
  display: flex;
  flex-direction: column;
  gap: 12px;
  padding: 14px;
}
.status-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 10px;
}
.status-left {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  min-width: 0;
}
.status-label {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.status-time {
  font-size: var(--fs-caption2);
  color: var(--tx-3);
  line-height: 1.4;
}
.dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  flex: none;
}
.dot.is-on {
  background: var(--ok);
  box-shadow: 0 0 0 3px var(--ok-dim);
}
.dot.is-off {
  background: var(--tx-4);
  box-shadow: 0 0 0 3px var(--bg-3);
}
.stat-row {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.stat-chip {
  padding: 1px 7px;
  border-radius: var(--r-s);
  background: var(--bg-3);
  font-size: var(--fs-caption2);
  font-weight: 600;
  color: var(--tx-3);
  line-height: 1.5;
}
.stat-chip.is-err {
  background: var(--err-dim);
  color: var(--err);
}
.stat-chip.is-warn {
  background: var(--lamp-dim);
  color: var(--lamp);
}
.stat-chip.is-dim {
  color: var(--tx-4);
}

.btn-row {
  display: flex;
  gap: 8px;
}
.btn-row .btn {
  flex: 1;
}
.run-result {
  padding: 10px 12px;
  border-radius: var(--r-s);
  font-size: var(--fs-caption1);
  line-height: 1.5;
  word-break: break-word;
}
.run-result.is-ok {
  background: var(--bg-3);
  border-left: 2px solid var(--ok);
  color: var(--tx-1);
}
.run-result.is-err {
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
}

/* 归档方式 */
.radio-list {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.radio-row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: var(--touch-min);
  padding: 6px 0;
  box-sizing: border-box;
  cursor: pointer;
}
.radio-row input {
  width: 18px;
  height: 18px;
  accent-color: var(--verd);
  flex: none;
}
.radio-text {
  display: flex;
  flex-direction: column;
  gap: 1px;
  font-size: var(--fs-footnote);
  color: var(--tx-1);
}
.radio-name {
  line-height: 1.4;
}
.radio-eg {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}
/* 危险选项（如「移动」会破坏做种）——文字整体染红，让用户看清代价 */
.radio-row.is-danger .radio-name {
  color: var(--err);
}
.radio-row.is-danger .radio-eg {
  color: var(--err);
  opacity: 0.75;
}
/* 未开启归档时整组灰掉，提示「现在不生效」 */
.radio-row.is-off {
  opacity: 0.45;
}

/* 刮削范围说明：两行对照，一眼看清刮什么、不刮什么 */
.scope-box {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 10px 12px;
  background: var(--bg-1);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
}
.scope-row {
  display: flex;
  align-items: center;
  gap: 7px;
  font-size: var(--fs-footnote);
  color: var(--tx-1);
  line-height: 1.4;
}
.scope-row.is-off {
  color: var(--tx-4);
}
.scope-icon {
  flex: 0 0 14px;
  text-align: center;
  font-weight: 600;
}
.scope-row .scope-icon {
  color: var(--ok);
}
.scope-row.is-off .scope-icon {
  color: var(--tx-4);
}

.dir-browse {
  background: var(--bg-3);
}

/* 分段按钮：与全局 .chip 同一套 32px / --r-m / --fs-caption1 / 选中 ac-dim+ac-line+verd */
.seg {
  display: flex;
  gap: 8px;
}
.seg-btn {
  position: relative;
  flex: 1;
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-caption1);
  font-weight: 500;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease);
}
.seg-btn.is-on {
  border-color: var(--ac-line);
  color: var(--verd);
  background: var(--ac-dim);
  font-weight: 600;
}

/* 资料来源：响应式网格，选中项淡强调 */
.source-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
  gap: 8px;
  padding: 12px 14px;
}
.source-row {
  display: flex;
  flex-direction: row-reverse;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  min-height: var(--row-h);
  padding: 9px 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-1);
  box-sizing: border-box;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.source-row .switch-label {
  font-size: var(--fs-footnote);
  font-weight: 500;
}
.source-row.is-on {
  border-color: var(--ac-line);
  background: var(--ac-dim);
}
.card-note {
  padding: 0 14px 12px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  line-height: 1.45;
}
.card-head {
  padding: 12px 14px 2px;
  border-top: 1px solid var(--bd);
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
}

/* 命名预览 */
.token-list {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}
.token-chip {
  height: var(--touch-secondary);
  min-height: 0;
  padding: 0 11px;
  display: inline-flex;
  align-items: center;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  font-weight: 500;
  font-family: inherit;
  line-height: 1.4;
  cursor: pointer;
  box-sizing: border-box;
  position: relative;
  -webkit-tap-highlight-color: transparent;
  transition: border-color var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    opacity var(--t-fast) var(--ease);
}
@media (pointer: coarse) {
  .token-chip::after {
    content: "";
    position: absolute;
    inset: -6px;
  }
}
.token-chip:hover {
  border-color: var(--bd-2);
  color: var(--tx-1);
}
.token-chip:active {
  opacity: 0.6;
}

.preview-list {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
}
.pv-item {
  padding: 10px 12px;
  border-radius: var(--r-m);
  background: var(--bg-1);
  border: 1px solid var(--bd);
  min-width: 0;
}
.pv-title {
  margin-bottom: 4px;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-2);
}
.pv-line {
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: var(--fs-footnote);
  line-height: 1.5;
  min-width: 0;
}
.pv-k {
  flex: none;
  color: var(--tx-4);
}
.pv-v {
  color: var(--tx-1);
  word-break: break-all;
  min-width: 0;
}
.pv-path {
  display: inline-flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
}
.pv-seg {
  padding: 1px 6px;
  border-radius: var(--r-s);
  background: var(--bg-3);
  border: 1px solid var(--bd);
}
.pv-sep {
  color: var(--tx-4);
}
@media (min-width: 640px) {
  .preview-list {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

/* 跨面板联动条 */
.tr-link {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 10px;
  margin: 0 14px 14px;
  padding: 10px 12px;
  border-radius: var(--r-s);
  background: var(--bg-1);
  border: 1px solid var(--bd);
  font-size: var(--fs-footnote);
  line-height: 1.45;
}
.tr-link.is-ok {
  border-left: 2px solid var(--ok);
}
.tr-link.is-warn {
  border-left: 2px solid var(--lamp);
}
.tr-link-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: 1 1 auto;
  min-width: 0;
}
.tr-link-text {
  color: var(--tx-1);
  word-break: break-word;
}
/* 跳转次级按钮：中性灰底纸白字（同全局 .btn-sm 语义），命中区在触屏下用伪元素补足 */
.link-btn {
  flex: none;
  position: relative;
  min-height: var(--touch-secondary);
  margin-left: auto;
  padding: 0 12px;
  display: inline-flex;
  align-items: center;
  border: 0;
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-footnote);
  font-weight: 600;
  box-sizing: border-box;
  cursor: pointer;
}
@media (pointer: coarse) {
  .link-btn::after {
    content: "";
    position: absolute;
    inset: -6px;
  }
}

/* 试一个番号 */
.test-row {
  display: flex;
  gap: 8px;
}
.test-row .inp {
  flex: 1;
  min-width: 0;
}
.test-go {
  flex: none;
  min-width: 70px;
}
.test-result {
  margin: 0 14px 14px;
  padding: 10px 12px;
  border-radius: var(--r-s);
  font-size: var(--fs-footnote);
  line-height: 1.55;
  word-break: break-word;
}
.test-result.is-ok {
  background: var(--bg-3);
  border-left: 2px solid var(--ok);
  color: var(--tx-1);
}
.test-result.is-err {
  background: var(--err-dim);
  border-left: 2px solid var(--err);
  color: var(--tx-2);
}
.tr-head {
  font-weight: 600;
  color: var(--ok);
  margin-bottom: 4px;
}
.tr-line {
  color: var(--tx-1);
  margin-bottom: 4px;
}
.tr-meta {
  font-size: var(--fs-caption2);
  color: var(--tx-3);
}

/* 最近处理 */
.rec-row {
  padding: 12px 14px;
}
.rec-main {
  display: flex;
  align-items: center;
  gap: 8px;
}
.rec-code {
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-1);
}
/* 状态角标与全局 .badge 同构：r-s、11px、600，语义色淡底 */
.rec-badge {
  font-size: var(--fs-caption2);
  font-weight: 600;
  padding: 1px 6px;
  border-radius: var(--r-s);
}
.rec-badge.is-ok {
  background: var(--ok-dim);
  color: var(--ok);
}
/* 未归档：已取到资料但图片不全/未完成归档，用警示色区别于成功与失败 */
.rec-badge.is-warn {
  background: var(--lamp-dim);
  color: var(--lamp);
}
/* 无番号：不是故障，用灰色弱化，别和真失败混在一起 */
.rec-badge.is-dim {
  background: var(--bg-3);
  color: var(--tx-4);
}
.rec-badge.is-err {
  background: var(--err-dim);
  color: var(--err);
}
.rec-path {
  margin-top: 3px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  word-break: break-all;
}
.rec-err {
  margin-top: 2px;
  font-size: var(--fs-caption2);
  color: var(--err);
}
.rec-forget {
  position: relative;
  display: inline-flex;
  align-items: center;
  min-height: var(--touch-secondary);
  margin-top: 2px;
  padding: 0;
  font-size: var(--fs-caption1);
  font-weight: 500;
  color: var(--tx-3);
  background: transparent;
  box-sizing: border-box;
  cursor: pointer;
}
.rec-forget:hover {
  color: var(--tx-1);
}
@media (pointer: coarse) {
  .rec-forget::after {
    content: "";
    position: absolute;
    inset: -6px;
  }
}

.save-bar {
  /* sticky/渐变由全局 [data-savebar] + .dirty-dock 统一控制（有改动才悬浮） */
}

.loading-row {
  display: flex;
  justify-content: center;
  padding: 48px 0;
}

/* 触屏下小控件放大到触控标准；桌面保持紧凑。 */
@media (pointer: coarse) {
  .rec-forget,
  .dir-browse, .link-btn, .token-chip, .radio-row, .source-row {
    min-height: var(--touch-min);
    box-sizing: border-box;
  }
  .seg-btn::after {
    content: "";
    position: absolute;
    inset: -8px -4px;
    min-width: var(--touch-min);
    min-height: var(--touch-min);
  }
}</style>

<style scoped>
.risk-status { font-size: var(--fs-headline); line-height: 1.5; color: var(--tx-1); }
</style>
