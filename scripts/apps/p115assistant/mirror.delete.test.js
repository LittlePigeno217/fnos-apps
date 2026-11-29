"use strict";
// p115assistant 反向删除（本地已删除 → 云端进 115 回收站）验收单测（零依赖，node --test）。
//
// 覆盖：
//   1) 开关关闭时 mirror_scan / mirror_delete 一律报错
//   2) 本地文件仍存在 → 不是候选
//   3) 本地文件缺失 + 云端同名文件存在 → 候选（含 cloud_id/size/cloud_dir）
//   4) 本地文件缺失 + 云端也不存在 → already_gone，并清理上传记录
//   5) mirror_delete 缺少 confirm → 拒绝
//   6) 非本次扫描候选的 id → 整批拒绝
//   7) 单次 ids 超过 200 → 拒绝
//   8) 确认删除 → deleteFile 只调用一次、记录删除、历史新增「反向删除」
//
// 用法：node --test scripts/apps/p115assistant/mirror.delete.test.js

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SERVER_PATH = path.join(__dirname, "../../../apps/p115assistant/fnos/app/server/server.js");
const RECORDS_PATH = path.join(__dirname, "../../../apps/p115assistant/fnos/app/server/records.js");
const { Server } = require(SERVER_PATH);
const { IncrementalRecordStore } = require(RECORDS_PATH);

const MEDIA_EXTS =
  ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.m4a,.flv,.m2ts,.tp,.f4v";

function makeClient(cloudTree) {
  const calls = { deletes: [] };
  return {
    calls,
    getDirList: async (cid) => cloudTree[cid] || [],
    deleteFile: async (ids) => {
      calls.deletes.push(ids);
    },
  };
}

function makeEnv(options) {
  const opts = options || {};
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "p115-mirror-del-"));
  const source = path.join(root, "src");
  fs.mkdirSync(source, { recursive: true });
  const mapping = {
    id: "map-1",
    name: "测试映射",
    source,
    target_cid: "0",
    target_path: "/媒体库",
    enabled: true,
  };
  const config = {
    upload_mirror_delete: opts.flag === undefined ? true : opts.flag,
    upload_mappings: [mapping],
    upload_media_extensions: MEDIA_EXTS,
  };
  const records = new IncrementalRecordStore({});
  const history = [];
  const store = {
    dir: root,
    getConfig() {
      return Object.assign({}, config, { upload_mappings: config.upload_mappings.slice() });
    },
    getUploadRecords() {
      return records;
    },
    saveUploadRecords() {},
    appendHistory(item) {
      history.push(item);
    },
  };
  const client = makeClient(
    opts.cloudTree || {
      "0": [
        { n: "电影", cid: "101", fc: "0" },
        { n: "保留.mkv", fid: "1000", fc: "1", size: 10 },
      ],
      101: [{ n: "a.mkv", fid: "1001", fc: "1", size: 100 }],
    }
  );
  const server = new Server(store);
  server._getClient = () => client;
  return { root, source, mapping, config, records, history, store, client, server };
}

function cleanup(env) {
  fs.rmSync(env.root, { recursive: true, force: true });
}

test("开关关闭：mirror_scan / mirror_delete 一律报错", async () => {
  const env = makeEnv({ flag: false });
  try {
    env.records.upsertByKey(path.join(env.source, "缺失.mkv"), { target: "0", method: "upload" });
    const scan = await env.server.mirrorScan({});
    assert.strictEqual(scan.success, false, "关闭时扫描必须失败");
    assert.match(scan.message, /未开启/, "错误信息应提示需先开启");
    const del = await env.server.mirrorDelete({ confirm: true, ids: ["x"] });
    assert.strictEqual(del.success, false, "关闭时删除必须失败");
    assert.match(del.message, /未开启/);
    assert.strictEqual(env.client.calls.deletes.length, 0, "关闭时不得调用 115 删除接口");
  } finally {
    cleanup(env);
  }
});

