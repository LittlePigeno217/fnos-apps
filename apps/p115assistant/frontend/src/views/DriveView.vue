<template>
  <section id="tab-drive" class="pane" :hidden="!active">
    <div class="tab-stack">
      <div class="page-head page-head-drive">
        <div class="page-ident">
          <div class="page-ident-text">
            <span class="page-role">文件浏览</span>
            <p class="page-desc">删除进 115 回收站，可找回</p>
          </div>
        </div>
        <span class="grow"></span>
        <span v-if="drive.tableVisible" class="page-meta">共 <b>{{ drive.items.length }}</b> 项</span>
      </div>
      <div class="seg seg-nav">
        <span class="path-ico" aria-hidden="true">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h9M4 12h6M4 17h9"/><path d="m17 9 3 3-3 3"/></svg>
        </span>
        <button id="upBtn" class="btn" aria-label="返回上级" title="返回上级" :disabled="!drive.stack.length" @click="goUp">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 9 12 4l8 5"/><path d="M6 8v9a2 2 0 0 0 2 2h8a2 2 0 0 0 2-2V8"/></svg>
          上级
        </button>
        <div id="crumb" class="drive-path" :class="{ 'is-expanded': drive.crumbExpanded }" :title="crumbTitle" aria-label="当前目录" @click="onCrumbClick">
          <template v-for="(idx, pos) in crumbOrder" :key="pos + '-' + idx">
            <span v-if="pos > 0" class="crumb-sep" aria-hidden="true">/</span>
            <button
              v-if="idx === -1"
              type="button"
              class="crumb-seg crumb-more"
              aria-label="展开全部层级"
              title="展开全部层级"
              @click.stop="expandCrumb"
            >…</button>
            <span
              v-else-if="idx === crumbSegs.length - 1"
              class="crumb-seg crumb-now"
              aria-current="page"
              :title="crumbSegs[idx].name"
            >{{ crumbSegs[idx].name }}</span>
            <button
              v-else
              type="button"
              class="crumb-seg"
              :title="crumbSegs[idx].name"
              @click="gotoCrumb(idx)"
            >{{ crumbSegs[idx].name }}</button>
          </template>
        </div>
        <div class="toolbar">
          <button id="qrBtn" class="btn" :hidden="!showQrBtn" @click="openQr">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><path d="M14 14h3v3h-3zM20 14v.01M20 20h.01M14 20v.01M17 17h3"/></svg>
            扫码登录
          </button>
          <button class="btn" aria-label="刷新目录" title="刷新目录" @click="refreshDrive">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12a9 9 0 1 1-2.6-6.3"/><path d="M21 3v6h-6"/></svg>
            刷新
          </button>
          <button id="mkdirBtn" class="btn" aria-label="在当前目录新建文件夹" @click="onMkdir">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/><path d="M12 11v6M9 14h6"/></svg>
            新建文件夹
          </button>
        </div>
      </div>
      <div class="seg ui-card drive-list">
        <div id="driveSkeleton" class="skeleton skeleton-block" :hidden="!drive.loading"></div>
        <div class="table-wrap">
          <table id="driveTable" class="table table-common" :hidden="!drive.tableVisible">
            <thead><tr><th class="name-col">名称</th><th class="col-size num">大小</th><th class="col-mtime">修改时间</th><th class="ops"></th></tr></thead>
            <tbody>
              <tr
                v-for="it in drive.items"
                :key="String(it.id)"
                :class="{ 'row-is-dir': it.is_dir }"
                :tabindex="it.is_dir ? 0 : undefined"
                :role="it.is_dir ? 'button' : undefined"
                @click="onRowClick(it)"
                @keydown.enter.self.prevent="onRowKey(it, $event)"
                @keydown.space.self.prevent="onRowKey(it, $event)"
              >
                <td class="name">
                  <span class="glyph">
                    <svg v-if="it.is_dir" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
                    <svg v-else viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6"/></svg>
                  </span>
                  <span class="name" :title="it.name">{{ it.name }}</span>
                </td>
                <td class="col-size size num"><span class="size">{{ it.is_dir ? '' : fmtSize(it.size) }}</span></td>
                <td class="col-mtime">{{ fmtMtime(it.mtime) }}</td>
                <td class="ops">
                  <button
                    v-if="!it.is_dir && it.pickcode"
                    class="btn btn-sm"
                    aria-label="获取下载链接"
                    :aria-expanded="String(linkResult.visible && linkResult.pickcode === it.pickcode)"
                    @click.stop="fetchLink(it.pickcode, it.name)"
                  ><span class="lbl-full">取链</span><span class="lbl-short">取链</span></button>
                  <button class="btn btn-sm" aria-label="重命名" @click.stop="onRename(it)"><span class="lbl-full">重命名</span><span class="lbl-short">改名</span></button>
                  <button class="btn btn-sm btn-danger" aria-label="删除" @click.stop="onDelete(it)"><span class="lbl-full">删除</span><span class="lbl-short">删除</span></button>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div id="driveEmpty" class="empty-state empty-no-data" :hidden="!drive.emptyVisible">
          <div id="driveEmptyTitle" class="empty-title">{{ drive.emptyTitle }}</div>
          <div id="driveEmptyDesc" class="empty-desc">
            <template v-if="drive.emptyError">{{ drive.emptyDesc }} · <a href="#" @click.prevent="refreshDrive">重试</a></template>
            <template v-else>{{ drive.emptyDesc }}</template>
          </div>
        </div>
      </div>
      <div id="driveLinkSlot" class="drive-result-slot" :hidden="!linkResult.visible">
        <div id="linkResultCard" class="card card-flush ui-card link-result-card">
          <div class="card-header">
            <span id="linkResultName" :title="linkResult.name">{{ linkResult.name }}</span>
            <span class="grow"></span>
            <button class="btn btn-sm" type="button" @click="closeLinkResult">关闭</button>
          </div>
          <div class="card-body">
            <div class="link-result-row">
              <input id="linkResultInput" ref="linkInput" class="input" type="text" readonly :value="linkResult.value" />
              <button class="btn btn-sm btn-primary" type="button" @click="copyLinkResult(linkInput)">复制</button>
            </div>
          </div>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { ref, computed, watch, nextTick } from 'vue'
