"use strict";

/**
 * P0 影子账本（shadow ledger）—— 只读观测层。
 *
 * 目的：在**不改变任何现有行为**的前提下，把系统里分散的四套键空间
 *   1. strm_records（`mappingId:rel`）
 *   2. 上传账本（本地绝对路径）
 *   3. 反向删除墓碑（绝对 .strm 路径）
 *   4. 反向删除快照（绝对 .strm 路径）
 * 推导成统一的「条目（item）」视图，并输出状态分布、弱锚占比、UNRESOLVED 分布。
 *
 * 硬约定（P0 阶段）：
 *   - 本模块**只读**：不写 config、不写任何既有账本、不调 115、不删任何文件。
 *   - 唯一写盘是 `<data>/shadow_items.json` 与 `<data>/shadow_report.json`（自有文件）。
 *   - 关掉开关（`strm_shadow_ledger=false`）后不执行任何逻辑、不写任何文件，
 *     运行时行为与 v1.5.0 完全一致。
 *   - 本模块不 require server.js（避免循环依赖）：`.strm` 坐标解析由调用方注入
 *     `server.js#parseStrmCoordinates`，保证与生产逻辑同一实现。
 *
 * 对应设计文档 §1.2（itemId 三级锚）、§1.3（状态集合）、§5-P0。
 */

const fs = require("node:fs");
const path = require("node:path");

const SHADOW_SCHEMA = 1;
const SHADOW_MAX_ITEMS_DEFAULT = 20000;

/** 与设计文档 §1.3 一致的状态常量（P0 只观测，不迁移）。 */
const STATES = Object.freeze({
  NEW: "NEW",
  LOCAL_ONLY: "LOCAL_ONLY",
  CLOUD_ONLY: "CLOUD_ONLY",
  SYNCED: "SYNCED",
  DELETE_INTENT: "DELETE_INTENT",
  DELETING: "DELETING",
  DELETED: "DELETED",
  DELETE_FAILED: "DELETE_FAILED",
  UNRESOLVED: "UNRESOLVED",
  SHARED: "SHARED",
  RESTORED: "RESTORED",
});

const ANCHOR_KINDS = Object.freeze(["pickcode", "source", "local_rel"]);

/** UNRESOLVED 归因码（报告里按此分组，便于定位是"缺坐标"还是"缺账本"）。 */
const REASONS = Object.freeze({
  NO_COORDS: "no_coords",
  NO_PICKCODE: "no_pickcode",
  SNAPSHOT_UNRESOLVED: "snapshot_unresolved",
  TOMBSTONE_NO_COORDS: "tombstone_no_coords",
  UPLOAD_NO_PICKCODE: "upload_no_pickcode",
  EMPTY_IDENTITY: "empty_identity",
});

/** 网盘路径规范化：反斜杠转正斜杠、折叠重复斜杠、去尾斜杠（根保持 "/"）。 */
function normalizeCloudPath(value) {
  let text = String(value == null ? "" : value).replace(/\\/g, "/").trim();
  if (!text) return "";
  text = text.replace(/\/{2,}/g, "/");
  if (text.length > 1) text = text.replace(/\/+$/, "");
  return text;
}

/**
 * 三级锚推导（§1.2）。先到先得，一旦确定不降级。
 * 返回 null 表示连兜底锚都没有（调用方应记 UNRESOLVED/empty_identity）。
 */
function deriveItemId(input) {
  const src = input && typeof input === "object" ? input : {};
  const mappingId = String(src.mapping_id || "").trim() || "-";

  const pickcode = String(src.pickcode || "").trim();
  if (pickcode) {
    return { item_id: `${mappingId}:pickcode:${pickcode}`, anchor_kind: "pickcode", anchor_value: pickcode };
  }

  const cloudPath = normalizeCloudPath(src.cloud_path);
  if (cloudPath) {
    return { item_id: `${mappingId}:source:${cloudPath}`, anchor_kind: "source", anchor_value: cloudPath };
  }

  // 兜底：配对内相对路径 → 绝对路径（后者仅用于墓碑/快照这类只有路径的来源）
  const rel = String(src.rel || "").replace(/\\/g, "/").replace(/^\/+/, "");
  if (rel) {
    return { item_id: `${mappingId}:local_rel:${rel}`, anchor_kind: "local_rel", anchor_value: rel };
  }
  const localPath = normalizeCloudPath(src.local_path);
  if (localPath) {
    return { item_id: `${mappingId}:local_rel:${localPath}`, anchor_kind: "local_rel", anchor_value: localPath };
  }
  return null;
}

