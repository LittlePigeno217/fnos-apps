"use strict";

/**
 * 查重只读版：T1 同路径 / T4 同内容 / T3 同源 / T6 同片不同清晰度。
 * 只扫描与展示，不删除、不移动、不调用 115。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const cp = require("node:child_process");

const{  Store } = require("../fnos/app/server/store");
const{  Server } = require("../fnos/app/server/server");
const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

const LIVE = [];
const DIRS = [];

test.after(() => {
  for (const s of LIVE) {
    try{  s._strmDeleteWatcher.stop(); } catch{  /* 忽略 */ }
    try{  if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch{  /* 忽略 */ }
    try{  s._fileWatcher.stop(); } catch{  /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try{  fs.rmSync(dir,{  recursive: true, force: true }); } catch{  /* 忽略 */ }
  }
});

function fnSourceFor(src, name) {
  const re = new RegExp("(?:async\\s+)?function\\s+" + name + "\\s*\\(");
  const m = re.exec(src);
  assert.ok(m, "找不到函数 " + name);
  const open = src.indexOf("{", m.index);
  let depth = 0;
  for (let i = open; i < src.length; i += 1) {
    if (src[i] === "{") depth += 1;
    else if (src[i] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(m.index, i + 1);
    }
  }
  throw new Error("函数不闭合：" + name);
}

let tempSeq = 0;
function tempDir(tag) {
  // 固定可预测的目录名：避免 mkdtemp 随机后缀被 _dupParseId 当成番号（如 AB12），
  // 目录名中的字母段与数字段之间总有分隔符，且字母段不直接跟数字。
  tempSeq += 1;
  const dir = path.join(os.tmpdir(), "p115dup-x-" + tempSeq + "-" + process.pid + "-" + String(tag || "").toLowerCase().replace(/[^a-z]/g, ""));
  try {
    fs.mkdirSync(dir);
  } catch (err) {
    if (err.code !== "EEXIST") throw err;
    fs.rmSync(dir, { recursive: true, force: true });
    fs.mkdirSync(dir);
  }
  DIRS.push(dir);
  return dir;
}

function makeServer(dir) {
  const server = new Server(new Store(dir));
  LIVE.push(server);
  return server;
}

function setup() {
  const dir = tempDir("scan");
  const media = path.join(dir, "media");
  fs.mkdirSync(media,{  recursive: true });
  const samePath = path.join(media, "same.strm");
  const copy1 = path.join(media, "copy1.strm");
  const copy2 = path.join(media, "copy2.strm");
  const v2160 = path.join(media, "Movie.2160p.strm");
  const v1080 = path.join(media, "Movie.1080p.strm");
  const long1 = path.join(media, "long1.strm");
  const long2 = path.join(media, "long2.strm");
  const guard1 = path.join(media, "guard1.strm");
  const guard2 = path.join(media, "guard2.strm");
  fs.writeFileSync(samePath, "x");
  fs.writeFileSync(copy1, "https://x/p?pickcode=pc1&sign=111&t=111");
  fs.writeFileSync(copy2, "https://x/p?pickcode=pc1&sign=222&t=222");
  fs.writeFileSync(v2160, "a");
  fs.writeFileSync(v1080, "b");
  fs.writeFileSync(long1, "https://x/p?pickcode=pcL&expires=999999999999&sign=1");
  fs.writeFileSync(long2, "https://x/p?pickcode=pcL&sign=2&expires=1");
  fs.writeFileSync(guard1, "https://guard/p?x=1");
  fs.writeFileSync(guard2, "https://guard/p?x=1");
  const rec = (p, pickcode) => ({ path: p, pickcode, size: fs.statSync(p).size, mtime: fs.statSync(p).mtimeMs });
  const ledger = {
    a: rec(samePath, "same1"),
    b: rec(samePath, "same2"),
    c: rec(copy1, "pc1"),
    d: rec(copy2, "pc1"),
    e: rec(v2160, "pc2"),
    f: rec(v1080, "pc3"),
    g: rec(long1, "pcL"),
    h: rec(long2, "pcL"),
    i: rec(guard1, "g1"),
    j: rec(guard2, "g2"),
  };
  const store = new Store(dir);
  store.saveStrmRecords(ledger);
  return{  dir, server: makeServer(dir) };
}