import {
  drive,
  linkResult,
  crumbSegments,
  gotoCrumb,
  expandCrumb,
  refreshDrive,
  enterDir,
  goUp,
  fetchLink,
  closeLinkResult,
  copyLinkResult,
  renameFileRow,
  mkdirFlow,
  deleteItem,
  fmtSize,
  fmtMtime,
} from '../composables/useDrive'
import { showQrBtn } from '../composables/useAuth'
import { openQr } from '../composables/useQrLogin'
import { openNameDialog, openPhraseDialog } from '../composables/useDialog'

defineProps({ active: { type: Boolean, default: false } })

const linkInput = ref(null)

watch(
  () => linkResult.value,
  (v) => {
    if (linkResult.visible && v && v !== '获取中…' && /^https?:\/\//i.test(v)) {
      nextTick(() => {
        if (linkInput.value) {
          linkInput.value.focus({ preventScroll: true })
          linkInput.value.select()
        }
      })
    }
  }
)

const crumbSegs = computed(() => crumbSegments())
const crumbOrder = computed(() => {
  const segs = crumbSegs.value
  const last = segs.length - 1
  const needEllipsis = segs.length > 4 && !drive.crumbExpanded
  return needEllipsis ? [0, 1, -1, last - 1, last] : segs.map((_, i) => i)
})
const crumbTitle = computed(() => '/' + drive.nameStack.join('/'))

function onCrumbClick(ev) {
  if (ev.target.closest('[data-crumb-expand]')) {
    expandCrumb()
  }
}

function onRowClick(it) {
  if (it.is_dir) enterDir(it.id, it.name)
}

function onRowKey(it, ev) {
  if (it.is_dir) {
    ev.preventDefault()
    enterDir(it.id, it.name)
  }
}

function onMkdir() {
  mkdirFlow(openNameDialog)
}

function onRename(it) {
  renameFileRow(it.id, it.name, openNameDialog)
}

function onDelete(it) {
  deleteItem(it.id, it.name, !!it.is_dir, openPhraseDialog)
}
</script>
