import test from 'node:test'
import assert from 'node:assert/strict'
import { build } from 'esbuild'
import { readFileSync } from 'node:fs'

// posterTitle 的 localStorage 键（与源码保持同口径）
// 与源码 String.fromCharCode(116,101,97,99,104,105,110,103) + '.posterZh.v1' 一致
const STORAGE_KEY =
  String.fromCharCode(116, 101, 97, 99, 104, 105, 110, 103) + '.posterZh.v1'

let calls
let batchResults
let cfgOverride
let requestItems
let singleResult
const fakeApi = {
  translateCfg: async () => cfgOverride || ({
    enabled: true,
    provider: 'mymemory',
    usage: { remaining: 1000 },
  }),
  translateTitle: async (text, noCache, force, number, field, cacheOnly) => {
    calls.push(['single', text, number, field, cacheOnly])
    if (singleResult) return singleResult(text, number, field, cacheOnly)
    return { ok: true, zh: `译文:${number || '无番号'}` }
  },
  translateBatch: async (items) => {
    requestItems.push(items)
    calls.push(['batch', items.map((it) => `${it.number || ''}|${it.field}`)])
    if (!batchResults) {
      return { results: items.map((it) => ({ ok: true, zh: `译文:${it.number || it.text}` })) }
    }
    return batchResults(items)
  },
}
globalThis.fakeApi = fakeApi

const built = await build({
  stdin: { contents: `export * from './src/composables/posterTitle.js';`, resolveDir: process.cwd() },
  bundle: true,
  write: false,
  format: 'esm',
  platform: 'node',
  plugins: [
    {
      name: 'poster-title-fixture',
      setup(builder) {
        builder.onResolve({ filter: /^vue$/ }, () => ({
          path: new URL('../node_modules/@vue/runtime-core/index.js', import.meta.url).href,
          external: true,
        }))
        builder.onResolve({ filter: /\/api$/ }, () => ({ path: 'fake-api', namespace: 'fixture' }))
        builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({
          contents: `const f = globalThis.fakeApi; export const api = f; export const imgUrl = (p) => p;`,
          loader: 'js',
        }))
      },
    },
  ],
})

// 每个用例拿一个全新的模块实例（zhCache / seen / inFlight 都是模块级状态）
let nonce = 0
async function freshModule(preload, values = new Map()) {
  cfgOverride = null
  requestItems = []
  singleResult = null
  if (preload) values.set(preload.key, JSON.stringify(preload.value))
  globalThis.localStorage = {
    getItem: (k) => values.get(k) ?? null,
    setItem: (k, v) => values.set(k, String(v)),
    removeItem: (k) => values.delete(k),
  }
  const events = new Map()
  globalThis.window = { addEventListener: (name, cb) => events.set(name, cb) }
  globalThis.document = { visibilityState: 'visible', addEventListener: (name, cb) => events.set(name, cb) }
  // 每次重建 blob 模块，得到全新的模块级状态（zhCache / seen / inFlight / queue）
  const result = await build({
    stdin: {
      // 加 nonce（必须是真实语句，注释会被 esbuild 删掉）：bundle 文本变化 →
      // data: URL 不同 → Node 不会复用上一个用例缓存的模块实例
      contents: `export const __nonce = ${++nonce};\nexport * from './src/composables/posterTitle.js';`,
      resolveDir: process.cwd(),
    },
    bundle: true,
    write: false,
    format: 'esm',
    platform: 'node',
    plugins: [
      {
        name: 'poster-title-fixture',
        setup(builder) {
          builder.onResolve({ filter: /^vue$/ }, () => ({
            path: new URL('../node_modules/@vue/runtime-core/index.js', import.meta.url).href,
            external: true,
          }))
          builder.onResolve({ filter: /\/api$/ }, () => ({ path: 'fake-api', namespace: 'fixture' }))
          builder.onLoad({ filter: /.*/, namespace: 'fixture' }, () => ({
            contents: `const f = globalThis.fakeApi; export const api = f; export const imgUrl = (p) => p;`,
            loader: 'js',
          }))
        },
      },
    ],
  })
  const mod = await import(
    'data:text/javascript;base64,' +
      Buffer.from(result.outputFiles[0].text).toString('base64')
  )
  return { mod, storage: values, events }
}

