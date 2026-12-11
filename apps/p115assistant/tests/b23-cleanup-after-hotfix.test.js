"use strict";

/**
 * 热更后自动清理：只删过期备份与明确遗留，绝不碰数据文件。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { runCleanup, maybeRunStartupCleanup } = require("../fnos/app/server/cleanup");

const DIRS = [];
function tmp() {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "p115-cleanup-"));
  DIRS.push(d);
  return d;
}
test.after(() => {
  for (const d of DIRS) {
    try { fs.rmSync(d, { recursive: true, force: true }); } catch (e) {}
  }
});

let clock = 1700000000000;
function makeBackup(dir, name, size, atOffsetMs) {
  const full = path.join(dir, name);
  fs.mkdirSync(full, { recursive: true });
  fs.writeFileSync(path.join(full, "f.bin"), Buffer.alloc(size || 10));
  const t = new Date(clock + (atOffsetMs || 0));
  fs.utimesSync(full, t, t);
  return full;
}

function seed(dataDir) {
  const pb = path.join(dataDir, "patches", "backup");
  const mb = path.join(dataDir, "manual-backup");
  fs.mkdirSync(pb, { recursive: true });
  fs.mkdirSync(mb, { recursive: true });
  // 7 份热更备份、5 份手动备份（越靠后越新）
  for (let i = 0; i < 7; i += 1) makeBackup(pb, "pb-" + i, 1000, i * 1000);
  for (let i = 0; i < 5; i += 1) makeBackup(mb, "mb-" + i, 1000, i * 1000);
  // 明确遗留
  fs.writeFileSync(path.join(dataDir, "info.log"), "old log");
  fs.writeFileSync(path.join(dataDir, "p115assistant_version"), "1.4.0");
  const up = path.join(dataDir, "updates");
  fs.mkdirSync(up, { recursive: true });
  fs.writeFileSync(path.join(up, "p115assistant_1.0.1_all.fpk"), "fpk");
  fs.writeFileSync(path.join(up, "keep-me.txt"), "not an fpk");
  // 数据文件（必须原样保留）
  fs.writeFileSync(path.join(dataDir, "records.ndjson"), "r");
  fs.writeFileSync(path.join(dataDir, "p115assistant_config.json"), "{}");
  fs.writeFileSync(path.join(dataDir, "p115liteassistant_redirect_secret.json"), "s");
  return { pb, mb, up };
}

test("备份只留最新 5 / 3 份，其余删除", () => {
  const dataDir = tmp();
  const { pb, mb } = seed(dataDir);
  const summary = runCleanup({ dataDir });
  assert.equal(summary.removed.filter((x) => x.path.startsWith(pb)).length, 2, "7 份热更备份删 2 份");
  assert.equal(summary.removed.filter((x) => x.path.startsWith(mb)).length, 2, "5 份手动备份删 2 份");
  const pbLeft = fs.readdirSync(pb).sort();
  const mbLeft = fs.readdirSync(mb).sort();
  assert.deepEqual(pbLeft, ["pb-2", "pb-3", "pb-4", "pb-5", "pb-6"], "留下的是最新的 5 份");
  assert.deepEqual(mbLeft, ["mb-2", "mb-3", "mb-4"], "留下的是最新的 3 份");
});

test("明确遗留被清掉，但非 fpk 与数据文件一个不动", () => {
  const dataDir = tmp();
  const { up } = seed(dataDir);
  runCleanup({ dataDir });
  assert.equal(fs.existsSync(path.join(dataDir, "info.log")), false, "info.log 应删除");
  assert.equal(fs.existsSync(path.join(dataDir, "p115assistant_version")), false, "旧版本标记应删除");
  assert.equal(fs.existsSync(path.join(up, "p115assistant_1.0.1_all.fpk")), false, "旧安装包应删除");
  assert.equal(fs.existsSync(path.join(up, "keep-me.txt")), true, "updates 里非 fpk 不许动");
  for (const keep of ["records.ndjson", "p115assistant_config.json", "p115liteassistant_redirect_secret.json"]) {
    assert.equal(fs.existsSync(path.join(dataDir, keep)), true, "数据文件不许动：" + keep);
  }
});

test("白名单外的目录/文件一律拒绝删除", () => {
  const dataDir = tmp();
  fs.mkdirSync(path.join(dataDir, "patches", "backup"), { recursive: true });
  fs.mkdirSync(path.join(dataDir, "other-backup"), { recursive: true });
  fs.writeFileSync(path.join(dataDir, "other-backup", "x.json"), "x");
  const summary = runCleanup({ dataDir });
  assert.equal(fs.existsSync(path.join(dataDir, "other-backup", "x.json")), true, "白名单外目录不许动");
  assert.equal(summary.removed.length, 0);
});

test("开关关闭：一份都不删", () => {
  const dataDir = tmp();
  const { pb } = seed(dataDir);
  const out = maybeRunStartupCleanup({ dataDir, enabled: false });
  assert.equal(out.skipped, true);
  assert.equal(fs.readdirSync(pb).length, 7, "关掉后 7 份都还在");
  assert.equal(fs.existsSync(path.join(dataDir, "info.log")), true, "关掉后遗留也不删");
});

test("30 分钟内不重复跑（重启风暴保护）", () => {
  const dataDir = tmp();
  seed(dataDir);
  const first = maybeRunStartupCleanup({ dataDir });
  assert.equal(first.skipped, false);
  assert.ok(first.removed.length > 0, "第一次要真的删东西");
  const second = maybeRunStartupCleanup({ dataDir });
  assert.equal(second.skipped, true);
  assert.equal(second.reason, "throttled");
});

test("每次都写清理清单，能查到删了什么", () => {
  const dataDir = tmp();
  seed(dataDir);
  const summary = runCleanup({ dataDir });
  assert.ok(summary.manifest && fs.existsSync(summary.manifest), "要落一份清单");
  const text = fs.readFileSync(summary.manifest, "utf8");
  assert.match(text, /自动清理/);
  assert.match(text, /绝不碰数据|不碰任何数据/);
  assert.ok(summary.removed.every((x) => text.includes(x.path)), "清单要逐条记录删除项");
});

test("配置开关与界面开关都接上了", () => {
  const Store = require("../fnos/app/server/store").Store;
  const { EDITABLE_CONFIG_FIELDS, PUBLIC_CONFIG_FIELDS } = require("../fnos/app/server/server");
  const dataDir = tmp();
  const cfg = new Store(dataDir).getConfig();
  assert.equal(cfg.cleanup_after_hotfix, true, "默认开启");
  assert.ok(EDITABLE_CONFIG_FIELDS.has("cleanup_after_hotfix"), "要能在界面保存");
  assert.ok(PUBLIC_CONFIG_FIELDS.has("cleanup_after_hotfix"), "要能读回来");
  const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
  assert.ok(html.includes('id="cleanupAfterHotfix"'), "界面要有关闭开关");
  assert.ok(html.includes("只删备份，绝不碰数据文件"), "开关要写清边界");
});

