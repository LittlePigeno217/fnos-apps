<script setup>
/**
 * 定时检查设置 Sheet：总开关、间隔 chips、每轮数量 chips、参与数量说明。
 * 只负责编辑与派发动作，状态仍由 useSubs（父级）持有，保存后自动刷新。
 */
import { computed } from 'vue'
import Sheet from '../Sheet.vue'
import { useBackLayer } from '../../composables/mobileBack'
import { INTERVALS, PER_ROUND } from '../../composables/useSubs'

const props = defineProps({
  modelValue: { type: Boolean, default: false },
  enabled: { type: Boolean, default: false },
  interval: { type: Number, default: 21600 },
  perRound: { type: Number, default: 5 },
  autoCount: { type: Number, default: 0 },
  busy: { type: Boolean, default: false },
  checking: { type: Boolean, default: false },
  hasSubs: { type: Boolean, default: false },
  lastRun: { type: String, default: '' },
  lastResult: { type: Object, default: () => ({}) },
})

const emit = defineEmits(['update:modelValue', 'toggle-enabled', 'save-conf', 'check-all'])

const openRef = computed({
  get: () => props.modelValue,
  set: (v) => emit('update:modelValue', v),
})
useBackLayer(openRef)

/** 上次检查摘要：说真话，有失败用 warn 色 */
const lastCheck = computed(() => {
  const r = props.lastResult || {}
  if (!props.lastRun && !r.at) return { text: '还没有检查记录。', warn: false }
  const checked = Number(r.checked || 0)
  const hit = Number(r.hit || 0)
  const fresh = Number(r.new || 0)
  const errors = Number(r.errors || 0)
  let text = `上次检查：检查 ${checked} 个，${hit} 个有结果`
  if (fresh) text += `，${fresh} 个有新资源`
  if (errors) text += `，${errors} 个失败`
  return { text, warn: errors > 0 }
})

function fmtTime(v) {
  if (!v) return ''
  const d = new Date(String(v).replace(' ', 'T'))
  if (Number.isNaN(d.getTime())) return ''
  const p = (n) => String(n).padStart(2, '0')
  return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`
}

function close() {
  emit('update:modelValue', false)
}

function onToggle() {
  if (props.busy) return
  emit('toggle-enabled')
}

function pickInterval(v) {
  if (props.busy || !props.enabled || props.interval === v) return
  emit('save-conf', { interval: Number(v) })
}

function pickPerRound(v) {
  if (props.busy || !props.enabled || props.perRound === v) return
  emit('save-conf', { max_per_round: Number(v) })
}
</script>

<template>
  <Sheet :model-value="modelValue" title="订阅设置" @update:model-value="emit('update:modelValue', $event)">
    <div class="ss">
      <div class="ss-row">
        <div class="ss-row-text">
          <p class="ss-label">定时检查</p>
          <p class="ss-hint">{{ enabled ? '已开启，按下面的间隔自动检查。' : '已关闭，不会自动检查；新增订阅仍会先查一次，也可随时手动检查。' }}</p>
        </div>
        <label class="ss-sw">
          <input
            type="checkbox"
            class="sw"
            :checked="enabled"
            :disabled="busy"
            aria-label="参与定时检查"
            @change="onToggle"
          />
        </label>
      </div>

      <section class="ss-sec">
        <h3 class="ss-sec-title">隔多久检查一次</h3>
        <div class="ss-chips">
          <button
            v-for="o in INTERVALS"
            :key="o.v"
            class="chip"
            :class="{ active: interval === o.v }"
            type="button"
            :disabled="busy || !enabled"
            @click="pickInterval(o.v)"
          >
            {{ o.label }}
          </button>
        </div>
      </section>

      <section class="ss-sec">
        <h3 class="ss-sec-title">每轮最多检查</h3>
        <div class="ss-chips">
          <button
            v-for="o in PER_ROUND"
            :key="o.v"
            class="chip"
            :class="{ active: perRound === o.v }"
            type="button"
            :disabled="busy || !enabled"
            @click="pickPerRound(o.v)"
          >
            {{ o.label }}
          </button>
        </div>
        <p class="ss-hint">按最久没检查的顺序轮换，没查过的优先。</p>
      </section>

      <p class="ss-participation">
        {{
          !hasSubs
            ? '还没有订阅，先添加一个吧。'
            : autoCount > 0
              ? `有 ${autoCount} 个订阅开了定时`
              : '所有订阅都关了定时，暂时没有可检查的订阅；可在『管理』里单独检查。'
        }}
      </p>

      <div class="ss-last" :class="{ warn: lastCheck.warn }">
        <span v-if="fmtTime(lastRun || lastResult.at)" class="ss-last-time">{{ fmtTime(lastRun || lastResult.at) }}</span>
        <span>{{ lastCheck.text }}</span>
      </div>

      <button
        class="btn btn-block ss-checkall"
        type="button"
        :disabled="checking || busy || !hasSubs || autoCount === 0"
        @click="emit('check-all')"
      >
        <span v-if="checking" class="spinner spinner-sm" />
        {{ checking ? '检查中…' : '现在检查一轮' }}
      </button>
      <p class="ss-hint ss-checkall-hint">只检查开了定时的订阅，每轮最多 {{ perRound }} 个。</p>

      <button class="btn btn-ghost btn-block" type="button" @click="close">关闭</button>
    </div>
  </Sheet>
</template>

<style scoped>
.ss {
  display: flex;
  flex-direction: column;
  gap: 16px;
}

.ss-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 12px;
  border: 1px solid var(--bd);
  border-radius: var(--r-m);
  background: var(--bg-2);
}
.ss-row-text {
  min-width: 0;
}
.ss-label {
  font-size: var(--fs-subhead);
  font-weight: 600;
  color: var(--tx-1);
}
.ss-hint {
  margin-top: 4px;
  font-size: var(--fs-caption1);
  color: var(--tx-3);
  line-height: 1.5;
}
.ss-sw {
  flex: none;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: var(--touch-min);
  min-height: var(--touch-min);
  cursor: pointer;
}
.ss-sw .sw:focus-visible {
  outline: 2px solid var(--verd);
  outline-offset: 2px;
}

.ss-sec {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.ss-sec-title {
  margin: 0;
  font-size: var(--fs-footnote);
  font-weight: 600;
  color: var(--tx-2);
}
.ss-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.ss-chips .chip:disabled {
  opacity: 0.45;
  cursor: default;
}

.ss-participation {
  margin: 0;
  padding: 10px 12px;
  border-radius: var(--r-m);
  background: var(--bg-2);
  border: 1px solid var(--bd);
  font-size: var(--fs-caption1);
  color: var(--tx-2);
  line-height: 1.5;
}
.ss-checkall { background: var(--bg-3); color: var(--tx-1); }
.ss-checkall:disabled { color: var(--tx-4); }
.ss-checkall-hint { margin-top: -8px; }
.ss-last {
  display: flex; flex-wrap: wrap; gap: 6px;
  padding: 10px 12px; border-radius: var(--r-m);
  background: var(--bg-2); border: 1px solid var(--bd);
  font-size: var(--fs-caption1); color: var(--tx-2); line-height: 1.5;
}
.ss-last.warn { border-color: var(--warn-line); background: var(--warn-dim); color: var(--warn); }
.ss-last-time { color: var(--tx-3); font-variant-numeric: tabular-nums; }

@media (prefers-reduced-motion: reduce) {
  .chip {
    transition: none;
  }
}
</style>