const flush = async () => {
  for (let i = 0; i < 30; i++) await Promise.resolve()
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

const item = (number, text, extra = {}) => ({
  number,
  title: `${number} ${text}`,
  ...extra,
})

test('L1 缓存键用番号身份键 n:番号:title，不再按原文', async () => {
  const { mod, storage } = await freshModule()
  calls = []
  batchResults = null
  await mod.ensurePosterTitles([item('SSIS-334', '日本語タイトル')])
  await flush()
  assert.ok(calls.some((c) => c[0] === 'batch'), '应走批量接口')
  // 成功后同步落盘，不等待计时器
  const cached = JSON.parse(storage.get(STORAGE_KEY))
  assert.ok(cached['n:SSIS334:title'], '身份键应写入 L1 缓存')
  assert.equal(mod.getCachedTitle('随便什么原文', 'ssis.334', 'title'), '译文:SSIS334')
})

test('同一番号两条不同原文只发一次批量请求（按身份键去重）', async () => {
  const { mod } = await freshModule()
  calls = []
  batchResults = null
  await mod.ensurePosterTitles([
    item('MIDV-001', '第一種原文タイトル'),
    { number: 'MIDV-001', title: 'MIDV-001 別形タイトル', description: 'MIDV-001 | 4k | 01:02:03' },
  ])
  await flush()
  const batches = calls.filter((c) => c[0] === 'batch')
  assert.equal(batches.length, 1)
  assert.equal(batches[0][1].length, 1, '同番号去重后批量里只应有 1 条')
})

test('L1 命中时零请求：不发 cfg、不发批量、不发单条', async () => {
  const { mod } = await freshModule()
  calls = []
  batchResults = null
  mod.setCachedTitle('任意原文', '已缓存译文', 'ABP-100', 'title')
  await mod.ensurePosterTitles([item('ABP-100', '日本語タイトル')])
  await flush()
  assert.equal(calls.length, 0, '缓存命中不应发出任何请求')
})

test('旧 num|番号 键兼容读取并回填新身份键', async () => {
  const { mod, storage } = await freshModule({
    key: STORAGE_KEY,
    value: { 'num|MIDV-900': '旧版缓存译文' },
  })
  const zh = mod.posterTitle(item('MIDV-900', '日本語タイトル'))
  assert.equal(zh, '旧版缓存译文')
  const cached = JSON.parse(storage.get(STORAGE_KEY))
  assert.equal(cached['n:MIDV900:title'], '旧版缓存译文', '应回填新身份键')
})

test('同番号广场描述与片名分用 plot/title，不串译文', async () => {
  const { mod } = await freshModule()
  calls = []
  batchResults = null
  // 发现页条目：描述形态（description 当标题源）
  const discoverItem = {
    number: 'FC2-PPV-5009288',
    title: 'FC2-PPV-5009288 元タイトル',
    description: 'FC2-PPV-5009288 種の説明文',
  }
  // 广场页条目：只有 title 形态，base 不同但番号相同
  const squareItem = { number: 'fc2ppv5009288', title: 'FC2-PPV-5009288 元タイトル' }
  await mod.ensurePosterTitles([discoverItem])
  await flush()
  await mod.ensurePosterTitles([squareItem])
  await flush()
  const batches = calls.filter((c) => c[0] === 'batch')
  assert.equal(batches.length, 2, '描述和片名是不同字段，分别翻一次')
  assert.deepEqual(requestItems.map((items) => items[0].field), ['plot', 'title'])
  assert.equal(mod.posterTitle(squareItem), '译文:FC2PPV5009288')
})

test('syncPosterTitleScope 按身份键保留队列任务', async () => {
  const { mod } = await freshModule()
  calls = []
  // 前 2 条卡在在途、后 2 条留在排队区，才能观察到队列过滤
  let release
  const gate = new Promise((r) => { release = r })
  const realBatch = fakeApi.translateBatch
  const realTitle = fakeApi.translateTitle
  fakeApi.translateBatch = undefined
  fakeApi.translateTitle = async (text, noCache, force, number, field) => {
    calls.push(['single', text, number, field])
    await gate
    return { ok: true, zh: `译文:${number}` }
  }
  try {
    const inList = [item('SSIS-777', 'リスト内タイトル'), item('SSIS-778', 'リスト内タイトル二')]
    const outList = [item('SSIS-888', 'リスト外タイトル'), item('SSIS-889', 'リスト外タイトル二')]
    const p = mod.ensurePosterTitles([...inList, ...outList])
    await flush() // 等 cfg 就绪并把任务入队
    // 队列已入队但还没跑完时同步范围：只保留列表内的番号
    mod.syncPosterTitleScope(inList)
    release()
    await p
    await flush()
    const singles = calls.filter((c) => c[0] === 'single')
    assert.ok(singles.some((c) => c[2] === 'SSIS777'), '列表内的任务应保留')
    assert.ok(!singles.some((c) => c[2] === 'SSIS888'), '列表外的任务应被取消')
  } finally {
    fakeApi.translateBatch = realBatch
    fakeApi.translateTitle = realTitle
  }
})


for (const cfg of [
  { enabled: false },
  { enabled: true, provider: 'mymemory', usage: { exhausted: true } },
  { enabled: true, provider: 'mymemory', usage: { remaining: 0 } },
]) {
  test(`未就绪补后端缓存且重复进入不再请求：${JSON.stringify(cfg)}`, async () => {
    const { mod } = await freshModule()
    cfgOverride = cfg
    calls = []
    batchResults = null
    const card = item('P0-101', 'かなタイトル')
    await mod.ensurePosterTitles([card])
    assert.equal(requestItems.length, 1)
    assert.ok(requestItems[0].every((it) => it.cache_only === true))
    assert.equal(mod.posterTitle(card), '译文:P0101')
    await mod.ensurePosterTitles([card])
    assert.equal(requestItems.length, 1)
  })
}

test('cache_only miss/异常短 TTL 去抖，配置变更后正常翻译不受失败计数阻止', async () => {
  const { mod, events } = await freshModule()
  cfgOverride = { enabled: false }
  calls = []
  batchResults = async (items) => ({ results: items.map(() => ({ ok: false, error: '额度上限' })) })
  const card = item('P0-102', 'かなタイトル')
  await mod.ensurePosterTitles([card])
  await mod.ensurePosterTitles([card])
  assert.equal(requestItems.length, 1)
  cfgOverride = { enabled: true, provider: 'mymemory' }
  batchResults = null
  events.get('teaching:translate-cfg-changed')()
  await mod.ensurePosterTitles([card])
  assert.equal(requestItems.length, 2)
  assert.equal(requestItems[1][0].cache_only, undefined)
  assert.equal(mod.posterTitle(card), '译文:P0102')
})

test('cache_only 并发合并，批量异常回退单条仍传第六参数', async () => {
  const { mod } = await freshModule()
  cfgOverride = { enabled: false }
  calls = []
  batchResults = async () => { throw new Error('网络失败') }
  singleResult = () => ({ ok: false })
  const card = item('P0-103', 'かなタイトル')
  await Promise.all([mod.ensurePosterTitles([card]), mod.ensurePosterTitles([card])])
  assert.equal(requestItems.length, 1)
  assert.equal(calls.filter((c) => c[0] === 'single').length, 1)
  assert.equal(calls.find((c) => c[0] === 'single')[4], true)
  assert.equal(mod.getCachedTitle('かなタイトル', 'P0-103'), '')
})

test('翻译后立即刷新零请求，同号仅存一键，pagehide/hidden 兜底刷盘', async () => {
  const first = await freshModule()
  calls = []
  batchResults = null
  const card = item('P0-104', 'かなタイトル')
  await first.mod.ensurePosterTitles([card])
  const persisted = JSON.parse(first.storage.get(STORAGE_KEY))
  assert.deepEqual(Object.keys(persisted), ['n:P0104:title'])
  first.events.get('pagehide')()
  globalThis.document.visibilityState = 'hidden'
  first.events.get('visibilitychange')()
  const second = await freshModule(null, first.storage)
  calls = []
  await second.mod.ensurePosterTitles([card])
  assert.equal(calls.length, 0)
  assert.equal(second.mod.posterTitle(card), '译文:P0104')
})

test('LRU 超过 4000 条保留最近访问，存储失败不阻止展示', async () => {
  const entries = Object.fromEntries(Array.from({ length: 4000 }, (_, i) => [`n:LRU${i}:title`, `中文${i}`]))
  const { mod, storage } = await freshModule({ key: STORAGE_KEY, value: entries })
  assert.equal(mod.getCachedTitle('かな', 'LRU0'), '中文0')
  mod.setCachedTitle('かな', '新增中文', 'LRU4000')
  const persisted = JSON.parse(storage.get(STORAGE_KEY))
  assert.equal(Object.keys(persisted).length, 4000)
  assert.equal(persisted['n:LRU0:title'], '中文0')
  assert.equal(persisted['n:LRU1:title'], undefined)
  globalThis.localStorage.setItem = () => { throw new Error('quota') }
  mod.setCachedTitle('かな', '仍然显示中文', 'LRU4001')
  assert.equal(mod.getCachedTitle('かな', 'LRU4001'), '仍然显示中文')
})


test('PtSquare best.description 用 plot，has_number=false 不生成伪番号键', async () => {
  const { mod } = await freshModule()
  const group = { number: 'SSIS-334', best: { description: '種の説明' } }
  assert.deepEqual(mod.posterIdentity(group), { key: 'n:SSIS334:plot', base: '種の説明', number: 'SSIS334', field: 'plot' })
  mod.setCachedTitle('かな片名', '真正片名', 'SSIS-334', 'title')
  mod.setCachedTitle('種の説明', '种子说明', 'SSIS-334', 'plot')
  assert.equal(mod.posterTitle(group), '种子说明')
  assert.equal(mod.getCachedTitle('かな片名', 'SSIS-334', 'title'), '真正片名')
  const noNumber = { has_number: false, number: 'かなtitle40', title: 'SSIS-334 かな合集' }
  assert.equal(mod.posterIdentity(noNumber).number, '')
  assert.ok(!mod.posterIdentity(noNumber).key.startsWith('n:'))
  assert.equal(mod.itemNumber(noNumber), '')
})

test('正常失败有上限退避，到期恢复；额度失败不耗三次计数且快照到期恢复', async () => {
  const { mod } = await freshModule()
  calls = []
  const oldNow = Date.now
  let now = oldNow()
  Date.now = () => now
  try {
    let error = '普通网络错误'
    batchResults = async () => ({ results: [{ ok: false, error }] })
    const card = item('RETRY-1', 'かなタイトル')
    for (let i = 0; i < 3; i++) {
      await mod.ensurePosterTitles([card])
      now += (i + 1) * 30000
    }
    await mod.ensurePosterTitles([card])
    assert.equal(requestItems.length, 3)
    now += 5 * 60000
    batchResults = null
    await mod.ensurePosterTitles([card])
    assert.equal(mod.posterTitle(card), '译文:RETRY1')
    const quotaCard = item('QUOTA-1', 'かなタイトル')
    error = 'quota exceeded'
    batchResults = async () => ({ results: [{ ok: false, error }] })
    await mod.ensurePosterTitles([quotaCard])
    now += 31000
    batchResults = null
    await mod.ensurePosterTitles([quotaCard])
    assert.equal(mod.posterTitle(quotaCard), '译文:QUOTA1')
  } finally { Date.now = oldNow }
})


test('共享期望表：前后端归一化与番号提取一致', async () => {
  const { mod } = await freshModule()
  const fixtures = JSON.parse(readFileSync(new URL('./helpers/translation-source-fixtures.json', import.meta.url)))
  for (const [raw, clean, number] of fixtures) {
    assert.equal(mod.normalizeTranslateSource(raw), clean, raw)
    assert.equal(mod.extractNumber(raw), number, raw)
  }
})

test('列表 hydration 中文时冷 L1 零 cfg/batch/title 请求', async () => {
  const { mod } = await freshModule()
  calls = []
  let cfgCalls = 0
  const real = fakeApi.translateCfg
  fakeApi.translateCfg = async () => { cfgCalls++; return { enabled: false } }
  try {
    const card = item('HYDRATE-1', 'かなタイトル', { title_zh: '后端中文标题', title_ja: 'かなタイトル' })
    assert.equal(mod.posterTitle(card), '后端中文标题')
    await mod.ensurePosterTitles([card])
    assert.equal(calls.length, 0)
    assert.equal(cfgCalls, 0)
  } finally { fakeApi.translateCfg = real }
})

test('翻译和刮削设置文案随行为同步，刮削关闭语义不变', async () => {
  const translation = readFileSync(new URL('../src/settings/TranslatePanel.vue', import.meta.url), 'utf8')
  const scrape = readFileSync(new URL('../src/settings/ScrapePanel.vue', import.meta.url), 'utf8')
  const detail = readFileSync(new URL('../src/components/DetailSheet.vue', import.meta.url), 'utf8')
  assert.ok(translation.includes('关闭后不再自动翻译，已经翻好的中文标题仍会显示'))
  assert.ok(translation.includes('自动把列表和详情里的日文原名译成中文，同一番号只翻一次，换入口也复用译文。'))
  assert.ok(scrape.includes('写进 NFO 和文件名；翻过的直接复用；番号不翻。'))
  assert.ok(scrape.includes('刮削翻译已关闭，NFO 和文件名都用原文。'))
  assert.ok(detail.includes('!formattedZh && !formattedCachedZh'))
  assert.ok(detail.includes('@click="onRetryClick(false)"'))
})


test('App.openDetail 复用 hasKana，保留中文标点并拒绝真正假名', async () => {
  const app = readFileSync(new URL('../src/App.vue', import.meta.url), 'utf8')
  const start = app.indexOf('function openDetail(movie)')
  const end = app.indexOf('\n/*', start)
  const detailMovie = { value: null }
  const detailOpen = { value: false }
  const { mod: { hasKana, isRefusalTitle } } = await freshModule()
  assert.match(app, /import\s*\{\s*hasKana\s*,\s*isRefusalTitle\s*\}\s*from\s*['"]\.\/composables\/posterTitle(?:\.js)?['"]/)
  const open = new Function('detailMovie', 'detailOpen', 'hasKana', 'isRefusalTitle', app.slice(start, end) + '; return openDetail')(detailMovie, detailOpen, hasKana, isRefusalTitle)
  open({ number: 'APP-1', title: 'かな原文', title_zh: '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译' })
  assert.equal(detailMovie.value.seed.title_zh, undefined)
  assert.equal(detailMovie.value.seed.title, 'かな原文')
  open({ number: 'APP-1', title: 'かな原文', title_zh: '中文标题' })
  assert.equal(detailMovie.value.seed.title_zh, '中文标题')
  for (const title_zh of ['中文・标题', '中文ー标题', '・', 'ー']) {
    assert.equal(hasKana(title_zh), false)
    open({ number: 'APP-1', title_zh })
    assert.equal(detailMovie.value.seed.title_zh, title_zh)
  }
  for (const title_zh of ['かな标题', 'カナ标题']) {
    assert.equal(hasKana(title_zh), true)
    open({ number: 'APP-1', title: '原文', title_zh })
    assert.equal(detailMovie.value.seed.title_zh, undefined)
  }
  assert.equal(detailOpen.value, true)
})

test('isRefusalTitle 正反样例与后端同口径', async () => {
  const { mod: { isRefusalTitle } } = await freshModule()
  const positives = [
    '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译',
    '很抱歉，我无法为您翻译该内容',
    '您的内容违反了平台政策规定',
    "I'm sorry, I can't translate this content because of policy.",
    'I cannot assist with this request',
    '申し訳ありませんが、この内容は翻訳できません。',
    'センシティブな内容はお答えできません',
    'PLEASE SELECT TWO DISTINCT LANGUAGES',
    'NO QUERY SPECIFIED',
  ]
  for (const s of positives) assert.equal(isRefusalTitle(s), true, s)
  const normals = ['无法抗拒的诱惑', '敏感な彼女', '抱歉，我爱你', 'SSIS-334 新人NO.1STYLE', '中文・标题', '']
  for (const s of normals) assert.equal(isRefusalTitle(s), false, s)
})

test('posterTitle / posterTitleInfo 忽略拒答 title_zh 并回落原文', async () => {
  const { mod } = await freshModule()
  calls = []
  const card = item('SSIS-334', '日本語タイトル', { title_zh: '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译' })
  const base = mod.posterTitleBase(card)
  assert.ok(base.includes('日本語タイトル'))
  assert.equal(mod.isRefusalTitle(base), false)
  assert.ok(mod.posterTitle(card).includes('日本語タイトル'))
  assert.equal(mod.isRefusalTitle(mod.posterTitle(card)), false)
})

test('setCachedTitle / getCachedTitle 拒绝拒答文本', async () => {
  const { mod } = await freshModule()
  const refusal = '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译'
  mod.setCachedTitle('SSIS-334 日本語タイトル', refusal, 'SSIS-334', 'title')
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '')
  mod.setCachedTitle('SSIS-334 日本語タイトル', '正常译文', 'SSIS-334', 'title')
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '正常译文')
})

test('L1 localStorage 旧拒答值加载时被过滤并回写清理', async () => {
  const refusal = '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译'
  const { mod, storage } = await freshModule({
    key: STORAGE_KEY,
    value: { 'n:SSIS334:title': refusal, 'n:ABC123:title': '正常旧译文' },
  })
  const card = item('SSIS-334', '日本語タイトル')
  assert.ok(mod.posterTitle(card).includes('日本語タイトル'))
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '')
  assert.equal(mod.getCachedTitle('任意原文', 'ABC-123', 'title'), '正常旧译文')
  const persisted = JSON.parse(storage.get(STORAGE_KEY))
  assert.equal(persisted['n:SSIS334:title'], undefined)
  assert.equal(persisted['n:ABC123:title'], '正常旧译文')
})

