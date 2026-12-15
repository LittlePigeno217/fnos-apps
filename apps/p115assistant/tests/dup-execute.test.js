"use strict";

/**
 * 查重执行：直接删除 .strm、清账本及审计。
 * 安全顺序：①抑制清单 → ②直接 unlink → ③删除并回读账本。
 * 全部在 os.tmpdir() 内构造，不触碰真实媒体目录，不调用 115。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

// dup_audit 已下线：测试直接读审计文件（最近 N 行），断言语义不变。
function auditItems(dir, limit = 50) {
  const file = path.join(dir, "dup_audit.ndjson");
  if (!fs.existsSync(file)) return [];
  return fs.readFileSync(file, "utf8").split("\n").filter((line) => line.trim())
    .slice(-Math.max(1, limit)).map((line) => JSON.parse(line));
}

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
    records["k" + i] = { path: p, pickcode: i < 8 ? "sharedsource" : "pc" + i, source_cid:"42", mapping_id:"m1", target_dir:media, cloud_dir:"/cloud", size: fs.statSync(p).size, mtime: fs.statSync(p).mtimeMs };
    files.push(p);
  }
  new Store(dir).saveStrmRecords(records);
  new Store(dir).saveConfig({enabled:true,strm_reverse_delete:false,strm_mappings:[{id:"m1",target_dir:media,source_cid:"42",source_path:"/cloud",enabled:true}]});
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return { dir, media, files, server };
}

async function prepareBatch(server, paths) {
  const scan = await server.dupScan();
  assert.equal(scan.success, true, scan.message);
  return {scope:"local",items:paths.map(p => ({path:p,groupKey:scan.data.groups.find(g=>g.files.some(f=>f.path===p))?.groupKey || ""}))};
}
// 保持原回收、审计断言；旧汇总字段由测试适配器从 V2 逐项结果及审计路径计算。
async function summarize(server, payload){
  const r = await server.dupExecute(payload);
  if (r.success) {
    const rows = r.data.results;
    r.data = {...r.data,ok:rows.filter(x=>x.ok).length,rejected:rows.filter(x=>!x.ok)};
  }
  return r;
}
async function executeOne(server, filePath) {
  const payload = await prepareBatch(server, [filePath]);
  const legacyPayload = { items: payload.items };   // 单条走旧契约（不带 scope），保持既有语义
  return Object.assign(await summarize(server,legacyPayload), {groupKey:payload.items[0].groupKey});
}

test("E1 执行顺序严格为 ①抑制清单 → ②unlink → ③删账本 → ④回读", async () => {
  const { dir, media, files, server } = makeFixture(60, "e1");
  const restoreEnv = allowDir(media);
  try {
    const p = files[1];
    const order = [];
    const oAdd = server._dupSuppressAdd.bind(server);
    server._dupSuppressAdd = (fp, gk) => { order.push("suppress"); return oAdd(fp, gk); };
    const oDel = server._strmDeleteWatcher._removeRecordByPath.bind(server._strmDeleteWatcher);
    server._strmDeleteWatcher._removeRecordByPath = (fp) => { order.push("ledger"); return oDel(fp); };
    const readLedger = server._dupReadLedger.bind(server);
    server._dupReadLedger = function(requirePresent){ if (requirePresent) order.push("readback"); return readLedger(requirePresent); };
    const originalUnlink = fs.unlinkSync;
    fs.unlinkSync = function(target){ if (target === p) order.push("unlink"); return originalUnlink.apply(this,arguments); };
    let res;
    try { res = await executeOne(server, p); } finally { fs.unlinkSync = originalUnlink; }
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    assert.deepEqual(order, ["suppress", "unlink", "ledger", "readback"], "文件删除成功后才清账并回读");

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

test("E3 直接删除文件，账本条目清除且不产生回收目录", async () => {
  const {dir,media,files,server} = makeFixture(60,"e3");
  const done = allowDir(media);
  try {
    const p = files[2];
    const r = await executeOne(server,p);
    assert.equal(r.success,true,r.message);
    assert.equal(r.data.results[0].local,"deleted");
    assert.throws(()=>fs.statSync(p),{code:"ENOENT"});
    assert.equal(Object.values(new Store(dir).getStrmRecords()).some(row=>row.path===p),false);
    assert.equal(fs.existsSync(path.join(dir,"trash")),false);
    assert.equal(server._projectionBlocked(p),true);
  } finally { done(); }
});

test("E4 旧还原入口明确拒绝，不移动历史文件或制造新文件", async () => {
  const {dir,files,server} = makeFixture(3,"e4");
  const old = path.join(dir,"trash","dup-20200101-000000","old.strm");
  fs.mkdirSync(path.dirname(old),{recursive:true});fs.writeFileSync(old,"historical body");
  const r = await server.dupRestore({trashPath:old});
  assert.equal(r.success,false); assert.match(r.message,/无法还原/);
  assert.equal(fs.readFileSync(old,"utf8"),"historical body");
  assert.ok(files.every(f=>fs.existsSync(f)));
  assert.equal(auditItems(dir).length,0);
});

test("E5 单条被拒不影响同批其它条目", async () => {
  const { dir, media, files, server } = makeFixture(120, "e5");
  const restoreEnv = allowDir(media);
  try {
    const note = path.join(media, "note.txt");
    fs.writeFileSync(note, "hello");
    const p = files[1];
    const res = await summarize(server, await prepareBatch(server, [p, note]));
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    assert.equal(res.data.rejected.length, 1);
    assert.match(res.data.rejected[0].reason, /仅支持绝对路径的 \.strm/);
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
    const res = await server.dupExecute({ items });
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

test("E7 旧确认与预览请求拒绝且零写入", async () => {
  const { dir, media, files, server } = makeFixture(60, "e7");
  const restoreEnv = allowDir(media);
  try {
    const p = files[0];
    const noConfirm = await server.dupExecute({ dryRun: false, groupKey: "g7", items: [{ path: p, kind: "strm" }] });
    assert.equal(noConfirm.success, false);
    assert.match(noConfirm.message, /页面版本过旧/);

    const oldPreview = await server.dupExecute({ dryRun:true, items:[{path:p}] });
    assert.equal(oldPreview.success, false);
    assert.match(oldPreview.message, /页面版本过旧/);

    assert.equal(fs.existsSync(p), true);
    assert.equal(fs.existsSync(path.join(dir, "strm_projection_suppress.json")), false);
    assert.equal(fs.existsSync(path.join(dir, "trash")), false);
    assert.equal(fs.existsSync(path.join(dir, "dup_audit.ndjson")), false);
    assert.equal(Object.keys(new Store(dir).getStrmRecords()).length, 60);
  } finally {
    restoreEnv();
  }
});

test("E8 成功审计标注 unlinked、cloud，仍只返回最近 50 条", async () => {
  const {dir,media,files,server}=makeFixture(60,"e8"); const done=allowDir(media);
  try {
    const p=files[4], r=await executeOne(server,p);
    assert.equal(r.data.ok,1);
    const auditFile=path.join(dir,"dup_audit.ndjson");
    const entries=fs.readFileSync(auditFile,"utf8").trim().split("\n").map(JSON.parse);
    assert.equal(entries.length,1);
    const a=entries[0];
    assert.equal(a.action,"execute");assert.equal(a.path,p);assert.equal(a.groupKey,r.groupKey);
    assert.equal(a.ok,true);assert.equal(a.error,"");assert.ok(Number.isFinite(Date.parse(a.at)));
    assert.equal(a.deleted,"unlinked");assert.equal(a.cloud,"n/a");assert.equal(a.trashPath,undefined);
    const extra=Array.from({length:60},(_,n)=>JSON.stringify({action:"noop",n}));
    fs.appendFileSync(auditFile,extra.join("\n")+"\n");
    const page=auditItems(dir,50);assert.equal(page.length,50);assert.equal(page[49].n,59);
  } finally { done(); }
});

test("E9 直接删除及废弃的还原请求全程零 115 调用", async () => {
  const {media,files,server}=makeFixture(60,"e9");const done=allowDir(media);
  let calls=0;server._getClient=()=>{calls++;throw Error("不应访问 115");};
  try {
    assert.equal((await executeOne(server,files[5])).data.ok,1);
    assert.equal((await server.dupRestore({})).success,false);
    assert.equal(calls,0);
  } finally { done(); }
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

test("E11 清账静默失败返回部分失败，保留抑制和审计且不触发网盘", async () => {
  const {dir,media,files,server} = makeFixture(60,"e11");
  const done = allowDir(media), store = new Store(dir), p = files[5];
  const watcher=server._strmDeleteWatcher, before=store.getStrmRecords();
  let handoffs=0;
  watcher._removeRecordByPath = () => { assert.equal(fs.existsSync(p),false); /* 模拟内部写入失败静默 */ };
  watcher._handleSettledPath = () => { handoffs++; return true; };
  try {
    store.updateConfig({strm_reverse_delete:true});
    const res = await executeOne(server,p);
    assert.equal(res.success,true,res.message);
    assert.equal(res.data.ok,0);
    const result = res.data.rejected[0];
    assert.equal(result.path,p); assert.equal(result.ok,false); assert.equal(result.local,"deleted");
    assert.equal(result.ledger,"failed"); assert.equal(result.cloud,"skipped");
    assert.match(result.reason,/文件已删，记录未删.*未触发网盘删除/);
    assert.throws(()=>fs.statSync(p),{code:"ENOENT"});
    assert.deepEqual(store.getStrmRecords(),before);
    assert.equal(server._projectionBlocked(p),true);
    assert.equal(server._dupSuppressedEntry(p).cloudDelete,"skipped");
    assert.equal(server._dupSuppressedEntry(p).selfDeleted,true,"缺省按仅本地处理，必须带标记");
    assert.equal(handoffs,0);assert.equal(server._intents().stats().total,0);
    assert.equal(fs.existsSync(path.join(dir,"trash")),false);
    const audit = auditItems(dir)[0];
    assert.equal(audit.path,p);assert.equal(audit.ok,false);assert.equal(audit.deleted,"unlinked");
    assert.equal(audit.ledger,"failed");assert.equal(audit.error,result.reason);
  } finally { done(); }
});

