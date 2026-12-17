<script setup>
/**
 * 功能热更 — 检查 / 下载 / 自动重启，独立卡片。
 *
 * 「检查更新」与「立即更新」拆成两个独立按钮（2026-12-17）：
 * 检查只管查，更新只管更新；没查到更新时「立即更新」置灰不可点。
 * 进页面仍会静默检查一次，有更新时标题亮「有更新」角标。
 */
import { ref, onMounted } from 'vue'
import { api } from '../api'
import { store } from '../store'
import { confirmDialog } from '../components/confirm'

/** 检查结果：{ current_version, remote_version, changed, up_to_date, pending_restart } */
const upd = ref(null)
const updBusy = ref('') // '' | 'check' | 'apply' | 'restart'
/** 静默检查独立标记：进页自动检查不占用主按钮，按钮始终显示「检查更新/立即更新」。 */
const quietBusy = ref(false)
const updErr = ref('')
const updMsg = ref('')
const pending = ref(null)

/** 是否检测到新版本（驱动红点与按钮文案） */
const hasUpdate = ref(false)

async function checkUpdate({ quiet = false } = {}) {
  if (updBusy.value || quietBusy.value) return
  // 静默检查用独立标记，不动主按钮状态——用户没点按钮，就不该看到「检查中…」卡住。
  if (quiet) quietBusy.value = true
  else {
    updBusy.value = 'check'
    updErr.value = ''
    updMsg.value = ''
  }
  try {
    upd.value = await api.updateCheck()
    pending.value = upd.value?.pending_restart || null
    hasUpdate.value = !upd.value?.up_to_date
    if (quiet) return
    if (upd.value?.up_to_date) {
      updMsg.value = '已是最新功能版本'
    } else {
      const n = (upd.value?.changed || []).length
      updMsg.value = `发现新版本 v${upd.value?.remote_version || '?'}，${n} 个文件待更新`
    }
  } catch (e) {
    if (!quiet) updErr.value = e.message || '检查失败'
  } finally {
    if (quiet) quietBusy.value = false
    else updBusy.value = ''
  }
}

async function applyUpdate() {
  const ok = await confirmDialog({
    title: '立即热更',
    message: '将下载并替换运行时文件，完成后应用会自动重启。确定继续？',
    okText: '更新',
    danger: true,
  })
  if (!ok) return
  updBusy.value = 'apply'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateApply()
    const n = (d?.applied || []).length
    if (d?.restarting === false) {
      // 代码已落盘但自动重启未生效：记录状态，允许重试
      pending.value = { version: d?.version || '', reason: d?.message || '自动重启未生效' }
      updMsg.value = d?.message || `已更新 ${n} 个文件，请手动重启应用`
    } else {
      pending.value = null
      updMsg.value = d?.message || `已更新 ${n} 个文件，应用正在重启…`
    }
    hasUpdate.value = false
    upd.value = null
  } catch (e) {
    updErr.value = e.message || '热更失败'
  } finally {
    updBusy.value = ''
  }
}

async function retryRestart() {
  updBusy.value = 'restart'
  updErr.value = ''
  updMsg.value = ''
  try {
    const d = await api.updateRestart()
    updMsg.value = d?.message || '已重新触发重启'
    if (d?.restarting) pending.value = null
  } catch (e) {
    updErr.value = e.message || '重启失败'
  } finally {
    updBusy.value = ''
  }
}

// 打开「设置」页即静默检查：有更新自动亮红点，无需手动点。
onMounted(() => checkUpdate({ quiet: true }))
</script>

<template>
  <section class="update" aria-label="功能热更">
    <p class="group-title">
      <span class="gt-mark" aria-hidden="true"></span>
      <span class="gt-name">功能热更</span>
      <span v-if="hasUpdate" class="upd-badge" title="发现新版本">有更新</span>
      <span class="gt-line" aria-hidden="true"></span>
    </p>
    <div class="update-card">
      <div class="row">
        <span class="row-label">当前功能版本</span>
        <span class="row-value mono">v{{ store.version || '—' }}</span>
      </div>
      <div class="row">
        <span class="row-label">远程最新版本</span>
        <span class="row-value mono">
          {{ upd?.remote_version ? 'v' + upd.remote_version : '—' }}
        </span>
      </div>
      <div class="row upd-actions">
        <button
          class="upd-btn"
          :disabled="!!updBusy"
          @click="checkUpdate()"
        >
          {{ updBusy === 'check' ? '检查中…' : '检查更新' }}
        </button>
        <button
          class="upd-btn upd-btn-primary"
          :class="{ 'has-update': hasUpdate }"
          :disabled="!!updBusy || !hasUpdate"
          :title="hasUpdate ? '下载并应用新版本' : '先检查有没有新版本'"
          @click="applyUpdate()"
        >
          <span v-if="hasUpdate" class="upd-dot" aria-hidden="true"></span>
          {{ updBusy === 'apply' ? '更新中…' : '立即更新' }}
        </button>
      </div>
      <div v-if="pending" class="row upd-msg upd-msg-warning">
        代码已更新，但自动重启未完成（v{{ pending.version || '?' }}）。
        <button
          class="upd-btn"
          :disabled="!!updBusy"
          @click="retryRestart"
        >
          {{ updBusy === 'restart' ? '重启中…' : '重试重启' }}
        </button>
      </div>
      <div v-if="updMsg" class="row upd-msg">{{ updMsg }}</div>
      <div v-if="updErr" class="row upd-msg upd-msg-err">{{ updErr }}</div>
    </div>
  </section>
</template>

<style scoped>
.update {
  margin-top: 20px;
}
.group-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 0 8px; /* 与设置页分组标题统一（含节奏与字号） */
}
.gt-mark {
  width: 3px;
  height: 13px;
  border-radius: 1px;
  background: var(--verd);
  flex: none;
}
.gt-name {
  font-size: var(--fs-footnote);
  color: var(--tx-3);
  letter-spacing: 0.04em;
  white-space: nowrap;
}
.gt-line {
  flex: 1;
  height: 1px;
  background: var(--bd);
}
.upd-badge {
  padding: 1px 7px;
  border-radius: 999px;
  background: var(--err);
  color: #fff;
  font-size: var(--fs-caption2, 10px);
  font-weight: 600;
}
.update-card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  overflow: hidden;
}
.row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 44px; /* 与设置页 .row 触控标准一致 */
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-subhead);
}
.row:last-child {
  border-bottom: none;
}
.row-label {
  flex: 1;
  min-width: 0;
}
.row-value {
  font-size: var(--fs-caption1); /* 与设置页行值同阶同色 */
  color: var(--tx-4);
}
.mono {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
}

/* 热更按钮区 */
.upd-actions {
  gap: 8px;
}
.upd-btn {
  flex: 1;
  min-height: 44px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-footnote);
  font-weight: 600;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.upd-btn:disabled {
  opacity: 0.45;
}
.upd-btn-primary {
  border-color: transparent;
  background: var(--ac);
  color: #fff;
}
.upd-btn.has-update {
  background: var(--err);
  color: #fff;
}
.upd-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  margin-right: 7px;
  border-radius: 50%;
  background: #fff;
  vertical-align: middle;
}
.upd-msg {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.upd-msg-err {
  color: var(--err);
}
.upd-msg-warning {
  color: var(--lamp);
}
.upd-msg-warning .upd-btn {
  margin-left: 6px;
}
</style>
