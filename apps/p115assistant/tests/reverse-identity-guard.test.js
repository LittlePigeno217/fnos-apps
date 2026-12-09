"use strict";

/**
 * 反向删除：身份对不上时不再按同名兜底自动删
 *
 *   R1 身份不一致（模拟重传覆盖后）→ identity_mismatch，不调用 deleteFile
 *   R2 身份一致 → 正常删除
 *   R3 用户显式确认（allowNameFallback）→ 才允许按同名删
 *   R4 走墓碑时身份不一致 → 转 pending_confirm（待确认），不删云端
 *
 * 运行：node --test tests/reverse-identity-guard.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function tempDir(tag) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-ident-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function build() {
  const dir = tempDir("s");
  const media = path.join(dir, "media");
  fs.mkdirSync(media, { recursive: true });
  const store = new Store(dir);
  const server = new Server(store);
  server.recordLog = () => {};
  server._appendHistory = () => {};
  const cfg = store.getConfig();
  cfg.strm_reverse_delete = true;
  cfg.strm_mappings = [
    { id: "m1", name: "媒体库", target_dir: media, source_path: "/", source_cid: "100", enabled: true },
  ];
  store.updateConfig(cfg);
  return { server, store, media, dir };
}

function fakeClient(deleted) {
  const dirItem = { cid: "200", n: "剧集" };
  const newMedia = { fid: "9001", n: "a.mkv", pc: "NEWPCK" };
  return {
    getDirList: async (cid) => {
      const key = String(cid);
      if (key === "100") return [dirItem];
      if (key === "200") return [newMedia];
      return [];
    },
    deleteFile: async (ids) => {
      deleted.push(ids);
    },
  };
}

test.after(() => {
  for (const dir of DIRS) {
    try {
      fs.rmSync(dir, { recursive: true, force: true });
    } catch (e) {
      /* 忽略 */
    }
  }
});

test("R1 身份对不上：不猜、不删", async () => {
  const t = build();
  const deleted = [];
  t.server._getClient = () => fakeClient(deleted);
  const p = path.join(t.media, "剧集", "a.mkv.strm");
  const entry = { path: p, pickcode: "OLD", name: "a.mkv", cloud_dir: "/剧集", mapping_id: "m1" };

  const result = await t.server._strmDeleteWatcher._deleteTrackedEntry(p, entry, t.store.getConfig());
  assert.equal(result, "identity_mismatch", "应判身份不一致");
  assert.deepEqual(deleted, [], "绝不能调用删除");
});

test("R2 身份一致：照常删", async () => {
  const t = build();
  const deleted = [];
  t.server._getClient = () => fakeClient(deleted);
  const p = path.join(t.media, "剧集", "a.mkv.strm");
  const entry = { path: p, pickcode: "NEWPCK", name: "a.mkv", cloud_dir: "/剧集", mapping_id: "m1" };

  const result = await t.server._strmDeleteWatcher._deleteTrackedEntry(p, entry, t.store.getConfig());
  assert.equal(result, "deleted");
  assert.deepEqual(deleted[0], ["9001"], "首个删除批次应是媒体文件");
});

test("R3 用户确认过才允许同名兜底", async () => {
  const t = build();
  const deleted = [];
  t.server._getClient = () => fakeClient(deleted);
  const p = path.join(t.media, "剧集", "a.mkv.strm");
  const entry = { path: p, pickcode: "OLD", name: "a.mkv", cloud_dir: "/剧集", mapping_id: "m1" };

  const result = await t.server._strmDeleteWatcher._deleteTrackedEntry(p, entry, t.store.getConfig(), {
    allowNameFallback: true,
  });
  assert.equal(result, "deleted");
  assert.deepEqual(deleted[0], ["9001"], "首个删除批次应是媒体文件");
});

test("R4 走墓碑：转待确认，不动云端", async () => {
  const t = build();
  const deleted = [];
  t.server._getClient = () => fakeClient(deleted);
  const watcher = t.server._strmDeleteWatcher;
  watcher._tombstones = {};
  watcher._saveTombstones = () => {};
  watcher._breakerActive = () => false;
  watcher._verifyOutputRoot = () => ({ ok: true });
  watcher._ownerRootFor = () => t.media;
  t.server._recordDeleteIntent = () => true;
  const intents = [];
  t.server._markDeleteIntent = (p, state) => {
    intents.push([p, state]);
    return true;
  };

  const p = path.join(t.media, "剧集", "a.mkv.strm");
  const tombstone = { path: p, pickcode: "OLD", name: "a.mkv", cloud_dir: "/剧集", mapping_id: "m1", state: "pending" };
  watcher._tombstones[p] = tombstone;

  const result = await watcher._processTombstone(p, tombstone);
  assert.equal(result, "guard_blocked", "应走转待确认分支");
  assert.equal(tombstone.state, "pending_confirm");
  assert.equal(watcher._isPendingConfirm(tombstone), true);
  assert.deepEqual(deleted, [], "云端不能被删");
  assert.ok(intents.length > 0, "意图台账应记 pending");
});
