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
  // 1.5.0 增量清理新增「本轮新增」保护（mtime 晚于同步开始时刻 5 秒内不删）；
  // 夹具统一回拨 mtime，保持「这些是历史存量 .strm」的语义。
  const oldTime = new Date(1600000000000);
  fs.utimesSync(filePath, oldTime, oldTime);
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
    watcher._closeWatchers();   // 关掉本轮同步建立的目录监听，避免测试进程被句柄挂住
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

// ─────────────────────────────────────────────────────────────────────────────
// 1.4.9：事件驱动 + 墓碑 + 每日全量重写修复
// ─────────────────────────────────────────────────────────────────────────────

function mediaExtsSet() {
  return new Set(MEDIA_EXTS.split(",").map((ext) => ext.trim().toLowerCase()));
}

function readTombstones(store) {
  const file = path.join(store.dir, "strm_delete_tombstones.json");
  if (!fs.existsSync(file)) return null;
  return JSON.parse(fs.readFileSync(file, "utf8"));
}

function addTombstone(api, strmPath, opts) {
  const entry = {
    mapping_id: opts.mappingId || "m1",
    name: opts.name,
    pickcode: opts.pickcode,
    cloud_dir: opts.cloudDir,
    cloud_path: opts.cloudPath,
    source_cid: SOURCE_CID,
    target_dir: opts.targetDir || "",
  };
  return api._strmDeleteWatcher._addTombstone(strmPath, entry);
}

function strmContent(baseUrl, pickcode, expires, sign) {
  return `${baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?pickcode=${encodeURIComponent(pickcode)}` +
    `&file_name=E01.mkv&expires=${expires}&sign=${sign || "deadbeef"}\n`;
}

async function runSync(api, client, out, options) {
  const mapping = makeMapping((options && options.mappingId) || "m1");
  return api._runStrmMapping(
    client,
    mapping,
    SOURCE_CID,
    out,
    (options && options.baseUrl) || "http://nas:3667",
    true,
    mediaExtsSet()
  );
}