test("E12 旧 purge 请求无论预览还是确认都不触碰历史目录", async () => {
  const {dir,server}=makeFixture(3,"purge-legacy");
  const old=path.join(dir,"trash","dup-20200101-000000","old.strm");
  fs.mkdirSync(path.dirname(old),{recursive:true});fs.writeFileSync(old,"legacy");
  for(const params of [{},{dryRun:true},{confirm:"彻底删除1"}]){
    const r=await server.dupPurge(params);assert.equal(r.success,false);assert.match(r.message,/历史删除记录不受影响/);
    assert.equal(fs.readFileSync(old,"utf8"),"legacy");
  }
});

test("E13 旧只读类别进入新组，但非组成员、库外路径仍拒绝且零写入", async () => {
  const {dir,media,files,server}=makeFixture(60,"former-readonly");
  const done=allowDir(media);
  try {
    const store=new Store(dir), ledger=store.getStrmRecords();
    Object.assign(ledger.k15,{name:"CAWB-040",pickcode:"other15"});
    Object.assign(ledger.k16,{name:"CAWB-040",pickcode:"other16"});
    store.saveStrmRecords(ledger);
    const orphan=path.join(media,"orphan.strm"); fs.writeFileSync(orphan,"orphan");
    const payload=await prepareBatch(server,[files[15]]);
    assert.ok(payload.items[0].groupKey);
    const rejected=await server.dupExecute({items:[{path:orphan,groupKey:payload.items[0].groupKey}]});
    assert.equal(rejected.data.results[0].ok,false);
    assert.equal(fs.existsSync(orphan),true);
    assert.equal(fs.existsSync(path.join(dir,"trash")),false);
    assert.equal(fs.existsSync(path.join(dir,"strm_projection_suppress.json")),false);
    assert.equal(fs.existsSync(path.join(dir,"dup_audit.ndjson")),false);
    assert.deepEqual(store.getStrmRecords(),ledger);
    assert.equal((await summarize(server,payload)).data.ok,1);
  } finally { done(); }
});

