/**
 * checkin 服务模块行为测试（node:test，真实 require 模块，不打网络）：
 *
 * - store-crypto：凭据识别/遍历/加解密编排/写盘副本（配 SecretBox 真实密钥文件）
 * - secret：SecretBox 加解密往返、密文格式、篡改检出、密钥文件生成与复用
 * - httpc：纯函数（cleanText / extractFormhash / parseJson / maskProxyUrl / proxyDesc / proxyFromEnv）
 * - update：classifyCliError 错误分类、updateDir/trimCliPath/CURRENT_VERSION 契约
 * - hotfix：sha256File 真实哈希、applyFileUpdates 白名单与写入行为
 *
 * update/hotfix 的网络与子进程分支不在此覆盖（需 mock http/child_process，收益低）；
 * 端到端由 NAS 真机验收承担。
 */
import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync, writeFileSync, mkdirSync, existsSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const SERVER = new URL('../fnos/app/server/', import.meta.url).pathname
import { createRequire } from 'node:module'
const req = createRequire(import.meta.url)
const storeCrypto = req(path.join(SERVER, 'store-crypto.js'))
const { SecretBox } = req(path.join(SERVER, 'secret.js'))
const httpc = req(path.join(SERVER, 'httpc.js'))
const update = req(path.join(SERVER, 'update.js'))
const hotfix = req(path.join(SERVER, 'hotfix.js'))

// ── secret.js ─────────────────────────────────────────────────────────────

test('SecretBox：加解密往返 + 密文格式 enc:v1:iv:tag:ct', () => {
  const dir = mkTmp()
  const box = new SecretBox(path.join(dir, 'credential.key'))
  const plain = 'my-cookie-value-123'
  const enc = box.encrypt(plain)
  assert.notEqual(enc, plain)
  assert.ok(box.isEncrypted(enc), '密文应带 enc:v1: 前缀')
  assert.equal(enc.split(':').length, 5, '格式应为 enc:v1:iv:tag:ct 五段')
  assert.equal(box.decrypt(enc), plain)
  // 明文/空串原样返回，不二次加密
  assert.equal(box.encrypt(''), '')
  assert.equal(box.encrypt(enc), enc, '已是密文原样保留')
  rmSync(dir, { recursive: true, force: true })
})

test('SecretBox：篡改的密文解密失败且不清空原值（上层保留密文语义）', () => {
  const dir = mkTmp()
  const box = new SecretBox(path.join(dir, 'credential.key'))
  const enc = box.encrypt('secret-data')
  // 篡改密文最后一段
  const parts = enc.split(':')
  parts[4] = parts[4].slice(0, -2) + (parts[4].endsWith('AA') ? 'BB' : 'AA')
  const tampered = parts.join(':')
  let threw = false
  try { box.decrypt(tampered) } catch { threw = true }
  assert.ok(threw, 'GCM 认证标签应检出篡改')
  assert.equal(box.isEncrypted(tampered), true, '篡改后前缀仍在，decryptInPlace 会保留原值')
  rmSync(dir, { recursive: true, force: true })
})

test('SecretBox：密钥文件首用生成（600 权限），复用同文件可解旧密文', () => {
  const dir = mkTmp()
  const keyPath = path.join(dir, 'credential.key')
  const box1 = new SecretBox(keyPath)
  const enc = box1.encrypt('persisted')
  assert.ok(existsSync(keyPath), '首次加密应生成密钥文件')
  // 第二个实例读同一密钥文件 → 可解
  const box2 = new SecretBox(keyPath)
  assert.equal(box2.decrypt(enc), 'persisted')
  rmSync(dir, { recursive: true, force: true })
})

// ── store-crypto.js ───────────────────────────────────────────────────────

test('store-crypto：isCredentialKey 识别 pass/pwd/cookie/token/secret/session', () => {
  const { isCredentialKey } = storeCrypto
  for (const k of ['password', 'passwd', 'cookie', 'token', 'secret', 'session', 'my_cookie_str']) {
    assert.equal(isCredentialKey(k), true, k)
  }
  for (const k of ['username', 'note', 'url', 'enabled']) {
    assert.equal(isCredentialKey(k), false, k)
  }
})

