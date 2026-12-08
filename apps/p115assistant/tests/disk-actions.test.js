"use strict";
/**
 * p115assistant：网盘「新建文件夹 / 重命名」入口 + fnos_login/fnos_forget 下线后的结构断言。
 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const ROOT = path.join(__dirname, "..");
const html = fs.readFileSync(path.join(ROOT, "fnos", "app", "ui", "index.html"), "utf8");
const mainJs = fs.readFileSync(path.join(ROOT, "fnos", "app", "server", "main.js"), "utf8");
const serverJs = fs.readFileSync(path.join(ROOT, "fnos", "app", "server", "server.js"), "utf8");

function extractFn(src, name) {
  const at = src.indexOf("function " + name + "(");
  if (at < 0) throw new Error("not found: " + name);
  let i = src.indexOf("{", at);
  let depth = 0;
  for (let j = i; j < src.length; j += 1) {
    if (src[j] === "{") depth += 1;
    else if (src[j] === "}") {
      depth -= 1;
      if (depth === 0) return src.slice(at, j + 1);
    }
  }
  throw new Error("unbalanced: " + name);
}

const validateSrc = extractFn(html, "validateDiskName");
const validate = new Function("dupBatchStrategy", validateSrc + "\nreturn validateDiskName;")();

test("D1 网盘工具栏有「新建文件夹」与「重命名」两个可见按钮", () => {
  assert.match(html, /id="mkdirBtn"[^>]*onclick="diskMkdirFlow\(\)"/);
  assert.match(html, /id="renameBtn"[^>]*onclick="diskRenameFlow\(\)"/);
  assert.match(html, /新建文件夹/);
  assert.match(html, /重命名/);
  assert.match(html, /id="renameBtn"[^>]*disabled/, "未选中时重命名应禁用");
});

test("D2 两个流程调用既有接口（cid / file_id 契约不变）", () => {
  assert.match(html, /call\("disk_mkdir", "POST",\{\s*cid: cid, name: name \}\)/);
  assert.match(html, /call\("disk_rename", "POST",\{\s*file_id: target\.id, name: name \}\)/);
  assert.match(html, /if \(r\.success\) refreshDrive\(\);/, "成功后刷新当前目录");
});

test("D3 名称校验：空 / 非法字符 / . / .. 全部拒绝，正常名通过", () => {
  assert.equal(validate("").ok, false);
  assert.equal(validate("   ").ok, false);
  assert.equal(validate(".").ok, false);
  assert.equal(validate("..").ok, false);
  for (const bad of ["a/b", "a\\b", "a:b", "a*b", "a?b", 'a"b', "a<b", "a>b", "a|b"]) {
    assert.equal(validate(bad).ok, false, bad);
  }
  const goodName = "第 1 季 合集";
  assert.equal(validate("  " + goodName + "  ").ok, true);
  assert.equal(validate("  " + goodName + "  ").value, goodName);
});

test("D4 名称弹窗可键盘操作（Esc 取消 + Tab 焦点陷阱），并就地提示错误", () => {
  assert.match(html, /aria-labelledby="nameDialogTitle"[^>]*aria-describedby="nameDialogDesc"/);
  assert.match(html, /id="nameDialog" class="qr-overlay" hidden/);
  assert.match(html, /id="nameDialogInput"/);
  const dlg = extractFn(html, "bindNameDialog");
  assert.match(dlg, /ev\.key === "Escape"/);
  assert.match(dlg, /ev\.key !== "Tab"/);
  assert.match(dlg, /ev\.shiftKey && document\.activeElement === first/);
  assert.match(extractFn(html, "submitNameDialog"), /nameDialogHint/);
});

test("D5 选中行驱动重命名（单击选中、目录双击进入）", () => {
  assert.match(html, /function selectDriveRow\(/);
  assert.match(html, /tr\.addEventListener\("dblclick"/);
  assert.match(html, /else makeRowInteractive\(tr, \(\)=>selectDriveRow\(tr, it\)\)/);
});

test("D6 fnos_login / fnos_forget 已从路由与 handler 移除，无悬空引用", () => {
  for (const word of ["fnos_login", "fnos_forget", "fnosLogin", "fnosForget"]) {
    assert.equal(mainJs.indexOf(word), -1, word + " 仍出现在 main.js");
    assert.equal(serverJs.indexOf(word), -1, word + " 仍出现在 server.js");
    assert.equal(html.indexOf(word), -1, word + " 仍出现在页面");
  }
});

test("D7 fnOS 凭据仍被其它功能使用（辅助逻辑保留，未误删）", () => {
  assert.match(serverJs, /publicConfig\.fnos_configured/);
  assert.match(serverJs, /cfg\.fnos_username/);
  assert.match(serverJs, /cfg\.fnos_password/);
});
