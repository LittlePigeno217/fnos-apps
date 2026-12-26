import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, mkdtempSync, writeFileSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { pathToFileURL } from 'node:url'
import { parse, compileScript, compileTemplate } from '@vue/compiler-sfc'
import { build } from 'esbuild'

// 运行真实 DiscoverView setup；生命周期和其他面板隔离，无 DOM、无出站。
const { descriptor } = parse(readFileSync(new URL('../src/views/DiscoverView.vue', import.meta.url), 'utf8'))
const script = compileScript(descriptor, { id: 'catalog-fixture' })
const template = compileTemplate({ source: descriptor.template.content, filename: 'DiscoverView.vue', id: 'catalog-fixture', compilerOptions: { bindingMetadata: script.bindings } })
assert.deepEqual(template.errors, [])
const source = script.content + '\n' + template.code
const noop = '() => {}'
const modules = {
  '../api': 'export const api = new Proxy({}, { get:(_, key) => globalThis.catalogFixture.api[key] })',
  '../composables/riskState.js': 'import {reactive} from \"vue\"; export const riskState = reactive({blocked:false, mode:\"conservative\",queue_len:0,warmup:{},in_flight:false})',
  '../composables/riskPolicy.js': readFileSync(new URL('../src/composables/riskPolicy.js', import.meta.url), 'utf8'),
  '../composables/usePageVisibility.js': `export const usePageVisibility = ${noop}`,
  '../composables/mobileBack': `export const pushBackLayer = ${noop}; export const popBackLayer = ${noop}`,
  '../composables/tagIntent': 'import { ref } from "vue"; export const tagIntent = ref(null)',
  '../composables/posterBadges': 'export const posterBadgeItems = () => []; export const posterPromo = () => ""',
  '../composables/posterTitle': 'export const posterTitle = (m) => (m && (m.title_zh || m.title)) || ""',
  '../composables/stickyStuck': `export const syncStuckOnActivate = ${noop}; export const resolveStuckState = () => false`,
  '../composables/useLibraryBadges': `export const ensureNumbers = ${noop}`,
  '../store': `export const toast = ${noop}; export const store = new Proxy({}, { get:(_, k) => globalThis.catalogFixture.store[k] })`,
  '../dlState': 'import { ref } from "vue"; export const dlRevision = ref(0); export const dlDisabled = () => false',
}
const result = await build({
  stdin: { contents: source, resolveDir: new URL('../src/views', import.meta.url).pathname },
  bundle: true, format: 'esm', platform: 'node', write: false, logLevel: 'silent',
  plugins: [{name:'offline-view', setup(b) {
    b.onResolve({filter:/^vue$/}, () => ({path:new URL('../node_modules/vue/index.mjs', import.meta.url).pathname, external:true}))
    b.onResolve({filter:/^\.\.\//}, args => ({path:args.path, namespace:'fixture'}))
    b.onLoad({filter:/.*/, namespace:'fixture'}, args => ({contents: modules[args.path] || 'export default {}', loader:'js', resolveDir:new URL('..', import.meta.url).pathname}))
  }}],
})
const dir = mkdtempSync(tmpdir() + '/teaching-view-')
let Component, render, proxyRefs
try {
  writeFileSync(dir + '/view.mjs', result.outputFiles[0].text)
  const module = await import(pathToFileURL(dir + '/view.mjs'))
  Component = module.default
  render = module.render
  proxyRefs = (await import('vue')).proxyRefs
} finally { rmSync(dir, {recursive:true}) }
function setup(available, loggedIn = true) {
  const calls = []
  globalThis.catalogFixture = { api: {
    catalogCli: async () => { calls.push('tags-cli'); return {available, tags:[], reason_text: available ? '' : '分类快照缺失'} },
    tagsAnon: async () => { calls.push('tags-anon'); return {anonymous:true, zones:[{id:'censored'}], groups:[]} },
    discoverCli: async () => { calls.push('discover-cli'); return {movies:[{id:'account'}], page:1} },
    discoverAnon: async () => { calls.push('discover-anon'); return {movies:[{id:'anon'}], page:1} },
  }, store: { javdb: { auth: { ok: loggedIn } } } }
  const warn = console.warn
  console.warn = () => {} // 仅挂载生命周期无实例提示；setup 内异常仍然抛出。
  let view
  try { view = Component.setup({}, {expose(){}, emit(){}}) } finally { console.warn = warn }
  return {view, calls}
}
const settle = () => new Promise(resolve => setImmediate(resolve))
test('缺快照停在账号降级态，无列表请求、无自动匿名切换', async () => {
  const {view, calls} = setup(false)
  await view.ensure()
  await settle()
  assert.deepEqual(calls, ['tags-cli'])
  assert.equal(view.anonMode.value, false)
  assert.match(view.catalogError.value, /快照缺失/)
  await view.fetchPage('censored', 2, true)
  assert.deepEqual(calls, ['tags-cli'])
  view.setAnonMode(true)
  await settle()
  assert.equal(view.anonMode.value, true)
  assert.deepEqual(calls, ['tags-cli', 'tags-anon', 'discover-anon'])
  assert.equal(view.movies.value[0].id, 'anon')
})
test('账号分类只加载一次；翻页不拉标签，切轨清空旧数据与筛选', async () => {
  const {view, calls} = setup(true)
  await view.ensure()
  await settle()
  await view.fetchPage('censored', 2, true)
  assert.deepEqual(calls, ['tags-cli', 'discover-cli', 'discover-cli'])
  view.filters.value.tag = ['51']
  view.setAnonMode(true)
  assert.deepEqual(view.movies.value, [])
  assert.deepEqual(view.filters.value.tag, [])
  await settle()
  assert.equal(view.movies.value[0].id, 'anon')
  assert.notEqual(view.cacheKeyFor('censored'), 'account|censored|')
})

test('未登录时各分类独立判定需登录，锁定项不请求、不自动降级', async () => {
  const {view, calls} = setup(true, false)
  await view.ensure()
  await settle()
  assert.equal(view.loggedIn.value, false)
  assert.equal(view.lockedZone('censored'), false)
  assert.equal(view.lockedZone('western'), false)
  assert.equal(view.lockedZone('uncensored'), true)
  assert.equal(view.lockedZone('fc2'), true)
  assert.equal(view.lockedZone('anime'), true)
  assert.equal(view.lockedPeriod('latest'), false)
  assert.equal(view.lockedPeriod('day'), true)
  assert.equal(view.lockedFilters('censored', 'tag'), true)
  assert.equal(view.lockedFilters('censored', ''), false)
  const before = calls.length
  view.setKind('uncensored')
  view.setKind('anime')
  view.switchPeriod('week')
  view.openTagGroup('主題')
  view.setFilter('sort', 'hit')
  await view.doTagSearch('51')
  await view.fetchPage('uncensored', 1, false)
  await view.fetchPage('anime', 1, false)
  assert.equal(view.kind.value, 'censored')
  assert.equal(view.period.value, 'latest')
  assert.equal(view.anonMode.value, false)
  assert.deepEqual(calls.slice(before), [])
  // 未登录点主分类按钮仍可展开子分类浮层，并跟随按钮位置；点子分类才提示登录
  const ev = { currentTarget: { getBoundingClientRect: () => ({left: 120, top: 200, bottom: 230}) } }
  view.openTagGroup('基本', ev)
  assert.equal(view.catPopOpen.value, '基本')
  assert.match(view.catPopStyle.value.top, /px$/)
  await view.onCatPick({id: 'p', name: '可播放', group: '基本'})
  assert.equal(view.filters.value.main.length, 0)
  assert.deepEqual(calls.slice(before), [])
  // 有码基础列表仍可正常读取
  await view.fetchPage('censored', 2, true)
  assert.deepEqual(calls.slice(before), ['discover-cli'])
})

// 执行真实模板的 render，检查生成的按钮属性和文案，不用源码正则冒充组件验收。
function buttons(view) {
  const all = []
  const visit = vnode => {
    if (!vnode) return
    if (Array.isArray(vnode)) { vnode.forEach(visit); return }
    if (vnode.type === 'button') all.push(vnode)
    if (Array.isArray(vnode.children)) vnode.children.forEach(visit)
  }
  visit(render({}, [], {}, proxyRefs(view), {}, {}))
  return all.filter(button => button.props?.class === 'btn btn-ghost' && typeof button.props.onClick === 'function'
    && ['moreTag','loadMore'].includes(button.props.onClick.name))
}
test('真实发现和标签模板排队/预热/在途时禁用翻页，并直接显示原因', async () => {
  const {view,calls} = setup(true)
  await view.ensure()
  await settle()
  view.hasMore.value = true
  for(const state of [{queue_len:1},{warmup:{active:true}},{in_flight:true},{blocked:true,reason_text:'冷却中'}]) {
    Object.assign(view.riskState,{blocked:false,queue_len:0,warmup:{},in_flight:false},state)
    const list = buttons(view)
    assert.equal(list.length,1)
    assert.equal(list[0].props.disabled,true)
    assert.ok(list[0].props.title)
    assert.match(list[0].children,/排队|恢复|处理|冷却/)
    const before=calls.length
    view.loadMore()
    assert.equal(calls.length,before)
    view.activeTag.value='51'
    view.tagResults.value=[{id:'tag-fixture',number:'LOCAL-1'}]
    view.tagHasMore.value=true
    const tag=buttons(view)
    assert.equal(tag.length,1)
    assert.equal(tag[0].props.disabled,true)
    view.moreTag()
    assert.equal(calls.length,before)
    view.activeTag.value=''
  }
  Object.assign(view.riskState,{blocked:false,queue_len:0,warmup:{},in_flight:false})
  assert.equal(buttons(view)[0].props.disabled,false)
})

test('月份入口移除；方向仅最新发行排序下可用，切走排序清空方向', async () => {
  const source = readFileSync(new URL('../src/views/DiscoverView.vue', import.meta.url), 'utf8')
  assert.doesNotMatch(source, /FILTER_MONTHS/)
  assert.match(source, /v-if="filters\.sort === 'release'"/)
  const {view} = setup(true)
  await view.ensure()
  await settle()
  const prevDoc = globalThis.document
  globalThis.document = { querySelector: () => null }
  try {
    view.filters.value.year = '2025'
    view.onTagPick({id: '12', name: '12月', group: '月份'})
    assert.equal(view.filters.value.month, 0)
    assert.deepEqual(view.filters.value.tag, [])
    view.filters.value.order = 'asc'
    view.setSort('hit')
    assert.equal(view.filters.value.sort, 'hit')
    assert.equal(view.filters.value.order, '')
    view.filters.value.order = 'asc'
    view.setSort('release')
    assert.equal(view.filters.value.sort, 'release')
    assert.equal(view.filters.value.order, 'asc')
  } finally {
    if (prevDoc === undefined) delete globalThis.document
    else globalThis.document = prevDoc
  }
})
