"use strict";

/**
 * 身份冲突行（上传组）的说明必须与现状一致：两者可同开，重传中的文件会被跳过。
 * 这条之前漏改，是因为旧词表只有名词类术语，没有「不能和…同时打开」这种关系句式。
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const HTML = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

test("身份冲突说明：可同开 + 重传中跳过，不再写互斥", () => {
  assert.equal(/不能和「反向删除」同时打开/.test(HTML), false, "互斥说法必须消失");
  assert.equal(/可能误删刚重传的文件/.test(HTML), false, "旧的误删解释必须消失");
  assert.match(HTML, /可以和「联动删网盘」同时打开：正在重传的文件会被跳过，等传完再处理/);
});

test("全页不再出现互斥句式（名词外的关系描述也查）", () => {
  const bad = ["不能同时打开", "不能和", "互斥打开"];
  for (const w of bad) {
    assert.equal(HTML.includes(w), false, "仍有过时句式：" + w);
  }
});
