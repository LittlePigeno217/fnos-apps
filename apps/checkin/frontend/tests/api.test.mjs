import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import test from 'node:test'

const here = dirname(fileURLToPath(import.meta.url))
const root = resolve(here, '..')

globalThis.localStorage = {
  getItem: () => null,
  setItem: () => {},
}

const { apiUrl, api, getStatus, saveRightForum } = await import('../src/api.js')

test('API 路径带 /app/checkin 前缀并发送 UI 标记头', async () => {
  assert.equal(apiUrl('/status'), '/app/checkin/api/status')
  const seen = []
  globalThis.fetch = async (url, opts) => {
    seen.push({ url, opts })
    return { ok: true, status: 200, json: async () => ({ ok: true, data: { version: '2.1.7' } }) }
  }
  const data = await getStatus()
  assert.equal(data.version, '2.1.7')
  assert.equal(seen[0].opts.headers['X-Checkin-UI'], '1')
  await saveRightForum({ enabled: true })
  assert.equal(seen[1].opts.method, 'POST')
  assert.equal(seen[1].opts.headers['Content-Type'], 'application/json')
})

test('API 失败返回 error.message', async () => {
  globalThis.fetch = async () => ({
    ok: false,
    status: 403,
    json: async () => ({ ok: false, error: { code: 'cross_site_forbidden', message: '跨站请求被拒绝' } }),
  })
  await assert.rejects(() => api('/config/right_forum', { method: 'POST', body: {} }), /跨站请求被拒绝/)
})

test('构建产物为单文件内联 HTML 且版本一致', () => {
  const html = readFileSync(resolve(root, '../fnos/app/ui/index.html'), 'utf8')
  assert.ok(html.includes('2.1.7'))
  assert.ok(html.includes('<script'))
  assert.ok(!/<link[^>]+stylesheet/i.test(html), '不应有外链 CSS')
  assert.ok(!/<script[^>]+src=/i.test(html), '不应有外链 JS')
  assert.ok(html.includes('Python + Vue3 骨架'))
  assert.ok(html.includes('每日登录'))
})
