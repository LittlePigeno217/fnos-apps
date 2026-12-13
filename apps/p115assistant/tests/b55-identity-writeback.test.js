"use strict";

/** 上传身份写入：17 位才落台账；24 位留空，由下一次目录列表按同名+同大小回填。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const { IncrementalRecordStore } = require("../fnos/app/server/records");

function build() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b55-"));
  const server = new Server(new Store(dir));
  server.recordLog = () => {};
  return { server, dir };
}

test("24 位十六进制不写台账；17 位照常写", () => {
  const { server, dir } = build();
  assert.equal(server._pickcodeForLedger("6b084586b2a5ea11db5985e1"), "", "24 位要丢弃");
  assert.equal(server._pickcodeForLedger("d13gar2hystnxxyqs"), "d13gar2hystnxxyqs");
  assert.equal(server._pickcodeForLedger(""), "");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("回填：同名同大小唯一候选 → 写成 17 位", () => {
  const { server, dir } = build();
  const file = path.join(dir, "a.mkv");
  fs.writeFileSync(file, Buffer.alloc(10));
  const records = new IncrementalRecordStore({});
  records.markUploaded(file, "c1", undefined, { method: "upload", pickcode: "" });
  const items = [
    { fn: "a.mkv", fc: "1", fs: 10, pc: "ctpjr0z31shfkdb9v" },
    { fn: "b.mkv", fc: "1", fs: 99, pc: "otherpickcodexxxx" },
  ];
  assert.equal(server._reconcileRecordIdentity(records, file, "a.mkv", items, 10), true);
  assert.equal(records.get(file).pickcode, "ctpjr0z31shfkdb9v");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("回填：多个同名候选不猜；大小不一致不填", () => {
  const { server, dir } = build();
  const file = path.join(dir, "a.mkv");
  fs.writeFileSync(file, Buffer.alloc(10));
  const records = new IncrementalRecordStore({});
  records.markUploaded(file, "c1", undefined, { method: "upload", pickcode: "6b084586b2a5ea11db5985e1" });
  assert.equal(server._reconcileRecordIdentity(records, file, "a.mkv", [
    { fn: "a.mkv", fc: "1", fs: 10, pc: "aaaaaaaaaaaaaaaaa" },
    { fn: "a.mkv", fc: "1", fs: 10, pc: "bbbbbbbbbbbbbbbbb" },
  ], 10), false);
  assert.equal(server._reconcileRecordIdentity(records, file, "a.mkv", [
    { fn: "a.mkv", fc: "1", fs: 11, pc: "ccccccccccccccccc" },
  ], 10), false);
  fs.rmSync(dir, { recursive: true, force: true });
});
