"use strict";

/**
 * 删除意图台账（P0-4 / P0-1 的落盘层，只读写自有 JSON 文件）。
 *
 * 设计边界（必须守住）：
 *  - 这里**没有**任何 115 调用，也没有 fs.unlink。只记录「用户删了哪个 .strm」。
 *  - 每次 record/mark 都**先落盘成功再返回**；调用方只在拿到成功结果后才允许
 *    清理墓碑 / 快照 / 账本记录（P0-1：反序中途崩溃会丢证据）。
 *  - 所有条目 armed=false（P0 阶段永不执行）；执行器在后续阶段才引入。
 *  - 保留期：strm_intent_retention_days（默认 90）或 strm_intent_max_entries
 *    （默认 500），先到者生效，只淘汰终态（deleted/absent/unresolved/failed）。
 *
 * 文件：<data>/strm_delete_intents.json
 * {
 *   schema: 1, updated_at, baseline_at,
 *   entries: { "<绝对路径>": { path, ..., recorded_at, state, armed, ... } }
 * }
 */

const fs = require("node:fs");
const path = require("node:path");

const SCHEMA = 1;
const STATE_PENDING = "pending";
const STATE_DELETED = "deleted";
const STATE_ABSENT = "absent";
const STATE_UNRESOLVED = "unresolved";
const STATE_FAILED = "failed";
const TERMINAL_STATES = new Set([STATE_DELETED, STATE_ABSENT, STATE_UNRESOLVED, STATE_FAILED]);
const DEFAULT_RETENTION_DAYS = 90;
const DEFAULT_MAX_ENTRIES = 500;
const MAX_ENTRIES_CAP = 20000;

function intOr(value, fallback) {
  const parsed = parseInt(value, 10);
  return Number.isFinite(parsed) ? parsed : fallback;
}

function str(value) {
  return value == null ? "" : String(value);
}

