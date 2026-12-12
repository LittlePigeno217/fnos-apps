"use strict";

/**
 * 重传事务记录（B1）：只负责把「正在做的重传」落盘，供重启后对账。
 *
 * 设计约束：
 *  - 只写自己的一个 JSON 文件，不碰台账、不碰 .strm、不参与任何删除判定；
 *  - 原子写（tmp + fsync + rename），中途掉电只会读到「上一版完整 JSON」；
 *  - 终态（done/failed/aborted）保留 7 天后自动丢弃；上限 500 条，进行中的事务永不淘汰；
 *  - 开关关闭时调用方根本不会实例化/不会调用，模块自身也不产生任何 IO。
 */

const fs = require("fs");
const path = require("path");

const FILE_NAME = "retransfer_journal.json";
const TERMINAL_STATES = new Set(["done", "failed", "aborted"]);
const OPEN_STATES = new Set(["begin", "deleting", "uploading", "uploaded", "committed", "committed_pending"]);
const DEFAULT_RETENTION_MS = 7 * 24 * 60 * 60 * 1000;
const MAX_ENTRIES = 500;

class RetransferJournal {
  constructor(options) {
    const opts = options || {};
    this._dir = String(opts.dir || ".");
    this._file = path.join(this._dir, FILE_NAME);
    this._retentionMs = Number(opts.retentionMs) > 0 ? Number(opts.retentionMs) : DEFAULT_RETENTION_MS;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._entries = null;
    this._loadError = "";
  }

  filePath() {
    return this._file;
  }

  /** 读盘（惰性）。文件坏了不抛错：记下原因，按空表继续，绝不覆盖坏文件之外的东西。 */
  _ensure() {
    if (this._entries) return this._entries;
    this._entries = {};
    try {
      const raw = fs.readFileSync(this._file, "utf8");
      const data = JSON.parse(raw);
      const nested = data && typeof data === "object" && !Array.isArray(data) && data.entries && typeof data.entries === "object" ? data.entries : null;
      this._entries = nested || (data && typeof data === "object" && !Array.isArray(data) ? data : {});
    } catch (err) {
      if (err && err.code !== "ENOENT") this._loadError = String((err && err.message) || err);
    }
    this._prune();
    return this._entries;
  }

  _prune() {
    const now = this._now();
    let changed = false;
    for (const key of Object.keys(this._entries)) {
      const e = this._entries[key];
      const state = String((e && e.state) || "");
      if (OPEN_STATES.has(state)) continue;   // 进行中永不按时间淘汰（含历史遗留的非终态）
      const at = Number((e && (e.finished_at || e.updated_at || e.created_at)) || 0);
      if (!at || now - at > this._retentionMs) {
        delete this._entries[key];
        changed = true;
      }
    }
    const keys = Object.keys(this._entries);
    if (keys.length > MAX_ENTRIES) {
      // 只淘汰终态；进行中的事务永不淘汰（上限可以短暂被突破，安全优先）
      const removable = keys
        .filter((k) => !OPEN_STATES.has(String(this._entries[k] && this._entries[k].state)))
        .sort((a, b) => Number(this._entries[a].finished_at || this._entries[a].updated_at || this._entries[a].created_at || 0)
          - Number(this._entries[b].finished_at || this._entries[b].updated_at || this._entries[b].created_at || 0));
      const overflow = keys.length - MAX_ENTRIES;
      for (const key of removable.slice(0, overflow)) delete this._entries[key];
      changed = true;
    }
    return changed;
  }

