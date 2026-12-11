"use strict";

/**
 * 身份冲突三档必须覆盖两条路径：文件未变化（原有）+ 文件变化重传（本次接上）。
 * 约束：不联网，只用 fake client。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

const LIVE = [];
test.after(() => {
  for (const s of LIVE) {
    try { s._strmDeleteWatcher.stop(); } catch (e) {}
    try { s._fileWatcher.stop(); } catch (e) {}
    try { s._clearWatchRetry && s._clearWatchRetry(); } catch (e) {}
  }
});

/** 造一个「文件已变化」的上传环境：记录里的指纹与磁盘不一致，云端同名文件身份也不同。 */
function build(policy, opts) {
  opts = opts || {};
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-policy-" + policy + "-"));
  const store = new Store(dir);
  store.updateConfig({
    enabled: true,
    upload_media_extensions: ".mkv,.mp4",
    upload_conflict_policy: policy,
  });
  const server = new Server(store);
  LIVE.push(server);
  const srcDir = path.join(dir, "src");
  fs.mkdirSync(srcDir, { recursive: true });
  const file = path.join(srcDir, "a.mkv");
  fs.writeFileSync(file, "new-content");
  // 记录：指纹故意写成「旧文件」，所以 hasChanged=true 走重传路径
  const records = store.getUploadRecords();
  records.markUploaded({
    filePath: file,
  }.filePath || file, "9", undefined, { pickcode: opts.recordPickcode || "old_pc" });
  records._records[file].size = 1;
  records._records[file].mtime_ns = "1";
  store.saveUploadRecords(records);

  const calls = { upload: 0, rename: 0, dirList: 0 };
  const remotePc = opts.remotePickcode || "remote_pc";
  server._getClient = () => ({
    async getItemById() { return { type: "dir", fileid: "9", path: "/Media" }; },
    async ensureRemoteDir() { return { fileid: "9", path: "/Media" }; },
    async getDirList() { calls.dirList += 1; return [{ n: "a.mkv", pc: remotePc, fid: "11" }]; },
    async getItem() { return { pickcode: remotePc }; },
    async renameItem() { calls.rename += 1; return true; },
    async deleteItem() { return true; },
    async uploadFile() { calls.upload += 1; return { success: true, reused: false, fileItem: { pickcode: "new_pc" } }; },
  });
  const mapping = { id: "u1", name: "库", source: srcDir, target_cid: "9" };
  return { dir, store, server, file, mapping, calls };
}

test("文件已变化 + 询问：不上传、不动云端，只挂冲突清单", async () => {
  const c = build("ask");
  await c.server._runUploadMapping(c.mapping, c.store.getConfig());
  assert.equal(c.calls.upload, 0, "「询问」不许上传");
  assert.equal(c.calls.rename, 0, "「询问」不许给云端文件让位改名");
  const conflicts = c.store.getUploadConflicts();
  assert.ok(Object.keys(conflicts).length >= 1, "要挂一条冲突清单");
});

test("文件已变化 + 采用远端：不上传，记录身份改成云端现状", async () => {
  const c = build("adopt");
  await c.server._runUploadMapping(c.mapping, c.store.getConfig());
  assert.equal(c.calls.upload, 0, "采用远端不许上传");
  assert.equal(c.calls.rename, 0, "采用远端不许改名");
  const records = c.store.getUploadRecords();
  const entry = records.get(c.file) || records._records[c.file] || {};
  assert.equal(String(entry.pickcode || ""), "remote_pc", "记录里的身份要改成远端的");
});

test("文件已变化 + 重传覆盖：照旧让位 + 上传（行为不变）", async () => {
  const c = build("reupload");
  await c.server._runUploadMapping(c.mapping, c.store.getConfig());
  assert.equal(c.calls.upload, 1, "重传覆盖要真的上传");
  assert.equal(c.calls.rename, 1, "重传覆盖先给同名旧文件让位");
});

test("身份一致（云端 pickcode 与记录相同）：不该被拦，照常上传", async () => {
  const c = build("ask", { recordPickcode: "same_pc", remotePickcode: "same_pc" });
  await c.server._runUploadMapping(c.mapping, c.store.getConfig());
  assert.equal(c.calls.upload, 1, "没有冲突就该照常上传");
});

test("性能：判定复用同一次目录列表，不额外多发请求", async () => {
  const c = build("ask");
  await c.server._runUploadMapping(c.mapping, c.store.getConfig());
  assert.equal(c.calls.dirList, 1, "每次上传只列一次目录（判定与让位共用）");
});

