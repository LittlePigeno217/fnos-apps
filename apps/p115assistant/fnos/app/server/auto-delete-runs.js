"use strict";

/**
 * 自动删除轮次台账（v1.8.8）
 *
 * 目的：把"这一轮自动删了几条、几条因为什么进了等你决定"从日志里捞出来，变成可查记录——
 * 状态接口直接读，设置页直接显示，不用翻 run-log。
 *
 * 落盘：<data>/auto_delete_runs.ndjson，追加式 NDJSON，每轮一条（只在有动作时写）。
 * 保留：环形保留最近 500 轮（万元级/年都足够），与 records.ndjson（2000 条高频记录）互不影响。
 *
 * 一条轮次记录：
 *   { ver, ts, tsMs, tz, trigger: "tick"|"manual",
 *     deleted, pending, absent, unresolved, failed,     // 本轮计数
 *     reasons: { "evidence:大小不一致": 2, "guard:deferred": 1 },  // 待确认原因归类
 *     auto_delete: true|false,                          // 本轮自动删除是否处于生效态
 *     items: [ { path, kind, reason } ] }               // 明细，最多 10 条，防止文件膨胀
 *
 * 设计约束：写盘失败绝不影响删除主流程（台账是旁路）；坏行跳过，不会让整本账读不出来。
 */
const fs = require("node:fs");
const path = require("node:path");

const SCHEMA_VERSION = 1;
const FILE_NAME = "auto_delete_runs.ndjson";
/** 保留轮数上限。 */
const MAX_RUNS = 500;
/** 单轮明细上限（只存代表条目，计数仍然准确）。 */
const MAX_ITEMS = 10;

function runsPath(dir) {
  return path.join(String(dir || ""), FILE_NAME);
}

function readAll(dir) {
  let raw = "";
  try {
    raw = fs.readFileSync(runsPath(dir), "utf8");
  } catch {
    return [];
  }
  const out = [];
  for (const line of raw.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    try {
      const obj = JSON.parse(t);
      if (obj && typeof obj === "object" && !Array.isArray(obj)) out.push(obj);
    } catch {
      /* 坏行跳过 */
    }
  }
  return out;
}

/** 环形保留：只留最近 keep 轮。返回 {before,after,dropped}。 */
function compact(dir, keep) {
  const n = Number(keep) > 0 ? Number(keep) : MAX_RUNS;
  const all = readAll(dir);
  if (all.length <= n) return { before: all.length, after: all.length, dropped: 0 };
  const kept = all.slice(all.length - n);
  try {
    const file = runsPath(dir);
    const tmp = file + ".tmp";
    fs.writeFileSync(tmp, kept.map((e) => JSON.stringify(e)).join("\n") + "\n");
    fs.renameSync(tmp, file);
  } catch (err) {
    return { before: all.length, after: all.length, dropped: 0, error: err && err.message };
  }
  return { before: all.length, after: kept.length, dropped: all.length - kept.length };
}

/** 追加一轮。失败只回 {written:false}，绝不抛错。 */
function append(dir, run) {
  try {
    fs.appendFileSync(runsPath(dir), JSON.stringify(run) + "\n");
  } catch (err) {
    return { written: false, reason: err && err.message ? err.message : "io_error" };
  }
  // 每写一轮最多 stat 一次：超过上限 1.2 倍才压实
  try {
    const lines = readAll(dir).length;
    if (lines > MAX_RUNS * 1.2) compact(dir, MAX_RUNS);
  } catch {
    /* 压实失败不影响本轮已写入的记录 */
  }
  return { written: true };
}

/** 最近轮次（最新在前）。 */
function list(dir, limit) {
  let n = parseInt(limit, 10);
  if (!Number.isFinite(n) || n <= 0) n = 20;
  const all = readAll(dir).reverse();
  return all.slice(0, n);
}

/** 汇总（默认统计最近 100 轮）：总删除 / 总待确认 / 原因分布。 */
function summary(dir, limit) {
  let n = parseInt(limit, 10);
  if (!Number.isFinite(n) || n <= 0) n = 100;
  const runs = readAll(dir).slice(-n);
  const acc = { runs: runs.length, deleted: 0, pending: 0, absent: 0, unresolved: 0, failed: 0, reasons: {} };
  for (const r of runs) {
    for (const key of ["deleted", "pending", "absent", "unresolved", "failed"]) {
      acc[key] += Number(r[key]) || 0;
    }
    const reasons = r.reasons && typeof r.reasons === "object" ? r.reasons : {};
    for (const [k, v] of Object.entries(reasons)) acc.reasons[k] = (acc.reasons[k] || 0) + (Number(v) || 0);
  }
  return acc;
}

/** 状态接口用的报告：{file, total, summary, runs}。 */
function report(dir, options) {
  const o = options || {};
  const total = readAll(dir).length;
  return {
    file: FILE_NAME,
    total,
    max_runs: MAX_RUNS,
    summary: summary(dir, o.summaryRuns),
    runs: list(dir, o.limit),
  };
}

/** 构造一条轮次记录（写入前统一格式化）。 */
function makeRun(input) {
  const it = input || {};
  const tsMs = Number(it.tsMs) || Date.now();
  const date = new Date(tsMs);
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const abs = Math.abs(offset);
  const pad = (v) => String(v).padStart(2, "0");
  const items = Array.isArray(it.items) ? it.items.slice(0, MAX_ITEMS) : [];
  return {
    ver: SCHEMA_VERSION,
    ts: date.toISOString(),
    tsMs,
    tz: `${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`,
    trigger: it.trigger === "manual" ? "manual" : "tick",
    deleted: Number(it.deleted) || 0,
    pending: Number(it.pending) || 0,
    absent: Number(it.absent) || 0,
    unresolved: Number(it.unresolved) || 0,
    failed: Number(it.failed) || 0,
    auto_delete: it.auto_delete === true,
    reasons: it.reasons && typeof it.reasons === "object" ? it.reasons : {},
    items,
  };
}

module.exports = {
  SCHEMA_VERSION,
  FILE_NAME,
  MAX_RUNS,
  MAX_ITEMS,
  runsPath,
  readAll,
  append,
  compact,
  list,
  summary,
  report,
  makeRun,
};
