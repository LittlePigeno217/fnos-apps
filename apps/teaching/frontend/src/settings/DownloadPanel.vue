<script setup>
/**
 * 下载设置 — 从「下载规则」里拆出来的三类内容。
 *
 * 为什么拆：
 *   「下载规则」应该是「怎么挑片」（字幕、画质、触发频率）。
 *   站点范围 / BT 兜底 / 投递目标 是「去哪儿搜、搜不到怎么办、下到哪」，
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
    const [rule, boot] = await Promise.all([api.rule(), api.bootstrap()])
    form.value = { ...rule }
    dlList.value = (boot.downloaders || []).map((d) => d.name || d)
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
      <!-- 搜索范围 -->
      <div class="sec">
        <div class="sec-title">搜索范围</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              限定站点
              <span class="row-hint">不选 = 搜索全部已配置站点</span>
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
            <div v-if="!siteNames.length" class="row-hint">还没有配置站点</div>
          </div>
          <div class="row row-col">
            <span class="row-label">
              优先站点
              <span class="row-hint">先搜这些，命中即停（顺序有意义）</span>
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
        <div class="sec-title">BT 兜底</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              BT 兜底方式
              <span class="row-hint">选「关闭」则完全不搜 BT</span>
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
              合格候选 PT 优先
              <span class="row-hint">关掉则纯按分数混排</span>
            </span>
            <input v-model="form.preferPtOverBt" type="checkbox" class="sw" />
          </label>
        </div>
      </div>

      <!-- 投递目标 -->
      <div class="sec">
        <div class="sec-title">投递目标</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">下载器</span>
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
            <span class="row-label">保存目录</span>
            <div class="dir-pick-row">
              <input v-model="form.savePath" class="input" style="flex:1 1 auto;min-width:0" placeholder="留空跟随下载器默认" />
              <button type="button" class="dir-browse" @click="browseSavePath">浏览</button>
            </div>
          </div>
          <div class="row row-col">
            <span class="row-label">下载分类</span>
            <input v-model="form.category" class="input" placeholder="留空不设置分类" />
          </div>
        </div>
      </div>

      <div class="actions" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving" @click="save">
          {{ saving ? '保存中…' : '保存' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel {
  padding: 4px 0 24px;
}

.sec {
  margin-bottom: 18px;
}

.sec-title {
  padding: 0 4px 7px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--bd);
  min-height: 48px;
  box-sizing: border-box;
}
.row:last-child {
  border-bottom: none;
}
.row-col {
  flex-direction: column;
  align-items: stretch;
  gap: 8px;
}

.row-label {
  font-size: var(--fs-body);
  color: var(--tx-1);
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.row-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  line-height: 1.4;
}

.sw {
  width: 20px;
  height: 20px;
  flex: none;
}

.chips {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
}

.chip {
  min-height: 34px;
  padding: 0 12px;
  border-radius: var(--r-full);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-footnote);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.chip.active {
  background: var(--ac-dim);
  border-color: transparent;
  color: var(--ac-2);
  font-weight: 600;
}

.seg {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.seg-btn {
  min-height: 36px;
  padding: 0 12px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: transparent;
  color: var(--tx-3);
  font-size: var(--fs-footnote);
  cursor: pointer;
  -webkit-tap-highlight-color: transparent;
}
.seg-btn.on {
  background: var(--ac-dim);
  border-color: transparent;
  color: var(--ac-2);
  font-weight: 600;
}

.input {
  width: 100%;
  min-height: var(--touch-min, 44px);
  padding: 0 12px;
  border-radius: var(--r-m);
  border: 1px solid var(--bd);
  background: var(--bg-1);
  color: var(--tx-1);
  font-size: var(--fs-body);
  box-sizing: border-box;
}
.input:focus {
  outline: none;
  border-color: var(--ac);
}

.actions {
  margin-top: 20px;
}
.btn-block {
  width: 100%;
  min-height: 46px;
}

/* 触屏下 chip/segment 放大到触控标准；桌面保持紧凑。 */
@media (pointer: coarse) {
  .chip, .seg-btn { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>