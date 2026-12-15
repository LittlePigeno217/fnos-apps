"use strict";

/**
 * 清理查重历史：只清 dup_report.json + dup_audit.ndjson；
 * 抑制清单 / 上传台账 / 意图台账 / 墓碑 / 重传记录 必须一字节不变。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

function build() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b50-"));
  const store = new Store(dir);
  const server = new Server(store);
  server.recordLog = () => {};
  fs.writeFileSync(path.join(dir, "dup_report.json"), JSON.stringify({
    schemaVersion: 2, scannedAt: "2026-12-11T16:15:12.391Z", ledgerMtime: 1, scannedFiles: 2,
    orphanLedger: 0, orphanOther: 0,
    groups: [{ key: "a", files: [{ path: "/a" }, { path: "/b" }] }, { key: "b", files: [{ path: "/c" }] }],
  }, null, 2));
  fs.writeFileSync(path.join(dir, "dup_audit.ndjson"), '{"a":1}\n{"a":2}\n{"a":3}\n');
  fs.writeFileSync(path.join(dir, "strm_projection_suppress.json"), JSON.stringify({ entries: { p1: {}, p2: {}, p3: {} } }));
  fs.writeFileSync(path.join(dir, "p115assistant_upload_records.json"), JSON.stringify({ "/x.mkv": { size: 1 } }));
  fs.writeFileSync(path.join(dir, "strm_delete_intents.json"), JSON.stringify({ entries: { k: {} } }));
  fs.writeFileSync(path.join(dir, "strm_delete_tombstones.json"), JSON.stringify({ entries: { t: {} } }));
  fs.writeFileSync(path.join(dir, "retransfer_journal.json"), JSON.stringify({ entries: { j: {} } }));
  return { dir, server };
}

test("预览：报出要清的组/文件/审计条数与抑制清单条数", () => {
  const { dir, server } = build();
  const r = server.dupClearPreview();
  assert.equal(r.success, true);
  assert.equal(r.data.groups, 2);
  assert.equal(r.data.files, 3);
  assert.equal(r.data.audit, 3);
  assert.equal(r.data.suppress, 3);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("清理：只清报告与审计，5 类关键文件哈希前后不变", () => {
  const { dir, server } = build();
  const before = server._dupClearGuardStats();
  const r = server.dupClearHistory();
  assert.equal(r.success, true, r.message);
  const rep = JSON.parse(fs.readFileSync(path.join(dir, "dup_report.json"), "utf8"));
  assert.equal(rep.scannedAt, null);
  assert.deepEqual(rep.groups, []);
  assert.equal(fs.readFileSync(path.join(dir, "dup_audit.ndjson"), "utf8"), "");
  const after = server._dupClearGuardStats();
  for (const k of Object.keys(before)) assert.equal(after[k].hash, before[k].hash, k + " 不能变");
  assert.equal(server.dupClearPreview().data.groups, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("UI：查重页有清理按钮，弹窗写清影响与不可恢复，且不提议口令", () => {
  const sec = HTML.slice(HTML.indexOf('<section id="tab-dup"'), HTML.indexOf("</section>", HTML.indexOf('<section id="tab-dup"')));
  assert.match(sec, /id="dupClearHistoryBtn"/);
  assert.match(HTML, /function clearDupHistory\(/);
  assert.match(HTML, /不会动排除清单（" \+ \(d\.suppress \|\| 0\) \+ " 条）和上传记录/);
  assert.match(HTML, /审计记录清空后不可恢复/);
  assert.match(HTML, /call\("dup_clear_history", "POST", \{\}\)/);
  const fn = HTML.slice(HTML.indexOf("async function clearDupHistory"), HTML.indexOf("function confirmAction"));
  assert.doesNotMatch(fn, /phrase/, "不再要求输口令");
});