  /** 原子落盘：tmp → fsync → rename。失败抛错，由调用方决定怎么记。 */
  _save() {
    const data = { schema: 1, saved_at: new Date(this._now()).toISOString(), entries: this._entries };
    const body = JSON.stringify(data, null, 2);
    const tmp = this._file + ".tmp";
    const fd = fs.openSync(tmp, "w", 0o600);
    try {
      fs.writeSync(fd, body);
      try {
        fs.fsyncSync(fd);
      } catch (err) {
        /* 某些文件系统不支持 fsync，忽略 */
      }
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(tmp, this._file);
    return true;
  }

  _loadIfPresent() {
    try {
      const raw = fs.readFileSync(this._file, "utf8");
      const data = JSON.parse(raw);
      return data && data.entries && typeof data.entries === "object" ? data.entries : {};
    } catch (err) {
      return null;
    }
  }

  /** 新建一条事务（幂等：同 id 已存在则原样返回，不重置进度）。 */
  begin(id, payload) {
    const entries = this._ensure();
    const key = String(id || "");
    if (!key) throw new Error("事务 ID 不能为空");
    if (entries[key]) return { ok: true, id: key, created: false, entry: entries[key] };
    const now = this._now();
    entries[key] = Object.assign({}, payload || {}, {
      id: key,
      state: "begin",
      created_at: now,
      updated_at: now,
      attempts: 0,
    });
    this._save();
    return { ok: true, id: key, created: true, entry: entries[key] };
  }

  /** 推进状态（只允许往前提；终态不再改）。 */
  update(id, state, patch) {
    const entries = this._ensure();
    const key = String(id || "");
    const entry = entries[key];
    if (!entry) return { ok: false, reason: "not_found" };
    if (TERMINAL_STATES.has(String(entry.state)) && entry.state !== state) {
      return { ok: false, reason: "already_terminal", entry: entry };
    }
    entry.state = String(state || entry.state);
    Object.assign(entry, patch ||{ });
    entry.updated_at = this._now();
    if (TERMINAL_STATES.has(entry.state)) entry.finished_at = entry.updated_at;
    this._save();
    return { ok: true, entry: entry };
  }

  stage(id, patch) {
    const entries = this._ensure();
    const entry = entries[String(id || "")];
    if (!entry) return { ok: false, reason: "not_found" };
    if (TERMINAL_STATES.has(String(entry.state))) return { ok: false, reason: "already_terminal" };
    Object.assign(entry, patch ||{ });
    entry.updated_at = this._now();
    if (patch && patch.state) entry.state = String(patch.state);
    this._save();
    return { ok: true, entry: entry };
  }

  commit(id, patch) {
    return this.update(id, "committed", patch);
  }

  finish(id, patch) {
    return this.update(id, "done", patch);
  }

  abort(id, reason) {
    return this.update(id, "aborted", { reason: String(reason || "") });
  }

  fail(id, reason) {
    return this.update(id, "failed", { reason: String(reason || "") });
  }

  get(id) {
    const entries = this._ensure();
    const entry = entries[String(id || "")];
    return entry ? JSON.parse(JSON.stringify(entry)) : null;
  }

  list(filter) {
    const entries = this._ensure();
    const onlyOpen = filter && filter.open === true;
    const limit = Number(filter && filter.limit) > 0 ? Number(filter.limit) : 0;
    let out = Object.keys(entries).map((k) => JSON.parse(JSON.stringify(entries[k])));
    if (onlyOpen) out = out.filter((e) => OPEN_STATES.has(String(e.state)));
    out.sort((a, b) => Number(b.updated_at || 0) - Number(a.updated_at || 0));
    return limit > 0 ? out.slice(0, limit) : out;
  }

  /** 是否还有未走完的事务（重启对账用）。 */
  transient(id) {
    const entries = this._ensure();
    if (id !== undefined && id !== null && String(id) !== "") {
      const entry = entries[String(id)];
      return Boolean(entry && OPEN_STATES.has(String(entry.state)));
    }
    return Object.keys(entries).some((k) => OPEN_STATES.has(String(entries[k].state)));
  }

  stats() {
    const entries = this._ensure();
    const keys = Object.keys(entries);
    const byState = {};
    let open = 0;
    for (const k of keys) {
      const s = String(entries[k].state || "");
      byState[s] = (byState[s] || 0) + 1;
      if (OPEN_STATES.has(s)) open += 1;
    }
    return { total: keys.length, open: open, byState: byState, load_error: this._loadError };
  }
}

module.exports = { RetransferJournal: RetransferJournal, FILE_NAME: FILE_NAME, OPEN_STATES: OPEN_STATES };