test("S1 T1：同路径成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  assert.equal(res.success, true);
  const d1 = res.data.groups.filter((g) => g.mode === "T1");
  assert.equal(d1.length, 1);
  assert.equal(d1[0].members.length, 2);
});

test("S2 T4：内容归一化后相同，过期时间不同也成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => g.mode === "T4" &&
    g.members.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].members.length, 2);
});

test("S2b T4：过期位数/参数顺序不同仍成组", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => g.mode === "T4" &&
    g.members.some((m) => m.path.endsWith("long1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].members.length, 2);
});

test("S2c T4：pickcode 不一致时拆组，不误合并", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const both = res.data.groups.some((g) => g.mode === "T4" &&
    g.members.some((m) => m.path.endsWith("guard1.strm")) &&
    g.members.some((m) => m.path.endsWith("guard2.strm")));
  assert.equal(both, false);
});

test("S3 T3：同 pickcode 不同路径成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d3 = res.data.groups.filter((g) => g.mode === "T3" &&
    g.members.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d3.length, 1);
  assert.equal(d3[0].members.length, 2);
});

test("S4 T6：同片不同清晰度，带仅供参考标记", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d4 = res.data.groups.filter((g) => g.mode === "T6" &&
    g.members.some((m) => m.path.endsWith("Movie.2160p.strm")));
  assert.equal(d4.length, 1);
  assert.equal(d4[0].semantic, true);
  assert.equal(d4[0].readonly, true);
  assert.match(d4[0].note, /仅供参考/);
  assert.equal(d4[0].reclaimBytes, 0, "T6 不得出现可回收");
  assert.ok(html.includes('readOnly ? "仅供参考"'));
});

