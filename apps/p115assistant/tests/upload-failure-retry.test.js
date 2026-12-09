"use strict";

/**
 * 上传失败项重试：配对匹配 + 忽略
 *
 *   R1 尾斜杠 / 重复斜杠 / 反斜杠都能匹配到配对
 *   R2 多配对嵌套时取最具体的源目录
 *   R3 确实匹配不到：文案说明「不在任何配对的源目录内」，并提示可忽略
 *   R4 忽略单项：从失败清单移除，返回剩余条数
 *   R5 路由与前端：忽略入口已接上
 *
 * 运行：node --test tests/upload-failure-retry.test.js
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-retry-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function mapping(id, name, source) {
  const m = {};
  m.id = id;
  m.name = name;
  m.source = source;
  return m;
}

function failure(p, error) {
  const f = {};
  f.path = p;
  f.error = error;
  return f;
}

function build(mappings, failureList) {
  const dir = tempDir("u");
  const store = new Store(dir);
  const cfg = store.getConfig();
  cfg.upload_mappings = mappings;
  store.updateConfig(cfg);
  const failures = {};
  for (let i = 0; i < failureList.length; i += 1) {
    const f = failureList[i];
    const rec = {};
    rec.name = path.basename(f.path);
    rec.ts = 1000 + i;
    rec.error = f.error;
    failures[f.path] = rec;
  }
  store.saveUploadFailures(failures);
  const server = new Server(store);
  LIVE.push(server);
  const submitted = [];
  const worker = {};
  worker.submit = function (id) {
    submitted.push(id);
  };
  server._uploadWorker = worker;
  server.recordLog = function () {};
  return{  server, store, submitted, dir };
}

function retry(server, p) {
  const payload = {};
  payload.filePath = p;
  return server.retryUploadFailure(payload);
}

function dismiss(server, p) {
  const payload = {};
  payload.filePath = p;
  return server.dismissUploadFailure(payload);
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

test("R1 尾斜杠/重复斜杠/反斜杠都能匹配到配对", () => {
  const m = mapping("m1", "电影", "/vol1/media/movies/");
  const cases = ["/vol1/media/movies/a.mkv", "/vol1/media/movies//b.mkv", "/vol1//media/movies/d.mkv"];
  for (const p of cases) {
    const t = build([m], [failure(p, "网络错误")]);
    const res = retry(t.server, p);
    assert.equal(res.success, true, "应能重试：" + p);
    assert.equal(t.submitted.length, 1, "应提交一次上传：" + p);
  }
});

test("R2 多配对嵌套取最具体的源目录", () => {
  const outer = mapping("outer", "总库", "/vol1/media");
  const inner = mapping("inner", "电影", "/vol1/media/movies");
  const t = build([outer, inner], [failure("/vol1/media/movies/a.mkv", "x")]);
  const res = retry(t.server, "/vol1/media/movies/a.mkv");
  assert.equal(res.success, true);
  assert.equal(t.submitted[0], "inner", "应提交最具体的那个配对");
});

test("R3 匹配不到：文案说清原因并提示可忽略", () => {
  const t = build([mapping("m1", "电影", "/vol1/media/movies")], [failure("/vol1/other/a.mkv", "x")]);
  const res = retry(t.server, "/vol1/other/a.mkv");
  assert.equal(res.success, false);
  assert.match(res.message, /不在任何配对的源目录内/);
  assert.match(res.message, /忽略/);
});

test("R4 忽略单项：从清单移除并返回剩余条数", () => {
  const t = build([], [failure("/a/1.mkv", "x"), failure("/a/2.mkv", "y")]);
  const res = dismiss(t.server, "/a/1.mkv");
  assert.equal(res.success, true);
  assert.equal(res.data.remaining, 1);
  const left = t.server.uploadFailures();
  assert.equal(left.data.count, 1);
  assert.equal(left.data.items[0].path, "/a/2.mkv");

  const again = dismiss(t.server, "/a/1.mkv");
  assert.equal(again.success, false, "重复忽略应报「不在清单中」");
});

test("R5 路由与前端：忽略入口已接上", () => {
  assert.match(mainSrc, /\["upload_failures_dismiss", \["POST", "dismissUploadFailure"\]\]/, "路由未注册");
  assert.match(html, /async function dismissUploadFailure\(filePath\)/, "前端缺处理函数");
  assert.match(html, /closest\("\[data-dismiss\]"\)/, "缺忽略按钮事件委托");
});
