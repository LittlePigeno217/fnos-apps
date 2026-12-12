"use strict";

/**
 * Pairwise 11 组兼容性冒烟测试（数据驱动）。
 * 组合表见 generated/compat-pairwise-plan.md §2；冒烟断言链见 §3。
 *
 * 每组的断言链：
 *  A 配置回读一致（开关"设了要生效"）
 *  B 关键状态文件结构合法、无 tmp 残留
 *  C 无意外网盘删除（fake client 计数必须为 0）
 *  D 核心操作不抛未捕获异常、返回结构合法
 *  E 分组特性断言（dup 开关、同步模式、影子账本、分段计时、抑制清单）
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const{  Store } = require("../fnos/app/server/store");
const{  Server } = require("../fnos/app/server/server");

const LIVE = [];
const DIRS = [];
const ENV_PREV = process.env.TRIM_DATA_ACCESSIBLE_PATHS;

test.after(() => {
  for (const s of LIVE) {
    try{  s._strmDeleteWatcher.stop(); } catch{  /* 忽略 */ }
    try{  if (s._intentSweepTimer) clearTimeout(s._intentSweepTimer); } catch{  /* 忽略 */ }
    try{  s._fileWatcher.stop(); } catch{  /* 忽略 */ }
  }
  for (const dir of DIRS) {
    try{  fs.rmSync(dir,{  recursive: true, force: true }); } catch{  /* 忽略 */ }
  }
  if (ENV_PREV === undefined) delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  else process.env.TRIM_DATA_ACCESSIBLE_PATHS = ENV_PREV;
});

function allowDir(dir) {
  const prev = process.env.TRIM_DATA_ACCESSIBLE_PATHS;
  process.env.TRIM_DATA_ACCESSIBLE_PATHS = prev ? prev + ":" + dir : dir;
}

// 组合表（与方案 §2 一致）：F1,F2,F3,F4,F5,F6,F7,F8,F9,F10,F11,F12,F13,F14,F15
const GROUPS = [
 {  id: "P01", v: [0, 0, 0, 0, 2, 1, 1, 1, 0, 0, 0, 1, 0, 0, 0] },
 {  id: "P02", v: [1, 1, 1, 1, 1, 0, 0, 0, 1, 1, 1, 0, 1, 0, 1] },
 {  id: "P03", v: [1, 0, 0, 0, 0, 1, 0, 0, 1, 0, 1, 1, 0, 1, 1] },
 {  id: "P04", v: [1, 0, 1, 1, 0, 0, 1, 1, 0, 1, 0, 0, 0, 1, 0] },
 {  id: "P05", v: [0, 1, 0, 1, 1, 1, 1, 1, 1, 0, 0, 0, 1, 1, 1] },
 {  id: "P06", v: [0, 1, 1, 1, 2, 1, 0, 0, 0, 1, 1, 1, 1, 1, 0] },
 {  id: "P07", v: [0, 0, 1, 0, 1, 0, 1, 1, 1, 0, 1, 1, 1, 1, 0] },
 {  id: "P08", v: [1, 1, 0, 0, 2, 0, 1, 0, 1, 1, 0, 0, 0, 0, 0] },
 {  id: "P09", v: [0, 1, 1, 1, 0, 1, 0, 1, 0, 0, 1, 1, 1, 0, 1] },
 {  id: "P10", v: [1, 1, 1, 0, 1, 0, 0, 1, 0, 1, 0, 0, 0, 1, 1] },
 {  id: "P11", v: [1, 0, 0, 1, 2, 1, 1, 0, 1, 0, 1, 1, 0, 0, 1] },
];

function tmpRoot(id) {
  const dir = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "p115-pairwise-" + id + "-")));
  DIRS.push(dir);
  return dir;
}

function buildConfig(v, dirs) {
  const strmMapping ={  id: "m1", name: "m1", enabled: true, source_cid: "42", source_path: "/cloud", target_dir: dirs.outDir };
  const uploadMapping ={  id: "u1", name: "u1", enabled: true, source: dirs.upDir, target_cid: "42" };
  const config = {
    enabled: v[0] === 1,
    watch_enabled: v[1] === 1,
    upload_mappings: v[1] === 1 ? [uploadMapping] : [],
    upload_generate_strm: v[2] === 1,
    upload_delete_source: v[3] === 1,
    strm_mappings: v[4] === 0 ? [] : [strmMapping],
    strm_incremental: v[4] === 2,
    strm_reverse_delete: v[5] === 1,
    strm_delete_intent_record: v[6] === 1,
    dup_enabled: v[7] === 1,
    strm_shadow_ledger: v[9] === 1,
    strm_timing: v[10] === 1,
    strm_cleanup_sidecars: v[11] === 1,
    strm_play_mode: v[12] === 1 ? "stream" : "redirect",
    records_sink_enabled: v[13] === 1,
    feishu_enabled: v[14] === 1,
    strm_base_url: "http://127.0.0.1:3667",
    rate_limit_profile: "conservative",
    upload_risk_profile: "conservative",
  };
  return config;
}

