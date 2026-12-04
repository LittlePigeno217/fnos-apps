"use strict";

/**
 * 统一记录模型 —— 批 1 基础设施（纯函数 + 并行 NDJSON sink）。
 *
 * 只提供：
 *   - schema 常量（18 字段 / 16 必填）与 validateRecord()
 *   - renderMessage()：8 条文案模板，数字/路径只来自字段
 *   - toLegacy()：新记录 → 旧字段（ok/detail/title/ts/type 与 t/l/y/x）
 *   - RecordsSink：$DATA/records.ndjson 追加式写入 + 环形压实（默认 2000）
 *
 * 开关：P115_RECORDS_SINK=1|true|on。默认关闭；关闭时 Server 不创建 sink、
 * 不触达文件系统。本模块不要求 server.js，避免循环依赖。
 */

const fs = require("node:fs");
const path = require("node:path");

const SCHEMA_VERSION = 1;
const DEFAULT_MAX_RECORDS = 2000;
// 批 3 迁移窗口（设计 §8）：旧 history 取最新 50 条，旧 run-log 取末尾 500 行。
const MIGRATE_HISTORY_LIMIT = 50;
const MIGRATE_LOG_LIMIT = 500;

// schema §1：18 字段（顺序即设计文档编号）。
const FIELDS = Object.freeze([
  "id", "seq", "ver", "ts", "tz", "level", "source", "event", "status",
  "taskId", "mappingId", "counts", "durationMs", "error", "paths", "message",
  "originId", "legacy",
]);
// seq / legacy 可省，其余 16 个必填。
const REQUIRED_FIELDS = Object.freeze(FIELDS.filter((f) => f !== "seq" && f !== "legacy"));

const LEVELS = Object.freeze(["DEBUG", "INFO", "WARN", "ERROR"]);
const SOURCES = Object.freeze(["UPLOAD", "SYNC", "WATCH", "RISK", "CHECKIN", "CONFIG", "LINK", "SYSTEM"]);
const STATUSES = Object.freeze(["ok", "failed", "aborted", "cancelled", "running", "unknown"]);

const COUNT_KEYS = Object.freeze([
  "added", "updated", "removed", "skipped", "errors",
  "subtitles", "subtitles_skipped", "subtitles_errors",
  "scrapes", "scrapes_skipped", "scrapes_errors",
]);

const EVENTS = Object.freeze([
  "UPLOAD_SCAN_STARTED", "UPLOAD_SCAN_DONE", "UPLOAD_SCAN_ABORTED", "UPLOAD_SCAN_CANCELLED",
  "UPLOAD_FILE_DONE", "UPLOAD_FILE_FAILED",
  "SYNC_STARTED", "SYNC_DONE", "SYNC_ABORTED", "SYNC_CANCELLED", "SYNC_STRM_WRITTEN",
  "SYNC_WRITE_FAILED", "SYNC_SIDECAR_FAILED", "SYNC_CLEANUP_TRIPPED", "SYNC_CLEANUP_DONE",
  "RISK_TRIGGERED", "RISK_COOLDOWN_ENDED", "RISK_RETRY_SCHEDULED", "RISK_RETRY_EXHAUSTED",
  "DELETE_INTENT_RECORDED", "DELETE_REVERSE_DONE",
  "WATCH_STARTED", "WATCH_STOPPED",
  "CONFIG_SAVED", "LINK_FETCH_FAILED", "CHECKIN_DONE",
  "SHADOW_REPORT", "SYSTEM_ERROR", "SYSTEM_CONSOLE",
]);

// §3.1：8 条定稿模板。模板内不得出现数字与路径；{mappingName} 由 paths[0] 填充。
const TEMPLATES = Object.freeze({
  UPLOAD_SCAN_STARTED: "开始上传扫描：{mappingName}",
  UPLOAD_SCAN_DONE: "上传扫描完成",
  UPLOAD_SCAN_ABORTED: "上传扫描中止（本轮未完成）",
  UPLOAD_SCAN_CANCELLED: "上传扫描已按请求停止",
  SYNC_DONE: "STRM 同步完成",
  SYNC_ABORTED: "STRM 同步中止（未完成）",
  SYNC_WRITE_FAILED: "写入失败",
  RISK_TRIGGERED: "上游限流，暂停后续任务",
});

