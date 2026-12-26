import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { build } from 'esbuild'
import { storage } from './helpers/audit-runtime.mjs'

const root = new URL('..', import.meta.url).pathname
const keysSource = readFileSync(root + 'src/composables/storageKeys.js', 'utf8')
const pageKey = keysSource.match(/export const PAGE_KEY = '([^']+)'/)[1]
const built = await build({
  stdin: { contents: 'export * from "./src/api.js";', resolveDir: root },
  bundle: true, format: 'esm', platform: 'node', write: false, logLevel: 'silent',
  plugins: [{ name: 'api-runtime', setup(b) {
    b.onResolve({ filter: /^vue$/ }, () => ({ path: new URL('../node_modules/@vue/runtime-core/index.js', import.meta.url).href, external: true }))
  } }],
})
let nonce = 0
async function freshApi(local = storage()) {
  globalThis.localStorage = local
  globalThis.document = { visibilityState: 'visible' }
  const code = built.outputFiles[0].text + `\nexport const nonce = ${++nonce};`
  return import('data:text/javascript;base64,' + Buffer.from(code).toString('base64'))
}
const response = (status, data = {}) => ({ status, text: async () => JSON.stringify({ success: status === 200, data }) })
function preload(local, age = 0) {
  const key = '/discover' + JSON.stringify({ kind: 'censored', page: 1, priority: 'discover' })
  local.setItem(pageKey, JSON.stringify([[key, { at: Date.now() - age, data: { movies: ['旧账号页面'] } }]]))
}

for (const status of [401, 403]) {
  for (const age of [0, 31 * 60000]) {
    test(`${status} 不使用${age ? '过期' : '新鲜'}页面缓存并清空缓存（401 才触发会话失效）`, async () => {
      const local = storage()
      preload(local, age)
      const mod = await freshApi(local)
      let fetched = 0
      let unauthorized = 0
      mod.setUnauthorizedHandler(() => unauthorized++)
      mod.setToken('TOKEN')
      globalThis.fetch = async () => { fetched++; return response(status) }
      await assert.rejects(mod.api.discover(), error => error instanceof mod.ApiError && error.status === status)
      assert.equal(fetched, 1)
      assert.equal(unauthorized, status === 401 ? 1 : 0)
      assert.equal(mod.getToken(), status === 401 ? '' : 'TOKEN')
      assert.equal(local.getItem(pageKey), null)
    })
  }
}

test('403 返回后端错误文案且不触发会话失效提示', async () => {
  const local = storage()
  const mod = await freshApi(local)
  let unauthorized = 0
  mod.setUnauthorizedHandler(() => unauthorized++)
  mod.setToken('TOKEN')
  globalThis.fetch = async () => ({
    status: 403,
    text: async () => JSON.stringify({ ok: false, error: { code: 'cross_site_forbidden', message: '跨站请求被拒绝' } }),
  })
  await assert.rejects(mod.api.discover(), error =>
    error instanceof mod.ApiError && error.status === 403 &&
    error.code === 'cross_site_forbidden' && error.message === '跨站请求被拒绝')
  assert.equal(unauthorized, 0)
  assert.equal(mod.getToken(), 'TOKEN')
})

test('clearToken 同时清空持久页面缓存与内存页面，退出后不返回旧账号数据', async () => {
  const local = storage()
  preload(local)
  const mod = await freshApi(local)
  mod.setToken('TOKEN')
  mod.clearToken()
  assert.equal(mod.getToken(), '')
  assert.equal(local.getItem(pageKey), null)
  let fetched = 0
  globalThis.fetch = async () => { fetched++; throw new Error('网络不可用') }
  await assert.rejects(mod.api.discover(), /网络不可用/)
  assert.equal(fetched, 1)
})

test('普通网络与服务错误仍返回 stale，成功请求更新页面缓存且 GET 在途合并不变', async () => {
  const local = storage()
  preload(local)
  const mod = await freshApi(local)
  globalThis.fetch = async () => { throw new Error('网络不可用') }
  const stale = await mod.api.discover()
  assert.deepEqual(stale.movies, ['旧账号页面'])
  assert.equal(stale.stale, true)
  globalThis.fetch = async () => response(502)
  assert.equal((await mod.api.discover()).stale, true)
  let fetched = 0
  globalThis.fetch = async () => { fetched++; return response(200, { movies: ['最新页面'] }) }
  const one = mod.api.discover()
  const two = mod.api.discover()
  assert.equal(one, two)
  assert.deepEqual(await one, { movies: ['最新页面'] })
  assert.equal(fetched, 1)
  assert.deepEqual(JSON.parse(local.getItem(pageKey))[0][1].data.movies, ['最新页面'])
})

test('storage 被禁用时令牌降级内存，API 正常发请求且不抛裸 DOMException', async () => {
  const disabled = () => { throw new DOMException('存储已禁用', 'SecurityError') }
  const mod = await freshApi({ getItem: disabled, setItem: disabled, removeItem: disabled })
  assert.equal(mod.getToken(), '')
  assert.doesNotThrow(() => mod.setToken('TOKEN'))
  assert.equal(mod.getToken(), 'TOKEN')
  let sent = false
  globalThis.fetch = async (_url, options) => { sent = options.headers.Authorization === 'Bearer TOKEN'; return response(200, { ready: true }) }
  assert.deepEqual(await mod.api.bootstrap(), { ready: true })
  assert.equal(sent, true)
  assert.doesNotThrow(() => mod.clearToken())
  assert.equal(mod.getToken(), '')
  globalThis.fetch = async () => response(401)
  await assert.rejects(mod.api.bootstrap(), error => error instanceof mod.ApiError && error.status === 401)
})

test('localStorage 属性本身抛错时仍可安全读写与清除内存令牌', async () => {
  const mod = await freshApi()
  const descriptor = Object.getOwnPropertyDescriptor(globalThis, 'localStorage')
  Object.defineProperty(globalThis, 'localStorage', { configurable: true, get() { throw new DOMException('存储不可访问', 'SecurityError') } })
  try {
    assert.doesNotThrow(() => mod.setToken('TOKEN'))
    assert.equal(mod.getToken(), 'TOKEN')
    assert.doesNotThrow(() => mod.clearToken())
    assert.equal(mod.getToken(), '')
  } finally { Object.defineProperty(globalThis, 'localStorage', descriptor) }
})

test('storage 写入失败后不读回旧令牌，清除失败后也不会复活旧会话', async () => {
  const local = storage()
  const mod = await freshApi(local)
  mod.setToken('TOKEN')
  local.setItem = () => { throw new DOMException('存储已满', 'QuotaExceededError') }
  assert.doesNotThrow(() => mod.setToken('NEW_TOKEN'))
  assert.equal(mod.getToken(), 'NEW_TOKEN')
  local.removeItem = () => { throw new DOMException('存储不可写', 'SecurityError') }
  assert.doesNotThrow(() => mod.clearToken())
  assert.equal(mod.getToken(), '')
})
