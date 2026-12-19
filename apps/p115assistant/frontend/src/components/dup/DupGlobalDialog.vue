<template>
  <div id="dupGlobalDialog" class="qr-overlay" :hidden="!dupGlobal.visible" @keydown="onKeydown">
    <div class="qr-card ui-dialog dup-global-dialog" role="dialog" aria-modal="true" aria-labelledby="dupGlobalTitle">
      <div class="dup-global-top">
        <h3 id="dupGlobalTitle">批量处理（全局）</h3>
        <p id="dupGlobalSummary" class="ui-dialog-desc">{{ dupGlobalSummary }}</p>
        <p id="dupGlobalDanger" class="err" :hidden="!dupGlobalDanger" style="font-size:12px;margin:0">{{ dupGlobalDanger }}</p>
        <div class="dup-global-tools">
          <button class="btn btn-sm" type="button" @click="dupGlobalSelectAll(true)">全选</button>
          <button class="btn btn-sm" type="button" @click="dupGlobalSelectAll(false)">全不选</button>
          <button class="btn btn-sm" type="button" @click="dupGlobalSelectClear">只选建议明确的组</button>
          <span class="muted" style="font-size:12px">筛选</span>
          <button class="btn btn-sm" :class="{ primary: dupGlobal.filter === 'all' }" type="button" @click="dupGlobalSetFilter('all')">全部</button>
          <button class="btn btn-sm" :class="{ primary: dupGlobal.filter === 'manual' }" type="button" @click="dupGlobalSetFilter('manual')">只看需人工判断</button>
          <button class="btn btn-sm" :class="{ primary: dupGlobal.filter === 'clear' }" type="button" @click="dupGlobalSetFilter('clear')">只看建议明确</button>
          <button
            id="dupGlobalTrimBtn"
            class="btn btn-sm"
            type="button"
            :hidden="dupGlobalSelectedItems.length <= dupGlobal.limit"
            @click="dupGlobalTrimToLimit"
          >按顺序取前 50 条</button>
        </div>
      </div>
      <div id="dupGlobalRows" class="dup-dialog-list dup-body">
        <p v-if="dupGlobal.resultLines" class="muted" style="padding:var(--sp-2) 0">{{ dupGlobal.resultLines.join('\n') }}</p>
        <p v-else-if="!dupGlobalRows.length" class="empty-state">没有匹配的组（当前筛选条件）</p>
        <template v-else>
          <div
            v-for="row in dupGlobalRows"
            :key="row.key"
            class="dup-card dup-global-card"
            :class="{ 'is-sel': row.sel, 'is-open': row.open }"
            :data-dup-global-key="row.key"
            @click="dupGlobalExpand(row.key)"
          >
            <div class="dup-global-head" @click.stop>
              <input
                type="checkbox"
                :checked="row.sel"
                aria-label="选择该组"
                @change="onToggle(row.key, $event.target.checked)"
              />
              <span class="dup-card-name" :title="row.name">{{ row.name }}</span>
            </div>
            <span class="dup-card-note">{{ row.plan.group.files.length }} 个文件 · 建议删 {{ row.delCount }}</span>
            <span v-if="row.tagText" class="dup-card-note" :title="row.tagText">{{ row.tagText }}</span>
            <span class="dup-card-note" :title="row.plan.keep">{{ '保留：' + row.keepName + (row.keepTag ? '（' + row.keepTag + '）' : '') }}</span>
            <div class="dup-global-badges">
              <span :style="{ color: row.manual ? 'var(--warn-text)' : 'var(--ok-text)' }">{{ row.manual ? '需人工判断' : '建议明确' }}</span>
              <span v-if="row.cloud" class="muted">网盘 {{ row.cloud }}</span>
              <span v-if="row.over" class="err">超出上限</span>
            </div>
            <div v-if="row.open" class="dup-dialog-list" style="max-height:40vh">
              <div
                v-for="item in row.items"
                :key="item.path"
                class="dup-member dup-file-row"
                style="padding-left:18px;flex-wrap:wrap"
              >
                <span class="dup-path" :title="item.path">{{ (item.isKeep ? '✓ ' : '✕ ') + item.path }}</span>
                <span class="muted dup-file-size">{{ item.size + (item.tag ? ' · ' + item.tag : '') }}</span>
                <span class="muted" style="font-size:12px">{{ item.reason }}</span>
                <button
                  v-if="!item.isKeep"
                  class="btn btn-sm"
                  type="button"
                  :data-keep-path="item.path"
                  @click.stop="dupGlobalSetKeep(item.path)"
                >设为保留</button>
              </div>
            </div>
          </div>
        </template>
      </div>
      <div class="dup-global-foot">
        <div class="dup-batch-scope">
          <label>
            <input
              type="radio"
              name="dupGlobalScope"
              value="local"
              :checked="dupGlobal.scope === 'local'"
              @change="onScopeChange('local')"
            />
            仅删本地（网盘文件保留）
          </label>
          <label id="dupGlobalCloudLabel">
            <input
              type="radio"
              name="dupGlobalScope"
              value="cloud"
              :disabled="!dupGlobal.reverseOn"
              :checked="dupGlobal.scope === 'cloud'"
              @change="onScopeChange('cloud')"
            />
            本地和网盘都删（联动删网盘）
          </label>
          <p id="dupGlobalCloudNote" class="muted" :hidden="dupGlobal.reverseOn" style="font-size:12px">当前未开启联动删网盘，无法连带删除网盘</p>
        </div>
        <label class="muted" for="dupGlobalPhrase" style="font-size:12px">请输入「确认删除」以继续</label>
        <input
          id="dupGlobalPhrase"
          class="input"
          style="width:100%;margin-top:var(--sp-2)"
          autocomplete="off"
          :value="dupGlobal.phrase"
          @input="onPhraseInput"
        />
        <p id="dupGlobalHint" class="err" :hidden="!globalHint">{{ globalHint }}</p>
        <div class="ui-dialog-actions">
          <button id="dupGlobalCancel" class="btn" @click="closeDupGlobalDialog">取消</button>
          <button id="dupGlobalOk" class="btn btn-danger" :disabled="dupGlobal.busy || (!dupGlobal.resultLines && !!dupGlobalValidateMsg)" @click="dupGlobalExecute">删除</button>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, watch, nextTick } from 'vue'
