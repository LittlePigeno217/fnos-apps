"use strict";

/**
 * 统一日志账本 v2（对齐 Momo 日志页的数据模型）。
 *
 * 条目：{ id:number, time:ms, level:'debug'|'info'|'warn'|'error', source:string, message:string, legacy?:true }
 * - 内存环 1500 条（UI 计数用）；
 * - 追加写 logs-v2.ndjson（失败不影响主流程，下次启动重读）；
 * - 增量查询按 id > since。
 *
 * 历史迁移：run-log.ndjson（无日期，按 mtime 回推）、records.ndjson（ISO ts）、app.log（ISO 行）。
 * 迁移只读历史文件，不改原文件；迁移成功写 logs-migrated.json 幂等标记。
 */

const fs = require("node:fs");
const path = require("node:path");

const MAX_ENTRIES = 1500;
const LEVELS = ["debug", "info", "warn", "error"];
const LEGACY_TYPE_TO_SOURCE = {
  SYSTEM: "SYSTEM", STRM: "STRM", UPLOAD: "UPLOAD", LINK: "LINK",
  CHECKIN: "CHECKIN", DUP: "DUP", CONFIG: "CONFIG", WATCH: "WATCH", REVERSE: "STRM",
};

function normalizeLevel(level) {
  const v = String(level || "").trim().toLowerCase();
  if (v === "warning") return "warn";
  if (v === "err") return "error";
  return LEVELS.includes(v) ? v : "info";
}

function sourceFromLine(text) {
  const m = String(text || "").match(/^\s*\[([A-Za-z0-9_]+)\]/);
  if (!m) return "SYSTEM";
  return LEGACY_TYPE_TO_SOURCE[m[1].toUpperCase()] || m[1].toUpperCase();
}

function readJsonLines(filePath, limitBytes) {
  let raw = "";
  try {
    const st = fs.statSync(filePath);
    const start = limitBytes && st.size > limitBytes ? st.size - limitBytes : 0;
    const fd = fs.openSync(filePath, "r");
    try {
      const len = st.size - start;
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      raw = buf.toString("utf8");
    } finally {
      fs.closeSync(fd);
    }
  } catch {
    return [];
  }
  const out = [];
  for (const line of raw.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    try {
      const obj = JSON.parse(t);
      if (obj && typeof obj === "object") out.push(obj);
    } catch { /* 跳过坏行 */ }
  }
  return out;
}

/** run-log.ndjson：t=HH:MM:SS（服务器本地时间），无日期 → 从文件 mtime 向前回推。 */
function migrateRunLog(dataDir) {
  const file = path.join(dataDir, "run-log.ndjson");
  const rows = readJsonLines(file);
  if (!rows.length) return [];
  let anchor = Date.now();
  try { anchor = fs.statSync(file).mtimeMs; } catch { /* 用当前时间 */ }
  const out = [];
  let dayOffset = 0;
  let prevSec = null;
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    const r = rows[i] || {};
    const m = String(r.t || "").match(/^(\d{2}):(\d{2}):(\d{2})$/);
    if (!m) continue;
    const sec = Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    if (prevSec !== null && sec > prevSec) dayOffset += 1;
    prevSec = sec;
    const d = new Date(anchor);
    d.setHours(Number(m[1]), Number(m[2]), Number(m[3]), 0);
    d.setDate(d.getDate() - dayOffset);
    out.push({
      time: d.getTime(),
      level: normalizeLevel(r.l),
      source: LEGACY_TYPE_TO_SOURCE[String(r.y || "").toUpperCase()] || sourceFromLine(r.x),
      message: String(r.x == null ? "" : r.x),
      legacy: true,
    });
  }
  return out.reverse();
}

/** records.ndjson：{ts, level, source, event, message}。 */
function migrateRecords(dataDir) {
  const file = path.join(dataDir, "records.ndjson");
  const rows = readJsonLines(file);
  const out = [];
  for (const r of rows) {
    if (!r || !r.ts) continue;
    const time = Date.parse(r.ts);
    if (!Number.isFinite(time)) continue;
    const event = String(r.event || "").trim();
    let msg = String(r.message == null ? "" : r.message);
    if (r.reason_code && msg.indexOf("reason_code") < 0) msg += `（reason_code=${r.reason_code}）`;
    out.push({
      time,
      level: normalizeLevel(r.level),
      source: String(r.source || "SYSTEM").toUpperCase(),
      message: event ? `[${event}] ${msg}` : msg,
      legacy: true,
    });
  }
  return out;
}

/** app.log：ISO 时间 + 纯文本（无 level），最后 5MB。 */
function migrateAppLog(dataDir) {
  const file = path.join(dataDir, "app.log");
  const rows = readJsonLines(file, 5 * 1024 * 1024); // 纯文本行会走 fallback
  const out = [];
  const readText = (() => {
    try {
      const st = fs.statSync(file);
      const start = Math.max(0, st.size - 5 * 1024 * 1024);
      const fd = fs.openSync(file, "r");
      try {
        const len = st.size - start;
        const buf = Buffer.alloc(len);
        fs.readSync(fd, buf, 0, len, start);
        return buf.toString("utf8");
      } finally { fs.closeSync(fd); }
    } catch { return ""; }
  })();
  for (const line of String(readText).split("\n")) {
    const m = line.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+(.*)$/);
    if (!m) continue;
    const time = Date.parse(m[1]);
    if (!Number.isFinite(time)) continue;
    const body = m[2].replace(/^\[(?:INFO|WARN|WARNING|ERROR|DEBUG)\]\s*/i, "");
    if (!body.trim()) continue;
    out.push({ time, level: normalizeLevel((m[2].match(/^\[(\w+)\]/) || [])[1]), source: sourceFromLine(body), message: body, legacy: true });
  }
  return out;
}