class DeleteIntentLedger {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "strm_delete_intents.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._retentionDays = intOr(opts.retentionDays, DEFAULT_RETENTION_DAYS);
    this._maxEntries = Math.min(MAX_ENTRIES_CAP, intOr(opts.maxEntries, DEFAULT_MAX_ENTRIES));
    this._data = null;
    this._loadError = "";
    this._writeError = "";
  }

  // ── 持久化 ──

  _blank() {
    return { schema: SCHEMA, updated_at: 0, baseline_at: 0, entries: {} };
  }

  _load() {
    if (this._data) return this._data;
    this._data = this._blank();
    this._loadError = "";
    if (!this._file) return this._data;
    let raw = "";
    try {
      raw = fs.readFileSync(this._file, "utf8");
    } catch (err) {
      if (err && err.code !== "ENOENT") this._loadError = str(err.message);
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
          baseline_at: intOr(parsed.baseline_at, 0),
          entries,
        };
      }
    } catch (err) {
      // 文件损坏：不静默清空（用户证据不能丢），改名留档后从空台账继续。
      this._loadError = str(err.message);
      try {
        fs.renameSync(this._file, `${this._file}.corrupt-${this._now()}`);
      } catch { /* 改名失败也继续，下次写入覆盖 */ }
    }
    return this._data;
  }

  /** 原子落盘。失败抛错 —— 调用方据此拒绝后续清理（P0-1 的核心约束）。 */
  _save() {
    if (!this._file) return true;
    const data = this._load();
    data.schema = SCHEMA;
    data.updated_at = this._now();
    const tmp = `${this._file}.${process.pid}.tmp`;
    try {
      fs.writeFileSync(tmp, JSON.stringify(data));
      fs.renameSync(tmp, this._file);
      this._writeError = "";
      return true;
    } catch (err) {
      this._writeError = str(err.message);
      try { fs.unlinkSync(tmp); } catch { /* 忽略 */ }
      throw new Error(`删除记录写入失败：${this._writeError}`);
    }
  }

  // ── 读 ──

  static key(filePath) {
    const text = str(filePath).trim();
    if (!text) return "";
    try { return path.resolve(text); } catch { return text; }
  }

  get(filePath) {
    const key = DeleteIntentLedger.key(filePath);
    if (!key) return null;
    const entry = this._load().entries[key];
    return entry && typeof entry === "object" ? entry : null;
  }

  /** 是否应一票否决「重建投影」。除 deleted 外，任何状态的意图都算：用户删过就是删过。
   *  例外：state=deleted 表示网盘媒体已确认删除并落账，同步的网盘清单里不会再有它，
   *  继续拦只会让台账永久污染重建（1.7.6 修确认队列断层时放开）。
   *  pending / absent / unresolved / failed 仍然一票否决。 */
  blocking(filePath) {
    const entry = this.get(filePath);
    if (!entry) return false;
    return entry.state !== STATE_DELETED;
  }

  list(filter) {
    const opts = filter || {};
    const entries = Object.values(this._load().entries).filter((entry) => {
      if (!entry || typeof entry !== "object") return false;
      if (opts.state && entry.state !== opts.state) return false;
      if (opts.source && entry.source !== opts.source) return false;
      return true;
    });
    entries.sort((a, b) => intOr(b.recorded_at, 0) - intOr(a.recorded_at, 0));
    return opts.limit ? entries.slice(0, Math.max(0, opts.limit)) : entries;
  }

  baselineAt() {
    return intOr(this._load().baseline_at, 0);
  }

  stats() {
    const entries = Object.values(this._load().entries);
    const byState = { pending: 0, deleted: 0, absent: 0, unresolved: 0, failed: 0 };
    let lastAt = 0;
    let unresolved = 0;
    for (const entry of entries) {
      if (!entry || typeof entry !== "object") continue;
      const state = TERMINAL_STATES.has(entry.state) || entry.state === STATE_PENDING
        ? entry.state
        : STATE_PENDING;
      byState[state] = (byState[state] || 0) + 1;
      lastAt = Math.max(lastAt, intOr(entry.recorded_at, 0));
      if (state === STATE_UNRESOLVED) unresolved += 1;
    }
    return {
      total: entries.length,
      by_state: byState,
      unresolved,
      last_recorded_at: lastAt,
      baseline_at: this.baselineAt(),
      retention_days: this._retentionDays,
      max_entries: this._maxEntries,
      load_error: this._loadError,
      write_error: this._writeError,
    };
  }

  // ── 写 ──

  /** 记录一条删除意图（幂等，先落盘后返回）。
   *  已存在且为终态 → 视为「又删了一次」，重置为 pending 并刷新 recorded_at。
   *  返回 { entry, created }；写盘失败抛错。 */
  record(filePath, payload, options) {
    const key = DeleteIntentLedger.key(filePath);
    if (!key) throw new Error("删除意图缺少路径");
    const opts = options || {};
    const data = this._load();
    const now = this._now();
    const previous = data.entries[key];
    const base = {
      path: key,
      mapping_id: str(payload && payload.mapping_id),
      mapping_name: str(payload && payload.mapping_name),
      name: str(payload && payload.name),
      pickcode: str(payload && payload.pickcode),
      cloud_dir: str(payload && payload.cloud_dir),
      cloud_path: str(payload && payload.cloud_path),
      source_cid: str(payload && payload.source_cid),
      target_dir: str(payload && payload.target_dir),
    };
    let entry;
    let created = false;
    if (previous && typeof previous === "object") {
      entry = previous;
      const terminal = TERMINAL_STATES.has(entry.state);
      // 坐标以本次为准，但要保留历史非空值（本次可能来自 .strm 内容解析，字段更少）。
      for (const [field, value] of Object.entries(base)) {
        if (value) entry[field] = value;
        else if (!entry[field]) entry[field] = value;
      }
      if (terminal) {
        entry.state = STATE_PENDING;
        entry.attempts = 0;
        entry.last_error = "";
        entry.outcome_at = 0;
        entry.recorded_at = now;
        created = true;
      } else {
        entry.state = entry.state || STATE_PENDING;
        entry.recorded_at = intOr(entry.recorded_at, now);
      }
      entry.updated_at = now;
    } else {
      entry = Object.assign(base, {
        recorded_at: now,
        updated_at: now,
        first_seen_missing_at: now,
        source: str(opts.source) || "sync",
        state: STATE_PENDING,
        armed: false,
        attempts: 0,
        last_error: "",
        outcome_at: 0,
        reset_epoch: intOr(data.baseline_at, 0),
      });
      data.entries[key] = entry;
      created = true;
    }
    if (opts.source) entry.source = str(opts.source);
    entry.armed = false;  // P0 阶段恒 false：只记录，绝不执行
    this._save();
    this._pruneInMemory();
    return { entry, created };
  }

  /** 更新状态并落盘。返回是否成功（失败不抛，仅返回 false —— 调用方必须据此放弃清理）。 */
  mark(filePath, state, extra) {
    const key = DeleteIntentLedger.key(filePath);
    if (!key) return false;
    const data = this._load();
    const entry = data.entries[key];
    if (!entry || typeof entry !== "object") return false;
    const next = str(state);
    if (next) entry.state = next;
    const patch = extra || {};
    if (patch.last_error != null) entry.last_error = str(patch.last_error).slice(0, 300);
    if (patch.attempts != null) entry.attempts = intOr(patch.attempts, entry.attempts || 0);
    if (patch.source) entry.source = str(patch.source);
    // 1.6.12：过期降级时保留原始信息（审计时要能看出"这条是被降级的，不是网盘真的不存在"）
    if (patch.expired_from_state != null) entry.expired_from_state = str(patch.expired_from_state);
    if (patch.expired_from_attempts != null) entry.expired_from_attempts = intOr(patch.expired_from_attempts, 0);
    if (TERMINAL_STATES.has(entry.state)) {
      entry.outcome_at = intOr(patch.outcome_at, this._now());
      entry.armed = false;
    }
    entry.updated_at = this._now();
    try {
      this._save();
    } catch (err) {
      return false;
    }
    this._pruneInMemory();
    return true;
  }

  /** 撤销意图（用户把 .strm 又放回来了）。落盘失败返回 false。 */
  revive(filePath) {
    const key = DeleteIntentLedger.key(filePath);
    if (!key) return true;
    const data = this._load();
    if (!Object.prototype.hasOwnProperty.call(data.entries, key)) return true;
    delete data.entries[key];
    try {
      this._save();
      return true;
    } catch (err) {
      return false;
    }
  }

  /** 重置基准（P0-0）：写入 baseline_at，并把「此前记录」的条目全部标记为不可执行。
   *  返回 { baseline_at, disarmed }。落盘失败抛错（调用方必须让开关启动失败，
   *  否则可能带着旧意图进入执行态）。 */
  resetBaseline(reason) {
    const data = this._load();
    const now = this._now();
    let disarmed = 0;
    for (const entry of Object.values(data.entries)) {
      if (!entry || typeof entry !== "object") continue;
      if (entry.armed !== false) {
        entry.armed = false;
        disarmed += 1;
      }
      entry.reset_epoch = now;
    }
    data.baseline_at = now;
    data.baseline_reason = str(reason) || "reset";
    this._save();
    this._pruneInMemory();
    return { baseline_at: now, disarmed };
  }

  /** 保留期裁剪（90 天 / 500 条，先到者）。只在内存+落盘做一次，返回淘汰条数。 */
  prune() {
    const removed = this._pruneInMemory();
    if (removed > 0) {
      try { this._save(); } catch { /* 裁剪失败不影响已完成的记录 */ }
    }
    return removed;
  }

  _pruneInMemory() {
    const data = this._load();
    const now = this._now();
    const cutoff = now - Math.max(1, this._retentionDays) * 24 * 3600 * 1000;
    let removed = 0;
    for (const [key, entry] of Object.entries(data.entries)) {
      if (!entry || typeof entry !== "object") {
        delete data.entries[key];
        removed += 1;
        continue;
      }
      if (TERMINAL_STATES.has(entry.state) && intOr(entry.outcome_at, 0) > 0 && intOr(entry.outcome_at, 0) < cutoff) {
        delete data.entries[key];
        removed += 1;
        continue;
      }
      // P115-2：试过但一直没结果的 pending 也不该无界增长——超过保留期、没 armed 的软过期删掉
      if (entry.state === STATE_PENDING && entry.armed !== true
        && intOr(entry.attempts, 0) > 0
        && intOr(entry.recorded_at, 0) > 0 && intOr(entry.recorded_at, 0) < cutoff) {
        delete data.entries[key];
        removed += 1;
      }
    }
    const keys = Object.keys(data.entries);
    if (keys.length > this._maxEntries) {
      const overflow = keys.length - this._maxEntries;
      const removable = keys
        .filter((key) => TERMINAL_STATES.has(data.entries[key] && data.entries[key].state))
        .sort((a, b) => intOr(data.entries[a].outcome_at, 0) - intOr(data.entries[b].outcome_at, 0));
      for (let i = 0; i < overflow && i < removable.length; i += 1) {
        delete data.entries[removable[i]];
        removed += 1;
      }
    }
    return removed;
  }
}

module.exports = {
  DeleteIntentLedger,
  STATE_PENDING,
  STATE_DELETED,
  STATE_ABSENT,
  STATE_UNRESOLVED,
  STATE_FAILED,
  TERMINAL_STATES,
  DEFAULT_RETENTION_DAYS,
  DEFAULT_MAX_ENTRIES,
};
