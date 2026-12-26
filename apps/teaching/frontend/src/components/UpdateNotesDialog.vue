<script>
/** 类别固定顺序与中文标签（未知类别归入「调整」）。 */
export const NOTES_KIND_ORDER = ['new', 'improve', 'fix', 'other']
export const NOTES_KIND_LABELS = {
  new: '新增',
  improve: '改进',
  fix: '修复',
  other: '调整',
}
export function notesKindLabel(kind) {
  return NOTES_KIND_LABELS[kind] || NOTES_KIND_LABELS.other
}

/** 弹层实例序号（模块作用域，跨实例唯一，用于 aria-labelledby）。 */
let notesDialogSeq = 0
</script>

<script setup>
/**
 * 更新内容弹层 — 纯展示组件。
 *
 * 安全：更新说明是不可信文本，只使用 {{ }} 文本插值，绝不使用
 * v-html / innerHTML / Markdown 渲染；外链只允许固定的 GitHub 地址。
 * 动效：CSS keyframes + setTimeout 摘离场 DOM，不用 Vue <Transition>。
 */
import { ref, computed, watch, nextTick, onUnmounted } from 'vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  versions: { type: Array, default: () => [] },
  fromVersion: { type: String, default: '' },
  toVersion: { type: String, default: '' },
  mode: { type: String, default: 'drawer' },
  versionsBetween: { type: Array, default: () => [] },
  notesUrl: { type: String, default: '' },
})
const emit = defineEmits(['update:open', 'close'])

const uid = ++notesDialogSeq
const titleId = `un-title-${uid}`

/* ---------- 版本号比较（数字语义，不按字符串排） ---------- */
function parseVersion(v) {
  const m = /^(\d+)\.(\d+)\.(\d+)$/.exec(String(v || '').trim())
  return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null
}
function cmpTuple(a, b) {
  for (let i = 0; i < 3; i++) {
    if (a[i] !== b[i]) return a[i] < b[i] ? -1 : 1
  }
  return 0
}
function cmpVersion(a, b) {
  const pa = parseVersion(a)
  const pb = parseVersion(b)
  if (!pa || !pb) return 0
  return cmpTuple(pa, pb)
}

/* ---------- 说明数据归一化（防御远端异常结构） ---------- */
function normalizeItem(it) {
  if (typeof it === 'string') {
    const t = it.trim()
    return t ? { kind: 'other', text: t } : null
  }
  if (!it || typeof it !== 'object') return null
  const text = typeof it.text === 'string' ? it.text.trim() : ''
  if (!text) return null
  const kind = NOTES_KIND_ORDER.includes(it.kind) ? it.kind : 'other'
  return { kind, text }
}
function normalizeRelease(r) {
  if (!r || typeof r !== 'object') return null
  const version = typeof r.version === 'string' ? r.version.trim() : ''
  if (!version) return null
  const items = (Array.isArray(r.items) ? r.items : []).map(normalizeItem).filter(Boolean)
  return {
    version,
    date: typeof r.date === 'string' ? r.date.trim() : '',
    title: typeof r.title === 'string' ? r.title.trim() : '',
    summary: typeof r.summary === 'string' ? r.summary.trim() : '',
    items,
  }
}

function groupItems(items) {
  const by = { new: [], improve: [], fix: [], other: [] }
  for (const it of items || []) {
    const bucket = by[it.kind] || by.other
    bucket.push(it)
  }
  return NOTES_KIND_ORDER.filter((k) => by[k].length).map((k) => ({
    kind: k,
    label: notesKindLabel(k),
    items: by[k],
  }))
}

/** 同一分类合并成一行：新增 / 改进 / 修复 各占一行。 */
function groupLine(g) {
  const parts = (g?.items || [])
    .map((x) => String(x?.text || '').trim().replace(/[。；;]+$/, ''))
    .filter(Boolean)
  return parts.length ? parts.join('；') + '。' : ''
}

