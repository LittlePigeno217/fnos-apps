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
  // 兜底卡片可选：带 ANY 表示未命中也保留其余候选；不带（如「免费优先」）则未命中直接过滤
  if (ruleCards.value.some((c) => c.any)) lines.push('ANY')
  return lines
}

function setFromRules(lines) {
  const cards = (Array.isArray(lines) ? lines : [])
    .filter((l) => String(l).trim() !== '')
    // ANY 由可选的兜底卡片表示：规则里没有 ANY（如「免费优先」）就不加兜底卡
    .filter((l) => String(l).trim().toUpperCase() !== 'ANY')
    .map(parseLine)
  ruleCards.value = cards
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
              <div v-if="card.any" class="rule-ops">
                <button
                  type="button"
                  class="rule-op danger"
                  aria-label="删除兜底（未命中任何规则的种子将被过滤）"
                  @click="removeRule(index)"
                >×</button>
              </div>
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
            <p v-if="card.any" class="any-text">其余种子（含非免费）照常保留，按条件打分排序；删掉这张卡，未命中任何规则的种子不会被自动下载。</p>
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
        <p class="rule-hint">点条件依次切换要 / 不要 / 取消，越靠上越优先；仅用于 PT 种子。</p>
        <ul v-if="ruleErrors.length" class="rule-errors">
          <li v-for="(e, i) in ruleErrors" :key="i">{{ e.message }}</li>
        </ul>
      </div>

      <!-- 找到之后怎么办 -->
      <div class="sec">
        <div class="sec-title">找到之后怎么办</div>
        <div class="setting-card setting-stack">
          <div class="setting-row">
            <div class="setting-head">
              <span class="setting-label">找到候选后</span>
              <span class="setting-hint">确认后下载，或直接下载</span>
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
          <div class="setting-row">
            <div class="setting-head">
              <span class="setting-label">每天最多下载</span>
              <span class="setting-hint">当天达到上限就不下了</span>
            </div>
            <div class="stepper">
              <button type="button" aria-label="减少" @click="form.maxPerDay = Math.max(1, form.maxPerDay - 1)">−</button>
              <span class="step-val">{{ form.maxPerDay }}</span>
              <button type="button" aria-label="增加" @click="form.maxPerDay = form.maxPerDay + 1">+</button>
            </div>
          </div>
          <div class="setting-row">
            <div class="setting-head">
              <span class="setting-label">两次检查间隔</span>
              <span class="setting-hint">至少间隔多少分钟，0 为不限</span>
            </div>
            <div class="stepper">
              <button type="button" aria-label="减少" @click="form.minIntervalMin = Math.max(0, form.minIntervalMin - 30)">−</button>
              <span class="step-val">{{ form.minIntervalMin }}</span>
              <button type="button" aria-label="增加" @click="form.minIntervalMin = form.minIntervalMin + 30">+</button>
            </div>
          </div>
        </div>
      </div>

      <div v-sticky-fallback class="actions" data-savebar :class="{ 'dirty-dock': dirty }">
        <button class="btn btn-primary btn-block" :disabled="saving || ruleErrors.length > 0" @click="save">
          {{ saving ? '保存中…' : ruleErrors.length ? '规则有误，先改好再保存' : '保存设置' }}
        </button>
      </div>
    </template>
  </div>
</template>

<style scoped>
.panel { padding: 4px 0 24px; }

.sec { margin-bottom: 16px; }
/* 一键预设：三个按钮并一行，沿用全站筛选 chip 的选中语义（金边金字） */
.preset-list { display: flex; flex-direction: row; gap: 8px; }
.preset-card {
  position: relative;
  flex: 1 1 0; min-width: 0; min-height: var(--touch-secondary);
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  gap: 2px; padding: 4px 6px;
  border: 1px solid var(--bd); border-radius: var(--r-s);
  background: transparent; color: var(--tx-3); text-align: center;
  cursor: pointer; -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.preset-card::after { content: ""; position: absolute; inset: -6px; }
.preset-card:hover { background: var(--bg-3); color: var(--tx-1); }
.preset-card.on {
  border-color: var(--ac-line); background: var(--ac-dim); color: var(--verd);
}
.preset-name { font-size: var(--fs-caption1); font-weight: 500; line-height: 1.3; }
.preset-card.on .preset-name { color: var(--verd); font-weight: 600; }

/* 优先级区内的做种门槛 */
.inline-in-priority { margin-top: 6px; min-height: var(--row-h); padding: 6px 10px; }
.inline-in-priority .stepper button { width: var(--touch-secondary); height: var(--touch-secondary); min-height: var(--touch-secondary); max-height: var(--touch-secondary); }
.inline-in-priority .step-val { min-width: 34px; font-size: var(--fs-footnote); }

/* 优先级卡片 */
.rule-cards { display: flex; flex-direction: column; gap: 8px; }
.rule-card {
  padding: 10px 12px 11px;
  border: 1px solid var(--bd); border-radius: var(--r-m);
  background: var(--bg-2);
}
.rule-card.is-any { background: var(--bg-3); border-style: dashed; border-color: var(--bd-2); }
.rule-head { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin-bottom: 8px; }
.rule-order {
  font-size: var(--fs-caption2); font-weight: 600;
  letter-spacing: 0.05em; color: var(--tx-3);
}
.rule-card.is-any .rule-order { color: var(--tx-4); }
.rule-ops { display: flex; gap: 1px; margin-right: -4px; }
.rule-op {
  position: relative;
  width: var(--touch-secondary); height: var(--touch-secondary); min-height: var(--touch-secondary); padding: 0;
  border: 1px solid transparent; border-radius: var(--r-s);
  background: transparent; color: var(--tx-3); font-size: var(--fs-footnote); line-height: 1;
  cursor: pointer; -webkit-tap-highlight-color: transparent;
}
.rule-op::after { content: ""; position: absolute; inset: -6px; }
.rule-op:hover:not(:disabled) { background: var(--bg-3); color: var(--tx-1); }
.rule-op:disabled { opacity: 0.3; cursor: default; }
.rule-op.danger { color: var(--err); opacity: 0.55; }
.rule-op.danger:hover { opacity: 1; background: var(--err-dim); }
.token-grid { display: flex; flex-wrap: wrap; gap: 6px; }
.token-chip {
  position: relative;
  height: var(--touch-secondary); min-height: 0; padding: 0 11px;
  display: inline-flex; align-items: center; gap: 4px;
  border: 1px solid var(--bd); border-radius: var(--r-m);
  background: var(--bg-3); color: var(--tx-2);
  font-size: var(--fs-caption1); font-weight: 500; cursor: pointer;
  -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.token-chip::after { content: ""; position: absolute; inset: -6px; }
.token-chip:hover { border-color: var(--bd-2); color: var(--tx-1); }
.token-chip.none { gap: 0; }
.token-chip.none .token-mark { display: none; }
.token-chip:not(.none) { padding-left: 8px; }
.token-chip.require {
  border-color: var(--ac-line); background: var(--ac-dim); color: var(--verd);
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
.token-chip.require .token-mark { color: var(--verd); }
.token-chip.exclude .token-mark { color: var(--err); opacity: 0.7; }
.any-text { margin: 0; font-size: var(--fs-caption1); color: var(--tx-3); line-height: 1.45; }
/* 中性次操作：虚线上边、灰字，不抢金色强调 */
.add-rule {
  position: relative;
  width: 100%; min-height: var(--touch-secondary); border: 1px dashed var(--bd-2); border-radius: var(--r-s);
  background: transparent; color: var(--tx-2); font-size: var(--fs-caption1); font-weight: 500;
  cursor: pointer;
}
.add-rule::after { content: ""; position: absolute; inset: -4px; }
.add-rule:hover { border-color: var(--verd); color: var(--tx-1); background: var(--bg-2); }
.rule-hint {
  margin: 8px 2px 0; font-size: var(--fs-caption2);
  color: var(--tx-4); line-height: 1.55;
}
.rule-errors {
  margin: 8px 0 0; padding: 6px 10px;
  list-style: none;
  border-left: 2px solid var(--err-line); border-radius: 0 var(--r-s) var(--r-s) 0;
  background: var(--err-dim);
  font-size: var(--fs-caption1); line-height: 1.55; color: var(--err);
}

/* 通用设置卡片 —— 与全站卡片同款：bg-2 + 1px 发丝边 + 8px 圆角 */
.setting-card {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  min-height: var(--row-h); padding: 10px 14px; margin-bottom: 8px;
  border: 1px solid var(--bd); border-radius: var(--r-m);
  background: var(--bg-2); box-sizing: border-box;
}
.setting-card:last-child { margin-bottom: 0; }
.setting-stack {
  flex-direction: column;
  align-items: stretch;
  gap: 0;
  padding: 0;
}
.setting-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  min-height: var(--row-h);
  padding: 10px 14px;
  border-bottom: 1px solid var(--bd);
  box-sizing: border-box;
}
.setting-row:last-child { border-bottom: none; }
.setting-head { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 2px; }
.setting-label { font-size: var(--fs-subhead); font-weight: 500; color: var(--tx-1); }
.setting-hint { font-size: var(--fs-caption2); color: var(--tx-4); line-height: 1.4; }
.chip-row { flex: none; display: flex; gap: 6px; flex-wrap: wrap; justify-content: flex-end; }
/* 与全局 .chip 同一筛选语言 */
.choice-chip {
  position: relative;
  height: var(--touch-secondary); min-height: 0; padding: 0 11px;
  border: 1px solid var(--bd); border-radius: var(--r-m);
  background: transparent; color: var(--tx-3); font-size: var(--fs-caption1); font-weight: 500;
  cursor: pointer; -webkit-tap-highlight-color: transparent; box-sizing: border-box;
}
.choice-chip::after { content: ""; position: absolute; inset: -6px; }
.choice-chip:hover { background: var(--bg-3); color: var(--tx-1); }
.choice-chip.on { border-color: var(--ac-line); background: var(--ac-dim); color: var(--verd); font-weight: 600; }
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
.stepper button:hover { background: var(--bg-2); color: var(--tx-1); }
.step-val { min-width: 36px; text-align: center; font-size: var(--fs-body); font-variant-numeric: tabular-nums; font-weight: 600; color: var(--tx-1); }

.actions { padding: 4px 0; margin-top: 16px; }
/* 触屏兜底：小按钮视觉保持紧凑，用 ::after 撑开 44px 命中区 */
@media (pointer: coarse) {
  .preset-card::after, .rule-op::after, .token-chip::after, .add-rule::after,
  .choice-chip::after { min-width: var(--touch-min); min-height: var(--touch-min); }
}
@media (prefers-reduced-motion: no-preference) {
  .preset-card, .token-chip, .choice-chip, .switch-card { transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease), color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease); }
  .rule-op, .add-rule, .stepper button { transition: background var(--t-fast) var(--ease), border-color var(--t-fast) var(--ease), color var(--t-fast) var(--ease), opacity var(--t-fast) var(--ease); }
}
@media (max-width: 640px) {
  .setting-card { align-items: flex-start; }
  .setting-row { align-items: flex-start; }
  .chip-row { justify-content: flex-start; }
}
</style>
