import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { pathToFileURL } from 'node:url'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { build } from 'esbuild'
import { runtime, clock, flush, deferred } from './helpers/audit-runtime.mjs'

const root = new URL('..', import.meta.url).pathname
const { descriptor } = parse(readFileSync(root + 'src/components/DetailSheet.vue', 'utf8'))
const script = compileScript(descriptor, { id: 'detail-sheet-fixture' })
const result = await build({
  stdin: { contents: script.content, resolveDir: root + 'src/components' },
  bundle: true, format: 'esm', platform: 'node', write: false, logLevel: 'silent',
  plugins: [{ name: 'sheet-runtime', setup(b) {
    b.onResolve({ filter: /^vue$/ }, () => ({ path: pathToFileURL(root + 'node_modules/@vue/runtime-core/index.js').href, external: true }))
    b.onResolve({ filter: /^\.\.\/api$/ }, () => ({ path: 'api', namespace: 'sheet' }))
    b.onResolve({ filter: /^\.\.\/composables\/detailCache$/ }, () => ({path:'detail-cache',namespace:'sheet'}))
    b.onResolve({ filter: /^\.\.\/store$/ }, () => ({ path: 'store', namespace: 'sheet' }))
    b.onResolve({ filter: /^\.\/(Sheet|Lightbox|ConfirmDialog|JavdbEntitySheet)\.vue$/ }, args => ({ path: args.path, namespace: 'sheet' }))
    b.onResolve({ filter: /^\.\.\/composables\/(mobileBack|useLibraryBadges|useSubBadges)$/ }, args => ({ path: args.path, namespace: 'sheet' }))
    b.onResolve({ filter: /^\.\.\/dlState$/ }, args => ({ path: args.path, namespace: 'sheet' }))
    b.onLoad({ filter: /.*/, namespace: 'sheet' }, args => {
      if (args.path === 'detail-cache') return {loader:'js',contents: `export const getDetail=(...a)=>globalThis.sheetCache.getDetail(...a); export const isDetailFresh=(...a)=>globalThis.sheetCache.isDetailFresh(...a); export const requestDetail=(...a)=>globalThis.sheetCache.requestDetail(...a); export const requestDetailQuick=(...a)=>globalThis.sheetCache.requestDetailQuick(...a)`}
      if (args.path === 'api') return { loader: 'js', contents: `export const imgUrl = x => x; export const api = new Proxy({}, { get: (_, key) => globalThis.sheetApi?.[key] || (async () => ({})) })` }
      if (args.path === 'store') return { loader: 'js', contents: 'export const toast = () => {}' }
      if (args.path === '../composables/mobileBack') return { loader: 'js', contents: 'export const pushBackLayer=()=>0; export const popBackLayer=()=>{}' }
      if (args.path === '../composables/posterTitle') return { loader: 'js', contents: 'export const translateCfgReady=()=>false; export const hasKana=()=>false; export const normalizeTranslateSource=x=>x; export const getCachedTitle=()=>""; export const setCachedTitle=()=>{}; export const normalizeNumber=x=>String(x||"").toUpperCase().replace(/[^A-Z0-9]/g,""); export const extractNumber=()=>""; export const titleKey=()=>""; export const itemNumber=()=>""; export const isRefusalTitle=s=>globalThis.sheetIsRefusal?globalThis.sheetIsRefusal(s):false' }
      if (args.path === '../composables/useLibraryBadges') return { loader: 'js', contents: `import {ref} from 'vue'; export const LIB_PROVIDER_LABELS={}; export const useLibraryBadges=()=>({statusFor:()=>null,refreshStatus:async()=>{},loadConfig:()=>{},config:ref(null)}); export const ensureNumbers=()=>{}` }
      if (args.path === '../composables/useSubBadges') return { loader: 'js', contents: 'export const ensureSubBadges=()=>{}' }
      if (args.path === '../dlState') return { loader: 'js', contents: `import {ref} from 'vue'; export const DL_STATES={}; export const bumpDlRevision=()=>{}; export const dlRevision=ref(0); export const normalizeState=x=>x; export const ACTIVE_STATES=[]; export const pct=()=>0; export const fmtSize=()=>''; export const fmtSpeedShort=()=>''; export const canPauseTask=()=>false; export const canResumeTask=()=>false; export const refreshStatus=async()=>{}` }
      return { loader: 'js', contents: 'export default {}' }
    })
  } }],
})
const dir = mkdtempSync(tmpdir() + '/teaching-sheet-')
let Component
try {
  writeFileSync(dir + '/sheet.mjs', result.outputFiles[0].text)
  Component = (await import(pathToFileURL(dir + '/sheet.mjs'))).default
} finally { rmSync(dir, { recursive: true }) }