/** 版本倒序（最新在前），重复版本只保留第一条。 */
const releases = computed(() => {
  const seen = new Set()
  const out = []
  for (const raw of props.versions || []) {
    const r = normalizeRelease(raw)
    if (!r || seen.has(r.version)) continue
    seen.add(r.version)
    out.push(r)
  }
  out.sort((a, b) => {
    const va = parseVersion(a.version)
    const vb = parseVersion(b.version)
    if (va && vb) return cmpVersion(b.version, a.version)
    if (va) return -1
    if (vb) return 1
    return 0
  })
  return out
})

const groupedReleases = computed(() =>
  releases.value.map((r) => ({ ...r, groups: groupItems(r.items) })),
)

/* ---------- 跨版本提示与折叠 ---------- */
const isCross = computed(() => {
  if (props.mode === 'whatsnew') return false
  if (props.fromVersion && props.toVersion && cmpVersion(props.fromVersion, props.toVersion) < 0) {
    return true
  }
  return releases.value.length > 1
})
const crossCount = computed(() => {
  const between = Array.isArray(props.versionsBetween) ? props.versionsBetween : []
  if (between.length > 0) return between.length + 1
  return releases.value.length || 1
})
const crossText = computed(() => {
  if (!isCross.value || !props.fromVersion) return ''
  return `从 v${props.fromVersion} 升级，共跨 ${crossCount.value} 个版本`
})

/** 相邻版本间是否有缺号（缺说明的中间版本不编造，只给一行浅色提示）。 */
function nextTuple(t) {
  const [a, b, c] = t
  // 版本线禁止 .10+ 段：patch 到 9 后进位到 minor
  if (c < 9) return [a, b, c + 1]
  return [a, b + 1, 0]
}
function hasGap(pStr, qStr) {
  const p = parseVersion(pStr)
  const q = parseVersion(qStr)
  if (!p || !q) return false
  if (cmpTuple(q, p) <= 0) return false
  return cmpTuple(q, nextTuple(p)) > 0
}
const missingHint = computed(() => {
  const list = releases.value
  if (!list.length) return false
  const asc = [...list].reverse().map((r) => r.version)
  const chain = []
  if (props.fromVersion && parseVersion(props.fromVersion)) chain.push(props.fromVersion)
  for (const v of asc) {
    if (chain[chain.length - 1] !== v) chain.push(v)
  }
  if (
    props.toVersion &&
    parseVersion(props.toVersion) &&
    chain[chain.length - 1] !== props.toVersion
  ) {
    chain.push(props.toVersion)
  }
  for (let i = 0; i < chain.length - 1; i++) {
    if (hasGap(chain[i], chain[i + 1])) return true
  }
  return false
})

const expanded = ref({})
function defaultExpanded(list) {
  const out = {}
  list.forEach((r, i) => {
    // 最新版本默认展开；1–2 个旧版本全部展开；更多时旧版本默认折叠
    out[r.version] = list.length <= 3 ? true : i === 0
  })
  return out
}
watch(
  () => [props.open, releases.value.map((r) => r.version).join(',')],
  ([open]) => {
    if (open) expanded.value = defaultExpanded(releases.value)
  },
  { immediate: true },
)

const showAllToggle = computed(() => releases.value.length > 3)
const allExpanded = computed(
  () => releases.value.length > 0 && releases.value.every((r) => !!expanded.value[r.version]),
)
function toggleAll() {
  const v = !allExpanded.value
  const out = {}
  for (const r of releases.value) out[r.version] = v
  expanded.value = out
}
function toggleVersion(v) {
  expanded.value = { ...expanded.value, [v]: !expanded.value[v] }
}
function releaseCount(r) {
  const n = (r.items || []).length
  return n || (r.summary ? 1 : 0)
}

/* ---------- 外链安全校验：只允许固定 GitHub 地址 ---------- */
const NOTES_URL_PREFIX = 'https://github.com/LittlePigeno217/fnos-apps/'
const safeUrl = computed(() => {
  const s = String(props.notesUrl || '').trim()
  if (!s.startsWith(NOTES_URL_PREFIX)) return ''
  if (/[\s\\]/.test(s)) return ''
  return s
})

