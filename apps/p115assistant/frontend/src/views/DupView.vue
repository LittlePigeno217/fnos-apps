<template>
  <section id="tab-dup" class="pane" :hidden="!active">
    <div class="tab-stack dup-list-stack">
      <div class="page-head dup-head">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">重复扫描</span>
            <p class="page-desc">查找重复 STRM 并按组清理</p>
          </div>
        </div>
        <span class="grow"></span>
        <div class="page-actions dup-head-actions">
          <button
            id="dupScanBtn"
            class="btn primary"
            :disabled="dup.scanBusy"
            :aria-busy="dup.scanBusy ? 'true' : undefined"
            @click="runDupScan"
          >开始扫描</button>
          <button id="dupClearHistoryBtn" class="btn" :disabled="dup.clearHistoryBusy" @click="clearDupHistory">清空查重历史</button>
          <button id="dupGlobalBtn" class="btn" :disabled="dupGlobalDisabled" @click="openDupGlobalDialog">批量处理</button>
        </div>
        <ErrorBar host="dup" />
      </div>
      <details
        id="dupOrphanLedger"
        class="fold dup-orphans"
        :hidden="!dupOrphan.visible"
        :open="dup.orphanOpen"
        @toggle="onOrphanToggle"
      >
        <summary><span id="dupOrphanLedgerNote">{{ dupOrphan.note }}</span> <span class="dup-orphans-toggle">查看</span></summary>
        <ul id="dupOrphanLedgerSamples" class="dup-orphans-samples">
          <li v-for="(p, idx) in dupOrphan.samples" :key="idx" :title="p">{{ p }}</li>
        </ul>
        <div class="dup-orphans-actions">
          <button id="dupOrphanPruneBtn" class="btn btn-sm" type="button" :disabled="dup.orphanPruneBusy" @click="dismissDupOrphans">{{ dup.orphanPruneLabel }}</button>
          <span id="dupOrphanPruneResult" class="muted">{{ dup.orphanPruneResult }}</span>
        </div>
      </details>
      <details
        id="dupSuppress"
        class="fold dup-orphans"
        :hidden="!dup.suppressVisible"
        :open="dup.suppressOpen"
        @toggle="onSuppressToggle"
      >
        <summary><span id="dupSuppressNote">{{ dupSuppressNote }}</span> <span class="dup-orphans-toggle">查看</span></summary>
        <p id="dupSuppressIntro" class="muted dup-suppress-intro">已删除的 STRM 记录：同步时不会重新生成；移除不会删除网盘文件。</p>
        <div id="dupSuppressTools" class="field-row dup-suppress-tools">
          <span class="search-input dup-suppress-search">
            <svg class="search-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/></svg>
            <input
              id="dupSuppressSearch"
              type="search"
              placeholder="按路径筛选…"
              :value="dup.suppressQuery"
              @input="dup.suppressQuery = $event.target.value"
            />
            <button type="button" class="search-clear" :hidden="!dup.suppressQuery.trim()" aria-label="清除搜索" @click="dup.suppressQuery = ''">×</button>
          </span>
          <span id="dupSuppressCount" class="muted dup-suppress-count">{{ dupSuppressFiltered.countText }}</span>
          <span class="grow"></span>
          <button
            id="dupSuppressClearBtn"
            class="btn btn-sm btn-danger"
            type="button"
            :disabled="!dup.suppressItems.length"
            @click="clearDupSuppress"
          >清空</button>
        </div>
        <ul id="dupSuppressList" class="dup-suppress-list">
          <li v-if="dup.suppressError" class="err dup-suppress-item">{{ dup.suppressError }}</li>
          <li v-else-if="!dupSuppressFiltered.all.length" class="muted dup-suppress-item">暂无排除记录</li>
          <li v-else-if="!dupSuppressFiltered.shown.length" class="muted dup-suppress-item">没有符合条件的记录</li>
          <template v-else>
            <li
              v-for="it in dupSuppressFiltered.shown"
              :key="it.path"
              class="dup-member dup-file-row dup-suppress-row"
              :data-suppress-path="it.path"
            >
              <span class="dup-path" :title="it.path">{{ dupSuppressShortPath(it.path) }}</span>
              <span class="muted">{{ suppressWhen(it) }}</span>
              <span class="muted">{{ dupSuppressStateText(it.cloudDelete) }}</span>
              <div class="dup-file-actions">
                <button class="btn btn-sm btn-danger" type="button" :data-path="it.path" @click="removeDupSuppressEntry(it.path)">删除</button>
              </div>
            </li>
          </template>
        </ul>
      </details>
      <div v-if="dup.report && dup.report.schemaVersion === 2" class="dup-summary">
        <div class="dup-sum-item">
          <span class="dup-sum-num">{{ Number(dup.report.scannedFiles) || 0 }}</span>
          <span class="dup-sum-label">已扫描文件</span>
        </div>
        <div class="dup-sum-item">
          <span class="dup-sum-num">{{ dupGroups.length }}</span>
          <span class="dup-sum-label">重复组</span>
        </div>
        <div class="dup-sum-item">
          <span class="dup-sum-num">{{ dupRecentRows.length }}</span>
          <span class="dup-sum-label">已处理文件</span>
        </div>
      </div>
      <div class="seg ui-card seg-flat dup-list">
        <div class="section-head dup-list-head">
          <span class="section-title">扫描结果</span>
          <span v-if="dup.report && dup.report.schemaVersion === 2" class="section-hint">{{ dupGroups.length }} 组重复</span>
        </div>
        <div id="dupGroups" class="dup-body">
          <template v-if="dup.scanning && !dup.report">
            <div v-for="n in 6" :key="n" class="skeleton skeleton-line"></div>
          </template>
          <template v-else-if="dup.report && dup.report.schemaVersion === 2">
            <template v-if="dupGroups.length">
              <button
                v-for="g in dupGroups"
                :key="g.groupKey"
                class="dup-card"
                type="button"
                tabindex="0"
                aria-haspopup="dialog"
                :data-group="g.groupKey"
                @click="openDupGroupDialog(g.groupKey)"
              >
                <span class="dup-card-name" :title="dupMediaName(g.files)">{{ dupMediaName(g.files) }}</span>
                <span class="dup-card-note" :title="g.note || ''">{{ g.note || '' }}</span>
                <span class="dup-metric">{{ dupGroupMetric(g) }}<small v-if="removedCount(g) > 0" class="dup-deleted-count">已删 {{ removedCount(g) }}</small></span>
              </button>
            </template>
            <p v-else class="empty-state">没有发现重复 STRM（共检查 {{ Number(dup.report.scannedFiles) || 0 }} 个）</p>
          </template>
          <p v-else class="empty-state">点「开始扫描」查找重复 STRM</p>
        </div>
      </div>
      <div id="dupRecent" class="dup-recent" aria-live="polite">
        <DupFileRow
          v-for="row in dupRecentRows"
          :key="row.groupKey + '|' + row.file.path"
          :file="row.file"
          :result="row"
          :group-key="row.groupKey"
        />
      </div>
      <div id="dupAuditBox" class="seg seg-flat" :hidden="!dupQueue.visible">
        <div class="dup-actions">
          <b>处理列表</b><span id="dupQueueMeta" class="muted">{{ dupQueueView.meta }}</span><span class="grow"></span>
          <button class="btn btn-sm" @click="loadDupQueue">刷新</button>
        </div>
        <div id="dupQueueActive" class="dup-queue-active">
          <template v-if="dupQueueView.active.length">
            <div v-for="(it, idx) in dupQueueView.active" :key="idx" :class="it.cls">
              <span class="dup-queue-dot"></span>
              <span class="dup-queue-state">{{ it.text }}</span>
              <span class="dup-path" :title="it.path">{{ it.path }}</span>
              <span class="muted">{{ it.when }}</span>
            </div>
          </template>
          <p v-else class="empty-state">当前没有正在处理的文件</p>
        </div>
        <div id="dupQueueNote" class="dup-queue-note" :hidden="!dupQueueView.noteVisible">{{ dupQueueView.note }}</div>
        <div id="dupAuditList" class="dup-queue-history">
          <template v-if="dupQueueView.history.length">
            <div v-for="(it, idx) in dupQueueView.history" :key="'h-' + idx" :class="it.cls">
              <span class="dup-queue-dot"></span>
              <span class="dup-queue-state">{{ it.text }}</span>
              <span class="dup-path" :title="it.path">{{ it.path }}</span>
              <span class="muted">{{ it.when }}</span>
            </div>
          </template>
          <p v-else class="empty-state">还没有已完成记录</p>
        </div>
      </div>
      <DupDetailDialog />
      <DupBatchDialog />
      <DupGlobalDialog />
    </div>
  </section>
