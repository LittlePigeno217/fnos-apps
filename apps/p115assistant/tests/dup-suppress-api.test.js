"use strict";

/**
 * 抑制清单接口（dup_suppress / dup_suppress_remove）。
 * 覆盖：空清单、正常条目、删除存在项、删除不存在项、非法入参（含路径穿越）一律拒绝。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

// dup_audit 已下线：直接读审计文件（最近 N 行），断言语义不变。
function auditItems(dir, limit = 50) {
  const file = path.join(dir, "dup_audit.ndjson");
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, "utf8").split("\n").filter((line) => line.trim())
    .slice(-Math.max(1, limit)).map((line) => JSON.parse(line));
}

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
});

function makeServer(extraConfig) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-suppress-"));
  DIRS.push(dir);
  const store = new Store(dir);
  store.updateConfig({ dup_enabled: true, strm_reverse_delete: false });
  if (extraConfig) store.updateConfig(extraConfig);
  const server = new Server(store);
  LIVE.push({ server, dir });
  return { dir, store, server };
}

function suppressPath(dir) {
  return path.join(dir, "strm_projection_suppress.json");
}

function writeSuppress(dir, entries) {
  fs.writeFileSync(
    suppressPath(dir),
    JSON.stringify({ entries, updatedAt: "2026-12-07T00:00:00.000Z" }, null, 2) + "\n"
  );
}

function readSuppress(dir) {
  return JSON.parse(fs.readFileSync(suppressPath(dir), "utf8"));
}

function entry(p, extra) {
  return {
    path: p,
    reason: "dup_execute_trash",
    at: "2026-12-07T04:00:00.000Z",
    groupKey: "g1",
    cloudDelete: "skipped",
    coords: null,
    ...(extra || {}),
  };
}

test("S1 空清单：total=0、items=[]、byState 全 0（文件不存在也不报错）", () => {
  const { server, dir } = makeServer();
  assert.equal(fs.existsSync(suppressPath(dir)), false);
  const r = server.dupSuppress();
  assert.equal(r.success, true);
  assert.equal(r.data.total, 0);
  assert.deepEqual(r.data.items, []);
  assert.deepEqual(r.data.byState, { pending: 0, staged: 0, skipped: 0, other: 0 });
});

test("S2 正常条目：字段原样带出、按 at 倒序、byState 分类正确", () => {
  const { server, dir } = makeServer();
  const a = entry(path.join(dir, "out", "a.strm"));
  const b = entry(path.join(dir, "out", "b.strm"), {
    at: "2026-12-07T05:00:00.000Z",
    groupKey: "g2",
    cloudDelete: "pending",
    coords: { pickcode: "pc1", source_cid: "1", cloud_dir: "/Media", mapping_id: "m1" },
  });
  const c = entry(path.join(dir, "out", "c.strm"), { at: "2026-12-06T04:00:00.000Z", cloudDelete: "staged" });
  writeSuppress(dir, [a, b, c]);

  const r = server.dupSuppress();
  assert.equal(r.success, true);
  assert.equal(r.data.total, 3);
  assert.deepEqual(r.data.items.map((x) => path.basename(x.path)), ["b.strm", "a.strm", "c.strm"]);
  assert.deepEqual(r.data.byState, { pending: 1, staged: 1, skipped: 1, other: 0 });
  // 字段不裁剪：path / reason / at / groupKey / cloudDelete / coords 都要在
  const item = r.data.items[0];
  for (const key of ["path", "reason", "at", "groupKey", "cloudDelete", "coords"]) {
    assert.ok(Object.prototype.hasOwnProperty.call(item, key), "条目缺字段：" + key);
  }
  assert.equal(item.coords.pickcode, "pc1");
});

test("S3 删除存在的条目：只删这一条，原子写回，返回被删条目与提示", () => {
  const { server, dir } = makeServer();
  const target = path.join(dir, "out", "a.strm");
  writeSuppress(dir, [entry(target), entry(path.join(dir, "out", "b.strm"))]);

  const r = server.dupSuppressRemove({ path: target });
  assert.equal(r.success, true);
  assert.equal(r.data.removed, 1);
  assert.equal(r.data.remaining, 1);
  assert.equal(r.data.entry.path, target);
  assert.match(r.data.hint, /不删除云端文件/);
  assert.match(r.data.hint, /重新生成/);

  const after = readSuppress(dir);
  assert.equal(after.entries.length, 1);
  assert.equal(after.entries[0].path, path.join(dir, "out", "b.strm"));
  // 写回带 updatedAt，且不残留 tmp 文件
  assert.ok(after.updatedAt);
  assert.deepEqual(fs.readdirSync(dir).filter((n) => n.includes(".tmp-")), []);
  // 审计留痕可查
  const audit = auditItems(dir);
  assert.ok(audit.some((it) => it.action === "suppress_remove" && it.path === target));
});

test("S4 删除不存在的条目：明确报错且文件不变", () => {
  const { server, dir } = makeServer();
  const keep = path.join(dir, "out", "a.strm");
  writeSuppress(dir, [entry(keep)]);
  const before = fs.readFileSync(suppressPath(dir), "utf8");

  const r = server.dupSuppressRemove({ path: path.join(dir, "out", "nope.strm") });
  assert.equal(r.success, false);
  assert.match(r.message, /未找到该抑制条目/);
  assert.equal(fs.readFileSync(suppressPath(dir), "utf8"), before);

  // 重复删除同一条：第二次也必须是明确失败，不能静默成功
  assert.equal(server.dupSuppressRemove({ path: keep }).success, true);
  const again = server.dupSuppressRemove({ path: keep });
  assert.equal(again.success, false);
  assert.match(again.message, /未找到该抑制条目/);
});

test("S5 非法入参（含路径穿越）一律拒绝，且清单不变", () => {
  const { server, dir } = makeServer();
  const keep = path.join(dir, "out", "a.strm");
  writeSuppress(dir, [entry(keep)]);
  const before = fs.readFileSync(suppressPath(dir), "utf8");

  const bad = [
    "../../etc/passwd",
    "/etc/passwd",
    "/../../etc/passwd",
    path.join(dir, "out", "..", "a.strm"),   // 未规范化（含 .. 段），即便 resolve 后等于合法条目的祖先也必须拒
    "",
    "out/a.strm",                            // 相对路径
    "x".repeat(4097),                        // 超长
    "bad" + String.fromCharCode(0) + "path",  // 含 NUL
    123,
    null,
    undefined,
    {},
    [],
  ];
  for (const value of bad) {
    const r = server.dupSuppressRemove({ path: value });
    assert.equal(r.success, false, "非法入参必须拒绝：" + JSON.stringify(value));
    // 两条合法拒绝路径：格式非法 → "无效"；格式合法但与清单无交集（如 /etc/passwd）→ "未找到"。
    // 两者都不会触碰文件系统，符合"不按客户端路径读盘"的硬约束。
    assert.match(r.message, /无效|未找到/, "拒绝原因应可读：" + JSON.stringify(value));
  }
  const missing = server.dupSuppressRemove();
  assert.equal(missing.success, false);
  assert.equal(fs.readFileSync(suppressPath(dir), "utf8"), before, "非法入参不得改动清单");
  assert.equal(readSuppress(dir).entries.length, 1);
});

test("S6 路由已注册：main.js 同时存在 GET/POST 两条抑制清单端点", () => {
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "main.js"), "utf8");
  assert.match(src, /\["dup_suppress", \["GET", "dupSuppress"\]\]/);
  assert.match(src, /\["dup_suppress_remove", \["POST", "dupSuppressRemove"\]\]/);
});

// ── Z2：查重总开关关闭时，抑制清单接口也必须被拦住 ──

test("S7 dup_enabled=false：读取抑制清单被拒，错误结构与既有接口一致", () => {
  const off ={  dup_enabled: false };
  const setup = makeServer(off);
  writeSuppress(setup.dir, [entry(path.join(setup.dir, "out", "a.strm"))]);

  const r = setup.server.dupSuppress();
  assert.equal(r.success, false, "关查重时不得读取抑制清单");
  assert.equal(r.message, "查重功能未启用", "错误文案必须与 dupScan/dupExecute/dupReport 完全一致");
  assert.deepEqual(Object.keys(r).sort(), ["data", "message", "success"], "错误结构与既有接口一致（error() 统一结构）");
  assert.deepEqual(r.data, {}, "错误返回的 data 必须是空对象");
});

test("S8 dup_enabled=false：移除抑制条目被拒，且清单文件字节不变", () => {
  const off ={  dup_enabled: false };
  const setup = makeServer(off);
  const target = path.join(setup.dir, "out", "a.strm");
  writeSuppress(setup.dir, [entry(target)]);
  const before = fs.readFileSync(suppressPath(setup.dir), "utf8");

  const payload ={  path: target };
  const r = setup.server.dupSuppressRemove(payload);
  assert.equal(r.success, false, "关查重时不得移除抑制条目");
  assert.equal(r.message, "查重功能未启用");
  assert.equal(fs.readFileSync(suppressPath(setup.dir), "utf8"), before, "被拒时不得改动清单文件");
  assert.equal(readSuppress(setup.dir).entries.length, 1, "条目必须原样保留");
});

test("S9 dup_enabled=true：两个接口行为与之前一致（防回归）", () => {
  const setup = makeServer();
  const target = path.join(setup.dir, "out", "a.strm");
  const other = path.join(setup.dir, "out", "b.strm");
  writeSuppress(setup.dir, [entry(target), entry(other)]);

  const list = setup.server.dupSuppress();
  assert.equal(list.success, true, list.message);
  assert.equal(list.data.total, 2);

  const payload ={  path: target };
  const removed = setup.server.dupSuppressRemove(payload);
  assert.equal(removed.success, true, removed.message);
  assert.equal(removed.data.remaining, 1);
  assert.equal(setup.server.dupSuppress().data.total, 1, "移除后列表只剩 1 条");
});

// ── 二期：批量清空 dup_suppress_clear ──

test("S10 dup_enabled=false：清空被拒，且清单文件字节不变", () => {
  const off ={  dup_enabled: false };
  const setup = makeServer(off);
  writeSuppress(setup.dir, [entry(path.join(setup.dir, "out", "a.strm")), entry(path.join(setup.dir, "out", "b.strm"))]);
  const before = fs.readFileSync(suppressPath(setup.dir), "utf8");

  const r = setup.server.dupSuppressClear({});
  assert.equal(r.success, false, "关查重时不得清空");
  assert.equal(r.message, "查重功能未启用");
  assert.equal(fs.readFileSync(suppressPath(setup.dir), "utf8"), before, "被拒时不得改动文件");
});

test("S11 正常清空：返回 cleared 条数、文件变空数组、留有审计", () => {
  const setup = makeServer();
  writeSuppress(setup.dir, [entry(path.join(setup.dir, "out", "a.strm")), entry(path.join(setup.dir, "out", "b.strm"))]);

  const r = setup.server.dupSuppressClear({});
  assert.equal(r.success, true, r.message);
  assert.equal(r.data.cleared, 2, "应返回清掉的条数");
  const after = readSuppress(setup.dir);
  assert.deepEqual(after.entries, [], "清单应变成空数组");
  assert.equal(setup.server.dupSuppress().data.total, 0, "再读应为 0 条");
  const audit = auditItems(setup.dir);
  assert.ok(audit.some((it) => it.action === "suppress_clear"), "审计应留 suppress_clear");
});

test("S12 空清单调用：返回 cleared:0，不报错", () => {
  const setup = makeServer();
  const r = setup.server.dupSuppressClear({});
  assert.equal(r.success, true, "空清单不应报错");
  assert.equal(r.data.cleared, 0);
});

test("S13 非法入参（任何客户端参数）被拒，且不改文件", () => {
  const setup = makeServer();
  const target = path.join(setup.dir, "out", "a.strm");
  writeSuppress(setup.dir, [entry(target)]);
  const before = fs.readFileSync(suppressPath(setup.dir), "utf8");
  for (const payload of [{ path: target }, { ids: ["x"] }, { force: true }]){
    const r = setup.server.dupSuppressClear(payload);
    assert.equal(r.success, false, "不接受任何参数：" + JSON.stringify(payload));
    assert.match(r.message, /不需要任何参数/);
  }
  assert.equal(fs.readFileSync(suppressPath(setup.dir), "utf8"), before);
});

test("S14 前端结构：折叠区有搜索框与「全部清空」按钮，且清空需输入口令", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.match(html, /id="dupSuppressSearch"[^>]*oninput="renderDupSuppressList\(\)"/, "搜索框存在且实时过滤");
  assert.match(html, /id="dupSuppressClearBtn"[^>]*disabled[^>]*>全部清空</, "清空按钮存在且默认禁用（空清单不可点）");
  assert.match(html, /async function clearDupSuppress\(\)/, "清空处理函数存在");
  assert.match(html, /phrase:\s*"清空"/, "必须输入「清空」才能提交");
  assert.match(html, /不会删除云端文件/, "确认文案要说明不删云端");
  assert.match(html, /重新出现并被提示删除/, "确认文案要说明可能重新出现");
  assert.match(html, /不可撤销/, "确认文案要说明不可撤销");
  assert.match(html, /没有符合条件的记录/, "无匹配时给人话提示");
});