/**
 * 单条投影的状态判定（P0 观测口径，不做任何迁移）。
 *
 * 口径说明（写进报告 meta，避免误读）：
 *   - 有 pickcode + 本地在  → SYNCED
 *   - 有 pickcode + 本地不在 + 有墓碑 → DELETE_INTENT（墓碑 failed → DELETE_FAILED）
 *   - 有 pickcode + 本地不在 + 无墓碑 → CLOUD_ONLY（本应可补建，P0 不补）
 *   - 无 pickcode 但有 cloud_path → 按上面同样规则判定，但标 degraded=true
 *     （能定位、不能安全删除；统计进 by_anchor.source）
 *   - 两者都没有 → UNRESOLVED{no_coords}
 */
function classifyProjection(input) {
  const src = input && typeof input === "object" ? input : {};
  const pickcode = String(src.pickcode || "").trim();
  const cloudPath = normalizeCloudPath(src.cloud_path);
  const localPresent = src.local_present === true;
  const tombstone = src.tombstone && typeof src.tombstone === "object" ? src.tombstone : null;

  if (!pickcode && !cloudPath) {
    return { state: STATES.UNRESOLVED, reason: REASONS.NO_COORDS, degraded: true };
  }
  if (localPresent) {
    return { state: STATES.SYNCED, reason: "", degraded: !pickcode };
  }
  if (tombstone) {
    if (String(tombstone.state || "") === "failed") {
      return { state: STATES.DELETE_FAILED, reason: "", degraded: !pickcode };
    }
    return { state: STATES.DELETE_INTENT, reason: "", degraded: !pickcode };
  }
  return { state: STATES.CLOUD_ONLY, reason: "", degraded: !pickcode };
}

/**
 * 坐标救援探测（只读）：账本没有坐标、但本地 .strm 内容里可能有。
 * P0 只统计「可救回多少」，不改锚、不改状态——这是 P1 补强覆盖率的依据（§7-D8）。
 */
const RECOVER_MAX_BYTES = 8192;

function probeRecoverable(filePath, parseCoords) {
  if (typeof parseCoords !== "function" || !filePath) return null;
  try {
    const stat = fs.statSync(filePath);
    if (!stat.isFile() || stat.size > RECOVER_MAX_BYTES) return null;
    const text = fs.readFileSync(filePath, "utf8");
    const coords = parseCoords(text);
    if (!coords) return null;
    const pickcode = String(coords.pickcode || "").trim();
    const name = String(coords.name || "").trim();
    if (!pickcode && !name) return null;
    return { pickcode, name };
  } catch {
    return null;
  }
}

/** 上传账本条目：它不是投影，只说明「网盘有这个媒体」。 */
function classifyUploadRecord(input) {
  const src = input && typeof input === "object" ? input : {};
  const pickcode = String(src.pickcode || "").trim();
  if (!pickcode) {
    return { state: STATES.UNRESOLVED, reason: REASONS.UPLOAD_NO_PICKCODE };
  }
  // 上传记录存在且本地源文件是否还在，都不影响「网盘有、本地无投影」这一判断。
  return { state: STATES.CLOUD_ONLY, reason: "" };
}

/** 同步检查口径（2026-12-12）：
 *  只统计媒体文件（sidecar 如 nfo/jpg/srt/ass 一律不计）；
 *  媒体是否落地按「目标目录树里有没有同名 .strm」判定，而不是按当前配对路径拼出来判。 */
const DEFAULT_MEDIA_EXTS = [
  ".mp4", ".mkv", ".ts", ".iso", ".rmvb", ".avi", ".mov", ".mpeg", ".mpg", ".wmv",
  ".3gp", ".asf", ".m4v", ".m4a", ".flv", ".m2ts", ".tp", ".f4v",
];

function mediaExtSet(list) {
  const arr = Array.isArray(list) ? list : String(list || "").split(",");
  const set = new Set();
  for (const e of arr) {
    const v = String(e || "").trim().toLowerCase();
    if (!v) continue;
    set.add(v.startsWith(".") ? v : "." + v);
  }
  return set.size ? set : new Set(DEFAULT_MEDIA_EXTS);
}

