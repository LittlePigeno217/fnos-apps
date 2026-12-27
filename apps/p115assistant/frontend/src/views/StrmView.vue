<template>
  <section id="tab-link" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head page-head-strm">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">STRM 流水线</span>
            <p class="page-desc">按配对生成 .strm 播放文件</p>
          </div>
        </div>
      </div>

      <div class="seg ui-card strm-pairs">
        <div class="section-head">
          <span class="section-title">配对</span>
          <span class="section-hint">{{ strmCards.length }} 组</span>
        </div>
        <div id="strmList">
          <StrmCard v-for="m in strmCards" :key="m._key" :m="m" />
        </div>
        <div id="strmEmpty" class="empty-state empty-no-data" :hidden="strmCards.length > 0">
          <div class="empty-title">还没有配对</div>
          <div class="empty-desc">点「添加配对」，选好两个目录再生成。</div>
        </div>
        <div class="toolbar strm-pairs-actions">
          <button id="strmAddBtn" class="btn" @click="addStrmCard">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
            添加配对
          </button>
        </div>
      </div>

      <div class="seg ui-card strm-head">
        <div class="section-head">
          <span class="section-title">生成与同步</span>
          <span class="section-hint">{{ strmJob.visible ? '任务进行中' : '按配对输出 .strm' }}</span>
        </div>
        <div
          id="strmOverview"
          class="strm-overview"
          :class="{ 'is-expanded': strmJob.overviewExpanded }"
          :hidden="!strmJob.overview.visible"
          aria-label="同步概览"
        >
          <div class="so-cell so-time">
            <div class="so-label">上次同步</div>
            <div id="strmStatTime" class="so-value" :title="strmJob.overview.timeTitle">{{ strmJob.overview.timeText }}</div>
            <div id="strmStatDuration" class="so-sub" :hidden="!strmJob.overview.duration">{{ strmJob.overview.duration }}</div>
          </div>
          <div class="so-cell so-result">
            <div class="so-label">结果</div>
            <div class="so-value">
              <span id="strmStatResult" class="pill" :class="strmJob.overview.resultCls">{{ strmJob.overview.resultLabel }}</span><span id="strmStatErrors" class="so-err" :hidden="strmJob.overview.errors <= 0">{{ strmJob.overview.errors > 0 ? '错误 ' + strmJob.overview.errors : '' }}</span>
            </div>
          </div>
          <div class="so-cell so-change">
            <div class="so-label">变更</div>
            <div id="strmStatAddUpd" class="so-value">
              <span :class="{ 'so-zero': !strmJob.overview.added }">新增 {{ strmJob.overview.added }}</span> · <span :class="{ 'so-zero': !strmJob.overview.updated }">更新 {{ strmJob.overview.updated }}</span>
            </div>
          </div>
          <div class="so-cell so-clean">
            <div class="so-label">清理</div>
            <div id="strmStatDelSkip" class="so-value">
              <span :class="{ 'so-zero': !strmJob.overview.removed }">删除 {{ strmJob.overview.removed }}</span> · <span :class="{ 'so-zero': !strmJob.overview.skipped }">跳过 {{ strmJob.overview.skipped }}</span>
            </div>
          </div>
          <button
            id="strmStatsToggle"
            class="so-toggle"
            type="button"
            :aria-expanded="String(strmJob.overviewExpanded)"
            aria-controls="strmOverview"
            @click="toggleStrmOverview"
          >{{ strmJob.overviewExpanded ? '收起' : '明细' }}</button>
        </div>
        <p id="strmOverviewEmpty" class="strm-overview-empty" :hidden="strmJob.overview.visible">还没有同步记录</p>
        <div class="toolbar strm-actions">
          <button
            id="strmGenerateBtn"
            class="btn"
            :disabled="!strmCards.length || generating"
            :title="strmCards.length ? '' : '先添加配对，再生成 STRM'"
            :aria-busy="generating ? 'true' : undefined"
            @click="onGenerate"
          >生成 STRM（全部）</button>
          <button id="strmOnceBtn" class="btn" @click="toggleOnceCard">临时生成一次</button>
          <button id="strmRefreshBtn" class="btn" @click="refreshStrmPage">刷新</button>
          <p class="seg-note strm-actions-note">只生成播放链接，媒体留在 115 网盘。<span id="strmHelp">{{ strmHelp }}</span></p>
        </div>
        <div id="strmJobArea">
          <div id="strmJobCard" class="card card-flush ui-card" :class="{ 'card-danger': jobDanger }" :hidden="!strmJob.visible">
            <div class="card-header">
              <span id="strmJobState" class="pill" :class="jobInfo.cls">{{ jobInfo.label }}</span>
              <span id="strmJobText" class="strm-job-text grow">{{ strmJob.jobText }}</span>
              <button
                id="strmJobCancelBtn"
                class="btn btn-sm btn-danger"
                :hidden="!(strmJob.job && strmJob.job.state === 'running')"
                :disabled="strmJob.cancelBusy"
                :aria-busy="strmJob.cancelBusy ? 'true' : undefined"
                @click="cancelStrmJob"
              >{{ strmJob.cancelBusy ? '中止中…' : '中止' }}</button>
            </div>
            <div class="card-body">
              <div class="progress"><div id="strmJobBar" class="progress-fill" :style="{ width: strmJob.pct.toFixed(1) + '%' }"></div></div>
            </div>
          </div>
          <div id="strmResult" hidden :style="{ color: strmJob.resultColor }">{{ strmJob.resultText }}</div>
        </div>
        <div id="strmOnceCard" class="seg ui-card strm-once-card" :hidden="!strmOnce.visible">
          <p class="seg-note">临时生成：不保存成配对，已有 STRM 会被更新。</p>
          <div class="field-row strm-once-row">
            <span class="muted strm-once-label">115 目录</span>
            <button class="btn" @click="pickOnce('src115')">选择 115 目录</button>
            <div class="strm-once-value" id="strmOnceSource">
              <span v-if="strmOnce.source_cid" class="mono">{{ strmOnce.source_name || strmOnce.source_cid }}</span>
              <span v-else class="muted">未选择</span>
            </div>
          </div>
          <div class="field-row strm-once-row">
            <span class="muted strm-once-label">输出目录</span>
            <button class="btn" @click="pickOnce('tgtlocal')">选择输出目录</button>
            <div class="strm-once-value" id="strmOnceTarget">
              <span v-if="strmOnce.target_dir" class="mono">{{ strmOnce.target_dir }}</span>
              <span v-else class="muted">未选择</span>
            </div>
          </div>
          <div class="field-row strm-once-foot">
            <span id="strmOnceResult" class="muted" :hidden="!strmOnce.resultText" :style="{ color: strmOnce.resultColor }">{{ strmOnce.resultText }}</span>
            <button class="btn" @click="toggleOnceCard">关闭</button>
            <button
              id="strmOnceRunBtn"
              class="btn primary"
              :disabled="!onceReady"
              :aria-busy="strmOnce.running ? 'true' : undefined"
              @click="runStrmOnce"
            >生成一次</button>
          </div>
        </div>
      </div>

      <div class="strm-cfg-grid">
        <div id="strmGenGroup" class="settings-group ui-card">
          <header>STRM 设置</header>
          <div class="setting-row">
            <div class="setting-main">
              <div class="setting-label">播放地址</div>
              <div class="setting-desc">留空自动检测；端口沿用播放代理端口</div>
            </div>
            <div class="setting-control setting-control-url">
              <input
                id="strmBaseUrl"
                class="input mono"
                type="text"
                placeholder="留空自动检测"
                :value="strmBaseUrl"
                :aria-invalid="fieldHints.strmBaseUrl ? 'true' : 'false'"
                @input="onBaseUrlInput"
                @change="markDirty('strm')"
                @blur="validateField('strmBaseUrl', strmBaseUrl)"
                @keydown.enter.prevent="onSaveStrm"
              />
              <p class="field-hint" :hidden="!fieldHints.strmBaseUrl">{{ fieldHints.strmBaseUrl }}</p>
              <div id="strmRelayHint" class="muted setting-field-note">{{ strmRelayHint }}</div>
              <div id="strmOutboundHint" class="muted setting-field-note">{{ strmOutboundHint }}</div>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-main">
              <div class="setting-label">上传后生成 STRM</div>
              <div class="setting-desc">在输出目录生成 .strm</div>
            </div>
            <div class="setting-control">
              <label class="switch" title="上传后生成 STRM">
                <input id="upGenStrm" type="checkbox" :checked="settingsForm.upGenStrm" @change="onStrmChange" />
                <span class="track"></span>
              </label>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-main">
              <div class="setting-label">上传后删除本地文件</div>
              <div class="setting-desc">删掉本地源文件，不可找回；目录不能重叠</div>
            </div>
            <div class="setting-control">
              <label class="switch" title="上传后删除本地文件">
                <input id="upDelSrc" type="checkbox" :checked="settingsForm.upDelSrc" @change="onStrmChange" />
                <span class="track"></span>
              </label>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-main">
              <div class="setting-label">只生成新增</div>
              <div class="setting-desc">开：处理新增/修改并清理多余；关：只补缺失</div>
            </div>
            <div class="setting-control">
              <label class="switch" title="只生成新增">
                <input id="strmIncremental" type="checkbox" :checked="strmIncremental" @change="onStrmFlagChange('inc', $event)" />
                <span class="track"></span>
              </label>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-main">
              <div class="setting-label">复制字幕和海报</div>
              <div class="setting-desc">字幕、海报、简介一起复制</div>
            </div>
            <div class="setting-control">
              <label class="switch" title="复制字幕和海报">
                <input id="strmAddSubtitles" type="checkbox" :checked="strmAddSubtitles" @change="onStrmFlagChange('sub', $event)" />
                <span class="track"></span>
              </label>
            </div>
          </div>
          <ErrorBar host="strm" />
          <div class="setting-row save-row">
            <span class="grow"></span>
            <span id="strmCfgStatus" class="muted" :style="{ color: fieldStatusColor.strm }">{{ areaStatusText('strm') }}</span>
            <button id="strmSaveBtn" class="btn" :class="{ primary: isDirty('strm') }" :disabled="savingStrm" :aria-busy="savingStrm ? 'true' : undefined" @click="onSaveStrm">保存 STRM</button>
          </div>
        </div>

        <div id="settingsGroupCleanup" class="settings-group ui-card danger-zone">
          <header>删除与清理</header>
          <div id="strmReverseRow" class="setting-row strm-guard">
            <div class="setting-main">
              <div class="strm-reverse-head" title="删本地 STRM 时是否连带删网盘（进 115 回收站，可找回）">
                <span class="strm-reverse-title">联动删网盘</span>
                <span id="strmReverseBadge" class="pill" :class="strmReverseState.badgeCls" :title="reverseBadgeTitle">{{ strmReverseState.badgeText }}</span>
              </div>
              <div id="strmReverseDesc" class="muted strm-reverse-desc">{{ strmReverseState.desc }}</div>
              <div class="strm-pending-line">
                <button
                  id="strmPendingBtn"
                  :class="strmPendingButton.cls"
                  :disabled="strmPendingButton.disabled"
                  @click="openStrmPending"
                >{{ strmPendingButton.text }}</button>
              </div>
              <div id="strmLastRun" class="muted strm-last-run" :title="strmLastRunText">{{ strmLastRunText }}</div>
            </div>
            <div class="setting-control">
              <label class="switch" title="开：删本地 STRM 时同时删网盘对应文件（进 115 回收站，可找回）；关：只记日志不动网盘">
                <input id="strmReverseSwitch" type="checkbox" :checked="strmReverseState.switchOn" @change="onReverseSwitch" />
                <span class="track"></span>
              </label>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, computed } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import StrmCard from '../components/StrmCard.vue'
