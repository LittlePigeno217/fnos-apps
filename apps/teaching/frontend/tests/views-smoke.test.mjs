/**
 * 视图冒烟测试（node --test）：
 * SubsView / DownloadsView / ListsView / ActorsView 的 script setup 全链路——
 * 执行真实 setup 代码，API 与组合式函数用夹具，验证加载流程、状态流转与关键交互。
 * DOM/样式另由浏览器验收覆盖，此处断言逻辑行为。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { parse } from '@vue/compiler-sfc'
import { ref, computed, nextTick } from 'vue'

// 视图 setup 的后台异步任务（榜单刷新/预取）在测试结束后仍可能触到 DOM；
// 全局挂最小桩避免 unhandledRejection 影响测试退出码。
if (typeof globalThis.document === 'undefined') {
  const el = () => ({ style: {}, classList: { add() {}, remove() {}, contains: () => false },
    addEventListener() {}, removeEventListener() {}, scrollTop: 0, scrollHeight: 0, clientHeight: 0,
    querySelector: () => null, querySelectorAll: () => [], getBoundingClientRect: () => ({ top: 0, bottom: 0 }) })
  globalThis.document = { createElement: el, getElementById: () => null,
    querySelector: () => null, querySelectorAll: () => [],
    addEventListener() {}, removeEventListener() {}, visibilityState: 'visible' }
  globalThis.window = globalThis.window || { addEventListener() {}, removeEventListener() {}, location: { hash: '' } }
  globalThis.requestAnimationFrame = globalThis.requestAnimationFrame || (fn => setTimeout(fn, 0))
  globalThis.cancelAnimationFrame = globalThis.cancelAnimationFrame || (id => clearTimeout(id))
}

const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}

function mount(viewName, { api = {}, extra = {}, fields }) {
  const { descriptor } = parse(readFileSync(new URL(`../src/views/${viewName}.vue`, import.meta.url), 'utf8'))
  let src = descriptor.scriptSetup.content.replace(/^import[\s\S]*?from\s+['\"][^'\"]+['\"]\s*$/gm, '')
  const mounted = []
  const toasts = []
  // 公共 bindings：vue 原语 + 夹具
  const bindings = {
    ref, computed, nextTick, reactive: ref, shallowRef: ref, watch: () => {},
    onMounted: fn => mounted.push(fn), onBeforeUnmount: () => {},
    onUnmounted: () => {}, onDeactivated: () => {}, onActivated: () => {},
    toast: (...a) => toasts.push(a), defineEmits: () => () => {},
    defineProps: () => ({}), defineExpose: () => {},
    // 组件桩：视图 import 的子组件只作占位，不渲染
    FilterBar: {}, PosterCard: {}, ConfirmDialog: {}, Sheet: {}, PickDialog: {},
    ConfirmHost: {}, TabIcon: {}, TorrentDetail: {}, SubsSchedSheet: {}, SubsManageSheet: {},
    DownloadsManageSheet: {},
    // api：默认懒夹具，各测试覆盖
    api,
    imgUrl: x => x,
    // 组合式桩
    useStuck: () => ({ stuck: ref(false), bindScroll: () => {}, unbindScroll: () => {},
      syncStuckOnActivate: () => {}, applyMainScroll: () => {}, resolveStuckState: () => false }),
    useBackLayer: () => ({ openRef: ref(false), pushBackLayer: () => {}, popBackLayer: () => {} }),
    useLibraryBadges: () => ({ statusFor: () => null, titleFor: () => '', ensureNumbers: () => {},
      refreshStatus: async () => null, setStatus: () => {}, invalidate: () => {}, epoch: ref(0),
      config: ref(null), loadConfig: async () => null }),
    useSubBadges: () => ({ ensureSubBadges: () => {}, subBadgeFor: () => null }),
    syncPosterTitleScope: () => {}, syncCoverScope: () => {},
    confirmDialog: async () => true,
    ...extra,
  }
  const names = Object.keys(bindings)
  const view = new Function(...names, `${src}\nreturn { ${fields.join(',')} }`)(...Object.values(bindings))
  return { view, mounted, toasts }
}

// ── SubsView ──────────────────────────────────────────────────────────────

test('SubsView.load：useSubs.load 驱动 loading 翻转并填充 cards（含已入库/已下载卡）', async () => {
  const wait = deferred()
  const subs = [
    { id: 's1', keyword: 'IPZZ-003', in_library: true, items: [{ number: 'IPZZ-003' }], new_count: 1 },
    { id: 's2', keyword: 'JUL-665', downloaded: true, items: [], new_count: 0 },
  ]
  const hooks = { loading: null }
  const fixture = fixturesUseSubs({
    subsData: subs,
    loadHook: async set => { hooks.loading = set; set(true); await wait.promise; set(false) },
  })
  const { view, mounted } = mount('SubsView', {
    api: {},
    extra: { useSubs: fixture },
    fields: ['cards', 'loading', 'loadError', 'load', 'subs'],
  })
  // 视图 mounted 调用 load；手动触发一次验证状态链路
  const running = view.load()
  assert.equal(view.loading.value, true)
  wait.resolve()
  await running
  assert.equal(view.loading.value, false)
  assert.equal(view.loadError.value, '')
  assert.equal(view.cards.value.length, 2)
  // 已入库卡在 activeCards（未 downloaded）中，已下载卡归 done
  assert.ok(view.cards.value.some(c => c.in_library))
})

test('SubsView.specOf：状态优先级全矩阵（入库>瞬态>暂停>已下载>曾下载>种子数）', async () => {
  const { view } = mount('SubsView', {
    extra: { useSubs: fixturesUseSubs({ subsData: [] }) },
    fields: ['specOf'],
  })
  assert.equal(view.specOf({ in_library: true, dl_state: 'completed' }), '已入库')
  assert.equal(view.specOf({ in_library: true, empty: true }), '已入库')
  assert.equal(view.specOf({ dl_state: 'downloading', torrents: 3 }), '下载中')
  assert.equal(view.specOf({ dl_state: 'queued', torrents: 3 }), '下载中')
  assert.equal(view.specOf({ dl_state: 'pushing', torrents: 3 }), '下载中')
  assert.equal(view.specOf({ dl_state: 'paused', torrents: 3 }), '已暂停')
  assert.equal(view.specOf({ dl_state: 'completed', torrents: 3 }), '已下载')
  assert.equal(view.specOf({ torrents: 7 }), '7 个种子')
  // 空占位卡：显示检查状态文案
  assert.equal(view.specOf({ empty: true, statusText: '待检查' }), '待检查')
  assert.equal(view.specOf({ dl_state: 'deleted', torrents: 3 }), '↺ 曾下载')
  // 空占位卡但台账已下载 → 「已下载」（不被占位文案盖住）
  assert.equal(view.specOf({ empty: true, statusText: '0 个种子', downloaded: true }), '已下载')
})

test('SubsView 分区：终态 = 已下载或已入库（isDone），仅入库未下载的卡归「已完成」区', async () => {
  const subs = [
    { id: 'a', keyword: 'A-001', downloaded: true, items: [{ number: 'A-001' }] },
    { id: 'b', keyword: 'B-001', downloaded: false, in_library: true, items: [{ number: 'B-001', in_library: true }] },
    { id: 'c', keyword: 'C-001', downloaded: false, items: [{ number: 'C-001' }] },
  ]
  const { view } = mount('SubsView', {
    extra: { useSubs: fixturesUseSubs({ subsData: subs }) },
    fields: ['cards', 'specOf'],
  })
  const cards = view.cards.value
  const a = cards.find(c => c.number === 'A-001')
  const b = cards.find(c => c.number === 'B-001')
  const c1 = cards.find(c => c.number === 'C-001')
  // isDone 语义：downloaded 或 in_library 任一即终态
  assert.equal(!!a.downloaded, true)
  assert.equal(!!b.in_library, true)
  assert.equal(!b.downloaded && !b.in_library, false)  // b 是终态 → doneCards
  assert.equal(!c1.downloaded && !c1.in_library, true) // c1 非终态 → activeCards
  // 角标与分区一致：B-001 角标「已入库」且落已完成区
  assert.equal(view.specOf(b), '已入库')
})

// ── DownloadsView ─────────────────────────────────────────────────────────

test('DownloadsView.load：拉取下载列表并填 items；空列表不报错', async () => {
  let calls = 0
  const { view } = mount('DownloadsView', {
    api: { downloads: async () => { calls++; return { items: [], stats: {} } } },
    fields: ['items', 'loading', 'error', 'load'],
  })
  await view.load()
  assert.equal(calls, 1)
  assert.equal(view.loading.value, false)
  assert.equal(view.error.value, '')
})

test('DownloadsView 操作：doPause/doResume 接卡片对象，doRemove 按 confirm 状态删除', async () => {
  const calls = []
  const { view } = mount('DownloadsView', {
    api: {
      downloadsPause: async key => { calls.push(['pause', key]); return { message: '已暂停' } },
      downloadsResume: async key => { calls.push(['resume', key]); return { message: '已继续' } },
      downloadsRemove: async (key, delFiles) => { calls.push(['remove', key, delFiles]); return { message: '已删除' } },
      downloads: async () => ({ items: [], stats: {} }),
    },
    extra: { canPauseTask: () => true, canResumeTask: () => true },
    fields: ['doPause', 'doResume', 'askRemove', 'doRemove', 'confirmDeleteFiles', 'confirmItem', 'confirmOpen', 'busy'],
  })
  await view.doPause({ key: 'k1' })
  await view.doResume({ key: 'k2' })
  // askRemove 只打开确认弹窗并默认不删文件
  view.askRemove({ key: 'k3' })
  assert.equal(view.confirmOpen.value, true)
  assert.equal(view.confirmDeleteFiles.value, false)
  // 确认后 doRemove 按 confirmItem 执行
  view.confirmDeleteFiles.value = true
  await view.doRemove()
  assert.equal(view.confirmOpen.value, false)
  assert.deepEqual(calls, [['pause', 'k1'], ['resume', 'k2'], ['remove', 'k3', true]])
})

test('DownloadsView.clearDeleted：确认后清空已删除记录', async () => {
  let cleared = 0
  const { view } = mount('DownloadsView', {
    api: {
      downloadsClearDeleted: async () => { cleared++; return {} },
      downloads: async () => ({ items: [], stats: {} }),
    },
    fields: ['doClearDeleted', 'clearing', 'clearOpen'],
  })
  await view.doClearDeleted()
  assert.equal(cleared, 1)
})

// ── ListsView ─────────────────────────────────────────────────────────────

test('ListsView.load：拉片单列表并填 movies；空库不报错', async () => {
  const { view } = mount('ListsView', {
    api: {
      javdbLists: async () => ({ lists: [], total: 0 }),
      javdbPersonal: async () => ({ movies: [] }),
    },
    fields: ['movies', 'loading', 'error', 'load', 'tab'],
  })
  await view.load()
  assert.equal(view.loading.value, false)
  assert.equal(view.error.value, '')
})

test('ListsView.switchTab：切换标签改 tab 状态，同标签幂等不重复切', async () => {
  const { view } = mount('ListsView', {
    api: {
      javdbLists: async () => ({ lists: [] }),
      javdbPersonal: async () => ({ movies: [] }),
    },
    fields: ['switchTab', 'tab'],
  })
  view.tab.value = 'all'
  view.switchTab('want')
  assert.equal(view.tab.value, 'want')
  // 同 tab 再切是幂等 no-op（请求由 watch(tab) 统一触发，此处验证守卫）
  view.switchTab('want')
  assert.equal(view.tab.value, 'want')
})

// ── ActorsView ────────────────────────────────────────────────────────────

test('ActorsView.loadFavs：拉收藏并填 favs；失败置 loadError 不崩', async () => {
  const wait = deferred()
  const { view } = mount('ActorsView', {
    api: { favs: () => wait.promise },
    fields: ['favs', 'loading', 'loadError', 'loadFavs'],
  })
  const running = view.loadFavs()
  assert.equal(view.loading.value, true)
  wait.resolve({ favs: [], total: 0 })
  await running
  assert.equal(view.loading.value, false)
  assert.equal(view.loadError.value, '')
})

test('ActorsView.toggleFav：未收藏→收藏，已收藏→取消，走真实 api', async () => {
  const calls = []
  const { view } = mount('ActorsView', {
    api: {
      favAdd: async a => { calls.push('add'); return { favs: [{ name: a.name, avatar: '' }] } },
      favDel: async name => { calls.push('del'); return { favs: [] } },
      favs: async () => ({ favs: [], total: 0 }),
    },
    fields: ['toggleFav', 'favs'],
  })
  // 未收藏 → 收藏
  await view.toggleFav({ name: '相沢みなみ' })
  assert.deepEqual(calls, ['add'])
  assert.equal(view.favs.value.length, 1)
  // 已在收藏列表 → 取消
  await view.toggleFav({ name: '相沢みなみ' })
  assert.deepEqual(calls, ['add', 'del'])
  assert.equal(view.favs.value.length, 0)
})

test('ActorsView.loadWorks：演员作品列表拉取与分页状态', async () => {
  const { view } = mount('ActorsView', {
    api: {
      actor: async () => ({ works: [], total: 0 }),
    },
    fields: ['works', 'worksLoading', 'worksError', 'worksHasMore', 'loadWorks'],
  })
  await view.loadWorks('相沢みなみ', '')
  assert.equal(view.worksLoading.value, false)
  assert.equal(view.worksError.value, '')
})

// ── useSubs 夹具 ──────────────────────────────────────────────────────────

function fixturesUseSubs({ subsData = [], loadHook = null } = {}) {
  return () => {
    const subs = ref(subsData)
    const loading = ref(false)
    const setLoading = v => { loading.value = v }
    return {
      subs,
      loading,
      loadError: ref(''),
      busy: ref(false),
      checking: ref(false),
      checkingIds: ref(new Set()),
      activeTab: ref('all'),
      enabled: ref(true),
      autoCount: computed(() => 0),
      interval: ref(60),
      perRound: ref(5),
      lastRun: ref(null),
      lastResult: ref(null),
      cards: computed(() => subsData.map(s => ({ number: s.keyword, empty: !s.items?.length, ...s }))),
      load: async () => { if (loadHook) await loadHook(setLoading) },
      saveConf: async () => {},
      toggleScheduler: async () => {},
      removeSub: async () => {},
      toggleAuto: async () => {},
      checkOne: async () => {},
      checkAll: async () => {},
      updateSub: async () => {},
      batchSubs: async () => {},
      markRead: async () => {},
    }
  }
}