const titleTemplate = descriptor.template.content.slice(
  descriptor.template.content.indexOf('<!-- 译文直接替换'),
  descriptor.template.content.indexOf('<!-- 徽标：'),
)
const compiledTitle = compileTemplate({ source: titleTemplate, filename: 'DetailSheet.vue', id: 'title-fixture' })
assert.deepEqual(compiledTitle.errors, [])
const titleBuild = await build({
  stdin: { contents: compiledTitle.code, resolveDir: root },
  bundle: true, format: 'esm', platform: 'node', write: false, logLevel: 'silent',
  plugins: [{ name: 'title-vue', setup(b) {
    b.onResolve({ filter: /^vue$/ }, () => ({ path: pathToFileURL(root + 'node_modules/@vue/runtime-dom/index.js').href, external: true }))
  } }],
})
const { render: renderTitle } = await import('data:text/javascript;base64,' + Buffer.from(titleBuild.outputFiles[0].text).toString('base64'))

function titleNodes(view) {
  const ctx = Object.fromEntries(Object.entries(view).map(([key, value]) => [key, value?.__v_isRef ? value.value : value]))
  const nodes = []
  function visit(node) {
    if (!node || typeof node !== 'object') return
    nodes.push(node)
    if (Array.isArray(node.children)) node.children.forEach(visit)
  }
  visit(renderTitle(ctx, []))
  return nodes
}

function mountSheet(mod, props) {
  const node = type => ({ type, children: [], parent: null })
  const renderer = mod.createRenderer({
    createElement: node, createText: node, createComment: node,
    setText() {}, setElementText() {}, patchProp() {},
    insert(child, parent) { child.parent = parent; parent.children.push(child) },
    remove(child) { const i = child.parent?.children.indexOf(child); if (i >= 0) child.parent.children.splice(i, 1) },
    parentNode: child => child.parent, nextSibling: () => null,
  })
  let view
  const app = renderer.createApp({ setup() {
    view = Component.setup(props, { expose() {}, emit() {} })
    return () => mod.h('sheet')
  } })
  app.mount(node('host'))
  return { view, unmount: () => app.unmount() }
}

test('真实详情抽屉对过期本地缓存发起刷新，失败保留旧内容且不报错', async () => {
  const time = clock()
  globalThis.window.open = () => {}
  globalThis.window.setInterval = () => 0
  globalThis.window.clearInterval = () => {}
  try {
    const { mod, fixture } = await runtime()
    globalThis.sheetCache = mod
    mod.putDetail('SHEET-1', '', { number: 'SHEET-1', title: '旧标题', magnets: [] })
    time.advance(31 * 60000)
    const wait = deferred()
    fixture.full = () => wait.promise
    const warn = console.warn
    console.warn = () => {}
    let view
    try { view = Component.setup({ modelValue: true, number: 'SHEET-1', mid: '', seed: null }, { expose() {}, emit() {} }) }
    finally { console.warn = warn }
    await flush()
    assert.equal(view.detail.value.title, '旧标题')
    assert.equal(fixture.calls.filter(c => c[0] === 'full').length, 1)
    assert.equal(fixture.calls.filter(c => c[0] === 'quick').length, 0)
    wait.reject(new Error('网络失败'))
    await flush()
    assert.equal(view.detail.value.title, '旧标题')
    assert.equal(view.error.value, '')
    assert.equal(view.loading.value, false)
  } finally { time.restore() }
})


function setupQuiet(props) {
  const warn = console.warn
  console.warn = () => {}
  try { return Component.setup(props, { expose() {}, emit() {} }) }
  finally { console.warn = warn }
}

test('详情首帧有 L1 中文，清空 zhText 仍不闪日文；无假名候选优先', async () => {
  await runtime()
  globalThis.sheetApi = { translateCfg: async () => ({ enabled: false }) }
  const view = setupQuiet({ modelValue: false, number: 'FIRST-1', mid: '', seed: { title: 'FIRST-1 かなタイトル', title_zh: 'かなタイトル' } })
  view.setCachedTitle('かなタイトル', '首帧中文', 'FIRST-1')
  assert.equal(view.cachedZh.value, '首帧中文')
  assert.match(view.displayTitle.value, /首帧中文/)
  view.zhText.value = ''
  assert.match(view.displayTitle.value, /首帧中文/)
  view.detail.value = { title_zh: 'かなタイトル', title: '接口中文标题' }
  assert.equal(view.title.value, '接口中文标题')
  await view.maybeAutoTranslate()
  assert.equal(view.zhText.value, '首帧中文')
})

