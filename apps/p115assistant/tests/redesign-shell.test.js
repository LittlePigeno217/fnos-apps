"use strict";

/**
 * 全站重设计批 1 · 外壳与组件契约（R1–R6）
 * 独立用例，直接解析 index.html 的 CSS/DOM 结构，不依赖断言行长度。
 *
 *   R1 三档外壳可达：1280/768 断点、<768 底栏 7 入口且 ≥44px、可横滑
 *   R2 danger 为描边变体：非实心红底，边框用 --err
 *   R3 密度三档真切换：--density-row 三档不同，且被表格/卡片消费
 *   R4 触控尺寸：pointer:coarse 下更新按钮 ≥44×44
 *   R5 左上角 logo 已删除：侧栏首个元素为导航，无空占位，高度/滚动不受影响
 *   R6 账号名完整优先：容器可撑开、无窄 max-width、省略号 + title 全名
 *   R7 日志小时刻度 sticky 吸顶：实底 + 8% 底边线 + 圆点节点
 *   R8 时间列等宽对齐：系统等宽栈 + tabular-nums + 零字距
 *   R9 左侧导轨三档：≥768 完整、<768 收起、不遮挡不横滚
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const UI = path.join(__dirname, "..", "fnos", "app", "ui", "index.html");
const html = fs.readFileSync(UI, "utf8");

// 从 marker 起截取完整花括号块（含嵌套）。
function cssBlock(block, marker) {
  const start = block.indexOf(marker);
  assert.notEqual(start, -1, "缺少块：" + marker);
  const open = block.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < block.length; i++) {
    if (block[i] === "{") depth++;
    else if (block[i] === "}") {
      depth--;
      if (depth === 0) return block.slice(start, i + 1);
    }
  }
  assert.fail("块未闭合：" + marker);
}

function ruleIn(block, selector) {
  return cssBlock(block, selector);
}

test("R1 三档外壳可达：1280/768 断点 + 底栏 7 入口 44px 可横滑", () => {
  const rail = "@media (min-width: 768px) and (max-width: 1279.98px)";
  const mobile = "@media (max-width: 767.98px)";
  assert.ok(html.includes(rail), "缺少 768–1279 图标栏断点");
  assert.ok(html.includes(mobile), "缺少 <768 底栏断点");
  assert.match(html, /\.app\s*\{[^}]*grid-template-columns:\s*232px minmax\(0,\s*1fr\)/, "≥1280 侧栏应为 232px");

  const block = cssBlock(html, mobile);
  const nav = ruleIn(block, ".nav {");
  assert.match(nav, /position:\s*fixed/, "底栏需固定");
  assert.match(nav, /bottom:\s*0/, "底栏需贴底");
  assert.match(nav, /overflow-x:\s*auto/, "底栏需支持横向滚动");

  const btn = ruleIn(block, ".nav button {");
  const m = btn.match(/min-width:\s*(\d+)px/);
  assert.ok(m, "底栏按钮需声明 min-width");
  assert.ok(Number(m[1]) >= 44, "底栏按钮 min-width 需 ≥44px，实际 " + m[1]);

  const tabs = [...html.matchAll(/<button data-tab="([a-z]+)"/g)].map((x) => x[1]);
  assert.deepEqual(tabs, ["drive", "upload", "link", "signin", "records", "dup", "settings"], "底栏入口需与 7 个 data-tab 1:1");
});

test("R2 danger 是描边变体，不是实心红按钮", () => {
  const rules = [...html.matchAll(/([^{}]+)\{([^{}]*)\}/g)]
    .map((m) => ({ sel: m[1].trim(), body: m[2] }))
    .filter((r) => r.sel.includes(".btn-danger"));
  assert.ok(rules.length > 0, "缺少 .btn-danger 规则");

  const base = rules.find((r) => r.sel === ".btn.btn-danger");
  assert.ok(base, "缺少 .btn.btn-danger 基础规则");
  const bg = base.body.match(/(?:^|;)\s*background:\s*([^;]+);/);
  assert.ok(bg, "基础规则需声明 background");
  assert.equal(bg[1].trim(), "var(--card)", "danger 基础背景应为卡片色（描边）");
  assert.notEqual(bg[1].trim(), "var(--err)", "danger 不得实心红底");

  for (const r of rules) {
    assert.ok(
      !/(?:^|;)\s*background:\s*(?:var\(--err\)|#FF4D4F)\b/i.test(r.body),
      "规则不得使用实心错误色背景：" + r.sel
    );
  }
  assert.ok(
    rules.some((r) => /border-color:\s*var\(--err\)/.test(r.body)),
    "danger 边框需使用 --err"
  );
});

test("R3 密度三档真切换，并作用于表格与卡片", () => {
  const val = (name) => {
    const block = cssBlock(html, 'html[data-density="' + name + '"]');
    const m = block.match(/--density-row:\s*([^;]+);/);
    assert.ok(m, "缺少 " + name + " 的 --density-row");
    return m[1].trim();
  };
  const values = ["compact", "regular", "comfortable"].map(val);
  assert.equal(new Set(values).size, 3, "三档 --density-row 必须互不相同：" + values.join(" / "));

  const tr = html.match(/\.table th,\s*\.table td\s*\{([^}]*)\}/);
  assert.ok(tr, "缺少 .table 单元格规则");
  assert.match(tr[1], /height:\s*var\(--density-row\)/, "表格需消费 --density-row");

  const card = html.match(/\.card-body\s*\{([^}]*)\}/);
  assert.ok(card, "缺少 .card-body 规则");
  assert.match(card[1], /padding:\s*var\(--density-pad\)/, "卡片需消费 --density-pad");
});

test("R4 触控下更新按钮至少 44×44", () => {
  const coarse = cssBlock(html, "@media (pointer: coarse)");
  const btn = ruleIn(coarse, ".sidebar-foot .btn-sm {");
  const minW = btn.match(/min-width:\s*(\d+)px/);
  const minH = btn.match(/min-height:\s*(\d+)px/);
  assert.ok(minW && Number(minW[1]) >= 44, "coarse 下 min-width 需 ≥44px");
  assert.ok(minH && Number(minH[1]) >= 44, "coarse 下 min-height 需 ≥44px");
  assert.ok(!/(?:^|;)\s*width:\s*\d+px/.test(btn), "不得再固定小宽度");
  assert.ok(!/(?:^|;)\s*height:\s*\d+px/.test(btn), "不得再固定小高度");
});

test("R5 左上角 logo 已删除，侧栏首元素为导航且无空占位", () => {
  assert.ok(!/class="brand"/.test(html), "brand 块应整块删除");
  assert.ok(!/brand-mark|brand-text|brand-name|brand-sub/.test(html), "brand 结构与样式不应残留");

  const sidebar = html.match(/<aside class="sidebar">([\s\S]*?)<\/aside>/);
  assert.ok(sidebar, "缺少侧栏容器");
  assert.match(sidebar[1].trimStart(), /^<nav class="nav" id="tabs"/, "侧栏首个元素应为导航，无空白占位");
  assert.match(sidebar[1], /<button data-tab="drive"/, "导航首项应为「网盘」入口");

  const nav = ruleIn(html, ".nav {");
  assert.match(nav, /flex:\s*1/, "nav 需 flex:1 吃掉原 logo 高度");
  assert.match(nav, /overflow-y:\s*auto/, "nav 纵向滚动需保留");
});

test("R6 账号名完整优先：容器可撑开 + 无窄 max-width + ellipsis + title", () => {
  const acct = ruleIn(html, ".acct {");
  assert.ok(!/max-width\s*:\s*\d+(?:\.\d+)?px/.test(acct), "账号容器不得写死像素 max-width（过窄）");
  assert.match(acct, /min-width:\s*0/, "账号容器需允许在页头内收缩");

  const btn = ruleIn(html, ".acct-btn {");
  assert.match(btn, /max-width:\s*100%/, "账号按钮需随容器撑开");
  assert.ok(!/(?:^|;)\s*width:\s*\d+px/.test(btn), "账号按钮不得固定像素宽度");

  assert.match(html, /<span class="acct-label" id="acctLabel" title="[^"]+">/, "账号名节点需带 title 属性");
  const lab = ruleIn(html, ".acct-label {");
  assert.match(lab, /white-space:\s*nowrap/, "长名不得换行");
  assert.match(lab, /overflow:\s*hidden/, "放不下时需裁剪溢出");
  assert.match(lab, /text-overflow:\s*ellipsis/, "放不下时显示省略号");
  assert.match(lab, /min-width:\s*0/, "名称需可在 flex 链中收缩");
  assert.match(html, /lab\.title\s*=\s*fullName/, "JS 需把全名写入 title");

  const topbar = ruleIn(html, ".topbar {");
  assert.ok(!/flex-wrap:\s*wrap/.test(topbar), "页头不得换行");
});

test("R7 小时刻度 sticky 吸顶且不透字（实底 + 8% 底边线 + 圆点）", () => {
  const hour = ruleIn(html, ".ls-hour {");
  assert.match(hour, /position:\s*sticky/, "刻度行需 sticky 吸顶");
  assert.match(hour, /top:\s*0(?:;|\s|\})/, "刻度行需 top:0");
  assert.match(hour, /background:\s*var\(--surface\)/, "sticky 背景需为不透明令牌，覆盖下方内容");
  assert.match(hour, /z-index:\s*[1-9]/, "刻度行需高于日志行");
  assert.match(hour, /border-bottom:\s*1px solid var\(--border\)/, "底边线需为 8% --border");
  assert.ok(!/rgba?\(|#[0-9a-fA-F]{3,8}\b/.test(hour), "刻度行不得出现裸色值");
  assert.match(hour, /margin:[^;]*calc\(-1 \* var\(--sp-3\)\)/, "刻度行需左扩盖住导轨");
  assert.match(hour, /padding:[^;]*var\(--sp-3\)/, "左内边距回补文本对齐");

  const dot = ruleIn(html, ".ls-hour::before");
  assert.match(dot, /border-radius:\s*50%/, "刻度节点需为圆点");
  assert.match(dot, /background:\s*var\(--muted\)/, "节点用令牌着色");
  assert.match(dot, /content:\s*""/, "节点需伪元素生成");
});

test("R8 时间列等宽对齐：系统等宽栈 + tabular-nums + 零字距", () => {
  const t = ruleIn(html, ".ls-time {");
  assert.match(t, /font-family:\s*var\(--font-mono\)/, "需用既有系统等宽栈");
  assert.match(t, /font-variant-numeric:\s*tabular-nums/, "需 tabular-nums 等宽数字");
  assert.match(t, /font-feature-settings:\s*"tnum"\s*1/, "需显式 tnum");
  assert.match(t, /letter-spacing:\s*0(?:;|\s|\})/, "需清零字距");
  assert.match(t, /white-space:\s*nowrap/, "时间不得换行");
  assert.ok(!/@font-face/.test(html), "不得引入二进制字体");
  assert.match(html, /--log-grid:\s*76px 58px 44px minmax\(0,\s*1fr\)/, "四列列宽不得变");
});

test("R9 左侧导轨与三档：≥768 完整、<768 收起、不遮挡不横滚", () => {
  const tl = ruleIn(html, ".records-timeline {");
  assert.match(tl, /padding-left:\s*var\(--sp-3\)/, "容器需给导轨留通道");
  assert.match(tl, /background-image:\s*linear-gradient\(var\(--line\)/, "导轨需用 --line 令牌");
  assert.match(tl, /background-size:\s*1px 100%/, "导轨宽 1px");
  assert.ok(!/(?:^|;)\s*min-width:\s*\d+px/.test(tl), "容器不得写死最小宽度引发横滚");
  assert.ok(!/overflow-x:\s*(?:auto|scroll)/.test(tl), "不得引入横向滚动");

  const mobile = cssBlock(html, "@media (max-width: 768px)");
  assert.match(mobile, /\.records-timeline\s*\{[^}]*padding-left:\s*0/, "<768 收起导轨通道");
  assert.match(mobile, /\.records-timeline\s*\{[^}]*background-image:\s*none/, "<768 隐藏导轨");
  assert.match(mobile, /\.ls-hour::before\s*\{[^}]*display:\s*none/, "<768 隐藏节点");
  assert.match(mobile, /\.ls-hour\s*\{[^}]*margin-left:\s*0/, "<768 刻度行边距复位");
  assert.match(mobile, /grid-template-columns:\s*62px 46px minmax\(0,\s*1fr\)/, "<768 三列不变");
});
