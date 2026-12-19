<template>
  <div class="app">
    <a class="skip-link" href="#mainContent">跳到主要内容</a>

    <header class="masthead">
      <div class="masthead-top">
        <nav id="tabs" class="nav" aria-label="主导航">
          <button
            data-tab="drive"
            :class="{ active: activeTab === 'drive' }"
            :aria-current="activeTab === 'drive' ? 'page' : undefined"
            title="网盘"
            @click="switchTab('drive')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></svg>
            <span class="nav-label">网盘</span>
          </button>
          <button
            data-tab="upload"
            :class="{ active: activeTab === 'upload' }"
            :aria-current="activeTab === 'upload' ? 'page' : undefined"
            title="上传"
            @click="switchTab('upload')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 16V4"/><path d="m6 9 6-5 6 5"/><path d="M4 20h16"/></svg>
            <span class="nav-label">上传</span>
          </button>
          <button
            data-tab="link"
            :class="{ active: activeTab === 'link' }"
            :aria-current="activeTab === 'link' ? 'page' : undefined"
            title="STRM"
            @click="switchTab('link')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="8" y="8" width="8" height="8" rx="4"/><path d="M10.8 13.2a5 5 0 0 0 7 0l2-2a5 5 0 0 0-7.1-7.1l-.9.9"/></svg>
            <span class="nav-label">STRM</span>
          </button>
          <button
            data-tab="dup"
            :class="{ active: activeTab === 'dup' }"
            :aria-current="activeTab === 'dup' ? 'page' : undefined"
            title="查重"
            @click="switchTab('dup')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4" y="4" width="10" height="10" rx="1.5"/><rect x="10" y="10" width="10" height="10" rx="1.5"/></svg>
            <span class="nav-label">查重</span>
          </button>
          <button
            data-tab="signin"
            :class="{ active: activeTab === 'signin' }"
            :aria-current="activeTab === 'signin' ? 'page' : undefined"
            title="签到"
            @click="switchTab('signin')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M8 12.4l2.8 2.8L16.3 9.4"/></svg>
            <span class="nav-label">签到</span>
          </button>
          <button
            data-tab="records"
            :class="{ active: activeTab === 'records' }"
            :aria-current="activeTab === 'records' ? 'page' : undefined"
            title="日志"
            @click="switchTab('records')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/><path d="M12 7v5l3 3"/></svg>
            <span class="nav-label">日志</span>
          </button>
          <button
            data-tab="settings"
            :class="{ active: activeTab === 'settings' }"
            :aria-current="activeTab === 'settings' ? 'page' : undefined"
            title="设置"
            @click="switchTab('settings')"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.7 1.7 0 0 0-1.87-.34 1.7 1.7 0 0 0-1 1.55V21a2 2 0 1 1-4 0v-.09a1.7 1.7 0 0 0-1.1-1.55 1.7 1.7 0 0 0-1.87.34l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.7 1.7 0 0 0 .34-1.87 1.7 1.7 0 0 0-1.55-1H3a2 2 0 1 1 0-4h.09a1.7 1.7 0 0 0 1.55-1.1 1.7 1.7 0 0 0-.34-1.87l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.7 1.7 0 0 0 1.87.34h.5a1.7 1.7 0 0 0 1-1.55V3a2 2 0 1 1 4 0v.09a1.7 1.7 0 0 0 1.1 1.55 1.7 1.7 0 0 0 1.87-.34l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.7 1.7 0 0 0-.34 1.87v.5a1.7 1.7 0 0 0 1.55 1H21a2 2 0 1 1 0 4h-.09a1.7 1.7 0 0 0-1.55 1z"/></svg>
            <span class="nav-label">设置</span>
          </button>
        </nav>
        <TopBar />
      </div>
    </header>

    <main id="mainContent" class="main">
      <div class="content">
        <QrLoginDialog />
        <TargetPickerDialog />
        <SrcPickerDialog />

        <DriveView :active="activeTab === 'drive'" />
        <UploadView :active="activeTab === 'upload'" />
        <SigninView :active="activeTab === 'signin'" />
        <StrmView :active="activeTab === 'link'" />
        <SettingsView :active="activeTab === 'settings'" />
        <RecordsView :active="activeTab === 'records'" />
        <DupView :active="activeTab === 'dup'" />

        <StrmPendingDialog />
        <ConfirmDialog />
        <NameDialog />
      </div>
    </main>
  </div>
  <GlobalSaveBar />
  <ToastHost />
</template>