import {
  dupGlobal,
  dupGlobalSummary,
  dupGlobalDanger,
  dupGlobalRows,
  dupGlobalSelectedItems,
  dupGlobalValidateMsg,
  openDupGlobalDialog,
  closeDupGlobalDialog,
  dupGlobalSelectAll,
  dupGlobalSelectClear,
  dupGlobalTrimToLimit,
  dupGlobalSetFilter,
  dupGlobalExpand,
  dupGlobalToggle,
  dupGlobalSetKeep,
  dupGlobalExecute,
} from '../../composables/useDup'

const globalHint = computed(() => dupGlobal.hint || (dupGlobal.resultLines ? '' : dupGlobalValidateMsg.value))

function onToggle(key, checked) {
  dupGlobal.hint = ''
  dupGlobalToggle(key, checked)
}
function onScopeChange(value) {
  dupGlobal.scope = value
  dupGlobal.hint = ''
}
function onPhraseInput(ev) {
  dupGlobal.phrase = ev.target.value
  dupGlobal.hint = ''
}
function onKeydown(ev) {
  if (!dupGlobal.visible) return
  if (ev.key === 'Escape') {
    ev.preventDefault()
    closeDupGlobalDialog()
    return
  }
  if (ev.key !== 'Tab') return
  const dlg = document.getElementById('dupGlobalDialog')
  if (!dlg) return
  const items = dlg.querySelectorAll("button:not([disabled]):not([hidden]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])")
  if (!items.length) return
  const first = items[0]
  const last = items[items.length - 1]
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault()
    last.focus()
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault()
    first.focus()
  }
}

watch(
  () => dupGlobal.visible,
  (v) => {
    if (!v) return
    nextTick(() => {
      const btn = document.getElementById('dupGlobalCancel')
      if (btn) btn.focus()
    })
  }
)
</script>