test("L2-E1 旧 schema 重算、组键稳定、错误组键或重复执行均不再次移动", async () => {
  const {dir,media,files,server}=makeFixture(120,"schema");
  const done=allowDir(media);
  try {
    const payload=await prepareBatch(server,[files[1]]);
    const reportFile=path.join(dir,"dup_report.json");
    const report=JSON.parse(fs.readFileSync(reportFile,"utf8"));
    assert.equal(report.schemaVersion,2);
    assert.ok(Number.isFinite(Date.parse(report.scannedAt)) && Number.isFinite(report.ledgerMtime));
    const group=report.groups.find(g=>g.groupKey===payload.items[0].groupKey);
    assert.match(group.groupKey,/^[0-9a-f]{40}$/);
    assert.equal(server._dupGroupId(group.files.slice().reverse()),group.groupKey);
    const swapped=await server.dupExecute({items:[{...payload.items[0],groupKey:"fake"}]});
    assert.match(swapped.data.results[0].reason,/分组已变化/);
    assert.equal(fs.existsSync(files[1]),true);
    fs.writeFileSync(reportFile,JSON.stringify({...report,schemaVersion:1}));
    assert.equal(server._dupReadReport(),null);
    assert.equal((await server.dupReport()).data.schemaVersion,2);
    assert.equal((await summarize(server,payload)).data.ok,1);
    assert.match((await server.dupExecute(payload)).data.results[0].reason,/文件不存在/);
  } finally { done(); }
});