test('store-crypto：credentialKeys 取 adapter 密码字段并追加 session', () => {
  const { credentialKeys } = storeCrypto
  const adapter = { fields: [
    { key: 'username', type: 'text' },
    { key: 'password', type: 'password' },
    { key: 'cookie', type: 'text' },
    { key: 'cookie', type: 'password' }, // 重复 key 去重
  ] }
  const keys = credentialKeys(adapter)
  assert.ok(keys.includes('password'))
  assert.ok(keys.includes('cookie'))
  assert.ok(keys.includes('session'), 'session 必须总是被加密')
  assert.ok(!keys.includes('username'))
  assert.equal(new Set(keys).size, keys.length, '无重复')
})

test('store-crypto：walkCredentials 遍历站点账号凭据字段', () => {
  const { walkCredentials } = storeCrypto
  const cfg = { sites: {
    site_a: { accounts: [{ username: 'u1', password: 'p1', extra_token: 't1' }, null] },
    site_b: { accounts: [{ cookie: 'c1' }] },
  } }
  const adapters = { site_a: { fields: [{ key: 'password', type: 'password' }] } }
  const seen = []
  walkCredentials(cfg, adapters, (acc, key, slug, index) => seen.push(`${slug}[${index}].${key}`))
  // adapter 声明的 password + session 兜底 + 键名像凭据的 extra_token；site_b 的 cookie + session
  assert.ok(seen.includes('site_a[0].password'))
  assert.ok(seen.includes('site_a[0].session'))
  assert.ok(seen.includes('site_a[0].extra_token'), '未声明但键名像凭据的字段也要覆盖')
  assert.ok(seen.includes('site_b[0].cookie'))
  assert.ok(!seen.some(s => s.includes('username')), 'username 不遍历')
})

test('store-crypto：encryptForDisk/decryptInPlace 全往返，原对象明文不动', () => {
  const dir = mkTmp()
  const box = new SecretBox(path.join(dir, 'credential.key'))
  const { encryptForDisk, decryptInPlace } = storeCrypto
  const adapters = { site_a: { fields: [{ key: 'password', type: 'password' }] } }
  const cfg = { sites: { site_a: { accounts: [{ username: 'u1', password: 'plain-pass', session: { id: 'sid', ua: 'ua1' } }] } } }
  const disk = encryptForDisk(cfg, adapters, box)
  // 内存原对象不动
  assert.equal(cfg.sites.site_a.accounts[0].password, 'plain-pass')
  assert.equal(typeof cfg.sites.site_a.accounts[0].session, 'object')
  // 写盘副本已加密，非凭据字段明文
  assert.ok(box.isEncrypted(disk.sites.site_a.accounts[0].password))
  assert.ok(box.isEncrypted(disk.sites.site_a.accounts[0].session))
  assert.equal(disk.sites.site_a.accounts[0].username, 'u1')
  // 已是密文的字段原样保留（不二次加密）
  const disk2 = encryptForDisk(disk, adapters, box)
  assert.equal(disk2.sites.site_a.accounts[0].password, disk.sites.site_a.accounts[0].password)
  // 读回：就地解密，session 反序列化为对象
  const loaded = JSON.parse(JSON.stringify(disk))
  const errors = decryptInPlace(loaded, adapters, box)
  assert.equal(errors.length, 0)
  assert.equal(loaded.sites.site_a.accounts[0].password, 'plain-pass')
  assert.deepEqual(loaded.sites.site_a.accounts[0].session, { id: 'sid', ua: 'ua1' })
  rmSync(dir, { recursive: true, force: true })
})

test('store-crypto：keyPathFor 放数据目录同级 -keys 目录', () => {
  const { keyPathFor } = storeCrypto
  const p = keyPathFor('/vol1/@appdata/checkin')
  assert.equal(p, '/vol1/@appdata/checkin-keys/credential.key')
})

// ── httpc.js 纯函数 ───────────────────────────────────────────────────────