function jsonFiles(dir) {
  try {
    return fs.readdirSync(dir).filter((n) => n.endsWith(".json") || n.endsWith(".ndjson"));
  } catch{  return []; }
}

function parseJsonFile(file) {
  const raw = fs.readFileSync(file, "utf8");
  return JSON.parse(raw);
}

for (const group of GROUPS) {
  test(group.id + " 组合冒烟：配置生效 + 状态文件合法 + 零意外网盘删除", async () => {
    const v = group.v;
    const dir = tmpRoot(group.id);
    const outDir = path.join(dir, "out");
    const upDir = path.join(dir, "incoming");
    fs.mkdirSync(outDir,{  recursive: true });
    fs.mkdirSync(upDir,{  recursive: true });
    allowDir(outDir);
    allowDir(upDir);

    const store = new Store(dir);
    store.updateConfig(buildConfig(v,{  outDir, upDir }));
    const server = new Server(store);
    LIVE.push(server);
    const calls ={  del: 0, ids: [] };
    server._getClient = () => ({
      async getDirList(cid) {
        if (String(cid) === "42") return [{ fid: "9", fn: "a.mkv", pc: "pc1", fc: "1", fs: 100 }];
        return [];
      },
      async deleteFile(ids){  calls.del += 1; calls.ids.push(ids); return true; },
      newAccessLimitState: () => ({}),
      runWithAccessLimitState: (_s, fn) => fn(),
    });

    // 控制台捕获（分段计时行只走 console.log + recordLog）
    const logs = [];
    const origLog = console.log;
    console.log = function (){  logs.push(Array.prototype.slice.call(arguments).join(" ")); };
    try {
      // ── A 配置回读与生效 ──
      const cfg = store.getConfig();
      assert.equal(cfg.enabled, v[0] === 1, "A: enabled 未生效");
      assert.equal(cfg.upload_generate_strm, v[2] === 1, "A: upload_generate_strm 未生效");
      assert.equal(cfg.upload_delete_source, v[3] === 1, "A: upload_delete_source 未生效");
      assert.equal(cfg.strm_reverse_delete, v[5] === 1, "A: strm_reverse_delete 未生效");
      // P1：记录开关已下线（恒开），这个维度改为校验「不再出现在配置里」
      assert.equal(cfg.strm_delete_intent_record, undefined, "A: 记录开关应已下线");
      assert.equal(cfg.dup_enabled, v[7] === 1, "A: dup_enabled 未生效");
      assert.equal(cfg.strm_shadow_ledger, v[9] === 1, "A: strm_shadow_ledger 未生效");
      assert.equal(cfg.strm_timing, v[10] === 1, "A: strm_timing 未生效");
      assert.equal(cfg.strm_cleanup_sidecars, v[11] === 1, "A: strm_cleanup_sidecars 未生效");
      assert.equal(cfg.records_sink_enabled, v[13] === 1, "A: records_sink_enabled 未生效");
      assert.equal(cfg.feishu_enabled, v[14] === 1, "A: feishu_enabled 未生效");
      assert.equal((cfg.strm_mappings || []).length, v[4] === 0 ? 0 : 1, "A: strm_mappings 未生效");
      if (v[4] !== 0) assert.equal(cfg.strm_incremental, v[4] === 2, "A: strm_incremental 未生效");

      // ── E-1 抑制清单预置（F9）──
      const suppressPath = path.join(dir, "strm_projection_suppress.json");
      const blockedTarget = path.join(outDir, "blocked.strm");
      if (v[8] === 1) {
        fs.writeFileSync(suppressPath, JSON.stringify({
          entries: [{ path: blockedTarget, reason: "dup_execute_trash", at: "2026-12-07T00:00:00.000Z", groupKey: "g1", cloudDelete: "skipped", coords: null }],
          updatedAt: "2026-12-07T00:00:00.000Z",
        }, null, 2) + "\n");
      }
      assert.equal(server._projectionBlocked(blockedTarget), v[8] === 1, "E: 抑制清单未按预期影响重建闸门");

      // ── D 核心操作：查重扫描 ──
      const scan = await server.dupScan();
      assert.equal(typeof scan.success, "boolean", "D: dupScan 返回结构非法");
      if (v[0] !== 1) {
        // A2：总开关关闭时手动入口一律拦下（优先于查重开关）
        assert.equal(scan.success, false, "D: 总开关关闭时扫描必须被拒");
        assert.match(scan.message, /应用未启用/, "D: 总开关关闭时要说清原因");
      } else if (v[7] === 1) {
        assert.equal(scan.success, true, "D: 开启查重时扫描应成功：" + scan.message);
      } else {
        assert.equal(scan.success, false, "D: 关闭查重时扫描必须被拒");
        assert.equal(scan.message, "查重功能未启用", "D: 关闭查重时文案应与既有接口一致");
      }

      // ── D 核心操作：同步（F5 ≠ 0 时）──
      if (v[4] !== 0) {
        const mapping = cfg.strm_mappings[0];
        const counts = await server._runStrmMapping(
          server._getClient(), mapping, "42", outDir, "http://127.0.0.1:3667", false, new Set([".mkv"]), null
        );
        assert.equal(typeof counts.added, "number", "D: 同步返回结构非法");
        if (v[0] === 1) {
          assert.ok(counts.added + counts.updated + counts.skipped >= 1, "D: 启用状态下同步应至少处理 1 项");
        }
      }

      // ── D 核心操作：总开关关闭时上传扫描必须被拒（F1=0）──
      if (v[0] === 0) {
        const sweep = await server.uploadSweep({});
        assert.equal(sweep.success, false, "D: 总开关关闭时上传扫描必须被拒");
        assert.match(sweep.message, /应用未启用/, "D: 拒绝文案应说明总开关");
      }

      // ── E-2 影子账本（F10）──
      const shadow = await server.shadowRebuild();
      if (v[9] === 1) {
        assert.equal(shadow.success, true, "E: 开启影子账本时手动刷新应成功：" + shadow.message);
      } else {
        assert.equal(shadow.success, false, "E: 关闭影子账本时刷新必须被拒");
      }

      // ── E-3 分段计时（F11）──
      const timingLines = logs.filter((l) => l.indexOf("[STRM][timing]") >= 0);
      if (v[10] === 1 && v[4] !== 0) {
        assert.ok(timingLines.length >= 1, "E: 开启计时且跑同步后应出现 [STRM][timing] 行");
      }
      if (v[10] === 0) {
        assert.equal(timingLines.length, 0, "E: 关闭计时后不得出现 [STRM][timing] 行");
      }
    } finally {
      console.log = origLog;
    }

    // ── B 状态文件结构合法、无 tmp 残留 ──
    const names = jsonFiles(dir);
    for (const name of names) {
      assert.equal(name.indexOf(".tmp-") >= 0, false, "B: 残留了临时文件 " + name);
      const full = path.join(dir, name);
      const text = fs.readFileSync(full, "utf8");
      if (name.endsWith(".ndjson")) {
        for (const line of text.split("\n")) {
          if (!line.trim()) continue;
          assert.doesNotThrow(() => JSON.parse(line), "B: " + name + " 行不是合法 JSON");
        }
      } else {
        const parsed = parseJsonFile(full);
        const strictNames = ["p115assistant_strm_records.json", "strm_delete_intents.json", "strm_projection_suppress.json"];
        if (strictNames.indexOf(name) >= 0) assert.equal(typeof parsed, "object", "B: " + name + " 顶层不是对象");
        if (name === "strm_projection_suppress.json") {
          assert.ok(Array.isArray(parsed.entries), "B: 抑制清单缺 entries 数组");
          for (const item of parsed.entries) {
            assert.equal(typeof item.path, "string", "B: 抑制条目缺 path");
            assert.ok(["pending", "staged", "skipped"].includes(String(item.cloudDelete)), "B: cloudDelete 取值非法");
          }
        }
        if (name === "strm_delete_tombstones.json") {
          assert.equal(typeof parsed, "object", "B: 墓碑结构非法");
        }
      }
    }
    assert.equal(names.some((n) => n.indexOf(".tmp-") >= 0), false, "B: 目录里存在 tmp 残留");

    // 墓碑不得在本组无删除场景下出现（F6=0 尤其）
    const tombstones = path.join(dir, "strm_delete_tombstones.json");
    if (v[5] === 0 && fs.existsSync(tombstones)) {
      const parsed = parseJsonFile(tombstones);
      assert.equal(Object.keys(parsed).length, 0, "B: 反向删除关闭时不得出现墓碑");
    }

    // ── C 零意外网盘删除（最高风险，每组必断言）──
    assert.equal(calls.del, 0, "C: 本组不该发生任何网盘删除调用，实际 " + calls.del + " 次");
  });
}
