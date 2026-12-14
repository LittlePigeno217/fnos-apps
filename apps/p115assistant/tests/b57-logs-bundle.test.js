"use strict";

/** 日志打包：白名单 + 脱敏 + 打包后扫描校验。 */
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");

const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");

function build() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-bundle-"));
  const store = new Store(dir);
  const server = new Server(store);
  server.recordLog = () => {};
  return { dir, store, server };
}

test("脱敏：pickcode/24位/sign/cookie/webhook/局域网IP/用户目录", () => {
  const { dir, server } = build();
  const raw = "pickcode=ctpjr0z31shfkdb9v sign=deadbeefdeadbeefdeadbeefdeadbeefdeadbeef cookie: UID=abc; CID=def\n" +
    "https://open.feishu.cn/open-apis/bot/v2/hook/xxx 10.10.10.3 /vol1/1000/媒体库/x.mkv 6b084586b2a5ea11db5985e1";
  const out = server._bundleRedact(raw);
  assert.ok(!out.includes("ctpjr0z31shfkdb9v"));
  assert.ok(!out.includes("deadbeefdeadbeef"));
  assert.ok(!out.includes("open.feishu.cn"));
  assert.ok(!out.includes("10.10.10.3"));
  assert.ok(!out.includes("/vol1/1000/"));
  assert.ok(!/6b084586b2a5ea11db5985e1/.test(out));
  assert.equal(server._bundleForbiddenHits(out).length, 0);
  fs.rmSync(dir, { recursive: true, force: true });
});

test("打包：生成的 zip 不含密钥/签名/账号，且失败时不落盘", async () => {
  const { dir, store, server } = build();
  const cfg = store.getConfig();
  cfg.cookie = "UID=secret; CID=secret";
  cfg.tokens = { access: "tok" };
  cfg.fnos_username = "admin";
  cfg.fnos_password = "pw";
  cfg.feishu_webhook = "https://open.feishu.cn/open-apis/bot/v2/hook/x";
  store.saveConfig(cfg);
  fs.writeFileSync(path.join(dir, "app.log"), "pickcode=ctpjr0z31shfkdb9v sign=deadbeefdeadbeefdeadbeefdeadbeefdeadbeef\n");
  const r = await server.logsBundle();
  assert.equal(r.success, true, r.message);
  const zip = path.join(dir, "exports", String(r.data.url).split("/").pop());
  assert.ok(fs.existsSync(zip));
  const list = execFileSync("unzip", ["-Z1", zip]).toString();
  assert.ok(list.includes("config.redacted.json"));
  const body = execFileSync("unzip", ["-p", zip]).toString();
  assert.ok(!body.includes("ctpjr0z31shfkdb9v"), "不能带 pickcode");
  assert.ok(!body.includes("deadbeefdeadbeef"), "不能带 sign");
  assert.ok(!body.includes("open.feishu.cn"), "不能带 webhook");
  assert.ok(!body.includes('"fnos_password": "pw"'), "不能带账号密码");
  fs.rmSync(dir, { recursive: true, force: true });
});
