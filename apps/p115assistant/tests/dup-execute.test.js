"use strict";

/**
 * 查重第 3 批：真正处理 .strm（移到回收 + 还原 + 审计）。
 * 安全顺序：①抑制清单 → ②账本删除 → ③移入回收区；还原严格逆序。
 * 全部在 os.tmpdir() 内构造，不触碰真实媒体目录，不调用 115。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];
const ENV_PREV = process.env.TRIM_DATA_ACCESSIBLE_PATHS;

test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch { /* 忽略 */ }
    try { if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch { /* 忽略 */ }
    try { s._fileWatcher.stop(); } catch { /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try { fs.rmSync(dir, { recursive: true, force: true }); } catch { /* 忽略 */ }
  }
  if (ENV_PREV === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  else process.env.TRIM_DATA_ACCESSIBLE_PATHS = ENV_PREV;
});

// 临时目录加入可访问白名单（_authorizedLocalPath 依赖该环境变量）。
function allowDir(dir) {
  const prev = process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev ? prev + ":" + dir : dir;
  return () => {
    if (prev === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
    else process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev;
  };
}

function makeFixture(count, tag) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-dupexec-" + tag + "-")));
  DIRS.push(dir);
  const media = path.join(dir, "media");
  fs.mkdirSync(media, { recursive: true });
  const records = {};
  const files = [];
  for (let i = 0; i < count; i += 1) {
    const p = path.resolve(path.join(media, "f" + i + ".strm"));
    fs.writeFileSync(p, "https://x/p?pickcode=pc" + i + "&sign=" + i + "\n");
    records["k" + i] = { path: p, pickcode: i < 8 ? "shared-source" : "pc" + i, size: fs.statSync(p).size, mtime: fs.statSync(p).mtimeMs };
    files.push(p);
  }
  new Store(dir).saveStrmRecords(records);
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return { dir, media, files, server };
}

async function prepareBatch(server, paths) {
  const scan = await server.dupScan({ force: true });
  assert.equal(scan.success, true, scan.message);
  const items = paths.map(p => {
    const g = scan.data.groups.find(g => g.mode === "T3" && g.members.some(m => m.path === p));
    return { path: p, kind: p.endsWith(".strm") ? "strm" : "txt", groupKey: g?.groupId || "" };
  });
  const preview = await server.dupExecute({ dryRun: true, items });
  assert.equal(preview.success, true, preview.message);
  assert.ok(preview.data.confirmToken, JSON.stringify(preview.data.rejected));
  return { dryRun: false, confirm: "处理" + items.length, confirmToken: preview.data.confirmToken, items };
}
async function executeOne(server, filePath) {
  const payload = await prepareBatch(server, [filePath]);
  return Object.assign(await server.dupExecute(payload), { groupKey: payload.items[0].groupKey });
}

function readManifest(batchDir) {
  return JSON.parse(fs.readFileSync(path.join(batchDir, "manifest.json"), "utf8"));
}

function manifestKey(manifest) {
  return Object.keys(manifest.items)[0];
}

test("E1 执行顺序严格为 ①抑制清单 → ②账本删除 → ③移入回收", async () => {
  const { dir, media, files, server } = makeFixture(60, "e1");
  const restoreEnv = allowDir(media);
  try {
    const p = files[1];
    const order = [];
    const oAdd = server._dupSuppressAdd.bind(server);
    server._dupSuppressAdd = (fp, gk) => { order.push("suppress"); return oAdd(fp, gk); };
    const oDel = server._strmDeleteWatcher._removeRecordByPath.bind(server._strmDeleteWatcher);
    server._strmDeleteWatcher._removeRecordByPath = (fp) => { order.push("ledger"); return oDel(fp); };
    const oMove = server._dupMoveToTrash.bind(server);
    server._dupMoveToTrash = async (s, t) => { order.push("move"); return await oMove(s, t); };

    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    assert.deepEqual(order, ["suppress", "ledger", "move"], "三步顺序不可换");

    const sup = JSON.parse(fs.readFileSync(path.join(dir, "strm_projection_suppress.json"), "utf8"));
    assert.equal(Array.isArray(sup.entries), true);
    assert.equal(sup.entries.length, 1);
    assert.equal(sup.entries[0].path, p);
    assert.equal(sup.entries[0].reason, "dup_execute_trash");
    assert.equal(sup.entries[0].groupKey, res.groupKey);
    assert.ok(!Number.isNaN(Date.parse(sup.entries[0].at)));
    assert.ok(!Number.isNaN(Date.parse(sup.updatedAt)));
  } finally {
    restoreEnv();
  }
});

