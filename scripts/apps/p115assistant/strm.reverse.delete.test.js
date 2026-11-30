"use strict";
// p115assistant 1.4.8「STRM 反向删除」验收单测（零依赖，node --test）。
//
// 语义：只认本应用生成并记在 strm_records 账本里的 .strm。本地 .strm 消失后，
// 按持久快照里的云端坐标找到同 pickcode 媒体，连同同目录字幕/刮削一起移入
// 115 回收站；目录内已无媒体时删除目录并逐级向上清空空目录，但绝不删映射源根。
//
// 覆盖：
//   a) 开关关闭 → 轮询不发任何云端删除
//   b) 删除本地 .strm → 云端媒体删除一次，快照与账本清理
//   c) 同目录字幕/刮削随媒体一起删除，无关文件不动
//   d) 目录内已无媒体 → 删除目录并向上清理；仍有其他媒体 → 保留目录
//   e) 云端媒体已不存在 → 跳过、不报错、不重复删除
//   f) 映射源根目录永不删除
//   g) .strm 删除后、同一轮处理前恢复 → 不删云端
//   h) 快照持久化：模拟重启后新 watcher 仍能发现停机期间被删的 .strm
//   i) 开关动态启停：开启启动定时器，关闭真正停止（_timer 清空）
//
// 用法：node --test scripts/apps/p115assistant/strm.reverse.delete.test.js

const test = require("node:test");
const assert = require("node:assert");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const SERVER_PATH = path.join(__dirname, "../../../apps/p115assistant/fnos/app/server/server.js");
const { Server } = require(SERVER_PATH);

// 测试用临时目录必须可被 _authorizedLocalPath 放行：清掉宿主机可能存在的静态白名单
delete process.env.TRIM_DATA_ACCESSIBLE_PATHS;
delete process.env.TRIM_DATA_SHARE_PATHS;

// 与 DEFAULT_CONFIG.upload_media_extensions 一致
const MEDIA_EXTS =
  ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.m4a,.flv,.m2ts,.tp,.f4v";

const SOURCE_PATH = "/测试云";
const SOURCE_CID = "c0";

function fileItem(name, fid, pc) {
  return { n: name, fid, pc, size: 1000, fc: "1", t: 1720000000 };
}

function dirItem(name, cid) {
  return { n: name, cid, fid: cid, fc: "0", size: 0, t: 1720000000 };
}

// 假 115 云端：tree[cid] 是目录条目数组；deleteFile 会真正从树里移除条目，
// 删除目录时递归移除整棵子树（等价于 115 回收站里的目录删除）。
function makeClient(tree) {
  const client = {
    deletes: [],   // 每次 deleteFile 的 id 数组，按调用顺序保存
    getDirList: async (cid) => {
      const items = tree[cid];
      if (!items) throw new Error(`目录不存在：${cid}`);
      return items.map((item) => Object.assign({}, item));
    },
    deleteFile: async (ids) => {
      const list = (Array.isArray(ids) ? ids : [ids]).map(String);
      client.deletes.push(list);
      for (const items of Object.values(tree)) {
        for (const id of list) {
          const idx = items.findIndex((item) => String(item.fid || item.cid) === id);
          if (idx < 0) continue;
          const [removed] = items.splice(idx, 1);
          if (removed && removed.fc === "0") removeSubtree(tree, String(removed.cid));
        }
      }
    },
  };
  return client;
}

function removeSubtree(tree, cid) {
  for (const item of tree[cid] || []) {
    if (item && item.fc === "0") removeSubtree(tree, String(item.cid));
  }
  delete tree[cid];
}

function makeStore(mappings) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "p115-rev-del-store-"));
  return {
    dir,
    history: [],
    logs: [],
    _config: {
      upload_media_extensions: MEDIA_EXTS,
      strm_mappings: mappings,
      strm_incremental: true,
      strm_copy_sidecar: false,
      strm_reverse_delete: false,
      strm_delete_poll_seconds: 10,
      relay_port: 3667,
    },
    _records: {},
    getConfig() {
      return Object.assign({}, this._config);
    },
    getRedirectSecret() {
      return "0123456789abcdef0123456789abcdef";
    },
    getStrmRecords() {
      return this._records;
    },
    saveStrmRecords(records) {
      this._records = records;
    },
    appendHistory(entry) {
      this.history.push(entry);
    },
  };
}

function makeMapping(id) {
  return {
    id: id || "m1",
    name: "测试映射",
    source_cid: SOURCE_CID,
    source_path: SOURCE_PATH,
    target_dir: "",
    enabled: true,
  };
}

function makeApi(store, client) {
  const api = new Server(store);
  api._getClient = () => client;   // 隔离真实 U115Client，避免读配置/网络
  api.recordLog = (text, level, type) => store.logs.push({ text, level, type });
  return api;
}