// 旧 UI 标题（读时由 event 映射，不落盘）。
const EVENT_TITLES = Object.freeze({
  UPLOAD_SCAN_STARTED: "开始上传扫描",
  UPLOAD_SCAN_DONE: "上传扫描完成",
  UPLOAD_SCAN_ABORTED: "上传扫描中止",
  UPLOAD_SCAN_CANCELLED: "上传扫描已停止",
  UPLOAD_FILE_DONE: "文件上传完成",
  UPLOAD_FILE_FAILED: "文件上传失败",
  SYNC_STARTED: "同步开始",
  SYNC_DONE: "同步完成",
  SYNC_ABORTED: "同步中止",
  SYNC_CANCELLED: "同步已停止",
  SYNC_STRM_WRITTEN: "写出 STRM",
  SYNC_WRITE_FAILED: "写入失败",
  SYNC_SIDECAR_FAILED: "附件同步失败",
  SYNC_CLEANUP_TRIPPED: "清理被安全阀拦下",
  SYNC_CLEANUP_DONE: "清理完成",
  RISK_TRIGGERED: "上游限流",
  RISK_COOLDOWN_ENDED: "冷却结束",
  RISK_RETRY_SCHEDULED: "已安排延后补跑",
  RISK_RETRY_EXHAUSTED: "补跑额度用尽",
  DELETE_INTENT_RECORDED: "记录删除意图",
  DELETE_REVERSE_DONE: "云端反向删除完成",
  WATCH_STARTED: "文件监听启动",
  WATCH_STOPPED: "文件监听停止",
  CONFIG_SAVED: "配置已保存",
  LINK_FETCH_FAILED: "取链失败",
  CHECKIN_DONE: "签到完成",
  SHADOW_REPORT: "影子账本报告",
  SYSTEM_ERROR: "系统错误",
  SYSTEM_CONSOLE: "系统输出",
});

// 旧 recordLog 的 type → 新 source。SHADOW 等非法值返回 null（显式拒写，不猜）。
const LEGACY_TYPE_TO_SOURCE = Object.freeze({
  UPLOAD: "UPLOAD",
  STRM: "SYNC",
  WATCH: "WATCH",
  CHECKIN: "CHECKIN",
  RISK: "RISK",
  CONFIG: "CONFIG",
  LINK: "LINK",
  SYSTEM: "SYSTEM",
});
// 新 source → 旧 log 面板的 y（旧 UI 只认 STRM，不认 SYNC）。
const SOURCE_TO_LEGACY_TYPE = Object.freeze({
  UPLOAD: "UPLOAD",
  SYNC: "STRM",
  WATCH: "WATCH",
  CHECKIN: "CHECKIN",
  RISK: "RISK",
  CONFIG: "CONFIG",
  LINK: "LINK",
  SYSTEM: "SYSTEM",
});

const ISO_MS_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$/;
const TZ_RE = /^([+-])(\d{2}):(\d{2})$/;
const SUMMARY_KEYS = ["added", "updated", "removed", "skipped", "errors"];

function zeroCounts() {
  const out = {};
  for (const key of COUNT_KEYS) out[key] = 0;
  return out;
}

function legacySourceFromType(type) {
  // S1-③：旧 history 的 type 是小写（upload/strm/checkin/link），recordLog 的 type 是大写；
  // 统一按大写查表，否则迁移后 source 全落 SYSTEM → 签到保留语义失效（ClearHistory 会误删当日签到）。
  const key = String(type == null ? "" : type).trim().toUpperCase();
  return LEGACY_TYPE_TO_SOURCE[key] || null;
}

function legacyTypeForEvent(event) {
  const name = String(event || "");
  if (name.startsWith("UPLOAD_")) return "upload";
  if (name.startsWith("SYNC_")) return "strm";
  if (name === "CHECKIN_DONE") return "checkin";
  if (name === "LINK_FETCH_FAILED") return "link";
  return "other";
}

function localTzOffset(date) {
  const offset = -date.getTimezoneOffset();
  const sign = offset >= 0 ? "+" : "-";
  const abs = Math.abs(offset);
  const pad = (n) => String(n).padStart(2, "0");
  return sign + pad(Math.floor(abs / 60)) + ":" + pad(abs % 60);
}

