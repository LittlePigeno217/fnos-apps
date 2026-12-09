"use strict";

/**
 * B0 护栏基线
 *   B1 新建第二个同目录配对 → 拒绝
 *   B2 嵌套目录 → 拒绝
 *   B3 存量同目录配对（用户现有用法）编辑 → 仍可保存
 *   B4 启动告警：存量冲突只 WARN，不改配置
 *   B5 上传后写台账 size 用真实值（fileItem 没有 size 时取本地 stat）
 *
 * 运行：node --test tests/b0-guards.test.js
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
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b0-" + tag + "-"));
  DIRS.push(dir);
  return dir;
}

function build() {
  const root = tempDir("s");
  const store = new Store(root);
  const server = new Server(store);
  server.recordLog = () => {};
  const outA = path.join(root, "lib");
  const outB = path.join(root, "lib2");
  fs.mkdirSync(outA, { recursive: true });
  fs.mkdirSync(outB, { recursive: true });
  return{  server, store, root, outA, outB };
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

function save(server, payload) {
  const res = server.saveStrmMapping(payload);
  return res;
}

test("B1 两个配对准同一输出目录：第二次拒绝", () => {
  const t = build();
  assert.equal(t.server.saveStrmMapping({source_name: "/媒体库/t", name: "A", source_cid: "1", target_dir: t.outA}).success, true);
  const second = t.server.saveStrmMapping({source_name: "/媒体库/t", name: "B", source_cid: "2", target_dir: t.outA});
  assert.equal(second.success, false, "同目录必须拒绝");
  assert.match(String(second.message), /同一个目录|同一目录/);
  const cfg = t.store.getConfig();
  assert.equal(cfg.strm_mappings.length, 1, "配置不能被写进去");
});

test("B2 嵌套目录：拒绝", () => {
  const t = build();
  t.server.saveStrmMapping({source_name: "/媒体库/t", name: "A", source_cid: "1", target_dir: t.outA});
  const sub = path.join(t.outA, "sub");
  fs.mkdirSync(sub, { recursive: true });
  const second = t.server.saveStrmMapping({source_name: "/媒体库/t", name: "B", source_cid: "2", target_dir: sub});
  assert.equal(second.success, false, "嵌套也必须拒绝");
  assert.equal(t.store.getConfig().strm_mappings.length, 1);
});

test("B3 存量同目录：编辑已有配对不失效", () => {
  const t = build();
  const a = t.server.saveStrmMapping({source_name: "/媒体库/t", name: "A", source_cid: "1", target_dir: t.outA});
  // 模拟存量：直接写进配置两条同目录（老版本保存下来的）
  const cfg = t.store.getConfig();
  cfg.strm_mappings = [
    { id: a.data.id, name: "A", source_cid: "1", target_dir: t.outA, enabled: true },
    { id: "old-b", name: "B", source_cid: "2", target_dir: t.outA, enabled: true },
  ];
  t.store.updateConfig(cfg);

  const edited = t.server.saveStrmMapping({source_name: "/媒体库/t",  id: a.data.id, name: "A2", source_cid: "9", target_dir: t.outA });
  assert.equal(edited.success, true, "存量冲突编辑必须放行");
  const after = t.store.getConfig().strm_mappings;
  assert.equal(after.length, 2);
  assert.equal(after.find((m) => m.id === a.data.id).name, "A2");
});

test("B4 启动告警只记 WARN，不改配置", () => {
  const t = build();
  const cfg = t.store.getConfig();
  cfg.strm_mappings = [
    { id: "x", name: "X", source_cid: "1", target_dir: t.outA, enabled: true },
    { id: "y", name: "Y", source_cid: "2", target_dir: t.outA, enabled: true },
  ];
  t.store.updateConfig(cfg);
  const logs = [];
  t.server.recordLog = (msg, level) => logs.push([level, msg]);

  const n = t.server._warnMappingTargetOverlaps();
  assert.equal(n, 1);
  assert.equal(logs.length, 1);
  assert.equal(logs[0][0], "WARN");
  assert.match(logs[0][1], /指向同一输出目录/);
  assert.equal(t.store.getConfig().strm_mappings.length, 2, "配置原样保留");
});

test("B5 台账 size 写真实值（fileItem 没 size 时取本地 stat）", () => {
  const t = build();
  const src = path.join(t.root, "上传源.mkv");
  const body = Buffer.alloc(4096, 7);
  fs.writeFileSync(src, body);

  const facts = t.server._uploadedFileFacts(src, {
    fileItem: { fileid: "9001", pickcode: "PC-1", name: "上传源.mkv" },
  });
  assert.equal(facts.size, 4096, "size 应取本地文件真值");
  assert.ok(facts.mtime > 0, "mtime 也应带上");
  assert.equal(facts.pickcode, "PC-1");

  // 真正落到台账：跑一次上传后生成 STRM
  const media = path.join(t.root, "media-out");
  fs.mkdirSync(media, { recursive: true });
  const cfg = t.store.getConfig();
  cfg.upload_generate_strm = true;
  cfg.strm_mappings = [
    { id: "m1", name: "M1", source_cid: "77", target_dir: media, enabled: true, source_path: "/媒体库" },
  ];
  t.store.updateConfig(cfg);
  t.server._resolveStrmBaseUrl = () => "http://10.0.0.1:3667";
  const recorded = t.server._maybeAutoStrmForFile(
    { target_cid: "77", id: "up1" },
    "电影/片子.mkv",
    { name: "上传源.mkv", pickcode: "PC-1", size: facts.size, mtime: facts.mtime }
  );
  void recorded;
  const records = t.store.getStrmRecords();
  const keys = Object.keys(records);
  assert.ok(keys.length >= 1, "应有一条台账记录");
  const rec = records[keys[0]];
  assert.equal(rec.size, 4096, "台账 size 不能是 0");
  assert.equal(rec.pickcode, "PC-1");
});
