"use strict";

/**
 * 查重只读版：D1 同路径 / D2 同内容 / D3 同源 / D4 同媒体。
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

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-dup-" + tag + "-"));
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

test("S1 D1：同路径成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  assert.equal(res.success, true);
  const d1 = res.data.groups.filter((g) => g.mode === "D1");
  assert.equal(d1.length, 1);
  assert.equal(d1[0].members.length, 2);
});

test("S2 D2：内容归一化后相同，过期时间不同也成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => g.mode === "D2" &&
    g.members.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].members.length, 2);
});

test("S2b D2：过期位数/参数顺序不同仍成组", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => g.mode === "D2" &&
    g.members.some((m) => m.path.endsWith("long1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].members.length, 2);
});

test("S2c D2：pickcode 不一致时拆组，不误合并", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const both = res.data.groups.some((g) => g.mode === "D2" &&
    g.members.some((m) => m.path.endsWith("guard1.strm")) &&
    g.members.some((m) => m.path.endsWith("guard2.strm")));
  assert.equal(both, false);
});

test("S3 D3：同 pickcode 不同路径成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d3 = res.data.groups.filter((g) => g.mode === "D3" &&
    g.members.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d3.length, 1);
  assert.equal(d3[0].members.length, 2);
});

test("S4 D4：同片不同清晰度，带仅供参考标记", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d4 = res.data.groups.filter((g) => g.mode === "D4" &&
    g.members.some((m) => m.path.endsWith("Movie.2160p.strm")));
  assert.equal(d4.length, 1);
  assert.equal(d4[0].semantic, true);
  assert.match(d4[0].note, /仅供参考/);
  assert.equal(d4[0].reclaimBytes, 0, "D4 不得出现可回收");
  assert.ok(html.includes('g.semantic ? "仅供参考"'));
});

test("S5 dup_report：未扫描时明确提示", () => {
  const dir = tempDir("empty");
  const res = makeServer(dir).dupReport();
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
  const res = await server.dupScan({ force: true, modes: ["D2"] });
  assert.equal(res.success, true);
  assert.equal(ticked, true, "扫描必须让出事件循环");
});

test("T1 独立查重 tab 与 panel", () => {
  assert.ok(html.includes('data-tab="dup"'));
  assert.ok(html.includes('id="tab-dup"'));
  assert.ok(html.includes('id="dupScanBtn"'));
  assert.ok(html.includes('id="dupGroups"'));
});

test("T2 记录页抽屉已移除，按钮改为跳转", () => {
  assert.equal(html.includes("dupDrawer"), false);
  assert.equal(html.includes("openDupDrawer"), false);
  assert.ok(html.includes('onclick="gotoDupTab()"'));
  assert.ok(html.includes("function gotoDupTab()"));
});

test("T3 角标只计 D1+D2+D3，不含 D4", () => {
  const badge = { hidden: false, textContent: "" };
  const fn = new Function("el", fnSourceFor(html, "updateDupBadge") + "\nreturn updateDupBadge;")(() => badge);
  fn({ counts: { byMode: { D1: { groups: 1 }, D2: { groups: 2 }, D3: { groups: 3 }, D4: { groups: 9 } } } });
  assert.equal(badge.hidden, false);
  assert.match(badge.textContent, /6 组待处理/);
  fn({ counts: { byMode: { D1: { groups: 0 }, D2: { groups: 0 }, D3: { groups: 0 }, D4: { groups: 9 } } } });
  assert.equal(badge.hidden, true);
});

test("T4 页面零删除/移动调用，批量区为禁用占位", () => {
  const start = html.indexOf('id="tab-dup"');
  const end = html.indexOf("</section>", start);
  const page = html.slice(start, end);
  assert.ok(page.includes("批量处理（下一版开放）"));
  assert.equal(/unlink|rmSync|renameSync|fs\.rm|deleteFile|truncate/.test(page), false);
  assert.equal(/批量处理[^<]*<button/.test(page), false, "不得有批量操作按钮");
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
    const p = path.join(dir, "media", "copy1.strm");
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

test("F1 前端交互：保留项禁用、全选排除 D4、超限禁用执行", () => {
  // 1) 渲染成员时保留项 checkbox 置 disabled
  assert.match(fnSourceFor(html, "renderDupReport"), /keep \? ' disabled' : ''/);
  // 2) 全选候选路径跳过 semantic（D4）组与保留项
  const selectable = new Function(
    "dupCurrentReport",
    fnSourceFor(html, "dupSelectablePaths") + "\nreturn dupSelectablePaths;"
  )({
    groups: [
      { mode: "D1", semantic: false, keepSuggestion: "/m/a.strm", members: [{ path: "/m/a.strm" }, { path: "/m/b.strm" }] },
      { mode: "D4", semantic: true, keepSuggestion: "/m/x.strm", members: [{ path: "/m/x.strm" }, { path: "/m/y.strm" }] },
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