function formatLocalHms(ts, tz) {
  const ms = Date.parse(ts);
  if (Number.isNaN(ms)) return "";
  const m = TZ_RE.exec(String(tz || "+00:00"));
  let offsetMinutes = 0;
  if (m) {
    const sign = m[1] === "-" ? -1 : 1;
    offsetMinutes = sign * (Number(m[2]) * 60 + Number(m[3]));
  }
  const d = new Date(ms + offsetMinutes * 60000);
  const pad = (n) => String(n).padStart(2, "0");
  return pad(d.getUTCHours()) + ":" + pad(d.getUTCMinutes()) + ":" + pad(d.getUTCSeconds());
}

/**
 * 校验一条统一记录。不修改入参；非法 level/source/event 只报错，绝不改写。
 * 返回 { valid: boolean, errors: [{code, field, value?}] }。
 */
function validateRecord(rec) {
  const errors = [];
  const push = (code, field, value) => errors.push({ code, field, value });
  if (!rec || typeof rec !== "object" || Array.isArray(rec)) {
    return { valid: false, errors: [{ code: "INVALID_RECORD", field: "", value: rec }] };
  }

  for (const field of REQUIRED_FIELDS) {
    if (!Object.prototype.hasOwnProperty.call(rec, field)) push("MISSING_FIELD", field);
  }

  if ("id" in rec && (typeof rec.id !== "string" || !rec.id)) push("INVALID_FIELD", "id", rec.id);
  if ("seq" in rec && (!Number.isInteger(rec.seq) || rec.seq < 0)) push("INVALID_FIELD", "seq", rec.seq);
  if ("ver" in rec && rec.ver !== SCHEMA_VERSION) push("INVALID_FIELD", "ver", rec.ver);
  if ("ts" in rec && (!ISO_MS_RE.test(String(rec.ts)) || Number.isNaN(Date.parse(rec.ts)))) {
    push("INVALID_FIELD", "ts", rec.ts);
  }
  if ("tz" in rec && !TZ_RE.test(String(rec.tz))) push("INVALID_FIELD", "tz", rec.tz);
  if ("level" in rec && !LEVELS.includes(rec.level)) push("INVALID_LEVEL", "level", rec.level);
  if ("source" in rec && !SOURCES.includes(rec.source)) push("INVALID_SOURCE", "source", rec.source);
  if ("event" in rec && !EVENTS.includes(rec.event)) push("INVALID_EVENT", "event", rec.event);
  if ("status" in rec && !STATUSES.includes(rec.status)) push("INVALID_FIELD", "status", rec.status);

  for (const field of ["taskId", "mappingId", "originId"]) {
    if (field in rec && rec[field] !== null && typeof rec[field] !== "string") {
      push("INVALID_FIELD", field, rec[field]);
    }
  }

  if ("counts" in rec) {
    if (!rec.counts || typeof rec.counts !== "object" || Array.isArray(rec.counts)) {
      push("INVALID_FIELD", "counts", rec.counts);
    } else {
      for (const key of COUNT_KEYS) {
        if (!Number.isFinite(rec.counts[key])) push("INVALID_FIELD", "counts." + key, rec.counts[key]);
      }
    }
  }

  if ("durationMs" in rec && rec.durationMs !== null) {
    if (!Number.isInteger(rec.durationMs) || rec.durationMs < 0) push("INVALID_FIELD", "durationMs", rec.durationMs);
  }

  if ("error" in rec && rec.error !== null) {
    const err = rec.error;
    if (!err || typeof err !== "object" || Array.isArray(err) ||
        typeof err.name !== "string" || typeof err.message !== "string") {
      push("INVALID_FIELD", "error", err);
    } else if (err.stack !== undefined && typeof err.stack !== "string") {
      push("INVALID_FIELD", "error.stack", err.stack);
    }
  }

  if ("paths" in rec && (!Array.isArray(rec.paths) || rec.paths.some((p) => typeof p !== "string"))) {
    push("INVALID_FIELD", "paths", rec.paths);
  }
  if ("message" in rec && typeof rec.message !== "string") push("INVALID_FIELD", "message", rec.message);
  if ("legacy" in rec && typeof rec.legacy !== "boolean") push("INVALID_FIELD", "legacy", rec.legacy);

  return { valid: errors.length === 0, errors };
}

/**
 * 纯函数：结构化字段 → { text, renderFallback }。
 * 8 条模板不含数字/路径；计数与耗时只从 counts/durationMs 读取后追加。
 * 无模板的 event 不抛异常，回退中性文案并置 renderFallback=true。
 */
