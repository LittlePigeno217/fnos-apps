"use strict";

/**
 * 版本来源修正：不再用 patches/current.json 当版本数据源（它只记上次热更动作）。
 * 优先级：runtime-manifest.json → VERSION → bootstrap 环境文件 → 配置里的版本。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const { resolveFunctionVersion } = require("../fnos/app/server/server");
const HTML_JS = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "server.js"), "utf8");
const HOTFIX = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "server", "hotfix.js"), "utf8");

test("清单优先：清单 2.0.7、VERSION 2.0.0 → 取清单", () => {
  assert.equal(resolveFunctionVersion({ manifest: () => "2.0.7", versionFile: () => "2.0.0" }, "1.0.0"), "2.0.7");
});

test("清单读不到 → 用 VERSION", () => {
  assert.equal(resolveFunctionVersion({ manifest: () => { throw new Error("no file"); }, versionFile: () => "2.0.7" }, "1.0.0"), "2.0.7");
});

test("清单和 VERSION 都没有 → 用 bootstrap 环境文件", () => {
  assert.equal(resolveFunctionVersion({ manifest: () => "", versionFile: () => " ", bootstrapEnv: () => "2.0.7" }, "1.0.0"), "2.0.7");
});

test("全都没有 → 回退配置版本", () => {
  assert.equal(resolveFunctionVersion({}, "1.2.3"), "1.2.3");
});

test("非法版本号一律跳过（不会把 2.0 或空串当版本）", () => {
  assert.equal(resolveFunctionVersion({ manifest: () => "2.0", versionFile: () => "2.0.7" }, "9.9.9"), "2.0.7");
});

test("_functionVersion 不再读 patches/current.json", () => {
  const i = HTML_JS.indexOf("_functionVersion(configVersion) {");
  assert.ok(i > 0, "找不到 _functionVersion");
  const seg = HTML_JS.slice(i, i + 900);
  assert.equal(seg.includes("patches"), false, "不该再读 patches 下的文件");
  assert.equal(seg.includes("current.json"), false, "不该再读 current.json");
  assert.match(seg, /runtime-manifest\.json/, "要读清单");
  assert.match(seg, /VERSION/, "要读 VERSION");
});

test("热更写 patches/current.json 时用的是清单版本", () => {
  const i = HOTFIX.indexOf("patches\", \"current.json\"");
  assert.ok(i > 0, "找不到写 current.json 的位置");
  const seg = HOTFIX.slice(i - 300, i + 300);
  assert.match(seg, /version: manifest\.version/, "要写清单里的版本");
});

