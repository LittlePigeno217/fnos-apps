"use strict";

/**
 * Emby 删除监测（快照对比）：
 * - 每 20 分钟拉一次全库条目（分页），只存 Id → Path 精简快照（emby_items_snapshot.json）；
 * - 与上次快照比对，消失的条目连续确认 3 轮后，投喂到「延迟删除清单」（24h 等待、只报不删）；
 * - 条目重新出现 → 撤销清单项。
 * API Key 来自 config.emby_api_key（store 已加密落盘），不写日志、不落明文文件。
 */

const fs = require("node:fs");
const path = require("node:path");
const http = require("node:http");

const DEFAULT_POLL_MIN = 20;
const CONFIRM_POLLS = 3;

function httpJson(baseUrl, apiKey, urlPath, timeoutMs) {
  return new Promise((resolve, reject) => {
    const u = new URL(urlPath, baseUrl);
    const req = http.request({
      hostname: u.hostname, port: u.port || 80, path: u.pathname + u.search, method: "GET",
      headers: { "X-Emby-Token": apiKey, Accept: "application/json" }, timeout: timeoutMs || 15000,
    }, (res) => {
      let b = "";
      res.on("data", (c) => { b += c; });
      res.on("end", () => {
        if (res.statusCode < 200 || res.statusCode >= 300) return reject(new Error("HTTP " + res.statusCode));
        try { resolve(JSON.parse(b)); } catch (e) { reject(new Error("响应不是 JSON")); }
      });
    });
    req.on("timeout", () => req.destroy(new Error("超时")));
    req.on("error", reject);
    req.end();
  });
}

class EmbyWatch {
  constructor(server) {
    this._server = server;
    this._dir = server.store.dir;
    this._snapPath = path.join(this._dir, "emby_items_snapshot.json");
    this._timer = null;
    this._ticking = false;
    this._snapshot = this._load();      // { at, items: { id: path } }
    this._missing = {};                 // id → { count, path }
    this._lastResult = "";
    this._lastTickAt = 0;
  }

  _load() {
    try {
      const o = JSON.parse(fs.readFileSync(this._snapPath, "utf8"));
      if (o && o.items && typeof o.items === "object") return o;
    } catch { /* 首次或损坏 */ }
    return { at: 0, items: {} };
  }
  _save(o) {
    try {
      const tmp = this._snapPath + ".tmp";
      fs.writeFileSync(tmp, JSON.stringify(o));
      fs.renameSync(tmp, this._snapPath);
    } catch { /* 落盘失败不影响下一轮 */ }
  }
  _cfg() {
    const c = this._server.store.getConfig() || {};
    return {
      url: String(c.emby_url || "http://127.0.0.1:8096").replace(/\/+$/, ""),
      key: String(c.emby_api_key || ""),
      minutes: Number(c.emby_poll_minutes) >= 1 ? Number(c.emby_poll_minutes) : DEFAULT_POLL_MIN,
    };
  }

  start() {
    if (this._timer) return;
    const cfg = this._cfg();
    this._timer = setInterval(() => { this.tick().catch(() => {}); }, cfg.minutes * 60000);
    if (this._timer.unref) this._timer.unref();
    setImmediate(() => { this.tick().catch(() => {}); });
  }
  stop() { if (this._timer) { clearInterval(this._timer); this._timer = null; } }

  async fetchAll(baseUrl, key) {
    const items = {};
    let start = 0;
    for (let page = 0; page < 200; page += 1) {
      const u = `/Items?Recursive=true&Fields=Path&Limit=500&StartIndex=${start}`;
      const d = await httpJson(baseUrl, key, u);
      const list = Array.isArray(d.Items) ? d.Items : [];
      for (const it of list) { if (it && it.Id != null) items[String(it.Id)] = String(it.Path || ""); }
      const total = Number(d.TotalRecordCount != null ? d.TotalRecordCount : 0);
      start += list.length;
      if (!list.length || (total && start >= total)) break;
    }
    return items;
  }

  async tick() {
    if (this._ticking) return;
    const cfg = this._cfg();
    if (!cfg.key) { this._lastResult = "未配置 Emby API Key"; return; }
    this._ticking = true;
    try {
      let items;
      try { items = await this.fetchAll(cfg.url, cfg.key); }
      catch (err) { this._lastResult = "拉取失败：" + (err && err.message ? err.message : err); return; }
      const prev = this._snapshot.items || {};
      const nowMissing = [];
      // 消失的条目：连续 3 轮确认
      const candidateIds = new Set([...Object.keys(prev), ...Object.keys(this._missing)]);
      for (const id of candidateIds) {
        if (Object.prototype.hasOwnProperty.call(items, id)) continue;
        const m = this._missing[id] || { count: 0, path: prev[id] || "" };
        m.count += 1; m.path = prev[id];
        this._missing[id] = m;
        if (m.count >= CONFIRM_POLLS) nowMissing.push({ id, path: m.path });
      }
      // 回来的条目：撤销
      const revived = [];
      for (const id of Object.keys(this._missing)) {
        if (Object.prototype.hasOwnProperty.call(items, id)) { revived.push(id); delete this._missing[id]; }
      }
      this._snapshot = { at: Date.now(), items };
      this._save(this._snapshot);
      this._lastTickAt = Date.now();
      this._lastResult = `条目 ${Object.keys(items).length}，新确认消失 ${nowMissing.length}，回来 ${revived.length}`;
      const q = this._server._mediaMissingQueue;
      if (q) {
        if (nowMissing.length) q.ingestEmby(nowMissing);
        if (revived.length) q.reviveEmby(revived);
      }
    } finally {
      this._ticking = false;
    }
  }

  status() {
    const cfg = this._cfg();
    return {
      configured: Boolean(cfg.key), url: cfg.url, poll_minutes: cfg.minutes,
      last_tick_at: this._lastTickAt ? new Date(this._lastTickAt).toISOString() : "",
      last_result: this._lastResult,
      snapshot_count: Object.keys((this._snapshot && this._snapshot.items) || {}).length,
      pending_confirm: Object.values(this._missing || {}).map((x) => ({ path: x.path, polls: x.count })),
    };
  }
}

module.exports = { EmbyWatch, CONFIRM_POLLS, DEFAULT_POLL_MIN, httpJson };
