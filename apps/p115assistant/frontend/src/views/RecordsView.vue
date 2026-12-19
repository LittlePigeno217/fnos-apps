<template>
  <section id="tab-records" class="pane" :hidden="!active">
    <div id="lv2Root">
      <div class="lv2-toolbar">
        <div id="lv2Kind" class="lv2-seg" role="group" aria-label="运行或操作">
          <button
            v-for="s in logSegments.kind"
            :key="s.v"
            :data-v="s.v"
            :class="{ on: logs.kind === s.v }"
            @click="logs.kind = s.v"
          >{{ s.label }}</button>
        </div>
        <div id="lv2Level" class="lv2-seg" role="group" aria-label="级别">
          <button
            v-for="s in logSegments.level"
            :key="s.v"
            :data-v="s.v"
            :class="{ on: logs.level === s.v }"
            @click="logs.level = s.v"
          >{{ s.label }}</button>
        </div>
        <div id="lv2Source" class="lv2-seg" role="group" aria-label="来源">
          <button
            v-for="s in logSegments.source"
            :key="s.v"
            :data-v="s.v"
            :class="{ on: logs.source === s.v }"
            @click="logs.source = s.v"
          >{{ s.label }}</button>
        </div>
        <span class="search-input" style="width:260px;max-width:100%">
          <svg class="search-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
          <input
            id="lv2Search"
            class="lv2-search"
            type="search"
            placeholder="搜索消息…"
            :value="logs.searchInput"
            @input="setLogSearch($event.target.value)"
          />
          <button type="button" class="search-clear" :hidden="!logs.searchInput.trim()" aria-label="清除搜索" @click="clearLogSearch">×</button>
        </span>
        <button id="lv2LiveBtn" class="btn btn-sm" @click="toggleLogLive">{{ logs.live ? '暂停' : '继续' }}</button>
        <button id="lv2ExportBtn" class="btn btn-sm" @click="exportLogs">导出</button>
        <button id="lv2ClearBtn" class="btn btn-sm btn-danger" @click="clearLogs">清空</button>
      </div>
      <div class="lv2-overview" aria-label="日志概览">
        <div class="lv2-ov" title="日志记录中的真实总条数"><span id="lv2OvTotal" class="lv2-ov-num">{{ logOverview.total }}</span><span class="lv2-ov-label">全部日志</span></div>
        <div class="lv2-ov is-run" title="按当前已加载的日志统计"><span id="lv2OvRun" class="lv2-ov-num">{{ logOverview.run }}</span><span class="lv2-ov-label">自动运行（已加载）</span></div>
        <div class="lv2-ov is-op" title="按当前已加载的日志统计"><span id="lv2OvOp" class="lv2-ov-num">{{ logOverview.op }}</span><span class="lv2-ov-label">手动操作（已加载）</span></div>
        <div class="lv2-ov is-warn" title="按当前已加载的日志统计"><span id="lv2OvWarn" class="lv2-ov-num">{{ logOverview.warn }}</span><span class="lv2-ov-label">警告 / 错误（已加载）</span></div>
      </div>
      <p id="lv2Degraded" class="seg-note" :hidden="!logs.degraded" style="color:#e5a00d">历史日志迁移未完成，当前仅显示新日志。</p>
      <div class="lv2-card ui-card">
        <div class="lv2-head">
          <span>显示 <b id="lv2Shown">{{ filteredLogs.length }}</b> 条 / 缓冲 <b id="lv2Total">{{ logs.items.length }}</b> 条 <span id="lv2Badge" class="lv2-badge">{{ logs.live ? 'LIVE' : '已暂停' }}</span></span>
          <span class="lv2-switch-wrap">
            <span>自动滚动</span>
            <button
              id="lv2Auto"
              type="button"
              role="switch"
              :aria-checked="String(logs.auto)"
              aria-label="自动滚动"
              class="lv2-switch"
              :class="{ 'is-on': logs.auto }"
              @click="toggleLogAuto"
            ><span class="lv2-knob"></span></button>
          </span>
        </div>
        <div
          id="lv2Body"
          ref="bodyEl"
          class="lv2-body"
          aria-live="polite"
          aria-relevant="additions"
          @scroll="onLogBodyScroll($event.target)"
        >
          <div v-if="logs.loading && !logs.items.length" class="lv2-skeleton">
            <i v-for="n in 8" :key="n"></i>
          </div>
          <div v-else-if="!filteredRows.length" class="lv2-empty">
            <span class="ico">{{ logFiltering ? '🔍' : '🧾' }}</span>
            {{ logFiltering ? '没有匹配的日志' : '暂无日志' }}
            <div class="sub">{{ logFiltering ? '试试放宽级别、来源或关键词' : '运行后产生的日志会显示在这里' }}</div>
            <button v-if="logFiltering" class="btn btn-sm" style="margin-top:8px" @click="resetLogFilters">清除筛选</button>
          </div>
          <template v-else>
            <div v-for="row in filteredRows" :key="row.id" class="lv2-row" :data-id="row.id">
              <span class="lv2-time">{{ row.time }}</span>
              <span class="lv2-lv" :class="row.lvClass">{{ row.lvText }}</span>
              <span class="lv2-src" :title="row.srcTitle"><i class="lv2-kind-dot" :class="row.kind"></i>{{ row.srcName }}</span>
              <span class="lv2-msg">{{ row.message }}</span>
            </div>
          </template>
        </div>
      </div>
      <div class="lv2-foot">
        <span>覆盖上传 / STRM / 同步 / 监听 / 签到 / 查重 / 配置等运行与操作 · 「全部日志」为记录总数，缓冲最多 1500 条</span>
        <span>每 2 秒拉取新内容 · 写入 logs/app.log</span>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from 'vue'
import {
  logs,
  logSegments,
  filteredLogs,
  logOverview,
  logFiltering,
  logRowView,
  setLogBodyEl,
  fetchLogs,
  startLogPoll,
  stopLogPoll,
  setLogSearch,
  clearLogSearch,
  toggleLogAuto,
  onLogBodyScroll,
  toggleLogLive,
  resetLogFilters,
  exportLogs,
  clearLogs,
  startLegacyRecordsFetch,
  stopLegacyRecordsFetch,
} from '../composables/useLogs'

const props = defineProps({ active: { type: Boolean, default: false } })

const bodyEl = ref(null)
const filteredRows = computed(() => filteredLogs.value.map(logRowView))

watch(
  () => props.active,
  (on) => {
    if (on) startLegacyRecordsFetch()
    else stopLegacyRecordsFetch()
  },
  { immediate: true }
)

watch(
  () => [logs.auto, logs.live, logs.q, logs.level, logs.source, logs.kind, filteredRows.value.length],
  () => {
    if (logs.auto && logs.live) {
      nextTick(() => {
        if (bodyEl.value) bodyEl.value.scrollTop = bodyEl.value.scrollHeight
      })
    }
  }
)

onMounted(() => {
  setLogBodyEl(bodyEl.value)
  fetchLogs(true)
  startLogPoll()
})

onUnmounted(() => {
  stopLogPoll()
  stopLegacyRecordsFetch()
})
</script>
