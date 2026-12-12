"use strict";

/**
 * 审计清单 2.0.7 的高/中高项：B6 播放签名 TTL、K1 热更回滚、D6 强制清理独立核对、D7 生成 STRM 不再静默。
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
function build(extra) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b37-"));
  DIRS.push(dir);
  const out = path.join(dir, "out");
  fs.mkdirSync(out, { recursive: true });
  const store = new Store(dir);
  store.updateConfig(Object.assign({
    strm_mappings: [{ id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: out }],
    upload_media_extensions: ".mkv,.mp4",
    strm_base_url: "http://127.0.0.1:3667",
  }, extra || {}));
  const server = new Server(store);
  SERVERS.push(server);
  return { dir, out, store, server };
}
test.after(() => {
  for (const s of SERVERS) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher.stop(); } catch (e) {}
  }
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("B6 旧播放签名（v1，无过期）默认拒绝，v2 正常", () => {
  const { store, server } = build({ redirect_allow_v1: false });
  const pc = "abcdef123";
  const v1 = server.buildRedirectSignature(pc);
  assert.equal(server.verifyRedirectSignature(pc, v1), false, "v1 没有 TTL，默认必须拒绝");
  const exp = server._redirectSignExpires();
  const v2 = server.buildRedirectSignature(pc, exp);
  assert.equal(server.verifyRedirectSignature(pc, v2, exp), true, "v2 应通过");
  const past = Math.floor(Date.now() / 1000) - 10;
  const old = server.buildRedirectSignature(pc, past);
  assert.equal(server.verifyRedirectSignature(pc, old, past), false, "过期的 v2 也要拒");
  // 迁移期开关打开后 v1 才放行
  store.updateConfig({ redirect_allow_v1: true });
  assert.equal(server.verifyRedirectSignature(pc, v1), true, "打开开关后 v1 可用");
});

test("K1 热更失败要回滚已替换的文件（写 rollback.json）", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "hotfix.js"), "utf8");
  assert.match(src, /catch \(err\) \{[\s\S]*copyFileSync\(bak, p\)/, "失败时要还原已替换文件");
  assert.match(src, /rollback\.json/, "回滚要落一份记录");
  assert.match(src, /热更失败，已回滚/, "报错要说清已回滚");
});

test("D6 强制清理：网盘还在 → 不删；核对失败 → 不删；确认没了 → 删", async () => {
  const { out, store, server } = build({ strm_copy_sidecar: false });
  const mk = (name, cloudPath, mtimeAgo) => {
    const f = path.join(out, name);
    fs.mkdirSync(path.dirname(f), { recursive: true });
    fs.writeFileSync(f, "x");
    const t = new Date(Date.now() - mtimeAgo * 1000);
    fs.utimesSync(f, t, t);
    return f;
  };
  const fGone = mk("gone.strm", "/Media/gone.mkv", 3600);
  const fLive = mk("live.strm", "/Media/live.mkv", 3600);
  const fErr = mk("err.strm", "/Media/err.mkv", 3600);
  const fNoCoord = mk("nocoord.strm", "", 3600);
  const recs = server._getStrmRecords();
  for (const [f, cp] of [[fGone, "/Media/gone.mkv"], [fLive, "/Media/live.mkv"], [fErr, "/Media/err.mkv"]]) {
    recs["k:" + f] = { mapping_id: "m1", path: f, rel: path.basename(f), name: path.basename(f), pickcode: "p", cloud_path: cp, cloud_dir: "/Media" };
  }
  server._saveStrmRecords(recs);
  server._getClient = () => ({
    async getDirList() { return []; },
    async getItem(p) {
      if (String(p).includes("live")) return { n: "live.mkv", pc: "p", fid: "9", fc: "1" };
      if (String(p).includes("err")) throw new Error("限流");
      return null;
    },
  });
  const mapping = { id: "m1", name: "m1", enabled: true, source_cid: "1", source_name: "/Media", target_dir: out };
  const counts = await server._runStrmMapping(server._getClient(), mapping, "1", out, "http://127.0.0.1:3667", true, new Set([".mkv"]), null, { forceCleanup: true });
  assert.equal(fs.existsSync(fGone), false, "网盘确认没有 → 删本地");
  assert.equal(fs.existsSync(fLive), true, "网盘还在 → 本地不许删");
  assert.equal(fs.existsSync(fErr), true, "核对失败 → 按不删处理");
  assert.equal(fs.existsSync(fNoCoord), true, "没有网盘坐标 → 不删");
  assert.ok(counts.removed >= 1);
});

test("D7 生成 STRM 被跳过时要说清原因，同一原因只提示一次", () => {
  const { dir, server } = build({ upload_generate_strm: true });
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  // 上传目标 999 不属于任何 STRM 配对源目录（配对源是 1）
  server._maybeAutoStrmForFile({ targetCid: "999" }, "a.mkv", { name: "a.mkv" });
  server._maybeAutoStrmForFile({ targetCid: "999" }, "b.mkv", { name: "b.mkv" });
  const hits = logs.filter((x) => x.includes("没有对应的 STRM 配对") || x.includes("不是任何 STRM 配对"));
  assert.equal(hits.length, 1, "同一原因只提示一次");
  assert.match(hits[0], /去设置 → STRM 配对/, "要给出怎么做");
});