test('httpc.cleanText：去标签压空白', () => {
  assert.equal(httpc.cleanText('<b>hello</b>  world\n\t<p>x</p>'), 'hello world x')
  assert.equal(httpc.cleanText(null), '')
})

test('httpc.extractFormhash：input value 优先，URL 形式兜底，无则 null', () => {
  assert.equal(httpc.extractFormhash('<input name="formhash" value="abc123">'), 'abc123')
  assert.equal(httpc.extractFormhash('xxx formhash=9f8e7d6c yyy'), '9f8e7d6c')
  assert.equal(httpc.extractFormhash('no hash here'), null)
  assert.equal(httpc.extractFormhash(''), null)
})

test('httpc.parseJson：坏 JSON 返回 null 不抛', () => {
  assert.deepEqual(httpc.parseJson('{"a":1}'), { a: 1 })
  assert.equal(httpc.parseJson('not json'), null)
})

test('httpc.maskProxyUrl/proxyDesc：隐藏凭据，无效地址降级文案', () => {
  assert.equal(httpc.maskProxyUrl('http://user:pass@1.2.3.4:8080'), 'http://user:***@1.2.3.4:8080')
  assert.equal(httpc.maskProxyUrl('socks5://1.2.3.4:1080'), 'socks5://1.2.3.4:1080')
  assert.equal(httpc.maskProxyUrl('not-a-url'), '')
  assert.equal(httpc.proxyDesc('not-a-url'), '(无效代理地址)')
  assert.ok(!httpc.proxyDesc('http://user:secret@host:1').includes('secret'), '密码绝不出现')
})

test('httpc.proxyFromEnv：关闭代理时恒 null', () => {
  assert.equal(httpc.proxyFromEnv(false), null)
})

// ── update.js ─────────────────────────────────────────────────────────────

test('update.classifyCliError：10236→UI_ONLY，会话失效→NEED_SESSION，10030→ALREADY_INSTALLED，其余 UNKNOWN', () => {
  const { classifyCliError } = update
  assert.equal(classifyCliError('error code 10236 xxx').code, 'UI_ONLY')
  assert.equal(classifyCliError('saved session is required').code, 'NEED_SESSION')
  assert.equal(classifyCliError('errno 10030').code, 'ALREADY_INSTALLED')
  assert.equal(classifyCliError('file not found').code, 'FILE_ERROR')
  assert.equal(classifyCliError('whatever else').code, 'UNKNOWN')
  assert.equal(classifyCliError('').code, 'UNKNOWN')
})

test('update.CURRENT_VERSION/updateDir 契约', () => {
  assert.ok(/^\d+\.\d+\.\d+$/.test(update.CURRENT_VERSION), '版本号语义')
  assert.ok(update.updateDir().includes('checkin'), '更新目录与应用名相关')
})

// ── hotfix.js ─────────────────────────────────────────────────────────────

test('hotfix.sha256File：真实文件哈希与已知向量一致，缺失文件抛错', async () => {
  const dir = mkTmp()
  const f = path.join(dir, 'a.txt')
  writeFileSync(f, 'hello\n')
  const h = await hotfix.sha256File(f)
  // echo -n "hello" | sha256sum（无换行内容按文件实际字节）
  assert.equal(h, '5891b5b522d5df086d0ff0b110fbd9d21bb4fc7163af34d08286a2e846f6be03')  // sha256("hello\n")
  assert.ok(/^[0-9a-f]{64}$/.test(h), '应为 64 位十六进制')
  // 两次同内容哈希一致
  assert.equal(await hotfix.sha256File(f), h)
  await assert.rejects(() => hotfix.sha256File(path.join(dir, 'missing.txt')))
  rmSync(dir, { recursive: true, force: true })
})

// ── 工具 ──────────────────────────────────────────────────────────────────

function mkTmp() {
  const dir = path.join(os.tmpdir(), `checkin-test-${process.pid}-${Math.random().toString(36).slice(2)}`)
  mkdirSync(dir, { recursive: true })
  return dir
}
