/**
 * 签到账本（checkin_ledger.ndjson）
 *
 * 为什么单独存：签到一天最多 1～2 条，而 records.ndjson 是高频表（上传/同步每天几十条，
 * 2000 条环形压实后只留 3～4 天）。签到要看跨周/跨月趋势，不能躺在那张会被压实的表里。
 *
 * 约束：
 *   - 只追加，不改写历史行；压实只按「最多 max 条」截尾，默认 5000（约数年）。
 *   - 迁移幂等：以记录 id 去重，重复执行不会写出重复行。
 *   - 任何读失败都不抛给调用方：返回空列表 / 0，签到本身不受影响。
 */
"use strict";

const fs = require("fs");
const path = require("path");

const FILE_NAME = "checkin_ledger.ndjson";
const DEFAULT_MAX = 5000;

function keyOf(rec) {
  if (!rec) return "";
  if (rec.originId) return "o:" + String(rec.originId);
  return "i:" + String(rec.id || "");
}

function isCheckin(rec) {
  if (!rec || typeof rec !== "object") return false;
  if (String(rec.source || "").toUpperCase() !== "CHECKIN") return false;
  // 只要签到结果事件；签到过程中打的过程日志（SYSTEM_CONSOLE）不进账本
  return String(rec.event || "").toUpperCase() === "CHECKIN_DONE";
}

class CheckinLedger {
  constructor(opts) {
    const o = opts || {};
    this.dir = o.dir || "";
    this.file = o.file || path.join(this.dir, FILE_NAME);
    this.max = Number(o.max) > 0 ? Number(o.max) : DEFAULT_MAX;
    this._ids = null;
    this.lastError = null;
  }

  /** 读取全部记录（解析失败的行跳过，不抛）。 */
  readAll() {
    let text = "";
    try {
      if (!fs.existsSync(this.file)) return [];
      text = fs.readFileSync(this.file, "utf8");
    } catch (err) {
      this.lastError = String((err && err.message) || err);
      return [];
    }
    const out = [];
    for (const line of text.split("\n")) {
      const s = line.trim();
      if (!s) continue;
      try {
        const rec = JSON.parse(s);
        if (rec && typeof rec === "object") out.push(rec);
      } catch {
        /* 坏行跳过：账本宁可少一条，也不能整份读不出来 */
      }
    }
    return out;
  }

  ids() {
    if (!this._ids) {
      this._ids = new Set();
      for (const rec of this.readAll()) {
        const k = keyOf(rec);
        if (k) this._ids.add(k);
      }
    }
    return this._ids;
  }

  /** 追加一条；已存在同 id 返回 false（幂等）。 */
  append(rec) {
    const key = keyOf(rec);
    if (!isCheckin(rec) || !key) return false;
    if (this.ids().has(key)) return false;
    let line;
    try {
      line = JSON.stringify(rec);
    } catch (err) {
      this.lastError = String((err && err.message) || err);
      return false;
    }
    try {
      fs.mkdirSync(this.dir,{  recursive: true });
      fs.appendFileSync(this.file, line + "\n", "utf8");
      this._ids.add(key);
      this._compactIfNeeded();
      return true;
    } catch (err) {
      this.lastError = String((err && err.message) || err);
      return false;
    }
  }

  /** 超过上限时保留最新 max 条（原子替换）。 */
  _compactIfNeeded() {
    const all = this.readAll();
    if (all.length <= this.max) return false;
    const keep = all.slice(all.length - this.max);
    const tmp = this.file + ".tmp";
    try {
      fs.writeFileSync(tmp, keep.map((r) => JSON.stringify(r)).join("\n") + "\n", "utf8");
      fs.renameSync(tmp, this.file);
      this._ids = new Set(keep.map((r) => keyOf(r)));
      return true;
    } catch (err) {
      this.lastError = String((err && err.message) || err);
      try {
        fs.unlinkSync(tmp);
      } catch {
        /* 忽略 */
      }
      return false;
    }
  }

  /**
   * 从统一记录表迁入既有签到记录（幂等）。
   * @param{ string} recordsPath records.ndjson 路径
   * @returns{{ migrated:number, seen:number, skipped:boolean, reason?:string}}
   */
  migrateFromRecords(recordsPath) {
    const src = recordsPath || path.join(this.dir, "records.ndjson");
    let text = "";
    try {
      if (!fs.existsSync(src)) return{  migrated: 0, seen: 0, skipped: true, reason: "no_records" };
      text = fs.readFileSync(src, "utf8");
    } catch (err) {
      return{  migrated: 0, seen: 0, skipped: true, reason: String((err && err.message) || err) };
    }
    let seen = 0;
    let migrated = 0;
    for (const line of text.split("\n")) {
      const s = line.trim();
      if (!s) continue;
      let rec;
      try {
        rec = JSON.parse(s);
      } catch {
        continue;
      }
      if (!isCheckin(rec)) continue;
      seen += 1;
      if (this.append(rec)) migrated += 1;
    }
    this.prune();
    return{  migrated, seen, skipped: false };
  }

  /** 剔除不合格行（历史版本写进来的过程日志），失败不影响主流程。 */
  prune() {
    const all = this.readAll();
    const keep = all.filter((r) => isCheckin(r));
    if (keep.length === all.length) return 0;
    const tmp = this.file + ".tmp";
    try {
      fs.writeFileSync(tmp, keep.map((r) => JSON.stringify(r)).join("\n") + (keep.length ? "\n" : ""), "utf8");
      fs.renameSync(tmp, this.file);
      this._ids = new Set(keep.map((r) => keyOf(r)));
      return all.length - keep.length;
    } catch (err) {
      this.lastError = String((err && err.message) || err);
      return 0;
    }
  }

  /** 最新在前。 */
  items() {
    return this.readAll().sort((a, b) => (Date.parse(b && b.ts) || 0) - (Date.parse(a && a.ts) || 0));
  }

  size() {
    try {
      return this.readAll().length;
    } catch {
      return 0;
    }
  }
}

module.exports ={  CheckinLedger, FILE_NAME, DEFAULT_MAX, isCheckin };