</template>

<script setup>
import { onMounted, onUnmounted } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import DupFileRow from '../components/dup/DupFileRow.vue'
import DupDetailDialog from '../components/dup/DupDetailDialog.vue'
import DupBatchDialog from '../components/dup/DupBatchDialog.vue'
import DupGlobalDialog from '../components/dup/DupGlobalDialog.vue'
import {
  dup,
  dupGroups,
  dupGlobalDisabled,
  dupOrphan,
  dupSuppressFiltered,
  dupSuppressNote,
  dupRecentRows,
  dupQueue,
  dupQueueView,
  dupRowResults,
  dupTabVisible,
  runDupScan,
  openDupGlobalDialog,
  clearDupHistory,
  dismissDupOrphans,
  clearDupSuppress,
  removeDupSuppressEntry,
  openDupGroupDialog,
  loadDupQueue,
  onDupVisibilityChange,
  onDupSuppressToggle,
} from '../composables/useDup'
import {
  dupMediaName,
  dupGroupMetric,
  dupLocallyDeleted,
  dupSuppressShortPath,
  dupSuppressStateText,
  fmtDupTime,
} from '../utils/format'

defineProps({ active: { type: Boolean, default: false } })

function removedCount(group) {
  let n = 0
  for (const row of dupRowResults.values()) {
    if (dupLocallyDeleted(row) && row.groupKey === group.groupKey && !group.files.some((f) => f.path === row.file.path)) n++
  }
  return n
}
function suppressWhen(it) {
  return it && it.at ? fmtDupTime(Date.parse(it.at)) : '—'
}
function onOrphanToggle(ev) {
  dup.orphanOpen = ev.target.open
}
function onSuppressToggle(ev) {
  dup.suppressOpen = ev.target.open
  onDupSuppressToggle(ev.target.open)
}

onMounted(() => {
  document.addEventListener('visibilitychange', onDupVisibilityChange)
})
onUnmounted(() => {
  document.removeEventListener('visibilitychange', onDupVisibilityChange)
})
</script>
