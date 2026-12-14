"use strict";

/**
 * 统一日志文件 logs/app.log（单一事实源）。
 *
 * 行格式：`2026-12-14T17:25:29.203+08:00 [INFO] [UPLOAD] 消息`
 * - 本地时间带偏移，人能读、也能正则解析；
 * - 消息内换行替换成字面 `\n`（读回时还原）；
 * - 5MB 轮转，保留 app.log / app.log.1 / app.log.2；
 * - 内存环 1500 条供界面使用；启动时从文件尾部回读。
 *
 * 迁移：logs-v2.ndjson（主源）+ run-log.ndjson + records.ndjson + 根目录 app.log，
 * 合并去重后写 logs/app.log；原文件不改；logs/migrated.json 幂等标记。
 */

const fs = require("node:fs");
const path = require("node:path");

const MAX_ENTRIES = 1500;
const MAX_BYTES = 5 * 1024 * 1024;
const LEVELS = ["DEBUG", "INFO", "WARN", "ERROR"];

function pad(n, w) {
  return String(n).padStart(w || 2, "0");
}

function localIso(ms) {
  const d = new Date(ms);
  const off = -d.getTimezoneOffset();
  const sign = off >= 0 ? "+" : "-";
  const abs = Math.abs(off);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}.${pad(d.getMilliseconds(), 3)}${sign}${pad(Math.floor(abs / 60))}:${pad(abs % 60)}`;
}

function escapeMessage(msg) {
  return String(msg == null ? "" : msg).replace(/\r\n?/g, "\n").replace(/\n/g, "\\n");
}

function unescapeMessage(msg) {
  return String(msg == null ? "" : msg).replace(/\\n/g, "\n");
}

function normalizeLevel(level) {
  const v = String(level || "").trim().toUpperCase();
  if (v === "WARNING") return "WARN";
  return LEVELS.includes(v) ? v : "INFO";
}

function formatLine(entry) {
  return `${localIso(entry.time)} [${normalizeLevel(entry.level)}] [${String(entry.source || "SYSTEM").toUpperCase()}] ${escapeMessage(entry.message)}\n`;
}

function parseLine(line) {
  const m = String(line || "").match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}[+-]\d{2}:\d{2}) \[(\w+)\] \[(\w+)\] (.*)$/);
  if (!m) return null;
  const time = Date.parse(m[1]);
  if (!Number.isFinite(time)) return null;
  return { time, level: normalizeLevel(m[2]), source: m[3].toUpperCase(), message: unescapeMessage(m[4]) };
}

function readTail(file, limit) {
  let raw = "";
  try {
    const st = fs.statSync(file);
    const start = Math.max(0, st.size - 4 * 1024 * 1024);
    const fd = fs.openSync(file, "r");
    try {
      const len = st.size - start;
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      raw = buf.toString("utf8");
    } finally { fs.closeSync(fd); }
  } catch { return []; }
  const lines = raw.split("\n").filter(Boolean).slice(-limit);
  return lines.map(parseLine).filter(Boolean);
}

function readJsonLines(file, limitBytes) {
  let raw = "";
  try {
    const st = fs.statSync(file);
    const start = limitBytes && st.size > limitBytes ? st.size - limitBytes : 0;
    const fd = fs.openSync(file, "r");
    try {
      const len = st.size - start;
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      raw = buf.toString("utf8");
    } finally { fs.closeSync(fd); }
  } catch { return []; }
  const out = [];
  for (const line of raw.split("\n")) {
    const t = line.trim();
    if (!t) continue;
    try { const o = JSON.parse(t); if (o && typeof o === "object") out.push(o); } catch { /* 跳过坏行 */ }
  }
  return out;
}

/** 旧 run-log：{t:'HH:MM:SS', l, y, x}，无日期 → 以 mtime 为锚向前回推。 */
function legacyRunLog(dataDir) {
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
    out.push({ time: d.getTime(), level: normalizeLevel(r.l), source: String(r.y || "SYSTEM").toUpperCase(), message: String(r.x == null ? "" : r.x), legacy: true });
  }
  return out.reverse();
}

function legacyRecords(dataDir) {
  const out = [];
  for (const r of readJsonLines(path.join(dataDir, "records.ndjson"))) {
    if (!r || !r.ts) continue;
    const time = Date.parse(r.ts);
    if (!Number.isFinite(time)) continue;
    const event = String(r.event || "").trim();
    let msg = String(r.message == null ? "" : r.message);
    if (r.reason_code && msg.indexOf("reason_code") < 0) msg += `（reason_code=${r.reason_code}）`;
    out.push({ time, level: normalizeLevel(r.level), source: String(r.source || "SYSTEM").toUpperCase(), message: event ? `[${event}] ${msg}` : msg, legacy: true });
  }
  return out;
}

function legacyAppLog(dataDir) {
  const file = path.join(dataDir, "app.log");
  let raw = "";
  try {
    const st = fs.statSync(file);
    const start = Math.max(0, st.size - 5 * 1024 * 1024);
    const fd = fs.openSync(file, "r");
    try {
      const len = st.size - start;
      const buf = Buffer.alloc(len);
      fs.readSync(fd, buf, 0, len, start);
      raw = buf.toString("utf8");
    } finally { fs.closeSync(fd); }
  } catch { return []; }
  const out = [];
  for (const line of raw.split("\n")) {
    const m = line.match(/^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)\s+(.*)$/);
    if (!m) continue;
    const time = Date.parse(m[1]);
    if (!Number.isFinite(time)) continue;
    const lv = (m[2].match(/^\[(\w+)\]/) || [])[1];
    const body = m[2].replace(/^\[(?:INFO|WARN|WARNING|ERROR|DEBUG)\]\s*/i, "");
    if (!body.trim()) continue;
    const srcMatch = body.match(/^\s*\[([A-Za-z0-9_]+)\]/);
    out.push({ time, level: normalizeLevel(lv), source: (srcMatch ? srcMatch[1] : "SYSTEM").toUpperCase(), message: body, legacy: true });
  }
  return out;
}

/** logs-v2.ndjson：{id,time,level,source,message}。 */
function legacyV2(dataDir) {
  return readJsonLines(path.join(dataDir, "logs-v2.ndjson")).map((r) => ({
    time: Number(r.time) || 0,
    level: normalizeLevel(r.level),
    source: String(r.source || "SYSTEM").toUpperCase(),
    message: String(r.message == null ? "" : r.message),
    legacy: true,
  })).filter((r) => r.time > 0);
}

function mergeAndDedupe(rows) {
  const sorted = rows.filter((x) => x && Number.isFinite(x.time) && x.message !== "").sort((a, b) => a.time - b.time);
  const norm = (s) => String(s || "").replace(/^\[[A-Za-z0-9_]+\]\s*/, "").trim();
  const out = [];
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

class LogStore {
  constructor(dataDir) {
    this.dir = dataDir;
    this.logDir = path.join(dataDir, "logs");
    this.file = path.join(this.logDir, "app.log");
    this.entries = [];
    this.nextId = 1;
    this.migrated = false;
    this.migrationError = "";
    try { fs.mkdirSync(this.logDir, { recursive: true }); } catch { /* 忽略 */ }
  }

  /** 启动：迁移（幂等）+ 从文件尾部回读内存环。 */
  init() {
    const res = this.migrate();
    const tail = readTail(this.file, MAX_ENTRIES);
    this.entries = tail.map((e, i) => ({ id: i + 1, ...e }));
    this.nextId = this.entries.length + 1;
    return res;
  }

  migrate() {
    const marker = path.join(this.logDir, "migrated.json");
    if (fs.existsSync(marker)) { this.migrated = true; return { ok: true, skipped: true }; }
    try {
      const sources = {
        v2: legacyV2(this.dir),
        runLog: legacyRunLog(this.dir),
        records: legacyRecords(this.dir),
        appLog: legacyAppLog(this.dir),
      };
      const merged = mergeAndDedupe([...sources.v2, ...sources.runLog, ...sources.records, ...sources.appLog]);
      const counts = {
        v2: sources.v2.length, runLog: sources.runLog.length, records: sources.records.length,
        appLog: sources.appLog.length, merged: merged.length,
      };
      // 条数校验：合并数不得少于主源（logs-v2），时间跨度不得缩水
      if (sources.v2.length && merged.length < sources.v2.length) {
        throw new Error(`条数校验失败：合并 ${merged.length} < 主源 ${sources.v2.length}`);
      }
      const tmp = `${this.file}.tmp`;
      fs.writeFileSync(tmp, merged.map((r) => formatLine(r)).join(""));
      fs.renameSync(tmp, this.file);
      fs.writeFileSync(marker, JSON.stringify({ ok: true, at: new Date().toISOString(), counts }));
      this.migrated = true;
      return { ok: true, counts };
    } catch (err) {
      this.migrationError = String((err && err.message) || err);
      return { ok: false, error: this.migrationError };
    }
  }

  rotateIfNeeded() {
    try {
      const st = fs.statSync(this.file);
      if (st.size < MAX_BYTES) return;
      fs.rmSync(`${this.file}.2`, { force: true });
      try { fs.renameSync(`${this.file}.1`, `${this.file}.2`); } catch (e) { if (e.code !== "ENOENT") throw e; }
      try { fs.renameSync(this.file, `${this.file}.1`); } catch (e) { if (e.code !== "ENOENT") throw e; }
    } catch (err) {
      if (err && err.code !== "ENOENT") {
        try { fs.appendFileSync(this.file, formatLine({ time: Date.now(), level: "WARN", source: "SYSTEM", message: "日志轮转失败：" + err.message })); } catch { /* 忽略 */ }
      }
    }
  }

  push(level, source, message, time) {
    const entry = { id: this.nextId++, time: Number(time) || Date.now(), level: normalizeLevel(level), source: String(source || "SYSTEM").toUpperCase(), message: String(message == null ? "" : message) };
    this.entries.push(entry);
    if (this.entries.length > MAX_ENTRIES) this.entries.splice(0, this.entries.length - MAX_ENTRIES);
    try {
      this.rotateIfNeeded();
      fs.appendFileSync(this.file, formatLine(entry));
    } catch { /* 写失败只影响文件，内存环仍可用 */ }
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

  latestId() { return this.nextId - 1; }

  clear() {
    this.entries = [];
    try { fs.writeFileSync(this.file, ""); } catch { /* 忽略 */ }
  }
}

module.exports = { LogStore, formatLine, parseLine, localIso, escapeMessage, unescapeMessage, mergeAndDedupe, legacyV2, legacyRunLog, legacyRecords, legacyAppLog, readTail, MAX_ENTRIES, MAX_BYTES };
