"use strict";
/** Emby 快照对比 → 延迟删除清单：消失 3 轮确认、回来撤销、只报不删。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { EmbyWatch } = require("../fnos/app/server/emby-watch");
const { MediaMissingQueue } = require("../fnos/app/server/media-missing");

function mk() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "embyw-"));
  const server = { store: { dir, getConfig: () => ({ emby_url: "http://127.0.0.1:8096", emby_api_key: "k" }) } };
  server._mediaMissingQueue = new MediaMissingQueue(server);
  const w = new EmbyWatch(server);
  return { server, w, dir };
}

test("快照对比：消失满 3 轮进清单，回来撤销", async () => {
  const { server, w, dir } = mk();
  w.fetchAll = async () => ({ "1": "/a/1.strm", "2": "/a/2.strm" });
  await w.tick();                                   // 基线
  w.fetchAll = async () => ({ "1": "/a/1.strm" });  // 2 消失
  await w.tick(); await w.tick();
  assert.equal(server._mediaMissingQueue.list().length, 0, "不足 3 轮不进清单");
  await w.tick();
  const it = server._mediaMissingQueue.list().find((x) => x.emby_id === "2");
  assert.ok(it, "满 3 轮进入清单");
  assert.equal(it.reason, "emby_item_removed");
  assert.ok(Date.parse(it.due_at) - Date.now() > 23 * 3600 * 1000, "等待期 24 小时");
  w.fetchAll = async () => ({ "1": "/a/1.strm", "2": "/a/2.strm" });
  await w.tick();
  assert.equal(it.state, "cancelled", "回来应撤销");
  assert.equal(server._mediaMissingQueue.status().executing, false, "只报不删");
  fs.rmSync(dir, { recursive: true, force: true });
});
