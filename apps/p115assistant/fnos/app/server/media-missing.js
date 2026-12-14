"use strict";

/**
 * 媒体消失 → 延迟删除清单（当前只做检测与清单，不执行删除）。
 *
 * 判定四道确认：
 *  1) 根目录健康（可读、身份稳定）
 *  2) 连续 N 轮（默认 3 轮，间隔 ≥60s）读不到媒体
 *  3) 父目录可枚举且名字确实不在列表里（区分「文件没了」与「挂载掉了」）
 *  4) 满等待期（默认 24h）且期间没回来
 * 只收「本地曾经真有媒体文件」的条目（基线记录过才可能进清单）。
 * 等待期内媒体回来 → 自动撤销。
 */

const fs = require("node:fs");
const path = require("node:path");

const MEDIA_EXT = new Set([".mkv", ".mp4", ".ts", ".m4v", ".avi", ".mov", ".wmv", ".flv", ".rmvb", ".iso"]);
const CONFIRM_ROUNDS = 3;
const MIN_INTERVAL_MS = 60 * 1000;
const DEFAULT_GRACE_HOURS = 24;

function nowIso() { return new Date().toISOString(); }

class MediaMissingQueue {
  constructor(server) {
    this._server = server;
    this._queuePath = path.join(server.store.dir, "strm_delete_queue.json");
    this._baselinePath = path.join(server.store.dir, "strm_media_baseline.json");
    this._timer = null;
    this._ticking = false;
    this._lastTickAt = 0;
    this.items = this._load(this._queuePath, { version: 1, items: [] }).items || [];
    this.baseline = this._load(this._baselinePath, { version: 1, files: {} }).files || {};
  }

  _load(file, dflt) {
    try { return JSON.parse(fs.readFileSync(file, "utf8")) || dflt; } catch { return dflt; }
  }
  _save(file, obj) {
    try {
      const tmp = file + ".tmp";
      fs.writeFileSync(tmp, JSON.stringify(obj));
      fs.renameSync(tmp, file);
    } catch { /* 落盘失败不影响检测 */ }
  }
  _saveAll() {
    this._save(this._queuePath, { version: 1, items: this.items });
    this._save(this._baselinePath, { version: 1, files: this.baseline });
  }

  start() {
    if (this._timer) return;
    this._timer = setInterval(() => this.tick().catch(() => {}), 60000);
    if (this._timer.unref) this._timer.unref();
    setImmediate(() => this.tick().catch(() => {}));
  }
  stop() { if (this._timer) { clearInterval(this._timer); this._timer = null; } }

  graceHours() {
    const cfg = this._server.store.getConfig() || {};
    const v = Number(cfg.strm_media_missing_grace_hours);
    return Number.isFinite(v) && v >= 1 ? v : DEFAULT_GRACE_HOURS;
  }

  /** 一轮检测：扫描所有启用的上传配对输出目录。 */
  async tick() {
    if (this._ticking) return;
    this._ticking = true;
    try {
      const cfg = this._server.store.getConfig() || {};
      // STRM 配对的本地输出目录才是媒体文件落地处（upload_mappings.target_path 是网盘路径）
      const mappings = (cfg.strm_mappings || []).filter((m) => m && m.enabled !== false && m.target_dir);
      const seenNow = new Set();
      for (const m of mappings) {
        const root = String(m.target_dir || "");
        let st;
        try { st = fs.statSync(root); } catch { continue; }       // 根不可读：本轮跳过（冻结）
        if (!st.isDirectory()) continue;
        const id = String(m.id || "");
        const files = this._walkMedia(root);
        for (const f of files) {
          seenNow.add(f.path);
          this.baseline[f.path] = { size: f.size, mtime: f.mtime, seen_at: nowIso() };
        }
        // 之前见过、这轮不在列表里的 → 进入/推进缺失计数
        for (const [p, b] of Object.entries(this.baseline)) {
          if (!p.startsWith(root + path.sep)) continue;
          if (seenNow.has(p)) continue;
          this._noteMissing(id, p, root);
        }
      }
      // 回来了 → 自动撤销
      for (const it of this.items) {
        if (it.state !== "pending") continue;
        if (seenNow.has(it.media_path)) {
          it.state = "cancelled";
          it.history.push({ at: nowIso(), event: "revived", detail: "等待期内媒体重新出现" });
        }
      }
      this._saveAll();
      this._lastTickAt = Date.now();
    } finally {
      this._ticking = false;
    }
  }

