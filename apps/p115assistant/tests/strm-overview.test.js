
"use strict";

/** STRM「最近同步」四格：相对时间、错误条数、0 值淡化、空态引导、窄屏折叠。 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function region() {
  const start = html.indexOf("function fmtRelativeTime(");
  const end = html.indexOf("function strmJobSummary(", start);
  assert.ok(start > 0 && end > start, "找不到概览函数区");
  return html.slice(start, end);
}

function harness() {
  const els = Object.create(null);
  const el = (id) => els[id] ||= {
    textContent: "", innerHTML: "", title: "", hidden: false,
    classList: {
      set: new Set(),
      contains(c) { return this.set.has(c); },
      toggle(c, on) { if (on) this.set.add(c); else this.set.delete(c); },
    },
    setAttribute(k, v) { this[k] = v; },
  };
  const fn = new Function("el", "strmStateInfo", region() + "\nreturn { fmtRelativeTime, fmtStrmDuration, renderStrmOverview, toggleStrmOverview };");
  return { els, ...fn(el, (job) => {
    if (!job) return { label: "—", cls: "neutral" };
    return { label: Number(job.errors) > 0 ? "完成（有错误）" : "成功", cls: Number(job.errors) > 0 ? "warn" : "ok" };
  }) };
}

test("O1 结构：四格 + 明细开关 + 空态引导 + 窄屏折叠规则", () => {
  for (const id of ["strmStatTime", "strmStatResult", "strmStatAddUpd", "strmStatDelSkip", "strmStatErrors", "strmOverviewEmpty"]) {
    assert.ok(html.includes("id=\"" + id + "\""), "缺少 " + id);
  }
  assert.match(html, /id="strmStatsToggle"[\s\S]*?onclick="toggleStrmOverview\(\)"/);
  assert.match(html, /\.strm-overview\.is-expanded \.so-change/);
  assert.match(html, /#strmGenerateBtn\s*\{\s*width:\s*100%;/);
});

test("O2 相对时间：刚刚 / 小时前 / 昨天；绝对时间进 title", () => {
  const h = harness();
  assert.equal(h.fmtRelativeTime(Date.now() - 30e3), "刚刚");
  assert.match(h.fmtRelativeTime(Date.now() - 3 * 3600e3), /^3 小时前$/);
  assert.match(h.fmtRelativeTime(Date.now() - 26 * 3600e3), /^昨天$/);
  h.renderStrmOverview({ finishedAt: Date.now() - 3 * 3600e3, startedAt: Date.now() - 3 * 3600e3 - 90000, state: "done", added: 1, updated: 0, removed: 0, skipped: 0 });
  assert.match(h.els.strmStatTime.textContent, /小时前/);
  assert.ok(h.els.strmStatTime.title.length > 0, "title 应有绝对时间");
  assert.equal(h.els.strmStatDuration.textContent, "用时 1 分 30 秒");
});

test("O3 结果带错误条数，0 值淡化，空态不显示破折号", () => {
  const h = harness();
  h.renderStrmOverview({ state: "done", errors: 2, added: 12, updated: 0, removed: 0, skipped: 5, finishedAt: Date.now(), startedAt: Date.now() - 1000 });
  assert.equal(h.els.strmStatErrors.textContent, "错误 2");
  assert.equal(h.els.strmStatErrors.hidden, false);
  assert.match(h.els.strmStatAddUpd.innerHTML, /<span class="so-zero">更新 0/);
  assert.match(h.els.strmStatDelSkip.innerHTML, /<span class="so-zero">删除 0/);
  assert.match(h.els.strmStatDelSkip.innerHTML, />跳过 5/);
  h.renderStrmOverview(null);
  assert.equal(h.els.strmOverview.hidden, true, "无记录时隐藏四格");
  assert.equal(h.els.strmOverviewEmpty.hidden, false, "显示引导文案");
  assert.doesNotMatch(h.els.strmStatTime.textContent, /—/);
});

test("O4 明细开关切换 is-expanded 与按钮文案", () => {
  const h = harness();
  h.toggleStrmOverview();
  assert.equal(h.els.strmOverview.classList.contains("is-expanded"), true);
  assert.equal(h.els.strmStatsToggle.textContent, "收起");
  assert.equal(h.els.strmStatsToggle["aria-expanded"], "true");
  h.toggleStrmOverview();
  assert.equal(h.els.strmOverview.classList.contains("is-expanded"), false);
  assert.equal(h.els.strmStatsToggle.textContent, "明细");
});
