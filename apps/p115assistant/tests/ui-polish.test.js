/**
 * 外观收尾（ui polish）：密度 / 底栏 / 日志溢出 / 滚动布局 / 统一类名
 *
 *   P1 密度统一：.seg 的 padding 必须引用 --density-pad（旧版写死 14px）
 *   P2 <768 底栏不遮挡：.content 有 padding-bottom，且包含 56px + 安全区 + 16px
 *   P3 日志不横向溢出：.ls-line 正文列具备 overflow-wrap
 *   P4 网盘表格改为弹性滚动：不再使用 calc(100dvh - 214px) 魔法数
 *   P5 danger 类名合并：CSS 里不得再有 .btn.danger，模板不得再有 class="btn ... danger"
 *
 * 运行：node --test tests/ui-polish.test.js
 */

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const html = fs.readFileSync(path.join(__dirname, "..", "fnos", "app", "ui", "index.html"), "utf8");

function cssBlockAt(source, opener) {
  const start = source.indexOf(opener);
  assert.ok(start >= 0, "找不到 CSS 块：" + opener);
  let depth = 0;
  for (let i = start; i < source.length; i += 1) {
    if (source[i] === "{") depth += 1;
    else if (source[i] === "}") {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  assert.fail("CSS 块未闭合：" + opener);
}

function ruleBody(source, selector) {
  const re = new RegExp("(?:^|\\n)\\s*" + selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*\\{([^}]*)\\}");
  const m = re.exec(source);
  assert.ok(m, "找不到规则 " + selector);
  return m[1];
}

test("P1 密度统一：.seg padding 引用 --density-pad", () => {
  const seg = ruleBody(html, ".seg");
  assert.match(seg, /padding:\s*var\(--density-pad\)\s+var\(--pad-x\)/, ".seg 应随密度档位变化");
  assert.ok(!/padding:\s*14px/.test(seg), ".seg 不应再写死 14px");
});

test("P2 <768 底栏不遮挡：.content 底部内距含 56px + 安全区", () => {
  const mobile = cssBlockAt(html, "@media (max-width: 767.98px) {");
  const content = ruleBody(mobile, ".content");
  assert.match(
    content,
    /padding-bottom:\s*calc\(56px \+ env\(safe-area-inset-bottom\) \+ 16px\)/,
    "<768 .content 需为固定底栏(56px)预留底部内距"
  );
});

test("P3 日志不横向溢出：.ls-line 正文列有 overflow-wrap", () => {
  const line = ruleBody(html, ".ls-line");
  assert.match(line, /overflow-wrap:\s*anywhere/, ".ls-line 自身应允许断行");
  const msg = ruleBody(html, ".ls-line .ls-msg");
  assert.match(msg, /min-width:\s*0/, "正文单元应允许收缩");
  assert.match(msg, /overflow-wrap:\s*anywhere/, "正文单元应允许任意断行");
});

test("P4 网盘表格为弹性布局，去掉 100dvh 魔法数", () => {
  assert.ok(!/calc\(100dvh - 214px\)/.test(html), "不应再用 calc(100dvh - 214px)");
  assert.ok(!/calc\(100v[hw] - 412px\)/.test(html), "不应再用 calc(100vh - 412px)");
  assert.ok(
    /#tab-drive[^}]*\.table-wrap\s*\{[^}]*flex:\s*1 1 auto/.test(html),
    "表格滚动层应由 flex 链分配高度"
  );
  assert.ok(/#tab-drive:not\(\[hidden\]\)/.test(html), "#tab-drive 应进入单层滚动链");
});

test("P5 danger 类名已合并，无旧式 class=\"btn ... danger\"", () => {
  assert.ok(!/\.btn\.danger\b/.test(html), "CSS 不应再有 .btn.danger");
  assert.ok(!/class="btn danger"/.test(html), "模板不应再有 class=\"btn danger\"");
  assert.ok(!/class="btn btn-(?:sm|mini) danger"/.test(html), "模板不应再有旧式 danger 组合");
  assert.match(html, /\.btn\.btn-danger\s*\{/, "应保留统一后的 .btn.btn-danger");
});