function tmpOut() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "p115-rev-del-out-"));
}

function cleanup(out, store) {
  fs.rmSync(out, { recursive: true, force: true });
  if (store && store.dir) fs.rmSync(store.dir, { recursive: true, force: true });
}

function addStrm(store, out, opts) {
  const mappingId = opts.mappingId || "m1";
  const filePath = path.join(out, opts.rel);
  fs.mkdirSync(path.dirname(filePath), { recursive: true });
  fs.writeFileSync(filePath, `http://127.0.0.1/stream?pc=${opts.pickcode}`);
  store._records[`${mappingId}:${opts.rel}`] = {
    mapping_id: mappingId,
    mapping_name: "测试映射",
    rel: opts.rel,
    path: filePath,
    name: opts.name,
    size: 1000,
    mtime: 1720000000,
    pickcode: opts.pickcode,
    cloud_path: opts.cloudPath,
    cloud_dir: opts.cloudDir,
    source_cid: SOURCE_CID,
    target_dir: out,
    synced_at: 1,
    verify_state: "",
    verify_at: 0,
  };
  return filePath;
}

function readSnapshot(store) {
  const file = path.join(store.dir, "strm_watch_snapshot.json");
  if (!fs.existsSync(file)) return null;
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

// 单轮执行：_tick 自身有 _running 闸门，测试里显式置位并在结束后复位。
async function runTick(api) {
  const watcher = api._strmDeleteWatcher;
  watcher._running = true;
  try {
    await watcher._tick();
  } finally {
    watcher._running = false;
  }
}

function flatDeletes(client) {
  return client.deletes.reduce((all, ids) => all.concat(ids), []);
}

test("a) 开关关闭 → 轮询不发任何云端删除", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    await runTick(api);   // 先在文件仍存在时建好快照
    assert.strictEqual(readSnapshot(store)[strmPath].pickcode, "pc-e01");

    store._config.strm_reverse_delete = false;   // 关闭开关
    fs.unlinkSync(strmPath);
    await runTick(api);

    assert.strictEqual(client.deletes.length, 0, "开关关闭时不得删除云端任何内容");
    assert.ok(tree.c1.some((item) => item.fid === "f-e01"), "云端媒体应仍在");
    assert.ok(readSnapshot(store)[strmPath], "开关关闭时快照不被处理（保持原样）");
  } finally {
    cleanup(out, store);
  }
});

test("b) 删除本地 .strm → 云端媒体删除一次，快照与账本清理", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    await runTick(api);
    fs.unlinkSync(strmPath);
    await runTick(api);

    const deleted = flatDeletes(client);
    assert.strictEqual(deleted.filter((id) => id === "f-e01").length, 1, "媒体应只删一次");
    assert.deepStrictEqual(client.deletes, [["f-e01"]], "只调用一次 deleteFile，且仅媒体");
    assert.ok(!tree.c1.some((item) => item.fid === "f-e01"), "云端媒体应已移除");
    assert.ok(tree.c1.some((item) => item.fid === "f-e02"), "目录内其他媒体不得受影响");
    assert.deepStrictEqual(readSnapshot(store), {}, "快照应清空");
    assert.deepStrictEqual(store._records, {}, "strm_records 账本应清理");
    assert.match(api._strmDeleteWatcher._lastResult, /删除 1/);

    const entry = store.history.find((h) => h && h.type === "strm" && h.title === "反向删除");
    assert.ok(entry, "应写入一条「反向删除」历史");
    assert.strictEqual(entry.ok, true);
    assert.match(entry.detail, /删除 1 个媒体/);
    assert.ok(store.logs.some((l) => l.level === "WARN" && l.type === "STRM" && /反向删除/.test(l.text)),
      "应记录 WARN/STRM 日志");
  } finally {
    cleanup(out, store);
  }
});

