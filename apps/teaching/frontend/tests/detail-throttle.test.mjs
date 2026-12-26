import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'

globalThis.localStorage = { getItem: () => null, setItem: () => {}, removeItem: () => {} }
globalThis.sessionStorage = globalThis.localStorage
globalThis.fixture = { full: 0, quick: 0, fail: false }
const result = await build({
  stdin: { contents: `export * from './src/composables/detailCache.js';
    export { warmDetail } from './src/composables/useDetailPrefetch.js';
    export { riskState, updateRisk } from './src/composables/riskState.js';`, resolveDir: process.cwd() },
  bundle: true, write: false, format: 'esm', platform: 'node',
  plugins: [{ name: 'offline-api', setup(builder) {
    builder.onResolve({ filter: /\/api$/ }, () => ({ path: 'fake-api', namespace: 'fixture' }))
    builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({ contents: `export const api = {
      detail: async (number) => { globalThis.fixture.full++; await Promise.resolve();
        if (globalThis.fixture.fail) throw new Error('模拟网络失败');
        return { number, title: '本地测试', magnets: [] }; },
      detailQuick: async () => { globalThis.fixture.quick++; return { hit: false }; }
    };`, loader: 'js' }))
  } }],
})
let cache
try { cache = await import('data:text/javascript;base64,' + Buffer.from(result.outputFiles[0].text).toString('base64')) }
catch (error) { throw new Error('测试模块加载失败：' + error.message) }
globalThis.document = { visibilityState: 'visible' }

test('真实详情模块合并 full/quick、同番号重复点击只发一次', async () => {
  const one = cache.requestDetail('LOCAL-001', '', true)
  const two = cache.requestDetail('LOCAL-001', '', true)
  assert.equal(one, two)
  const quick = cache.requestDetailQuick('LOCAL-001', '', true)
  await Promise.all([one, two, quick])
  assert.equal(fixture.full, 1)
  assert.equal(fixture.quick, 0)
  await cache.requestDetail('LOCAL-001', '', true)
  assert.equal(fixture.full, 1)
})
test('真实预取模块保守档仅 quick；隐藏页不发请求，队列番号大写去重', async () => {
  await Promise.all([cache.warmDetail('local-002'), cache.warmDetail('LOCAL-002')])
  assert.equal(fixture.quick, 1)
  assert.equal(fixture.full, 1)
  document.visibilityState = 'hidden'
  await cache.warmDetail('LOCAL-003')
  assert.equal(fixture.quick, 1)
  assert.equal(fixture.full, 1)
  document.visibilityState = 'visible'
})
test('冷却缓存命中不出站；未命中拒绝；网络失败保留旧值', async () => {
  cache.riskState.blocked = true
  await cache.requestDetail('LOCAL-001', '', true)
  await assert.rejects(cache.requestDetail('LOCAL-004', '', true))
  assert.equal(fixture.full, 1)
  cache.riskState.blocked = false
  cache.putDetail('LOCAL-005', '', { number: 'LOCAL-005', title: '旧值' }, { rank: 0 })
  fixture.fail = true
  const old = await cache.requestDetail('LOCAL-005', '', true)
  assert.equal(old.title, '旧值')
  assert.equal(old.stale, true)
  assert.equal(cache.getDetail('LOCAL-005').title, '旧值')
  fixture.fail = false
})
test('剩余冷却按本地时钟递减，到期不补发网络请求', () => {
  const oldNow = Date.now
  const oldSet = globalThis.setTimeout
  const oldClear = globalThis.clearTimeout
  let now = 10000
  let tick
  Date.now = () => now
  globalThis.setTimeout = fn => { tick = fn; return { unref() {} } }
  globalThis.clearTimeout = () => {}
  const full = fixture.full
  try {
    cache.updateRisk({ blocked: true, left_sec: 2 })
    now += 1000
    tick()
    assert.equal(cache.riskState.left_sec, 1)
    now += 1000
    tick()
    assert.equal(cache.riskState.left_sec, 0)
    assert.equal(cache.riskState.blocked, false)
    assert.equal(fixture.full, full)
  } finally {
    Date.now = oldNow
    globalThis.setTimeout = oldSet
    globalThis.clearTimeout = oldClear
  }
})
