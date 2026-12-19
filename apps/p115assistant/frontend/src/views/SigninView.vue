<template>
  <section id="tab-signin" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head page-head-signin">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">每日签到</span>
            <p class="page-desc">自动签到，也可手动补签</p>
          </div>
        </div>
      </div>
      <div class="seg ui-card signin-status" :class="signin.todayCls === 'ok' ? 'is-done' : 'is-todo'">
        <div class="signin-status-head">
          <div class="signin-today">
            <div class="signin-status-title">今日签到</div>
            <div class="signin-today-main">
              <span class="signin-state-mark" aria-hidden="true">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m5 13 4 4L19 7"/></svg>
              </span>
              <span id="signinTodayState" class="signin-state-text" :class="'st-' + signin.todayCls">{{ signin.todayText }}</span>
            </div>
            <div class="signin-date-line">
              <span class="signin-date">{{ todayDate }}</span>
              <span id="signinRange" class="pill info">{{ signin.range }}</span>
            </div>
          </div>
          <span class="grow"></span>
          <div class="signin-actions">
            <button
              id="signinCfgToggle"
              class="btn signin-cfg-toggle"
              type="button"
              :aria-expanded="String(signin.cfgOpen)"
              @click="toggleSigninCfg"
            >
              <span class="signin-cfg-label-full">签到设置</span><span class="signin-cfg-label-short">设置</span>
            </button>
            <button id="signinNowBtn" class="btn primary" :disabled="signin.checking" :aria-busy="signin.checking ? 'true' : undefined" @click="checkinNow">
              <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m5 13 4 4L19 7"/></svg>
              立即签到
            </button>
          </div>
        </div>
        <div id="signinStats" class="toolbar signin-meta">
          <span>最近签到 <b id="signinLastAt">{{ signin.lastAt }}</b></span>
          <span>最近结果 <span id="signinLastResult" class="pill" :class="signin.lastResultCls">{{ signin.lastResultText }}</span></span>
          <span id="signinAutoHint" class="signin-hint">{{ signin.autoHint }}</span>
        </div>
        <div id="signinCfg" class="signin-cfg" :hidden="!signin.cfgOpen">
          <label class="signin-enable">
            <span class="switch">
              <input id="checkinEnabled" type="checkbox" :checked="signinEnabled" @change="onCfgChange" />
              <span class="track"></span>
            </span>
            <span class="muted">每日自动签到</span>
          </label>
          <input
            id="checkinTimeRange"
            class="input mono signin-cfg-time"
            type="text"
            placeholder="06:00-09:00"
            title="24 小时制，格式 HH:MM-HH:MM，如 06:00-09:00；通知见「设置 → 通知」"
            :value="signinTimeRange"
            :aria-invalid="fieldHints.checkinTimeRange ? 'true' : 'false'"
            @input="onRangeInput"
            @change="markDirty('signin')"
            @blur="validateField('checkinTimeRange', signinTimeRange)"
            @keydown.enter.prevent="saveSigninCfg()"
          />
          <p class="field-hint" :hidden="!fieldHints.checkinTimeRange">{{ fieldHints.checkinTimeRange }}</p>
          <span id="signinSavedAt" class="muted" :hidden="!signin.savedAt">{{ signin.savedAt }}</span>
          <button id="signinSaveBtn" class="btn" :class="{ primary: isDirty('signin') }" :disabled="saving" :aria-busy="saving ? 'true' : undefined" @click="onSave">保存</button>
          <span id="signinCfgStatus" class="muted signin-cfg-status" :style="{ color: fieldStatusColor.signin }">{{ areaStatusText('signin') }}</span>
        </div>
        <ErrorBar host="signin" />
      </div>
      <div id="signinHistCard" class="seg ui-card card-flush signin-hist">
        <div class="card-header">
          <span>最近签到记录</span>
          <span class="grow"></span>
          <span class="muted">最近 5 条</span>
        </div>
        <div class="table-wrap">
          <table id="signinHistTable" class="table table-common" :hidden="!signin.historyVisible">
            <thead><tr><th class="col-when">时间</th><th>详情</th><th class="col-result">结果</th></tr></thead>
            <tbody id="signinHistBody">
              <tr v-for="(it, idx) in signin.history" :key="idx">
                <td class="col-when">{{ it.ts }}</td>
                <td class="col-detail" :title="it.detail">{{ it.detail }}</td>
                <td class="col-result"><span class="pill" :class="it.cls">{{ it.label }}</span></td>
              </tr>
            </tbody>
          </table>
        </div>
        <div id="signinHistEmpty" class="empty-state empty-no-data" :hidden="signin.historyVisible">
          <div class="empty-title">还没有签到记录</div>
          <div class="empty-desc">签到后显示最近记录</div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref } from 'vue'
import ErrorBar from '../components/ErrorBar.vue'
import {
  signin,
  signinEnabled,
  signinTimeRange,
  checkinNow,
  saveSigninCfg,
  toggleSigninCfg,
} from '../composables/useSignin'
import { fieldHints, validateField } from '../composables/useValidation'
import { markDirty, isDirty, fieldStatusColor, areaStatusText } from '../composables/useDirty'

defineProps({ active: { type: Boolean, default: false } })

const now = new Date()
const WEEK = ['日', '一', '二', '三', '四', '五', '六']
const todayDate = `${now.getFullYear()} 年 ${now.getMonth() + 1} 月 ${now.getDate()} 日 · 周${WEEK[now.getDay()]}`

const saving = ref(false)

function onRangeInput(ev) {
  signinTimeRange.value = ev.target.value
}

function onCfgChange(ev) {
  signinEnabled.value = ev.target.checked
  markDirty('signin')
}

async function onSave() {
  if (saving.value) return
  saving.value = true
  try {
    await saveSigninCfg()
  } finally {
    saving.value = false
  }
}
</script>