test("c) 同目录字幕/刮削随媒体一起删除，无关文件不动", async () => {
  const out = tmpOut();
  const sidecars = [
    fileItem("E01.srt", "s-srt", "pc-srt"),
    fileItem("E01.ass", "s-ass", "pc-ass"),
    fileItem("E01.ssa", "s-ssa", "pc-ssa"),
    fileItem("E01.sup", "s-sup", "pc-sup"),
    fileItem("E01.vtt", "s-vtt", "pc-vtt"),
    fileItem("E01.nfo", "s-nfo", "pc-nfo"),
    fileItem("E01.jpg", "s-jpg", "pc-jpg"),
    fileItem("poster.png", "s-poster", "pc-poster"),
    fileItem("fanart.webp", "s-fanart", "pc-fanart"),
    fileItem("backdrop.jpg", "s-backdrop", "pc-backdrop"),
    fileItem("folder.png", "s-folder", "pc-folder"),
    fileItem("movie.nfo", "s-movie", "pc-movie"),
    fileItem("tvshow.nfo", "s-tvshow", "pc-tvshow"),
    fileItem("season1.nfo", "s-season", "pc-season"),
  ];
  const keep = [fileItem("E02.mkv", "f-e02", "pc-e02"), fileItem("notes.txt", "f-notes", "pc-notes")];
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01")].concat(sidecars, keep),
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    await runTick(api);
    fs.unlinkSync(strmPath);
    await runTick(api);

    const deleted = flatDeletes(client);
    assert.deepStrictEqual(client.deletes.length, 1, "媒体与附属应在同一批一次删除");
    assert.ok(deleted.includes("f-e01"), "媒体应删除");
    for (const item of sidecars) {
      assert.ok(deleted.includes(item.fid), `同名附属应删除：${item.n}`);
      assert.ok(!tree.c1.some((x) => x.fid === item.fid), `云端应移除：${item.n}`);
    }
    assert.ok(!deleted.includes("f-e02"), "其他媒体不得删除");
    assert.ok(!deleted.includes("f-notes"), "无关文件不得删除");
    assert.ok(tree.c1.some((x) => x.fid === "f-e02"), "目录仍有媒体 → 目录保留");
  } finally {
    cleanup(out, store);
  }
});

test("d) 目录内已无媒体 → 删除目录并向上清理；仍有其他媒体 → 保留目录", async () => {
  // d1：媒体所在目录只剩空壳 → 删除该目录，源根保留
  {
    const out = tmpOut();
    const tree = {
      [SOURCE_CID]: [dirItem("剧集A", "c1")],
      c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E01.srt", "f-srt", "pc-srt")],
    };
    const client = makeClient(tree);
    const store = makeStore([makeMapping()]);
    const api = makeApi(store, client);
    try {
      store._config.strm_reverse_delete = true;
      const strmPath = addStrm(store, out, {
        rel: "剧集A/E01.strm",
        name: "E01.mkv",
        pickcode: "pc-e01",
        cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
        cloudDir: `${SOURCE_PATH}/剧集A`,
      });
      await runTick(api);
      fs.unlinkSync(strmPath);
      await runTick(api);

      assert.ok(!tree.c1, "已无媒体的剧集目录应被删除");
      assert.ok(Array.isArray(tree[SOURCE_CID]), "映射源根必须保留");
      assert.ok(!tree[SOURCE_CID].some((item) => item.cid === "c1"), "源根下不得残留已删目录");
      assert.ok(!flatDeletes(client).includes(SOURCE_CID), "源根不得进入删除列表");
      assert.match(api._strmDeleteWatcher._lastResult, /删除 1/);
    } finally {
      cleanup(out, store);
    }
  }

  // d2：目录还有别的媒体 → 只删媒体与附属，目录保留
  {
    const out = tmpOut();
    const tree = {
      [SOURCE_CID]: [dirItem("剧集A", "c1")],
      c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
    };
    const client = makeClient(tree);
    const store = makeStore([makeMapping()]);
    const api = makeApi(store, client);
    try {
      store._config.strm_reverse_delete = true;
      const strmPath = addStrm(store, out, {
        rel: "剧集A/E01.strm",
        name: "E01.mkv",
        pickcode: "pc-e01",
        cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
        cloudDir: `${SOURCE_PATH}/剧集A`,
      });
      await runTick(api);
      fs.unlinkSync(strmPath);
      await runTick(api);

      assert.ok(tree.c1 && tree.c1.some((item) => item.fid === "f-e02"), "仍有媒体 → 目录保留");
      assert.ok(!flatDeletes(client).includes("c1"), "不得删除仍有媒体的目录");
    } finally {
      cleanup(out, store);
    }
  }

  // d3：多级目录逐级向上清理，止于映射源根
  {
    const out = tmpOut();
    const tree = {
      [SOURCE_CID]: [dirItem("剧集A", "c1")],
      c1: [dirItem("Season1", "c2")],
      c2: [fileItem("E01.mkv", "f-e01", "pc-e01")],
    };
    const client = makeClient(tree);
    const store = makeStore([makeMapping()]);
    const api = makeApi(store, client);
    try {
      store._config.strm_reverse_delete = true;
      const strmPath = addStrm(store, out, {
        rel: "剧集A/Season1/E01.strm",
        name: "E01.mkv",
        pickcode: "pc-e01",
        cloudPath: `${SOURCE_PATH}/剧集A/Season1/E01.mkv`,
        cloudDir: `${SOURCE_PATH}/剧集A/Season1`,
      });
      await runTick(api);
      fs.unlinkSync(strmPath);
      await runTick(api);

      assert.ok(!tree.c2, "媒体目录应删除");
      assert.ok(!tree.c1, "空的上层目录应继续向上删除");
      assert.ok(Array.isArray(tree[SOURCE_CID]) && tree[SOURCE_CID].length === 0,
        "映射源根必须保留（即使已空）");
      const deleted = flatDeletes(client);
      assert.ok(!deleted.includes(SOURCE_CID), "源根不得进入删除列表");
    } finally {
      cleanup(out, store);
    }
  }
});