function renderMessageInfo(rec) {
  if (!rec || typeof rec !== "object") throw new TypeError("renderMessage 需要记录对象");
  const event = rec.event;
  const tpl = TEMPLATES[event];

  let text;
  let renderFallback = false;
  if (tpl === undefined) {
    // 21 个无模板 event：优先用旧标题，其次记录自带 message，最后固定中性文案。
    text = EVENT_TITLES[event] || (typeof rec.message === "string" ? rec.message : "") || "未分类事件";
    renderFallback = true;
  } else {
    text = tpl;
    if (text.includes("{mappingName}")) {
      const name = Array.isArray(rec.paths) && typeof rec.paths[0] === "string" ? rec.paths[0] : "";
      // 名为空时连同模板里的「：」一起去掉，避免「开始上传扫描：」尾随冒号。
      text = name ? text.replace("{mappingName}", name) : text.replace("：{mappingName}", "");
    }
  }

  const counts = rec.counts && typeof rec.counts === "object" && !Array.isArray(rec.counts) ? rec.counts : null;
  const hasCounts = !!counts && SUMMARY_KEYS.some((key) => Number.isFinite(counts[key]) && counts[key] !== 0);
  // durationMs=0 视为未提供，避免全零「（…耗时 0 ms）」噪声。
  const hasDuration = Number.isInteger(rec.durationMs) && rec.durationMs > 0;
  if (hasCounts || hasDuration) {
    const value = (key) => (counts && Number.isFinite(counts[key]) ? counts[key] : 0);
    const duration = hasDuration ? rec.durationMs : 0;
    text += "（新增 " + value("added") + "，更新 " + value("updated") + "，删除 " + value("removed") +
      "，跳过 " + value("skipped") + "，错误 " + value("errors") + "；耗时 " + duration + " ms）";
  }
  return { text, renderFallback };
}

/**
 * 纯函数：结构化字段 → 人类可读文案（renderMessageInfo 的 text 部分）。
 */
function renderMessage(rec) {
  return renderMessageInfo(rec).text;
}

/**
 * 新记录 → 旧 UI 字段。只读，不修改入参。
 * ok/detail/title/ts/type 供历史面板；t/l/y/x 供日志面板。
 */
function toLegacy(rec) {
  const ms = Date.parse(rec.ts);
  return {
    ok: rec.status === "ok",
    detail: rec.message,
    title: EVENT_TITLES[rec.event] || rec.event,
    ts: Number.isNaN(ms) ? 0 : ms,
    type: legacyTypeForEvent(rec.event),
    t: formatLocalHms(rec.ts, rec.tz),
    l: rec.level,
    y: SOURCE_TO_LEGACY_TYPE[rec.source] || rec.source,
    x: rec.message,
  };
}

function isSinkEnabled(env) {
  const value = String((env && env.P115_RECORDS_SINK) || "").trim().toLowerCase();
  return value === "1" || value === "true" || value === "on";
}

// ───── 批 3：迁移器 + 新表读取 + 旧记录映射 ─────
/**
 * 设计 §6.2：任务/结果型事件 → 历史区（scope=task）；其余 → 日志区（scope=log）。
 * 两集互补，任何记录必落在且只落在一个区。
 */
const TASK_EVENTS = Object.freeze([
  "UPLOAD_SCAN_STARTED", "UPLOAD_SCAN_DONE", "UPLOAD_SCAN_ABORTED", "UPLOAD_SCAN_CANCELLED",
  "UPLOAD_FILE_DONE", "UPLOAD_FILE_FAILED",
  "SYNC_STARTED", "SYNC_DONE", "SYNC_ABORTED", "SYNC_CANCELLED",
  "SYNC_CLEANUP_TRIPPED", "SYNC_CLEANUP_DONE",
  "DELETE_INTENT_RECORDED", "DELETE_REVERSE_DONE",
  "RISK_TRIGGERED", "RISK_COOLDOWN_ENDED", "RISK_RETRY_SCHEDULED", "RISK_RETRY_EXHAUSTED",
  "CHECKIN_DONE", "CONFIG_SAVED", "WATCH_STARTED", "WATCH_STOPPED",
]);
const TASK_EVENT_SET = new Set(TASK_EVENTS);

function isTaskEvent(event) {
  return TASK_EVENT_SET.has(String(event || ""));
}