test("1.4.9-a) 目录事件（unlink）→ 300ms 复核后立即写墓碑", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [dirItem("剧集A", "c1")], c1: [fileItem("E01.mkv", "f-e01", "pc-e01")] };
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
    fs.unlinkSync(strmPath);

    // 直接喂 watcher 事件回调（等价 fs.watch 的 rename/unlink 事件）
    api._strmDeleteWatcher._onWatchEvent(out, "rename", "剧集A/E01.strm");
    assert.strictEqual(api._strmDeleteWatcher.tombstoneFor(strmPath), null,
      "防抖窗口内不得提前写墓碑");
    await new Promise((resolve) => setTimeout(resolve, 450));

    const tombstone = api._strmDeleteWatcher.tombstoneFor(strmPath);
    assert.ok(tombstone, "事件静默后应立即生成墓碑");
    assert.strictEqual(tombstone.pickcode, "pc-e01", "墓碑应带云端坐标");
    assert.strictEqual(tombstone.cloud_dir, `${SOURCE_PATH}/剧集A`);
    assert.strictEqual(tombstone.state, "pending");
    assert.strictEqual(tombstone.attempts, 0);
    assert.strictEqual(client.deletes.length, 0, "_running=false 时不应在测试里处理云端");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-b) 存在墓碑 → 同步不写回被删除的 .strm（不复活）", async () => {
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
    const strmPath = path.join(out, "剧集A/E01.strm");
    addTombstone(api, strmPath, {
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
      targetDir: out,
    });

    const counts = await runSync(api, client, out);

    assert.ok(!fs.existsSync(strmPath), "墓碑保护：同步不得写回 .strm");
    assert.ok(fs.existsSync(path.join(out, "剧集A/E02.strm")), "其他文件正常生成");
    assert.ok(counts.skipped >= 1, "被墓碑拦下的写入应计入 skipped");
    assert.ok(api._strmDeleteWatcher.tombstoneFor(strmPath), "同步不得删除墓碑（由监听器独占）");
    assert.strictEqual(client.deletes.length, 0, "同步本身不得触发云端删除");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-c) 墓碑处理成功 → 云端媒体删除、墓碑移除", async () => {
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
    const strmPath = path.join(out, "剧集A/E01.strm");
    addTombstone(api, strmPath, {
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
      targetDir: out,
    });

    await runTick(api);

    assert.deepStrictEqual(client.deletes, [["f-e01"]], "应按墓碑删除云端媒体");
    assert.strictEqual(api._strmDeleteWatcher.tombstoneFor(strmPath), null, "成功后墓碑应移除");
    assert.deepStrictEqual(readTombstones(store), {}, "墓碑文件应清空");
    assert.match(api._strmDeleteWatcher._lastResult, /删除 1/);
    const entry = store.history.find((h) => h && h.title === "反向删除");
    assert.ok(entry && entry.ok === true, "应写成功历史");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-d) 墓碑处理失败 → 保留墓碑、累加 attempts，满 5 次标 failed", async () => {
  const out = tmpOut();
  const client = makeClient({ [SOURCE_CID]: [] });
  client.getDirList = async () => { throw new Error("115 接口超时"); };
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = path.join(out, "剧集A/E01.strm");
    addTombstone(api, strmPath, {
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
      targetDir: out,
    });

    await runTick(api);
    let tombstone = api._strmDeleteWatcher.tombstoneFor(strmPath);
    assert.ok(tombstone, "失败后墓碑必须保留");
    assert.strictEqual(tombstone.attempts, 1, "失败应累加 attempts");
    assert.strictEqual(tombstone.state, "pending", "未满 5 次仍为 pending");
    assert.match(tombstone.last_error, /115 接口超时/);
    assert.match(api._strmDeleteWatcher._lastResult, /失败 1/);

    for (let i = 0; i < 4; i += 1) await runTick(api);
    tombstone = api._strmDeleteWatcher.tombstoneFor(strmPath);
    assert.strictEqual(tombstone.attempts, 5);
    assert.strictEqual(tombstone.state, "failed", "满 5 次应标 failed 等待手动重试");
    assert.ok(store.history.some((h) => h && h.title === "反向删除失败" && h.ok === false),
      "应写失败历史");
    assert.ok(store.logs.some((l) => l.level === "WARN" && /手动重试/.test(l.text)));

    const status = api.strmDeleteStatus().data;
    assert.deepStrictEqual(status.tombstones, { pending: 0, failed: 1 }, "状态应区分 pending/failed");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-e) .strm 的 expires 仍 >3 天 → 同步跳过重写（mtime 不变）", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [fileItem("E01.mkv", "f-e01", "pc-e01")] };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    const baseUrl = "http://nas:3667";
    await runSync(api, client, out, { baseUrl });
    const strmPath = path.join(out, "E01.strm");
    assert.ok(fs.existsSync(strmPath), "首轮应生成 .strm");

    // 签名不同但 expires 仍在 5 天后：应视为内容未变化
    const freshExpires = Math.floor(Date.now() / 1000) + 5 * 86400;
    fs.writeFileSync(strmPath, strmContent(baseUrl, "pc-e01", freshExpires));
    const oldTime = new Date(1600000000000);
    fs.utimesSync(strmPath, oldTime, oldTime);

    const counts = await runSync(api, client, out, { baseUrl });

    assert.strictEqual(counts.added, 0);
    assert.strictEqual(counts.updated, 0, "expires 仍新鲜时不得重写");
    assert.strictEqual(counts.skipped, 1);
    assert.ok(Math.abs(fs.statSync(strmPath).mtimeMs - oldTime.getTime()) < 1000,
      "文件 mtime 应保持不变");
    assert.ok(fs.readFileSync(strmPath, "utf8").includes(`expires=${freshExpires}`),
      "原内容应保留");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-f) .strm 的 expires 临近（<3 天）→ 同步重写", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [fileItem("E01.mkv", "f-e01", "pc-e01")] };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    const baseUrl = "http://nas:3667";
    await runSync(api, client, out, { baseUrl });
    const strmPath = path.join(out, "E01.strm");
    const nearExpires = Math.floor(Date.now() / 1000) + 86400;
    fs.writeFileSync(strmPath, strmContent(baseUrl, "pc-e01", nearExpires));
    const oldTime = new Date(1600000000000);
    fs.utimesSync(strmPath, oldTime, oldTime);

    const counts = await runSync(api, client, out, { baseUrl });

    assert.strictEqual(counts.updated, 1, "临近过期应重写");
    assert.strictEqual(counts.skipped, 0);
    const content = fs.readFileSync(strmPath, "utf8");
    assert.ok(!content.includes(`expires=${nearExpires}`), "应替换为新的有效期");
    assert.ok(content.includes(`expires=${api._redirectSignExpires()}`));
    assert.ok(fs.statSync(strmPath).mtimeMs > oldTime.getTime() + 1000, "mtime 应更新");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-g) 同步自身增量清理删掉的 .strm 不产生墓碑", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [fileItem("E01.mkv", "f-e01", "pc-e01")] };
  const client = makeClient(tree);
  const store = makeStore([makeMapping()]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const stalePath = addStrm(store, out, {
      rel: "旧剧集/已失效.strm",
      name: "已失效.mkv",
      pickcode: "pc-stale",
      cloudPath: `${SOURCE_PATH}/旧剧集/已失效.mkv`,
      cloudDir: `${SOURCE_PATH}/旧剧集`,
    });

    await runSync(api, client, out);

    assert.ok(!fs.existsSync(stalePath), "云端已不存在的 .strm 应被增量清理");
    // 模拟目录监听对这次 unlink 的迟到事件：自清理标记应吞掉它
    api._strmDeleteWatcher._handleSettledPath(stalePath);
    assert.strictEqual(api._strmDeleteWatcher.tombstoneFor(stalePath), null,
      "同步自身清理不得生成墓碑");
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-h) strm_reverse_retry 立即处理 pending 墓碑", async () => {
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
    const strmPath = path.join(out, "剧集A/E01.strm");
    addTombstone(api, strmPath, {
      name: "E01.mkv",
      pickcode: "pc-e01",
      cloudPath: `${SOURCE_PATH}/剧集A/E01.mkv`,
      cloudDir: `${SOURCE_PATH}/剧集A`,
      targetDir: out,
    });

    const res = await api.strmReverseRetry();

    assert.strictEqual(res.success, true, res.message);
    assert.deepStrictEqual(res.data, { processed: 1, deleted: 1, skipped: 0, failed: 0 });
    // 该剧集目录内只剩这一集 → 媒体删除后空目录一并清理
    assert.deepStrictEqual(client.deletes, [["f-e01"], ["c1"]]);
    assert.strictEqual(api._strmDeleteWatcher.tombstoneFor(strmPath), null);
  } finally {
    cleanup(out, store);
  }
});

