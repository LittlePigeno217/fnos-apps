"use strict";

/**
 * 反向删除重设计第一期：新状态表双写 + 对比面板（不改任何判定、不动界面）。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;
const { ProjectionState } = require("../fnos/app/server/projection-state");

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-proj-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("状态表：状态机合法值 + 落盘后重启可读", () => {
  const dir = tmp();
  const p1 = new ProjectionState({ dataDir: dir });
  assert.equal(p1.set("/m/a.strm", "deleted", { reason: "用户删了" }), true);
  assert.equal(p1.set("/m/b.strm", "missing", {}), true);
  assert.equal(p1.set("/m/c.strm", "乱写", {}), false, "非法状态必须拒绝");
  p1.flush();
  const p2 = new ProjectionState({ dataDir: dir });
  assert.equal(p2.get("/m/a.strm").state, "deleted");
  assert.equal(p2.get("/m/b.strm").state, "missing");
  assert.ok(p2.get("/m/b.strm").first_missing_at > 0, "missing 要记首次缺失时间");
});

test("双写：记录删除意图 → 新表 deleted；撤销 → live", () => {
  const root = tmp();
  const server = new Server(new Store(root));
  const f = path.join(root, "x.strm");
  server._recordDeleteIntent(f, { pickcode: "pc1", cloud_dir: "/m" }, "manual");
  assert.equal(server._projectionState.get(f).state, "deleted");
  server._reviveDeleteIntent(f);
  assert.equal(server._projectionState.get(f).state, "live");
});

test("双写：待重建标记 → held，重建完成 → live", () => {
  const root = tmp();
  const server = new Server(new Store(root));
  const f = path.join(root, "y.strm");
  server._markRebuildPending([f], "dismiss");
  assert.equal(server._projectionState.get(f).state, "held");
  assert.ok(server._projectionState.get(f).hold_until > Date.now());
  server._clearRebuildPending(f);
  assert.equal(server._projectionState.get(f).state, "live");
});

test("对比面板：两边一致时差异为 0，并开始累计「零差异」起点", () => {
  const root = tmp();
  const server = new Server(new Store(root));
  const f = path.join(root, "z.strm");
  server._recordDeleteIntent(f, { pickcode: "pc2" }, "manual");
  const r = server.strmStateCompare();
  assert.equal(r.success, true, r.message);
  assert.equal(r.data.diff_count, 0, "双写之后两边应当一致：" + JSON.stringify(r.data.diffs));
  assert.ok(r.data.zero_diff_since > 0, "零差异要记开始时间");
  assert.equal(r.data.ready_to_switch, false, "刚零差异不能马上切");
});

test("对比面板：只写新表、老数据没有 → 记为差异", () => {
  const root = tmp();
  const server = new Server(new Store(root));
  const f = path.join(root, "only-new.strm");
  server._projectionState.set(f, "deleted", { reason: "手工造的" });
  const r = server.strmStateCompare();
  assert.equal(r.data.diff_count >= 1, true);
  const one = r.data.diffs.find((d) => d.path === f);
  assert.ok(one, "差异里要有这条");
  assert.equal(one.legacy, "(无)");
  assert.equal(one.next, "deleted");
  assert.equal(r.data.zero_diff_since, 0, "有差异就要把起点清零");
});