test('详情未就绪只读缓存命中写 L1，miss/异常不写错误不弹提示', async () => {
  await runtime()
  const calls = []
  let result = { ok: true, zh: '后端缓存中文' }
  globalThis.sheetApi = {
    translateCfg: async () => ({ enabled: true, provider: 'mymemory', usage: { exhausted: true } }),
    translateTitle: async (...args) => { calls.push(args); if (result instanceof Error) throw result; return result },
  }
  const view = setupQuiet({ modelValue: false, number: 'CACHE-1', mid: '', seed: { title: 'CACHE-1 かなタイトル' } })
  await view.maybeAutoTranslate()
  assert.deepEqual(calls[0].slice(1), [false, false, 'CACHE1', 'title', true])
  assert.equal(view.zhText.value, '后端缓存中文')
  assert.equal(view.getCachedTitle('かなタイトル', 'CACHE-1'), '后端缓存中文')
  for (const [num, response] of [['MISS-1', { ok: false }], ['ERROR-1', new Error('网络失败')]]) {
    result = response
    const missing = setupQuiet({ modelValue: false, number: num, mid: '', seed: { title: `${num} かな原文` } })
    await missing.maybeAutoTranslate()
    assert.equal(missing.zhText.value, '')
    assert.equal(missing.zhErr.value, '')
    assert.match(missing.displayTitle.value, /かな原文/)
  }
})

test('详情新请求令牌生效后丢弃旧 cache_only 响应', async () => {
  await runtime()
  const old = deferred()
  let count = 0
  globalThis.sheetApi = { translateTitle: async () => ++count === 1 ? old.promise : { ok: true, zh: '新中文' } }
  const view = setupQuiet({ modelValue: false, number: 'SEQ-1', mid: '', seed: { title: 'SEQ-1 かなタイトル' } })
  const pending = view.doTranslateCacheOnly()
  view.zhBusy.value = false
  await view.doTranslate(false, true)
  old.resolve({ ok: true, zh: '旧中文' })
  await pending
  assert.equal(view.zhText.value, '新中文')
  assert.equal(view.getCachedTitle('かなタイトル', 'SEQ-1'), '新中文')
})

test('配置事件清空详情本地配置并重取，按钮跟随新配置，卸载移除监听', async () => {
  const { mod } = await runtime()
  globalThis.window = new EventTarget()
  let calls = 0
  let config = { enabled: true }
  const changed = deferred()
  globalThis.sheetApi = { translateCfg: () => ++calls === 1 ? Promise.resolve(config) : changed.promise }
  const mounted = mountSheet(mod, { modelValue: false, number: 'CFG-1', mid: '', seed: { title: 'CFG-1 かなタイトル' } })
  try {
    await mounted.view.ensureTranslateCfg()
    await mounted.view.ensureTranslateCfg()
    assert.equal(calls, 1)
    assert.ok(!titleNodes(mounted.view).some(n => n.type === 'button' && n.children?.includes('译成中文')))
    window.dispatchEvent(new Event('teaching:translate-cfg-changed'))
    assert.equal(mounted.view.translateCfg.value, null)
    assert.equal(calls, 2)
    config = { enabled: false }
    changed.resolve(config)
    await flush()
    assert.equal(mounted.view.translateCfg.value.enabled, false)
    assert.ok(titleNodes(mounted.view).some(n => n.type === 'button' && n.children?.includes('译成中文')))
  } finally { mounted.unmount() }
  window.dispatchEvent(new Event('teaching:translate-cfg-changed'))
  assert.equal(calls, 2)
})

test('详情配置事件后旧在途配置不能覆盖新配置', async () => {
  const { mod } = await runtime()
  globalThis.window = new EventTarget()
  const old = deferred()
  const current = deferred()
  let calls = 0
  globalThis.sheetApi = { translateCfg: () => ++calls === 1 ? old.promise : current.promise }
  const mounted = mountSheet(mod, { modelValue: false, number: 'CFG-2', mid: '', seed: null })
  try {
    const pending = mounted.view.ensureTranslateCfg()
    window.dispatchEvent(new Event('teaching:translate-cfg-changed'))
    current.resolve({ enabled: false })
    await flush()
    old.resolve({ enabled: true })
    await pending
    assert.equal(mounted.view.translateCfg.value.enabled, false)
    assert.equal(calls, 2)
  } finally { mounted.unmount() }
})