const title = computed(() => {
  if (props.mode === 'whatsnew') {
    return props.toVersion ? `已更新到 v${props.toVersion}` : '本次更新内容'
  }
  if (props.mode === 'current') {
    const to = props.toVersion || releases.value[0]?.version || ''
    return to ? `更新内容 · v${to}` : '更新内容'
  }
  const from = props.fromVersion || ''
  const to = props.toVersion || releases.value[0]?.version || ''
  if (from && to && from !== to) return `更新内容 · v${from} → v${to}`
  return to ? `更新内容 · v${to}` : '更新内容'
})

/* ---------- 弹层栈 / 键盘 / 焦点（与 ConfirmDialog 共用） ---------- */
const STACK_KEY = Symbol.for('teaching.modalStack')
function modalStack() {
  if (!document[STACK_KEY]) document[STACK_KEY] = []
  return document[STACK_KEY]
}
function syncModalLayers() {
  const stack = modalStack()
  const top = stack[stack.length - 1]
  for (const el of document.querySelectorAll('[data-modal-layer]')) {
    if (top && top.el && el === top.el) {
      el.removeAttribute('inert')
      el.removeAttribute('aria-hidden')
    } else {
      el.setAttribute('inert', '')
      el.setAttribute('aria-hidden', 'true')
    }
  }
  const app = document.querySelector('#app')
  if (app) {
    if (stack.length) {
      app.setAttribute('inert', '')
      app.setAttribute('aria-hidden', 'true')
    } else {
      app.removeAttribute('inert')
      app.removeAttribute('aria-hidden')
    }
  }
  document.body.style.overflow = stack.length ? 'hidden' : ''
}
let stackEntry = null
function openLayer() {
  if (stackEntry) return
  stackEntry = { token: Symbol('notes'), el: null }
  modalStack().push(stackEntry)
  nextTick(() => {
    if (!stackEntry) return
    stackEntry.el = maskEl.value
    syncModalLayers()
  })
}
function closeLayer() {
  if (!stackEntry) return
  const i = modalStack().indexOf(stackEntry)
  if (i >= 0) modalStack().splice(i, 1)
  stackEntry = null
  syncModalLayers()
}
function isTopLayer() {
  const stack = modalStack()
  return !!stackEntry && stack[stack.length - 1] === stackEntry
}

const FOCUSABLE =
  'button:not([disabled]),[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])'
const maskEl = ref(null)
const panelEl = ref(null)
function focusables() {
  if (!panelEl.value) return []
  return [...panelEl.value.querySelectorAll(FOCUSABLE)].filter(
    (el) => el.offsetParent !== null || el === document.activeElement,
  )
}
function trapTab(shiftKey) {
  const els = focusables()
  if (!els.length) {
    panelEl.value?.focus?.()
    return
  }
  let i = els.indexOf(document.activeElement)
  if (shiftKey) i = i <= 0 ? els.length - 1 : i - 1
  else i = i < 0 || i === els.length - 1 ? 0 : i + 1
  els[i].focus()
}
function onKey(e) {
  if (!props.open) return
  if (!isTopLayer()) return
  if (e.key === 'Escape') {
    e.preventDefault()
    e.stopImmediatePropagation()
    close()
    return
  }
  if (e.key === 'Tab') {
    e.preventDefault()
    e.stopImmediatePropagation()
    trapTab(e.shiftKey)
  }
}
function bindKey() {
  window.addEventListener('keydown', onKey, true)
}
function unbindKey() {
  window.removeEventListener('keydown', onKey, true)
}

/* ---------- 开关与离场（keyframes + setTimeout，不用 Transition） ---------- */
const leaving = ref(false)
let leaveTimer = null
let wasOpen = false
let restoreEl = null

function close() {
  if (!props.open) return
  emit('update:open', false)
  emit('close')
}

