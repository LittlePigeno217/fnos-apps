<script setup>
/**
 * 运行日志 — 只读展示 + 导出（对齐 p115 的日志导出体验）。
 *
 * 日志文件没有逐行时间戳时 at 为空，导出只写能拿到的时间，不编造。
 * 后端已把 apikey/token/password 等敏感字段抹掉，这里只负责展示和导出。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { toast } from '../store'

const lines = ref([])
const loading = ref(false)
const error = ref('')
const level = ref('all')
const source = ref('all')
const q = ref('')

const LEVELS = [
  { v: 'all', label: '全部' },
  { v: 'INFO', label: '信息' },
  { v: 'WARN', label: '警告' },
  { v: 'ERROR', label: '错误' },
]

async function load() {
  loading.value = true
  error.value = ''
  try {
    const d = await api.logs(2000)
    lines.value = d.lines || []
  } catch (e) {
    error.value = e.message || '日志读取失败'
    toast(error.value, 'err')
  } finally {
    loading.value = false
  }
}

const filtered = computed(() => {
  const kw = q.value.trim().toLowerCase()
  return lines.value.filter((l) => {
    if (level.value !== 'all' && l.level !== level.value) return false
    if (source.value !== 'all' && l.source !== source.value) return false
    if (kw && !`${l.message} ${l.source}`.toLowerCase().includes(kw)) return false
    return true
  })
})

const sources = computed(() => {
  const set = new Set(lines.value.map((l) => l.source).filter(Boolean))
  return ['all', ...[...set].sort()]
})

function sourceLabel(v) {
  return v === 'all' ? '全部来源' : v
}

/** 与 p115 一致：把当前筛选结果导出为 .log 文本 */
function exportLogs() {
  if (!filtered.value.length) {
    toast('没有可导出的日志', 'err')
    return
  }
  const text = filtered.value
    .map((l) => {
      const at = l.at ? `${l.at} ` : ''
      return `${at}[${String(l.level || 'INFO').toUpperCase()}] [${l.source || '系统'}] ${l.message || ''}`
    })
    .join('\n')
  const blob = new Blob([text + '\n'], { type: 'text/plain;charset=utf-8' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `teaching-logs-${new Date().toISOString().slice(0, 19).replace(/[:T]/g, '-')}.log`
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 2000)
  toast(`已导出 ${filtered.value.length} 条日志`, 'ok')
}

onMounted(load)
</script>

<template>
  <div class="panel">
    <div class="sec-title">运行日志</div>

    <div class="toolbar">
      <div class="seg" role="group" aria-label="日志级别">
        <button
          v-for="o in LEVELS"
          :key="o.v"
          class="seg-btn"
          :class="{ on: level === o.v }"
          @click="level = o.v"
        >{{ o.label }}</button>
      </div>
      <select v-model="source" class="sel" aria-label="日志来源">
        <option v-for="s in sources" :key="s" :value="s">{{ sourceLabel(s) }}</option>
      </select>
      <input v-model="q" class="inp search" type="search" placeholder="搜索日志内容" aria-label="搜索日志内容" />
      <button class="btn btn-sm btn-ghost" :disabled="loading" @click="load">
        {{ loading ? '读取中' : '刷新' }}
      </button>
      <button class="btn btn-sm btn-primary" :disabled="!filtered.length" @click="exportLogs">
        导出日志
      </button>
    </div>

    <div class="count">
      显示 {{ filtered.length }} / {{ lines.length }} 条 · 最新在最后
    </div>

    <div v-if="error" class="errbar">
      <span>{{ error }}</span>
      <button class="btn btn-sm btn-ghost" @click="load">重试</button>
    </div>
    <div v-else-if="loading && !lines.length" class="empty">读取中…</div>
    <div v-else-if="!lines.length" class="empty">还没有日志</div>
    <div v-else-if="!filtered.length" class="empty">没有匹配的日志（当前筛选条件）</div>

    <div v-else class="logs">
      <div v-for="(l, i) in filtered" :key="i" class="log-line" :class="'lv-' + l.level">
        <span v-if="l.at" class="log-at">{{ l.at }}</span>
        <span class="log-level">{{ l.level }}</span>
        <span class="log-source">{{ l.source }}</span>
        <span class="log-msg">{{ l.message }}</span>
      </div>
    </div>
  </div>
</template>

<style scoped>
.panel { padding-bottom: 20px; }
.sec-title {
  display: flex; align-items: center; gap: 8px;
  padding: 0 2px 8px; font-size: var(--fs-caption1);
  font-weight: 600; color: var(--tx-3);
}
.sec-title::before {
  content: ''; flex: none; width: 3px; height: 12px;
  border-radius: 2px; background: var(--ac);
}
.sec-title::after { content: ''; flex: 1; height: 1px; background: var(--bd); }

.toolbar {
  display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
  padding: 0 2px 10px;
}
.seg { display: flex; gap: 4px; }
.seg-btn, .btn { min-height: 32px; }
.seg-btn {
  padding: 0 10px; border-radius: var(--r-s);
  border: 1px solid var(--bd); background: var(--bg-2);
  color: var(--tx-3); font-size: var(--fs-caption1);
  white-space: nowrap;
}
.seg-btn.on {
  border-color: var(--ac); color: var(--ac);
  background: var(--ac-dim); font-weight: 600;
}
.sel, .inp {
  min-height: 32px; padding: 0 8px; border-radius: var(--r-s);
  border: 1px solid var(--bd); background: var(--bg-2);
  color: var(--tx-1); font-size: var(--fs-caption1);
}
.sel:focus, .inp:focus {
  border-color: var(--verd);
}
.sel:focus-visible, .inp:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}
.search { flex: 1 1 140px; min-width: 120px; }
.count { padding: 0 2px 8px; font-size: var(--fs-caption2); color: var(--tx-4); }

.logs {
  background: var(--bg-2); border: 1px solid var(--bd);
  border-radius: var(--r-m); overflow: hidden;
  max-height: 62vh; overflow-y: auto;
}
.log-line {
  display: grid; grid-template-columns: auto auto 58px 1fr;
  align-items: baseline; gap: 8px;
  padding: 6px 10px; border-bottom: 1px solid var(--bd);
  font-family: var(--font-code); font-size: var(--fs-caption2);
  line-height: 1.45; color: var(--tx-2);
}
.log-line:last-child { border-bottom: none; }
.log-at { color: var(--tx-4); white-space: nowrap; }
.log-level {
  min-width: 42px; font-weight: 700; letter-spacing: 0.02em;
  color: var(--tx-3);
}
.lv-WARN .log-level, .lv-WARNING .log-level { color: var(--lamp); }
.lv-ERROR .log-level, .lv-CRITICAL .log-level { color: var(--err); }
.lv-DEBUG .log-level { color: var(--tx-4); }
.log-source { color: var(--tx-3); white-space: nowrap; }
.log-msg {
  min-width: 0; white-space: pre; overflow-x: auto;
  scrollbar-width: thin;
}

/* 空态本地留白；错误条直接复用全局 .errbar（朱色语义 + flex 布局 + .btn 重试按钮） */
.empty {
  padding: 28px 12px; text-align: center;
  font-size: var(--fs-footnote); color: var(--tx-4);
}

@media (max-width: 560px) {
  .log-line { grid-template-columns: auto 52px 1fr; gap: 5px; }
  .log-at { grid-column: 1 / -1; }
  .search { flex: 1 1 100%; }
}
@media (pointer: coarse) {
  .seg-btn, .btn, .sel, .inp { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>
