"use strict";

/**
 * STRM 网盘目录状态（P2，按 generated/incremental-sync-design.md）。
 *
 * 每个「网盘目录」记三样：uet（115 的最后修改时间，实测新增/删除会变、改名不变）、
 * 直接子项数、以及一份「子项清单指纹」（名字+大小+uet 的哈希）。
 *
 * 用法：
 *  - 收敛：子目录 uet 与上次相同、且没到深扫周期 → 不下钻（整支跳过，已生成的 .strm 保持不动）；
 *  - 交叉校验：真的下钻时，算一次指纹，uet 说没变但指纹变了 → 按「变了」处理（抓改名）；
 *  - 兜底：超过 wheelMs（默认 24h）一律下钻一次，防止 uet 失灵导致永久漏扫。
 *
 * 只读写自有 JSON，不碰网盘、不删任何文件。
 */

const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

const SCHEMA = 1;
const DEFAULT_WHEEL_MS = 24 * 3600 * 1000;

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

/** 子项清单指纹：名字 + 大小 + uet，顺序固定（排序后拼接），不看 cid。 */
function fingerprintOf(items, nameOf, sizeOf, timeOf) {
  const rows = (items || []).map((it) => `${nameOf(it)}\u0000${sizeOf(it)}\u0000${timeOf(it)}`);
  rows.sort();
  return "sha1:" + crypto.createHash("sha1").update(rows.join("\u0001")).digest("hex");
}

class StrmDirState {
  constructor(options) {
    const opts = options || {};
    this._dir = opts.dataDir || null;
    this._file = this._dir ? path.join(this._dir, "strm_dir_state.json") : null;
    this._now = typeof opts.now === "function" ? opts.now : () => Date.now();
    // wheelMs 支持数字或函数（配置热改后不用重建实例）
    this._wheelOpt = opts.wheelMs;
    this._wheelMs = Math.max(60 * 1000, Number(opts.wheelMs) || DEFAULT_WHEEL_MS);
    this._data = null;
    this._saveTimer = null;
  }

  _load() {
    if (this._data) return this._data;
    const raw = readJson(this._file, {});
    this._data = {
      schema: SCHEMA,
      updated_at: Number(raw.updated_at) || 0,
      last_full_at: Number(raw.last_full_at) || 0,
      mappings: {},
    };
    const mappings = raw.mappings && typeof raw.mappings === "object" ? raw.mappings : {};
    for (const [mid, s] of Object.entries(mappings)) {
      if (!s || typeof s !== "object") continue;
      this._data.mappings[mid] = Object.assign({}, s);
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

  _saveSoon() {
    if (this._saveTimer) return;
    this._saveTimer = setTimeout(() => {
      this._saveTimer = null;
      this._save();
    }, 300);
    if (this._saveTimer && typeof this._saveTimer.unref === "function") this._saveTimer.unref();
  }

  _wheel() {
    if (typeof this._wheelOpt === "function") {
      try {
        const v = Number(this._wheelOpt());
        if (Number.isFinite(v) && v >= 60 * 1000) return v;
      } catch (err) { /* 回落到默认 */ }
      return DEFAULT_WHEEL_MS;
    }
    return this._wheelMs;
  }

  /** 是否要下钻：没记录 / uet 变了 / 子项数变了 / 到深扫周期 / 强制全量。 */
  shouldEnter(mappingId, dirKey, uet, childCount, force) {
    if (force) return true;
    const d = this._load();
    const map = d.mappings[String(mappingId)] || {};
    const prev = map[String(dirKey)];
    if (!prev) return true;
    if (Number(prev.uet) !== Number(uet)) return true;
    if (childCount != null && Number(prev.childCount) !== Number(childCount)) return true;
    if (this._now() - (Number(prev.scannedAt) || 0) > this._wheel()) return true;
    return false;
  }

  remember(mappingId, dirKey, info) {
    const d = this._load();
    const mid = String(mappingId);
    if (!d.mappings[mid]) d.mappings[mid] = {};
    d.mappings[mid][String(dirKey)] = {
      uet: Number(info && info.uet) || 0,
      childCount: Number(info && info.childCount) || 0,
      fingerprint: String((info && info.fingerprint) || ""),
      scannedAt: this._now(),
    };
    this._saveSoon();
  }

  /** 上一轮记下的指纹（用于交叉校验：uet 没变但指纹变了 = 改名）。 */
  fingerprintOfPrev(mappingId, dirKey) {
    const d = this._load();
    const map = d.mappings[String(mappingId)] || {};
    const prev = map[String(dirKey)];
    return prev ? String(prev.fingerprint || "") : "";
  }

  markFull(ts) {
    const d = this._load();
    d.last_full_at = Number(ts) || this._now();
    this._saveSoon();
  }

  lastFullAt() {
    return Number(this._load().last_full_at) || 0;
  }

  stats(mappingId) {
    const d = this._load();
    const map = d.mappings[String(mappingId)] || {};
    return { dirs: Object.keys(map).length, lastFullAt: Number(d.last_full_at) || 0 };
  }

  flush() {
    if (this._saveTimer) {
      clearTimeout(this._saveTimer);
      this._saveTimer = null;
    }
    return this._save();
  }
}

module.exports = { StrmDirState, fingerprintOf, DEFAULT_WHEEL_MS };