test("E2 搬移后 _projectionBlocked 为 true，且未借助墓碑/删除意图", async () => {
  const { dir, media, files, server } = makeFixture(60, "e2");
  const restoreEnv = allowDir(media);
  try {
    const p = files[1];
    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    assert.equal(server._dupSuppressCheck(p), true);
    assert.equal(server._dupSuppressCheck(p + ".other"), false);
    assert.equal(server._projectionBlocked(p), true, "抑制清单必须一票否决重建");
    // 禁止复用墓碑/删除意图：意图台账必须干净且未生成。
    assert.equal(server._intents().stats().total, 0, "不得写入删除意图");
    assert.equal(fs.existsSync(path.join(dir, "strm_delete_intents.json")), false, "不得生成意图台账文件");
    // 账本条目已删。
    const records = new Store(dir).getStrmRecords();
    assert.equal(Object.values(records).some((r) => String(r.path || "") === p), false);
    assert.equal(fs.existsSync(p), false);
  } finally {
    restoreEnv();
  }
});

test("E3 文件在回收区、原文件消失、账本条目删除", async () => {
  const { dir, media, files, server } = makeFixture(60, "e3");
  const restoreEnv = allowDir(media);
  try {
    const p = files[2];
    const before = new Store(dir).getStrmRecords();
    assert.ok(Object.values(before).some((r) => r.path === p));

    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    assert.equal(fs.existsSync(p), false, "原文件必须消失");
    assert.ok(res.data.trashPath.startsWith(path.join(dir, "trash") + path.sep));
    assert.match(path.basename(res.data.trashPath), /^dup-\d{8}-\d{6}$/);

    const manifest = readManifest(res.data.trashPath);
    const rel = manifestKey(manifest);
    const trashFile = path.join(res.data.trashPath, rel);
    assert.equal(fs.existsSync(trashFile), true, "文件必须在回收区");
    assert.equal(manifest.items[rel].original, p);
    assert.equal(manifest.items[rel].groupKey, res.groupKey);
    assert.ok(Array.isArray(manifest.items[rel].ledger) && manifest.items[rel].ledger.length >= 1, "清单需保留账本快照");

    const after = new Store(dir).getStrmRecords();
    assert.equal(Object.values(after).some((r) => r.path === p), false, "账本条目删除");
    assert.equal(Object.keys(after).length, Object.keys(before).length - 1);
  } finally {
    restoreEnv();
  }
});

test("E4 dup_restore 严逆序：移回原位置 → 移除抑制 → 恢复账本", async () => {
  const { dir, media, files, server } = makeFixture(60, "e4");
  const restoreEnv = allowDir(media);
  try {
    const p = files[3];
    const content = fs.readFileSync(p, "utf8");
    const beforeRec = new Store(dir).getStrmRecords();
    const keyOf = Object.keys(beforeRec).find((k) => beforeRec[k].path === p);

    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    const manifest = readManifest(res.data.trashPath);
    const rel = manifestKey(manifest);
    const trashFile = path.join(res.data.trashPath, rel);

    const order = [];
    const oMove = server._dupMoveToTrash.bind(server);
    server._dupMoveToTrash = async (s, t) => { order.push("move-back"); return await oMove(s, t); };
    const oRm = server._dupSuppressRemove.bind(server);
    server._dupSuppressRemove = (fp) => { order.push("suppress-remove"); return oRm(fp); };
    const oRes = server._dupLedgerRestore.bind(server);
    server._dupLedgerRestore = (pairs) => { order.push("ledger-restore"); return oRes(pairs); };

    const rr = await server.dupRestore({ trashPath: trashFile });
    assert.equal(rr.success, true);
    assert.equal(rr.data.restored, true);
    assert.equal(rr.data.path, p);
    assert.deepEqual(order, ["move-back", "suppress-remove", "ledger-restore"], "还原必须逆序");

    assert.equal(fs.existsSync(p), true);
    assert.equal(fs.readFileSync(p, "utf8"), content, "内容原样");
    assert.equal(server._dupSuppressCheck(p), false);
    const sup = JSON.parse(fs.readFileSync(path.join(dir, "strm_projection_suppress.json"), "utf8"));
    assert.equal(sup.entries.length, 0);
    const afterRec = new Store(dir).getStrmRecords();
    assert.ok(Object.prototype.hasOwnProperty.call(afterRec, keyOf), "账本键恢复");
    assert.deepEqual(afterRec[keyOf], beforeRec[keyOf], "账本条目逐字段一致");
    assert.equal(fs.existsSync(path.join(res.data.trashPath, "manifest.json")), false, "还原后清单清理");
  } finally {
    restoreEnv();
  }
});

