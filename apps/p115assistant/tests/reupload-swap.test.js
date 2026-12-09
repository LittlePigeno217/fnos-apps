"use strict";

/**
 * 重传覆盖：上传前让位旧文件，成功后删除，保证目录内只有一个同名
 *
 *   W1 有一个同名旧文件 → 改名让位，上传成功后删掉，目录只剩新文件
 *   W2 内容不变（秒传）→ 同样只留一份
 *   W3 同名文件 ≥2 → 拒绝，不删任何文件
 *   W4 上传失败 → 旧文件改回原名，不留空窗
 *   W5 完成后自校验发现不只一份 → 报错并保留现场
 *
 * 运行：node --test tests/reupload-swap.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];

function build() {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-swap-"));
  DIRS.push(root);
  const store = new Store(root);
  const server = new Server(store);
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level || "", String(msg)]);
  return { server, store, logs, root };
}

function fakeClient(initialItems) {
  const items = initialItems.map((it) => Object.assign({}, it));
  const deleted = [];
  return {
    items,
    deleted,
    async getDirList() {
      return items.map((it) => Object.assign({}, it));
    },
    async renameItem(id, name) {
      const hit = items.find((it) => String(it.fid) === String(id));
      if (!hit) throw new Error("找不到文件");
      hit.n = name;
    },
    async deleteFile(ids) {
      const list = Array.isArray(ids) ? ids : [ids];
      for (const id of list) {
        const idx = items.findIndex((it) => String(it.fid) === String(id));
        if (idx >= 0) {
          items.splice(idx, 1);
          deleted.push(String(id));
        }
      }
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

test("W1 有同名旧文件：让位 → 上传 → 删除旧文件，只剩一份", async () => {
  const t = build();
  const client = fakeClient([{ fid: "old1", n: "片.mkv", pc: "OLD" }]);

  const slot = await t.server._parkCloudDuplicate(client, "dir1", "片.mkv");
  assert.equal(slot.ok, true);
  assert.ok(slot.parked && slot.parked.id === "old1");
  assert.match(client.items[0].n, /^片\.mkv\.p115-old-\d+\.tmp$/);

  client.items.push({ fid: "new1", n: "片.mkv", pc: "NEW" });
  const done = await t.server._finalizeParkedDuplicate(client, "dir1", slot.parked, "片.mkv", {
    fileItem:{  pickcode: "NEW" },
  });
  assert.equal(done.verified, true);
  assert.deepEqual(client.deleted, ["old1"]);
  const sameName = client.items.filter((it) => it.n === "片.mkv");
  assert.equal(sameName.length, 1, "目录里必须只剩一个同名文件");
  assert.equal(sameName[0].pc, "NEW");
});

test("W2 内容不变（秒传）：同样只留一份，标识不变", async () => {
  const t = build();
  const client = fakeClient([{ fid: "old1", n: "片.mkv", pc: "SAME" }]);

  const slot = await t.server._parkCloudDuplicate(client, "dir1", "片.mkv");
  client.items.push({ fid: "new1", n: "片.mkv", pc: "SAME" });
  const done = await t.server._finalizeParkedDuplicate(client, "dir1", slot.parked, "片.mkv", {
    fileItem:{  pickcode: "SAME" },
  });
  assert.equal(done.verified, true);
  assert.equal(client.items.filter((it) => it.n === "片.mkv").length, 1);
});

test("W3 同名文件有两个：拒绝，不删任何东西", async () => {
  const t = build();
  const client = fakeClient([
   {  fid: "a", n: "片.mkv", pc: "A" },
   {  fid: "b", n: "片.mkv", pc: "B" },
  ]);
  const slot = await t.server._parkCloudDuplicate(client, "dir1", "片.mkv");
  assert.equal(slot.ok, false);
  assert.match(String(slot.reason), /2 个同名文件/);
  assert.deepEqual(client.deleted, [], "不能删任何文件");
  assert.equal(client.items.length, 2, "现场保持原样");
});

test("W4 上传失败：旧文件改回原名，不留空窗", async () => {
  const t = build();
  const client = fakeClient([{ fid: "old1", n: "片.mkv", pc: "OLD" }]);
  const slot = await t.server._parkCloudDuplicate(client, "dir1", "片.mkv");
  assert.match(client.items[0].n, /p115-old/);

  const restored = await t.server._restoreParkedDuplicate(client, "dir1", slot.parked, "片.mkv");
  assert.equal(restored.restored, true);
  assert.equal(client.items[0].n, "片.mkv", "旧文件必须改回原名");
  assert.deepEqual(client.deleted, [], "不能误删旧文件");
});

test("W5 完成后仍有多份：自校验报错并保留现场", async () => {
  const t = build();
  const client = fakeClient([{ fid: "old1", n: "片.mkv", pc: "OLD" }]);
  const slot = await t.server._parkCloudDuplicate(client, "dir1", "片.mkv");
  client.items.push({ fid: "new1", n: "片.mkv", pc: "NEW" });
  client.items.push({ fid: "new2", n: "片.mkv", pc: "NEW2" });

  const done = await t.server._finalizeParkedDuplicate(client, "dir1", slot.parked, "片.mkv", {
    fileItem:{  pickcode: "NEW" },
  });
  assert.equal(done.verified, false);
  assert.match(String(done.reason), /count=2/);
  assert.ok(
    t.logs.some((entry) => entry[0] === "ERROR" && entry[1].includes("自校验失败")),
    "必须打 ERROR 日志"
  );
  assert.equal(client.items.filter((it) => it.n === "片.mkv").length, 2, "现场不清理");
});
