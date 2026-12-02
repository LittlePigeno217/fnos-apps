"use strict";

/**
 * 状态迁移表（设计文档 `generated/115pan-refactor-design.md` §1.4 的可执行副本）。
 *
 * P0 阶段只做「表本身的完整性校验」——因为 P0 不做任何迁移。
 * P1 引入 `ItemEngine` 后，同一份表将成为引擎的判定来源，
 * 表驱动测试则直接在此断言「合法迁移通过 / 非法迁移必须失败」。
 *
 * 约定：
 *   - `to === null` 表示「事件被识别但不改变状态」（例如上传失败留在原态）。
 *   - 任何 (from, event) 未列出的组合都视为非法，必须显式失败（不是静默保持）。
 */

const STATES = Object.freeze({
  NEW: "NEW",
  LOCAL_ONLY: "LOCAL_ONLY",
  CLOUD_ONLY: "CLOUD_ONLY",
  SYNCED: "SYNCED",
  DELETE_INTENT: "DELETE_INTENT",
  DELETING: "DELETING",
  DELETED: "DELETED",
  DELETE_FAILED: "DELETE_FAILED",
  UNRESOLVED: "UNRESOLVED",
  SHARED: "SHARED",
  RESTORED: "RESTORED",
});

const EVENTS = Object.freeze({
  EV_CLOUD_SCAN: "EV_CLOUD_SCAN",
  EV_LOCAL_SCAN: "EV_LOCAL_SCAN",
  EV_WATCH_UNLINK: "EV_WATCH_UNLINK",
  EV_SELF_UNLINK: "EV_SELF_UNLINK",
  EV_UPLOAD_OK: "EV_UPLOAD_OK",
  EV_UPLOAD_FAIL: "EV_UPLOAD_FAIL",
  EV_DELETE_OK: "EV_DELETE_OK",
  EV_DELETE_FAIL: "EV_DELETE_FAIL",
  EV_DELETE_INTENT: "EV_DELETE_INTENT",
  EV_CLOUD_REAPPEAR: "EV_CLOUD_REAPPEAR",
  EV_SWITCH: "EV_SWITCH",
  EV_MANUAL_RETRY: "EV_MANUAL_RETRY",
  EV_MANUAL_CONFIRM: "EV_MANUAL_CONFIRM",
});

/** 设计文档 §1.4 的迁移表。`guard` 是条件说明，P1 由代码实现，测试只校验结构。 */
const TRANSITIONS = Object.freeze([
  { from: "NEW", event: "EV_CLOUD_SCAN", to: "NEW", guard: "云端仍无" },
  { from: "NEW", event: "EV_UPLOAD_OK", to: "CLOUD_ONLY", guard: "上传/秒传成功；锚升级为 pickcode" },
  { from: "NEW", event: "EV_UPLOAD_FAIL", to: "NEW", guard: "写 last_error，不阻塞" },
  { from: "LOCAL_ONLY", event: "EV_UPLOAD_OK", to: "CLOUD_ONLY", guard: "同上" },
  { from: "LOCAL_ONLY", event: "EV_UPLOAD_FAIL", to: "LOCAL_ONLY", guard: "写 last_error" },
  { from: "CLOUD_ONLY", event: "EV_LOCAL_SCAN", to: "SYNCED", guard: "投影出现且内容匹配 pickcode" },
  { from: "CLOUD_ONLY", event: "EV_CLOUD_SCAN", to: "CLOUD_ONLY", guard: "云端仍在" },
  { from: "SYNCED", event: "EV_WATCH_UNLINK", to: "DELETE_INTENT", guard: "anchor_kind != weak；父目录扫描成功" },
  { from: "SYNCED", event: "EV_LOCAL_SCAN", to: "DELETE_INTENT", guard: "同上（轮询发现）" },
  { from: "SYNCED", event: "EV_LOCAL_SCAN", to: "UNRESOLVED", guard: "anchor_kind == weak 或扫描不完整" },
  { from: "SYNCED", event: "EV_SELF_UNLINK", to: "CLOUD_ONLY", guard: "自己删的（失效清理）；不写意图" },
  { from: "DELETE_INTENT", event: "EV_SWITCH", to: "DELETE_INTENT", guard: "只影响执行器，不改状态" },
  { from: "DELETE_INTENT", event: "EV_MANUAL_CONFIRM", to: "DELETING", guard: "armed=false 的存量意图需确认" },
  { from: "DELETE_INTENT", event: "EV_LOCAL_SCAN", to: "SYNCED", guard: "用户恢复投影 → 撤销意图" },
  { from: "DELETE_INTENT", event: "EV_CLOUD_SCAN", to: "SYNCED", guard: "用户恢复投影且云端仍在 → 撤销意图" },
  { from: "DELETE_INTENT", event: "EV_CLOUD_REAPPEAR", to: "CLOUD_ONLY", guard: "撤销意图" },
  { from: "DELETING", event: "EV_DELETE_OK", to: "DELETED", guard: "复核通过" },
  { from: "DELETING", event: "EV_DELETE_FAIL", to: "DELETE_FAILED", guard: "抛错或复核仍在" },
  { from: "DELETE_FAILED", event: "EV_MANUAL_RETRY", to: "DELETING", guard: "开关 on" },
  { from: "DELETE_FAILED", event: "EV_LOCAL_SCAN", to: "SYNCED", guard: "用户恢复投影" },
  { from: "DELETED", event: "EV_CLOUD_REAPPEAR", to: "RESTORED", guard: "云端出现同 pickcode" },
  { from: "RESTORED", event: "EV_LOCAL_SCAN", to: "CLOUD_ONLY", guard: "自动，允许补建" },
  { from: "UNRESOLVED", event: "EV_MANUAL_CONFIRM", to: "CLOUD_ONLY", guard: "人工补全坐标后升级锚" },
  { from: "UNRESOLVED", event: "EV_LOCAL_SCAN", to: "SYNCED", guard: "坐标补全且投影在" },
  { from: "SHARED", event: "EV_MANUAL_CONFIRM", to: "DELETING", guard: "同 pickcode 多投影，二次确认后强制删除" },
]);

/** 显式声明的非法迁移（用于测试「必须失败」的断言面）。 */
const ILLEGAL = Object.freeze([
  { from: "DELETED", event: "EV_WATCH_UNLINK", note: "已删除条目不应再收到投影删除事件" },
  { from: "DELETED", event: "EV_DELETE_OK", note: "重复执行删除" },
  { from: "NEW", event: "EV_DELETE_OK", note: "从未下发的删除不可能成功" },
  { from: "CLOUD_ONLY", event: "EV_WATCH_UNLINK", note: "没有投影可删；出现即说明投影记录错乱" },
  { from: "SYNCED", event: "EV_DELETE_OK", note: "未经 DELETE_INTENT/DELETING 直接成功" },
  { from: "UNRESOLVED", event: "EV_WATCH_UNLINK", note: "坐标不全时不得进入删除链路" },
]);

function lookup(from, event) {
  const rows = TRANSITIONS.filter((row) => row.from === from && row.event === event);
  if (!rows.length) return null;
  // 同一 (from,event) 允许按 guard 分流到不同目标；返回数组由调用方按顺序判定。
  return rows;
}

function isKnownState(state) {
  return Object.prototype.hasOwnProperty.call(STATES, String(state));
}

function isKnownEvent(event) {
  return Object.prototype.hasOwnProperty.call(EVENTS, String(event));
}

module.exports = {
  STATES,
  EVENTS,
  TRANSITIONS,
  ILLEGAL,
  lookup,
  isKnownState,
  isKnownEvent,
};