test("E5 单条被拒不影响同批其它条目", async () => {
  const { dir, media, files, server } = makeFixture(120, "e5");
  const restoreEnv = allowDir(media);
  try {
    const note = path.join(media, "note.txt");
    fs.writeFileSync(note, "hello");
    const p = files[1];
    const res = await server.dupExecute(await prepareBatch(server, [p, note]));
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    assert.equal(res.data.rejected.length, 1);
    assert.match(res.data.rejected[0].reason, /本版只处理 \.strm/);
    assert.equal(fs.existsSync(p), false, "合法条目照常搬移");
    assert.equal(fs.existsSync(note), true, "被拒条目不动");
    assert.equal(fs.readFileSync(note, "utf8"), "hello");
    const after = new Store(dir).getStrmRecords();
    assert.equal(Object.keys(after).length, 119, "只有合法条目从账本移除");
    assert.equal(Object.values(after).some((r) => r.path === p), false);
  } finally {
    restoreEnv();
  }
});

test("E6 超批量上限整批拒绝且零写入", async () => {
  const { dir, media, files, server } = makeFixture(120, "e6");
  const restoreEnv = allowDir(media);
  try {
    const items = files.slice(0, 3).map((p) => ({ path: p, kind: "strm" }));
    const res = await server.dupExecute({ dryRun: false, confirm: "处理3", groupKey: "g6", items });
    assert.equal(res.success, false, "超限必须整批拒绝");
    assert.match(res.message, /单次最多 2 个/);
    assert.equal(fs.existsSync(path.join(dir, "strm_projection_suppress.json")), false, "零抑制清单");
    assert.equal(fs.existsSync(path.join(dir, "trash")), false, "零回收目录");
    assert.equal(fs.existsSync(path.join(dir, "dup_audit.ndjson")), false, "零审计");
    const after = new Store(dir).getStrmRecords();
    assert.equal(Object.keys(after).length, 120);
    for (const p of files.slice(0, 3)) assert.equal(fs.existsSync(p), true);
  } finally {
    restoreEnv();
  }
});

test("E7 缺 confirm 拒绝且零写入", async () => {
  const { dir, media, files, server } = makeFixture(60, "e7");
  const restoreEnv = allowDir(media);
  try {
    const p = files[0];
    const noConfirm = await server.dupExecute({ dryRun: false, groupKey: "g7", items: [{ path: p, kind: "strm" }] });
    assert.equal(noConfirm.success, false);
    assert.match(noConfirm.message, /confirm 必须精确等于 "处理1"/);

    const noFlag = await server.dupExecute({ items: [{ path: p, kind: "strm" }] });
    assert.equal(noFlag.success, false);
    assert.match(noFlag.message, /dryRun/);

    assert.equal(fs.existsSync(p), true);
    assert.equal(fs.existsSync(path.join(dir, "strm_projection_suppress.json")), false);
    assert.equal(fs.existsSync(path.join(dir, "trash")), false);
    assert.equal(fs.existsSync(path.join(dir, "dup_audit.ndjson")), false);
    assert.equal(Object.keys(new Store(dir).getStrmRecords()).length, 60);
  } finally {
    restoreEnv();
  }
});

