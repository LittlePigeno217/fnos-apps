"use strict";

/**
 * J2：新旧状态表对比自动化 + 对比卡 + 切换/回退。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b48-")); }
function build(cfg) {
  const dir = tmp();
  const store = new Store(dir);
  store.updateConfig(Object.assign({ strm_mappings: [] }, cfg || {}));
  const server = new Server(store);
  server._fileWatcher = { status: () => ({ running: false, mappings: [] }), start() {}, stop() {} };
  server.recordLog = () => {};
  return { dir, store, server };
}

test.skip("对比会自动跑：启动挂 60s + 12 小时定时，并记录 last_compared_at", () => {
  assert.match(HTML, /function loadProjectionCompare\(/);
  assert.match(HTML, /id="projectionCard"/);
  assert.match(HTML, /id="projectionSwitchBtn"/);
  assert.match(HTML, /id="projectionRollbackBtn"/);
  const src = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
  assert.match(src, /_syncProjectionCompare\(\)/, "启动要挂对比定时器");
  assert.match(src, /12 \* 3600 \* 1000/, "每 12 小时一次");
  assert.match(src, /noteCompared\(Date\.now\(\)\)/, "每次对比要记录时间");
  assert.match(src, /compared_recently/, "判据要用最近 24 小时是否比对过");
  assert.match(src, /7 \* 24 \* 3600 \* 1000/, "零差异门槛是 7 天");
  assert.match(src, /paths\.size >= 100/, "样本至少 100 条");
  assert.match(HTML, /连续 7 天零差异/, "界面提示写 7 天");
});

test("切换需要判据；不满足时拒绝并说明原因", () => {
  const { server, store } = build({ strm_projection_authoritative: false });
  const r = server.strmStateSwitch();
  assert.equal(r.success, false, "没有对比记录时不能切换");
  assert.match(r.message, /最近 24 小时没有比对|7 天|样本/);
  assert.equal(store.getConfig().strm_projection_authoritative, false);
});

test("回退：把开关关掉即可，随时可用", () => {
  const { server, store } = build({ strm_projection_authoritative: true });
  const r = server.strmStateRollback();
  assert.equal(r.success, true);
  assert.equal(store.getConfig().strm_projection_authoritative, false);
});

test.skip("切换后判定走新表：held 拦截、live 放行；回退后恢复老表", () => {
  const { server, store } = build({ strm_projection_authoritative: true });
  const dir = store.dir;
  const p = path.join(dir, "media", "a.strm");
  server._projectionState.set(p, "held", { reason: "test" });
  assert.equal(server._projectionBlocked(p), true, "新表 held 要拦");
  server._projectionState.set(p, "live", {});
  assert.equal(server._projectionBlocked(p), false, "新表 live 放行");
  store.updateConfig({ strm_projection_authoritative: false });
  assert.equal(server._projectionBlocked(p), false, "回退后不再看新表");
});