test("e) 云端媒体已不存在 → 跳过、不报错、不重复删除", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    await runTick(api);
    // 云端媒体已被别处删除（或改名），本地 .strm 随后被删
    tree.c1 = [];
    fs.unlinkSync(strmPath);
    await runTick(api);

    assert.strictEqual(client.deletes.length, 0, "云端已不存在时不得发起删除");
    assert.match(api._strmDeleteWatcher._lastResult, /删除 0，跳过 1，失败 0/);
    assert.deepStrictEqual(readSnapshot(store), {}, "快照应清理");
    assert.deepStrictEqual(store._records, {}, "账本应清理");

    // 第二轮不得重复处理同一个已消失的候选
    await runTick(api);
    assert.strictEqual(client.deletes.length, 0, "不得重复删除");
    assert.match(api._strmDeleteWatcher._lastResult, /删除 0，跳过 0，失败 0/);
  } finally {
    cleanup(out, store);
  }
});

test("f) 映射源根目录永不删除", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [fileItem("根目录.mp4", "f-root", "pc-root")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "根目录.strm",
      name: "根目录.mp4",
      pickcode: "pc-root",
      cloudPath: `${SOURCE_PATH}/根目录.mp4`,
      cloudDir: SOURCE_PATH,
    });
    await runTick(api);
    fs.unlinkSync(strmPath);
    await runTick(api);

    const deleted = flatDeletes(client);
    assert.ok(deleted.includes("f-root"), "源根下的媒体可删除");
    assert.ok(!deleted.includes(SOURCE_CID), "源根目录本身永不删除");
    assert.ok(Array.isArray(tree[SOURCE_CID]), "源根必须仍在（即使已空）");
    assert.strictEqual(tree[SOURCE_CID].length, 0);
  } finally {
    cleanup(out, store);
  }
});

test("g) .strm 删除后、同一轮处理前恢复 → 不删云端", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    await runTick(api);

    fs.unlinkSync(strmPath);           // 用户删除
    fs.writeFileSync(strmPath, "http://127.0.0.1/stream?pc=pc-e01-restored");  // 又在同一轮前恢复
    await runTick(api);

    assert.strictEqual(client.deletes.length, 0, "本地 .strm 已恢复 → 不得删除云端");
    assert.ok(tree.c1.some((item) => item.fid === "f-e01"), "云端媒体应保持原样");
    assert.ok(readSnapshot(store)[strmPath], "恢复的文件继续留在快照中");
  } finally {
    cleanup(out, store);
  }
});

test("h) 快照持久化：重启后新 watcher 仍能发现停机期间被删的 .strm", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
  };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = addStrm(store, out, {
      rel: "剧集A/E01.strm",
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
    });
    const api1 = makeApi(store, client);
    await runTick(api1);
    assert.ok(readSnapshot(store)[strmPath], "快照应已落盘");

    // 模拟应用停机期间用户删除了 .strm
    fs.unlinkSync(strmPath);

    // 模拟重启：全新 Server 实例，只能从磁盘快照恢复跟踪
    const api2 = makeApi(store, client);
    assert.strictEqual(api2._strmDeleteWatcher._snapshot, null, "新实例尚未加载快照");
    await runTick(api2);

    assert.deepStrictEqual(client.deletes, [["f-e01"]], "重启后仍应按快照删除云端媒体");
    assert.deepStrictEqual(readSnapshot(store), {}, "处理完成后快照应清理");
  } finally {
    cleanup(out, store);
  }
});

test("i) 开关动态启停：开启启动定时器，关闭真正停止", async () => {
  const out = tmpOut();
  const store = makeStore([makeMapping()]);
  const client = makeClient({ [SOURCE_CID]: [] });
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    api._syncStrmDeleteWatcher();
    assert.strictEqual(api._strmDeleteWatcher._running, true, "开启后应运行");
    assert.ok(api._strmDeleteWatcher._timer, "应存在轮询定时器");

    store._config.strm_reverse_delete = false;
    api._syncStrmDeleteWatcher();
    assert.strictEqual(api._strmDeleteWatcher._running, false, "关闭后应停止");
    assert.strictEqual(api._strmDeleteWatcher._timer, null, "关闭后定时器必须清空");
    assert.strictEqual(api.strmDeleteStatus().data.running, false);
  } finally {
    cleanup(out, store);
  }
});
