"use strict";

/**
 * 中风险 5 条：A2 总开关拦手动入口 / C6 失败清单补齐 / H1 手动签到看开关 /
 * A3 未登记配置键不再假成功 / C7 同名多个也走三档。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
const SERVERS = [];
function build(config) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b38-"));
  DIRS.push(dir);
  const out = path.join(dir, "out");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(dir);
  store.updateConfig(Object.assign({
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: out }],
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  }, config || {}));
  const server = new Server(store);
  SERVERS.push(server);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  return { dir, out, store, server };
}
test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._clearWatchRetry && s._clearWatchRetry(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("A2 总开关关闭：手动上传 / 生成一次 / 查重 都被拦下", async () => {
  const { out, server } = build({ enabled: false });
  const up = server.uploadOnce({ source: out, target_cid: "1" });
  assert.equal(up.success, false, "手动上传要拦");
  assert.match(up.message, /应用未启用/, "要说清原因");
  const once = await server.strmOnce({ source_cid: "1", target_dir: out });
  assert.equal(once.success, false, "生成一次要拦");
  assert.match(once.message, /应用未启用/);
  const dup = await server.dupScan();
  assert.equal(dup.success, false, "查重要拦");
  assert.match(dup.message, /应用未启用/);
});

test("A2 对照组：总开关打开后不再被这条拦", async () => {
  const { out, server } = build({ enabled: true });
  const dup = await server.dupScan();
  assert.equal(/应用未启用/.test(String(dup.message || "")), false, "开着就不该报未启用");
});


test("C6 上传失败清单补齐：四类失败分支都会写进清单", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  const must = [
    "_recordUploadFailure(mapping, filePath, \"重传事务落盘失败",
    "_recordUploadFailure(mapping, filePath, \"上传前检查失败：",
    "_recordUploadFailure(mapping, filePath, \"上传失败：",
    "_recordUploadFailure(mapping, filePath, \"授权失效：",
  ];
  for (const m of must) assert.ok(src.includes(m), "缺这一类失败入清单：" + m);
});

test("H1 手动签到看开关：总开关关 / 签到开关关 都要拦", async () => {
  const a = build({ enabled: false, checkin_enabled: true });
  let calls = 0;
  a.server._getClient = () => ({ checkin: async () => { calls += 1; return {}; } });
  const r1 = await a.server.checkinNow("manual");
  assert.equal(r1.success, false);
  assert.match(r1.message, /应用未启用/);
  assert.equal(calls, 0, "被拦下就不能真的去签到");

  const b = build({ enabled: true, checkin_enabled: false });
  b.server._getClient = () => ({ checkin: async () => { calls += 1; return {}; } });
  const r2 = await b.server.checkinNow("manual");
  assert.equal(r2.success, false);
  assert.match(r2.message, /自动签到已关闭/);
  assert.equal(calls, 0);
});

test("A3 未登记的键不再假成功", async () => {
  const { server } = build({});
  const bad = await server.saveConfig({ strm_reveerse_delete: true });
  assert.equal(bad.success, false, "全是不认识的键 → 必须报错");
  assert.match(bad.message, /不认识/);
  assert.match(bad.message, /strm_reveerse_delete/, "要把键名列出来");
  const mixed = await server.saveConfig({ enabled: false, strm_reveerse_delete: true });
  assert.equal(mixed.success, true, "有一个认识的键就照常保存");
  assert.match(mixed.message, /已忽略不认识的键：strm_reveerse_delete/);
});

test("C7 同名多个：不猜、不删、不上传，并按冲突挂起", async () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  assert.match(src, /onSameName\(remote, remotePickcode, same\.length\)/, "同名多个也要走三档回调");
  assert.match(src, /sameCount\) > 1[\s\S]{0,120}identity_conflict_multiple/, "多个同名时明确挂起");
  assert.match(src, /无法安全让位/, "日志要说明为什么不动");
});
