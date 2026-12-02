"use strict";

/**
 * 状态迁移表骨架测试（P0 落地，P1 起直接复用）。
 *
 * P0 阶段还没有真正的状态机执行器，但迁移表已经是全系统的「唯一契约」：
 * 它必须自身完整、无歧义，并且 P0 的只读分类器**只允许**产出观测态。
 *
 * 这一层拦住的是「状态遗漏 / 迁移方向写反 / 非法迁移没定义」——
 * 这类错误不会在集成测试里暴露，只会在 P1 改行为后变成线上事故。
 */

const test = require("node:test");
const assert = require("node:assert/strict");

const { STATES, EVENTS, TRANSITIONS, ILLEGAL, lookup, isKnownState, isKnownEvent } = require("./lib/transitions");
const { classifyProjection, classifyUploadRecord, deriveItemId, STATES: SHADOW_STATES } = require("../fnos/app/server/shadow");

const STATE_NAMES = Object.keys(STATES);
const EVENT_NAMES = Object.keys(EVENTS);

test("状态集合：11 个状态，名称与 P0 影子账本一致", () => {
  assert.equal(STATE_NAMES.length, 11);
  for (const name of STATE_NAMES) {
    assert.equal(typeof STATES[name], "string");
    assert.equal(SHADOW_STATES[name], name, `影子账本缺少状态 ${name}`);
  }
});

test("迁移表：from/to 必须是已知状态，event 必须是已知事件", () => {
  for (const row of TRANSITIONS) {
    assert.ok(isKnownState(row.from), `未知 from: ${row.from}`);
    assert.ok(isKnownState(row.to), `未知 to: ${row.to}`);
    assert.ok(isKnownEvent(row.event), `未知 event: ${row.event}`);
    assert.equal(typeof row.guard, "string");
    assert.ok(row.guard.length > 0, `${row.from}+${row.event} 缺少 guard 说明`);
  }
});

test("迁移表：(from,event,to,guard) 无重复行", () => {
  const seen = new Set();
  for (const row of TRANSITIONS) {
    const key = `${row.from}|${row.event}|${row.to}|${row.guard}`;
    assert.ok(!seen.has(key), `重复迁移: ${key}`);
    seen.add(key);
  }
});

test("迁移表：每个状态都有出边（不存在无法离开的僵死状态）", () => {
  for (const state of STATE_NAMES) {
    const out = TRANSITIONS.filter((row) => row.from === state);
    assert.ok(out.length > 0, `状态 ${state} 没有任何出边`);
  }
});

test("迁移表：关键安全迁移必须存在且方向正确", () => {
  const must = [
    ["SYNCED", "EV_WATCH_UNLINK", "DELETE_INTENT"],      // 删除意图无条件记录
    ["SYNCED", "EV_SELF_UNLINK", "CLOUD_ONLY"],          // 自己删的不算用户意图
    ["DELETE_INTENT", "EV_CLOUD_SCAN", "SYNCED"],        // 用户恢复 → 撤销意图
    ["DELETED", "EV_CLOUD_REAPPEAR", "RESTORED"],        // 人工还原可被发现
    ["RESTORED", "EV_LOCAL_SCAN", "CLOUD_ONLY"],         // 还原后允许补建
    ["DELETING", "EV_DELETE_FAIL", "DELETE_FAILED"],     // 失败不静默
  ];
  for (const [from, event, to] of must) {
    const rows = lookup(from, event) || [];
    assert.ok(
      rows.some((row) => row.to === to),
      `缺少关键迁移 ${from} + ${event} → ${to}`
    );
  }
});

test("非法迁移：显式声明且不与合法迁移冲突", () => {
  assert.ok(ILLEGAL.length >= 5);
  for (const row of ILLEGAL) {
    assert.ok(isKnownState(row.from), `非法表含未知状态 ${row.from}`);
    assert.ok(isKnownEvent(row.event), `非法表含未知事件 ${row.event}`);
    const legal = lookup(row.from, row.event) || [];
    assert.equal(
      legal.filter((r) => r.to !== row.from).length,
      0,
      `${row.from}+${row.event} 同时出现在合法与非法表中`
    );
  }
});

test("P0 只读分类器只产出观测态，绝不产出执行态", () => {
  const forbidden = new Set(["DELETING", "DELETED", "RESTORED", "SHARED", "NEW", "LOCAL_ONLY"]);
  const cases = [
    { pickcode: "pc1", cloud_path: "/a.mkv", local_present: true },
    { pickcode: "pc1", cloud_path: "", local_present: false },
    { pickcode: "", cloud_path: "/a.mkv", local_present: true },
    { pickcode: "", cloud_path: "", local_present: true },
    { pickcode: "", cloud_path: "", local_present: false },
  ];
  for (const input of cases) {
    const verdict = classifyProjection(input);
    assert.ok(isKnownState(verdict.state), `非法状态 ${verdict.state}`);
    assert.ok(!forbidden.has(verdict.state), `P0 不得产出执行态 ${verdict.state}`);
  }

  const uploadVerdict = classifyUploadRecord({ pickcode: "pc1", local_present: true });
  assert.ok(!forbidden.has(uploadVerdict.state));
});

test("P0 只读分类器：弱锚/缺坐标一律 UNRESOLVED 或降级标记，不进删除链路", () => {
  const noCoords = classifyProjection({ pickcode: "", cloud_path: "", local_present: true });
  assert.equal(noCoords.state, STATES.UNRESOLVED);

  const weakButResolvable = classifyProjection({ pickcode: "", cloud_path: "/Movies/a.mkv", local_present: true });
  assert.equal(weakButResolvable.state, STATES.SYNCED);
  assert.equal(weakButResolvable.degraded, true, "无 pickcode 必须标记 degraded（P1 的删除禁区）");
});

test("itemId：三级锚排序 pickcode → source → local_rel，且带 mapping 命名空间", () => {
  assert.deepEqual(deriveItemId({ mapping_id: "m1", pickcode: "pc1", cloud_path: "/a.mkv", rel: "a.strm" }), {
    item_id: "m1:pickcode:pc1",
    anchor_kind: "pickcode",
    anchor_value: "pc1",
  });
  assert.equal(
    deriveItemId({ mapping_id: "m1", cloud_path: "\\Movies\\\\a.mkv", rel: "a.strm" }).item_id,
    "m1:source:/Movies/a.mkv"
  );
  assert.equal(deriveItemId({ mapping_id: "m1", rel: "sub\\a.strm" }).item_id, "m1:local_rel:sub/a.strm");
  assert.equal(deriveItemId({ mapping_id: "", rel: "a.strm" }).item_id, "-:local_rel:a.strm");
});