/** 幂等去重用的短哈希（FNV-1a 32bit；不引入 crypto，纯确定性）。 */
function legacyHash(text) {
  let h = 0x811c9dc5;
  const s = String(text || "");
  for (let i = 0; i < s.length; i += 1) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 0x01000193) >>> 0;
  }
  return h.toString(16).padStart(8, "0");
}

/** 旧 history 条目 → 新记录。缺省视为 legacy（originId 供迁移幂等去重）。 */
function fromLegacyHistory(item, options) {
  const o = options || {};
  const it = item && typeof item === "object" ? item : {};
  const tsMs = Number(it.ts) || 0;
  const date = new Date(tsMs > 0 ? tsMs : Date.now());
  const title = String(it.title || "");
  const detail = String(it.detail || "");
  const ok = it.ok;
  const event = legacyEventForHistory(it);
  const status = ok === true ? "ok" : (ok === false ? "failed" : "unknown");
  return {
    id: String(o.id || ""),
    ver: SCHEMA_VERSION,
    ts: date.toISOString(),
    tz: localTzOffset(date),
    level: status === "failed" ? "WARN" : "INFO",
    source: legacySourceFromType(it.type) || "SYSTEM",
    event,
    status,
    taskId: null,
    mappingId: null,
    counts: zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: detail || title,
    originId: `history:${tsMs}:${String(it.type || "")}:${legacyHash(detail + "|" + title)}`,
    legacy: true,
  };
}

/** 旧 history 的 {type, ok, title} → 新 event（未知一律 SYSTEM_CONSOLE，不猜关键词）。 */
function legacyEventForHistory(item) {
  const it = item && typeof item === "object" ? item : {};
  const type = String(it.type || "");
  const title = String(it.title || "");
  const ok = it.ok;
  if (type === "upload") return ok === false ? "UPLOAD_SCAN_ABORTED" : "UPLOAD_SCAN_DONE";
  if (type === "strm" || type === "sync") {
    if (ok === false) return /安全阀/.test(title) ? "SYNC_CLEANUP_TRIPPED" : "SYNC_ABORTED";
    return /清理/.test(title) ? "SYNC_CLEANUP_DONE" : "SYNC_DONE";
  }
  if (type === "checkin") return "CHECKIN_DONE";
  if (type === "link") return "LINK_FETCH_FAILED";
  return "SYSTEM_CONSOLE";
}

/** 旧 run-log 行（{t,l,y,x}，t 只有时分秒）→ 新记录。日期取 options.date（默认今天）。 */
function fromLegacyLog(line, options) {
  const o = options || {};
  const it = line && typeof line === "object" ? line : {};
  const base = o.date instanceof Date ? new Date(o.date.getTime()) : new Date();
  const parts = String(it.t || "").split(":");
  if (parts.length === 3) {
    base.setHours(parseInt(parts[0], 10) || 0, parseInt(parts[1], 10) || 0, parseInt(parts[2], 10) || 0, 0);
  }
  const level = LEVELS.includes(String(it.l || "")) ? String(it.l) : "INFO";
  const y = String(it.y || "SYSTEM");
  const x = String(it.x || "");
  // originId 只取行内自带时间（ts/date/t），绝不含迁移执行日期/当前时间；否则重跑迁移无法去重。
  const sourceTime = it.ts != null
    ? String(it.ts)
    : (it.date != null ? String(it.date) : String(it.t || ""));
  return {
    id: String(o.id || ""),
    ver: SCHEMA_VERSION,
    ts: base.toISOString(),
    tz: localTzOffset(base),
    level,
    source: legacySourceFromType(y) || "SYSTEM",
    event: "SYSTEM_CONSOLE",
    status: "unknown",
    taskId: null,
    mappingId: null,
    counts: zeroCounts(),
    durationMs: null,
    error: null,
    paths: [],
    message: x,
    originId: `log:${sourceTime}:${legacyHash(level + "|" + y + "|" + x)}`,
    legacy: true,
  };
}

/** 读新表（坏行跳过，读失败按空表）。纯读，不创建文件。 */
function readRecords(options) {
  const o = options || {};
  const fsx = o.fs || fs;
  const out = [];
  if (!o.dir) return out;
  const file = o.file || path.join(o.dir, "records.ndjson");
  try {
    if (!fsx.existsSync(file)) return out;
    const raw = fsx.readFileSync(file, "utf8");
    for (const line of raw.split("\n")) {
      const text = line.trim();
      if (!text) continue;
      try {
        const item = JSON.parse(text);
        if (item && typeof item === "object" && !Array.isArray(item)) out.push(item);
      } catch {
        /* 坏行跳过 */
      }
    }
  } catch {
    /* 读失败按空表 */
  }
  return out;
}

