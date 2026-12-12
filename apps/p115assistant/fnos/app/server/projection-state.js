"use strict";

/**
 * 投影状态表（reverse-delete-redesign.md 第 2.2/2.3 节）。
 *
 * 第一期只做「双写 + 对比」：老的五处数据（删除意图台账 / 墓碑 / 抑制清单 /
 * 待重建标记 / 待确认队列）照旧读写，新表在旁边同步写一份，并提供一个只读对比接口。
 * 不改变任何判定逻辑，界面也不动。
 *
 * 状态机：live | missing | held | deleted | failed
 *   - live     本地 .strm 在
 *   - missing  本地没了，等处理
 *   - held     暂不处理（用户保留 / 证据不足 / 查重产物 / 待重建）
 *   - deleted  已删网盘（阻止重建，即原「删除意图一票否决」）
 *   - failed   删除失败
 */

const fs = require("node:fs");
const path = require("node:path");

const SCHEMA = 2;
const STATES = ["live", "missing", "held", "deleted", "failed"];
const DEFAULT_RETENTION_DAYS = 90;
const MAX_ENTRIES = 20000;

function atomicWrite(file, text) {
  const tmp = `${file}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, text);
  fs.renameSync(tmp, file);
}

class ProjectionState {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "projection_state.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    this._retentionDays = Math.max(1, Number(opts.retentionDays) || DEFAULT_RETENTION_DAYS);
    this._data = null;
    this._saveTimer = null;
    this._saveError = "";
    this._writes = 0;
  }

  _load() {
    if (this._data) return this._data;
    let raw = null;
    try {
      raw = JSON.parse(fs.readFileSync(this._file, "utf8"));
    } catch (err) {
      if (err && err.code !== "ENOENT") this._saveError = String(err.message || err);
      raw = null;
    }
    const base = {
      schema: SCHEMA,
      updated_at: 0,
      zero_diff_since: 0,
      backfilled_at: 0,
      entries: {},
    };
    if (raw && typeof raw === "object") {
      base.updated_at = Number(raw.updated_at) || 0;
      base.zero_diff_since = Number(raw.zero_diff_since) || 0;
      base.backfilled_at = Number(raw.backfilled_at) || 0;
      const entries = raw.entries && typeof raw.entries === "object" ? raw.entries : {};
      for (const [p, e] of Object.entries(entries)) {
        if (!e || typeof e !== "object") continue;
        const state = String(e.state || "");
        if (!STATES.includes(state)) continue;
        base.entries[p] = {
          state,
          identity: e.identity && typeof e.identity === "object" ? Object.assign({}, e.identity) : {},
          reason: String(e.reason || ""),
          evidence: e.evidence && typeof e.evidence === "object" ? Object.assign({}, e.evidence) : {},
          first_missing_at: Number(e.first_missing_at) || 0,
          updated_at: Number(e.updated_at) || 0,
          attempts: Number(e.attempts) || 0,
          hold_until: Number(e.hold_until) || 0,
        };
      }
    }
    this._data = base;
    return this._data;
  }

  _save() {
    if (!this._file) return false;
    try {
      const d = this._load();
      d.updated_at = this._now();
      // 按保留天数淘汰（live 之外、且很久没更新的条目）
      const cutoff = this._now() - this._retentionDays * 24 * 3600 * 1000;
      const keys = Object.keys(d.entries);
      if (keys.length > MAX_ENTRIES || keys.length > 0) {
        for (const p of keys) {
          const e = d.entries[p];
          if (!e) continue;
          if (e.state === "live" && Number(e.updated_at) < cutoff - 7 * 24 * 3600 * 1000) delete d.entries[p];
          else if (e.state !== "live" && e.state !== "missing" && Number(e.updated_at) < cutoff) delete d.entries[p];
        }
      }
      atomicWrite(this._file, JSON.stringify(d));
      this._saveError = "";
      this._writes += 1;
      return true;
    } catch (err) {
      this._saveError = String(err && err.message || err);
      return false;
    }
  }

  _saveSoon() {
    if (this._saveTimer) return;
    this._saveTimer = setTimeout(() => {
      this._saveTimer = null;
      this._save();
    }, 200);
    if (this._saveTimer && typeof this._saveTimer.unref === "function") this._saveTimer.unref();
  }

  get(filePath) {
    const d = this._load();
    return d.entries[String(filePath || "")] || null;
  }

  /**
   * 写一条状态。identity/reason 只补不清（传 undefined 表示保持原值）。
   * 返回是否成功（不抛异常）。
   */
  set(filePath, state, patch) {
    const key = String(filePath || "");
    if (!key) return false;
    if (!STATES.includes(String(state))) return false;
    const d = this._load();
    const prev = d.entries[key] || {
      state: "live",
      identity: {},
      reason: "",
      evidence: {},
      first_missing_at: 0,
      updated_at: 0,
      attempts: 0,
      hold_until: 0,
    };
    const p = patch || {};
    const next = {
      state: String(state),
      identity: Object.assign({}, prev.identity, p.identity || {}),
      reason: p.reason != null ? String(p.reason) : prev.reason,
      evidence: Object.assign({}, prev.evidence, p.evidence || {}),
      first_missing_at: prev.first_missing_at,
      updated_at: this._now(),
      attempts: p.attempts != null ? Number(p.attempts) || 0 : prev.attempts,
      hold_until: p.hold_until != null ? Number(p.hold_until) || 0 : prev.hold_until,
    };
    if (state === "missing" && !next.first_missing_at) next.first_missing_at = this._now();
    if (state === "live") {
      next.first_missing_at = 0;
      next.hold_until = 0;
      next.attempts = 0;
    }
    d.entries[key] = next;
    this._saveSoon();
    return true;
  }

  remove(filePath) {
    const d = this._load();
    const key = String(filePath || "");
    if (!d.entries[key]) return false;
    delete d.entries[key];
    this._saveSoon();
    return true;
  }

  /** 只读：是否已经从老数据做过一次性回填。 */
  backfilledAt() {
    return Number(this._load().backfilled_at) || 0;
  }

  markBackfilled(ts) {
    const d = this._load();
    d.backfilled_at = Number(ts) || this._now();
    this._saveSoon();
  }

  list(state) {
    const d = this._load();
    const out = [];
    for (const [p, e] of Object.entries(d.entries)) {
      if (state && e.state !== state) continue;
      out.push(Object.assign({ path: p }, e));
    }
    return out;
  }

  stats() {
    const d = this._load();
    const by = { live: 0, missing: 0, held: 0, deleted: 0, failed: 0 };
    for (const e of Object.values(d.entries)) by[e.state] = (by[e.state] || 0) + 1;
    return {
      total: Object.keys(d.entries).length,
      by,
      zero_diff_since: Number(d.zero_diff_since) || 0,
      last_compared_at: Number(d.last_compared_at) || 0,
      saveError: this._saveError,
      writes: this._writes,
    };
  }

  /** 记录最近一次自动对比时间（判据「最近 24 小时比对过」靠它）。 */
  noteCompared(ts) {
    const d = this._load();
    d.last_compared_at = Number(ts) || this._now();
    this._saveSoon();
  }

  lastComparedAt() {
    return Number(this._load().last_compared_at) || 0;
  }

  /** 对比结果为零时记下「从什么时候开始一直零」；不为零就清零。 */
  noteDiffCount(n) {
    const d = this._load();
    if (Number(n) === 0) {
      if (!d.zero_diff_since) {
        d.zero_diff_since = this._now();
        this._saveSoon();
      }
    } else if (d.zero_diff_since) {
      d.zero_diff_since = 0;
      this._saveSoon();
    }
  }

  flush() {
    if (this._saveTimer) {
      clearTimeout(this._saveTimer);
      this._saveTimer = null;
    }
    return this._save();
  }
}

module.exports = { ProjectionState, STATES, SCHEMA, DEFAULT_RETENTION_DAYS };
