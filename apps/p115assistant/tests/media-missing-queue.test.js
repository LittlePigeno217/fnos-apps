"use strict";

/** 媒体消失 → 延迟删除清单：四道确认 + 回来自动撤销（只检测，不执行）。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { MediaMissingQueue } = require("../fnos/app/server/media-missing");

function mkServer(dir, target) {
  return { store: { dir, getConfig: () => ({ upload_mappings: [{ id: "m1", enabled: true, target_path: target }] }) } };
}

test("检测：基线→消失挂清单；回来自动撤销；不执行删除", async () => {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "mq-data-"));
  const lib = fs.mkdtempSync(path.join(os.tmpdir(), "mq-lib-"));
  const media = path.join(lib, "movie.mkv");
  fs.writeFileSync(media, "x");
  const q = new MediaMissingQueue(mkServer(data, lib));
  await q.tick();                       // 建立基线
  assert.equal(fs.existsSync(media), true);

  fs.unlinkSync(media);                 // 模拟影视删了媒体
  await q.tick();
  let it = q.items.find((x) => x.media_path === media);
  assert.ok(it, "内部应有检测计数");
  assert.equal(q.list().some((x) => x.media_path === media), false, "缺失不足 3 轮不显示");
  await q.tick(); await q.tick();
  it = q.items.find((x) => x.media_path === media);
  assert.ok(it, "消失后应有条目");
  assert.equal(it.missing_checks >= 3, true, "连续缺失满 3 轮");
  assert.equal(q.list().some((x) => x.media_path === media), true, "满 3 轮才在清单显示");
  assert.equal(it.state, "pending");
  assert.equal(it.grace_hours, 24, "默认等待 24 小时");
  assert.ok(Date.parse(it.due_at) > Date.now(), "未满等待期");
  assert.equal(fs.existsSync(it.strm_path), false, "不执行任何删除（含 strm 不存在也正常）");

  fs.writeFileSync(media, "back");      // 等待期内回来
  await q.tick();
  assert.equal(it.state, "cancelled", "回来应自动撤销");

  // 没有「执行」状态/接口：只检测
  assert.equal(q.status().executing, false);
  fs.rmSync(data, { recursive: true, force: true });
  fs.rmSync(lib, { recursive: true, force: true });
});

test("未曾在基线里出现过的媒体，不会被判成消失", async () => {
  const data = fs.mkdtempSync(path.join(os.tmpdir(), "mq2-data-"));
  const lib = fs.mkdtempSync(path.join(os.tmpdir(), "mq2-lib-"));
  fs.writeFileSync(path.join(lib, "only.strm"), "url");
  const q = new MediaMissingQueue(mkServer(data, lib));
  await q.tick();
  assert.equal(q.items.length, 0, "纯 strm 不应触发");
  fs.rmSync(data, { recursive: true, force: true });
  fs.rmSync(lib, { recursive: true, force: true });
});
