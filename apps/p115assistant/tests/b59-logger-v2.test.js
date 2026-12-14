"use strict";

/** 日志账本 v2：三份历史迁移、日期回推、去重、条数校验、增量查询。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { LoggerV2, migrateRunLog, migrateRecords, migrateAppLog, mergeAndDedupe } = require("../fnos/app/server/logger-v2");

function mk() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-logv2-"));
}

test("迁移：run-log 无日期按顺序回推，records/app.log 直接映射，合并去重并写标记", () => {
  const dir = mk();
  // run-log：23:59:50 -> 00:00:05（跨天）
  fs.writeFileSync(path.join(dir, "run-log.ndjson"),
    JSON.stringify({ t: "23:59:50", l: "INFO", y: "STRM", x: "旧日志甲" }) + "\n" +
    JSON.stringify({ t: "00:00:05", l: "WARN", y: "UPLOAD", x: "旧日志乙" }) + "\n");
  fs.writeFileSync(path.join(dir, "records.ndjson"),
    JSON.stringify({ ts: "2026-12-13T10:00:00.000Z", level: "error", source: "STRM", event: "SYNC", message: "结构化一条" }) + "\n");
  fs.writeFileSync(path.join(dir, "app.log"),
    "2026-12-13T10:00:00.500Z [STRM] 结构化一条\n" +   // 与 records 2s 内同消息 → 去重
    "2026-12-13T10:01:00.000Z 纯文本行\n");

  const rl = migrateRunLog(dir);
  assert.equal(rl.length, 2);
  assert.ok(rl[1].time - rl[0].time >= 1000 && rl[1].time - rl[0].time <= 60 * 1000, "跨天回推：00:00:05 在 23:59:50 之后约 15 秒");
  assert.equal(rl[1].level, "warn");

  const recs = migrateRecords(dir);
  assert.equal(recs.length, 1);
  assert.equal(recs[0].message, "[SYNC] 结构化一条");

  const app = migrateAppLog(dir);
  assert.equal(app.length, 2);

  const merged = mergeAndDedupe([...rl, ...recs, ...app]);
  assert.equal(merged.length, 4, "records 与 app.log 的同消息行去重成一条");

  const logger = new LoggerV2(dir);
  const res = logger.migrateHistory();
  assert.equal(res.ok, true);
  const marker = JSON.parse(fs.readFileSync(path.join(dir, "logs-migrated.json"), "utf8"));
  assert.equal(marker.ok, true);
  assert.equal(marker.counts.merged, merged.length);
  assert.ok(fs.existsSync(path.join(dir, "logs-v2.ndjson")));
  // 原文件未改
  assert.match(fs.readFileSync(path.join(dir, "run-log.ndjson"), "utf8"), /旧日志甲/);

  // 幂等：再迁移跳过
  const l2 = new LoggerV2(dir);
  const r2 = l2.migrateHistory();
  assert.equal(r2.skipped, true);

  // 查询：level / q / since
  const warn = l2.list({ level: "warn" });
  assert.equal(warn.length, 1);
  assert.equal(warn[0].message, "旧日志乙");
  assert.equal(l2.list({ q: "纯文本" }).length, 1);
  const firstId = l2.list({ limit: 1 })[0].id;
  assert.equal(l2.list({ since: firstId }).length, merged.length - 1);

  l2.clear();
  assert.equal(l2.list({}).length, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("新写入：push 追加并更新 latestId，过滤 level/source", () => {
  const dir = mk();
  const logger = new LoggerV2(dir);
  const a = logger.push("INFO", "UPLOAD", "上传完成 3 个");
  const b = logger.push("warning", "STRM", "跳过 1 个");
  assert.equal(a.id + 1, b.id);
  assert.equal(logger.latestId(), b.id);
  assert.equal(logger.list({ level: "warn" }).length, 1);
  assert.equal(logger.list({ source: "UPLOAD" }).length, 1);
  const reload = new LoggerV2(dir);
  assert.equal(reload.list({}).length, 2);
  fs.rmSync(dir, { recursive: true, force: true });
});
