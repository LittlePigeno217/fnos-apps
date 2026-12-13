"use strict";

/**
 * 第一批跳过留痕：同因聚合 + 单轮上限。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const SRC = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");

function build() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-b53-"));
  const server = new Server(new Store(dir));
  const logs = [];
  server.recordLog = (msg, level) => logs.push([level, String(msg)]);
  return { server, logs, dir };
}

test("同因聚合：3 次相同跳过只落一条，含数量/reason_code/原因/样本", () => {
  const { server, logs, dir } = build();
  for (const p of ["/m/a.mkv", "/m/b.mkv", "/m/c.mkv"]) {
    server._skipTrace("UPLOAD", "上传", p, "S_ALREADY_UPLOADED", "台账已有记录");
  }
  server._flushSkipTrace("上传");
  const lines = logs.filter(([, m]) => m.includes("[跳过]"));
  assert.equal(lines.length, 1, "只落一条，实际：" + JSON.stringify(logs));
  assert.match(lines[0][1], /result=skipped reason_code=S_ALREADY_UPLOADED/);
  assert.match(lines[0][1], /3 个/);
  assert.match(lines[0][1], /样本 a\.mkv、b\.mkv、c\.mkv/);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("不同 reason_code 分开记；单轮超过 50 类时只记汇总", () => {
  const { server, logs, dir } = build();
  for (let i = 0; i < 60; i += 1) {
    server._skipTrace("STRM", "生成 STRM", "/m/" + i + ".strm", "S_CODE_" + i, "原因" + i);
  }
  server._flushSkipTrace("同步");
  const lines = logs.filter(([, m]) => m.includes("[跳过]"));
  assert.equal(lines.length, 51, "50 类 + 1 条溢出行，实际 " + lines.length);
  assert.match(lines[50][1], /另有 10 个同类未列出/);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("调用点已接入（上传/STRM/反向删除/查重）", () => {
  for (const code of ["S_ALREADY_UPLOADED", "S_TOMBSTONE_OR_INTENT", "S_UNCHANGED", "S_RETRANSFER_BUSY", "S_DUP_"]) {
    assert.ok(SRC.includes(code), "缺少 reason_code " + code);
  }
  assert.ok(SRC.includes("_flushSkipTrace"));
  assert.ok(!/查重拦截：未删除/.test(SRC), "查重逐条 WARN 已改为聚合");
});
