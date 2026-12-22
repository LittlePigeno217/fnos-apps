<script setup>
/**
 * 下载设置 — 从「下载规则」里拆出来的三类内容。
 *
 * 为什么拆：
 *   「下载规则」应该是「怎么挑片」（字幕、画质、触发频率）。
 *   投递目标 / 站点范围 / BT 兜底 是「下到哪、去哪儿搜、搜不到怎么办」，
 *   属于连接和投递配置，不是筛选规则。混在一起让人找不到东西。
 *
 * 字段和保存接口与 RulePanel 共用 /api/rule（同一份配置），
 * 拆的是界面分组，不是数据。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { store, toast } from '../store'
import { BT_MODE_OPTIONS } from './meta'
import { useDirty } from './useDirty'
import { pickDirectory } from './useDirPicker'

const loading = ref(true)
const saving = ref(false)
const form = ref({})
const dlList = ref([])
const { dirty, markSaved } = useDirty(() => form.value)

onMounted(load)

async function load() {
  loading.value = true
  try {
    const [rule, dl] = await Promise.all([api.rule(), api.downloadersManage()])
    form.value = { ...rule }
    dlList.value = (dl.downloaders || []).map((d) => d.name).filter(Boolean)
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

async function save() {
  saving.value = true
  try {
    const d = await api.saveRule(form.value)
    store.rule = { ...d }
    markSaved()
    toast('已保存', 'ok')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

async function browseSavePath() {
  const r = await pickDirectory('选择下载保存目录')
  if (r.ok) form.value.savePath = r.path
  else if (r.msg) toast(r.msg, 'err')
}

/** 站点多选：空 = 全部站点 */
const siteNames = computed(() => (store.sites || []).map((s) => s.name))

function toggleInList(list, name) {
  if (!Array.isArray(list)) return
  const i = list.indexOf(name)
  if (i >= 0) list.splice(i, 1)
  else list.push(name)
}

/** form 里可能没有这些数组字段，兜底成空数组 */
function listOf(key) {
  if (!Array.isArray(form.value[key])) form.value[key] = []
  return form.value[key]
}
</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <!-- 投递目标 -->
      <div class="sec">
        <div class="sec-title">下载到哪</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              用哪个下载器
              <span class="row-hint">不选就用默认下载器</span>
            </span>
            <div class="seg">
              <button
                class="seg-btn"
                :class="{ on: !form.downloader }"
                @click="form.downloader = ''"
              >
                默认
              </button>
              <button
                v-for="n in dlList"
                :key="n"
                class="seg-btn"
                :class="{ on: form.downloader === n }"
                @click="form.downloader = n"
              >
                {{ n }}
              </button>
            </div>
          </div>
          <div class="row row-col">
            <span class="row-label">保存位置</span>
            <div class="dir-pick-row">
              <input v-model="form.savePath" class="input" style="flex:1 1 auto;min-width:0" placeholder="留空就用下载器自己的目录" />
              <button type="button" class="dir-browse" @click="browseSavePath">浏览</button>
            </div>
          </div>
          <div class="row row-col">
            <span class="row-label">下载器分类</span>
            <input v-model="form.category" class="input" placeholder="留空就不设分类" />
          </div>
          <div class="row row-col">
            <span class="row-label">
              下载标签
              <span class="row-hint">写成 qB 标签，逗号分隔，留空不加</span>
            </span>
            <input v-model="form.downloadTags" class="input" placeholder="例如：教材管理,已下载（留空则不设）" />
          </div>
        </div>
      </div>

      <!-- 搜索范围 -->
      <div class="sec">
        <div class="sec-title">去哪找片</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              限定站点
              <span class="row-hint">不选就搜全部站点</span>
            </span>
            <div class="chips">
              <button
                v-for="n in siteNames"
                :key="n"
                class="chip"
                :class="{ active: listOf('sites').includes(n) }"
                @click="toggleInList(listOf('sites'), n)"
              >
                {{ n }}
              </button>
            </div>
            <div v-if="!siteNames.length" class="row-hint">还没有配置站点，先去「PT 站点」添加</div>
          </div>
          <div class="row row-col">
            <span class="row-label">
              优先站点
              <span class="row-hint">先搜这些站，找到就不再搜其它</span>
            </span>
            <div class="chips">
              <button
                v-for="n in siteNames"
                :key="n"
                class="chip"
                :class="{ active: listOf('prefSites').includes(n) }"
                @click="toggleInList(listOf('prefSites'), n)"
              >
                {{ n }}
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- BT 兜底 -->
      <div class="sec">
        <div class="sec-title">BT 补充搜索</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              PT 没找到时
              <span class="row-hint">什么时候也去 BT 站找</span>
            </span>
            <div class="seg">
              <button
                v-for="o in BT_MODE_OPTIONS"
                :key="o.v"
                class="seg-btn"
                :class="{ on: form.btMode === o.v }"
                @click="form.btMode = o.v"
              >
                {{ o.label }}
              </button>
            </div>
          </div>
          <label v-if="form.btMode !== 'off'" class="row">
            <span class="row-label">
              优先用 PT 种子
              <span class="row-hint">开着时 PT 排在 BT 前面</span>
            </span>
            <input v-model="form.preferPtOverBt" type="checkbox" class="sw" />
          </label>
        </div>
      </div>

      <div class="actions" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel {
  --dp-gap: 10px;
  --dp-pad: 12px 14px;
  padding: 2px 0 16px;
}