test("1.4.9-i) 目录监听不可用（ENOSPC）→ 退回轮询、不抛异常", async () => {
  const out = tmpOut();
  const store = makeStore([makeMapping()]);
  const client = makeClient({ [SOURCE_CID]: [] });
  const api = makeApi(store, client);
  const watcher = api._strmDeleteWatcher;
  const originalWatch = fs.watch;
  try {
    const mapping = makeMapping();
    mapping.target_dir = out;
    store._config.strm_mappings = [mapping];
    store._config.strm_reverse_delete = true;

    fs.watch = () => { throw new Error("ENOSPC: inotify watch limit reached"); };
    assert.doesNotThrow(() => api._syncStrmDeleteWatcher(), "监听失败不得冒泡");

    assert.strictEqual(watcher._running, true, "应退回轮询继续运行");
    assert.ok(watcher._timer, "轮询定时器应存在");
    const status = api.strmDeleteStatus().data;
    assert.strictEqual(status.running, true);
    assert.strictEqual(status.watching.length, 1);
    assert.strictEqual(status.watching[0].dir, path.resolve(out));
    assert.strictEqual(status.watching[0].ok, false);
    assert.match(status.watching[0].error, /ENOSPC/);

    await watcher._tick();   // 轮询路径仍可正常工作
  } finally {
    fs.watch = originalWatch;
    watcher.stop();
    cleanup(out, store);
  }
});

// ─────────────────────────────────────────────────────────────────────────────
// 1.5.0：以磁盘为准的快照 + 逐目录监听 + 写入即记账 + 清理时间保护
// ─────────────────────────────────────────────────────────────────────────────

function redirectStrm(baseUrl, pickcode, name) {
  const qs = new URLSearchParams({
    pickcode,
    file_name: name,
    expires: Math.floor(Date.now() / 1000) + 5 * 86400,
    sign: "deadbeef",
  });
  return `${baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?${qs.toString()}\n`;
}