test("E8 审计：execute/restore 字段正确，dup_audit 取最近 50 条", async () => {
  const { dir, media, files, server } = makeFixture(60, "e8");
  const restoreEnv = allowDir(media);
  try {
    const p = files[4];
    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    const manifest = readManifest(res.data.trashPath);
    const rel = manifestKey(manifest);
    const trashFile = path.join(res.data.trashPath, rel);
    const rr = await server.dupRestore({ trashPath: trashFile });
    assert.equal(rr.success, true);

    const auditFile = path.join(dir, "dup_audit.ndjson");
    const lines = fs.readFileSync(auditFile, "utf8").split("\n").filter((l) => l.trim()).map((l) => JSON.parse(l));
    assert.equal(lines.length, 2);
    const exec = lines[0];
    assert.equal(exec.action, "execute");
    assert.equal(exec.path, p);
    assert.equal(exec.trashPath, trashFile);
    assert.equal(exec.groupKey, res.groupKey);
    assert.equal(exec.ok, true);
    assert.equal(exec.error, "");
    assert.ok(!Number.isNaN(Date.parse(exec.at)));
    const rest = lines[1];
    assert.equal(rest.action, "restore");
    assert.equal(rest.path, p);
    assert.equal(rest.trashPath, trashFile);
    assert.equal(rest.groupKey, res.groupKey);
    assert.equal(rest.ok, true);
    assert.equal(rest.error, "");
    assert.ok(!Number.isNaN(Date.parse(rest.at)));

    // dup_audit GET 只返回最近 50 条。
    const extra = [];
    for (let i = 0; i < 60; i += 1) extra.push(JSON.stringify({ at: new Date().toISOString(), action: "noop", n: i }));
    fs.appendFileSync(auditFile, extra.join("\n") + "\n");
    const audit = server.dupAudit();
    assert.equal(audit.success, true);
    assert.equal(audit.data.items.length, 50);
    assert.equal(audit.data.items[49].n, 59);
  } finally {
    restoreEnv();
  }
});

test("E9 执行与还原全程零 115 调用", async () => {
  const { dir: _dir, media, files, server } = makeFixture(60, "e9");
  const restoreEnv = allowDir(media);
  let calls = 0;
  const orig = server._getClient;
  server._getClient = () => { calls += 1; throw new Error("不应调用 115"); };
  try {
    const p = files[5];
    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    const manifest = readManifest(res.data.trashPath);
    const rel = manifestKey(manifest);
    const rr = await server.dupRestore({ trashPath: path.join(res.data.trashPath, rel) });
    assert.equal(rr.success, true);
    assert.equal(calls, 0, "执行与还原不得调用 115 客户端");
  } finally {
    server._getClient = orig;
    restoreEnv();
  }
});


test("E10 M1：处理移动后 watcher 不产生 unresolved 意图", async () => {
  const{  dir, media, files, server } = makeFixture(60, "e10");
  const restoreEnv = allowDir(media);
  const watcher = server._strmDeleteWatcher;
  const origNote = watcher.noteSelfUnlink;
  const origClear = watcher.clearSelfUnlink;
  let noteCalls = 0;
  let clearCalls = 0;
  watcher.noteSelfUnlink = function (fp){  noteCalls += 1; return origNote.call(this, fp); };
  watcher.clearSelfUnlink = function (fp){  clearCalls += 1; return origClear.call(this, fp); };
  try {
    const p = files[5];
    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    assert.equal(noteCalls, 1, "移动前必须登记 self-unlink");
    assert.equal(clearCalls, 0, "成功路径不应清除登记");
    assert.equal(fs.existsSync(p), false);

    // 直接驱动 watcher 的落定复核：文件确实不存在，若无 self-unlink 登记会落 unresolved 意图。
    watcher._handleSettledPath(p);
    assert.equal(server._intents().stats().total, 0, "不得产生删除意图");
    assert.equal(fs.existsSync(path.join(dir, "strm_delete_intents.json")), false);
    assert.equal(server._resolveFailures.total, 0);
  } finally {
    watcher.noteSelfUnlink = origNote;
    watcher.clearSelfUnlink = origClear;
    restoreEnv();
  }
});

