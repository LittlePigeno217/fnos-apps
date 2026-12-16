<script setup>
/**
 * 功能热更 — 检查 / 下载 / 自动重启，独立卡片。
 *
 * 2026-12-17：原嵌在「关于」面板深处，移到「我的」页最底部，
 * 入口更显眼。逻辑原样搬迁，未改接口与交互。
 */
import { ref } from 'vue'
import { api } from '../api'
import { store } from '../store'
import { confirmDialog } from '../components/confirm'

/** 检查结果：{ current_version, remote_version, changed, up_to_date, pending_restart } */
const upd = ref(null)
const updBusy = ref('') // '' | 'check' | 'apply' | 'restart'
const updErr = ref('')
const updMsg = ref('')
const pending = ref(null)

async function checkUpdate() {
  updBusy.value = 'check'
  updErr.value = ''
  updMsg.value = ''
  try {
    upd.value = await api.updateCheck()
    pending.value = upd.value?.pending_restart || null
    if (upd.value?.up_to_date) {
      updMsg.value = '已是最新功能版本'
    } else {
      const n = (upd.value?.changed || []).length
      updMsg.value = `发现新版本 v${upd.value?.remote_version || '?'}，${n} 个文件待更新`
    }
  } catch (e) {
    updErr.value = e.message || '检查失败'
  } finally {
    updBusy.value = ''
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
</script>

<template>
  <section class="update" aria-label="功能热更">
    <p class="group-title">功能热更</p>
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
          @click="checkUpdate"
        >
          {{ updBusy === 'check' ? '检查中…' : '检查更新' }}
        </button>
        <button
          class="upd-btn upd-btn-primary"
          :disabled="!!updBusy || !upd || upd.up_to_date"
          @click="applyUpdate"
        >
          {{ updBusy === 'apply' ? '更新中…' : '立即热更' }}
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
  padding: 0 2px 8px;
  font-size: var(--fs-caption1);
  color: var(--tx-4);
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
  min-height: 46px;
  padding: 11px 14px;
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
  font-size: var(--fs-footnote);
  color: var(--tx-3);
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
  min-height: 38px;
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
