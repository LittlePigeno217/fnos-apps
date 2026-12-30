<template>
  <section id="tab-upload" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head page-head-upload">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">上传与配对</span>
            <p class="page-desc">本地文件按配对上传到网盘</p>
          </div>
        </div>
        <span class="grow"></span>
        <button id="uploadFailBadge" class="btn btn-sm btn-danger" :hidden="upload.failCount <= 0" @click="jumpToUploadFailures">
          失败 <b id="uploadFailCount">{{ upload.failCount }}</b> 条
        </button>
      </div>

      <div class="seg ui-card upload-head">
        <div class="upload-top">
          <div id="uploadStats" class="stat-grid upload-statbar" :class="{ uploading: upload.active > 0, 'up-flash': upload.flash }" role="status" aria-live="polite">
            <span id="upDot" class="up-dot" :class="{ on: upload.active > 0 }" aria-hidden="true"></span>
            <span class="up-metric" :class="{ 'is-on': upload.active > 0 }"><span class="up-metric-label">进行中</span><b id="upStatActive" :class="{ 'up-num-tick': uploadTicks.active }">{{ upload.active }}</b></span>
            <span class="up-sep" aria-hidden="true">·</span>
            <span id="upMetricPending" class="up-metric"><span class="up-metric-label">待处理</span><b id="upStatPending" :class="{ 'up-num-tick': uploadTicks.pending }">{{ upload.pending }}</b></span>
            <span id="upSepPending" class="up-sep" aria-hidden="true">·</span>
            <span id="upMetricDirty" class="up-metric" title="本地已改动、等待续传的文件数"><span class="up-metric-label">待续传</span><b id="upStatDirty">{{ upload.dirty }}</b></span>
            <span class="up-sep" aria-hidden="true">·</span>
            <span id="upMetricRisk" class="up-metric" :class="{ 'is-bad': upload.failCount > 0 }" title="失败清单条数"><span class="up-metric-label">风险</span><b id="upStatFail">{{ upload.failCount }}</b></span>
            <span class="grow"></span>
            <span id="upStatWatch" class="up-watch muted" :class="{ on: watchState.running }">{{ uploadWatchText }}</span>
          </div>
          <button
            id="uploadMainBtn"
            class="btn upload-main-btn"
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
            </div>
          </div>
        </div>

        <div id="watchErrorsBox" class="watch-notice watch-notice-err" v-if="watchState.mappingErrors.length">
          <div v-for="(it, idx) in watchState.mappingErrors" :key="idx" class="watch-notice-line">
            {{ it.name || it.id }}：{{ it.error || '配对目录不可访问' }}
          </div>
        </div>
        <div id="watchBaselineHint" class="watch-notice" v-if="watchBaselineHint">{{ watchBaselineHint }}</div>
        <div id="watchScanHint" class="watch-notice muted" v-if="watchScanHint">{{ watchScanHint }}</div>
        <div id="riskBar" class="risk-bar" :class="{ 'is-danger': upload.riskBarColor === 'var(--danger)' }" :hidden="!upload.riskBarVisible" :style="{ color: upload.riskBarColor }">{{ upload.riskBarText }}</div>
        <ErrorBar host="upload" />
      </div>

      <div id="uploadPairs" class="seg ui-card upload-pairs">
        <div class="section-head">
          <span class="section-title">上传配对</span>
          <span class="section-hint">{{ mappingCards.length }} 个</span>
        </div>
        <MappingManager />
      </div>

      <div id="advUploadExt" class="settings-group ui-card upload-cfg">
        <header>上传设置</header>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">附属文件</div>
            <div class="setting-desc">一起上传字幕、海报等附属文件</div>
          </div>
          <div class="setting-control">
            <label class="switch" title="附属文件">
              <input id="uploadIncludeSidecars" type="checkbox" :checked="settingsForm.uploadIncludeSidecars" @change="onUploadChange" />
              <span class="track"></span>
            </label>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">上传节奏</div>
            <div class="setting-desc">每传一个文件停多久、每批传几个</div>
          </div>
          <div class="setting-control">
            <select id="upRisk" v-model="settingsForm.upRisk" @change="markDirty('upload')">
              <option value="conservative">保守（6 秒/个 · 5 个/批）</option>
              <option value="balanced">平衡（3 秒/个 · 10 个/批）</option>
              <option value="aggressive">激进（1.5 秒/个 · 20 个/批）</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">115 访问频率</div>
            <div class="setting-desc">独立于上传节奏</div>
          </div>
          <div class="setting-control">
            <select id="rateLimit" v-model="settingsForm.rateLimit" @change="markDirty('upload')">
              <option value="conservative">保守（最慢）</option>
              <option value="balanced">均衡（推荐）</option>
              <option value="fast">激进（最快）</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">身份冲突</div>
            <div class="setting-desc">重传覆盖可与联动删网盘同开；重传中的文件会等待完成</div>
          </div>
          <div class="setting-control">
            <select id="upConflict" v-model="settingsForm.upConflict" @change="markDirty('upload')">
              <option value="ask">先询问（挂清单）</option>
              <option value="adopt">采用远端</option>
              <option value="reupload">重传覆盖</option>
            </select>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">媒体扩展名</div>
            <div class="setting-desc">会上传并生成 STRM 的后缀，英文逗号分隔</div>
          </div>
          <div class="setting-control setting-control-wide">
            <input
              id="mediaExtensions"
              class="input mono"
              type="text"
              placeholder=".mp4,.mkv,.ts,.iso,…"
              :value="settingsForm.mediaExtensions"
              :aria-invalid="fieldHints.mediaExtensions ? 'true' : 'false'"
              @input="settingsForm.mediaExtensions = $event.target.value"
              @change="markDirty('upload')"
              @blur="validateField('mediaExtensions', settingsForm.mediaExtensions)"
              @keydown.enter.prevent="onSaveUpload"
            />
            <p class="field-hint" :hidden="!fieldHints.mediaExtensions">{{ fieldHints.mediaExtensions }}</p>
          </div>
        </div>
        <div class="setting-row">
          <div class="setting-main">
            <div class="setting-label">附属文件扩展名</div>
            <div class="setting-desc">配合「附属文件」开关生效</div>
          </div>
          <div class="setting-control setting-control-wide">
            <input
              id="sidecarExtensions"
              class="input mono"
              type="text"
              placeholder=".nfo,.jpg,.jpeg,.png,.srt,.ass,…"
              :value="settingsForm.sidecarExtensions"
              :aria-invalid="fieldHints.sidecarExtensions ? 'true' : 'false'"
              @input="settingsForm.sidecarExtensions = $event.target.value"
              @change="markDirty('upload')"
              @blur="validateField('sidecarExtensions', settingsForm.sidecarExtensions)"
              @keydown.enter.prevent="onSaveUpload"
            />
            <p class="field-hint" :hidden="!fieldHints.sidecarExtensions">{{ fieldHints.sidecarExtensions }}</p>
          </div>
        </div>
        <div class="setting-row save-row">
          <span class="grow"></span>
          <span id="advExtResult" class="muted" :style="{ color: settingsForm.advExtColor }">{{ settingsForm.advExtResult }}</span>
          <button class="btn" @click="restoreDefaultExtensions">恢复默认</button>
          <span id="uploadCfgStatus" class="muted" :style="{ color: fieldStatusColor.upload }">{{ areaStatusText('upload') }}</span>
          <button v-if="hasMappingDraft" id="mappingDiscardBtn" class="btn btn-sm" @click="discardMappingChanges">放弃配对改动</button>
          <button id="uploadSaveBtn" class="btn" :class="{ primary: isDirty('upload') }" :disabled="saving" :aria-busy="saving ? 'true' : undefined" @click="onSaveUpload">保存上传</button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import MappingManager from '../components/MappingManager.vue'