test("L2-E2 扫描后缺失一个已选成员：该项拒绝，未变且有保留副本的同组项照常移动", async () => {
  const { dir, media, files, server } = makeFixture(120, "changed");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, files.slice(1,3));
    fs.unlinkSync(files[1]);
    const changed = new Store(dir).getStrmRecords(); delete changed.k1;
    new Store(dir).saveStrmRecords(changed);
    const res = await summarize(server,payload);
    assert.equal(res.success, true, res.message);
    assert.equal(res.data.ok, 1);
    assert.deepEqual(res.data.rejected, [{ path:files[1],ok:false,local:"failed",cloud:"n/a",reason:"文件不存在",code:"rejected" }]);
    assert.equal(fs.existsSync(files[2]), false);
    assert.equal(fs.existsSync(files[0]), true, "保留副本不能被移动");
  } finally { unbind(); }
});

test("L2-E3 直接删除后抑制持久，废弃清理不解除抑制", async () => {
  const {dir,media,files,server}=makeFixture(60,"suppress");const done=allowDir(media);
  try {
    assert.equal((await executeOne(server,files[1])).data.ok,1);
    const projection=path.join(dir,"strm_projection_suppress.json");const before=fs.readFileSync(projection,"utf8");
    assert.equal((await server.dupPurge({confirm:"彻底删除1"})).success,false);
    assert.equal(fs.readFileSync(projection,"utf8"),before);
    assert.equal(server._projectionBlocked(files[1]),true);
    assert.equal(fs.existsSync(path.join(dir,"trash")),false);
  } finally { done(); }
});