test("E11 M2：账本删除静默失败 → 整条回滚且不留 self-unlink", async () => {
  const{  dir, media, files, server } = makeFixture(60, "e11");
  const restoreEnv = allowDir(media);
  const watcher = server._strmDeleteWatcher;
  const origRemove = watcher._removeRecordByPath;
  watcher._removeRecordByPath = () =>{  /* 模拟静默吞异常：什么都没做 */ };
  try {
    const p = files[5];
    const before = new Store(dir).getStrmRecords();
    assert.equal(Object.values(before).filter((r) => r && r.path === p).length, 1);
    const res = await executeOne(server, p);
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 0);
    assert.equal(res.data.rejected.length, 1);
    assert.equal(res.data.rejected[0].path, p);
    assert.match(res.data.rejected[0].reason, /账本条目删除失败/);

    // 文件未移动、账本条目仍在、抑制清单无残留、self-unlink 已清除。
    assert.equal(fs.existsSync(p), true);
    const after = new Store(dir).getStrmRecords();
    assert.equal(Object.values(after).filter((r) => r && r.path === p).length, 1);
    assert.equal(server._dupSuppressRead().entries.length, 0);
    assert.equal(watcher._selfUnlinks.has(p), false);
    assert.equal(fs.existsSync(path.join(dir, "trash")), false, "不应创建回收批次");

    const auditFile = path.join(dir, "dup_audit.ndjson");
    const lines = fs.readFileSync(auditFile, "utf8").split("\n").filter((l) => l.trim()).map((l) => JSON.parse(l));
    assert.equal(lines.length, 1);
    assert.equal(lines[0].ok, false);
    assert.match(lines[0].error, /账本条目删除失败/);
  } finally {
    watcher._removeRecordByPath = origRemove;
    restoreEnv();
  }
});

test("E12 M3：dup_purge 无确认串拒绝且不删任何回收项", async () => {
  const{  dir, server } = makeFixture(1, "e12");
  const trashRoot = path.join(dir, "trash");
  const old1 = path.join(trashRoot, "dup-20200101-000000");
  const old2 = path.join(trashRoot, "dup-20200102-000000");
  const fresh = path.join(trashRoot, "dup-" + server._dupStamp());
  for (const d of [old1, old2, fresh]) {
    fs.mkdirSync(d,{  recursive: true });
    fs.writeFileSync(path.join(d, "x.strm"), "x\n");
  }
  const preview = await server.dupPurge({ dryRun: true });
  assert.equal(preview.success, true);
  assert.equal(preview.data.count, 2);
  assert.equal(preview.data.dirs.length, 2);
  assert.equal(fs.existsSync(old1), true);
  assert.equal(fs.existsSync(old2), true);

  const noConfirm = await server.dupPurge({});
  assert.equal(noConfirm.success, false);
  assert.match(noConfirm.message, /彻底删除2/);
  assert.equal(fs.existsSync(old1), true);
  assert.equal(fs.existsSync(old2), true);
  assert.equal(fs.existsSync(fresh), true);

  const wrong = await server.dupPurge({ confirm: "彻底删除3" });
  assert.equal(wrong.success, false);
  assert.equal(fs.existsSync(old1), true);

  const good = await server.dupPurge({ confirm: "彻底删除2" });
  assert.equal(good.success, true);
  assert.equal(good.data.purged.length, 2);
  assert.equal(fs.existsSync(old1), false);
  assert.equal(fs.existsSync(old2), false);
  assert.equal(fs.existsSync(fresh), true);
  assert.equal(server._dupBusy, false);
});

