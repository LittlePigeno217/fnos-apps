<script setup>
/**
 * 下载管理 Sheet：下载记录列表 + 批量暂停 / 继续 / 删除 + 清空已删除。
 *
 * 数据只读 props.items，动作直接调下载接口，完成后 emit('changed') 让上层刷新；
 * 本地只保存批量选择与确认弹窗状态。弹层接入系统返回层。
 */
import { ref, computed, watch } from 'vue'
import { api } from '../../api'
import { toast } from '../../store'
import { confirmDialog } from '../confirm'
import { useBackLayer } from '../../composables/mobileBack'
import Sheet from '../Sheet.vue'
import ConfirmDialog from '../ConfirmDialog.vue'
import {
  normalizeState,
  ACTIVE_STATES,
  pct,
  canPauseTask,
  canResumeTask,
} from '../../dlState'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  items: { type: Array, default: () => [] },
})

const emit = defineEmits(['update:modelValue', 'changed'])

const openRef = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})
useBackLayer(openRef)

function onSheetUpdate(v) {
  emit('update:modelValue', v)
}

/* ---------------- 状态文案（与下载页同一口径） ---------------- */

function stateLabel(s) {
  return (
    {
      downloading: '下载中',
      completed: '已完成',
      failed: '失败',
      paused: '已暂停',
      queued: '排队中',
      pushing: '推送中',
      error: '失败',
      deleted: '已删除',
    }[s] || s || '未知'
  )
}

function stateClass(s) {
  if (s === 'completed') return 'st-ok'
  if (s === 'failed' || s === 'error') return 'st-err'
  if (s === 'paused') return 'st-paused'
  if (s === 'downloading' || s === 'queued' || s === 'pushing') return 'st-run'
  if (s === 'deleted') return 'st-gone'
  return 'st-idle'
}

function itemKey(it) {
  return String(it?.key || it?.hash || '')
}

function showProgress(it) {
  return ACTIVE_STATES.includes(normalizeState(it))
}

function canRemove(it) {
  return normalizeState(it) !== 'deleted'
}

/* ---------------- 选择 / 批量 ---------------- */

const selectMode = ref(false)
const selectedKeys = ref(new Set())
const busy = ref(false)

const deletedCount = computed(
  () => props.items.filter((it) => normalizeState(it) === 'deleted').length,
)

function isSelected(it) {
  return selectedKeys.value.has(itemKey(it))
}

