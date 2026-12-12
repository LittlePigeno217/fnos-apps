"use strict";

/**
 * 查重页：失效记录清理 + 签到页设置区紧凑排布
 *
 *   O1 清理失效记录：只删本地已不存在的 .strm 账本条目，存在的原样保留
 *   O2 没有失效条目时返回 removed: 0，不写盘
 *   O3 受管目录之外的条目不动（避免误删别人的账本）
 *   O4 路由与前端入口已接上
 *   S1 签到页：最近签到记录排在自动签到设置之前
 *   S2 设置展开只占一行（勾选 + 时段 + 保存同排）
 *
 * 运行：node --test tests/dup-orphan-prune.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const{  Store } = require("../fnos/app/server/store");
const{  Server } = require("../fnos/app/server/server");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const MAIN = path.join(__dirname, "..", "fnos", "app", "server", "main.js");
const html = fs.readFileSync(UI, "utf8");
const mainSrc = fs.readFileSync(MAIN, "utf8");

const DIRS = [];
const LIVE = [];

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-orphan-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function build() {
  const dir = tempDir("o");
  const media = path.join(dir, "media");
  fs.mkdirSync(media,{  recursive: true });
  const store = new Store(dir);
  const server = new Server(store);
  LIVE.push(server);
  server.recordLog = () => {};
  server._dupAuditAppend = () => {};
  const cfg = store.getConfig();
  const m ={  id: "m1", name: "媒体库", target_dir: media, enabled: true };
  cfg.strm_mappings = [m];
  store.updateConfig(cfg);
  return{  server, store, media, dir };
}

function touch(p) {
  fs.mkdirSync(path.dirname(p),{  recursive: true });
  fs.writeFileSync(p, "", "utf8");
}

test.after(() => {
  for (const s of LIVE) {
    try {
      s._strmDeleteWatcher.stop();
    } catch {
      /* 忽略 */
    }
    try {
      if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer);
    } catch {
      /* 忽略 */
    }
    try {
      s._fileWatcher.stop();
    } catch {
      /* 忽略 */
    }
  }
  for (const dir of DIRS) {
    try {
      fs.rmSync(dir,{  recursive: true, force: true });
    } catch {
      /* 忽略 */
    }
  }
});

test("O1 清理失效记录：只删已不存在的条目", async () => {
  const t = build();
  const a = path.join(t.media, "a.strm");
  const b = path.join(t.media, "b.strm");
  const c = path.join(t.media, "gone.strm");
  touch(a);
  touch(b);
  const records = {};
  records[a] ={  path: a, pickcode: "p1" };
  records[b] ={  path: b, pickcode: "p2" };
  records[c] ={  path: c, pickcode: "p3" };
  t.store.saveStrmRecords(records);

  const res = await t.server.dupPruneOrphans();
  assert.equal(res.success, true);
  assert.equal(res.data.removed, 1, "只应删掉失效那条");
  assert.equal(res.data.remaining, 2);

  const left = t.store.getStrmRecords();
  assert.ok(left[a] && left[b], "存在的记录必须保留");
  assert.equal(left[c], undefined, "失效记录应被删除");
});

test("O2 没有失效条目时不做改动", async () => {
  const t = build();
  const a = path.join(t.media, "a.strm");
  touch(a);
  const records = {};
  records[a] ={  path: a };
  t.store.saveStrmRecords(records);
  const before = fs.readFileSync(t.store.strmRecordsFilePath(), "utf8");

  const res = await t.server.dupPruneOrphans();
  assert.equal(res.success, true);
  assert.equal(res.data.removed, 0);
  const after = fs.readFileSync(t.store.strmRecordsFilePath(), "utf8");
  assert.equal(after, before, "没有可删的就不该重写文件");
});

test("O3 受管目录之外的条目不动", async () => {
  const t = build();
  const outside = path.join(t.dir, "other", "x.strm");
  const records = {};
  records[outside] ={  path: outside };   // 文件不存在，但不在任何 output 目录内
  t.store.saveStrmRecords(records);

  const res = await t.server.dupPruneOrphans();
  assert.equal(res.success, true);
  assert.equal(res.data.removed, 0, "目录外条目不得被清理");
  assert.ok(t.store.getStrmRecords()[outside], "目录外条目仍在");
});

test("O4 路由与前端入口已接上", () => {
  assert.match(mainSrc, /\["dup_orphan_prune", \["POST", "dupPruneOrphans"\]\]/, "路由未注册");
  assert.match(html, /id="dupOrphanPruneBtn"/, "缺少清理按钮");
  assert.match(html, /async function dismissDupOrphans\(\)/, "缺少清理函数");
});

test("S1 签到页：设置与「立即签到」同行，记录紧随其后", () => {
  const start = html.indexOf('id="tab-signin"');
  const sec = html.slice(start, html.indexOf("</section>", start));
  const head = sec.indexOf('class="signin-status-head"');
  const toggle = sec.indexOf('id="signinCfgToggle"');
  const checkin = sec.indexOf("checkinNow()");
  const hist = sec.indexOf('id="signinHistCard"');
  assert.ok(head > 0 && toggle > head, "开关应在头行内");
  assert.ok(checkin > toggle, "立即签到在开关之后");
  assert.ok(hist > checkin, "记录卡在头行之后");
});

test("S2 设置展开不换行：控件是头行里的一个块", () => {
  const start = html.indexOf('id="signinCfg"');
  const block = html.slice(start, html.indexOf("</div>", start));
  for (const id of ["checkinEnabled", "checkinTimeRange", "signinSaveBtn"]) {
    assert.ok(block.indexOf(id) >= 0, "同行控件里应包含 " + id);
  }
  assert.doesNotMatch(html, /<details id="signinSettings"/, "不应再用 details 上下铺开");
  assert.match(html, /function toggleSigninCfg\(\)/, "缺少同行开关逻辑");
});
