"use strict";

/**
 * 版本显示：「版本 + 短提交号」。版本只在需要让老设备自动更新时才升，日常靠提交号区分。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const Store = require("../fnos/app/server/store").Store;
const Server = require("../fnos/app/server/server").Server;

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-build-"));
  DIRS.push(d);
  return d;
}

test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

test("清单里有提交短号，版本与 VERSION 文件一致", () => {
  const m = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "runtime-manifest.json"), "utf8"));
  const fs2 = require("node:fs");
  const declared = fs2.readFileSync(__dirname + "/../VERSION", "utf8").trim();
  assert.equal(m.version, declared, "清单版本必须与 VERSION 文件一致");
  assert.match(String(m.commit || ""), /^[0-9a-f]{7,40}$/, "清单要带提交短号");
});

test("配置接口带 build_label：版本 + 短号", () => {
  const root = tmp();
  const server = new Server(new Store(root));
  // 用临时目录模拟安装根：<root>/../.. 的元素不存在时退回只有版本，不抛异常
  const r = server.getConfig();
  assert.equal(r.success, true, r.message);
  assert.equal(typeof r.data.build_label, "string");
  assert.ok(r.data.build_label.startsWith("v"), "label 以 v 开头：" + r.data.build_label);
});

test("界面把版本显示换成 build_label（有短号时带 · 短号）", () => {
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.ok(html.includes("d.build_label"), "界面要优先用后端给的 label");
  assert.ok(html.includes("build_commit"), "没有 label 时回落到 版本 + 短号");
});

