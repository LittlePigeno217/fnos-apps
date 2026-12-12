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
  const store = new Store(dir);
  store.updateConfig({ enabled: true });   // A2：手动查重入口现在受总开关约束
  const config = store.getConfig();
  if (!(config.strm_mappings || []).length) {
    const roots = new Set(Object.values(store.getStrmRecords()).filter(r=>r?.path).map(r=>{
      const rel=path.relative(dir,r.path).split(path.sep);
      return rel.length>1 && rel[0]!==".." ? path.join(dir,rel[0]) : dir;
    }));
    store.saveConfig({enabled:true,strm_reverse_delete:false,strm_mappings:[...roots].map((target_dir,i)=>({id:"qa"+i,target_dir,enabled:true}))});
  }
  const server = new Server(store);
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

test("S1 同路径重复账本合组，物理文件只列一次", async () => {
  const {server}=setup();
  const result=await server.dupScan();
  assert.equal(result.success,true,result.message);
  assert.equal(result.data.schemaVersion,2);
  const same=result.data.groups.filter(g=>g.files.some(m=>m.path.endsWith("same.strm")));
  assert.equal(same.length,1); assert.equal(same[0].files.length,1);
  assert.match(same[0].note,/路径重复入库/);
  assert.deepEqual(Object.keys(same[0]).sort(),["files","groupKey","note","totalBytes"]);
  // 2026-12-08 有意新增 files[].variant（组内版本标签，只读展示、不参与分组），故期望键集同步加一项
  assert.deepEqual(Object.keys(same[0].files[0]).sort(),["hasCoords","mtime","path","size","variant"]);
  assert.equal(same[0].totalBytes,same[0].files[0].size);
});

test("S2 T4：内容归一化后相同，过期时间不同也成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => 
    g.files.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].files.length, 2);
});

test("S2b T4：过期位数/参数顺序不同仍成组", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const d2 = res.data.groups.filter((g) => 
    g.files.some((m) => m.path.endsWith("long1.strm")));
  assert.equal(d2.length, 1);
  assert.equal(d2[0].files.length, 2);
});

test("S2c T4：pickcode 不一致时拆组，不误合并", async () => {
  const { server } = setup();
  const res = await server.dupScan({ force: true });
  const both = res.data.groups.some((g) => 
    g.files.some((m) => m.path.endsWith("guard1.strm")) &&
    g.files.some((m) => m.path.endsWith("guard2.strm")));
  assert.equal(both, false);
});

test("S3 T3：同 pickcode 不同路径成组", async () => {
  const{  server } = setup();
  const res = await server.dupScan({ force: true });
  const d3 = res.data.groups.filter((g) => 
    g.files.some((m) => m.path.endsWith("copy1.strm")));
  assert.equal(d3.length, 1);
  assert.equal(d3[0].files.length, 2);
});