test('自动翻译失败可见错误与重试按钮，重试沿用 6 秒冷却', async () => {
  const time = clock()
  try {
    await runtime()
    const calls = []
    globalThis.sheetApi = {
      translateCfg: async () => ({ enabled: true, provider: 'mymemory', usage: { remaining: 1000 } }),
      translateTitle: async (...args) => { calls.push(args); throw new Error('翻译服务暂时不可用') },
    }
    const view = setupQuiet({ modelValue: false, number: 'RETRY-1', mid: '', seed: { title: 'RETRY-1 かなタイトル' } })
    await view.maybeAutoTranslate()
    assert.equal(view.zhText.value, '')
    assert.equal(view.zhErr.value, '翻译服务暂时不可用')
    let nodes = titleNodes(view)
    const error = nodes.find(n => n.type === 'p' && n.children?.includes(view.zhErr.value))
    assert.ok(error)
    assert.ok(!error.props?.class?.includes('sr-only'))
    const button = nodes.find(n => n.type === 'button' && n.children?.includes('重试翻译'))
    assert.ok(button)
    button.props.onClick()
    await flush()
    assert.equal(calls.length, 2)
    assert.deepEqual(calls[1].slice(1, 3), [true, true])
    assert.equal(view.retryCooling.value, true)
    nodes = titleNodes(view)
    assert.ok(nodes.some(n => n.type === 'button' && n.props?.disabled === true))
    view.onRetryClick()
    assert.equal(calls.length, 2)
    time.advance(5999)
    assert.equal(view.retryCooling.value, true)
    time.advance(1)
    view.onRetryClick()
    await flush()
    assert.equal(calls.length, 3)
    view.clearRetryCooldown()
    view.zhText.value = '已有中文'
    assert.ok(!titleNodes(view).some(n => n.type === 'button' && n.children?.includes('重试翻译')))
  } finally { time.restore() }
})

test('手动翻译保留缓存语义并使用同一冷却，忙碌时不可重复触发', async () => {
  const time = clock()
  try {
    await runtime()
    const pending = deferred()
    const calls = []
    globalThis.sheetApi = { translateTitle: (...args) => { calls.push(args); return pending.promise } }
    const view = setupQuiet({ modelValue: false, number: 'MANUAL-1', mid: '', seed: { title: 'MANUAL-1 かなタイトル' } })
    view.translateCfg.value = { enabled: false }
    const button = titleNodes(view).find(n => n.type === 'button' && n.children?.includes('译成中文'))
    button.props.onClick()
    button.props.onClick()
    assert.equal(calls.length, 1)
    assert.deepEqual(calls[0].slice(1, 3), [false, true])
    assert.equal(view.retryCooling.value, true)
    time.advance(6000)
    button.props.onClick()
    assert.equal(calls.length, 1)
    pending.resolve({ ok: false, zh: '' })
    await flush()
    assert.ok(titleNodes(view).some(n => n.type === 'button' && n.children?.includes('重试翻译')))
    view.clearRetryCooldown()
  } finally { time.restore() }
})

test('详情：拒答 title_zh 不阻断自动翻译，拒答响应保留原文并设错误', async () => {
  await runtime()
  const refusal = '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译'
  globalThis.sheetIsRefusal = (s) => String(s || '').includes('敏感内容') && String(s || '').includes('无法为您翻译')
  try {
    const calls = []
    globalThis.sheetApi = {
      translateCfg: async () => ({ enabled: true, provider: 'mymemory', usage: { remaining: 1000 } }),
      translateTitle: async (...args) => { calls.push(args); return { ok: true, zh: refusal } },
    }
    const view = setupQuiet({
      modelValue: false,
      number: 'REF-1',
      mid: '',
      seed: { title: 'REF-1 かなタイトル', title_zh: refusal },
    })
    assert.equal(String(view.title.value).includes('敏感内容'), false)
    await view.maybeAutoTranslate()
    assert.equal(calls.length, 1)
    assert.equal(view.zhText.value, '')
    assert.match(view.zhErr.value, /拦截/)
    assert.ok(String(view.displayTitle.value).includes('かなタイトル'))
    const nodes = titleNodes(view)
    assert.ok(nodes.some((n) => n.type === 'button' && n.children?.includes('重试翻译')))
  } finally {
    delete globalThis.sheetIsRefusal
  }
})