import {
  upload,
  uploadTicks,
  watchState,
  uploadMainBusy,
  uploadWatchText,
  watchBaselineHint,
  watchScanHint,
  jumpToUploadFailures,
  toggleFailures,
  retryAllFailures,
  retryUploadFailure,
  dismissUploadFailure,
  onUploadMainAction,
} from '../composables/useUpload'
import { mappingCards, hasMappingDraft, discardMappingChanges } from '../composables/useMappings'
import { settingsForm, saveUploadCfg, restoreDefaultExtensions } from '../composables/useSettings'
import { markDirty, isDirty, fieldStatusColor, areaStatusText } from '../composables/useDirty'
import { fieldHints, validateField } from '../composables/useValidation'

defineProps({ active: { type: Boolean, default: false } })

const acting = ref(false)
const saving = ref(false)

async function onMainAction() {
  if (acting.value) return
  acting.value = true
  try {
    await onUploadMainAction()
  } finally {
    acting.value = false
  }
}

async function onSaveUpload() {
  if (saving.value) return
  saving.value = true
  try {
    await saveUploadCfg()
  } finally {
    saving.value = false
  }
}

function onUploadChange(ev) {
  settingsForm.uploadIncludeSidecars = ev.target.checked
  markDirty('upload')
}

function fmtTime(ts) {
  const d = new Date(ts || Date.now())
  return isNaN(d.getTime()) ? '' : d.toLocaleString()
}
</script>
