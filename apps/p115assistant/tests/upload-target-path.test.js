"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { Store } = require("../fnos/app/server/store");
const { Server } = require("../fnos/app/server/server");
const { U115Client } = require("../fnos/app/server/client");

const basePath = "/媒体库/已整理";
const leafPath = basePath + "/_selftest_fixture";

function setup(t, { exists = true, failCreate = false } = {}) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "p115-target-path-"));
  const source = path.join(tmp, "source");
  fs.mkdirSync(source);
  for (const name of ["a.mkv", "b.mkv"]) fs.writeFileSync(path.join(source, name), "fixture");
  const store = new Store(tmp);
  store.updateConfig({ enabled: true, upload_media_extensions: ".mkv", upload_delete_source: false });
  const server = new Server(store);
  t.after(() => {
    server._strmDeleteWatcher.stop();
    server._fileWatcher.stop();
    if (server._intentSweepTimer) clearTimeout(server._intentSweepTimer);
    fs.rmSync(tmp, { recursive: true, force: true });
  });
  const queued = [], listed = [], made = [], uploaded = [], cidLookups = [];
  server._uploadWorker.submit = job => queued.push(job);
  server._riskSleep = async () => {};
  server._riskLimited = () => false;
  // 用真实 ensureRemoteDir，仅模拟目录查询、创建及上传的远端边界。
  const client = new U115Client({});
  const directories = new Map([["0/媒体库", "11"], ["11/已整理", "21"]]);
  if (exists) directories.set("21/_selftest_fixture", "31");
  client.newAccessLimitState = () => ({});
  client.runWithAccessLimitState = (_state, fn) => fn();
  client._findOpenDirectory = async (cid, name) => {
    listed.push([cid, name]);
    const id = directories.get(cid + "/" + name);
    return id ? {cid:id,fc:"0",name} : null;
  };
  client._request = async (method, route, opts) => {
    assert.equal(method, "POST"); assert.equal(route, "/open/folder/add");
    made.push([opts.data.pid, opts.data.file_name]);
    if (failCreate) throw new Error("mock 创建失败");
    directories.set(opts.data.pid + "/" + opts.data.file_name, "31");
    return { data: { file_id: "31" } };
  };
  client.getItemById = async cid => {
    cidLookups.push(cid); assert.equal(cid, "21");
    return {fileid:cid,path:basePath,type:"dir"};
  };
  client.uploadFile = async (dir, filename) => {
    uploaded.push([dir.fileid, dir.path, path.basename(filename)]);
    return {success:true,reused:false};
  };
  server._getClient = () => client;
  const submit = args => server.uploadOnce({source,target_cid:"21",...args});
  const run = async args => {
    assert.deepEqual(submit(args).data, {queued:true,source,target_cid:"21"});
    assert.equal(queued.length, 1);
    return server._runWorkerJob(queued.shift());
  };
  return {server,client,store,source,submit,run,queued,listed,made,uploaded,cidLookups};
}

const destinations = (cid, dir) => [[cid, dir, "a.mkv"], [cid, dir, "b.mkv"]];

test("指定 target_path：按完整路径上传，不落 target_cid 所在根", async t => {
  const h = setup(t);
  assert.match(await h.run({target_path:leafPath}), /新增 2/);
  assert.deepEqual(h.uploaded, destinations("31", leafPath));
  assert.deepEqual(h.cidLookups, []);
  assert.deepEqual(h.made, []);
  assert.deepEqual(h.listed, [["0","媒体库"], ["11","已整理"], ["21","_selftest_fixture"]]);
});

test("子目录不存在：用现有客户端创建后再上传", async t => {
  const h = setup(t, { exists:false });
  assert.match(await h.run({target_path:leafPath}), /新增 2/);
  assert.deepEqual(h.made, [["21","_selftest_fixture"]]);
  assert.deepEqual(h.uploaded, destinations("31", leafPath));
});

test("目标目录创建失败：整批中止，零上传，不回退 CID 或根目录", async t => {
  const h = setup(t, { exists:false, failCreate:true });
  assert.match(await h.run({target_path:leafPath}), /mock 创建失败.*本批上传已中止/);
  assert.deepEqual(h.made, [["21","_selftest_fixture"]]);
  assert.deepEqual(h.cidLookups, []); assert.deepEqual(h.uploaded, []);
  assert.ok(h.store.getHistory().some(row => row.type === "upload" && row.ok === false && /mock 创建失败/.test(row.detail)));
});

test("未给 target_path：仍按原 target_cid 上传", async t => {
  const h = setup(t);
  assert.match(await h.run({}), /新增 2/);
  assert.deepEqual(h.cidLookups, ["21"]);
  assert.deepEqual(h.uploaded, destinations("21", basePath));
});

test("格式错误的显式路径直接拒绝，不入队", t => {
  const h = setup(t);
  for (const target_path of [null, "", "folder", "/媒体库/../已整理", "/媒体库\\子目录", "/媒体库\x00子目录"]) {
    const r = h.submit({target_path});
    assert.equal(r.success, false); assert.match(r.message, /target_path 必须/);
  }
  assert.deepEqual(h.queued, []); assert.deepEqual(h.uploaded, []);
});

test("即使目录助手错回根 CID 也拒绝整批", async t => {
  const h = setup(t);
  h.client.ensureRemoteDir = async p => ({fileid:"0",path:p,type:"dir"});
  assert.match(await h.run({target_path:leafPath}), /目录与上传目标不一致.*本批上传已中止/);
  assert.deepEqual(h.uploaded, []); assert.deepEqual(h.cidLookups, []);
});

test("带相对结构的源文件：远端子目录错误复用目标 CID 时中止本批", async t => {
  const h = setup(t);
  fs.mkdirSync(path.join(h.source, "0nested"));
  fs.writeFileSync(path.join(h.source, "0nested", "nested.mkv"), "fixture");
  const find = h.client._findOpenDirectory;
  h.client._findOpenDirectory = (cid, name) => name === "0nested" ? {cid:"31",fc:"0"} : find(cid,name);
  assert.match(await h.run({target_path:leafPath}), /子目录解析回到目标根目录.*本批上传已中止/);
  assert.deepEqual(h.uploaded, []);
});
