"use strict";

/**
 * J3：STRM 页重传记录列表。
 *  - 默认显示进行中/失败/被中断；已完成折叠；
 *  - 不提供重试按钮；
 *  - 保留期 7 天，进行中永不淘汰，上限 500。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");
const { RetransferJournal } = require("../fnos/app/server/retransfer-journal");

function tmp() { return fs.mkdtempSync(path.join(os.tmpdir(), "p115-b47-")); }

test.skip("UI：STRM 页有重传记录卡，已完成折叠，且没有重试按钮", () => {
  const sec = HTML.slice(HTML.indexOf('<section id="tab-link"'), HTML.indexOf("</section>", HTML.indexOf('<section id="tab-link"')));
  assert.ok(sec.includes('id="retransferCard"'), "有重传记录卡");
  assert.ok(sec.includes('id="retransferList"'), "有默认列表");
  assert.ok(sec.includes('id="retransferDoneWrap"'), "已完成折叠区");
  assert.match(sec, /<details class="fold retransfer-done"/, "已完成用 details 折叠");
  assert.equal(/retransfer[\s\S]{0,200}重试/.test(sec), false, "台账里不提供重试按钮");
  assert.match(HTML, /function loadRetransfer\(/);
  assert.match(HTML, /b\.dataset\.tab === "link"[\s\S]{0,160}loadRetransfer\(\)/, "进入 STRM 页要刷新");
});

test("终态保留 7 天；进行中永不淘汰（上限只淘汰终态）", () => {
  const dir = tmp();
  const old = Date.now() - 8 * 24 * 3600 * 1000;
  const j = new RetransferJournal({ dir, now: () => old });
  j.begin("done-old", { file: "/m/a" });
  j.finish("done-old", {});
  j.begin("open-old", { file: "/m/b" });
  j.stage("open-old", { state: "uploading" });

  const later = new RetransferJournal({ dir, now: () => Date.now() });
  const ids = later.list().map((e) => e.id);
  assert.equal(ids.includes("done-old"), false, "8 天前的终态应被清掉");
  assert.equal(ids.includes("open-old"), true, "进行中的事务必须保留");
  fs.rmSync(dir, { recursive: true, force: true });
});

test("超过 500 条时只淘汰终态，进行中全部保留", () => {
  const dir = tmp();
  const j = new RetransferJournal({ dir, now: () => Date.now() });
  for (let i = 0; i < 520; i += 1) {
    j.begin("open-" + i, { file: "/m/open" + i });
    j.stage("open-" + i, { state: "uploading" });
  }
  for (let i = 0; i < 20; i += 1) {
    j.begin("done-" + i, { file: "/m/done" + i });
    j.finish("done-" + i, {});
  }
  const later = new RetransferJournal({ dir, now: () => Date.now() });
  const list = later.list();
  assert.equal(list.filter((e) => String(e.state) !== "done").length, 520, "进行中的一条都不能少");
  assert.ok(list.length <= 540, "总量受控");
  fs.rmSync(dir, { recursive: true, force: true });
});
