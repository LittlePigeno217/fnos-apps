"use strict";

/**
 * 上传侧增量状态（P1，按 generated/incremental-sync-design.md）。
 *
 * 两个职责，都只碰自有 JSON，不碰网盘、不删任何文件：
 *
 *  1) 脏集合（upload_dirty.json）——「哪些文件还没传成功」。
 *     进程重启后仍能读到，实现断点续跑；上传成功逐条移除，失败累加 attempts。
 *
 *  2) 目录状态（upload_dir_state.json）——「哪些目录自上次扫描后没变」。
 *     目录自身 mtimeMs + 直接子项数没变、且目录下没有脏条目 → 本目录跳过逐文件 stat。
 *     内容改动不改父目录 mtime，所以每 wheelMs（默认 6 小时）强制深扫一次兜底。
 */

const fs = require("node:fs");
const path = require("node:path");

const SCHEMA = 1;
const DEFAULT_WHEEL_MS = 6 * 3600 * 1000; // 目录级「深扫」周期

function atomicWrite(file, text) {
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, text);
  fs.renameSync(tmp, file);
}

function readJson(file, dflt) {
  try {
    const raw = fs.readFileSync(file, "utf8");
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === "object" ? parsed : dflt;
  } catch (err) {
    return dflt;
  }
}

class UploadDirty {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "upload_dirty.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._data = null;
    this._saveTimer = null;
    this._saveError = "";
  }

  _load() {
    if (this._data) return this._data;
    const raw = readJson(this._file, {});
    this._data = { schema: SCHEMA, updated_at: Number(raw.updated_at) || 0, files: {} };
    const files = raw.files && typeof raw.files === "object" ? raw.files : {};
    for (const [p, info] of Object.entries(files)) {
      if (!info || typeof info !== "object") continue;
      this._data.files[p] = {
        size: Number(info.size) || 0,
        mtimeMs: Number(info.mtimeMs) || 0,
        mappingId: String(info.mappingId || ""),
        targetCid: String(info.targetCid || ""),
        reason: String(info.reason || ""),
        attempts: Number(info.attempts) || 0,
        lastError: String(info.lastError || ""),
        at: Number(info.at) || 0,
      };
    }
    return this._data;
  }

  _save() {
    if (!this._file) return false;
    try {
      const d = this._load();
      d.updated_at = this._now();
      atomicWrite(this._file, JSON.stringify(d));
      this._saveError = "";
      return true;
    } catch (err) {
      this._saveError = String(err && err.message || err);
      return false;
    }
  }

  /** 延后落盘：扫描期间可能有上千条变化，逐条写盘没必要。 */
  _saveSoon() {
    if (this._saveTimer) return;
    this._saveTimer = setTimeout(() => {
      this._saveTimer = null;
      this._save();
    }, 200);
    if (this._saveTimer && typeof this._saveTimer.unref === "function") this._saveTimer.unref();
  }

  add(filePath, info) {
    const key = String(filePath || "");
    if (!key) return false;
    const d = this._load();
    const prev = d.files[key] || {};
    d.files[key] = {
      size: Number((info && info.size) != null ? info.size : prev.size) || 0,
      mtimeMs: Number((info && info.mtimeMs) != null ? info.mtimeMs : prev.mtimeMs) || 0,
      mappingId: String((info && info.mappingId) || prev.mappingId || ""),
      targetCid: String((info && info.targetCid) || prev.targetCid || ""),
      reason: String((info && info.reason) || prev.reason || ""),
      attempts: Number(prev.attempts) || 0,
      lastError: String(prev.lastError || ""),
      at: this._now(),
    };
    this._saveSoon();
    return true;
  }

  remove(filePath) {
    const d = this._load();
    const key = String(filePath || "");
    if (!d.files[key]) return false;
    delete d.files[key];
    this._saveSoon();
    return true;
  }

  markAttempt(filePath, err) {
    const d = this._load();
    const entry = d.files[String(filePath || "")];
    if (!entry) return false;
    entry.attempts += 1;
    entry.lastError = String(err && (err.message || err) || "").slice(0, 300);
    entry.at = this._now();
    this._saveSoon();
    return true;
  }

  list(mappingId) {
    const d = this._load();
    const out = [];
    for (const [p, info] of Object.entries(d.files)) {
      if (mappingId && String(info.mappingId || "") !== String(mappingId)) continue;
      out.push(Object.assign({ path: p }, info));
    }
    return out;
  }

  mappingIds() {
    const d = this._load();
    const set = new Set();
    for (const info of Object.values(d.files)) {
      if (info && info.mappingId) set.add(String(info.mappingId));
    }
    return Array.from(set);
  }

  stats() {
    const d = this._load();
    const entries = Object.values(d.files);
    return {
      total: entries.length,
      withError: entries.filter((x) => x.attempts > 0).length,
      saveError: this._saveError,
    };
  }

  flush() {
    if (this._saveTimer) {
      clearTimeout(this._saveTimer);
      this._saveTimer = null;
    }
    return this._save();
  }
}