test("E13 只读组拦截：T5b/T9 在 dup_execute 被后端拒绝且零写入", async () => {
  const root = path.join(os.tmpdir(), "p115-dupexec-e13-" + process.pid);
  try { fs.rmSync(root, { recursive: true, force: true }); } catch { /* 无旧目录 */ }
  fs.mkdirSync(root, { recursive: true });
  DIRS.push(root);
  const data = path.join(root, "data");
  const media = path.join(root, "media");
  fs.mkdirSync(data, { recursive: true });
  const writeStrm = (rel) => {
    const p = path.join(media, rel);
    fs.mkdirSync(path.dirname(p), { recursive: true });
    fs.writeFileSync(p, "body:" + rel + "\n");
    return p;
  };
  const a1 = writeStrm("a/CAWB-040.strm");
  const a2 = writeStrm("b/CAWB-040.strm");
  const orphan = writeStrm("orphan-one.strm");
  const rec = (p, name, pickcode, cloudDir) => ({
    path: p, name, pickcode, cloud_dir: cloudDir,
    size: fs.statSync(p).size, mtime: fs.statSync(p).mtimeMs,
  });
  new Store(data).saveStrmRecords({
    "m1:a/CAWB-040.strm": rec(a1, "CAWB-040", "pcA1", "/cloud/a"),
    "m1:b/CAWB-040.strm": rec(a2, "CAWB-040", "pcB2", "/cloud/b"),
  });
  new Store(data).saveConfig({
    strm_mappings: [{ id: "m1", name: "media", target_dir: media, enabled: true }],
  });
  const server = new Server(new Store(data));
  LIVE.push(server);
  const restoreEnv = allowDir(media);
  try {
    const scan = await server.dupScan({ force: true });
    assert.equal(scan.success, true);
    const t5b = scan.data.groups.find((g) => g.mode === "T5b");
    assert.ok(t5b, "应扫出 T5b 组");
    const t9 = scan.data.groups.find((g) => g.mode === "T9");
    assert.ok(t9, "应扫出 T9 组");

    const ledgerFile = server.store.strmRecordsFilePath
      ? server.store.strmRecordsFilePath() : path.join(data, "strm_records.json");
    const ledgerBefore = fs.readFileSync(ledgerFile, "utf8");
    const suppressFile = path.join(data, "strm_projection_suppress.json");
    const auditFile = path.join(data, "dup_audit.ndjson");
    const trashDir = path.join(data, "trash");

    const r1 = await server.dupExecute({ dryRun: true, groupKey: t5b.groupId,
      items: [{ path: a1, kind: "strm" }] });
    assert.equal(r1.success, true);
    assert.equal(r1.data.ok, 0);
    assert.match(r1.data.rejected[0].reason, /只读.*T5b\/T6\/T7\/T9/);
    assert.equal(r1.data.confirmToken, "");
    const r2 = await server.dupExecute({ dryRun: true, items: [{ path: orphan, kind: "strm" }] });
    assert.equal(r2.success, true);
    assert.equal(r2.data.ok, 0);
    assert.match(r2.data.rejected[0].reason, /只读/);
    assert.equal(r2.data.confirmToken, "");

    assert.equal(fs.readFileSync(ledgerFile, "utf8"), ledgerBefore, "账本不得改动");
    assert.equal(fs.existsSync(suppressFile), false, "不得写抑制清单");
    assert.equal(fs.existsSync(auditFile), false, "不得写审计");
    assert.equal(fs.existsSync(trashDir), false, "不得创建回收区");
    assert.equal(fs.existsSync(a1) && fs.existsSync(a2) && fs.existsSync(orphan), true, "文件不得移动");
  } finally {
    restoreEnv();
  }
});