function recordsMarkerPath(dir) {
  return path.join(dir, "records.migrated.json");
}

/**
 * 批 3 迁移器：history.json + run-log.ndjson → records.ndjson。
 * 幂等：marker 存在即整段跳过（跑两次条数不变）；已有记录按 originId 去重，不覆盖不重复。
 * 任何异常都不抛（返回 {ok:false}），由调用方决定是否只记标记。
 */
function migrateLegacy(options) {
  const o = options || {};
  const fsx = o.fs || fs;
  const dir = o.dir;
  const result = { ok: true, skipped: false, fromHistory: 0, fromLog: 0, written: 0, total: 0 };
  if (!dir) return Object.assign(result, { ok: false, reason: "no_dir" });
  const file = o.file || path.join(dir, "records.ndjson");
  const marker = o.marker || recordsMarkerPath(dir);
  const max = Number.isInteger(o.max) && o.max > 0 ? o.max : DEFAULT_MAX_RECORDS;
  // 设计 §8 批 3：「history 50 + run-log 500 → 新表」。
  const historyMax = Number.isInteger(o.historyMax) && o.historyMax > 0 ? o.historyMax : MIGRATE_HISTORY_LIMIT;
  const logMax = Number.isInteger(o.logMax) && o.logMax > 0 ? o.logMax : MIGRATE_LOG_LIMIT;
  const now = o.now instanceof Date ? o.now : new Date();

  try {
    if (fsx.existsSync(marker)) return Object.assign(result, { skipped: true });
  } catch {
    /* 忽略 */
  }

  const existing = readRecords({ dir, file, fs: fsx });
  const seen = new Set(existing.map((r) => (r && r.originId) || "").filter(Boolean));
  const merged = existing.slice();

  let history = [];
  if (o.historyPath) {
    try {
      const arr = JSON.parse(fsx.readFileSync(o.historyPath, "utf8"));
      if (Array.isArray(arr)) history = arr;
    } catch {
      /* 缺文件/坏 JSON → 跳过该来源 */
    }
  }
  let logs = [];
  if (o.runLogPath) {
    try {
      const raw = fsx.readFileSync(o.runLogPath, "utf8");
      for (const line of raw.split("\n")) {
        const text = line.trim();
        if (!text) continue;
        try {
          const item = JSON.parse(text);
          if (item && typeof item === "object" && !Array.isArray(item)) logs.push(item);
        } catch {
          /* 坏行跳过 */
        }
      }
    } catch {
      /* 缺文件 → 跳过该来源 */
    }
  }

  // 文件顺序即迁移顺序：history 为最新在前，取前 50；run-log 为追加顺序，取末尾 500。
  history = history.slice(0, historyMax);
  logs = logs.slice(-logMax);
  let seq = 0;
  const push = (rec) => {
    if (!rec.originId || seen.has(rec.originId)) return false;
    seen.add(rec.originId);
    seq += 1;
    rec.id = `${now.getTime()}-m${seq}`;
    merged.push(rec);
    return true;
  };
  for (const item of history) if (push(fromLegacyHistory(item))) result.fromHistory += 1;
  for (const item of logs) if (push(fromLegacyLog(item, { date: now }))) result.fromLog += 1;

  merged.sort((a, b) => (Date.parse(a && a.ts) || 0) - (Date.parse(b && b.ts) || 0));
  const kept = merged.slice(-max);
  result.written = result.fromHistory + result.fromLog;
  result.total = kept.length;

  try {
    const body = kept.map((r) => JSON.stringify(r)).join("\n");
    const tmp = file + ".tmp";
    fsx.writeFileSync(tmp, body ? body + "\n" : "");
    fsx.renameSync(tmp, file);
    fsx.writeFileSync(
      marker,
      JSON.stringify({
        ver: SCHEMA_VERSION,
        migrated_at: now.toISOString(),
        from_history: result.fromHistory,
        from_log: result.fromLog,
        total: result.total,
      }) + "\n"
    );
  } catch (err) {
    return Object.assign(result, { ok: false, reason: "io_error", error: String((err && err.message) || err) });
  }
  return result;
}

