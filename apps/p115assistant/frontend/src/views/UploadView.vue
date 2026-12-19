<template>
  <section id="tab-upload" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head">
        <p class="page-desc">把本地文件按配对上传到网盘，并生成 STRM。</p>
        <span class="grow"></span>
        <button id="uploadFailBadge" class="btn btn-sm btn-danger" :hidden="upload.failCount <= 0" @click="jumpToUploadFailures">
          失败 <b id="uploadFailCount">{{ upload.failCount }}</b> 条
        </button>
      </div>
      <div class="seg ui-card upload-head">
        <div class="upload-top">
          <div id="uploadStats" class="stat-grid upload-statbar" :class="{ uploading: upload.active > 0, 'up-flash': upload.flash }" role="status" aria-live="polite">
            <span id="upDot" class="up-dot" :class="{ on: upload.active > 0 }" aria-hidden="true"></span>
            <span class="up-metric">进行中 <b id="upStatActive" :class="{ 'up-num-tick': uploadTicks.active }">{{ upload.active }}</b></span>
            <span class="up-sep" aria-hidden="true">·</span>
            <span id="upMetricPending" class="up-metric">待处理 <b id="upStatPending" :class="{ 'up-num-tick': uploadTicks.pending }">{{ upload.pending }}</b></span>
            <span id="upSepPending" class="up-sep" aria-hidden="true">·</span>
            <span id="upMetricRisk" class="up-metric" title="失败清单条数；下方「失败 N 项」可逐条重试">风险 <b id="upStatFail">{{ upload.failCount }}</b></span>
            <span class="grow"></span>
            <span id="upStatWatch" class="up-watch muted" :class="{ on: watchState.running }">{{ uploadWatchText }}</span>
          </div>
          <button
            id="uploadMainBtn"
            class="btn btn-sm upload-main-btn"
            :class="uploadMainBusy ? 'btn-danger' : 'primary'"
            :data-state="uploadMainBusy ? 'busy' : 'idle'"
            :title="uploadMainBusy ? '取消当前上传任务（二次确认）' : '立即扫描并上传全部待处理文件'"
            :disabled="upload.mainCanceling"
            :aria-busy="acting ? 'true' : undefined"
            @click="onMainAction"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <template v-if="uploadMainBusy">
                <path d="M6 6h12v12H6z"/>
              </template>
              <template v-else>
                <path d="M12 16V4"/><path d="m6 9 6-5 6 5"/><path d="M4 20h16"/>
              </template>
            </svg>
            <span class="um-label">{{ upload.mainCanceling ? '取消中…' : uploadMainBusy ? '取消任务' : '立即上传全部' }}</span>
          </button>
        </div>
        <div id="uploadFailuresBox" class="card card-flush ui-card upload-fails" :hidden="!upload.failVisible">
          <div class="upload-fails-summary">
            <span class="up-fails-title">失败 <span id="upFailCount" class="pill" :class="upload.failCount > 0 ? 'danger' : 'neutral'">{{ upload.failCount }}</span> 项</span>
            <span id="upFailFirst" class="muted up-fails-first">{{ upload.failFirst }}</span>
            <div class="upload-fails-tools">
              <button id="upFailToggle" class="btn btn-sm" :aria-expanded="String(upload.failOpen)" @click="toggleFailures">{{ upload.failOpen ? '收起' : '查看全部' }}</button>
              <button class="btn btn-sm" @click="retryAllFailures">全部重试</button>
            </div>
          </div>
          <div id="upFailBody" class="upload-fails-body" :hidden="!upload.failOpen">
            <div class="table-wrap">
              <table id="upFailTable" class="table" :hidden="!upload.failItems.length">
                <thead><tr><th class="col-file">文件</th><th class="col-reason">原因</th><th class="col-time">时间</th><th class="ops"></th></tr></thead>
                <tbody id="upFailList">
                  <tr v-if="upload.failLoading && !upload.failItems.length">
                    <td colspan="4">
                      <div class="skeleton skeleton-line"></div>
                      <div class="skeleton skeleton-line"></div>
                      <div class="skeleton skeleton-line"></div>
                    </td>
                  </tr>
                  <tr v-for="(it, idx) in upload.failItems" :key="idx">
                    <td class="col-file" :title="it.path"><span class="name">{{ it.name }}</span> <span class="muted">{{ it.mapping || '' }}</span></td>
                    <td class="col-reason"><span class="mono" :title="it.error || ''">{{ it.error || '未知原因' }}</span></td>
                    <td class="col-time muted">{{ fmtTime(it.ts) }}</td>
                    <td class="ops">
                      <button class="btn btn-sm" @click="retryUploadFailure(it.path)">重试</button>
                      <button class="btn btn-sm btn-danger" title="从失败清单移除，不再尝试" @click="dismissUploadFailure(it.path)">忽略</button>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
            <div id="upFailEmpty" class="empty-state empty-no-match" :hidden="upload.failItems.length > 0">
              <div class="empty-title">还没有失败记录</div>
              <div class="empty-desc">当前上传列表没有失败的条目。</div>
            </div>
          </div>
        </div>
        <div id="riskBar" class="risk-bar" :hidden="!upload.riskBarVisible" :style="{ color: upload.riskBarColor }">{{ upload.riskBarText }}</div>
        <ErrorBar host="upload" />
      </div>
      <div class="seg ui-card upload-tasks">
        <div id="taskWrap" class="table-wrap" :hidden="!mappingCards.length">
          <table id="taskTable" class="table upload-task-table">
            <thead>
              <tr>
                <th class="col-name">名称</th>
                <th class="col-target task-col-target">目标</th>
                <th class="col-status">状态</th>
              </tr>
            </thead>
            <tbody id="taskList">
              <tr v-for="m in mappingCards" :key="m._key" class="upload-task-row" :data-lead="mappingStatus(m).lead">
                <td class="col-name cell-ellipsis" :title="m.name || '未命名配对'">{{ m.name || '未命名配对' }}</td>
                <td class="col-target task-col-target cell-ellipsis" :title="mappingTargetTitle(m)">{{ (m.source || '未选择') + ' → ' + (m.target_path || '115 根目录') }}</td>
                <td class="col-status">
                  <span class="row-badge" :class="mappingStatus(m).cls" :title="mappingStatus(m).title">{{ mappingStatus(m).text }}</span>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div id="taskEmpty" class="empty-state empty-no-data" :hidden="mappingCards.length > 0">
          <div class="empty-title">还没有配对</div>
          <div class="empty-desc">有配对后，上传任务会显示在这里。</div>
        </div>
      </div>
      <div id="mappingBrief" class="seg ui-card mapping-brief">
        <div class="mapping-brief-main">
          <div class="mapping-brief-title">配对管理</div>
          <div id="mappingBriefText" class="muted">{{ mappingBriefText }}</div>
        </div>
        <button id="mappingJump" class="btn btn-sm" @click="gotoSettingsUpload">去设置页管理配对</button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, computed } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import {
  upload,
  uploadTicks,
  watchState,
  uploadMainBusy,
  uploadWatchText,
  jumpToUploadFailures,
  toggleFailures,
  retryAllFailures,
  retryUploadFailure,
  dismissUploadFailure,
  onUploadMainAction,
} from '../composables/useUpload'
import { mappingCards, mappingBriefText, mappingTargetTitle, mappingStatus } from '../composables/useMappings'
import { gotoSettingsUpload } from '../composables/useAppState'

defineProps({ active: { type: Boolean, default: false } })

const acting = ref(false)

async function onMainAction() {
  if (acting.value) return
  acting.value = true
  try {
    await onUploadMainAction()
  } finally {
    acting.value = false
  }
}

function fmtTime(ts) {
  const d = new Date(ts || Date.now())
  return isNaN(d.getTime()) ? '' : d.toLocaleString()
}
</script>