import {
  strmCards,
  strmHelp,
  strmOnce,
  strmJob,
  onceReady,
  strmBaseUrl,
  strmRelayHint,
  strmOutboundHint,
  strmIncremental,
  strmAddSubtitles,
  addStrmCard,
  toggleOnceCard,
  pickOnce,
  runStrmOnce,
  toggleStrmOverview,
  runStrmSync,
  cancelStrmJob,
  refreshStrmPage,
} from '../composables/useStrm'
import { strmStateInfo } from '../utils/format'
import { settingsForm, saveStrmCfg } from '../composables/useSettings'
import { markDirty, isDirty, fieldStatusColor, areaStatusText } from '../composables/useDirty'
import { fieldHints, validateField } from '../composables/useValidation'
import {
  strmReverseState,
  strmPendingButton,
  strmLastRunText,
  onStrmReverseToggle,
  openStrmPending,
} from '../composables/useStrmDelete'

defineProps({ active: { type: Boolean, default: false } })

const generating = ref(false)
const savingStrm = ref(false)

const jobInfo = computed(() => {
  const job = strmJob.job
  return job ? strmStateInfo(job) : { label: '任务', cls: 'neutral' }
})
const jobDanger = computed(() => {
  const job = strmJob.job
  return !!(job && (job.state === 'error' || job.state === 'cancelled'))
})
const reverseBadgeTitle = computed(() => strmReverseState.value.enabled
  ? '联动删网盘已启用：删本地 STRM 会连带处理网盘（115 回收站能找回）'
  : '联动删网盘已关闭：删本地 STRM 不动网盘')

async function onGenerate() {
  if (generating.value) return
  generating.value = true
  try {
    await runStrmSync()
  } finally {
    generating.value = false
  }
}

function onStrmChange(ev) {
  if (ev.target.id === 'upGenStrm') settingsForm.upGenStrm = ev.target.checked
  else settingsForm.upDelSrc = ev.target.checked
  markDirty('strm')
}
function onStrmFlagChange(which, ev) {
  if (which === 'inc') strmIncremental.value = ev.target.checked
  else strmAddSubtitles.value = ev.target.checked
  markDirty('strm')
}
function onBaseUrlInput(ev) {
  strmBaseUrl.value = ev.target.value
  markDirty('strm')
}

async function onSaveStrm() {
  if (savingStrm.value) return
  savingStrm.value = true
  try {
    await saveStrmCfg()
  } finally {
    savingStrm.value = false
  }
}

async function onReverseSwitch(ev) {
  const target = ev.target
  const want = target.checked === true
  const ok = await onStrmReverseToggle(want)
  if (!ok) target.checked = !want
  else target.checked = strmReverseState.value.switchOn
}
</script>