test("S4 单凭清晰度标签不新增分组，也不暴露只读类型", async () => {
  const {server}=setup(); const r=await server.dupScan();
  assert.ok(r.success,r.message);
  assert.equal(r.data.groups.some(g=>g.files.some(m=>m.path.includes("Movie."))),false);
  for (const g of r.data.groups) assert.deepEqual(Object.keys(g).sort(),["files","groupKey","note","totalBytes"]);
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
  const end = serverSrc.indexOf("  async dupExecute(", start);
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

test("T3 查重导航无角标，保留文字及 SVG，也不替换导航按钮", () => {
  const nav = html.match(/<button data-tab="dup" title="查重">([\s\S]*?)<\/button>/);
  assert.ok(nav);
  assert.match(nav[1], /<svg[\s\S]*?<\/svg>\s*查重\s*$/);
  assert.doesNotMatch(html, /dupBadge|updateDupBadge|nav-badge/);
  assert.match(html, /\.nav button svg/);
});

test("T4 页面提供确认处理与回收区，且无直接删除/移动调用", () => {
  const start = html.indexOf('id="tab-dup"');
  const end = html.indexOf("</section>", start);
  const page = html.slice(start, end);
  assert.match(fnSourceFor(html,"runDupSingleDelete"),/openPhraseDialog/);
  assert.doesNotMatch(page,/dupConfirmBtn|dupSelectAllBtn/);
  assert.ok(page.includes('id="dupAuditBox"'));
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

test("Q1 扫描只返回本地存在的普通 .strm 与大小", async () => {
  const {dir,server}=setup(); const p=path.join(dir,"media","copy2.strm");
  const r=await server.dupScan(); assert.equal(r.success,true,r.message);
  const file=r.data.groups.flatMap(g=>g.files).find(f=>f.path===p);
  assert.ok(file); assert.equal(file.size,fs.statSync(p).size); assert.equal(fs.existsSync(p),true);
  assert.equal(file.hasCoords,false);
});

test("Q2 符号链接即使传入真实组键也被拒绝", async () => {
  const {dir,server}=setup(); const media=path.join(dir,"media");
  const link=path.join(media,"symlink.strm");fs.symlinkSync(path.join(media,"copy1.strm"),link);
  const scan=await server.dupScan();
  const r=await server.dupExecute({items:[{path:link,groupKey:scan.data.groups[0].groupKey}]});
  assert.equal(r.success,true);assert.equal(r.data.results[0].local,"failed");
  assert.match(r.data.results[0].reason,/符号链接/);assert.ok(fs.lstatSync(link).isSymbolicLink());
});

test("Q3 硬链接（nlink>1）被逐项拒绝且不移动", async () => {
  const {dir,server}=setup(); const media=path.join(dir,"media"), p=path.join(media,"copy1.strm"), hard=path.join(media,"hard.strm");
  fs.linkSync(p,hard);
  const scan=await server.dupScan();
  const r=await server.dupExecute({items:[{path:hard,groupKey:scan.data.groups[0].groupKey}]});
  assert.equal(r.success,true);assert.equal(r.data.results[0].ok,false);
  assert.match(r.data.results[0].reason,/硬链接/);assert.ok(fs.existsSync(hard)&&fs.existsSync(p));
});

test("Q4 非 .strm 被逐项拒绝且不动原件", async () => {
  const {dir,server}=setup(); const p=path.join(dir,"media","note.txt"); fs.writeFileSync(p,"原样");
  const r=await server.dupExecute({items:[{path:p,groupKey:"invalid"}]});
  assert.equal(r.success,true);assert.equal(r.data.results[0].ok,false);
  assert.match(r.data.results[0].reason,/仅支持绝对路径的 \.strm/);assert.equal(fs.readFileSync(p,"utf8"),"原样");
});

test("Q5 已废弃预览/确认请求不得触发真实处理", async () => {
  const {dir,server}=setup(); const media=path.join(dir,"media"), p=path.join(media,"copy1.strm");
  const scan=await server.dupScan(); const groupKey=scan.data.groups.find(g=>g.files.some(f=>f.path===p)).groupKey;
  const before=fs.statSync(p), names=fs.readdirSync(media).sort();
  for(const legacy of [{dryRun:true},{dryRun:false},{confirm:"处理1"},{confirmToken:"expired"}]){
    const r=await server.dupExecute({...legacy,items:[{path:p,groupKey}]});
    assert.equal(r.success,false);assert.match(r.message,/页面版本过旧/);
  }
  const after=fs.statSync(p);
  assert.equal(after.size,before.size);assert.equal(after.mtimeMs,before.mtimeMs);assert.equal(after.ino,before.ino);
  assert.deepEqual(fs.readdirSync(media).sort(),names);
  assert.equal(fs.existsSync(path.join(dir,"trash")),false);
});

test("Q6 只读扫描前后目标文件 stat 完全不变", async () => {
  const {dir,server}=setup();const p=path.join(dir,"media","copy1.strm"), before=fs.statSync(p);
  const r=await server.dupScan();assert.equal(r.success,true);
  const after=fs.statSync(p);
  for(const field of ["ino","size","mtimeMs","nlink"])assert.equal(after[field],before[field]);
});

test("F1 前端合约只发单条，保留 withBusy 串行保护", () => {
  const fn = fnSourceFor(html,"runDupSingleDelete");
  assert.match(fn,/if \(dupActionBusy \|\|/);
  assert.match(fn,/call\("dup_execute", "POST", \{items:\[\{path,groupKey\}\]\}\)/);
  assert.doesNotMatch(fn,/dryRun|confirmToken|phrase:/);
  assert.match(fnSourceFor(html,"dupRenderFile"),/withBusy\(this,\(\)=>runDupSingleDelete/);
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
  return g.files.map((m) => m.path);
}

function hasBoth(g, a, b) {
  return g.files.some((m) => m.path === a) && g.files.some((m) => m.path === b);
}

test("C1 同番号跨目录合并，外发人话和 schema 2", async () => {
  const dir=tempDir("cawb"), media=path.join(dir,"media");
  const records=idLedger(["a","b","c"].map((d,i)=>({root:media,rel:`${d}/CAWB-040.strm`,name:"CAWB-040",pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const result=await makeServer(dir).dupScan();assert.ok(result.success,result.message);
  assert.equal(result.data.schemaVersion,2);
  assert.equal(result.data.groups.length,1);
  const g=result.data.groups[0];assert.equal(g.files.length,3);
  assert.match(g.note,/3 个文件指向同一部片/);
  assert.deepEqual(Object.keys(g).sort(),["files","groupKey","note","totalBytes"]);
});

test("C2 同番号不同季集不因番号合并", async () => {
  const dir=tempDir("episodes"), media=path.join(dir,"media");
  const records=idLedger([1,2].map(i=>({root:media,rel:`ABC-123.S01E0${i}.strm`,name:`ABC-123 S01E0${i}`,pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);assert.equal(r.data.groups.length,0);
});

test("C3 同源桶和同番号桶交叉只输出一个合并组", async () => {
  const dir=tempDir("dedup"),media=path.join(dir,"media");
  const records=idLedger(["a","b","c"].map((d,i)=>({root:media,rel:`${d}/ABC-982.strm`,name:"ABC-982",pickcode:i<2?"same":"different"})));
  new Store(dir).saveStrmRecords(records);
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);assert.equal(r.data.groups.length,1);assert.equal(r.data.groups[0].files.length,3);
});

test("C4 多版本和清晰度不再有权限分流，番号及来源判定仍合组", async () => {
  const dir=tempDir("resolution"),media=path.join(dir,"media");
  const records=idLedger(["2160p","1080p","UC"].map((v,i)=>({root:media,rel:`${i}/ABC-531 ${v}.strm`,name:"ABC-531",pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);assert.equal(r.data.groups.length,1);
  assert.equal(r.data.groups[0].files.length,3);
  assert.doesNotMatch(JSON.stringify(r.data.groups[0]),/"(type|readonly|canProcess|reclaimBytes)"/);
});

test("C5 同源跨目录成组且文件顺序不影响组键", async () => {
  const dir=tempDir("groupkey"),media=path.join(dir,"media");
  const records=idLedger(["x","y","z"].map(d=>({root:media,rel:`${d}/film.strm`,name:"film",pickcode:"same"})));
  new Store(dir).saveStrmRecords(records);
  const server=makeServer(dir),r=await server.dupScan();assert.ok(r.success,r.message);
  const g=r.data.groups[0];assert.equal(memberPaths(g).length,3);assert.equal(server._dupGroupId([...g.files].reverse()),g.groupKey);
});

test("C6 同名不同番号与不同 pickcode 不按名字猜测成组", async () => {
  const dir=tempDir("nosim"),media=path.join(dir,"media");
  const records=idLedger([1,2].map(i=>({root:media,rel:`${i}/同一个标题.strm`,name:`ABC-23${i} 同一个标题`,pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);
  assert.equal(r.data.groups.some(g=>hasBoth(g,records.k0.path,records.k1.path)),false);
});

test("C7 未入库文件不作为类别，也不扫描未启用输出目录", async () => {
  const dir=tempDir("outside"),media=path.join(dir,"media"),outside=path.join(dir,"outside");
  const r1=putStrm(media,"reg/LED-001.strm"), r2=putStrm(outside,"LED-001.strm"), r3=putStrm(media,"orphan.strm");
  const store=new Store(dir);store.saveStrmRecords({k0:r1,k1:r2});
  store.saveConfig({strm_mappings:[{id:"m",target_dir:media,enabled:true},{id:"o",target_dir:outside,enabled:false}]});
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);assert.equal(r.data.scannedFiles,1);assert.equal(r.data.groups.length,0);
  assert.ok(fs.existsSync(r3.path));
});

test("C8 HDR10 等编码标记不吞掉真番号", async () => {
  const dir=tempDir("hdrstop"),media=path.join(dir,"media");
  const records=idLedger(["HDR10-CAWB-040","CAWB-040"].map((name,i)=>({root:media,rel:`${i}/${name}.strm`,name,pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const server=makeServer(dir);assert.equal(server._dupParseId("HDR10-CAWB-040").idBody,"CAWB-040");
  for(const junk of ["HDR10","HEVC10","AAC20","DDP51","SEASON 01","SEASON-01"]) assert.equal(server._dupParseId(junk),null);
  const r=await server.dupScan();assert.ok(r.success,r.message);assert.ok(r.data.groups.some(g=>hasBoth(g,records.k0.path,records.k1.path)));
});

test("C9 Season 01 目录下不同影片不得并成一组", async () => {
  const dir=tempDir("seasonstop"),media=path.join(dir,"CAWB-040");
  const records=idLedger(["甲","乙","丙","丁"].map((name,i)=>({root:media,rel:`Season 01/${name}.strm`,name,pickcode:"pc"+i})));
  new Store(dir).saveStrmRecords(records);
  const r=await makeServer(dir).dupScan();assert.ok(r.success,r.message);assert.equal(r.data.groups.length,0);
});

test("账本孤儿只统计 ENOENT：样本封顶三条，其它跳过项单独计数", async () => {
  const dir = tempDir("orphans"), media = path.join(dir, "media");
  fs.mkdirSync(media);
  const present = path.join(media, "present.strm"), a = path.join(media, "missing-a.strm"), b = path.join(media, "missing-b.strm");
  fs.writeFileSync(present, "fixture");
  const store = new Store(dir);
  store.saveStrmRecords({present:{path:present}, a:{path:a}, b:{path:b}});
  const server = makeServer(dir);
  const first = await server.dupScan();
  assert.equal(first.success,true,first.message);
  assert.deepEqual(first.data.orphanLedger,{count:2,samples:[a,b]});
  assert.equal(first.data.orphanOther.count,0);
  assert.equal(first.data.scannedFiles,1);
  assert.deepEqual(first.data.groups,[]);

  const c = path.join(media,"missing-c.strm"), d = path.join(media,"missing-d.strm");
  const nonRegular = path.join(media,"directory.strm"), hardLink = path.join(media,"hard.strm");
  fs.mkdirSync(nonRegular);
  const backing = path.join(dir,"backing");fs.mkdirSync(backing);
  const file = path.join(backing,"other.strm");fs.writeFileSync(file,"other fixture");
  fs.linkSync(file,hardLink);
  fs.writeFileSync(path.join(backing,"different.strm"),"fixture");
  fs.symlinkSync(backing,path.join(media,"alias"),"dir");
  const mismatch = path.join(media,"alias","different.strm"), unreadable = path.join(media,"unreadable.strm");
  store.saveStrmRecords(Object.fromEntries([present,a,b,c,d,nonRegular,hardLink,mismatch,unreadable].map((path,i)=>[String(i),{path}])));
  const lstat = fs.promises.lstat;
  fs.promises.lstat = async function(p,...rest){
    if (p === unreadable) throw Object.assign(Error("fixture permission denied"),{code:"EACCES"});
    return lstat.call(this,p,...rest);
  };
  try {
    const second = await server.dupScan();
    assert.equal(second.success,true,second.message);
    assert.deepEqual(second.data.orphanLedger,{count:4,samples:[a,b,c]});
    assert.deepEqual(second.data.orphanOther,{count:4,nonRegular:1,hardLink:1,realpathMismatch:1,lstatError:1,realpathError:0});
    assert.equal(second.data.scannedFiles,1);
    assert.deepEqual(second.data.groups,[]);
    assert.deepEqual((await server.dupReport()).data.orphanLedger,second.data.orphanLedger);
  } finally { fs.promises.lstat = lstat; }
});