watch(
  () => props.open,
  (v) => {
    if (leaveTimer) {
      clearTimeout(leaveTimer)
      leaveTimer = null
    }
    if (v) {
      wasOpen = true
      leaving.value = false
      restoreEl = document.activeElement
      openLayer()
      bindKey()
      nextTick(() => {
        if (!props.open) return
        syncModalLayers()
        const els = focusables()
        ;(els[0] || panelEl.value)?.focus?.()
      })
    } else if (wasOpen) {
      wasOpen = false
      unbindKey()
      closeLayer()
      leaving.value = true
      leaveTimer = setTimeout(() => { leaving.value = false }, 260)
      nextTick(() => {
        if (restoreEl && document.contains(restoreEl)) {
          try { restoreEl.focus() } catch { /* 元素不可聚焦时忽略 */ }
        }
        restoreEl = null
      })
    }
  },
  { immediate: true },
)

onUnmounted(() => {
  unbindKey()
  closeLayer()
  if (leaveTimer) clearTimeout(leaveTimer)
})
</script>

<template>
  <Teleport to="body">
    <div
      v-if="open || leaving"
      ref="maskEl"
      class="un-mask"
      :class="{ 'is-leaving': leaving }"
      data-modal-layer
      @click.self="close"
    >
      <div
        ref="panelEl"
        class="un-panel"
        role="dialog"
        aria-modal="true"
        tabindex="-1"
        :aria-labelledby="titleId"
      >
        <header class="un-head">
          <div :id="titleId" class="un-title">{{ title }}</div>
          <button type="button" class="un-close" @click="close">关闭</button>
        </header>

        <div class="un-body">
          <p v-if="crossText" class="un-cross">{{ crossText }}</p>

          <div v-if="showAllToggle" class="un-tools">
            <button type="button" class="un-tool-btn" @click="toggleAll">
              {{ allExpanded ? '全部收起' : '全部展开' }}
            </button>
          </div>

          <p v-if="missingHint" class="un-missing">部分中间版本未提供更新说明。</p>

          <p v-if="!groupedReleases.length" class="un-empty">暂未附带更新说明。</p>

          <section v-for="r in groupedReleases" :key="r.version" class="un-ver">
            <button
              type="button"
              class="un-ver-head"
              :aria-expanded="!!expanded[r.version]"
              :aria-controls="'un-body-' + r.version"
              @click="toggleVersion(r.version)"
            >
              <span class="un-ver-num">v{{ r.version }}</span>
              <span v-if="r.date" class="un-ver-date">{{ r.date }}</span>
              <span class="un-ver-name">{{ r.title || '更新说明' }}</span>
              <span class="un-ver-count">{{ releaseCount(r) }} 项</span>
              <span class="un-chev" aria-hidden="true">{{ expanded[r.version] ? '▾' : '▸' }}</span>
            </button>

            <div
              :id="'un-body-' + r.version"
              class="un-ver-body"
              :class="{ 'is-collapsed': !expanded[r.version] }"
              :aria-hidden="!expanded[r.version] || undefined"
              :inert="!expanded[r.version] || undefined"
            >
              <div class="un-ver-inner">
                <div class="un-ver-pad">
                  <p v-if="r.summary" class="un-summary">{{ r.summary }}</p>
                  <div v-for="g in r.groups" :key="g.kind" class="un-group">
                    <span class="un-kind" :class="'k-' + g.kind">{{ g.label }}</span>
                    <p class="un-item" :title="groupLine(g)">{{ groupLine(g) }}</p>
                  </div>
                  <p v-if="!r.groups.length && !r.summary" class="un-empty-row">本版本暂无详细说明。</p>
                </div>
              </div>
            </div>
          </section>
        </div>

        <footer class="un-foot">
          <a
            v-if="safeUrl"
            class="un-link"
            :href="safeUrl"
            target="_blank"
            rel="noopener noreferrer"
          >在 GitHub 查看完整更新记录</a>
          <button type="button" class="un-btn" @click="close">
            {{ mode === 'whatsnew' ? '知道了' : '关闭' }}
          </button>
        </footer>
      </div>
    </div>
  </Teleport>
</template>

<style scoped>
.un-mask {
  position: fixed;
  inset: 0;
  z-index: calc(var(--z-popup) + 20);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  background: rgba(0, 0, 0, 0.55);
  backdrop-filter: blur(2px);
  -webkit-backdrop-filter: blur(2px);
}