test("L2-E1 旧 schema 自动按当前盘面重算；组键与排序无关、令牌一次性且绑定组与数量", async () => {
  const { dir, media, files, server } = makeFixture(120, "schema");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, [files[1]]);
    const reportFile = path.join(dir, "dup_report.json");
    const report = JSON.parse(fs.readFileSync(reportFile, "utf8"));
    assert.equal(report.schemaVersion, 1);
    assert.equal(report.generatedBy, "p115assistant/dup");
    assert.ok(Number.isFinite(Date.parse(report.scannedAt)) && Number.isFinite(report.ledgerMtime));
    assert.match(report.diskFingerprint, /^[0-9a-f]{64}$/);
    const group = report.groups.find(g => g.groupId === payload.items[0].groupKey);
    assert.match(group.groupId, /^T3-[0-9a-f]{40}$/);
    assert.equal(server._dupGroupId(group.mode, group.members.slice().reverse()), group.groupId);
    const swapped = await server.dupExecute({ ...payload, items: [{ ...payload.items[0], groupKey: "fake" }] });
    assert.match(swapped.message, /confirmToken/);
    const added = await server.dupExecute({ ...payload, confirm: "处理2", items: payload.items.concat({ ...payload.items[0], path: files[2] }) });
    assert.match(added.message, /confirmToken/);
    const absent = await server.dupExecute({ ...payload, confirmToken: undefined });
    assert.match(absent.message, /confirmToken/);
    assert.equal(fs.existsSync(files[1]), true);
    fs.writeFileSync(reportFile, JSON.stringify({ ...report, schemaVersion: -1 }));
    assert.equal(server._dupReadReport(), null);
    const result = await server.dupExecute(payload);
    assert.equal(result.success, true, result.message);
    assert.equal(result.data.ok, 1);
    assert.match(result.message, /已按当前盘面重算/);
    assert.equal(JSON.parse(fs.readFileSync(reportFile, "utf8")).schemaVersion, 1);
    const replay = await server.dupExecute(payload);
    assert.equal(replay.success, false);
    assert.match(replay.message, /confirmToken/);
  } finally { unbind(); }
});

test("L2-E2 扫描后缺失一个已选成员：该项拒绝，未变且有保留副本的同组项照常移动", async () => {
  const { dir, media, files, server } = makeFixture(120, "changed");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, files.slice(1,3));
    fs.unlinkSync(files[1]);
    const changed = new Store(dir).getStrmRecords(); delete changed.k1;
    new Store(dir).saveStrmRecords(changed);
    const res = await server.dupExecute(payload);
    assert.equal(res.success, true, res.message);
    assert.equal(res.data.recomputed, true);
    assert.equal(res.data.ok, 1);
    assert.deepEqual(res.data.rejected, [{ path: files[1], reason: "文件不存在" }]);
    assert.equal(fs.existsSync(files[2]), false);
    assert.equal(fs.existsSync(files[0]), true, "保留副本不能被移动");
  } finally { unbind(); }
});

test("L2-E3 实际清理过期回收批次后仍保留投影抑制", async () => {
  const { dir, media, files, server } = makeFixture(60, "purge-suppress");
  const unbind = allowDir(media);
  try {
    server._dupStamp = () => "20200101-000000";
    const moved = await executeOne(server, files[1]);
    assert.equal(moved.data.ok, 1, moved.message);
    const projection = path.join(dir, "strm_projection_suppress.json");
    const before = fs.readFileSync(projection, "utf8");
    const purge = await server.dupPurge({ confirm: "彻底删除1" });
    assert.equal(purge.success, true, purge.message);
    assert.equal(purge.data.purged.length, 1);
    assert.equal(fs.existsSync(moved.data.trashPath), false);
    assert.equal(fs.readFileSync(projection, "utf8"), before);
    assert.equal(server._projectionBlocked(files[1]), true);
  } finally { unbind(); }
});

test("L2-E4 账本有、磁盘无不得移动；重算失败也不得继续", async () => {
  const { dir, media, files, server } = makeFixture(60, "missing-disk");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, [files[1]]);
    fs.unlinkSync(files[1]);
    const ledgerFile = server.store.strmRecordsFilePath();
    const before = fs.readFileSync(ledgerFile, "utf8");
    const res = await server.dupExecute(payload);
    assert.equal(res.success, true, res.message);
    assert.equal(res.data.ok, 0);
    assert.equal(res.data.recomputed, true);
    assert.match(res.data.rejected[0].reason, /文件不存在/);
    assert.equal(fs.readFileSync(ledgerFile, "utf8"), before);
    const next = await prepareBatch(server, [files[2]]);
    fs.unlinkSync(path.join(dir, "dup_report.json"));
    server._dupScanCurrent = async () => { throw new Error("fixture 扫描失败"); };
    const failed = await server.dupExecute(next);
    assert.equal(failed.success, false);
    assert.match(failed.message, /扫描失败/);
    assert.equal(fs.existsSync(files[2]), true);
    assert.equal(fs.existsSync(path.join(dir, "trash")), false);
    assert.equal(fs.existsSync(path.join(dir, "strm_projection_suppress.json")), false);
  } finally { unbind(); }
});