function toggleSelected(it) {
  const key = itemKey(it)
  const next = new Set(selectedKeys.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  selectedKeys.value = next
}

function toggleSelectMode() {
  if (selectMode.value) exitSelect()
  else {
    selectMode.value = true
    selectedKeys.value = new Set()
  }
}

function exitSelect() {
  selectMode.value = false
  selectedKeys.value = new Set()
}

const allKeys = computed(() => props.items.map(itemKey))
const allSelected = computed(
  () => allKeys.value.length > 0 && allKeys.value.every((k) => selectedKeys.value.has(k)),
)
const selectedList = computed(() =>
  props.items.filter((it) => selectedKeys.value.has(itemKey(it))),
)
const selectedCount = computed(() => selectedList.value.length)
const pausableCount = computed(() => selectedList.value.filter(canPauseTask).length)
const resumableCount = computed(() => selectedList.value.filter(canResumeTask).length)

function toggleSelectAll() {
  if (allSelected.value) selectedKeys.value = new Set()
  else selectedKeys.value = new Set(allKeys.value)
}

function onRowClick(it) {
  if (selectMode.value) toggleSelected(it)
}

// 列表刷新后把已不存在的选中项清掉
watch(
  () => props.items,
  (list) => {
    if (!selectedKeys.value.size) return
    const valid = new Set((list || []).map(itemKey))
    const next = new Set()
    for (const k of selectedKeys.value) if (valid.has(k)) next.add(k)
    if (next.size !== selectedKeys.value.size) selectedKeys.value = next
  },
)

watch(
  () => props.modelValue,
  (v) => {
    if (!v) {
      exitSelect()
      removeOpen.value = false
      removeTargets.value = []
      removeDeleteFiles.value = false
    }
  },
)

/* ---------------- 单条暂停 / 继续 ---------------- */

async function runSingle(kind, it) {
  if (busy.value || !it) return
  busy.value = true
  try {
    const d =
      kind === 'pause' ? await api.downloadsPause(it.key) : await api.downloadsResume(it.key)
    toast(d?.message || (kind === 'pause' ? '已暂停' : '已开始'), 'ok')
    emit('changed')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = false
  }
}

function doPause(it) {
  return runSingle('pause', it)
}

function doResume(it) {
  return runSingle('resume', it)
}

/* ---------------- 批量暂停 / 继续 / 删除 ---------------- */

async function runBatch(kind) {
  if (busy.value) return
  const targets = selectedList.value.filter(kind === 'pause' ? canPauseTask : canResumeTask)
  if (!targets.length) return
  busy.value = true
  let ok = 0
  let fail = 0
  let firstErr = ''
  try {
    for (const it of targets) {
      try {
        if (kind === 'pause') await api.downloadsPause(it.key)
        else await api.downloadsResume(it.key)
        ok++
      } catch (e) {
        fail++
        if (!firstErr) firstErr = e.message || '操作失败'
      }
    }
  } finally {
    busy.value = false
  }
  if (ok) {
    toast(kind === 'pause' ? `已暂停 ${ok} 个任务` : `已继续 ${ok} 个任务`, 'ok')
    emit('changed')
  }
  if (fail) toast(`${fail} 个任务失败：${firstErr}`, 'err')
  exitSelect()
}

function batchPause() {
  return runBatch('pause')
}

function batchResume() {
  return runBatch('resume')
}

/* ---------------- 删除（单条 / 批量，共用确认框） ---------------- */

const removeOpen = ref(false)
const removeTargets = ref([])
const removeDeleteFiles = ref(false)

const removeHasFiles = computed(() =>
  removeTargets.value.some((it) => normalizeState(it) !== 'deleted'),
)
const removeAllDeleted = computed(
  () =>
    removeTargets.value.length > 0 &&
    removeTargets.value.every((it) => normalizeState(it) === 'deleted'),
)
const removeTitle = computed(() => {
  if (removeTargets.value.length > 1) return `删除 ${removeTargets.value.length} 个任务`
  return removeAllDeleted.value ? '清除记录' : '删除任务'
})
const removeMessage = computed(() => {
  const arr = removeTargets.value
  if (arr.length > 1) {
    return removeAllDeleted.value
      ? `清除选中的 ${arr.length} 条已删除记录？`
      : `确定删除选中的 ${arr.length} 个任务？`
  }
  const it = arr[0]
  const num = it?.number || it?.hash || '这条记录'
  return removeAllDeleted.value
    ? `从下载记录里清除 ${num} 这条？`
    : `确定删除 ${num} 这个任务？`
})
const removeDetail = computed(() => {
  if (!removeHasFiles.value) return '只是把这条已删除的记录从列表里去掉，不动任何文件。'
  return removeDeleteFiles.value
    ? '会删除下载目录的文件 + 归档目录的整个文件夹（含 NFO、封面、演员头像），不可恢复'
    : '只从下载器移除种子，文件保留（下载目录和归档目录都不动）。想彻底删除请勾选下面的选项'
})
const removeOkText = computed(() => (removeAllDeleted.value ? '清除' : '删除'))

function openRemove(targets) {
  const list = (Array.isArray(targets) ? targets : [targets]).filter(Boolean)
  if (!list.length || busy.value) return
  removeTargets.value = list
  removeDeleteFiles.value = false
  removeOpen.value = true
}

async function doRemove() {
  const targets = removeTargets.value.slice()
  if (!targets.length || busy.value) return
  const deleteFiles = removeHasFiles.value ? removeDeleteFiles.value : false
  busy.value = true
  let ok = 0
  let fail = 0
  let firstErr = ''
  let msg = ''
  try {
    for (const it of targets) {
      try {
        const del = normalizeState(it) === 'deleted' ? false : deleteFiles
        const d = await api.downloadsRemove(it.key, del)
        ok++
        if (d?.message) msg = d.message
      } catch (e) {
        fail++
        if (!firstErr) firstErr = e.message || '删除失败'
      }
    }
  } finally {
    busy.value = false
  }
  removeOpen.value = false
  removeTargets.value = []
  removeDeleteFiles.value = false
  if (ok) {
    toast(msg || (targets.length > 1 ? `已删除 ${ok} 个任务` : '已删除'), 'ok')
    emit('changed')
  }
  if (fail) toast(`${fail} 个任务失败：${firstErr}`, 'err')
  exitSelect()
}

/* ---------------- 清空已删除 ---------------- */

async function doClearDeleted() {
  if (busy.value || !deletedCount.value) return
  const n = deletedCount.value
  const ok = await confirmDialog({
    title: '清空已删除',
    message: `清空全部 ${n} 条已删除记录？`,
    detail: '只清下载记录，不动文件和下载器。',
    okText: '清空',
    cancelText: '取消',
    danger: true,
  })
  if (!ok) return
  busy.value = true
  try {
    const d = await api.downloadsClearDeleted()
    toast(d?.message || '已清空', 'ok')
    exitSelect()
    emit('changed')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    busy.value = false
  }
}
</script>

<template>
  <Sheet
    :model-value="modelValue"
    title="下载管理"
    @update:model-value="onSheetUpdate"
  >
    <div class="mng-view">
      <div v-if="!items.length" class="empty empty-compact">
        <p class="empty-title">还没有下载记录</p>
        <p class="empty-desc">在搜索、广场、发现或详情页点「下载」，任务就会出现在这里。</p>
      </div>

      <template v-else>
        <div class="mng-toolbar">
          <span class="mng-count">共 {{ items.length }} 条记录</span>
          <button
            class="btn btn-sm btn-ghost mng-select-btn"
            type="button"
            :aria-pressed="selectMode"
            @click="toggleSelectMode"
          >
            {{ selectMode ? '取消批量' : '批量管理' }}
          </button>
        </div>

        <div v-if="deletedCount" class="mng-tools-row">
          <button
            class="btn btn-sm btn-ghost mng-clear-btn"
            type="button"
            :disabled="busy"
            @click="doClearDeleted"
          >
            清空已删除 {{ deletedCount }}
          </button>
        </div>

        <ul class="mng-list" :class="{ selecting: selectMode }">
          <li
            v-for="it in items"
            :key="itemKey(it)"
            class="mng-row"
            :class="{ selected: selectMode && isSelected(it) }"
          >
            <component
              :is="selectMode ? 'button' : 'div'"
              class="mng-main"
              :type="selectMode ? 'button' : undefined"
              :role="selectMode ? 'checkbox' : null"
              :aria-checked="selectMode ? isSelected(it) : null"
              @click="onRowClick(it)"
            >
              <span v-if="selectMode" class="mng-check" aria-hidden="true">
                {{ isSelected(it) ? '✓' : '' }}
              </span>
              <span class="mng-lines">
                <span class="mng-kw">{{ it.number || it.hash || '未知番号' }}</span>
                <span class="mng-sum">
                  <span class="mng-state" :class="stateClass(normalizeState(it))">
                    {{ stateLabel(normalizeState(it)) }}
                  </span>
                  <span v-if="showProgress(it)" class="mng-pct"> · {{ pct(it) }}%</span>
                </span>
                <span v-if="showProgress(it)" class="mng-prog" aria-hidden="true">
                  <span
                    class="mng-prog-fill"
                    :class="{ 'is-paused': normalizeState(it) === 'paused' }"
                    :style="{ width: pct(it) + '%' }"
                  ></span>
                </span>
              </span>
            </component>

            <div v-if="!selectMode" class="mng-right">
              <button
                v-if="canPauseTask(it)"
                class="btn btn-sm btn-ghost"
                type="button"
                :disabled="busy"
                @click="doPause(it)"
              >
                暂停
              </button>
              <button
                v-if="canResumeTask(it)"
                class="btn btn-sm btn-ghost"
                type="button"
                :disabled="busy"
                @click="doResume(it)"
              >
                继续
              </button>
              <button
                class="btn btn-sm btn-ghost mng-del-btn"
                type="button"
                :disabled="busy"
                @click="openRemove(it)"
              >
                {{ canRemove(it) ? '删除' : '清除' }}
              </button>
            </div>
          </li>
        </ul>

        <div v-if="selectMode" class="mng-batch-bar">
          <div class="mng-batch-top">
            <span class="mng-batch-count">已选 {{ selectedCount }} 个</span>
            <button class="btn btn-sm btn-ghost" type="button" @click="toggleSelectAll">
              {{ allSelected ? '取消全选' : '全选' }}
            </button>
          </div>
          <div class="mng-batch-actions">
            <button
              class="btn btn-sm"
              type="button"
              :disabled="!pausableCount || busy"
              @click="batchPause"
            >
              暂停
            </button>
            <button
              class="btn btn-sm"
              type="button"
              :disabled="!resumableCount || busy"
              @click="batchResume"
            >
              继续
            </button>
            <button
              class="btn btn-sm btn-danger"
              type="button"
              :disabled="!selectedCount || busy"
              @click="openRemove(selectedList)"
            >
              删除
            </button>
          </div>
        </div>
      </template>
    </div>

    <ConfirmDialog
      v-model="removeOpen"
      :title="removeTitle"
      :message="removeMessage"
      :detail="removeDetail"
      :confirm-text="removeOkText"
      danger
      :loading="busy"
      @confirm="doRemove"
    >
      <label v-if="removeHasFiles" class="opt-row">
        <input v-model="removeDeleteFiles" type="checkbox" />
        <span>同时删除文件</span>
      </label>
    </ConfirmDialog>
  </Sheet>
</template>

<style scoped>
/* ---------- 工具栏 ---------- */
.mng-toolbar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mng-count {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
}
.mng-tools-row {
  display: flex;
  justify-content: flex-end;
}
.mng-clear-btn {
  flex: none;
}

/* ---------- 列表补充 ---------- */
div.mng-main {
  cursor: default;
}
.mng-lines {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  flex: 1;
  width: 100%;
}
.mng-sum {
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.4;
}
.mng-state.st-ok {
  color: var(--ok);
}
.mng-state.st-err {
  color: var(--err);
}
.mng-state.st-run,
.mng-state.st-paused {
  color: var(--warn);
}
.mng-state.st-gone,
.mng-state.st-idle {
  color: var(--tx-3);
}
.mng-pct {
  font-family: var(--font-code);
  font-variant-numeric: tabular-nums;
  color: var(--tx-2);
}
.mng-prog {
  display: block;
  height: var(--bar-h);
  margin-top: 3px;
  border-radius: var(--r-full);
  background: var(--bg-3);
  overflow: hidden;
}
.mng-prog-fill {
  display: block;
  height: 100%;
  border-radius: inherit;
  background: var(--ok-line);
  transition: width var(--t-mid) var(--ease-out);
}
.mng-prog-fill.is-paused {
  background: var(--warn-line);
}
.mng-del-btn {
  color: var(--err);
}

/* ---------- 确认框里的勾选框 ---------- */
.opt-row {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-top: 10px;
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  cursor: pointer;
}

@media (prefers-reduced-motion: reduce) {
  .mng-row,
  .mng-check,
  .mng-prog-fill {
    transition: none;
  }
}
</style>
