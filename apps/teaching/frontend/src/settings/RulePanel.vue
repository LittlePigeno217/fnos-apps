<script setup>
/**
 * 订阅规则 — 只管「怎么挑片」，全部改成卡片式点选。
 *
 * 每个设置一项卡片：点选芯片 / 分段 / 步进，不用写规则语法。
 * 优先级是可排序的卡片：点芯片在「要求 / 排除 / 取消」之间循环，
 * 卡片可上下移动，最后一张固定是「其余都保留」。
 * 去哪找、下到哪 属于「下载器」页的下载偏好，这里不重复。
 */
import { ref, computed, watch, onMounted } from 'vue'
import { api } from '../api'
import { store, toast } from '../store'
import {
  TRIGGER_OPTIONS,
  RULE_TOKENS,
  RULE_PRESETS,
  TOKEN_LABELS,
  validateRuleLines,
} from './meta'
import { useDirty } from './useDirty'

const emit = defineEmits(['back'])
const loading = ref(true)
const saving = ref(false)
const form = ref({})
const ruleCards = ref([])
const { dirty, markSaved } = useDirty(() => form.value)

const EDIT_TOKENS = RULE_TOKENS.filter((t) => t !== 'ANY')
const EXCLUSIVE_PAIRS = [['1080P', '4K']]

function normToken(raw) {
  const s = String(raw || '').trim().toUpperCase()
  return RULE_TOKENS.includes(s) ? s : ''
}

function parseLine(line) {
  const card = { tokens: [], excludes: [] }
  for (const part of String(line || '').split('&').map((s) => s.trim()).filter(Boolean)) {
    if (part.startsWith('!')) {
      const t = normToken(part.slice(1))
      if (t && t !== 'ANY') card.excludes.push(t)
    } else {
      const t = normToken(part)
      if (t && t !== 'ANY') card.tokens.push(t)
    }
  }
  return card
}

function lineFromCard(card) {
  return [...card.tokens, ...card.excludes.map((t) => `!${t}`)].join(' & ')
}

function cardsToLines() {
  const lines = ruleCards.value.filter((c) => !c.any).map(lineFromCard)
  // 兜底卡片固定翻译成 ANY（后端规则必须显式带兜底，否则未命中会被过滤）
  if (ruleCards.value.some((c) => c.any)) lines.push('ANY')
  return lines
}

function setFromRules(lines) {
  const cards = (Array.isArray(lines) ? lines : [])
    .filter((l) => String(l).trim() !== '')
    // ANY 由最后一张固定兜底卡片表示，不再单独生成一张空卡
    .filter((l) => String(l).trim().toUpperCase() !== 'ANY')
    .map(parseLine)
  ruleCards.value = [...cards, { any: true }]
}

/** 本地同口径校验：卡片空条件 + 后端同款 token 校验 */
const ruleErrors = computed(() => {
  const errs = []
  ruleCards.value.forEach((card, idx) => {
    if (!card.any && !card.tokens.length && !card.excludes.length) {
      errs.push({ message: `第 ${idx + 1} 条还没选任何条件` })
    }
  })
  errs.push(...validateRuleLines(cardsToLines()))
  return errs
})

const activePreset = computed(() => {
  const lines = cardsToLines()
  const match = RULE_PRESETS.find(
    (p) => p.rules.length === lines.length && p.rules.every((r, i) => r === lines[i]),
  )
  return match ? match.id : ''
})

function applyPreset(preset) {
  setFromRules(preset.rules)
}

function tokenState(card, tok) {
  if (card.tokens.includes(tok)) return 'require'
  if (card.excludes.includes(tok)) return 'exclude'
  return 'none'
}

function toggleToken(index, tok) {
  const card = ruleCards.value[index]
  if (!card || card.any) return
  const state = tokenState(card, tok)
  const partner = EXCLUSIVE_PAIRS.find(([a, b]) => a === tok || b === tok)?.find((t) => t !== tok)

  if (state === 'none') {
    card.excludes = card.excludes.filter((t) => t !== tok)
    if (partner) card.tokens = card.tokens.filter((t) => t !== partner)
    card.tokens = [...card.tokens, tok]
  } else if (state === 'require') {
    card.tokens = card.tokens.filter((t) => t !== tok)
    card.excludes = [...card.excludes.filter((t) => t !== tok), tok]
  } else {
    card.excludes = card.excludes.filter((t) => t !== tok)
  }
}

function moveUp(index) {
  if (index <= 0) return
  const next = [...ruleCards.value]
  ;[next[index - 1], next[index]] = [next[index], next[index - 1]]
  ruleCards.value = next
}