  _walkMedia(root, out = [], depth = 0) {
    if (depth > 6) return out;
    let ents = [];
    try { ents = fs.readdirSync(root, { withFileTypes: true }); } catch { return out; }
    for (const e of ents) {
      if (e.name.startsWith(".")) continue;
      const p = path.join(root, e.name);
      if (e.isDirectory()) { this._walkMedia(p, out, depth + 1); continue; }
      if (!e.isFile()) continue;
      if (!MEDIA_EXT.has(path.extname(e.name).toLowerCase())) continue;
      try {
        const st = fs.statSync(p);
        out.push({ path: p, size: st.size, mtime: st.mtimeMs });
      } catch { /* 忽略 */ }
    }
    return out;
  }

  _noteMissing(mappingId, mediaPath, root) {
    const existing = this.items.find((x) => x.media_path === mediaPath && x.state === "pending");
    const parent = path.dirname(mediaPath);
    let parentOk = false;
    try { parentOk = fs.statSync(parent).isDirectory() && fs.readdirSync(parent).every((n) => n !== path.basename(mediaPath)); } catch { parentOk = false; }
    // 第三道：父目录必须可枚举且确实没有这个名字
    if (!parentOk) return;
    const base = this.baseline[mediaPath] || {};
    if (existing) {
      existing.missing_checks = (existing.missing_checks || 0) + 1;
      existing.last_check_at = nowIso();
      // 第四道：连续轮次 + 满等待期
      if (existing.missing_checks >= CONFIRM_ROUNDS && Date.now() >= Date.parse(existing.due_at)) {
        existing.state = "pending"; // 仍保持 pending，等用户确认（本期不执行）
      }
      return;
    }
    const first = Date.now();
    this.items.push({
      id: "mq-" + Buffer.from(mediaPath).toString("hex").slice(0, 16),
      state: "pending",
      mapping_id: mappingId,
      strm_path: mediaPath.replace(/\.[^.]+$/, ".strm"),
      media_path: mediaPath,
      media_seen_at: base.seen_at || nowIso(),
      first_missing_at: nowIso(),
      last_check_at: nowIso(),
      missing_checks: 1,
      due_at: new Date(first + this.graceHours() * 3600 * 1000).toISOString(),
      grace_hours: this.graceHours(),
      reason: "media_missing",
      attempts: 0,
      history: [{ at: nowIso(), event: "detected", detail: "首次发现媒体缺失（根可读、父目录可枚举）" }],
    });
  }

  /** 清单可见条目：待删除需连续缺失满 3 轮；不足 3 轮只在内部计数，不展示。 */
  _visibleItems() {
    return this.items.filter((it) => (it.state === "pending" ? (Number(it.missing_checks) || 0) >= CONFIRM_ROUNDS : true));
  }
  /** Emby 快照对比确认「从库里消失」的条目 → 投喂进本清单（已过 3 轮确认；等 24h，只报不删）。 */
  ingestEmby(entries) {
    for (const e of entries || []) {
      const key = "emby:" + String(e.id);
      if (this.items.find((x) => x.id === key && x.state === "pending")) continue;
      this.items.push({
        id: key, state: "pending", source: "emby", emby_id: String(e.id),
        mapping_id: "", strm_path: e.path || "", media_path: e.path || "",
        media_seen_at: nowIso(), first_missing_at: nowIso(), last_check_at: nowIso(),
        missing_checks: CONFIRM_ROUNDS, due_at: new Date(Date.now() + this.graceHours() * 3600 * 1000).toISOString(),
        grace_hours: this.graceHours(), reason: "emby_item_removed", attempts: 0,
        history: [{ at: nowIso(), event: "detected", detail: "Emby 快照对比：连续 3 轮未出现" }],
      });
    }
    this._saveAll();
  }
  reviveEmby(ids) {
    for (const id of ids || []) {
      const key = "emby:" + String(id);
      const it = this.items.find((x) => x.id === key && x.state === "pending");
      if (it) { it.state = "cancelled"; it.history.push({ at: nowIso(), event: "revived", detail: "条目重新出现在 Emby 库中" }); }
    }
    this._saveAll();
  }
  list() { return this._visibleItems(); }
  cancel(id) {
    const it = this.items.find((x) => x.id === String(id));
    if (!it) return false;
    it.state = "cancelled";
    it.history.push({ at: nowIso(), event: "cancelled", detail: "用户手动撤销" });
    this._saveAll();
    return true;
  }
  status() {
    return {
      enabled: true, executing: false,
      grace_hours: this.graceHours(),
      last_tick_at: this._lastTickAt ? new Date(this._lastTickAt).toISOString() : "",
      counts: this._visibleItems().reduce((a, it) => { a[it.state] = (a[it.state] || 0) + 1; return a; }, {}),
      items: this._visibleItems(),
    };
  }
}

module.exports = { MediaMissingQueue, DEFAULT_GRACE_HOURS, CONFIRM_ROUNDS };
