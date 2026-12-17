<script setup>
/**
 * 订阅规则 — 只管「怎么挑片」。
 *
 * 字幕与版本偏好、画质和做种门槛、找到候选后怎么处理、检查频率。
 * 去哪找、下到哪 属于「下载器」页的下载偏好，这里不重复。
 *
 * HIG：布尔项用 Toggle（开关），枚举用 Segmented，数值用 Stepper。
 */
import { ref, computed, onMounted } from 'vue'
import { api } from '../api'
import { store, toast } from '../store'
import { RES_OPTIONS, TRIGGER_OPTIONS } from './meta'
import { useDirty } from './useDirty'

const emit = defineEmits(['back'])
const loading = ref(true)
const saving = ref(false)
const form = ref({})
const { dirty, markSaved } = useDirty(() => form.value)

onMounted(async () => {
  await load()
})

async function load() {
  loading.value = true
  try {
    const rule = await api.rule()
    form.value = { ...rule }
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
    emit('back')
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    saving.value = false
  }
}

</script>

<template>
  <div class="panel">
    <div v-if="loading" class="loading-row"><span class="spinner"></span></div>

    <template v-else>
      <!-- 字幕与类型偏好 -->
      <div class="sec">
        <div class="sec-title">挑片偏好</div>
        <div class="card">
          <label class="row">
            <span class="row-label">
              只要中文字幕
              <span class="row-hint">没字幕或不是中文的就不选</span>
            </span>
            <input v-model="form.mustCnsub" type="checkbox" class="sw" />
          </label>
          <label class="row">
            <span class="row-label">
              只要免费种子
              <span class="row-hint">订阅检查只认免费种，非免费直接跳过</span>
            </span>
            <input v-model="form.onlyFree" type="checkbox" class="sw" />
          </label>
          <label class="row">
            <span class="row-label">
              原生无码优先
              <span class="row-hint">两个都开时，AI 破解排更前</span>
            </span>
            <input v-model="form.preferUncensored" type="checkbox" class="sw" />
          </label>
          <label class="row">
            <span class="row-label">
              AI 破解优先
              <span class="row-hint">LTX 去马赛克的版本排前面</span>
            </span>
            <input v-model="form.preferAiUncensored" type="checkbox" class="sw" />
          </label>
        </div>
      </div>

      <!-- 质量门槛 -->
      <div class="sec">
        <div class="sec-title">画质和做种</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              分辨率
              <span class="row-hint">优先选哪种清晰度</span>
            </span>
            <div class="seg">
              <button
                v-for="o in RES_OPTIONS"
                :key="o.v"
                class="seg-btn"
                :class="{ on: form.res === o.v }"
                @click="form.res = o.v"
              >
                {{ o.label }}
              </button>
            </div>
          </div>
          <div class="row">
            <span class="row-label">
              最少做种数
              <span class="row-hint">低于这个数的不要</span>
            </span>
            <div class="stepper">
              <button @click="form.minSeeders = Math.max(0, form.minSeeders - 1)">−</button>
              <span class="step-val">{{ form.minSeeders }}</span>
              <button @click="form.minSeeders = form.minSeeders + 1">+</button>
            </div>
          </div>
        </div>
      </div>

      <!-- 触发与频率 -->
      <div class="sec">
        <div class="sec-title">找到之后怎么办</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">
              找到候选后
              <span class="row-hint">等你确认，还是直接下载</span>
            </span>
            <div class="seg">
              <button
                v-for="o in TRIGGER_OPTIONS"
                :key="o.v"
                class="seg-btn"
                :class="{ on: form.trigger === o.v }"
                @click="form.trigger = o.v"
              >
                {{ o.label }}
              </button>
            </div>
          </div>
          <div class="row">
            <span class="row-label">
              每天最多下载
              <span class="row-hint">到这个数就当天不再下单</span>
            </span>
            <div class="stepper">
              <button @click="form.maxPerDay = Math.max(1, form.maxPerDay - 1)">−</button>
              <span class="step-val">{{ form.maxPerDay }}</span>
              <button @click="form.maxPerDay = form.maxPerDay + 1">+</button>
            </div>
          </div>
          <div class="row">
            <span class="row-label">
              两次检查间隔
              <span class="row-hint">至少隔多少分钟，填 0 表示不限制</span>
            </span>
            <div class="stepper">
              <button @click="form.minIntervalMin = Math.max(0, form.minIntervalMin - 30)">−</button>
              <span class="step-val">{{ form.minIntervalMin }}</span>
              <button @click="form.minIntervalMin = form.minIntervalMin + 30">+</button>
            </div>
          </div>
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
  padding: 4px 0 24px;
}

