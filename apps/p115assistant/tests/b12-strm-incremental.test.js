"use strict";

/**
 * P2 STRM 云端增量：uet 收敛 + 指纹交叉校验；全量只能手动触发；
 * 硬验收：同一起点分别跑增量与全量，生成的 .strm 集合必须完全相同。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;
const { StrmDirState, fingerprintOf } = require("../fnos/app/server/strm-dir-state");

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-p2-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

// 假云端：tree = { cid: [items] }，item 用 115 字段名（n/fid/pc/s/uet + is_dir 标记）
function makeClient(tree) {
  return {
    async getDirList(cid) { return JSON.parse(JSON.stringify(tree[cid] || [])); },
    async downloadFile() {},
  };
}

function dir(cid, name, uet) {
  return { fid: cid, fc: "0", fn: name, uet };
}
function file(cid, name, size, uet) {
  return { fid: cid, fc: "1", fn: name, pc: "pc-" + cid, size, uet };
}

function crumbCfg() {
  return { upload_media_extensions: ".mkv", strm_copy_sidecar: false, strm_add_subtitles: false };
}

test("指纹能抓改名：名字变了指纹就变，uet 不变", () => {
  const name = (it) => it.fn;
  const size = (it) => it.size || 0;
  const uet = (it) => it.uet || 0;
  const a1 = [file("1", "a.mkv", 10, 100), file("2", "b.mkv", 20, 100)];
  const a2 = [file("1", "a-renamed.mkv", 10, 100), file("2", "b.mkv", 20, 100)];
  assert.notEqual(fingerprintOf(a1, name, size, uet), fingerprintOf(a2, name, size, uet), "改名必须改变指纹");
  assert.equal(fingerprintOf(a1, name, size, uet), fingerprintOf(a1, name, size, uet), "同内容指纹稳定");
});

test("目录状态：uet 相同且未到深扫 → 不下钻；uet 变/强制全量 → 下钻", () => {
  const dirRoot = tmp();
  let clock = 1000;
  const st = new StrmDirState({ dataDir: dirRoot, now: () => clock, wheelMs: 3600000 });
  st.remember("m1", "cid-2", { uet: 100, childCount: 2, fingerprint: "sha1:x" });
  assert.equal(st.shouldEnter("m1", "cid-2", 100, null, false), false, "未变不下钻");
  assert.equal(st.shouldEnter("m1", "cid-2", 101, null, false), true, "uet 变了要下钻");
  assert.equal(st.shouldEnter("m1", "cid-2", 100, null, true), true, "全量强制下钻");
  clock += 3600001;
  assert.equal(st.shouldEnter("m1", "cid-2", 100, null, false), true, "到深扫周期必须下钻");
});

test("自动路径传 full 会被降级为 incremental 并告警", () => {
  const root = tmp();
  const store = new Store(root);
  const server = new Server(store);
  const logs = [];
  server.recordLog = (m, l) => logs.push((l || "") + " " + m);
  server.store.updateConfig({ strm_mappings: [{ id: "m1", name: "t", source_cid: "111", source_path: "/m", target_dir: root, enabled: true }] });
  // 不跑队列，只检查入队上下文
  server._strmQueue = [];
  server._strmWorkerActive = true;  // 阻止真正执行
  return server.strmSync({ mode: "full" }).then(() => {
    const ctx = Array.from(server._strmJobCtx.values()).pop();
    assert.equal(ctx.mode, "incremental", "自动路径必须降级");
    assert.ok(logs.some((l) => l.includes("降级")), "要留一条告警");
  });
});

test("硬验收：同一起点，增量与全量生成的文件集合完全相同", async () => {
  const tree = {
    "root": [dir("d1", "电视剧", 100), dir("d2", "电影", 200)],
    "d1": [dir("d11", "某剧", 100), file("f1", "某剧 - S01E01.mkv", 100, 110)],
    "d11": [file("f2", "某剧 - S01E02.mkv", 200, 120)],
    "d2": [file("f3", "电影A.mkv", 300, 210)],
  };

  async function run(mode) {
    const root = tmp();
    const out = path.join(root, "out");
    fs.mkdirSync(out, { recursive: true });
    const store = new Store(root);
    store.updateConfig(crumbCfg());
    const server = new Server(store);
    server.recordLog = () => {};
    const mapping = { id: "m1", name: "t", source_cid: "root", source_path: "/媒体库", target_dir: out };
    const client = makeClient(tree);
    await server._runStrmMapping(client, mapping, "root", out, "http://127.0.0.1:3667", false, new Set([".mkv"]), null, { mode });
    const files = [];
    const walk = (d, base) => {
      for (const e of fs.readdirSync(d, { withFileTypes: true })) {
        const full = path.join(d, e.name);
        if (e.isDirectory()) walk(full, path.join(base, e.name));
        else if (e.name.endsWith(".strm")) files.push(path.join(base, e.name));
      }
    };
    walk(out, "");
    return files.sort();
  };

  const fullSet = await run("full");
  const incSet = await run("incremental");
  assert.deepEqual(incSet, fullSet, "增量与全量生成的 .strm 集合必须一致");
  assert.equal(fullSet.length, 3, "三集/部都应该生成");
});

test("深扫周期可配：改配置立即生效，不用重建实例", () => {
  const dirRoot = tmp();
  let clock = 1000000;
  let wheelMinutes = 1440;
  const st = new StrmDirState({
    dataDir: dirRoot,
    now: () => clock,
    wheelMs: () => wheelMinutes * 60 * 1000,
  });
  st.remember("m1", "cid-9", { uet: 5, childCount: 1, fingerprint: "sha1:y" });
  assert.equal(st.shouldEnter("m1", "cid-9", 5, null, false), false, "刚扫过，未到周期");
  wheelMinutes = 2;
  clock += 3 * 60 * 1000; // 过了 3 分钟
  assert.equal(st.shouldEnter("m1", "cid-9", 5, null, false), true, "周期改成 2 分钟后，3 分钟就应下钻");
  wheelMinutes = 1440;
  assert.equal(st.shouldEnter("m1", "cid-9", 5, null, false), false, "调回 24 小时后又不该下钻");
});