test('storage 事件合并远端 L1 时跳过拒答值', async () => {
  const { mod, events } = await freshModule()
  const refusal = '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译'
  events.get('storage')({
    key: STORAGE_KEY,
    newValue: JSON.stringify({ 'n:SSIS334:title': refusal, 'n:ABC123:title': '远端正常译文' }),
  })
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '')
  assert.equal(mod.getCachedTitle('任意原文', 'ABC-123', 'title'), '远端正常译文')
})

test('上游返回拒答时视作失败：不写 L1、不展示拒答', async () => {
  const refusal = '抱歉，系统检测到您当前输入的信息存在敏感内容，无法为您翻译'
  const { mod, storage } = await freshModule()
  calls = []
  batchResults = (items) => items.map(() => ({ ok: true, zh: refusal }))
  singleResult = () => ({ ok: true, zh: refusal })
  const card = item('SSIS-334', '日本語タイトル')
  await mod.ensurePosterTitles([card])
  await flush()
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '')
  assert.equal(mod.getCachedTitle('SSIS-334 日本語タイトル', 'SSIS-334', 'title'), '')
  assert.ok(mod.posterTitle(card).includes('日本語タイトル'))
  const rawStore = storage.get(STORAGE_KEY) || '{}'
  assert.equal(rawStore.includes('敏感内容'), false)
})

test('种子发布名不是片名：isReleaseName 正反例 + posterTitle 不返回发布名', async () => {
  const { mod } = await freshModule()
  assert.equal(mod.isReleaseName('JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam'), true)
  assert.equal(mod.isReleaseName('SSIS-334 2024 4K WEBRip x264 AAC'), true)
  assert.equal(mod.isReleaseName('IPZZ-003 1080p BDRip MTeam'), true)
  assert.equal(mod.isReleaseName(''), true)
  assert.equal(mod.isReleaseName('城镇露营NTR 妻子在帐篷里被多次中出 三尾惠'), false)
  assert.equal(mod.isReleaseName('町内キャンプNTR テント内で中出しされた妻 三尾めぐ'), false)
  assert.equal(mod.isReleaseName('无法抗拒的诱惑'), false)
  const seed = { number: 'JUL-665', title: 'JUL-665 2022 1080p DMM WEB-DL AAC2.0 H.264-MTeam' }
  assert.equal(mod.posterTitle(seed), '')
  assert.equal(mod.posterTitle({ ...seed, title_zh: '城镇露营NTR 妻子在帐篷里被多次中出 三尾惠' }),
    '城镇露营NTR 妻子在帐篷里被多次中出 三尾惠')
})
