<script setup>
/**
 * 下载规则 — 17 个字段，逐项对齐原插件 RulePanel。
 *
 * 只管「怎么挑片」：字幕偏好、画质门槛、触发方式、检查频率。
 * 站点范围 / BT 兜底 / 投递目标 属于「下载设置」，已拆到 DownloadPanel。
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
        <div class="sec-title">字幕与版本偏好</div>
        <div class="card">
          <label class="row">
            <span class="row-label">必须中文字幕</span>
            <input v-model="form.mustCnsub" type="checkbox" class="sw" />
          </label>
          <label class="row">
            <span class="row-label">
              破解 / 无码版优先
              <span class="row-hint">与「AI 破解（LTX）优先」同时开启时，AI 破解得分更高（计分互斥取一）</span>
            </span>
            <input v-model="form.preferUncensored" type="checkbox" class="sw" />
          </label>
          <label class="row">
            <span class="row-label">AI 破解（LTX）优先</span>
            <input v-model="form.preferAiUncensored" type="checkbox" class="sw" />
          </label>
        </div>
      </div>

      <!-- 质量门槛 -->
      <div class="sec">
        <div class="sec-title">画质与门槛</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">分辨率策略</span>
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
            <span class="row-label">做种数下限</span>
            <div class="stepper">
              <button @click="form.minSeeders = Math.max(0, form.minSeeders - 1)">−</button>
              <span class="step-val">{{ form.minSeeders }}</span>
              <button @click="form.minSeeders = form.minSeeders + 1">+</button>
            </div>
          </div>
        </div>
      </div>

      <!-- 站点范围 -->
      <!-- 触发与限流 -->
      <div class="sec">
        <div class="sec-title">触发与限流</div>
        <div class="card">
          <div class="row row-col">
            <span class="row-label">触发方式</span>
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
            <span class="row-label">每日检查上限</span>
            <div class="stepper">
              <button @click="form.maxPerDay = Math.max(1, form.maxPerDay - 1)">−</button>
              <span class="step-val">{{ form.maxPerDay }}</span>
              <button @click="form.maxPerDay = form.maxPerDay + 1">+</button>
            </div>
          </div>
          <div class="row">
            <span class="row-label">
              检查间隔下限
              <span class="row-hint">分钟</span>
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
  padding: 0 2px 5px;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-3);
  text-transform: uppercase;
  letter-spacing: 0.04em;
}

.card {
  background: var(--bg-2);
  border-radius: var(--r-l);
  overflow: hidden;
}

.row {
  display: flex;
  align-items: center;
  gap: 10px;
  min-height: 42px;
  padding: 9px 14px;
  border-bottom: 1px solid var(--bd);
  font-size: var(--fs-body);
}
.row:last-child {
  border-bottom: none;
}
.row-col {
  flex-direction: column;
  align-items: stretch;
  gap: 9px;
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
  padding: 0 8px;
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
@media (pointer: coarse) {
  .seg-btn { min-height: var(--touch-min); box-sizing: border-box; }
}
</style>