test("1.5.0-a) 无账本 .strm：解析内容坐标并按映射源路径反推云目录，删除后正确反删", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("E02.mkv", "f-e02", "pc-e02")],
  };
  const client = makeClient(tree);
  const mapping = makeMapping();
  mapping.target_dir = out;
  const store = makeStore([mapping]);
  const api = makeApi(store, client);
  try {
    store._config.strm_reverse_delete = true;
    const strmPath = path.join(out, "剧集A/E01.strm");
    fs.mkdirSync(path.dirname(strmPath), { recursive: true });
    fs.writeFileSync(strmPath, redirectStrm("http://nas:3667", "pc-e01", "E01.mkv"));

    await runTick(api);
    const snap = readSnapshot(store)[strmPath];
    assert.ok(snap, "无账本的 .strm 也必须进入快照");
    assert.strictEqual(snap.pickcode, "pc-e01", "应从内容解析 pickcode");
    assert.strictEqual(snap.name, "E01.mkv", "应从内容解析 file_name");
    assert.strictEqual(snap.source_cid, SOURCE_CID, "source_cid 取映射");
    assert.strictEqual(snap.cloud_dir, `${SOURCE_PATH}/剧集A`, "云目录 = 映射源路径 + 相对子目录");
    assert.strictEqual(snap.unresolved, undefined, "解析成功不得标记 unresolved");

    fs.unlinkSync(strmPath);
    await runTick(api);

    assert.deepStrictEqual(client.deletes, [["f-e01"]], "无账本 .strm 删除后应反删云端媒体");
    assert.ok(tree.c1.some((item) => item.fid === "f-e02"), "同目录其他媒体不得受影响");
    assert.deepStrictEqual(readSnapshot(store), {}, "处理后快照清空");
  } finally {
    cleanup(out, store);
  }
});

test("1.5.0-b) 账本坐标优先于 .strm 内容（内容被篡改也按账本删除）", async () => {
  const out = tmpOut();
  const tree = {
    [SOURCE_CID]: [dirItem("剧集A", "c1")],
    c1: [fileItem("E01.mkv", "f-e01", "pc-e01"), fileItem("坏文件.mkv", "f-evil", "pc-evil")],
  };
  const client = makeClient(tree);
  const mapping = makeMapping();
  mapping.target_dir = out;
  const store = makeStore([mapping]);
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
    fs.writeFileSync(strmPath, redirectStrm("http://nas:3667", "pc-evil", "坏文件.mkv"));

    await runTick(api);
    const snap = readSnapshot(store)[strmPath];
    assert.strictEqual(snap.pickcode, "pc-e01", "快照必须取账本 pickcode，不信任文件内容");
    assert.strictEqual(snap.name, "E01.mkv");

    fs.unlinkSync(strmPath);
    await runTick(api);
    assert.deepStrictEqual(client.deletes, [["f-e01"]], "应按账本坐标删除正确媒体");
    assert.ok(tree.c1.some((item) => item.fid === "f-evil"), "内容里的伪造坐标不得被使用");
  } finally {
    cleanup(out, store);
  }
});

test("1.5.0-c) 内容解析失败且无账本 → unresolved 只记录一次，绝不删除", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [dirItem("剧集A", "c1")], c1: [fileItem("E01.mkv", "f-e01", "pc-e01")] };
  const client = makeClient(tree);
  const mapping = makeMapping();
  mapping.target_dir = out;
  const store = makeStore([mapping]);
  const api = makeApi(store, client);
  const originalWarn = console.warn;
  const warned = [];
  try {
    store._config.strm_reverse_delete = true;
    console.warn = (text) => { warned.push(String(text)); };
    const strmPath = path.join(out, "剧集A/E01.strm");
    fs.mkdirSync(path.dirname(strmPath), { recursive: true });
    fs.writeFileSync(strmPath, "这既不是 URL，也没有 pickcode\n");

    await runTick(api);
    let snap = readSnapshot(store)[strmPath];
    assert.ok(snap, "解析失败也要记录到快照");
    assert.strictEqual(snap.unresolved, true, "必须标记 unresolved");
    assert.strictEqual(warned.filter((line) => line.includes("无法解析")).length, 1,
      "同一路径只告警一次");

    await runTick(api);
    assert.strictEqual(warned.filter((line) => line.includes("无法解析")).length, 1,
      "文件仍在时第二轮不得重复告警");

    fs.unlinkSync(strmPath);
    await runTick(api);
    assert.strictEqual(client.deletes.length, 0, "unresolved 条目绝不能触发云端删除");
    assert.deepStrictEqual(readSnapshot(store), {}, "unresolved 条目消失后从快照移除");
  } finally {
    console.warn = originalWarn;
    cleanup(out, store);
  }
});

