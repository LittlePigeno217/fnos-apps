import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { ref, computed, nextTick } from 'vue'

// 执行真实 script setup，API 与生命周期用离线夹具；DOM/样式另用浏览器验收。
function setup(name, api, fields, environment = {}) {
  const { descriptor } = parse(readFileSync(new URL(`../src/settings/${name}.vue`, import.meta.url), 'utf8'))
  const src = descriptor.scriptSetup.content.replace(/^import .+$/gm, '')
  const mounted = []
  const riskState = { mode: 'conservative', blocked: false }
  const store = { javdb: { auth: {} } }
  const toasts = []
  let saved = 0
  const bindings = { ref, computed, nextTick, api, riskState, store, imgUrl: x => x,
    toast: (...args) => toasts.push(args), defineEmits: () => () => {},
    onMounted: fn => mounted.push(fn), onBeforeUnmount: () => {},
    useDirty: () => ({ dirty: ref(false), markSaved: () => saved++ }),
    pickDirectory: async () => ({ ok: false }), ...environment,
  }
  const view = new Function(...Object.keys(bindings), `${src}\nreturn { ${fields.join(',')} }`)(...Object.values(bindings))
  return { view, mounted, riskState, store, toasts, saved: () => saved }
}
const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}

test('重新检测只切独立 busy，不移除原内容，重复操作不重发', async () => {
  const wait = deferred()
  let calls = 0
  const { view, store } = setup('GeneralPanel', { check: () => { calls++; return wait.promise } }, ['recheck', 'loading', 'checking', 'auth'])
  view.loading.value = false
  const running = view.recheck()
  assert.equal(view.checking.value, true)
  assert.equal(view.loading.value, false)
  await view.recheck()
  assert.equal(calls, 1)
  wait.resolve({ javdb: { auth: { ok: true } } })
  await running
  assert.equal(view.checking.value, false)
  assert.equal(store.javdb.auth.ok, true)
})

test('访问模式保存失败回滚到当前状态', async () => {
  const { view, riskState } = setup('GeneralPanel', {
    saveJavdbSettings: async () => { throw Error('模拟保存失败') },
  }, ['saveRiskMode', 'riskMode', 'riskSaving'])
  view.riskMode.value = 'relaxed'
  await view.saveRiskMode()
  assert.equal(view.riskMode.value, riskState.mode)
  assert.equal(view.riskSaving.value, false)
})

test('General 读取失败保留旧值，重试成功并后台读取 CLI，不误报未安装', async () => {
  let fail = true
  const wait = deferred()
  const { view } = setup('GeneralPanel', {
    bootstrap: async () => ({ javdb: { auth: { ok: true } } }),
    javdbSettings: async () => { if (fail) throw Error('模拟读取失败'); return { risk_mode: 'balanced', proxy: true } },
    javdbModels: () => wait.promise,
    javdbAccounts: async () => { throw Error('模拟只读失败') },
  }, ['load', 'loading', 'loadError', 'auth', 'cliInfoLoading', 'cliModelsRead', 'cliAccountsRead', 'cliModels'])
  await view.load()
  assert.equal(view.auth.value.ok, false)
  assert.equal(view.loadError.value, '模拟读取失败')
  fail = false
  await view.load()
  assert.equal(view.loadError.value, '')
  assert.equal(view.auth.value.ok, true)
  assert.equal(view.loading.value, false)
  assert.equal(view.cliInfoLoading.value, true)
  wait.resolve({ models: [] })
  await new Promise(r => setImmediate(r))
  assert.equal(view.cliInfoLoading.value, false)
  assert.equal(view.cliModelsRead.value, true)
  assert.equal(view.cliAccountsRead.value, false)
})

test('缓存校验错误持久显示，修正后可保存，未通过校验不发 API', async () => {
  let calls = 0
  const { view, saved } = setup('CachePanel', {
    saveCache: async gb => { calls++; return { max_gb: gb } },
  }, ['save', 'maxGb', 'minGb', 'saveError', 'saving'])
  for (const invalid of [0, '', -1, '非法数字']) {
    view.maxGb.value = invalid
    await view.save()
    assert.match(view.saveError.value, /大于 0/)
  }
  view.maxGb.value = 0.05
  await view.save()
  assert.match(view.saveError.value, /上限不能小于/)
  assert.equal(calls, 0)
  view.maxGb.value = 2
  await view.save()
  assert.equal(view.saveError.value, '')
  assert.equal(view.saving.value, false)
  assert.equal(calls, 1)
  assert.equal(saved(), 1)
})

test('锚点偏移实时测量导航并计入滚动容器内边距，尊重减少动态效果', () => {
  const calls = []
  let height = 61
  let reduce = true
  const scroller = { clientTop: 0, scrollTop: 50,
    getBoundingClientRect: () => ({ top: 100 }), scrollTo: args => calls.push(args) }
  const panel = { querySelector: () => ({ getBoundingClientRect: () => ({ top: 300 }) }), closest: () => scroller }
  const { view } = setup('SectionNav', {}, ['pick', 'rootNav'], {
    defineProps: () => ({ sections: [{ label: '访问保护', sel: '[data-anchor="risk"]' }] }),
    window: { matchMedia: () => ({ matches: reduce }), getComputedStyle: () => ({ paddingTop: '12px' }) },
  })
  view.rootNav.value = { closest: () => panel, getBoundingClientRect: () => ({ height }) }
  view.pick(0)
  assert.deepEqual(calls[0], { top: 169, behavior: 'auto' })
  height = 91
  reduce = false
  view.pick(0)
  assert.deepEqual(calls[1], { top: 139, behavior: 'smooth' })
})

test('缓存读取失败进入失败态，重试还原有效值与基线', async () => {
  let fail = true
  const { view, saved } = setup('CachePanel', { cache: async () => {
    if (fail) throw Error('模拟断网')
    return { max_gb: 3, roots: [], cache_root: '' }
  } }, ['load', 'loading', 'loadError', 'maxGb'])
  await view.load()
  assert.equal(view.loadError.value, '模拟断网')
  assert.equal(view.loading.value, false)
  assert.equal(saved(), 0)
  fail = false
  await view.load()
  assert.equal(view.loadError.value, '')
  assert.equal(view.maxGb.value, 3)
  assert.equal(saved(), 1)
})
