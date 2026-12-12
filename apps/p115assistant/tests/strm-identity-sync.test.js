"use strict";

/**
 * 重传后同步台账网盘身份
 *
 *   S1 同一路径的多条记录（不同映射）都被刷成新 pickcode
 *   S2 幂等：重复执行不再写盘
 *   S3 没有 pickcode 时不动记录
 *   S4 保存失败：不抛错、原记录保留
 *
 * 运行：node --test tests/strm-identity-sync.test.js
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-ident-sync-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function build() {
  const root = tempDir("s");
  const media = path.join(root, "media");
  fs.mkdirSync(media, { recursive: true });
  const store = new Store(root);
  const server = new Server(store);
  server.recordLog = () => {};
  return{  server, store, media, root };
}

function seed(store, strmPath, pickcode){ 
  const mk = (mappingId, rel, p, name, pc) =>{ 
    const r ={  mapping_id: mappingId, mapping_name: "Strm通道", rel: rel, path: p,
      name: name, size: 1000, mtime: 0,
      cloud_path: "/媒体库/剧集/" + name, cloud_dir: "/媒体库/剧集",
      source_cid: "100", target_dir: "/tmp/media", synced_at: 1,
      verify_state: "", verify_at: 0, pickcode: pc };
    return r;
  };
  const records ={  };
  records["m1:剧集/a.mkv.strm"] = mk("m1", "剧集/a.mkv.strm", strmPath, "a.mkv", pickcode);
  records["m2:剧集/a.mkv.strm"] = mk("m2", "剧集/a.mkv.strm", strmPath, "a.mkv", pickcode);
  records["m3:剧集/other.strm"] = mk("m3", "剧集/other.strm",
    strmPath.replace(/a\.mkv\.strm$/, "other.strm"), "other.mkv", "KEEP");
  store.saveStrmRecords(records);
}

test.after(() => {
  for (const dir of DIRS) {
    try {
      fs.rmSync(dir,{  recursive: true, force: true });
    } catch (e) {
      /* 忽略 */
    }
  }
});

test("S1 同路径多条记录一起换成新身份", () => {
  const t = build();
  const strm = path.join(t.media, "剧集", "a.mkv.strm");
  seed(t.store, strm, "OLD");

  const res = t.server._syncStrmIdentityForPath(strm, {
    pickcode: "NEW",
    name: "a.mkv",
    size: 2222,
    cloud_dir: "/媒体库/剧集",
    cloud_path: "/媒体库/剧集/a.mkv",
    source_cid: "100",
  });
  assert.equal(res.updated, 2, "两条同路径记录都该更新");

  const after = t.store.getStrmRecords();
  assert.equal(after["m1:剧集/a.mkv.strm"].pickcode, "NEW");
  assert.equal(after["m2:剧集/a.mkv.strm"].pickcode, "NEW");
  assert.equal(after["m1:剧集/a.mkv.strm"].size, 2222);
  assert.equal(after["m3:剧集/other.strm"].pickcode, "KEEP", "别的路径不能被改");
});

test("S2 幂等：第二次不再写盘", () => {
  const t = build();
  const strm = path.join(t.media, "剧集", "a.mkv.strm");
  seed(t.store, strm, "OLD");
  const identity ={  pickcode: "NEW", size: 2222, cloud_dir: "/媒体库/剧集" };

  const first = t.server._syncStrmIdentityForPath(strm, identity);
  assert.equal(first.updated, 2);

  let saves = 0;
  const originalSave = t.server._saveStrmRecords.bind(t.server);
  t.server._saveStrmRecords = (records) => {
    saves += 1;
    return originalSave(records);
  };
  // 时间戳会让 synced_at 变，这里固定住，验证"值没变就不写"
  const frozen = t.store.getStrmRecords();
  frozen["m1:剧集/a.mkv.strm"].synced_at = 111;
  frozen["m2:剧集/a.mkv.strm"].synced_at = 111;
  t.store.saveStrmRecords(frozen);
  const second = t.server._syncStrmIdentityForPath(strm, identity);
  assert.equal(second.updated, 0, "身份值没变，重跑应为 0");
  assert.equal(saves, 0, "身份值没变时不应再写盘");
  const third = t.server._syncStrmIdentityForPath(strm,{  pickcode: "NEXT" });
  assert.equal(third.updated, 2, "身份真的变了才更新");
  assert.equal(saves, 1);
});

test("S3 没有新 pickcode 就不动记录", () => {
  const t = build();
  const strm = path.join(t.media, "剧集", "a.mkv.strm");
  seed(t.store, strm, "OLD");
  const res = t.server._syncStrmIdentityForPath(strm,{  pickcode: "" });
  assert.equal(res.updated, 0);
  assert.equal(res.reason, "no_pickcode");
  assert.equal(t.store.getStrmRecords()["m1:剧集/a.mkv.strm"].pickcode, "OLD");
});

test("S4 保存失败不抛错、原记录保留", () => {
  const t = build();
  const strm = path.join(t.media, "剧集", "a.mkv.strm");
  seed(t.store, strm, "OLD");
  t.server._saveStrmRecords = () => {
    throw new Error("disk full");
  };
  const res = t.server._syncStrmIdentityForPath(strm,{  pickcode: "NEW" });
  assert.equal(res.updated, 0);
  assert.match(String(res.error), /disk full/);
  assert.equal(t.store.getStrmRecords()["m1:剧集/a.mkv.strm"].pickcode, "OLD", "原记录必须还在");
});