test("1.5.0-d) 增量清理时间保护：本轮新增的 .strm 不删，旧文件照删", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [] };   // 云端为空：本地存量 .strm 全部属于失效
  const client = makeClient(tree);
  const mapping = makeMapping();
  mapping.target_dir = out;
  const store = makeStore([mapping]);
  const api = makeApi(store, client);
  try {
    const freshPath = path.join(out, "本轮新增.strm");
    const stalePath = path.join(out, "历史失效.strm");
    fs.writeFileSync(freshPath, redirectStrm("http://nas:3667", "pc-new", "新.mkv"));
    fs.writeFileSync(stalePath, redirectStrm("http://nas:3667", "pc-old", "旧.mkv"));
    const oldTime = new Date(1600000000000);
    fs.utimesSync(stalePath, oldTime, oldTime);

    const counts = await runSync(api, client, out);

    assert.ok(fs.existsSync(freshPath), "本轮新增的 .strm 不得被清理");
    assert.ok(!fs.existsSync(stalePath), "历史失效 .strm 仍应清理");
    assert.strictEqual(counts.removed, 1);
    assert.strictEqual(counts.cleanup_skipped, 1, "跳过的本轮新增应单独计数");
  } finally {
    cleanup(out, store);
  }
});

test("1.5.0-e) 历史 .strm（旧 mtime + 旧记账）仍会被正常清理", async () => {
  const out = tmpOut();
  const tree = { [SOURCE_CID]: [] };
  const client = makeClient(tree);
  const mapping = makeMapping();
  mapping.target_dir = out;
  const store = makeStore([mapping]);
  const api = makeApi(store, client);
  try {
    const stalePath = addStrm(store, out, {
      rel: "旧剧集/已失效.strm",
      name: "已失效.mkv",
      pickcode: "pc-stale",
      cloudPath: `${SOURCE_PATH}/旧剧集/已失效.mkv`,
      cloudDir: `${SOURCE_PATH}/旧剧集`,
    });

    const counts = await runSync(api, client, out);

    assert.ok(!fs.existsSync(stalePath), "旧 .strm 不得因新保护被漏删");
    assert.strictEqual(counts.removed, 1);
    assert.strictEqual(counts.cleanup_skipped, 0);
    assert.strictEqual(store._records["m1:旧剧集/已失效.strm"], undefined, "幽灵账本应清掉");
  } finally {
    cleanup(out, store);
  }
});

test("1.5.0-f) 逐目录 non-recursive 监听：新建子目录下一轮补监听，消失的目录关闭", async () => {
  const out = tmpOut();
  const store = makeStore([makeMapping()]);
  const client = makeClient({ [SOURCE_CID]: [] });
  const api = makeApi(store, client);
  const watcher = api._strmDeleteWatcher;
  const originalWatch = fs.watch;
  const calls = [];
  const fakes = new Map();
  try {
    const mapping = makeMapping();
    mapping.target_dir = out;
    store._config.strm_mappings = [mapping];
    store._config.strm_reverse_delete = true;
    fs.mkdirSync(path.join(out, "剧集A"), { recursive: true });

    fs.watch = function (dir) {
      const handle = {
        dir,
        argCount: arguments.length,
        closed: false,
        on() { return this; },
        close() { this.closed = true; },
      };
      calls.push(handle);
      fakes.set(path.resolve(dir), handle);
      return handle;
    };
    watcher._running = true;
    watcher.syncWatchTargets();
    const watchedDirs = () => Array.from(watcher._watchTargets.keys()).sort();
    assert.deepStrictEqual(watchedDirs(), [path.resolve(out), path.join(path.resolve(out), "剧集A")].sort());
    assert.ok(calls.every((call) => call.argCount === 2), "fs.watch(dir, listener)：必须逐目录 non-recursive（不得传 recursive 选项）");

    const before = calls.length;
    watcher.syncWatchTargets();
    assert.strictEqual(calls.length, before, "目录树未变化时不得重复建监听");

    fs.mkdirSync(path.join(out, "剧集B/Season1"), { recursive: true });
    watcher.syncWatchTargets();
    assert.ok(watchedDirs().includes(path.join(path.resolve(out), "剧集B")), "新增剧集B应补监听");
    assert.ok(watchedDirs().includes(path.join(path.resolve(out), "剧集B/Season1")), "新增Season1应补监听");

    fs.rmdirSync(path.join(out, "剧集B/Season1"));
    fs.rmdirSync(path.join(out, "剧集B"));
    watcher.syncWatchTargets();
    assert.ok(!watchedDirs().includes(path.join(path.resolve(out), "剧集B")), "消失的目录应移出监听表");
    assert.ok(!watchedDirs().includes(path.join(path.resolve(out), "剧集B/Season1")));
    assert.ok(fakes.get(path.join(path.resolve(out), "剧集B")).closed, "消失目录的 watcher 应关闭");
    assert.ok(fakes.get(path.join(path.resolve(out), "剧集B/Season1")).closed);
  } finally {
    fs.watch = originalWatch;
    watcher._running = false;
    watcher._closeWatchers();
    cleanup(out, store);
  }
});