/** 合并去重：时间 ±2s 且消息相同（或一条包含另一条且长度相近）视为同一条。 */
function mergeAndDedupe(rows) {
  const sorted = rows.filter((x) => x && Number.isFinite(x.time) && x.message !== "")
    .sort((a, b) => a.time - b.time);
  const out = [];
  const norm = (s) => String(s || "").replace(/^\[[A-Za-z0-9_]+\]\s*/, "").trim();
  for (const r of sorted) {
    const msg = norm(r.message);
    let dup = false;
    for (let i = out.length - 1; i >= 0 && out.length - i <= 30; i -= 1) {
      const p = out[i];
      if (r.time - p.time > 2000) break;
      if (norm(p.message) === msg) { dup = true; break; }
    }
    if (!dup) out.push(r);
  }
  return out;
}

class LoggerV2 {
  constructor(dataDir) {
    this.dir = dataDir;
    this.file = path.join(dataDir, "logs-v2.ndjson");
    this.entries = [];
    this.nextId = 1;
    this.migrated = false;
    this.migrationError = "";
    this._load();
  }

  _load() {
    const rows = readJsonLines(this.file);
    const recent = rows.slice(-MAX_ENTRIES);
    this.entries = recent.map((r) => ({
      id: Number(r.id) || 0,
      time: Number(r.time) || 0,
      level: normalizeLevel(r.level),
      source: String(r.source || "SYSTEM"),
      message: String(r.message == null ? "" : r.message),
      ...(r.legacy ? { legacy: true } : {}),
    }));
    const maxId = this.entries.reduce((a, x) => Math.max(a, x.id), 0);
    const maxIdAll = rows.reduce((a, x) => Math.max(a, Number(x.id) || 0), 0);
    this.nextId = Math.max(maxId, maxIdAll) + 1;
  }

  /** 启动迁移（幂等）。返回 {ok, counts?, error?} */
  migrateHistory() {
    const marker = path.join(this.dir, "logs-migrated.json");
    if (fs.existsSync(marker) || fs.existsSync(this.file)) {
      this.migrated = true;
      return { ok: true, skipped: true };
    }
    try {
      const runLog = migrateRunLog(this.dir);
      const records = migrateRecords(this.dir);
      const appLog = migrateAppLog(this.dir);
      const merged = mergeAndDedupe([...runLog, ...records, ...appLog]);
      if (!merged.length) {
        this.migrated = true;
        fs.writeFileSync(marker, JSON.stringify({ ok: true, at: new Date().toISOString(), counts: { runLog: 0, records: 0, appLog: 0, merged: 0 } }));
        return { ok: true, counts: { runLog: 0, records: 0, appLog: 0, merged: 0 } };
      }
      const lines = merged.map((r, i) => {
        const id = i + 1;
        return JSON.stringify({ id, time: r.time, level: r.level, source: r.source, message: r.message, legacy: true });
      });
      const tmp = `${this.file}.tmp`;
      fs.writeFileSync(tmp, lines.join("\n") + "\n");
      fs.renameSync(tmp, this.file);
      const counts = { runLog: runLog.length, records: records.length, appLog: appLog.length, merged: merged.length };
      fs.writeFileSync(marker, JSON.stringify({ ok: true, at: new Date().toISOString(), counts }));
      this._load();
      this.migrated = true;
      return { ok: true, counts };
    } catch (err) {
      this.migrationError = err.message;
      return { ok: false, error: err.message };
    }
  }

  push(level, source, message, time) {
    const entry = {
      id: this.nextId++,
      time: Number(time) || Date.now(),
      level: normalizeLevel(level),
      source: String(source || "SYSTEM"),
      message: String(message == null ? "" : message).replace(/\r$/, ""),
    };
    this.entries.push(entry);
    if (this.entries.length > MAX_ENTRIES) this.entries.splice(0, this.entries.length - MAX_ENTRIES);
    try {
      fs.appendFileSync(this.file, JSON.stringify(entry) + "\n");
    } catch { /* 写盘失败不影响主流程：内存仍可用 */ }
    return entry;
  }

  list({ since = 0, limit = 300, level = "", source = "", q = "" } = {}) {
    const sinceId = Number(since) || 0;
    const lim = Math.min(Math.max(Number(limit) || 300, 1), 1000);
    const needle = String(q || "").trim().toLowerCase();
    const lv = level && level !== "all" ? normalizeLevel(level) : "";
    const src = source && source !== "all" ? String(source).toUpperCase() : "";
    const items = [];
    for (const e of this.entries) {
      if (e.id <= sinceId) continue;
      if (lv && e.level !== lv) continue;
      if (src && e.source !== src) continue;
      if (needle && !e.message.toLowerCase().includes(needle)) continue;
      items.push(e);
      if (items.length >= lim) break;
    }
    return items;
  }

  latestId() {
    return this.nextId - 1;
  }

  clear() {
    this.entries = [];
    try { fs.writeFileSync(this.file, ""); } catch { /* 忽略 */ }
  }
}

module.exports = { LoggerV2, migrateRunLog, migrateRecords, migrateAppLog, mergeAndDedupe, normalizeLevel, MAX_ENTRIES };