test("L2-E5 已预览的组成员被当前账本复判为跨组只读时逐条拒绝", async () => {
  const { dir, media, files, server } = makeFixture(120, "became-readonly");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, [files[1], files[2]]);
    const store = new Store(dir);
    const ledger = store.getStrmRecords();
    Object.assign(ledger.k1, { name:"CAWB-040", cloud_dir:"/cloud/a" });
    Object.assign(ledger.k9, { name:"CAWB-040", cloud_dir:"/cloud/b" });
    store.saveStrmRecords(ledger);
    const res = await server.dupExecute(payload);
    assert.equal(res.success, true, res.message);
    assert.equal(res.data.ok, 1);
    assert.match(res.data.rejected.find(r => r.path === files[1]).reason, /只读/);
    assert.equal(fs.existsSync(files[1]), true);
    assert.equal(fs.existsSync(files[2]), false);
  } finally { unbind(); }
});

test("L1 小库上限有下限：总数 10 条时上限=1，单条不被上限拦、两条整批拒绝", async () => {
  const fixture = makeFixture(10, "l1");
  const files = fixture.files;
  const server = fixture.server;
  const unbind = allowDir(fixture.media);
  try {
    // 上限 = max(1, min(50, floor(10*0.02))) = 1。
    // 若上限算成 0，单条请求会在上限检查处直接 error（success:false）；算出 1 时能进入逐条校验。
    const oneItems = [{ path: files[0], kind: "strm" }];
    const oneOpts = { dryRun: true, items: oneItems };
    const one = await server.dupExecute(oneOpts);
    assert.equal(one.success, true, "总数 10 条时单条不得被上限拒：" + one.message);
    assert.equal(one.data.rejected.some(r => /单次最多/.test(r.reason)), false, "单条不得报上限");

    // 两条 → 超上限 → 整批拒绝，且提示里的数字必须是 1（不是 0）。
    const twoItems = [{ path: files[0], kind: "strm" }, { path: files[1], kind: "strm" }];
    const twoOpts = { dryRun: false, confirm: "处理2", items: twoItems };
    const two = await server.dupExecute(twoOpts);
    assert.equal(two.success, false);
    assert.match(two.message, /单次最多 1 个/);
    assert.equal(fs.existsSync(files[0]), true, "拒绝时不得移动任何文件");
    assert.equal(fs.existsSync(files[1]), true, "拒绝时不得移动任何文件");
  } finally { unbind(); }
});

test("L2 小库上限有下限：总数 3 条时仍允许处理 1 个", async () => {
  const fixture = makeFixture(3, "l2");
  const files = fixture.files;
  const server = fixture.server;
  const unbind = allowDir(fixture.media);
  try {
    // 上限 = max(1, min(50, floor(3*0.02))) = 1（没有下限时为 0 → 任何执行都被拒）。
    const oneItems = [{ path: files[0], kind: "strm" }];
    const oneOpts = { dryRun: true, items: oneItems };
    const one = await server.dupExecute(oneOpts);
    assert.equal(one.success, true, "总数 3 条时单条不得被上限拒：" + one.message);
    assert.equal(one.data.rejected.some(r => /单次最多/.test(r.reason)), false, "单条不得报上限");

    const twoItems = [ { path: files[0], kind: "strm" },  { path: files[1], kind: "strm" }];
    const twoOpts = { dryRun: false, confirm: "处理2", items: twoItems };
    const two = await server.dupExecute(twoOpts);
    assert.equal(two.success, false);
    assert.match(two.message, /单次最多 1 个/);
  } finally { unbind(); }
});