.un-panel {
  width: 100%;
  max-width: min(560px, calc(100vw - 48px));
  max-height: 86dvh;
  display: flex;
  flex-direction: column;
  background: var(--bg-1);
  border: 1px solid var(--bd-2);
  border-radius: var(--r-xl);
  box-shadow: var(--sh-3);
  overflow: hidden;
  outline: none;
}

.un-head {
  display: flex;
  align-items: center;
  gap: 8px;
  flex: none;
  padding: 14px 14px 10px 16px;
  border-bottom: 1px solid var(--bd);
}
.un-title {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-headline);
  font-weight: 600;
  color: var(--tx-1);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.un-close {
  position: relative;
  flex: none;
  min-height: 36px;
  padding: 0 8px;
  border: none;
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-subhead);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: opacity var(--t-fast) var(--ease), background var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.un-close:hover {
  color: var(--tx-1);
}

/* 内容区最大约 60vh、内部滚动；按钮固定在底部 */
.un-body {
  flex: 1 1 auto;
  min-height: 0;
  max-height: 60vh;
  overflow-y: auto;
  -webkit-overflow-scrolling: touch;
  overscroll-behavior: contain;
  padding: 12px 16px 14px;
}

/* 触屏下保持 36/32px 视觉，命中区用 ::after 扩到 44px */
@media (pointer: coarse) {
  .un-close::after,
  .un-tool-btn::after {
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
.un-cross {
  margin: 0 0 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.un-tools {
  display: flex;
  justify-content: flex-end;
  margin-bottom: 8px;
}
.un-tool-btn {
  position: relative;
  min-height: 32px;
  padding: 0 10px;
  border: 1px solid var(--bd);
  border-radius: var(--r-s);
  background: var(--bg-3);
  color: var(--tx-2);
  font-size: var(--fs-caption1);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease),
    color var(--t-fast) var(--ease);
}
.un-missing {
  margin: 0 0 8px;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.un-empty {
  margin: 12px 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
  text-align: center;
}

.un-ver {
  border-top: 1px solid var(--bd);
}
.un-ver:first-of-type {
  border-top: none;
}
.un-ver-head {
  width: 100%;
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px;
  min-height: 44px;
  padding: 8px 2px;
  border: none;
  background: transparent;
  color: inherit;
  text-align: left;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease);
}
.un-ver-num {
  font-family: var(--font-code);
  font-size: var(--fs-footnote);
  font-weight: 700;
  color: var(--ac);
}
.un-ver-date {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  font-family: var(--font-code);
}
.un-ver-name {
  flex: 1 1 auto;
  min-width: 0;
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
  overflow-wrap: anywhere;
  word-break: break-word;
}
.un-ver-count {
  flex: none;
  font-size: var(--fs-caption2);
  color: var(--tx-4);
}
.un-chev {
  flex: none;
  width: 16px;
  text-align: center;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}

.un-ver-body {
  display: grid;
  grid-template-rows: 1fr;
  opacity: 1;
}
.un-ver-body.is-collapsed {
  grid-template-rows: 0fr;
  opacity: 0;
}
.un-ver-inner {
  min-height: 0;
  overflow: hidden;
}
.un-ver-pad {
  padding: 0 2px 12px;
}
.un-summary {
  margin: 0 0 10px;
  font-size: var(--fs-footnote);
  line-height: 1.6;
  color: var(--tx-2);
  overflow-wrap: anywhere;
  word-break: break-word;
}
.un-group {
  display: flex;
  align-items: flex-start;
  gap: 8px;
  margin-bottom: 8px;
}
.un-kind {
  flex: none;
  margin-top: 1px;
  padding: 1px 6px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  font-size: var(--fs-caption2);
  line-height: 1.5;
  color: var(--tx-2);
  white-space: nowrap;
}
.un-kind.k-new {
  color: var(--verd);
  border-color: var(--ac-line);
}
.un-kind.k-improve {
  color: var(--info);
  border-color: var(--info-line);
}
.un-kind.k-fix {
  color: var(--ok);
  border-color: var(--ok-line);
}
.un-kind.k-other {
  color: var(--tx-3);
}
.un-item {
  flex: 1;
  min-width: 0;
  margin: 0;
  font-size: var(--fs-footnote);
  line-height: 1.6;
  color: var(--tx-2);
  /* 每类固定一行，超出用省略号，完整文字在 title 里 */
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}
.un-empty-row {
  margin: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
}

.un-foot {
  flex: none;
  display: flex;
  align-items: center;
  gap: 10px;
  padding: 10px 14px;
  padding-bottom: calc(10px + env(safe-area-inset-bottom, 0px));
  border-top: 1px solid var(--bd);
}
.un-link {
  flex: 1;
  min-width: 0;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  text-decoration: underline;
  overflow-wrap: anywhere;
}
.un-btn {
  flex: none;
  min-width: 88px;
  min-height: 44px;
  padding: 0 16px;
  border-radius: var(--r-m);
  border: none;
  background: var(--paper);
  color: var(--ink);
  font-size: var(--fs-body);
  font-weight: 650;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: opacity var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.un-btn:active {
  opacity: 0.85;
  transform: scale(0.985);
}
.un-close:active,
.un-ver-head:active {
  background: var(--bg-3);
}
.un-tool-btn:active {
  background: var(--bg-4);
}
.un-btn:focus-visible,
.un-close:focus-visible,
.un-ver-head:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: -2px;
}

/* 手机：底部抽屉，面板可滚动、按钮固定底部 */
@media (max-width: 640px) {
  .un-mask {
    align-items: flex-end;
    padding: 0;
  }
  .un-panel {
    max-width: none;
    max-height: 88dvh;
    border-bottom: none;
    border-left: none;
    border-right: none;
    border-radius: var(--r-xl) var(--r-xl) 0 0;
  }
  .un-body {
    max-height: 60vh;
  }
}

/* 动效：CSS keyframes，离场节点由 setTimeout 摘除 */
@media (prefers-reduced-motion: no-preference) {
  .un-mask {
    animation: un-mask-in var(--t-fast) var(--ease) both;
  }
  .un-panel {
    animation: un-pop-in var(--t-view) var(--ease-out) both;
  }
  .un-mask.is-leaving {
    animation: un-mask-out var(--t-fast) var(--ease) both;
  }
  .un-mask.is-leaving .un-panel {
    animation: un-pop-out var(--t-fast) var(--ease-in) both;
  }
  .un-ver-body {
    transition: grid-template-rows var(--t-view) var(--ease-out),
      opacity var(--t-fast) var(--ease);
  }
  .un-mask,
  .un-mask.is-leaving,
  .un-panel,
  .un-mask.is-leaving .un-panel {
    will-change: opacity;
  }
}
/* 手机端是底部抽屉：面板改为从下升起，节奏与 Sheet 对齐 */
@media (max-width: 640px) and (prefers-reduced-motion: no-preference) {
  .un-panel {
    animation-name: un-sheet-in;
    animation-duration: var(--t-view);
    animation-timing-function: var(--ease-ios);
  }
  .un-mask.is-leaving .un-panel {
    animation-name: un-sheet-out;
    animation-duration: var(--t-fast);
    animation-timing-function: var(--ease-ios);
  }
}
@media (prefers-reduced-motion: reduce) {
  .un-mask,
  .un-panel {
    animation: none !important;
    transition: none !important;
  }
  .un-ver-body {
    transition: none !important;
  }
}

@keyframes un-mask-in {
  from { opacity: 0; }
  to { opacity: 1; }
}
@keyframes un-mask-out {
  from { opacity: 1; }
  to { opacity: 0; }
}
@keyframes un-pop-in {
  from { opacity: 0; transform: translateY(10px) scale(0.98); }
  to { opacity: 1; transform: translateY(0) scale(1); }
}
@keyframes un-pop-out {
  from { opacity: 1; transform: translateY(0) scale(1); }
  to { opacity: 0; transform: translateY(8px) scale(0.98); }
}
@keyframes un-sheet-in {
  from { opacity: 0; transform: translateY(100%); }
  to { opacity: 1; transform: translateY(0); }
}
@keyframes un-sheet-out {
  from { opacity: 1; transform: translateY(0); }
  to { opacity: 0; transform: translateY(100%); }
}
</style>
