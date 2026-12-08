"use strict";

/**
 * 「待重建」标记（1.7.7，修「放弃并重建后仍会删云端」的数据丢失风险）。
 *
 * 语义：
 *  - 用户在确认队列点「放弃并重建」时写入：该路径正在等同步把 .strm 建回来。
 *  - 标记存在期间：允许重建（不拦写回），但反向删除绝不自动执行该路径
 *    —— 轮询/事件即便发现「账本里有、磁盘上没有」，也不能判成用户删除。
 *  - 重建成功（写回磁盘）后自动清除；另设 TTL（默认 24h）兜底，避免永久残留。
 *
 * 文件：<data>/strm_rebuild_pending.json
 * { schema: 1, updated_at, entries: { "<绝对路径>": { at, expires_at, reason } } }
 *
 * 边界：本模块只读写自有 JSON，不碰云端、不删任何文件。
 */

const fs = require("node:fs");
const path = require("node:path");

const SCHEMA = 1;
const DEFAULT_TTL_MS = 24 * 3600 * 1000;

function intOr(value, fallback) {
  const parsed = parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function keyOf(filePath) {
  const text = filePath == null ? "" : String(filePath).trim();
  if (!text) return "";
  try { return path.resolve(text); } catch { return text; }
}

class RebuildPending {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "strm_rebuild_pending.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._ttlMs = Math.max(60 * 1000, intOr(opts.ttlMs, DEFAULT_TTL_MS));
    this._data = null;
    this._loadError = "";
  }

  _load() {
    if (this._data) return this._data;
    this._data = { schema: SCHEMA, updated_at: 0, entries: {} };
    if (!this._file) return this._data;
    let raw = "";
    try {
      raw = fs.readFileSync(this._file, "utf8");
    } catch (err) {
      if (err && err.code !== "ENOENT") this._loadError = String(err.message || err);
      return this._data;
    }
    try {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const entries = parsed.entries && typeof parsed.entries === "object" && !Array.isArray(parsed.entries)
          ? parsed.entries
          : {};
        this._data = {
          schema: SCHEMA,
          updated_at: intOr(parsed.updated_at, 0),
          entries,
        };
      }
    } catch (err) {
      this._loadError = String(err.message || err);
      try { fs.renameSync(this._file, this._file + ".corrupt-" + this._now()); } catch { /* 忽略 */ }
    }
    return this._data;
  }

  _save() {
    if (!this._file) return true;
    const data = this._load();
    data.schema = SCHEMA;
    data.updated_at = this._now();
    const tmp = this._file + "." + process.pid + ".tmp";
    try {
      fs.writeFileSync(tmp, JSON.stringify(data));
      fs.renameSync(tmp, this._file);
      return true;
    } catch (err) {
      this._loadError = String(err.message || err);
      try { fs.unlinkSync(tmp); } catch { /* 忽略 */ }
      throw new Error("待重建标记写入失败：" + this._loadError);
    }
  }

  /** 打标记（幂等）。写盘失败抛错 —— 调用方必须把失败暴露给用户。 */
  add(paths, reason) {
    const list = Array.isArray(paths) ? paths : [paths];
    const data = this._load();
    const now = this._now();
    let added = 0;
    for (const item of list) {
      const key = keyOf(item);
      if (!key) continue;
      data.entries[key] = {
        at: now,
        expires_at: now + this._ttlMs,
        reason: String(reason || "dismiss"),
      };
      added += 1;
    }
    if (added > 0) this._save();
    return added;
  }

  /** 是否存在（过期视为不存在，并顺手清掉）。 */
  has(filePath) {
    const key = keyOf(filePath);
    if (!key) return false;
    const data = this._load();
    const entry = data.entries[key];
    if (!entry || typeof entry !== "object") return false;
    const expires = intOr(entry.expires_at, 0);
    if (expires > 0 && expires <= this._now()) {
      delete data.entries[key];
      try { this._save(); } catch { /* 过期清理失败不影响判定 */ }
      return false;
    }
    return true;
  }

  /** 重建成功 → 清除标记。返回是否真的删掉了。 */
  clear(filePath) {
    const key = keyOf(filePath);
    if (!key) return false;
    const data = this._load();
    if (!Object.prototype.hasOwnProperty.call(data.entries, key)) return false;
    delete data.entries[key];
    try {
      this._save();
    } catch {
      return false;
    }
    return true;
  }

  /** 列出未过期条目（按打标记时间倒序）。只读，不改文件。 */
  list() {
    const data = this._load();
    const now = this._now();
    const out = [];
    for (const [key, entry] of Object.entries(data.entries)) {
      if (!entry || typeof entry !== "object") continue;
      const expires = intOr(entry.expires_at, 0);
      if (expires > 0 && expires <= now) continue;
      out.push({
        path: key,
        at: intOr(entry.at, 0),
        expires_at: expires,
        reason: String(entry.reason || ""),
      });
    }
    out.sort((a, b) => b.at - a.at);
    return out;
  }

  /** 清掉过期条目（返回清理条数）。 */
  prune() {
    const data = this._load();
    const now = this._now();
    let removed = 0;
    for (const [key, entry] of Object.entries(data.entries)) {
      if (!entry || typeof entry !== "object") { delete data.entries[key]; removed += 1; continue; }
      const expires = intOr(entry.expires_at, 0);
      if (expires > 0 && expires <= now) { delete data.entries[key]; removed += 1; }
    }
    if (removed > 0) {
      try { this._save(); } catch { /* 清理失败不影响主流程 */ }
    }
    return removed;
  }
}

module.exports = {
  RebuildPending,
  DEFAULT_TTL_MS,
};
