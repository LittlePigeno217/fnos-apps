import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { canPrefetch, canAutoPage, claimClick, pageVisible, CONCURRENCY,
  DWELL_MS, MIN_GAP_MS, SESSION_DAILY_CAP } from '../src/composables/riskPolicy.js'

const open = { mode: 'balanced', blocked: false, queue_len: 0 }
test('默认保守禁止 full 与滚动自动翻页', () => {
  assert.equal(canPrefetch({ mode: 'conservative' }, true), false)
  assert.equal(canAutoPage({ mode: 'conservative' }, true, 5000, 0), false)
  assert.equal(CONCURRENCY, 1)
  assert.equal(DWELL_MS, 1200)
  assert.equal(MIN_GAP_MS, 5000)
  assert.equal(SESSION_DAILY_CAP, 12)
})
test('冷却、排队、隐藏、慢启动与全局最小间隔均禁止预取', () => {
  for (const state of [{ ...open, blocked: true }, { ...open, queue_len: 1 },
    { ...open, warmup: { active: true } }]) assert.equal(canPrefetch(state, true), false)
  assert.equal(canPrefetch(open, false), false)
  assert.equal(pageVisible({ visibilityState: 'hidden' }), false)
  assert.equal(canPrefetch(open, true, 4999, 0), false)
  assert.equal(canPrefetch(open, true, 5000, 0), true)
  assert.equal(canAutoPage(open, false, 4000, 0), false)
  assert.equal(canAutoPage(open, true, 2999, 0), false)
})
test('宽松档与均衡档同样允许预取与自动翻页', () => {
  const relaxed = { mode: 'relaxed', blocked: false, queue_len: 0 }
  assert.equal(canPrefetch(relaxed, true, 5000, 0), true)
  assert.equal(canAutoPage(relaxed, true, 3000, 0), true)
  assert.equal(canPrefetch({ ...relaxed, blocked: true }, true, 5000, 0), false)
})
test('同番号点击间隔与其他番号独立', () => {
  const clicks = new Map()
  assert.equal(claimClick(clicks, 'LOCAL', 1000), true)
  assert.equal(claimClick(clicks, 'LOCAL', 1999), false)
  assert.equal(claimClick(clicks, 'OTHER', 1999), true)
  assert.equal(claimClick(clicks, 'LOCAL', 2000), true)
})
test('全局风险提示保持正常字号', () => {
  const css = readFileSync(new URL('../src/styles/app.css', import.meta.url), 'utf8')
  assert.match(css, /\.risk-notice \{ font-size: var\(--fs-headline\)/)
})
test('排队、预热与已有请求在途时禁止自动翻页', () => {
  for (const state of [{...open,queue_len:1},{...open,warmup:{active:true}},{...open,in_flight:true}]) {
    assert.equal(canAutoPage(state,true,5000,0),false)
    assert.equal(canPrefetch(state,true,5000,0),false)
  }
})