.sec {
  margin-bottom: 12px;
}

.sec-title {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 2px 6px;
  font-size: var(--fs-caption1);
  font-weight: 600;
  color: var(--tx-3);
}
.sec-title::before {
  content: "";
  flex: none;
  width: 3px;
  height: 12px;
  border-radius: 2px;
  background: var(--ac);
}
.sec-title::after {
  content: "";
  flex: 1;
  height: 1px;
  background: var(--bd);
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: grid;
  grid-template-columns: minmax(88px, 1fr) auto;
  align-items: center;
  gap: 12px;
  min-height: 42px;
  padding: 10px 12px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-body);
  box-sizing: border-box;
}
.row:last-child {
  border-bottom: none;
}
.row-col {
  /* 与原竖排不同：标签在左、控件在右，和整页其余行一致 */
  display: grid;
  grid-template-columns: minmax(88px, 1fr) auto;
  align-items: center;
  gap: 12px;
}

.row-label {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.row-hint {
  font-size: var(--fs-caption2);
  color: var(--tx-4);
  font-weight: 400;
}

/* 开关 */
.sw {
  appearance: none;
  width: 48px;
  height: 28px;
  border-radius: 14px;
  background: var(--bg-4);
  position: relative;
  cursor: pointer;
  flex-shrink: 0;
  transition: background var(--t-fast);
}
.sw::after {
  content: '';
  position: absolute;
  top: 3px;
  left: 3px;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: #fff;
  transition: transform var(--t-fast) var(--ease-ios);
}
.sw:checked {
  background: var(--ok);
}
.sw:checked::after {
  transform: translateX(20px);
}

/* 分段控件 */
.seg {
  display: flex;
  gap: 6px;
  background: var(--bg-3);
  padding: 3px;
  border-radius: var(--r-m);
}
.seg-btn {
  flex: 1;
  min-height: 34px;
  border-radius: 7px;
  background: transparent;
  color: var(--tx-2);
  font-size: var(--fs-footnote);
  font-weight: 500;
  padding: 0 6px;
  white-space: nowrap;
}
.seg-btn.on {
  background: var(--bg-1);
  color: var(--tx-1);
  font-weight: 600;
}

/* 步进 */
.stepper {
  display: flex;
  align-items: center;
  gap: 2px;
  background: var(--bg-3);
  border-radius: var(--r-m);
  flex-shrink: 0;
}
.stepper button {
  width: 36px;
  height: 36px;
  background: transparent;
  color: var(--ac);
  font-size: 18px;
  font-weight: 600;
}
.step-val {
  min-width: 42px;
  text-align: center;
  font-size: var(--fs-body);
  font-variant-numeric: tabular-nums;
  font-weight: 600;
}

.input {
  width: 100%;
  min-height: 40px;
  padding: 9px 12px;
  border-radius: var(--r-m);
  background: var(--bg-3);
  color: var(--tx-1);
  font-size: var(--fs-callout);
  border: 1px solid transparent;
}
.input:focus {
  border-color: var(--ac);
  outline: none;
}

.actions {
  padding: 4px 0;
}

/* 触屏下分段按钮放大到触控标准；桌面保持紧凑。scoped 优先级需在此覆盖硬编码值。 */
/* 窄屏：分段控件占满一行，避免中文说明被挤成竖排 */
@media (max-width: 560px) {
  .row:has(.seg) {
    grid-template-columns: 1fr;
    gap: 8px;
  }
  .row:has(.seg) .seg {
    grid-column: 1;
    justify-self: stretch;
  }
}
/* 触屏：分段与步进按钮放大到 44px，桌面保持紧凑 */
@media (pointer: coarse) {
  .seg-btn, .stepper button { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>