function indexStrmBasenames(roots) {
  const index = new Set();
  const walk = (dir, depth) => {
    if (depth > 8) return;
    let list = [];
    try { list = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
    for (const ent of list) {
      const p = path.join(dir, ent.name);
      if (ent.isDirectory()) walk(p, depth + 1);
      else if (/\.strm$/i.test(ent.name)) index.add(ent.name.toLowerCase());
    }
  };
  for (const r of roots) if (r) walk(String(r), 0);
  return index;
}

function safeReadJson(filePath) {
  try {
    const parsed = JSON.parse(fs.readFileSync(filePath, "utf8"));
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
  } catch {
    return {};
  }
}

function atomicWriteJson(filePath, value) {
  const tmp = `${filePath}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value));
  fs.renameSync(tmp, filePath);
}

function emptyStateCounts() {
  const counts = {};
  for (const name of Object.values(STATES)) counts[name] = 0;
  return counts;
}

/**
 * 核心派生：纯函数（除注入的 exists 外无 I/O）。
 *
 * @param {object} input
 * @param {object} input.strmRecords   strm_records 原始对象
 * @param {object} input.uploadRecords 上传账本原始对象（路径 → 记录）
 * @param {object} input.tombstones    墓碑原始对象（绝对路径 → 条目）
 * @param {object} input.snapshot      快照原始对象（绝对路径 → 条目）
 * @param {function} input.exists      路径存在性判断（默认 fs.existsSync）
 * @param {number} input.maxItems      条目上限
 * @param {number} input.now           当前毫秒时间戳（注入便于测试）
 */
function deriveShadowItems(input) {
  const src = input && typeof input === "object" ? input : {};
  const strmRecords = src.strmRecords && typeof src.strmRecords === "object" ? src.strmRecords : {};
  const uploadRecords = src.uploadRecords && typeof src.uploadRecords === "object" ? src.uploadRecords : {};
  const tombstones = src.tombstones && typeof src.tombstones === "object" ? src.tombstones : {};
  const snapshot = src.snapshot && typeof src.snapshot === "object" ? src.snapshot : {};
  const exists = typeof src.exists === "function" ? src.exists : fs.existsSync;
  const maxItems = Math.max(1, parseInt(src.maxItems, 10) || SHADOW_MAX_ITEMS_DEFAULT);
  // 2026-12-12 口径：只统计媒体；媒体按「同名 .strm 是否存在」判定
  const mediaExts = mediaExtSet(src.mediaExtensions);
  // 2026-12-12：网盘侧以实况为准（调用方扫好并带缓存）
  const cloud = src.cloudIndex && src.cloudIndex.ready === true ? src.cloudIndex : null;
  const cloudPicks = cloud && cloud.picks instanceof Set ? cloud.picks : new Set();
  const cloudPaths = cloud && cloud.paths instanceof Set ? cloud.paths : new Set();
  const cloudExists = (item) => {
    if (!cloud) return true;                       // 没有索引就退回旧口径
    const pc = String(item.pickcode || "").toLowerCase();
    if (pc && cloudPicks.has(pc)) return true;
    const cp = String(item.cloud_path || "").toLowerCase();
    if (cp && cloudPaths.has(cp)) return true;
    return false;
  };
  const strmRoots = Array.isArray(src.strmRoots) ? src.strmRoots.filter(Boolean) : [];
  const strmIndex = src.strmIndex instanceof Set
    ? src.strmIndex
    : (strmRoots.length ? indexStrmBasenames(strmRoots) : new Set());
  const sameNameStrm = (name) => {
    const base = path.basename(String(name || "")).replace(/\.[^.]+$/, ".strm").toLowerCase();
    return strmIndex.has(base);
  };

  // 以 strm_records 里记录的绝对路径为准，建立「本地确实存在的 .strm 基名」集合：
  // 上传账本判定时不再自己拼路径，避免路径/命名差异把已存在误判成「本地缺」。
  const existingStrmBases = new Set();
  for (const record of Object.values(strmRecords)) {
    if (!record || typeof record !== "object") continue;
    const p = String(record.path || "");
    if (!p || !/\.strm$/i.test(p)) continue;
    let ok = false;
    try { ok = exists(p) === true; } catch { ok = false; }
    if (ok) existingStrmBases.add(path.basename(p, path.extname(p)).toLowerCase());
  }

  const items = new Map();
  const stats = {
    strm_records: 0,
    upload_records: 0,
    tombstones: 0,
    snapshot_entries: 0,
    duplicate_pickcodes: 0,
    recoverable_from_content: 0,
    tombstone_without_projection: 0,
    projection_without_upload: 0,
    skipped_by_limit: 0,
    sidecars_skipped: 0,
    stale_excluded: 0,
    cloud_scanned_files: 0,
    cloud_only_from_scan: 0,
  };

  const upsert = (anchor, patch) => {
    if (!anchor) return null;
    let item = items.get(anchor.item_id);
    if (!item) {
      if (items.size >= maxItems) {
        stats.skipped_by_limit += 1;
        return null;
      }
      item = {
        item_id: anchor.item_id,
        anchor_kind: anchor.anchor_kind,
        anchor_value: anchor.anchor_value,
        mapping_id: String(patch.mapping_id || ""),
        name: "",
        pickcode: "",
        cloud_path: "",
        cloud_dir: "",
        source_cid: "",
        state: STATES.UNRESOLVED,
        reason: "",
        degraded: false,
        _verdict_set: false,
        projections: 0,
        local_present: false,
        tombstone_state: "",
        sources: [],
        first_seen: src.now || Date.now(),
        last_seen: src.now || Date.now(),
      };
      items.set(anchor.item_id, item);
    }
    if (patch.name && !item.name) item.name = String(patch.name);
    if (patch.pickcode) item.pickcode = String(patch.pickcode);
    if (patch.cloud_path && !item.cloud_path) item.cloud_path = normalizeCloudPath(patch.cloud_path);
    if (patch.cloud_dir && !item.cloud_dir) item.cloud_dir = normalizeCloudPath(patch.cloud_dir);
    if (patch.source_cid && !item.source_cid) item.source_cid = String(patch.source_cid);
    if (patch.tombstone_state) item.tombstone_state = String(patch.tombstone_state);
    if (patch.local_present === true) item.local_present = true;
    if (Array.isArray(patch.sources)) {
      for (const s of patch.sources) if (s && !item.sources.includes(s)) item.sources.push(s);
    }
    return item;
  };

  // 1) STRM 账本 → 主投影
  for (const [key, record] of Object.entries(strmRecords)) {
    if (!record || typeof record !== "object") continue;
    stats.strm_records += 1;
    const localPath = String(record.path || "");
    const rel = String(record.rel || key.split(":").slice(1).join(":"));
    const mappingId = String(record.mapping_id || key.split(":")[0] || "");
    const anchor = deriveItemId({
      mapping_id: mappingId,
      pickcode: record.pickcode,
      cloud_path: record.cloud_path,
      rel,
      local_path: localPath,
    });
    if (!anchor) {
      const fallback = `-:local_rel:${key}`;
      const item = upsert(
        { item_id: fallback, anchor_kind: "local_rel", anchor_value: key },
        { mapping_id: mappingId, name: record.name, sources: ["strm_records"] }
      );
      if (item) {
        item.state = STATES.UNRESOLVED;
        item.reason = REASONS.EMPTY_IDENTITY;
        item.degraded = true;
      }
      continue;
    }
    let localPresent = false;
    if (localPath) {
      try { localPresent = exists(localPath) === true; } catch { localPresent = false; }
    }
    // 路径漂移（网盘目录结构变过、旧记录还留在账本）也算已落地：看有没有同名 .strm
    if (!localPresent && sameNameStrm(record.name || localPath)) localPresent = true;
    const tombstone = localPath ? tombstones[path.resolve(localPath)] || null : null;
    const verdict = classifyProjection({
      pickcode: record.pickcode,
      cloud_path: record.cloud_path,
      local_present: localPresent,
      tombstone,
    });
    const item = upsert(anchor, {
      mapping_id: mappingId,
      name: record.name,
      pickcode: record.pickcode,
      cloud_path: record.cloud_path,
      cloud_dir: record.cloud_dir,
      source_cid: record.source_cid,
      local_present: localPresent,
      tombstone_state: tombstone ? String(tombstone.state || "pending") : "",
      sources: ["strm_records"],
    });
    if (!item) continue;
    item.projections += 1;
    // 同一 item 多条投影时，取"最需要关注"的状态（UNRESOLVED > DELETE_* > CLOUD_ONLY > SYNCED）。
    // 首次判定必须无条件落值，否则初始值 UNRESOLVED 会挡住 SYNCED（排序号更高）。
    const rank = { UNRESOLVED: 4, DELETE_FAILED: 3, DELETE_INTENT: 3, CLOUD_ONLY: 2, SYNCED: 1 };
    if (!item._verdict_set || (rank[verdict.state] || 0) >= (rank[item.state] || 0)) {
      item.state = verdict.state;
      item.reason = verdict.reason || item.reason;
      item._verdict_set = true;
    }
    if (verdict.degraded) item.degraded = true;
    // 坐标救援探测：仅对「账本无坐标但文件还在」的条目做，结果只进统计，不改锚/状态。
    if (verdict.state === STATES.UNRESOLVED && verdict.reason === REASONS.NO_COORDS && localPresent) {
      const recovered = probeRecoverable(localPath, src.parseCoords);
      if (recovered) {
        item.recoverable_from_content = true;
        item.recovery_hint = recovered;
        stats.recoverable_from_content += 1;
      }
    }
  }

  // 2) 上传账本 → 无投影的网盘媒体
  for (const [filePath, record] of Object.entries(uploadRecords)) {
    if (!record || typeof record !== "object") continue;
    const upName = String(record.name || path.basename(filePath || ""));
    const upExt = path.extname(upName).toLowerCase();
    // 口径：只统计媒体。sidecar（nfo/jpg/srt/ass 等）根本不是 STRM，不该进「网盘有本地缺」。
    if (!mediaExts.has(upExt)) { stats.sidecars_skipped += 1; continue; }
    stats.upload_records += 1;
    // 同一网盘对象可能同时出现在 strm 账本与上传账本：按 pickcode 归并到已有条目，
    // 只补「这条媒体是哪个本地源文件上传的」，绝不新建第二条（否则重复计数、误报 SHARED）。
    const uploadPickcode = String(record.pickcode || "").trim();
    if (uploadPickcode) {
      const existing = Array.from(items.values()).find((it) => it.pickcode === uploadPickcode);
      if (existing) {
        if (!existing.sources.includes("upload_records")) existing.sources.push("upload_records");
        if (!existing.upload_path) existing.upload_path = String(filePath);
        continue;
      }
    }
    const anchor = deriveItemId({
      mapping_id: record.mapping_id || "",
      pickcode: record.pickcode,
      local_path: filePath,
    });
    const upBase = path.basename(upName, upExt).toLowerCase();
    const verdict = (existingStrmBases.has(upBase) || sameNameStrm(upName))
      ? { state: STATES.SYNCED, reason: "", degraded: !record.pickcode }
      : classifyUploadRecord({ pickcode: record.pickcode });
    const item = upsert(anchor, {
      mapping_id: record.mapping_id || "",
      name: record.name || path.basename(filePath),
      pickcode: record.pickcode,
      local_present: false,
      sources: ["upload_records"],
    });
    if (!item) continue;
    if (item.projections > 0) continue; // 已有投影，状态以投影为准
    item.state = verdict.state;
    item.reason = verdict.reason || "";
    item._verdict_set = true;
    if (verdict.state === STATES.UNRESOLVED) item.degraded = true;
  }

  // 3) 墓碑 → 有意图但没有账本记录的条目（账本被清掉的残留）
  for (const [filePath, tombstone] of Object.entries(tombstones)) {
    if (!tombstone || typeof tombstone !== "object") continue;
    stats.tombstones += 1;
    const resolvedPath = path.resolve(filePath);
    const anchor = deriveItemId({
      mapping_id: tombstone.mapping_id || "",
      pickcode: tombstone.pickcode,
      cloud_path: tombstone.cloud_path,
      local_path: resolvedPath,
    });
    const alreadyCovered = Array.from(items.values()).some(
      (it) => it.sources.includes("strm_records") && it.local_present === false && it.pickcode === String(tombstone.pickcode || "")
    );
    const item = upsert(anchor, {
      mapping_id: tombstone.mapping_id || "",
      name: tombstone.name,
      pickcode: tombstone.pickcode,
      cloud_path: tombstone.cloud_path,
      cloud_dir: tombstone.cloud_dir,
      source_cid: tombstone.source_cid,
      tombstone_state: String(tombstone.state || "pending"),
      sources: ["tombstones"],
    });
    if (!item) continue;
    if (!alreadyCovered) stats.tombstone_without_projection += 1;
    if (item.state === STATES.UNRESOLVED) {
      if (!item.pickcode && !item.cloud_path) {
        item.reason = REASONS.TOMBSTONE_NO_COORDS;
      } else {
        item.state = item.tombstone_state === "failed" ? STATES.DELETE_FAILED : STATES.DELETE_INTENT;
        item.reason = "";
      }
    }
  }

  // 4) 快照里 unresolved 的投影（扫描过但解析不出坐标）
  for (const [filePath, entry] of Object.entries(snapshot)) {
    if (!entry || typeof entry !== "object") continue;
    stats.snapshot_entries += 1;
    if (entry.unresolved !== true) continue;
    const anchor = deriveItemId({
      mapping_id: entry.mapping_id || "",
      pickcode: entry.pickcode,
      cloud_path: entry.cloud_path,
      local_path: path.resolve(filePath),
    });
    const item = upsert(anchor, {
      mapping_id: entry.mapping_id || "",
      name: entry.name,
      sources: ["snapshot"],
    });
    if (!item) continue;
    if (item.projections === 0) {
      item.state = STATES.UNRESOLVED;
      item.reason = REASONS.SNAPSHOT_UNRESOLVED;
      item.degraded = true;
    }
  }

  // 5) 同 pickcode 被多条投影引用 → 标 SHARED（不替换主状态，作为独立标记）
  const byPickcode = new Map();
  for (const item of items.values()) {
    if (!item.pickcode) continue;
    if (!byPickcode.has(item.pickcode)) byPickcode.set(item.pickcode, []);
    byPickcode.get(item.pickcode).push(item);
  }
  for (const [, group] of byPickcode) {
    if (group.length < 2) continue;
    stats.duplicate_pickcodes += 1;
    for (const item of group) item.shared_pickcode = true;
  }

  // 6) 投影有、上传账本没有（历史遗留或手工放置）
  const uploadPickcodes = new Set();
  for (const record of Object.values(uploadRecords)) {
    if (record && typeof record === "object" && record.pickcode) uploadPickcodes.add(String(record.pickcode));
  }
  for (const item of items.values()) {
    if (item.projections > 0 && item.pickcode && !uploadPickcodes.has(item.pickcode)) {
      stats.projection_without_upload += 1;
    }
  }

  // 7) 网盘实况口径（2026-12-12）：台账里有、网盘却查不到 → 陈旧记录，直接排除。
  if (cloud) {
    let stale = 0;
    for (const item of items.values()) {
      if (item.local_present === true) continue;   // 本地还在，不算陈旧
      if (cloudExists(item)) continue;
      item.stale = true;
      stale += 1;
    }
    stats.stale_excluded = stale;

    // 8) 网盘有、台账完全没有的媒体 → 补成 CLOUD_ONLY（这才是真正的「网盘有本地缺」）
    const covered = new Set();
    for (const item of items.values()) {
      const pc = String(item.pickcode || "").toLowerCase();
      if (pc) covered.add(pc);
      const cp = String(item.cloud_path || "").toLowerCase();
      if (cp) covered.add("path:" + cp);
    }
    const seenPc = new Set();
    for (const f of (cloud.files || [])) {
      const pc = String(f.pickcode || "").toLowerCase();
      const cp = String(f.path || "").toLowerCase();
      if (pc && covered.has(pc)) continue;
      if (!pc && cp && covered.has("path:" + cp)) continue;
      if (pc && seenPc.has(pc)) continue;
      if (pc) seenPc.add(pc);
      const ext = (String(f.name || "").match(/\.[^.]+$/) || [""])[0].toLowerCase();
      if (!mediaExts.has(ext)) continue;
      const item = {
        item_id: "cloud:" + (pc || cp),
        anchor_kind: "pickcode",
        anchor_value: pc || cp,
        mapping_id: "",
        name: String(f.name || ""),
        pickcode: String(f.pickcode || ""),
        cloud_path: String(f.path || ""),
        cloud_dir: path.dirname(String(f.path || "")),
        source_cid: "",
        state: STATES.CLOUD_ONLY,
        reason: "",
        degraded: !pc,
        projections: 0,
        local_present: false,
        tombstone_state: "",
        sources: ["cloud_scan"],
        first_seen: src.now || Date.now(),
        last_seen: src.now || Date.now(),
      };
      items.set(item.item_id, item);
      stats.cloud_only_from_scan += 1;
    }
    stats.cloud_scanned_files = (cloud.files || []).length;
  }

  const out = Array.from(items.values())
    .filter((item) => item.stale !== true)
    .map((item) => {
      const clean = Object.assign({}, item);
      delete clean._verdict_set;
      return clean;
    });
  return { items: out, stats };
}

/** 汇总成报告（只含统计与少量样本，避免大账本文件膨胀）。 */
function aggregate(items, stats, meta) {
  const byState = emptyStateCounts();
  const byAnchor = { pickcode: 0, source: 0, local_rel: 0 };
  const unresolvedReasons = {};
  const samples = { UNRESOLVED: [], DELETE_INTENT: [], DELETE_FAILED: [], shared: [] };
  let weak = 0;
  let degraded = 0;
  let sharedItems = 0;

  for (const item of items) {
    byState[item.state] = (byState[item.state] || 0) + 1;
    if (byAnchor[item.anchor_kind] === undefined) byAnchor[item.anchor_kind] = 0;
    byAnchor[item.anchor_kind] += 1;
    if (item.anchor_kind !== "pickcode") weak += 1;
    if (item.degraded) degraded += 1;
    if (item.shared_pickcode) {
      sharedItems += 1;
      if (samples.shared.length < 10) samples.shared.push({ item_id: item.item_id, pickcode: item.pickcode, name: item.name });
    }
    if (item.state === STATES.UNRESOLVED) {
      const reason = item.reason || REASONS.NO_COORDS;
      unresolvedReasons[reason] = (unresolvedReasons[reason] || 0) + 1;
      if (samples.UNRESOLVED.length < 10) {
        samples.UNRESOLVED.push({ item_id: item.item_id, name: item.name, reason });
      }
    }
    if (item.state === STATES.DELETE_INTENT && samples.DELETE_INTENT.length < 10) {
      samples.DELETE_INTENT.push({ item_id: item.item_id, name: item.name, pickcode: item.pickcode });
    }
    if (item.state === STATES.DELETE_FAILED && samples.DELETE_FAILED.length < 10) {
      samples.DELETE_FAILED.push({ item_id: item.item_id, name: item.name, pickcode: item.pickcode });
    }
  }

  const total = items.length;
  return {
    schema: SHADOW_SCHEMA,
    generated_at: new Date(meta && meta.now ? meta.now : Date.now()).toISOString(),
    mode: "shadow_readonly",
    note: "本报告只读派生，不改变任何行为；状态为观测口径，未执行任何迁移或网盘操作。",
    source_counts: {
      strm_records: stats.strm_records,
      upload_records: stats.upload_records,
      tombstones: stats.tombstones,
      snapshot_entries: stats.snapshot_entries,
      skipped_by_limit: stats.skipped_by_limit,
      // 2026-12-12 口径：sidecar 不参与「网盘有本地缺」统计，这里报出排除了多少
      sidecars_skipped: stats.sidecars_skipped || 0,
      stale_excluded: stats.stale_excluded || 0,
      cloud_scanned_files: stats.cloud_scanned_files || 0,
      cloud_only_from_scan: stats.cloud_only_from_scan || 0,
    },
    items_total: total,
    by_state: byState,
    by_anchor: byAnchor,
    weak_anchor: {
      count: weak,
      ratio: total ? Number((weak / total).toFixed(4)) : 0,
      note: "anchor_kind != pickcode 的条目占比；比例越高，P1 的删除判定越依赖非 pickcode 证据。",
    },
    degraded_items: degraded,
    shared: {
      pickcode_groups: stats.duplicate_pickcodes,
      items: sharedItems,
      samples: samples.shared,
    },
    unresolved: {
      count: byState[STATES.UNRESOLVED] || 0,
      by_reason: unresolvedReasons,
      recoverable_from_content: stats.recoverable_from_content || 0,
      samples: samples.UNRESOLVED,
    },
    consistency: {
      projection_without_upload: stats.projection_without_upload,
      tombstone_without_projection: stats.tombstone_without_projection,
      duplicate_pickcodes: stats.duplicate_pickcodes,
    },
    samples: {
      DELETE_INTENT: samples.DELETE_INTENT,
      DELETE_FAILED: samples.DELETE_FAILED,
    },
  };
}

function formatReportLine(report) {
  if (!report) return "文件同步检查完成：暂无报告";
  const s = report.by_state || {};
  const weak = Number(report.weak_anchor && report.weak_anchor.count) || 0;
  const extra = [];
  if (Number(s.DELETE_INTENT) > 0) extra.push(`删除待处理 ${s.DELETE_INTENT} 个`);
  if (Number(s.DELETE_FAILED) > 0) extra.push(`删除失败 ${s.DELETE_FAILED} 个`);
  if (Number(s.UNRESOLVED) > 0) extra.push(`未能判断 ${s.UNRESOLVED} 个`);
  // 网盘清单未完整扫完时，CLOUD_ONLY/SYNCED 用的是旧口径推断（非网盘实况），
  // 数量可能偏大/偏小，必须显式标注，避免把过渡态当成准确结果（见 shadow.js cloud_ready）。
  const pendingNote = report.cloud_ready === false
    ? "（网盘清单正在核对中，仅供参考，完成后自动更正）"
    : "";
  return (
    `文件同步检查完成（本地记录）：共 ${report.items_total} 个文件，` +
    `网盘和本地都有 ${s.SYNCED || 0} 个，网盘有但本地缺 ${s.CLOUD_ONLY || 0} 个` +
    pendingNote +
    (extra.length ? "；" + extra.join("，") : "") +
    (weak > 0 ? `；其中 ${weak} 个文件没能准确对上` : "")
  );
}

/**
 * 执行一次影子观测（只读 + 写自有报告文件）。
 *
 * @param {object} options
 * @param {object} options.store         Store 实例（只用 getStrmRecords / getUploadRecords / dir）
 * @param {object} [options.config]      配置（读 strm_shadow_max_items）
 * @param {function} [options.parseCoords] 注入 server.js#parseStrmCoordinates（P0 只用于"坐标救援探测"，不用于删除判定）
 * @param {function} [options.exists]    注入存在性判断（测试用）
 * @param {boolean} [options.write]      是否写盘（默认 true；测试可关）
 * @param {number} [options.now]         注入时间戳
 * @returns {object} report
 */
function runShadow(options) {
  const opts = options && typeof options === "object" ? options : {};
  const store = opts.store;
  if (!store || typeof store !== "object") throw new Error("runShadow 需要 store");
  const startedAt = Date.now();
  const now = Number(opts.now) || Date.now();
  const dataDir = store.dir || store._dir || "";
  const config = opts.config && typeof opts.config === "object" ? opts.config : {};
  const maxItems = parseInt(config.strm_shadow_max_items, 10) || SHADOW_MAX_ITEMS_DEFAULT;

  const strmRecords = typeof store.getStrmRecords === "function" ? store.getStrmRecords() : {};
  const uploadStore = typeof store.getUploadRecords === "function" ? store.getUploadRecords() : null;
  const uploadRecords = uploadStore && typeof uploadStore.toDict === "function" ? uploadStore.toDict() : {};

  const tombstones = dataDir ? safeReadJson(path.join(dataDir, "strm_delete_tombstones.json")) : {};
  const snapshot = dataDir ? safeReadJson(path.join(dataDir, "strm_watch_snapshot.json")) : {};

  const derived = deriveShadowItems({
    strmRecords,
    uploadRecords,
    tombstones,
    snapshot,
    exists: opts.exists,
    maxItems,
    now,
    parseCoords: opts.parseCoords,
    // P0-3：server.js 已按网盘实况构造好这三项，必须透传，否则 cloud 恒为 null、实况核实从不生效
    mediaExtensions: opts.mediaExtensions,
    strmRoots: opts.strmRoots,
    cloudIndex: opts.cloudIndex,
  });

  const report = aggregate(derived.items, derived.stats, { now });
  report.duration_ms = Date.now() - startedAt;
  report.data_dir_ok = Boolean(dataDir);
  // 网盘实况索引是否完整扫完：false 时 by_state 是旧口径推断，日志文案会标注"仅供参考"。
  report.cloud_ready = Boolean(opts.cloudIndex && opts.cloudIndex.ready === true);

  if (opts.write !== false && dataDir) {
    try {
      atomicWriteJson(path.join(dataDir, "shadow_items.json"), {
        schema: SHADOW_SCHEMA,
        generated_at: report.generated_at,
        items: derived.items,
      });
      atomicWriteJson(path.join(dataDir, "shadow_report.json"), report);
      report.written = true;
    } catch (err) {
      report.written = false;
      report.write_error = String((err && err.message) || err).slice(0, 300);
    }
  }

  return report;
}

module.exports = {
  SHADOW_SCHEMA,
  SHADOW_MAX_ITEMS_DEFAULT,
  STATES,
  ANCHOR_KINDS,
  REASONS,
  normalizeCloudPath,
  deriveItemId,
  classifyProjection,
  classifyUploadRecord,
  probeRecoverable,
  deriveShadowItems,
  aggregate,
  formatReportLine,
  runShadow,
};