test("L2-E4 账本有、磁盘无不得移动；重算失败也不得继续", async () => {
  const { dir, media, files, server } = makeFixture(60, "missing-disk");
  const unbind = allowDir(media);
  try {
    const payload = await prepareBatch(server, [files[1]]);
    fs.unlinkSync(files[1]);
    const ledgerFile = server.store.strmRecordsFilePath();
    const before = fs.readFileSync(ledgerFile, "utf8");
    const res = await summarize(server,payload);
    assert.equal(res.success, true, res.message);
    assert.equal(res.data.ok, 0);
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

test("L2-E5 分组扩大后旧组键逐条拒绝，不把新分组当旧选择执行", async () => {
  const {dir,media,files,server}=makeFixture(120,"grew");
  const done=allowDir(media);
  try {
    const payload=await prepareBatch(server,[files[1],files[2]]);
    const store=new Store(dir), ledger=store.getStrmRecords();
    ledger.k9.pickcode=ledger.k1.pickcode;
    store.saveStrmRecords(ledger);
    const r=await summarize(server,payload);
    assert.equal(r.success,true);
    assert.equal(r.data.ok,0);
    assert.equal(r.data.rejected.length,2);
    for (const result of r.data.rejected) assert.match(result.reason,/分组已变化/);
    assert.ok(fs.existsSync(files[1]) && fs.existsSync(files[2]));
  } finally { done(); }
});

for (const [number,total] of [[1,10],[2,3]]) {
  test(`L${number} 小库 ${total} 条：单条允许、两条整批拒绝`, async () => {
    const {files,media,server}=makeFixture(total,"small"+total);
    const done=allowDir(media);
    try {
      const payload=await prepareBatch(server,files.slice(0,2));
      const bigger=await server.dupExecute(payload);
      assert.equal(bigger.success,false);
      assert.match(bigger.message,/单次最多 1 个/);
      assert.ok(files.slice(0,2).every(p=>fs.existsSync(p)));
      const single=await server.dupExecute({items:payload.items.slice(0,1)});
      assert.equal(single.success,true);
      assert.equal(single.data.results[0].ok,true);
      assert.equal(fs.existsSync(files[0]),false);
    } finally { done(); }
  });
}

for (const [tag, reverse, missing, expected] of [["off",false,false,"n/a"],["on",true,false,"skipped"],["no-coords",true,true,"skipped"]]) {
  test(`V2-${tag} 回收和监听器边界`, async () => {
    const {dir,media,files,server} = makeFixture(60, tag);
    const done = allowDir(media), watcher = server._strmDeleteWatcher, selected = files[1];
    let direct = 0, queued = 0;
    server._getClient = () => { direct++; throw Error("不得在查重调用栈访问 115"); };
    watcher._scheduleDrain = () => { queued++; };
    try {
      const store = new Store(dir), config = store.getConfig(), records = store.getStrmRecords();
      if (missing) delete records.k1.source_cid;
      store.saveStrmRecords(records);
      store.saveConfig({...config,strm_reverse_delete:reverse});
      const payload = await prepareBatch(server,[selected]);
      assert.ok(payload.items[0].groupKey);
      const result = await server.dupExecute({ items: payload.items });   // 单条旧契约（不带 scope）
      assert.equal(result.success,true,result.message);
      assert.equal(result.data.results[0].local,"deleted");
      assert.equal(result.data.results[0].cloud,expected);
      assert.equal(fs.existsSync(selected),false);
      watcher._handleSettledPath(selected);
      assert.equal(direct,0);
      assert.equal(server._intents().stats().total,expected==="pending"?1:0);
      assert.equal(watcher._selfUnlinks.has(selected),expected!=="pending");
      const auditRow=auditItems(dir)[0];
      assert.equal(auditRow.cloudDelete,expected==="pending"?"pending":"skipped");
      assert.equal(auditRow.cloud,expected);
      assert.equal(auditRow.deleted,"unlinked");
      assert.equal(fs.existsSync(path.join(dir,"trash")),false);
      if (expected==="pending") {
        const intent = server._intents().get(selected);
        assert.equal(intent.pickcode,"sharedsource");
        assert.equal(intent.source_cid,"42");
        assert.equal(intent.cloud_dir,"/cloud");
        const tombstone = watcher.tombstoneFor(selected);
        assert.ok(tombstone?.dup_exact);
        assert.equal(tombstone.name, "", "不得给查重来源保留文件名回退");
        assert.ok(queued<=1,"重复事件不得重复排队");
      } else assert.equal(watcher.tombstoneFor(selected),null);
    } finally { done(); }
  });
}

test("V2 查重墓碑找不到明确 pickcode 时不回退到同名文件", async () => {
  const {dir,media,files,server}=makeFixture(60,"exact");
  const config=new Store(dir).getConfig();
  let listing=0, deleted=0;
  server._getClient=()=>({
    async getDirList(){ listing++;return [{fid:"77",n:"same.mkv",pc:"different"}]; },
    async deleteFile(){ deleted++;throw Error("不能按名字删"); },
  });
  const res=await server._strmDeleteWatcher._deleteTrackedEntry(files[1],{
    mapping_id:"m1",cloud_dir:"/cloud",source_cid:"42",pickcode:"expected",name:"same.mkv",dup_exact:true
  },config);
  assert.equal(res,"absent");assert.equal(listing,1);assert.equal(deleted,0);
});

test("V2 没有保留副本闸门，整组可以直接删除", async () => {
  const {dir,media,files,server}=makeFixture(110,"whole");
  const done=allowDir(media);
  try {
    const store=new Store(dir),ledger=store.getStrmRecords();
    for(let i=2;i<8;i++)ledger["k"+i].pickcode="pc"+i;
    store.saveStrmRecords(ledger);
    const payload=await prepareBatch(server,files.slice(0,2));
    assert.equal(payload.items[0].groupKey,payload.items[1].groupKey);
    const r=await server.dupExecute(payload);
    assert.equal(r.success,true,r.message);
    assert.equal(r.data.results.length,2);
    assert.ok(r.data.results.every(x=>x.ok && x.local==="deleted"));
    assert.ok(files.slice(0,2).every(x=>!fs.existsSync(x)));
    assert.equal(server._intents().stats().total,0);
  } finally { done(); }
});

test("直接 unlink 失败时回滚账本及抑制，不交给反向删除", async () => {
  const {dir,media,files,server}=makeFixture(60,"unlink-error"); const done=allowDir(media);
  const selected=files[1], realUnlink=fs.unlinkSync;
  let attempted=0, handoffs=0;
  server._strmDeleteWatcher._handleSettledPath=()=>{handoffs++;return true;};
  try {
    const store=new Store(dir),before=store.getStrmRecords();
    store.saveConfig({...store.getConfig(),strm_reverse_delete:true});
    fs.unlinkSync=function(file){
      if(file===selected){attempted++;throw Object.assign(Error("模拟失败"),{code:"EPERM"});}
      return realUnlink.apply(this,arguments);
    };
    const result=await executeOne(server,selected);
    assert.equal(attempted,1);assert.equal(result.data.results[0].local,"failed");
    assert.match(result.data.results[0].reason,/模拟失败/);
    assert.ok(fs.statSync(selected).isFile());assert.deepEqual(store.getStrmRecords(),before);
    assert.equal(server._projectionBlocked(selected),false);
    assert.equal(handoffs,0);assert.equal(server._intents().stats().total,0);
    assert.equal(fs.existsSync(path.join(dir,"trash")),false);
    assert.equal(auditItems(dir)[0].deleted,undefined);
  } finally {fs.unlinkSync=realUnlink;done();}
});

test("dup_cloud_status 按路径返回意图/墓碑状态，缺失或损坏只读且不动文件", () => {
  const {dir,files,server}=makeFixture(7,"cloud-status");
  const [a,b,c,d,e,f,g]=files;
  const intent=path.join(dir,"strm_delete_intents.json"), tomb=path.join(dir,"strm_delete_tombstones.json");
  const i=JSON.stringify({entries:{[a]:{state:"deleted"},[b]:{state:"pending"},[c]:{state:"unresolved",last_error:"坐标不足"},[e]:{state:"absent"}}});
  const t=JSON.stringify({[b]:{state:"pending_confirm",last_error:"需人工确认"},[d]:{state:"failed",last_error:"配额不足"},[f]:{state:"pending"}});
  fs.writeFileSync(intent,i); fs.writeFileSync(tomb,t);
  server._getClient=()=>{throw Error("查询不得访问客户端");};
  assert.deepEqual(server.dupCloudStatus({paths:[a,b,c,d,e,f,g,b]}).data.items,[
    {path:a,cloud:"done"},{path:b,cloud:"pending",reason:"需人工确认"},
    {path:c,cloud:"failed",reason:"坐标不足"},{path:d,cloud:"failed",reason:"配额不足"},
    {path:e,cloud:"done",reason:"网盘文件已不存在"},{path:f,cloud:"pending"},{path:g,cloud:"unknown"},
  ]);
  assert.equal(fs.readFileSync(intent,"utf8"),i); assert.equal(fs.readFileSync(tomb,"utf8"),t);
  fs.writeFileSync(intent,"{bad");const entries=fs.readdirSync(dir).sort();
  assert.deepEqual(server.dupCloudStatus({paths:[a]}).data.items,[{path:a,cloud:"unknown"}]);
  assert.deepEqual(fs.readdirSync(dir).sort(),entries);assert.equal(fs.readFileSync(intent,"utf8"),"{bad");
  for(const payload of [{paths:[]},{paths:["x.strm"]},{paths:Array(51).fill(a)}]) assert.equal(server.dupCloudStatus(payload).success,false);
});

test("批量删三个文件：三条 path 的账本记录全部清理、其它条目保留", async () => {
  const {dir,media,files,server}=makeFixture(150,"ledger-batch");
  const done=allowDir(media);
  try {
    const selected=files.slice(0,3),store=new Store(dir),before=store.getStrmRecords();
    const payload=await prepareBatch(server,selected);
    assert.equal(new Set(payload.items.map(x=>x.groupKey)).size,1);
    const res=await server.dupExecute(payload);
    assert.equal(res.success,true,res.message);
    assert.deepEqual(res.data.results.map(row=>[row.path,row.ok,row.local]),selected.map(path=>[path,true,"deleted"]));
    for (const path of selected) assert.throws(()=>fs.statSync(path),{code:"ENOENT"});
    const after=store.getStrmRecords();
    assert.deepEqual(after,Object.fromEntries(Object.entries(before).filter(([,rec])=>!selected.includes(rec.path))));
    assert.equal(auditItems(dir).filter(row=>row.ok && row.deleted==="unlinked").length,3);
  } finally { done(); }
});

// ── 卡片：拒绝文案拆分（同步中 / 上传中 / 有历史记录），拦截行为不变 ──
test("拒绝原因分三条：同步中、上传中、历史记录各不相同，且文件均未被删除", async () => {
  const{  files, server } = makeFixture(3, "blkmsg");
  const p = files[0];

  // A) 同步在跑
  server._strmBusy = true;
  const a = await server.dupExecute({ items: [{ path: p, groupKey: "" }] });
  assert.equal(a.success, true, a.message);
  assert.match(a.data.results[0].reason, /当前有同步任务在运行/);
  server._strmBusy = false;

  // B) 上传在跑
  const origActive = server._uploadWorker.active;
  server._uploadWorker.active = () => true;
  const b = await server.dupExecute({ items: [{ path: p, groupKey: "" }] });
  assert.match(b.data.results[0].reason, /当前有上传任务在运行/);
  server._uploadWorker.active = origActive;

  // C) 该路径有历史移除记录（抑制清单）
  server._dupSuppressAdd(p, "g1",{  cloudDelete: "skipped", coords: null });
  const c = await server.dupExecute({ items: [{ path: p, groupKey: "" }] });
  assert.match(c.data.results[0].reason, /历史删除记录/);
  assert.match(c.data.results[0].reason, /排除清单/, "要指到用户能操作的入口");

  // 拦截行为不变：三次都被拒，文件始终在
  for (const r of [a, b, c]) assert.equal(r.data.results[0].ok, false);
  assert.equal(fs.existsSync(p), true, "被拒时不得删除文件");
});

// ── noCloud（仅删本地）：逐条语义、守卫不绕过、混批可区分 ──
test("N1 noCloud=true + 反向删除开启 → 只删本地、网盘零删除、留痕", async () => {
  const fixture = makeFixture(3, "nocloud-on");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const p = files[0];
  const r = await server.dupExecute({ items: [{ path: p, groupKey: gk, noCloud: true }] });
  assert.equal(r.success, true, r.message);
  const row = r.data.results[0];
  assert.equal(row.ok, true, row.reason);
  assert.equal(row.local, "deleted");
  assert.match(String(row.reason || ""), /按用户要求仅删本地/);
  assert.equal(fs.existsSync(p), false);
  assert.notEqual(row.cloud, "pending", "noCloud 不得把网盘交给反向删除");
  const sup = server._dupSuppressedEntry(p);
  assert.ok(sup, "抑制项仍要写（防止投影重建）");
  assert.equal(sup.cloudDelete, "skipped", "抑制项必须标 skipped，不能 pending");
});

test("N2 noCloud 缺省 + 反向删除开启 → 按「仅本地」处理（安全默认，网盘零删除）", async () => {
  const fixture = makeFixture(3, "nocloud-off");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[1])).groupKey;
  const p = files[1];
  const r = await server.dupExecute({ items: [{ path: p, groupKey: gk }] });
  assert.equal(r.success, true, r.message);
  const row = r.data.results[0];
  assert.equal(row.ok, true, row.reason);
  assert.equal(fs.existsSync(p), false);
  assert.match(String(row.reason || ""), /按用户要求仅删本地/, "缺省必须是仅本地语义");
  assert.notEqual(row.cloud, "pending", "缺省不得把网盘交给反向删除");
  const sup = server._dupSuppressedEntry(p);
  assert.ok(sup, "抑制项仍要写");
  assert.equal(sup.selfDeleted, true, "要带「查重自己删的」标记，反向删除据此跳过");
  assert.equal(sup.cloudDelete, "skipped");
});

test("N3 超过单批上限 → 整批被拒且零删除", async () => {
  const fixture = makeFixture(60, "limit");
  const files = fixture.files; const server = fixture.server;
  const scan = await server.dupScan();
  const gk = scan.data.groups[0].groupKey;
  const items = [];
  for (let i = 0; i < 60; i += 1) items.push({ path: files[i], groupKey: gk });
  const before = files.map((f) => fs.existsSync(f));
  const r = await server.dupExecute({ items: items });
  assert.equal(r.success, false);
  assert.match(r.message, /单次最多/);
  const after = files.map((f) => fs.existsSync(f));
  assert.deepEqual(after, before, "被拒时不得删除任何文件");
});

test("N4 混批：noCloud 与缺省各自按自己的语义执行，逐条可区分", async () => {
  const fixture = makeFixture(120, "mixed");   // 需 ≥100 条账本，动态上限才 ≥2
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const r = await server.dupExecute({ scope: "local", items: [{ path: files[0], groupKey: gk, noCloud: true }, { path: files[1], groupKey: gk }] });
  assert.equal(r.success, true, r.message);
  const a = r.data.results[0]; const b = r.data.results[1];
  assert.equal(a.ok, true);
  assert.match(String(a.reason || ""), /按用户要求仅删本地/);
  assert.match(String(b.reason || ""), /按用户要求仅删本地/);   // 整批 scope=local：两条都仅删本地
  assert.equal(r.data.scope, "local");
  assert.equal(r.data.summary.localDeleted, 2);
  assert.equal(r.data.summary.cloudQueued, 0);
  assert.equal(fs.existsSync(files[0]), false);
  assert.equal(fs.existsSync(files[1]), false);
});

test("N5 被拦截的 item 不影响同批其它 item，且失败原因可区分", async () => {
  const fixture = makeFixture(120, "mixed-bad");
  const files = fixture.files; const server = fixture.server;
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const r = await server.dupExecute({ scope: "local", items: [{ path: "relative/x.strm", groupKey: gk }, { path: files[0], groupKey: gk }] });
  assert.equal(r.success, true, r.message);
  const bad = r.data.results[0]; const good = r.data.results[1];
  assert.equal(bad.ok, false);
  assert.equal(bad.code, "invalid_path", "失败要给出机器可读的原因码");
  assert.equal(good.ok, true);
  assert.equal(fs.existsSync(files[0]), false, "同批合法条目应照常执行");
});


// ── 显式 scope（批量必选）：local / cloud / 缺失与非法一律拒绝 ──
test("S1 批量缺 scope → 被拒且零变更", async () => {
  const fixture = makeFixture(120, "scope-missing");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const before = files.map((f) => fs.existsSync(f));
  const r = await server.dupExecute({ items: [{ path: files[0], groupKey: gk }, { path: files[1], groupKey: gk }] });
  assert.equal(r.success, false);
  assert.match(r.message, /请先选择删除范围/);
  assert.deepEqual(files.map((f) => fs.existsSync(f)), before, "被拒时不得改动任何文件");
});

test("S2 scope=local + 全局反向删除开启 → 网盘零删除、台账留仅本地记录", async () => {
  const fixture = makeFixture(120, "scope-local");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const r = await server.dupExecute({ scope: "local", items: [{ path: files[0], groupKey: gk }, { path: files[1], groupKey: gk }] });
  assert.equal(r.success, true, r.message);
  assert.equal(r.data.scope, "local");
  assert.equal(r.data.summary.localDeleted, 2);
  assert.equal(r.data.summary.cloudQueued, 0, "仅本地不得排队网盘删除");
  for (const row of r.data.results) { assert.match(String(row.reason || ""), /按用户要求仅删本地/); }
  for (const p of [files[0], files[1]]) {
    const sup = server._dupSuppressedEntry(p);
    assert.ok(sup);
    assert.equal(sup.cloudDelete, "skipped");
  }
});

test("S3 scope=cloud + 全局反向删除关闭 → 被拒且零变更", async () => {
  const fixture = makeFixture(120, "scope-cloud-off");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: false });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const before = files.map((f) => fs.existsSync(f));
  const r = await server.dupExecute({ scope: "cloud", items: [{ path: files[0], groupKey: gk }, { path: files[1], groupKey: gk }] });
  assert.equal(r.success, false);
  assert.match(r.message, /当前未开启联动删网盘/);
  assert.deepEqual(files.map((f) => fs.existsSync(f)), before);
});