class UploadDirState {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "upload_dir_state.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._wheelMs = Math.max(60 * 1000, Number(opts.wheelMs) || DEFAULT_WHEEL_MS);
    this._data = null;
  }

  _load() {
    if (this._data) return this._data;
    const raw = readJson(this._file, {});
    this._data = { schema: SCHEMA, updated_at: Number(raw.updated_at) || 0, mappings: {} };
    const mappings = raw.mappings && typeof raw.mappings === "object" ? raw.mappings : {};
    for (const [mid, s] of Object.entries(mappings)) {
      if (!s || typeof s !== "object") continue;
      const dirs = s.dirs && typeof s.dirs === "object" ? s.dirs : {};
      this._data.mappings[mid] = { dirs: Object.assign({}, dirs) };
    }
    return this._data;
  }

  _save() {
    if (!this._file) return false;
    try {
      const d = this._load();
      d.updated_at = this._now();
      atomicWrite(this._file, JSON.stringify(d));
      return true;
    } catch (err) {
      return false;
    }
  }

  /** 该目录能不能整段跳过：目录 mtime/子项数没变、没到深扫周期。 */
  canSkip(mappingId, dir, stat) {
    const d = this._load();
    const state = d.mappings[String(mappingId)];
    if (!state) return false;
    const entry = state.dirs[String(dir)];
    if (!entry) return false;
    if (Number(entry.mtimeMs) !== Number(stat.mtimeMs)) return false;
    if (Number(entry.count) !== Number(stat.childCount)) return false;
    if (this._now() - (Number(entry.checkedAt) || 0) > this._wheelMs) return false; // 到点深扫
    return true;
  }

  remember(mappingId, dir, info) {
    const d = this._load();
    const mid = String(mappingId);
    if (!d.mappings[mid]) d.mappings[mid] = { dirs: {} };
    d.mappings[mid].dirs[String(dir)] = {
      mtimeMs: Number(info && info.mtimeMs) || 0,
      count: Number(info && (info.count != null ? info.count : info.childCount)) || 0,
      checkedAt: this._now(),
    };
    return true;
  }

  /** 目录被删掉时清掉它的记录，避免状态表无限增长。 */
  forget(mappingId, dir) {
    const d = this._load();
    const state = d.mappings[String(mappingId)];
    if (!state || !state.dirs[String(dir)]) return false;
    delete state.dirs[String(dir)];
    return true;
  }

  flush() {
    return this._save();
  }

  stats(mappingId) {
    const d = this._load();
    const state = d.mappings[String(mappingId)];
    return { dirs: state ? Object.keys(state.dirs).length : 0 };
  }
}

module.exports = { UploadDirty, UploadDirState, SCHEMA, DEFAULT_WHEEL_MS };
