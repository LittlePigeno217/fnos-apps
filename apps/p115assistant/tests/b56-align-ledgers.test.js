"use strict";

/** 硬规则：全量生成后两个账本 pickcode 必须一致（以 strm_records 为准）。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b56-")); }

test("对齐：上传台账旧身份回写成 strm_records 的真实身份，只改 pickcode", () => {
  const dir = tmp();
  const store = new Store(dir);
  const server = new Server(store);
  server.recordLog = () => {};
  const cfg = store.getConfig();
  cfg.upload_mappings = [{ id: "m1", name: "t", source: "/media/link", target_cid: "1", target_path: "/媒体库/已整理", enabled: true }];
  store.saveConfig(cfg);
  const up = store.getUploadRecords();
  up.upsertByKey("/media/link/show/Season 1/e01.mkv", { size: 100, pickcode: "oldpickcode000001" });
  store.saveUploadRecords(up);
  const strm = {
    "x:show/Season 1/e01.strm": {
      mapping_id: "x", rel: "show/Season 1/e01.strm", name: "e01.mkv",
      pickcode: "newpickcode000001", path: "/out/show/Season 1/e01.strm",
    },
  };
  store.saveStrmRecords(strm);
  const r = server._alignLedgerIdentities();
  assert.equal(r.changed, 1);
  const after = store.getUploadRecords().get("/media/link/show/Season 1/e01.mkv");
  assert.equal(after.pickcode, "newpickcode000001");
  assert.equal(after.identity_status, "aligned");
  assert.equal(after.size, 100, "大小不能被改");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("对齐：已一致或找不到对应 strm 的不动", () => {
  const dir = tmp();
  const store = new Store(dir);
  const server = new Server(store);
  server.recordLog = () => {};
  const cfg = store.getConfig();
  cfg.upload_mappings = [{ id: "m1", name: "t", source: "/media/link", target_cid: "1", target_path: "/媒体库/已整理", enabled: true }];
  store.saveConfig(cfg);
  const up = store.getUploadRecords();
  up.upsertByKey("/media/link/a.mkv", { size: 1, pickcode: "samepickcode00001" });
  up.upsertByKey("/media/link/b.mkv", { size: 1, pickcode: "otherpickcode0001" });
  store.saveUploadRecords(up);
  store.saveStrmRecords({ "x:a.strm": { mapping_id: "x", rel: "a.strm", name: "a.mkv", pickcode: "samepickcode00001" } });
  const r = server._alignLedgerIdentities();
  assert.equal(r.changed, 0);
  assert.equal(store.getUploadRecords().get("/media/link/b.mkv").pickcode, "otherpickcode0001");
  fs.rmSync(dir, { recursive: true, force: true });
});