test("S4 scope=cloud + 全局开启 → 按原语义连带删网盘（回归）", async () => {
  const fixture = makeFixture(120, "scope-cloud-on");
  const files = fixture.files; const server = fixture.server;
  server.store.updateConfig({ strm_reverse_delete: true });
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const r = await server.dupExecute({ scope: "cloud", items: [{ path: files[0], groupKey: gk }, { path: files[1], groupKey: gk }] });
  assert.equal(r.success, true, r.message);
  assert.equal(r.data.scope, "cloud");
  for (const row of r.data.results) { assert.doesNotMatch(String(row.reason || ""), /按用户要求仅删本地/); }
});

test("S5 scope 非法值（both / 空串 / 数字）→ 被拒且零变更", async () => {
  const fixture = makeFixture(120, "scope-bad");
  const files = fixture.files; const server = fixture.server;
  const scan = await server.dupScan();
  const gk = scan.data.groups.find((g) => g.files.some((f) => f.path === files[0])).groupKey;
  const before = files.map((f) => fs.existsSync(f));
  const bads = ["both", "", 1, null, false];
  for (const bad of bads) {
    const r = await server.dupExecute({ scope: bad, items: [{ path: files[0], groupKey: gk }, { path: files[1], groupKey: gk }] });
    assert.equal(r.success, false, "非法 scope 必须拒绝：" + JSON.stringify(bad));
    assert.match(r.message, /删除范围/);
  }
  assert.deepEqual(files.map((f) => fs.existsSync(f)), before, "被拒时不得改动任何文件");
});
