<template>
  <div
    id="strmPendingDialog"
    class="dialog-backdrop"
    :hidden="!strmDelete.pendingVisible"
    @click.self="closeStrmPending"
    @keydown="onKeydown"
  >
    <div class="dialog dialog-lg" role="dialog" aria-modal="true" aria-labelledby="strmPendingTitle">
      <div class="dialog-head">
        <span id="strmPendingTitle">待处理</span>
        <span class="grow"></span>
        <button class="btn btn-sm" @click="closeStrmPending">关闭</button>
      </div>
      <div id="strmPendingBody" class="dialog-body">
        <p v-if="strmPendingCounts.total === 0" class="muted">暂无待处理。</p>
        <template v-if="pendingRows.confirm.length">
          <div class="strm-pending-head">
            <span>等你决定（{{ pendingRows.confirm.length }}）</span>
            <span class="grow"></span>
            <button class="btn btn-sm btn-danger" :disabled="strmDelete.pendingBusy" @click="strmPendingBatch('confirm', 'confirm', '批量删掉网盘', true)">批量删掉网盘</button>
            <button class="btn btn-sm" :disabled="strmDelete.pendingBusy" @click="strmPendingBatch('confirm', 'dismiss', '批量保留并重新生成', false)">批量保留并重新生成</button>
          </div>
          <div v-for="row in pendingRows.confirm" :key="'c-' + row.path" class="strm-pending-row">
            <div class="strm-pending-info">
              <div class="strm-pending-name" :title="row.path">{{ row.name }}</div>
              <div class="muted strm-pending-meta">{{ row.meta }}</div>
            </div>
            <div class="strm-pending-actions">
              <button class="btn btn-sm btn-danger" @click="strmPendingAct('confirm', row.path, '删掉网盘', true)">删掉网盘</button>
              <button class="btn btn-sm" @click="strmPendingAct('dismiss', row.path, '保留并重新生成', false)">保留并重新生成</button>
            </div>
          </div>
        </template>
        <template v-if="pendingRows.rebuild.length">
          <div class="strm-pending-head">
            <span>等着重新生成（{{ pendingRows.rebuild.length }}）</span>
            <span class="grow"></span>
            <button class="btn btn-sm" :disabled="strmDelete.pendingBusy" @click="strmPendingBatch('rebuild', 'dismiss', '批量立即重新生成', false)">批量立即重新生成</button>
          </div>
          <div v-for="row in pendingRows.rebuild" :key="'r-' + row.path" class="strm-pending-row">
            <div class="strm-pending-info">
              <div class="strm-pending-name" :title="row.path">{{ row.name }}</div>
              <div class="muted strm-pending-meta">{{ row.meta }}</div>
            </div>
            <div class="strm-pending-actions">
              <button class="btn btn-sm" @click="strmPendingAct('dismiss', row.path, '立即重新生成', false)">立即重新生成</button>
            </div>
          </div>
        </template>
      </div>
      <div class="dialog-foot">
        <button class="btn btn-sm" :disabled="strmDelete.pendingBusy" @click="strmPendingRetryQueued">重试没删成的</button>
        <span class="grow"></span>
        <button class="btn btn-sm" :disabled="strmDelete.forceBusy" @click="strmPendingForceCleanup">清理多余 STRM</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { onMounted, onUnmounted } from 'vue'
import {
  strmDelete,
  pendingRows,
  strmPendingCounts,
  closeStrmPending,
  strmPendingAct,
  strmPendingBatch,
  strmPendingRetryQueued,
  strmPendingForceCleanup,
} from '../composables/useStrmDelete'

function onKeydown(ev) {
  if (ev.key === 'Escape' && strmDelete.pendingVisible) {
    ev.preventDefault()
    closeStrmPending()
  }
}
function onDocKeydown(ev) {
  onKeydown(ev)
}
onMounted(() => document.addEventListener('keydown', onDocKeydown))
onUnmounted(() => document.removeEventListener('keydown', onDocKeydown))
</script>
