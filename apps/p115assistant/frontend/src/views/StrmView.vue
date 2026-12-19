<template>
  <section id="tab-link" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head"><p class="page-desc">管理配对与 STRM 生成。删本地 STRM 是否连带清理网盘，在「设置」里控制。</p></div>
      <div class="seg seg-flat ui-card strm-pairs">
        <div id="strmList">
          <StrmCard v-for="m in strmCards" :key="m._key" :m="m" />
        </div>
        <div id="strmEmpty" class="empty-state empty-no-data" :hidden="strmCards.length > 0">
          <div class="empty-title">还没有配对</div>
          <div class="empty-desc">点「添加配对」→ 选 115 目录 → 选输出目录 → 点「生成 STRM（全部）」。</div>
        </div>
        <div class="toolbar strm-pairs-actions">
          <button id="strmAddBtn" class="btn primary" @click="addStrmCard">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>
            添加配对
          </button>
        </div>
      </div>
      <div class="seg ui-card strm-head">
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
        <p id="strmOverviewEmpty" class="strm-overview-empty" :hidden="strmJob.overview.visible">还没有同步记录，点「生成 STRM（全部）」开始</p>
        <div class="toolbar strm-actions">
          <button
            id="strmGenerateBtn"
            class="btn"
            :disabled="!strmCards.length || generating"
            :title="strmCards.length ? '' : '先添加配对，再生成 STRM'"
            :aria-busy="generating ? 'true' : undefined"
            @click="onGenerate"
          >生成 STRM（全部）</button>
          <span v-if="!strmCards.length" class="muted" style="font-size:12px">先点「添加配对」，再生成 STRM</span>
          <button id="strmOnceBtn" class="btn" @click="toggleOnceCard">临时生成一次</button>
          <button id="strmRefreshBtn" class="btn" @click="refreshStrmPage">刷新</button>
          <p class="seg-note strm-actions-note">STRM（播放文件，.strm）只在本地生成播放链接，媒体文件仍留在 115 网盘。<span id="strmHelp">{{ strmHelp }}</span></p>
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
        <div id="strmOnceCard" class="seg ui-card" :hidden="!strmOnce.visible" style="padding:var(--sp-4) 16px; margin-top:var(--sp-3)">
          <p class="seg-note" style="margin-bottom:var(--sp-3)">临时生成：把 115 目录里的片子一次生成到输出目录，不保存成配对。</p>
          <div class="field-row" style="align-items:center">
            <span class="muted" style="width:84px;flex:none">115 目录</span>
            <button class="btn" @click="pickOnce('src115')">选择 115 目录</button>
            <div style="flex:1;min-width:0" id="strmOnceSource">
              <span v-if="strmOnce.source_cid" class="mono">{{ strmOnce.source_name || strmOnce.source_cid }}</span>
              <span v-else class="muted">未选择</span>
            </div>
          </div>
          <div class="field-row" style="margin-top:var(--sp-3);align-items:center">
            <span class="muted" style="width:84px;flex:none">输出目录</span>
            <button class="btn" @click="pickOnce('tgtlocal')">选择输出目录</button>
            <div style="flex:1;min-width:0" id="strmOnceTarget">
              <span v-if="strmOnce.target_dir" class="mono">{{ strmOnce.target_dir }}</span>
              <span v-else class="muted">未选择</span>
            </div>
          </div>
          <div class="field-row" style="margin-top:var(--sp-4);justify-content:flex-end">
            <span id="strmOnceResult" class="muted" :hidden="!strmOnce.resultText" :style="{ color: strmOnce.resultColor }">{{ strmOnce.resultText }}</span>
            <button class="btn" @click="toggleOnceCard">关闭</button>
            <button
              id="strmOnceRunBtn"
              class="btn"
              :disabled="!onceReady"
              :aria-busy="strmOnce.running ? 'true' : undefined"
              @click="runStrmOnce"
            >生成一次</button>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, computed } from 'vue'
import StrmCard from '../components/StrmCard.vue'
import {
  strmCards,
  strmHelp,
  strmOnce,
  strmJob,
  onceReady,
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

defineProps({ active: { type: Boolean, default: false } })

const generating = ref(false)

const jobInfo = computed(() => {
  const job = strmJob.job
  return job ? strmStateInfo(job) : { label: '任务', cls: 'neutral' }
})
const jobDanger = computed(() => {
  const job = strmJob.job
  return !!(job && (job.state === 'error' || job.state === 'cancelled'))
})

async function onGenerate() {
  if (generating.value) return
  generating.value = true
  try {
    await runStrmSync()
  } finally {
    generating.value = false
  }
}
</script>