.sec {
  margin-bottom: 16px;
}

/* 分区标题行：与设置总览 / 全站筛选栏同一套档案索引语言（3×13 金条 + 13px 600 + 发丝线） */
.card {
  background: var(--bg-2);
  border: 1px solid var(--bd);
  border-radius: var(--r-l);
  overflow: hidden;
}

/* 横排紧凑行：左「标签+说明」/ 右控件，一行放下 */
.row {
  display: grid;
  grid-template-columns: minmax(88px, 1fr) auto;
  align-items: center;
  gap: 12px;
  padding: var(--dp-pad);
  border-bottom: 1px solid var(--bd);
  min-height: var(--row-h);
  box-sizing: border-box;
}
.row:last-child {
  border-bottom: none;
}
.row-col {
  /* 原本竖排的改为横排 grid：标签在左、控件在右 */
  display: grid;
  grid-template-columns: minmax(88px, 1fr) auto;
  align-items: center;
  gap: 12px;
}

.row-label {
  font-size: var(--fs-subhead);
  font-weight: 500;
  color: var(--tx-1);
  display: flex;
  flex-direction: column;
  gap: 2px;
  min-width: 0;
}
/* 控件（chips/seg/输入）落到网格第二列 */
.row-label ~ .chips,
.row-label ~ .seg,
.row-label ~ .dir-pick-row,
.row-label ~ .input:not([style]),
.row > .sw {
  grid-column: 2;
  justify-self: end;
}
.chips, .seg {
  justify-content: flex-end;
}

.row-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
  white-space: normal;
  word-break: normal;
  overflow-wrap: anywhere;
}

/* 开关统一用全局 .sw（48×28），这里不再缩小覆盖 */

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
}

/* 与全站 .chip 同一筛选语言：32px、小圆角、激活金边金字 */
.chip {
  position: relative;
  min-height: 32px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-footnote);
  font-weight: 500;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.chip.active {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}

.seg {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.seg-btn {
  position: relative;
  min-height: 32px;
  padding: 0 12px;
  border-radius: var(--r-s);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-footnote);
  font-weight: 500;
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
  transition: background var(--t-fast) var(--ease), color var(--t-fast) var(--ease),
    border-color var(--t-fast) var(--ease), transform var(--t-fast) var(--ease);
}
.seg-btn.on {
  background: var(--ac-dim);
  border-color: var(--ac-line);
  color: var(--verd);
  font-weight: 600;
}
@media (prefers-reduced-motion: no-preference) {
  .chip:active,
  .seg-btn:active {
    transform: scale(0.96);
  }
}

/* 输入框对齐全局 .input：44px、bg-2、聚焦金边 */
.input {
  width: 100%;
  min-height: var(--touch-min);
  padding: 0 13px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-2);
  color: var(--tx-1);
  font-size: var(--fs-subhead);
  box-sizing: border-box;
  transition: border-color var(--t-fast) var(--ease), background var(--t-fast) var(--ease);
}
.input:focus {
  outline: none;
  border-color: var(--verd);
  background: var(--bg-3);
}

.actions {
  margin-top: 16px;
}





/* 窄屏：多按钮行（BT方式/站点选择）改回竖排，控件占满一行，避免中文说明竖排 */
@media (max-width: 560px) {
  .row:has(.seg), .row:has(.chips) {
    grid-template-columns: 1fr;
    gap: 8px;
    align-items: stretch;
  }
  .row:has(.seg) .seg,
  .row:has(.chips) .chips {
    grid-column: 1;
    justify-self: stretch;
    justify-content: flex-start;
  }
  .row:has(.seg) .seg-btn {
    flex: 1 1 auto;
    text-align: center;
  }
}

/* 触屏下视觉保持紧凑，命中区用 ::after 扩到 44px。 */
@media (pointer: coarse) {
  .chip::after,
  .seg-btn::after {
    content: '';
    position: absolute;
    left: 0;
    right: 0;
    top: 50%;
    height: var(--touch-min);
    transform: translateY(-50%);
  }
}
</style>