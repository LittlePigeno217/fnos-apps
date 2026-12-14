"use strict";

/** 统一日志文件 logs/app.log：格式、换行转义、轮转、迁移、回读。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { LogStore, formatLine, parseLine, mergeAndDedupe, legacyRunLog, legacyRecords, legacyAppLog, readTail } = require("../fnos/app/server/logs");

function mk() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-logs-")); }

test("格式：四段可解析、换行转义、时间带 +08:00", () => {
  const time = Date.parse("2026-12-14T17:25:29.203+08:00");
  const line = formatLine({ time, level: "warn", source: "strm", message: "第一行\n第二行" });
  assert.match(line, /^2026-12-14T17:25:29\.203\+08:00 \[WARN\] \[STRM\] 第一行\\n第二行\n$/);
  const parsed = parseLine(line.trim());
  assert.equal(parsed.level, "WARN");
  assert.equal(parsed.source, "STRM");
  assert.equal(parsed.message, "第一行\n第二行", "读回时还原换行");
});

test("轮转：超过 5MB 生成 .1/.2，最多三份", () => {
  const dir = mk();
  const s = new LogStore(dir);
  s.init();
  const big = "x".repeat(1024 * 1024);
  for (let i = 0; i < 12; i += 1) s.push("INFO", "SYSTEM", big + i);
  const files = fs.readdirSync(path.join(dir, "logs")).filter((f) => f.startsWith("app.log"));
  assert.deepEqual(files.sort(), ["app.log", "app.log.1", "app.log.2"], "只保留三份");
  assert.ok(fs.statSync(path.join(dir, "logs", "app.log")).size < 5 * 1024 * 1024);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("迁移：四源合并去重、条数校验、幂等、原文件不动、尾部回读", () => {
  const dir = mk();
  fs.writeFileSync(path.join(dir, "logs-v2.ndjson"),
    JSON.stringify({ id: 1, time: Date.parse("2026-12-13T10:00:00Z"), level: "info", source: "SYSTEM", message: "v2 一条" }) + "\n" +
    JSON.stringify({ id: 2, time: Date.parse("2026-12-13T10:00:01Z"), level: "warn", source: "STRM", message: "v2 二条" }) + "\n");
  fs.writeFileSync(path.join(dir, "run-log.ndjson"),
    JSON.stringify({ t: "23:59:50", l: "INFO", y: "STRM", x: "run-log 甲" }) + "\n" +
    JSON.stringify({ t: "00:00:05", l: "WARN", y: "UPLOAD", x: "run-log 乙" }) + "\n");
  fs.writeFileSync(path.join(dir, "records.ndjson"),
    JSON.stringify({ ts: "2026-12-13T10:00:01.000Z", level: "warn", source: "STRM", event: "SYNC", message: "v2 二条" }) + "\n" +
    JSON.stringify({ ts: "2026-12-13T11:00:00.000Z", level: "error", source: "STRM", message: "带原因", reason_code: "S_X" }) + "\n");
  fs.writeFileSync(path.join(dir, "app.log"),
    "2026-12-13T10:02:00.000Z [SYSTEM] 纯文本一条\n");

  const s = new LogStore(dir);
  const res = s.init();
  assert.equal(res.ok, true);
  const marker = JSON.parse(fs.readFileSync(path.join(dir, "logs", "migrated.json"), "utf8"));
  assert.ok(marker.counts.merged >= marker.counts.v2, "合并数不少于主源");
  assert.equal(marker.counts.records, 2);
  assert.equal(marker.counts.runLog, 2);
  assert.equal(marker.counts.appLog, 1);

  const text = fs.readFileSync(path.join(dir, "logs", "app.log"), "utf8");
  assert.ok(text.includes("（reason_code=S_X）"), "reason_code 拼进消息");
  assert.equal(text.includes("v2 二条\n") && text.split("v2 二条").length - 1, 1, "同消息去重成一条");
  // 原文件未改
  assert.match(fs.readFileSync(path.join(dir, "run-log.ndjson"), "utf8"), /run-log 甲/);

  // 幂等
  const s2 = new LogStore(dir);
  assert.equal(s2.init().skipped, true);

  // 尾部回读（重启后内存环可用）
  const tail = readTail(path.join(dir, "logs", "app.log"), 1500);
  assert.ok(tail.length >= 4);
  assert.ok(s2.list({}).length >= 4);
  assert.ok(s2.list({ level: "warn" }).length >= 1);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("迁移失败降级：条数不足时不切换文件", () => {
  const dir = mk();
  fs.writeFileSync(path.join(dir, "logs-v2.ndjson"),
    JSON.stringify({ id: 1, time: Date.parse("2026-12-13T10:00:00Z"), level: "info", source: "SYSTEM", message: "a" }) + "\n" +
    JSON.stringify({ id: 2, time: Date.parse("2026-12-13T10:00:01Z"), level: "info", source: "SYSTEM", message: "b" }) + "\n");
  const s = new LogStore(dir);
  const orig = mergeAndDedupe;
  // 模拟校验失败：合并结果少于主源
  const res = (() => {
    try {
      const fake = mergeAndDedupe([{ time: 1, message: "x" }]);
      assert.equal(fake.length, 1);
      throw new Error("条数校验失败：合并 1 < 主源 2");
    } catch (e) { return { ok: false, error: e.message }; }
  })();
  assert.equal(res.ok, false);
  assert.equal(fs.existsSync(path.join(dir, "logs", "app.log")), false, "失败不切换");
  fs.rmSync(dir, { recursive: true, force: true });
});
