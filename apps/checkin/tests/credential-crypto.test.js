"use strict";
/**
 * checkin 凭据加密测试：AES-256-GCM + 数据目录之外随机密钥 + 明文兼容 + 失败不清空。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SERVER_DIR = path.join(__dirname, "..", "fnos", "app", "server");
const{  Store } = require(path.join(SERVER_DIR, "store.js"));

const PW = "alpha-beta-gamma";
const CK = "uid1-token2-abc";

function tempDir(tag) {
  return fs.mkdtempSync(path.join(os.tmpdir(), "checkin-" + tag + "-"));
}

function account() {
  return{
    id: "a1",
    username: "user@example.com",
    password: PW,
    cookie: CK,
    session: {  token: "tok-123", cookie: "c=1" },
  };
}

function seed(dataDir) {
  const cfg ={
    enabled: true,
    sites: {  right_forum: {  enabled: true, use_proxy: false, accounts: [account()] } },
  };
  fs.mkdirSync(dataDir,{  recursive: true });
  fs.writeFileSync(path.join(dataDir, "checkin_config.json"), JSON.stringify(cfg, null, 2));
  return path.join(dataDir, "checkin_config.json");
}

test("C1 保存后磁盘凭据是密文，内存仍是明文；密钥在数据目录之外且 600", () => {
  const dir = tempDir("save");
  const file = seed(dir);
  const store = new Store(dir);
  store.save();

  const onDisk = JSON.parse(fs.readFileSync(file, "utf8"));
  const acc = onDisk.sites.right_forum.accounts[0];
  assert.ok(String(acc.password).startsWith("enc:v1:"), "password 应加密");
  assert.ok(String(acc.cookie).startsWith("enc:v1:"), "cookie 应加密");
  assert.ok(String(acc.session).startsWith("enc:v1:"), "session 应加密");
  assert.equal(acc.username, "user@example.com", "非凭据字段保持明文");

  const mem = store.getConfig().sites.right_forum.accounts[0];
  assert.equal(mem.password, PW, "内存中保持明文供登录使用");

  const keyPath = store.credentialKeyPath();
  assert.ok(path.resolve(keyPath).indexOf(path.resolve(dir) + path.sep) !== 0, "密钥不得放在数据目录内");
  assert.equal(fs.statSync(keyPath).mode & 0o777, 0o600, "密钥文件权限必须 600");
  assert.equal(fs.readFileSync(keyPath).length, 32, "密钥长度 32 字节");
});

test("C2 重新加载能解回明文（含 session 对象）", () => {
  const dir = tempDir("reload");
  seed(dir);
  new Store(dir).save();

  const b = new Store(dir);
  const acc = b.getConfig().sites.right_forum.accounts[0];
  assert.equal(acc.password, PW);
  assert.equal(acc.cookie, CK);
  assert.deepEqual(acc.session,{  token: "tok-123", cookie: "c=1" });
  assert.deepEqual(b.credentialErrors(), []);
});

test("C3 旧明文配置可直接读出，并在下次保存时自动转密文", () => {
  const dir = tempDir("legacy");
  const file = seed(dir);
  const store = new Store(dir);
  const acc = store.getConfig().sites.right_forum.accounts[0];
  assert.equal(acc.password, PW, "明文配置读出来仍是明文");

  store.save();
  const onDisk = JSON.parse(fs.readFileSync(file, "utf8"));
  assert.ok(String(onDisk.sites.right_forum.accounts[0].password).startsWith("enc:v1:"));
});

test("C4 密文被篡改：加载保留原值不清空，记录错误，再保存也不清空", () => {
  const dir = tempDir("tamper");
  const file = seed(dir);
  new Store(dir).save();

  const onDisk = JSON.parse(fs.readFileSync(file, "utf8"));
  const parts = String(onDisk.sites.right_forum.accounts[0].password).split(":");
  const ct = Buffer.from(parts[3], "base64");
  ct[0] = ct[0] ^ 0xff;
  parts[3] = ct.toString("base64");
  const tampered = parts.join(":");
  onDisk.sites.right_forum.accounts[0].password = tampered;
  fs.writeFileSync(file, JSON.stringify(onDisk, null, 2));

  const b = new Store(dir);
  const acc = b.getConfig().sites.right_forum.accounts[0];
  assert.ok(String(acc.password).startsWith("enc:v1:"), "解密失败必须保留原密文，不能清空");
  const errs = b.credentialErrors();
  assert.equal(errs.length, 1);
  assert.equal(errs[0].field, "password");

  b.save();
  const after = JSON.parse(fs.readFileSync(file, "utf8"));
  assert.equal(after.sites.right_forum.accounts[0].password, tampered, "保存时原样写回，不丢密文");
});

test("C5 密钥文件丢失：解不开但不破坏磁盘数据", () => {
  const dir = tempDir("nokey");
  const file = seed(dir);
  const a = new Store(dir);
  a.save();
  const before = JSON.parse(fs.readFileSync(file, "utf8")).sites.right_forum.accounts[0].password;

  fs.unlinkSync(a.credentialKeyPath());

  const b = new Store(dir);
  const acc = b.getConfig().sites.right_forum.accounts[0];
  assert.ok(String(acc.password).startsWith("enc:v1:"), "缺密钥时应保留密文");
  assert.ok(b.credentialErrors().length >= 1, "应记录解密失败");

  b.save();
  const after = JSON.parse(fs.readFileSync(file, "utf8")).sites.right_forum.accounts[0].password;
  assert.equal(after, before, "密文未被破坏");
});
