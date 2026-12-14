
"use strict";

/**
 * 设置页「保存全部更改」：结构 + 脏计数 + 汇总提示。
 * 只走前端，接口仍是 save_config（由各区块保存函数内部调用）。
 *
 * 运行：node --test tests/settings-saveall.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function region() {
  const start = html.indexOf("const SAVE_BTN =");
  assert.ok(start > 0, "找不到 SAVE_BTN 定义");
  const marker = "let saveAllBusy = false;";
  const m = html.indexOf(marker, start);
  assert.ok(m > start, "找不到 saveAllCfg");
  const end = html.indexOf("\n}\n", html.indexOf("async function saveAllCfg", m)) + 3;
  assert.ok(end > m, "saveAllCfg 不闭合");
  return html.slice(start, end);
}

function harness(results, gate) {
  const els = Object.create(null);
  const toasts = [];
  const bars = [];
  const calls = [];
  const el = (id) => els[id] ||= {
    textContent: "", disabled: false, attrs: Object.create(null),
    classList: { add(){}, remove(){}, toggle(){}, contains(){ return false; } },
    setAttribute(k, v) { this.attrs[k] = v; },
    removeAttribute(k) { delete this.attrs[k]; },
    getAttribute(k) { return this.attrs[k]; },
  };
  const stub = (area) => async (opts) => {
    calls.push({ area, opts });
    // gate：真正挂起的 promise，把「保存中」这一刻固定住，验证并发调用只跑一次
    if (gate) await gate.promise;
    return results[area] || { ok: true };
  };
  const fn = new Function(
    "el", "showToast", "showErrorBar",
    "saveRunCfg", "saveNotifyCfg", "saveUploadCfg", "saveStrmCfg", "saveSigninCfg",
    region() + "\nreturn { DIRTY, markDirty, clearDirty, updateDirtySummary, saveAllCfg };"
  );
  const api = fn(el, (t, ok) => toasts.push({ t, ok }), (a, m) => bars.push({ a, m }),
    stub("settings"), stub("notify"), stub("upload"), stub("strm"), stub("signin"));
  return { els, toasts, bars, calls, ...api };
}

test("S1 结构：设置页有吸顶保存条，按钮默认禁用", () => {
  const settings = html.slice(html.indexOf('id="tab-settings"'), html.indexOf("</section>", html.indexOf('id="tab-settings"')));
  assert.match(settings, /id="settingsSaveBar"/, "应有吸顶保存条");
  assert.match(settings, /id="saveAllBtn"[\s\S]*?disabled>保存全部更改</, "按钮默认禁用且文案正确");
  assert.match(html, /\.settings-savebar {\s*position:\s*fixed;/, "保存条固定在底部");
  assert.match(settings, /id="settingsDirtyHint">没有需要保存的更改</, "无改动时给出明确说明");
});

test("S2 脏计数：按区块数显示，清脏后递减", () => {
  const h = harness({});
  h.updateDirtySummary();
  assert.equal(h.els.saveAllBtn.disabled, true);
  assert.equal(h.els.saveAllBtn.textContent, "保存全部更改");
  h.markDirty("upload");
  h.markDirty("strm");
  assert.equal(h.els.saveAllBtn.disabled, false);
  assert.match(h.els.saveAllBtn.textContent, /保存全部更改（2 处）/);
  assert.match(h.els.settingsDirtyHint.textContent, /上传、STRM/);
  h.clearDirty("upload", true);
  assert.match(h.els.saveAllBtn.textContent, /保存全部更改（1 处）/);
  h.clearDirty("strm", true);
  assert.equal(h.els.saveAllBtn.disabled, true);
});

test("S3 保存全部：成功/失败汇总，失败带区块名与后端原文，脏标记只清成功项", async () => {
  const h = harness({ upload: { ok: true }, strm: { ok: false, reason: "后端原文：端口被占用" } });
  h.markDirty("upload");
  h.markDirty("strm");
  await h.saveAllCfg();
  assert.deepEqual(h.calls.map((c) => c.area), ["upload", "strm"], "按固定顺序依次提交");
  assert.ok(h.toasts.some((t) => /成功 1 处，失败 1 处/.test(t.t)), "应有汇总提示");
  assert.match(h.bars[0].m, /STRM：后端原文：端口被占用/, "失败原因要带区块名与后端原文");
  assert.equal(h.DIRTY.has("upload"), false, "成功项应清脏");
  assert.equal(h.DIRTY.has("strm"), true, "失败项保留脏标记");
  assert.match(h.els.saveAllBtn.textContent, /（1 处）/);
});

test("S4 全部成功：一次提示、清空脏标记并回到禁用", async () => {
  const h = harness({});
  h.markDirty("settings");
  h.markDirty("signin");
  await h.saveAllCfg();
  assert.ok(h.toasts.some((t) => t.ok === true && /已保存 2 处更改/.test(t.t)));
  assert.equal(h.DIRTY.size, 0);
  assert.equal(h.els.saveAllBtn.disabled, true);
  assert.equal(h.bars.length, 0);
});

test("S5 保存过程中防连点：并发调用只执行一次", async () => {
  let release;
  const gate = { promise: new Promise((r) => { release = r; }) };
  const h = harness({}, gate);
  h.markDirty("upload");
  h.markDirty("strm");
  const first = h.saveAllCfg();
  const second = h.saveAllCfg();   // 第二次进来时 saveAllBusy 已为 true，应立即返回
  assert.equal(h.els.saveAllBtn.disabled, true, "保存中按钮禁用");
  assert.equal(h.els.saveAllBtn.getAttribute("aria-busy"), "true", "保存中标记 aria-busy");
  await Promise.resolve();
  assert.equal(h.calls.length, 1, "并发期间只发出一次请求（第二个区块还没开始）");
  release();
  await Promise.all([first, second]);
  assert.deepEqual(h.calls.map((c) => c.area), ["upload", "strm"], "两个区块各提交一次，没有被并发调用重复触发");
  assert.equal(h.DIRTY.size, 0, "全部成功后清空脏标记");
});