/**
 * $DATA/records.ndjson 追加式 sink。
 * 写入/压实/坏行容错沿用 run-log 的既有语义；构造时不触达文件系统。
 */
class RecordsSink {
  constructor(options) {
    const opts = options || {};
    if (!opts.dir) throw new Error("RecordsSink 需要 dir");
    this.dir = opts.dir;
    this.file = path.join(opts.dir, "records.ndjson");
    this.max = Number.isInteger(opts.max) && opts.max > 0 ? opts.max : DEFAULT_MAX_RECORDS;
    this.fs = opts.fs || fs;
    this.ring = [];
    this.appendCount = 0;
    this.loaded = false;
    this.persistErr = false;
    this.invalidCount = 0;
    this.lastInvalid = null;
    this.writtenCount = 0;
  }

  _ensureLoaded() {
    if (this.loaded) return;
    this.loaded = true;
    try {
      if (!this.fs.existsSync(this.file)) return;
      const raw = this.fs.readFileSync(this.file, "utf8");
      for (const line of raw.split("\n")) {
        const text = line.trim();
        if (!text) continue;
        try {
          const item = JSON.parse(text);
          if (item && typeof item === "object" && !Array.isArray(item)) this.ring.push(item);
        } catch {
          /* 坏行跳过 */
        }
      }
      if (this.ring.length > this.max) this.ring = this.ring.slice(-this.max);
      this.appendCount = this.ring.length;
    } catch {
      /* 读回失败按空环启动 */
    }
  }

  _compact() {
    try {
      const body = this.ring.map((item) => JSON.stringify(item)).join("\n");
      const tmp = this.file + ".tmp";
      this.fs.writeFileSync(tmp, body ? body + "\n" : "");
      this.fs.renameSync(tmp, this.file);
      this.appendCount = 0;
    } catch {
      this.persistErr = true;
    }
  }

  record(rec) {
    const check = validateRecord(rec);
    if (!check.valid) {
      this.invalidCount += 1;
      this.lastInvalid = check.errors;
      return { written: false, reason: "invalid", errors: check.errors };
    }
    try {
      this._ensureLoaded();
      this.ring.push(rec);
      if (this.ring.length > this.max) this.ring = this.ring.slice(-this.max);
      this.fs.appendFileSync(this.file, JSON.stringify(rec) + "\n");
      this.writtenCount += 1;
      if (++this.appendCount >= this.max) this._compact();
      return { written: true };
    } catch {
      this.persistErr = true;
      return { written: false, reason: "io_error" };
    }
  }

  /**
   * 用给定记录替换整张新表（清空任务型记录后调用）：同步内存环并原子重写文件。
   * 失败时保留内存环现状并置 persistErr，不影响主流程。
   */
  replaceAll(records) {
    try {
      this._ensureLoaded();
    } catch {
      this.loaded = true;
    }
    const next = Array.isArray(records)
      ? records.filter((r) => r && typeof r === "object" && !Array.isArray(r)).slice(-this.max)
      : [];
    try {
      const body = next.map((item) => JSON.stringify(item)).join("\n");
      const tmp = this.file + ".tmp";
      this.fs.writeFileSync(tmp, body ? body + "\n" : "");
      this.fs.renameSync(tmp, this.file);
      this.ring = next;
      this.appendCount = 0;
      return { written: true, count: next.length };
    } catch {
      this.persistErr = true;
      return { written: false, reason: "io_error" };
    }
  }
}

module.exports = {
  SCHEMA_VERSION,
  DEFAULT_MAX_RECORDS,
  FIELDS,
  REQUIRED_FIELDS,
  LEVELS,
  SOURCES,
  STATUSES,
  COUNT_KEYS,
  EVENTS,
  TEMPLATES,
  EVENT_TITLES,
  zeroCounts,
  legacySourceFromType,
  legacyTypeForEvent,
  SOURCE_TO_LEGACY_TYPE,
  localTzOffset,
  formatLocalHms,
  validateRecord,
  renderMessageInfo,
  renderMessage,
  toLegacy,
  isSinkEnabled,
  TASK_EVENTS,
  isTaskEvent,
  fromLegacyHistory,
  fromLegacyLog,
  legacyEventForHistory,
  legacyHash,
  readRecords,
  recordsMarkerPath,
  migrateLegacy,
  RecordsSink,
};