test("扫描：本地在/本地缺失云端在/云端也不在 三种情况", async () => {
  const env = makeEnv();
  try {
    const existing = path.join(env.source, "保留.mkv");
    fs.writeFileSync(existing, Buffer.alloc(10));
    const missing = path.join(env.source, "电影", "a.mkv");
    const gone = path.join(env.source, "已消失.mkv");
    // 上传记录用 upsertByKey：markUploaded 会 statSync 本地文件，本地已删除时无法使用。
    env.records.upsertByKey(existing, { size: 10, target: "0", method: "upload", name: "保留.mkv" });
    env.records.upsertByKey(missing, { size: 100, target: "0", method: "upload", name: "a.mkv" });
    env.records.upsertByKey(gone, { size: 50, target: "0", method: "reused", name: "已消失.mkv" });
    // 附属文件记录不属于反向删除对象（非媒体扩展名）
    env.records.upsertByKey(path.join(env.source, "电影", "a.srt"), { size: 20, target: "0", method: "upload" });

    const r = await env.server.mirrorScan({});
    assert.strictEqual(r.success, true, r.message);
    const data = r.data;
    assert.strictEqual(data.scanned, 3, "只统计归属该映射的媒体记录");
    assert.strictEqual(data.already_gone, 1, "云端不存在应计入 already_gone");
    assert.strictEqual(data.candidates.length, 1, "只有本地缺失且云端存在的媒体是候选");

    const cand = data.candidates[0];
    assert.strictEqual(cand.record_key, missing);
    assert.strictEqual(cand.local_path, missing);
    assert.strictEqual(cand.cloud_name, "a.mkv");
    assert.strictEqual(cand.cloud_id, "1001");
    assert.strictEqual(cand.size, 100);
    assert.strictEqual(cand.cloud_dir, "/媒体库/电影");
    assert.strictEqual(cand._is_dir, undefined, "内部字段不得外泄");
    assert.strictEqual(cand._mapping_id, undefined, "内部字段不得外泄");

    assert.strictEqual(Object.keys(env.records.getByKey(gone)).length, 0, "already_gone 记录应被清理");
    assert.ok(env.records.getByKey(missing).target, "候选记录必须保留到确认删除后");
    assert.strictEqual(env.client.calls.deletes.length, 0, "扫描不得删除任何东西");
  } finally {
    cleanup(env);
  }
});

test("删除保护：缺 confirm、非候选、超过 200 项均拒绝", async () => {
  const env = makeEnv();
  try {
    const missing = path.join(env.source, "电影", "a.mkv");
    env.records.upsertByKey(missing, { size: 100, target: "0", method: "upload", name: "a.mkv" });
    const scan = await env.server.mirrorScan({});
    assert.strictEqual(scan.success, true, scan.message);
    const key = scan.data.candidates[0].record_key;

    const noConfirm = await env.server.mirrorDelete({ ids: [key] });
    assert.strictEqual(noConfirm.success, false, "缺 confirm 必须拒绝");
    assert.match(noConfirm.message, /确认/);

    const notCandidate = await env.server.mirrorDelete({ confirm: true, ids: [key, "not-a-candidate"] });
    assert.strictEqual(notCandidate.success, false, "含非候选 id 必须整批拒绝");
    assert.match(notCandidate.message, /不在本次扫描/);

    const tooMany = await env.server.mirrorDelete({
      confirm: true,
      ids: Array.from({ length: 201 }, (_, i) => `id-${i}`),
    });
    assert.strictEqual(tooMany.success, false, "超过 200 项必须拒绝");
    assert.match(tooMany.message, /200/);

    assert.strictEqual(env.client.calls.deletes.length, 0, "被拒绝时不得调用删除接口");
    assert.ok(env.records.getByKey(missing).target, "被拒绝时记录必须保留");
  } finally {
    cleanup(env);
  }
});

test("确认删除：deleteFile 一次、记录清理、历史新增反向删除", async () => {
  const env = makeEnv();
  try {
    const missing = path.join(env.source, "电影", "a.mkv");
    env.records.upsertByKey(missing, { size: 100, target: "0", method: "upload", name: "a.mkv" });
    const scan = await env.server.mirrorScan({});
    assert.strictEqual(scan.success, true, scan.message);
    const key = scan.data.candidates[0].record_key;

    const r = await env.server.mirrorDelete({ confirm: true, ids: [key] });
    assert.strictEqual(r.success, true, r.message);
    assert.strictEqual(r.data.deleted, 1);
    assert.strictEqual(env.client.calls.deletes.length, 1, "deleteFile 只调用一次");
    assert.deepStrictEqual(env.client.calls.deletes[0], ["1001"], "传入云端文件 id");
    assert.strictEqual(Object.keys(env.records.getByKey(missing)).length, 0, "成功后记录删除");
    assert.strictEqual(env.history.length, 1, "应新增一条历史");
    assert.strictEqual(env.history[0].title, "反向删除");
    assert.match(env.history[0].detail, /1 项/);
    assert.match(env.history[0].detail, /回收站/);
  } finally {
    cleanup(env);
  }
});

test("扫描缓存 10 分钟过期：过期后确认删除被拒绝，要求重新扫描", async () => {
  const env = makeEnv();
  try {
    const missing = path.join(env.source, "电影", "a.mkv");
    env.records.upsertByKey(missing, { size: 100, target: "0", method: "upload", name: "a.mkv" });
    const scan = await env.server.mirrorScan({});
    assert.strictEqual(scan.success, true, scan.message);
    const key = scan.data.candidates[0].record_key;
    env.server._mirrorDeleteScan.ts = Date.now() - 11 * 60 * 1000;
    const r = await env.server.mirrorDelete({ confirm: true, ids: [key] });
    assert.strictEqual(r.success, false, "过期扫描必须拒绝");
    assert.match(r.message, /过期/);
    assert.strictEqual(env.client.calls.deletes.length, 0);
  } finally {
    cleanup(env);
  }
});
