"use strict";

/**
 * P0 影子账本 —— 纯函数单测（表驱动，无 I/O、无网络、无真实账号）。
 *
 * 运行：node --test tests/*.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const {
  STATES,
  REASONS,
  normalizeCloudPath,
  deriveItemId,
  classifyProjection,
  classifyUploadRecord,
  probeRecoverable,
  deriveShadowItems,
  aggregate,
  formatReportLine,
} = require("../fnos/app/server/shadow");

// ───────────────────────── itemId 三级锚（§1.2）─────────────────────────

test("itemId：pickcode 优先，跨 cloud_path/rel 变化不变", () => {
  const base = { mapping_id: "m1", pickcode: "pc001", cloud_path: "/ Movies/A.mkv", rel: "A.strm" };
  const a = deriveItemId(base);
  const b = deriveItemId({ ...base, cloud_path: "/Movies/Renamed/A.mkv", rel: "Renamed/A.strm" });
  assert.equal(a.item_id, "m1:pickcode:pc001");
  assert.equal(a.anchor_kind, "pickcode");
  assert.deepEqual(b, a, "有 pickcode 时路径变化不得改 itemId");
});

test("日志文案：中文大白话，不出现内部术语", () => {
  const text = formatReportLine({
    items_total: 10,
    by_state: { SYNCED: 6, CLOUD_ONLY: 3, DELETE_INTENT: 1, DELETE_FAILED: 0, UNRESOLVED: 0 },
    weak_anchor: { count: 2, ratio: 0.2 },
  });
  assert.match(text, /本地记录/);
  assert.doesNotMatch(text, /与网盘媒体数不是一回事/);
  assert.match(text, /共 10 个文件/);
  assert.match(text, /网盘和本地都有 6 个/);
  assert.match(text, /网盘有但本地缺 3 个/);
  assert.match(text, /其中 2 个文件没能准确对上/);
  assert.match(text, /删除待处理 1 个/);
  for (const word of ["SYNCED", "CLOUD_ONLY", "弱锚", "shadow", "pickcode", "anchor"]) {
    assert.equal(text.toLowerCase().includes(word.toLowerCase()), false, "不得出现 " + word);
  }

  const clean = formatReportLine({
    items_total: 4,
    by_state: { SYNCED: 4, CLOUD_ONLY: 0 },
    weak_anchor: { count: 0, ratio: 0 },
  });
  assert.equal(clean.includes("建议留意"), false);
  assert.equal(clean.includes("其中"), false);
});

test("日志文案：网盘清单核对中时标注数量仅供参考", () => {
  const pending = formatReportLine({
    items_total: 3049,
    by_state: { SYNCED: 3002, CLOUD_ONLY: 47 },
    weak_anchor: { count: 0, ratio: 0 },
    cloud_ready: false,
  });
  assert.match(pending, /网盘有但本地缺 47 个/);
  assert.match(pending, /网盘清单正在核对中/);
  assert.match(pending, /仅供参考/);
  assert.match(pending, /自动更正/);

  const ready = formatReportLine({
    items_total: 3001,
    by_state: { SYNCED: 3001, CLOUD_ONLY: 0 },
    weak_anchor: { count: 0, ratio: 0 },
    cloud_ready: true,
  });
  assert.doesNotMatch(ready, /核对中|仅供参考/);

  // 兼容旧调用方：未传该字段时不标注，保持原行为
  const legacy = formatReportLine({
    items_total: 4,
    by_state: { SYNCED: 4, CLOUD_ONLY: 0 },
  });
  assert.doesNotMatch(legacy, /核对中|仅供参考/);
});

test("itemId：无 pickcode 时退到 source（cloud_path 规范化）", () => {
  const got = deriveItemId({
    mapping_id: "m1",
    pickcode: "",
    cloud_path: "\\\\Movies//A//",
  });
  assert.equal(got.anchor_kind, "source");
  assert.equal(got.anchor_value, "/Movies/A");
  assert.equal(got.item_id, "m1:source:/Movies/A");
});

test("itemId：再退到 local_rel（相对路径），最后才是绝对路径", () => {
  const rel = deriveItemId({ mapping_id: "m1", rel: "/Sub/A.strm" });
  assert.equal(rel.anchor_kind, "local_rel");
  assert.equal(rel.item_id, "m1:local_rel:Sub/A.strm");

  const abs = deriveItemId({ mapping_id: "m1", rel: "", local_path: "/data/strm/A.strm" });
  assert.equal(abs.anchor_kind, "local_rel");
  assert.equal(abs.item_id, "m1:local_rel:/data/strm/A.strm");
});

test("itemId：完全无锚返回 null（调用方记 UNRESOLVED）", () => {
  assert.equal(deriveItemId({ mapping_id: "m1" }), null);
  assert.equal(deriveItemId(null), null);
});

test("normalizeCloudPath：反斜杠/重复斜杠/尾斜杠归一，根保持 /", () => {
  assert.equal(normalizeCloudPath("\\a\\b\\"), "/a/b");
  assert.equal(normalizeCloudPath("//a///b//"), "/a/b");
  assert.equal(normalizeCloudPath("/"), "/");
  assert.equal(normalizeCloudPath(""), "");
});

// ───────────────────────── 状态判定（§1.3 观测口径）─────────────────────────

test("classifyProjection：本地在 = SYNCED；本地不在无墓碑 = CLOUD_ONLY", () => {
  assert.equal(classifyProjection({ pickcode: "pc", local_present: true }).state, STATES.SYNCED);
  assert.equal(classifyProjection({ pickcode: "pc", local_present: false }).state, STATES.CLOUD_ONLY);
});

test("classifyProjection：墓碑 pending → DELETE_INTENT；failed → DELETE_FAILED", () => {
  assert.equal(
    classifyProjection({ pickcode: "pc", local_present: false, tombstone: { state: "pending" } }).state,
    STATES.DELETE_INTENT
  );
  assert.equal(
    classifyProjection({ pickcode: "pc", local_present: false, tombstone: { state: "failed" } }).state,
    STATES.DELETE_FAILED
  );
});

test("classifyProjection：完全无坐标 → UNRESOLVED{no_coords}", () => {
  const got = classifyProjection({ pickcode: "", cloud_path: "", local_present: true });
  assert.equal(got.state, STATES.UNRESOLVED);
  assert.equal(got.reason, REASONS.NO_COORDS);
});

test("classifyProjection：有 cloud_path 无 pickcode 可判定，但标 degraded（不能安全删）", () => {
  const got = classifyProjection({ pickcode: "", cloud_path: "/A/B.mkv", local_present: true });
  assert.equal(got.state, STATES.SYNCED);
  assert.equal(got.degraded, true);
});

test("classifyUploadRecord：有 pickcode = CLOUD_ONLY；无 pickcode = UNRESOLVED", () => {
  assert.equal(classifyUploadRecord({ pickcode: "pc" }).state, STATES.CLOUD_ONLY);
  assert.equal(classifyUploadRecord({ pickcode: "" }).reason, REASONS.UPLOAD_NO_PICKCODE);
});

// ───────────────────────── 四源合并 ─────────────────────────

const alwaysPresent = () => true;
const alwaysAbsent = () => false;

test("deriveShadowItems：strm 账本 + 本地存在性 → SYNCED / CLOUD_ONLY", () => {
  const got = deriveShadowItems({
    strmRecords: {
      "m1:A.strm": { mapping_id: "m1", rel: "A.strm", path: "/d/A.strm", pickcode: "pcA", name: "A.mkv" },
      "m1:B.strm": { mapping_id: "m1", rel: "B.strm", path: "/d/B.strm", pickcode: "pcB", name: "B.mkv" },
    },
    exists: (p) => p === "/d/A.strm",
  });
  const byId = Object.fromEntries(got.items.map((it) => [it.item_id, it]));
  assert.equal(byId["m1:pickcode:pcA"].state, STATES.SYNCED);
  assert.equal(byId["m1:pickcode:pcB"].state, STATES.CLOUD_ONLY);
  assert.equal(got.stats.strm_records, 2);
});

test("deriveShadowItems：同 pickcode 两条投影（不同映射）→ 标记 shared，不合并", () => {
  const got = deriveShadowItems({
    strmRecords: {
      "m1:A.strm": { mapping_id: "m1", rel: "A.strm", path: "/d1/A.strm", pickcode: "same" },
      "m2:A.strm": { mapping_id: "m2", rel: "A.strm", path: "/d2/A.strm", pickcode: "same" },
    },
    exists: alwaysPresent,
  });
  assert.equal(got.items.length, 2, "不同 mapping 必须是两个条目");
  assert.equal(got.stats.duplicate_pickcodes, 1);
  assert.ok(got.items.every((it) => it.shared_pickcode === true));
});

test("deriveShadowItems：上传账本无投影 → CLOUD_ONLY；缺 pickcode → UNRESOLVED", () => {
  const got = deriveShadowItems({
    uploadRecords: {
      "/src/A.mkv": { size: 1, target: "c1", pickcode: "pcA", name: "A.mkv", uploaded_at: "2026-01-01T00:00:00" },
      "/src/B.mkv": { size: 1, target: "c1", name: "B.mkv" },
    },
    exists: alwaysAbsent,
  });
  const states = got.items.map((it) => it.state).sort();
  assert.deepEqual(states, [STATES.CLOUD_ONLY, STATES.UNRESOLVED]);
  assert.equal(got.stats.upload_records, 2);
});

test("deriveShadowItems：墓碑有坐标但账本已清 → DELETE_INTENT（不丢意图）", () => {
  const got = deriveShadowItems({
    tombstones: {
      "/d/A.strm": { path: "/d/A.strm", mapping_id: "m1", pickcode: "pcA", cloud_path: "/A.mkv", state: "pending" },
    },
    exists: alwaysAbsent,
  });
  assert.equal(got.items.length, 1);
  assert.equal(got.items[0].state, STATES.DELETE_INTENT);
  assert.equal(got.items[0].source, undefined);
  assert.deepEqual(got.items[0].sources, ["tombstones"]);
});

test("deriveShadowItems：墓碑无任何坐标 → UNRESOLVED{tombstone_no_coords}", () => {
  const got = deriveShadowItems({
    tombstones: { "/d/X.strm": { path: "/d/X.strm", mapping_id: "m1" } },
    exists: alwaysAbsent,
  });
  // 有 path 兜底锚，但无 pickcode / cloud_path
  assert.equal(got.items.length, 1);
  assert.equal(got.items[0].state, STATES.UNRESOLVED);
  assert.equal(got.items[0].reason, REASONS.TOMBSTONE_NO_COORDS);
});

test("deriveShadowItems：快照 unresolved → UNRESOLVED{snapshot_unresolved}", () => {
  const got = deriveShadowItems({
    snapshot: { "/d/U.strm": { path: "/d/U.strm", mapping_id: "m1", unresolved: true } },
    exists: alwaysAbsent,
  });
  assert.equal(got.items.length, 1);
  assert.equal(got.items[0].state, STATES.UNRESOLVED);
  assert.equal(got.items[0].reason, REASONS.SNAPSHOT_UNRESOLVED);
});

test("deriveShadowItems：maxItems 生效且被统计（不静默丢）", () => {
  const records = {};
  for (let i = 0; i < 10; i += 1) {
    records[`m1:F${i}.strm`] = { mapping_id: "m1", rel: `F${i}.strm`, path: `/d/F${i}.strm`, pickcode: `pc${i}` };
  }
  const got = deriveShadowItems({ strmRecords: records, exists: alwaysPresent, maxItems: 4 });
  assert.equal(got.items.length, 4);
  assert.ok(got.stats.skipped_by_limit > 0);
});

// ───────────────────────── 聚合口径 ─────────────────────────

test("aggregate：弱锚占比、UNRESOLVED 归因、状态计数", () => {
  const items = [
    { item_id: "m1:pickcode:a", anchor_kind: "pickcode", state: STATES.SYNCED, degraded: false, projections: 1 },
    { item_id: "m1:source:/A", anchor_kind: "source", state: STATES.CLOUD_ONLY, degraded: true, projections: 1 },
    { item_id: "m1:local_rel:B", anchor_kind: "local_rel", state: STATES.UNRESOLVED, reason: REASONS.NO_COORDS, degraded: true, projections: 0 },
  ];
  const report = aggregate(items, { strm_records: 2, upload_records: 0, tombstones: 0, snapshot_entries: 0, duplicate_pickcodes: 0, projection_without_upload: 0, tombstone_without_projection: 0 }, {});
  assert.equal(report.items_total, 3);
  assert.equal(report.by_state.SYNCED, 1);
  assert.equal(report.by_anchor.pickcode, 1);
  assert.equal(report.weak_anchor.count, 2);
  assert.equal(report.weak_anchor.ratio, 0.6667);
  assert.equal(report.unresolved.count, 1);
  assert.equal(report.unresolved.by_reason[REASONS.NO_COORDS], 1);
});

// ───────────────────────── 坐标救援探测（只读） ─────────────────────────

test("probeRecoverable：从 .strm 内容发现的坐标只进统计，不改锚/状态", () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "p0-probe-"));
  const good = path.join(tmp, "good.strm");
  const huge = path.join(tmp, "huge.strm");
  fs.writeFileSync(good, "http://x/redirect?pickcode=pc9&file_name=Nine.mkv");
  fs.writeFileSync(huge, "x".repeat(9000));
  const parse = (text) => {
    const m = String(text).match(/pickcode=([^&]+)/);
    return m ? { pickcode: m[1], name: "Nine.mkv" } : null;
  };

  assert.deepEqual(probeRecoverable(good, parse), { pickcode: "pc9", name: "Nine.mkv" });
  assert.equal(probeRecoverable(huge, parse), null, "超过 8KB 不读");
  assert.equal(probeRecoverable(good, null), null, "未注入解析器则不猜");
  assert.equal(probeRecoverable(path.join(tmp, "missing.strm"), parse), null);

  // 集成到 deriveShadowItems：no_coords + 本地在 → recoverable_from_content
  const got = deriveShadowItems({
    strmRecords: {
      "m1:A.strm": { mapping_id: "m1", rel: "A.strm", path: good, pickcode: "", cloud_path: "" },
    },
    parseCoords: parse,
    now: 1,
  });
  assert.equal(got.items[0].state, STATES.UNRESOLVED, "P0 不改状态");
  assert.equal(got.items[0].anchor_kind, "local_rel", "P0 不改锚");
  assert.equal(got.items[0].recoverable_from_content, true);
  assert.equal(got.stats.recoverable_from_content, 1);
});