function moveDown(index) {
  if (index >= ruleCards.value.length - 2) return
  const next = [...ruleCards.value]
  ;[next[index + 1], next[index]] = [next[index], next[index + 1]]
  ruleCards.value = next
}

function removeRule(index) {
  if (ruleCards.value[index]?.any) return
  ruleCards.value = ruleCards.value.filter((_, i) => i !== index)
}

function addRule() {
  const next = [...ruleCards.value]
  next.splice(Math.max(0, next.length - 1), 0, { tokens: [], excludes: [] })
  ruleCards.value = next
}

function syncRules() {
  form.value = {
    ...form.value,
    rule_schema: 2,
    priority: { rules: cardsToLines() },
  }
}

watch(
  ruleCards,
  () => {
    if (!loading.value) syncRules()
  },
  { deep: true },
)

onMounted(async () => {
  await load()
})

async function load() {
  loading.value = true
  try {
    const rule = await api.rule()
    form.value = { ...rule }
    const lines = Array.isArray(rule?.priority?.rules) ? rule.priority.rules : []
    setFromRules(lines.length ? lines : RULE_PRESETS[0].rules)
    markSaved()
  } catch (e) {
    toast(e.message, 'err')
  } finally {
    loading.value = false
  }
}

async function save() {
  if (ruleErrors.value.length) {
    toast(ruleErrors.value[0].message, 'err')
    return
  }
  syncRules()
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
      <!-- 一键预设 -->
      <div class="sec">
        <div class="sec-title">一键选择</div>
        <div class="preset-list">
          <button
            v-for="preset in RULE_PRESETS"
            :key="preset.id"
            type="button"
            class="preset-card"
            :class="{ on: activePreset === preset.id }"
            @click="applyPreset(preset)"
          >
            <span class="preset-name">{{ preset.label }}</span>
          </button>
        </div>
      </div>

      <!-- 挑片优先级：卡片式点选 -->
      <div class="sec">
        <div class="sec-title">挑片优先级</div>
        <div class="rule-cards">
          <div
            v-for="(card, index) in ruleCards"
            :key="index"
            class="rule-card"
            :class="{ 'is-any': card.any }"
          >
            <div class="rule-head">
              <span class="rule-order">{{ card.any ? '兜底' : `第 ${index + 1} 优先` }}</span>
              <div v-if="!card.any" class="rule-ops">
                <button type="button" class="rule-op" :disabled="index === 0" aria-label="上移" @click="moveUp(index)">↑</button>
                <button
                  type="button"
                  class="rule-op"
                  :disabled="index >= ruleCards.length - 2"
                  aria-label="下移"
                  @click="moveDown(index)"
                >↓</button>
                <button type="button" class="rule-op danger" aria-label="删除这条" @click="removeRule(index)">×</button>
              </div>
            </div>
            <p v-if="card.any" class="any-text">其余种子照常保留，再按下面的条件打分排序。</p>
            <div v-else class="token-grid">
              <button
                v-for="tok in EDIT_TOKENS"
                :key="tok"
                type="button"
                class="token-chip"
                :class="tokenState(card, tok)"
                @click="toggleToken(index, tok)"
              >
                <span class="token-mark">
                  <svg v-if="tokenState(card, tok) === 'require'" viewBox="0 0 16 16" aria-hidden="true"><path d="M3.2 8.6l3.1 3.1 6.5-7" /></svg>
                  <svg v-else-if="tokenState(card, tok) === 'exclude'" viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg>
                </span>
                {{ TOKEN_LABELS[tok] }}
              </button>
            </div>
          </div>
          <button type="button" class="add-rule" @click="addRule">+ 添加一条优先级</button>
        </div>
        <p class="rule-hint">点条件依次切换要、不要、取消。越靠上越优先。规则只用于 PT 站种子，BT 源排在 PT 结果之后。</p>
        <ul v-if="ruleErrors.length" class="rule-errors">
          <li v-for="(e, i) in ruleErrors" :key="i">{{ e.message }}</li>
        </ul>
      </div>

      <!-- 找到之后怎么办 -->
      <div class="sec">
        <div class="sec-title">找到之后怎么办</div>
        <div class="setting-card">
          <div class="setting-head">
            <span class="setting-label">找到候选后</span>
            <span class="setting-hint">等你确认，或按规则直接下载</span>
          </div>
          <div class="chip-row">
            <button
              v-for="o in TRIGGER_OPTIONS"
              :key="o.v"
              type="button"
              class="choice-chip"
              :class="{ on: form.trigger === o.v }"
              @click="form.trigger = o.v"
            >{{ o.label }}</button>
          </div>
        </div>
        <div class="setting-card">
          <div class="setting-head">
            <span class="setting-label">每天最多下载</span>
            <span class="setting-hint">达到这个数，当天不再下载</span>
          </div>
          <div class="stepper">
            <button type="button" aria-label="减少" @click="form.maxPerDay = Math.max(1, form.maxPerDay - 1)">−</button>
            <span class="step-val">{{ form.maxPerDay }}</span>
            <button type="button" aria-label="增加" @click="form.maxPerDay = form.maxPerDay + 1">+</button>
          </div>
        </div>
        <div class="setting-card">
          <div class="setting-head">
            <span class="setting-label">两次检查间隔</span>
            <span class="setting-hint">两次检查至少间隔多少分钟，填 0 不限制</span>
          </div>
          <div class="stepper">
            <button type="button" aria-label="减少" @click="form.minIntervalMin = Math.max(0, form.minIntervalMin - 30)">−</button>
            <span class="step-val">{{ form.minIntervalMin }}</span>
            <button type="button" aria-label="增加" @click="form.minIntervalMin = form.minIntervalMin + 30">+</button>
          </div>
        </div>
      </div>

      <div class="actions" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving || ruleErrors.length > 0" @click="save">
          {{ saving ? '保存中…' : ruleErrors.length ? '规则有误，先改好再保存' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }

.sec { margin-bottom: 12px; }
.sec-title {
  display: flex; align-items: center; gap: 8px;
  padding: 0 2px 6px;
  font-size: var(--fs-caption1); font-weight: 600; color: var(--tx-3);
}
.sec-title::before { content: ""; flex: none; width: 3px; height: 12px; border-radius: 2px; background: var(--ac); }
.sec-title::after { content: ""; flex: 1; height: 1px; background: var(--bd); }

/* 一键预设：三个按钮并一行 */
.preset-list { display: flex; flex-direction: row; gap: 8px; }
.preset-card {
  position: relative;
  flex: 1 1 0; min-width: 0; min-height: 32px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 2px; padding: 4px 6px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: var(--bg-2); color: var(--tx-2); text-align: center;
  cursor: pointer; -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.preset-card::after { content: ""; position: absolute; inset: -6px; }
.preset-card:hover { border-color: var(--bd-2); }
.preset-card.on {
  border-color: var(--ac-line); background: var(--ac-dim); color: var(--tx-1);
  box-shadow: inset 0 0 0 1px var(--ac-line);
}
.preset-name { font-size: var(--fs-caption1); font-weight: 500; line-height: 1.3; }
.preset-card.on .preset-name { color: var(--ac); font-weight: 600; }

/* 优先级区内的做种门槛 */
.inline-in-priority { margin-top: 6px; min-height: 48px; padding: 6px 10px; }
.inline-in-priority .stepper button { width: 36px; height: 36px; }
.inline-in-priority .step-val { min-width: 34px; font-size: var(--fs-footnote); }

/* 优先级卡片 */
.rule-cards { display: flex; flex-direction: column; gap: 7px; }
.rule-card {
  padding: 7px 9px 8px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: var(--bg-2);
}
.rule-card.is-any { background: var(--bg-3); border-style: dashed; }
.rule-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 6px; }
.rule-order {
  font-size: var(--fs-caption2, 11px); font-weight: 500;
  letter-spacing: 0.03em; color: var(--tx-3);
}
.rule-card.is-any .rule-order { color: var(--tx-4); }
.rule-ops { display: flex; gap: 1px; margin-right: -4px; }
.rule-op {
  position: relative;
  width: 28px; height: 28px; padding: 0;
  border: 1px solid transparent; border-radius: var(--r-s);
  background: transparent; color: var(--tx-3); font-size: 13px; line-height: 1;
  cursor: pointer; -webkit-tap-highlight-color: transparent;
}
.rule-op::after { content: ""; position: absolute; inset: -6px; }
.rule-op:hover:not(:disabled) { background: var(--bg-3); color: var(--tx-1); }
.rule-op:disabled { opacity: 0.3; cursor: default; }
.rule-op.danger { color: var(--err); opacity: 0.55; }
.rule-op.danger:hover { opacity: 1; background: var(--err-dim); }
.token-grid { display: flex; flex-wrap: wrap; gap: 5px; }
.token-chip {
  position: relative;
  min-height: 30px; padding: 0 9px;
  display: inline-flex; align-items: center; gap: 4px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: var(--bg-3); color: var(--tx-2);
  font-size: var(--fs-caption1); font-weight: 400; cursor: pointer;
  -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.token-chip::after { content: ""; position: absolute; inset: -6px; }
.token-chip:hover { border-color: var(--bd-2); color: var(--tx-1); }
.token-chip.none { gap: 0; }
.token-chip.none .token-mark { display: none; }
.token-chip:not(.none) { padding-left: 7px; }
.token-chip.require {
  border-color: var(--ac-line); background: var(--ac-dim); color: var(--tx-1);
  font-weight: 600;
}
.token-chip.exclude {
  border-color: var(--err-line); background: transparent; color: var(--tx-3);
  text-decoration: line-through; text-decoration-color: var(--err-line);
}
.token-mark {
  width: 12px; height: 12px; flex: none; display: inline-flex; align-items: center; justify-content: center;
  line-height: 1; opacity: 0.75;
}
.token-mark svg { width: 12px; height: 12px; fill: none; stroke: currentColor; stroke-width: 1.7; stroke-linecap: round; stroke-linejoin: round; }
.token-chip.require .token-mark { color: var(--ac); }
.token-chip.exclude .token-mark { color: var(--err); opacity: 0.7; }
.any-text { margin: 0; font-size: var(--fs-caption1); color: var(--tx-3); line-height: 1.45; }
.add-rule {
  position: relative;
  width: 100%; min-height: 32px; border: 1px dashed var(--bd-2); border-radius: var(--r-s);
  background: transparent; color: var(--ac); font-size: var(--fs-caption1); font-weight: 500;
  cursor: pointer;
}
.add-rule::after { content: ""; position: absolute; inset: -6px; }
.add-rule:hover { border-color: var(--ac-line); background: var(--ac-dim); }
.rule-hint {
  margin: 8px 2px 0; font-size: var(--fs-caption2);
  color: var(--tx-4); line-height: 1.55;
}
.rule-errors {
  margin: 8px 0 0; padding: 5px 8px 5px 10px;
  list-style: none;
  border-left: 2px solid var(--err-line); border-radius: 0 var(--r-s) var(--r-s) 0;
  background: var(--err-dim);
  font-size: var(--fs-caption2); line-height: 1.55; color: var(--err);
}

/* 通用设置卡片 —— 与优先级卡同一套紧凑视觉语言 */
.setting-card {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  min-height: 48px; padding: 7px 9px; margin-bottom: 7px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: var(--bg-2); box-sizing: border-box;
}
.setting-card:last-child { margin-bottom: 0; }
.setting-head { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.setting-label { font-size: var(--fs-body); font-weight: 500; color: var(--tx-1); }
.setting-hint { font-size: var(--fs-caption2); color: var(--tx-4); line-height: 1.4; }
.chip-row { flex: none; display: flex; gap: 5px; flex-wrap: wrap; justify-content: flex-end; }
.choice-chip {
  position: relative;
  min-height: 32px; padding: 0 10px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: var(--bg-3); color: var(--tx-2); font-size: var(--fs-caption1); font-weight: 400;
  cursor: pointer; -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.choice-chip::after { content: ""; position: absolute; inset: -6px; }
.choice-chip:hover { border-color: var(--bd-2); color: var(--tx-1); }
.choice-chip.on { border-color: var(--ac-line); background: var(--ac-dim); color: var(--ac); font-weight: 600; }
.stepper { flex: none; display: flex; align-items: center; gap: 2px; background: var(--bg-3); border-radius: var(--r-s); }
.stepper button {
  position: relative;
  width: 32px; height: 32px; min-height: 32px; max-height: 32px;
  background: transparent; color: var(--tx-3);
  font-size: var(--fs-body); font-weight: 400; border-radius: var(--r-s);
}
.stepper button::after {
  content: ""; position: absolute;
  left: 50%; top: 50%; width: var(--touch-min); height: var(--touch-min);
  transform: translate(-50%, -50%);
}
.stepper button:hover { background: var(--bg-2); color: var(--ac); }
.step-val { min-width: 36px; text-align: center; font-size: var(--fs-body); font-variant-numeric: tabular-nums; font-weight: 600; color: var(--tx-1); }

.actions { padding: 4px 0; }
/* 触屏兜底：小按钮视觉保持紧凑，用 ::after 撑开 44px 命中区 */
@media (pointer: coarse) {
  .preset-card::after, .rule-op::after, .token-chip::after, .add-rule::after,
  .choice-chip::after { min-width: var(--touch-min); min-height: var(--touch-min); }
}
@media (prefers-reduced-motion: no-preference) {
  .preset-card, .token-chip, .choice-chip, .switch-card { transition: background var(--t-fast), border-color var(--t-fast); }
}
@media (max-width: 560px) {
  .setting-card { align-items: flex-start; }
  .chip-row { justify-content: flex-start; }
}
</style>