test("S8 扫描请求体含 force:true（绕过 24h 旧缓存）", () => {
  const src = fnSourceFor(html, "runDupScan");
  assert.match(src, /call\("dup_scan",\s*"POST",\s*\{[^}]*\bforce:\s*true\b/, "开始扫描必须携带 force:true");
});

test("S5 dup_report：未扫描时明确提示", async () => {
  const dir = tempDir("empty");
  const res = await makeServer(dir).dupReport();
  assert.equal(res.success, false);
  assert.match(res.message, /尚未查重/);
});

test("S6 源码只读：查重块不含删除/移动调用", () => {
  const serverSrc = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  const start = serverSrc.indexOf("// ── 查重（只读）");
  const end = serverSrc.indexOf("  _getStrmRecords()", start);
  const block = serverSrc.slice(start, end);
  assert.equal(/unlink|rmSync|renameSync|fs\.rm|deleteFile/.test(block), false);
  assert.equal(/_getClient\(|\.deleteFile\(|115\.com/.test(block), false, "不得调用 115");
});

test("S7 扫描期间让出事件循环（setTimeout 能执行）", async () => {
  const dir = tempDir("yield");
  const media = path.join(dir, "media");
  fs.mkdirSync(media, { recursive: true });
  const ledger = {};
  for (let i = 0; i < 250; i += 1) {
    const p = path.join(media, "f" + i + ".strm");
    fs.writeFileSync(p, "content-" + i);
    ledger["k" + i] = { path: p, pickcode: "p" + i, size: fs.statSync(p).size, mtime: fs.statSync(p).mtimeMs };
  }
  const store = new Store(dir);
  store.saveStrmRecords(ledger);
  const server = makeServer(dir);
  let ticked = false;
  setTimeout(() => { ticked = true; }, 0);
  const res = await server.dupScan({ force: true, modes: ["D2"] }); // 旧模式名 D2 兼容映射到 T4
  assert.equal(res.success, true);
  assert.equal(ticked, true, "扫描必须让出事件循环");
});

test("T1 独立查重 tab 与 panel", () => {
  assert.ok(html.includes('data-tab="dup"'));
  assert.ok(html.includes('id="tab-dup"'));
  assert.ok(html.includes('id="dupScanBtn"'));
  assert.ok(html.includes('id="dupGroups"'));
});

test("T2 记录页抽屉已移除，日志页不再有查重跳转入口", () => {
  assert.equal(html.includes("dupDrawer"), false);
  assert.equal(html.includes("openDupDrawer"), false);
  assert.equal(html.includes("gotoDupTab"), false, "日志页内查重跳转应彻底移除");
  assert.ok(html.includes('data-tab="dup"'), "顶部查重导航仍保留");
  assert.ok(html.includes('id="tab-dup"'), "独立查重页仍保留");
});

test("T3 角标只计 T1+T2+T3+T4+T5a，不含 T5b/T6/T7/T9", () => {
  const badge = { hidden: false, textContent: "" };
  const fn = new Function("el", fnSourceFor(html, "updateDupBadge") + "\nreturn updateDupBadge;")(() => badge);
  const readonly = ["T5b","T6","T7","T9"].map(mode => ({mode, readonly:true, canProcess:false}));
  const eligible = Array.from({length:9}, () => ({mode:"T3", readonly:false, canProcess:true}));
  fn({ groups: eligible.concat(readonly) });
  assert.equal(badge.hidden, false);
  assert.match(badge.textContent, /9 组待处理/);
  fn({ groups: readonly });
  assert.equal(badge.hidden, true);
});

test("T4 页面提供确认处理与回收区，且无直接删除/移动调用", () => {
  const start = html.indexOf('id="tab-dup"');
  const end = html.indexOf("</section>", start);
  const page = html.slice(start, end);
  assert.ok(page.includes('id="dupConfirmBtn"'));
  assert.ok(page.includes('id="dupTrashBox"'));
  assert.equal(/unlink|rmSync|renameSync|fs\.rm|deleteFile|truncate/.test(page), false);
});

// 把临时目录加入可访问白名单，保证 Q1/Q6 的 ok>=1 判定不受运行环境变量影响。
function allowDir(dir) {
  const prev = process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev ? prev + ":" + dir : dir;
  return () => {
    if (prev === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
    else process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev;
  };
}

test("Q1 dryRun=true：普通 .strm 通过，rejected 为空", async () => {
  const { dir, server } = setup();
  const restore = allowDir(path.join(dir, "media"));
  try {
    const p = path.join(dir, "media", "copy2.strm");
    const res = await server.dupExecute({ dryRun: true, items: [{ path: p, kind: "strm" }] });
    assert.equal(res.success, true);
    assert.equal(res.data.dryRun, true);
    assert.equal(res.data.ok, 1);
    assert.equal(res.data.rejected.length, 0);
    assert.equal(res.data.totalBytes, fs.statSync(p).size);
  } finally {
    restore();
  }
});

test("Q2 符号链接被拒绝", async () => {
  const { dir, server } = setup();
  const target = path.join(dir, "media", "copy1.strm");
  const link = path.join(dir, "media", "link.strm");
  fs.symlinkSync(target, link);
  const res = await server.dupExecute({ dryRun: true, items: [{ path: link, kind: "strm" }] });
  assert.equal(res.success, true);
  assert.equal(res.data.ok, 0);
  assert.equal(res.data.rejected.length, 1);
  assert.match(res.data.rejected[0].reason, /符号链接/);
});

test("Q3 硬链接（nlink>1）被拒绝", async () => {
  const { dir, server } = setup();
  const target = path.join(dir, "media", "copy1.strm");
  const hard = path.join(dir, "media", "hard.strm");
  fs.linkSync(target, hard);
  assert.ok(fs.statSync(hard).nlink > 1, "前置：确实是硬链接");
  const res = await server.dupExecute({ dryRun: true, items: [{ path: hard, kind: "strm" }] });
  assert.equal(res.success, true);
  assert.equal(res.data.ok, 0);
  assert.equal(res.data.rejected.length, 1);
  assert.match(res.data.rejected[0].reason, /硬链接/);
});

test("Q4 非 .strm 被拒绝，理由明确", async () => {
  const { dir, server } = setup();
  const p = path.join(dir, "media", "note.txt");
  fs.writeFileSync(p, "hello");
  const res = await server.dupExecute({ dryRun: true, items: [{ path: p, kind: "txt" }] });
  assert.equal(res.success, true);
  assert.equal(res.data.ok, 0);
  assert.equal(res.data.rejected.length, 1);
  assert.match(res.data.rejected[0].reason, /本版只处理 \.strm/);
});

test("Q5 dryRun 缺失或为 false：明确拒绝且不写文件", async () => {
  const { dir, server } = setup();
  const media = path.join(dir, "media");
  const p = path.join(media, "copy1.strm");
  const before = fs.statSync(p);
  const entriesBefore = fs.readdirSync(media).sort();
  const noFlag = await server.dupExecute({ items: [{ path: p, kind: "strm" }] });
  assert.equal(noFlag.success, false);
  assert.match(noFlag.message, /仅支持预览|dryRun/);
  const falseFlag = await server.dupExecute({ dryRun: false, items: [{ path: p, kind: "strm" }] });
  assert.equal(falseFlag.success, false);
  assert.match(falseFlag.message, /仅支持预览|dryRun/);
  const after = fs.statSync(p);
  assert.equal(after.size, before.size, "大小不变");
  assert.equal(after.mtimeMs, before.mtimeMs, "mtime 不变");
  assert.equal(after.ino, before.ino, "inode 不变");
  assert.deepEqual(fs.readdirSync(media).sort(), entriesBefore, "目录无新增/删除");
});

test("Q6 预览前后目标文件 stat 完全不变（只读）", async () => {
  const { dir, server } = setup();
  const restore = allowDir(path.join(dir, "media"));
  try {
    const p = path.join(dir, "media", "copy1.strm");
    const before = fs.statSync(p);
    const res = await server.dupExecute({ dryRun: true, items: [{ path: p, kind: "strm" }] });
    assert.equal(res.success, true);
    assert.equal(res.data.ok, 1);
    const after = fs.statSync(p);
    assert.equal(after.ino, before.ino, "inode 不变");
    assert.equal(after.size, before.size, "大小不变");
    assert.equal(after.mtimeMs, before.mtimeMs, "mtime 不变");
    assert.equal(after.nlink, before.nlink, "链接数不变");
  } finally {
    restore();
  }
});

test("F1 前端交互：保留项禁用、全选排除只读组、超限禁用执行", () => {
  // 1) 渲染成员时保留项 checkbox 置 disabled
  assert.match(fnSourceFor(html, "renderDupReport"), /const allowed = !readOnly && item.canProcess === true && !keep;[\s\S]*allowed \? ' data-dup-select' : ' disabled'/);
  // 2) 全选候选路径跳过 semantic（T5b/T6/T7/T9 只读）组与保留项
  const selectable = new Function(
    "dupCurrentReport",
    fnSourceFor(html, "dupSelectablePaths") + "\nreturn dupSelectablePaths;"
  )({
    groups: [
      { mode: "T1", readonly: false, canProcess: true, keepSuggestion: "/m/a.strm", members: [{ path: "/m/a.strm", canProcess:false }, { path: "/m/b.strm", canProcess:true }] },
      { mode: "T6", readonly: true, canProcess:false, keepSuggestion: "/m/x.strm", members: [{ path: "/m/x.strm" }, { path: "/m/y.strm" }] },
    ],
  })();
  assert.deepEqual(selectable, ["/m/b.strm"]);
  // 3) N>50 时执行按钮禁用并提示
  const els = {
    dupSummary: { textContent: "" },
    dupLimitNote: { hidden: true, textContent: "" },
    dupDryRunBtn: { disabled: false },
  };
  const fmtDupSize = new Function(fnSourceFor(html, "fmtDupSize") + "\nreturn fmtDupSize;")();
  const sel = new Map();
  const update = new Function(
    "dupCurrentReport", "dupSelection", "el", "fmtDupSize",
    fnSourceFor(html, "dupSelectionLimit") + "\n" + fnSourceFor(html, "updateDupSelectionSummary") +
    "\nreturn updateDupSelectionSummary;"
  )({ totalFiles: 100000 }, sel, (id) => els[id], fmtDupSize);
  for (let i = 0; i < 51; i += 1) sel.set("p" + i, { path: "p" + i, size: 0 });
  update();
  assert.equal(els.dupDryRunBtn.disabled, true);
  assert.equal(els.dupLimitNote.hidden, false);
  assert.match(els.dupLimitNote.textContent, /50/);
  sel.clear();
  sel.set("p0", { path: "p0", size: 0 });
  update();
  assert.equal(els.dupDryRunBtn.disabled, false);
  assert.equal(els.dupLimitNote.hidden, true);
});

test("U1 所有 <script> 块语法可解析（node --check）", () => {
  const re = /<script\b[^>]*>([\s\S]*?)<\/script>/gi;
  let m;
  let n = 0;
  const tmps = [];
  try {
    while ((m = re.exec(html))) {
      n += 1;
      const startLine = html.slice(0, m.index).split("\n").length;
      const tmp = path.join(os.tmpdir(), "p115-ui-script-" + process.pid + "-" + n + ".js");
      tmps.push(tmp);
      fs.writeFileSync(tmp, m[1]);
      const r = cp.spawnSync(process.execPath, ["--check", tmp],{  encoding: "utf8" });
      assert.equal(r.status, 0,
        "script 块 " + n + "（起始行 " + startLine + "）语法错误: " + String(r.stderr || "").trim());
    }
  } finally {
    for (const f of tmps) {
      try{  fs.unlinkSync(f); } catch{  /* 忽略 */ }
    }
  }
  assert.ok(n >= 3, "应至少抽出 3 个 script 块，实际 " + n);
});

// ── A 批：统一类型 T5a/T5b/T6/T7/T8/T9 ──────────────────────────────

function putStrm(root, rel, body) {
  const full = path.join(root, rel);
  fs.mkdirSync(path.dirname(full), { recursive: true });
  fs.writeFileSync(full, body == null ? "body:" + rel : body);
  const st = fs.statSync(full);
  return { path: full, size: st.size, mtime: st.mtimeMs };
}

// entries: [{ root, rel, name, pickcode, cloudDir }] → 账本对象；文件逐条真造。
function idLedger(entries) {
  const records = {};
  entries.forEach((e, i) => {
    const f = putStrm(e.root, e.rel, e.body);
    records["k" + i] = Object.assign({ name: e.name, pickcode: e.pickcode, cloud_dir: e.cloudDir || "" }, f);
  });
  return records;
}

function memberPaths(g) {
  return g.members.map((m) => m.path);
}

function hasBoth(g, a, b) {
  return g.members.some((m) => m.path === a) && g.members.some((m) => m.path === b);
}

test("C1 T5b：CAWB-040 三条（不同 pickcode/云端目录）同组，只读且带警告", async () => {
  const dir = tempDir("cawb");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "a/CAWB-040.strm", name: "CAWB-040", pickcode: "pcA", cloudDir: "/cloud/a" },
    { root: media, rel: "b/CAWB-040.strm", name: "CAWB-040", pickcode: "pcB", cloudDir: "/cloud/b" },
    { root: media, rel: "c/CAWB-040.strm", name: "CAWB-040", pickcode: "pcC", cloudDir: "/cloud/c" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const groups = res.data.groups.filter((g) => g.mode === "T5b" &&
    g.members.every((m) => path.basename(m.path) === "CAWB-040.strm"));
  assert.equal(groups.length, 1, "CAWB-040 三条应恰好同组");
  const g = groups[0];
  assert.equal(g.members.length, 3);
  assert.equal(g.readonly, true);
  assert.equal(g.semantic, true);
  assert.equal(g.reclaimBytes, 0);
  assert.equal(g.idBody, "CAWB-040");
  assert.equal(g.note, "这些是不同的云端文件，删本地只隐藏入口，云端仍占空间");
  assert.equal(res.data.counts.byMode.T5b.groups, 1);
  assert.equal(res.data.counts.byMode.T5a.groups, 0, "不同 pickcode 不应算 T5a");
  assert.ok(res.data.counts.readonlyGroups >= 1);
});

test("C2 T8：同番号不同集数（S01E01/S01E02）不合并，仅统计排除", async () => {
  const dir = tempDir("t8");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "ep1/ABC-123 S01E01.strm", name: "ABC-123 S01E01", pickcode: "pcE1" },
    { root: media, rel: "ep2/ABC-123 S01E02.strm", name: "ABC-123 S01E02", pickcode: "pcE2" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const p1 = records.k0.path;
  const p2 = records.k1.path;
  const merged = res.data.groups.some((g) => hasBoth(g, p1, p2));
  assert.equal(merged, false, "不同集数绝不能同组");
  assert.equal(res.data.coverage.excludedT8.groups, 1);
  assert.equal(res.data.coverage.excludedT8.files, 2);
  assert.equal(res.data.counts.excludedT8.groups, 1);
});

test("C3 T5a/T5b 拆分：同 pickcode 拆 T5a，异 pickcode 同号同题拆 T5b", async () => {
  const dir = tempDir("split");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "d1/SSIS-001.strm", name: "SSIS-001", pickcode: "pcA" },
    { root: media, rel: "d2/SSIS-001.strm", name: "SSIS-001", pickcode: "pcA" },
    { root: media, rel: "d3/SSIS-001.strm", name: "SSIS-001", pickcode: "pcB" },
    { root: media, rel: "d4/SSIS-001.strm", name: "SSIS-001", pickcode: "pcC" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const own = (g) => g.members.every((m) => path.basename(m.path) === "SSIS-001.strm");
  const t5a = res.data.groups.filter((g) => g.mode === "T5a" && own(g));
  const t5b = res.data.groups.filter((g) => g.mode === "T5b" && own(g));
  assert.equal(t5a.length, 1);
  assert.equal(t5b.length, 1);
  assert.equal(t5a[0].members.length, 2);
  assert.equal(t5b[0].members.length, 2);
  assert.equal(t5a[0].readonly, false, "同号同源可处理");
  assert.equal(t5a[0].semantic, false);
  assert.equal(t5b[0].readonly, true, "同号异源只读");
  assert.equal(t5b[0].reclaimBytes, 0);
  assert.deepEqual(memberPaths(t5a[0]).sort(), [records.k0.path, records.k1.path].sort());
  assert.deepEqual(memberPaths(t5b[0]).sort(), [records.k2.path, records.k3.path].sort());
});

test("C4 T6/T7：同号不同清晰度/版本，只读仅供参考且不可回收", async () => {
  const dir = tempDir("ver");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "q1/IPX-777 2160p.strm", name: "IPX-777 2160p", pickcode: "pcQ1" },
    { root: media, rel: "q2/IPX-777 1080p.strm", name: "IPX-777 1080p", pickcode: "pcQ2" },
    { root: media, rel: "v1/IPX-888 剧场版.strm", name: "IPX-888 剧场版", pickcode: "pcV1" },
    { root: media, rel: "v2/IPX-888 无删减.strm", name: "IPX-888 无删减", pickcode: "pcV2" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const t6 = res.data.groups.filter((g) => g.mode === "T6" &&
    g.members.some((m) => m.path === records.k0.path));
  const t7 = res.data.groups.filter((g) => g.mode === "T7" &&
    g.members.some((m) => m.path === records.k2.path));
  assert.equal(t6.length, 1);
  assert.equal(t7.length, 1);
  assert.equal(t6[0].members.length, 2);
  assert.equal(t7[0].members.length, 2);
  for (const g of [t6[0], t7[0]]) {
    assert.equal(g.readonly, true);
    assert.equal(g.semantic, true);
    assert.equal(g.reclaimBytes, 0);
    assert.match(g.note, /仅供参考/);
  }
});

test("C5 组键不含目录：同名同源三种目录形态仍同组", async () => {
  const dir = tempDir("nokeydir");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "a/MIDE-999.strm", name: "MIDE-999", pickcode: "pcSame" },
    { root: media, rel: "a/b/MIDE-999.strm", name: "MIDE-999", pickcode: "pcSame" },
    { root: media, rel: "a/b/c/MIDE-999.strm", name: "MIDE-999", pickcode: "pcSame" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const t5a = res.data.groups.filter((g) => g.mode === "T5a" &&
    g.members.every((m) => path.basename(m.path) === "MIDE-999.strm"));
  assert.equal(t5a.length, 1, "目录不同也不得拆组");
  assert.equal(t5a[0].members.length, 3);
  assert.equal(t5a[0].idBody, "MIDE-999");
});

test("C6 防误合并：同番号但标题完全不同、pickcode 与云端目录均不同 → 不成组", async () => {
  const dir = tempDir("nosim");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "x/XYZ-999 完全不同的甲片名.strm", name: "XYZ-999 完全不同的甲片名", pickcode: "pcX" },
    { root: media, rel: "y/XYZ-999 另一部毫不相干的乙片名.strm", name: "XYZ-999 另一部毫不相干的乙片名", pickcode: "pcY" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const res = await makeServer(dir).dupScan({ force: true });
  assert.equal(res.success, true);
  const both = res.data.groups.some((g) => hasBoth(g, records.k0.path, records.k1.path));
  assert.equal(both, false, "标题相似度过低不得同组");
});

test("C7 T9：库外未入库 .strm 被发现且只读", async () => {
  const root = tempDir("t9");
  const data = path.join(root, "data");
  const media = path.join(root, "media");
  fs.mkdirSync(data, { recursive: true });
  const reg = putStrm(media, "reg/LED-001.strm");
  putStrm(media, "orphan-one.strm");
  putStrm(media, "sub/orphan-two.strm");
  const store = new Store(data);
  store.saveStrmRecords({ k0: Object.assign({ name: "LED-001", pickcode: "pcReg" }, reg) });
  store.saveConfig({ strm_mappings: [{ id: "m1", name: "media", target_dir: media, enabled: true }] });
  const res = await makeServer(data).dupScan({ force: true });
  assert.equal(res.success, true);
  const t9 = res.data.groups.filter((g) => g.mode === "T9");
  assert.equal(t9.length, 1, "T9 应合并为一个组，不逐项成组");
  assert.equal(t9[0].members.length, 2, "两条库外 .strm 均应出现在同一组");
  const names = t9[0].members.map((m) => path.basename(m.path)).sort();
  assert.deepEqual(names, ["orphan-one.strm", "orphan-two.strm"]);
  assert.equal(t9[0].readonly, true);
  assert.equal(t9[0].reclaimBytes, 0);
  assert.match(t9[0].note, /库外/);
  for (const m of t9[0].members) {
    assert.equal(m.inLedger, false);
    assert.equal(m.exists, true);
  }
});

test("C8 M1 反例：HDR10 等编码标记不得吞掉真番号", async () => {
  const dir = tempDir("hdrstop");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "a/HDR10-CAWB-040.strm", name: "HDR10-CAWB-040", pickcode: "pcHdr" },
    { root: media, rel: "b/CAWB-040.strm", name: "CAWB-040", pickcode: "pcHdr" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const server = makeServer(dir);
  assert.equal(server._dupParseId("HDR10-CAWB-040").idBody, "CAWB-040", "只能提取 CAWB-040");
  for (const junk of ["HDR10", "HEVC10", "AAC20", "DDP51", "SEASON 01", "SEASON-01"]) {
    assert.equal(server._dupParseId(junk), null, junk + " 不得当作番号");
  }
  const res = await server.dupScan({ force: true });
  assert.equal(res.success, true);
  const t5a = res.data.groups.filter((g) => g.mode === "T5a" && hasBoth(g, records.k0.path, records.k1.path));
  assert.equal(t5a.length, 1, "HDR10 前缀不得拆散同号同源组");
  assert.equal(t5a[0].idBody, "CAWB-040");
  assert.equal(t5a[0].members.length, 2);
});

test("C9 M1 反例：Season 01 目录下不同影片不得并成一组", async () => {
  const dir = tempDir("seasonstop");
  const media = path.join(dir, "media");
  const records = idLedger([
    { root: media, rel: "Season 01/第一部电影.strm", name: "第一部电影", pickcode: "pcS1" },
    { root: media, rel: "Season 01/第二部电影.strm", name: "第二部电影", pickcode: "pcS2", cloudDir: "cloud/s1" },
    { root: media, rel: "Season-01/第三部电影.strm", name: "第三部电影", pickcode: "pcS3", cloudDir: "cloud/s2" },
    { root: media, rel: "Season-01/第四部电影.strm", name: "第四部电影", pickcode: "pcS4", cloudDir: "cloud/s3" },
  ]);
  new Store(dir).saveStrmRecords(records);
  const server = makeServer(dir);
  const res = await server.dupScan({ force: true });
  assert.equal(res.success, true);
  assert.equal(res.data.coverage.withId, 0, "目录名不是番号");
  assert.equal(res.data.groups.length, 0, "不同影片不得因目录名并组");
});