<script setup>
import { onMounted, onUnmounted, watch } from 'vue'
import TopBar from './components/TopBar.vue'
import ToastHost from './components/ToastHost.vue'
import GlobalSaveBar from './components/GlobalSaveBar.vue'
import ConfirmDialog from './components/ConfirmDialog.vue'
import NameDialog from './components/NameDialog.vue'
import QrLoginDialog from './components/QrLoginDialog.vue'
import TargetPickerDialog from './components/TargetPickerDialog.vue'
import SrcPickerDialog from './components/SrcPickerDialog.vue'
import StrmPendingDialog from './components/StrmPendingDialog.vue'
import DriveView from './views/DriveView.vue'
import UploadView from './views/UploadView.vue'
import SigninView from './views/SigninView.vue'
import StrmView from './views/StrmView.vue'
import SettingsView from './views/SettingsView.vue'
import RecordsView from './views/RecordsView.vue'
import DupView from './views/DupView.vue'
import { activeTab } from './composables/useAppState'
import { initTheme } from './composables/useTheme'
import { refreshDrive } from './composables/useDrive'
import { loadStatus, setRefreshDriveHandler } from './composables/useAuth'
import { loadSettings, loadExtensions, saveUploadCfg, saveStrmCfg, saveAppCfg } from './composables/useSettings'
import * as StrmMod from './composables/useStrm'
import { refreshSigninRange, refreshSigninStatus, saveSigninCfg } from './composables/useSignin'
import {
  uploadStatus,
  startWatchPolling,
  refreshUploadFailures,
  retryUploadFailure,
  lastRetryPath,
} from './composables/useUpload'
import { loadMappings, saveMappingCard } from './composables/useMappings'
import { updateStatusCapsule } from './composables/useStatusCapsule'
import { registerRetry } from './api'
import {
  loadDupPage,
  loadDupQueue,
  stopDupQueuePoll,
  stopDupCloudPolls,
  closeDupGroupDialog,
  runDupScan,
  dismissDupOrphans,
} from './composables/useDup'
import {
  startStrmDeletePoll,
  stopStrmDeletePoll,
} from './composables/useStrmDelete'

function switchTab(tab) {
  activeTab.value = tab
}

watch(activeTab, (tab) => {
  if (tab !== 'link') {
    StrmMod.stopStrmJobPoll(true)
    stopStrmDeletePoll()
  }
  if (tab === 'dup') {
    loadDupPage()
    loadDupQueue()
  } else {
    stopDupQueuePoll()
    stopDupCloudPolls()
    closeDupGroupDialog(false)
  }
  if (tab === 'upload') {
    loadMappings()
    loadExtensions()
    startWatchPolling()
    uploadStatus()
  }
  if (tab === 'settings') {
    loadMappings()
    loadExtensions()
    StrmMod.loadStrmMappings()
    startStrmDeletePoll()
    startWatchPolling()
  }
  if (tab === 'link') {
    StrmMod.loadStrmMappings()
    startStrmDeletePoll()
    StrmMod.resumeStrmJob()
    StrmMod.loadRetransfer()
    StrmMod.loadProjectionCompare()
  }
  if (tab === 'signin') {
    refreshSigninRange()
    refreshSigninStatus()
  }
})

function refreshPassiveTabData() {
  if (document.hidden) return
  if (activeTab.value === 'signin') refreshSigninStatus()
  if (activeTab.value === 'link') StrmMod.loadProjectionCompare()
}

function onVisibilityChange() {
  if (document.hidden) return
  refreshPassiveTabData()
  if (activeTab.value === 'link') StrmMod.resumeStrmJob()
}

function onPageHide() {
  stopDupCloudPolls()
}

function onBeforeUnload() {
  StrmMod.stopStrmJobPoll(false)
  stopStrmDeletePoll()
}

let statusTimer = null
let passiveTimer = null

onMounted(async () => {
  setRefreshDriveHandler(refreshDrive)
  registerRetry('upload', () => saveUploadCfg())
  registerRetry('uploadRetry', () => retryUploadFailure(lastRetryPath))
  registerRetry('signin', () => saveSigninCfg())
  registerRetry('strmSave', () => saveStrmCfg())
  registerRetry('settings', () => saveAppCfg())
  registerRetry('strmSync', () => StrmMod.runStrmSync())
  registerRetry('strmOnce', () => StrmMod.runStrmOnce())
  registerRetry('dup', () => runDupScan())
  registerRetry('mappingSave', () => saveMappingCard(null))

  initTheme()
  await refreshDrive()
  await loadStatus()
  await loadSettings()
  updateStatusCapsule()
  statusTimer = setInterval(updateStatusCapsule, 4000)
  startWatchPolling()
  passiveTimer = setInterval(refreshPassiveTabData, 60000)
  document.addEventListener('visibilitychange', onVisibilityChange)
  window.addEventListener('focus', refreshPassiveTabData)
  window.addEventListener('beforeunload', onBeforeUnload)
  window.addEventListener('pagehide', onPageHide)
})

onUnmounted(() => {
  if (statusTimer) clearInterval(statusTimer)
  if (passiveTimer) clearInterval(passiveTimer)
  document.removeEventListener('visibilitychange', onVisibilityChange)
  window.removeEventListener('focus', refreshPassiveTabData)
  window.removeEventListener('beforeunload', onBeforeUnload)
  window.removeEventListener('pagehide', onPageHide)
})
</script>