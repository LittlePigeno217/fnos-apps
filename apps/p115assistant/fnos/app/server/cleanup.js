"use strict";

/**
 * 热更后自动清理（只删备份与明确遗留，绝不碰数据文件）。
 *
 * 保护策略：白名单目录 + 白名单文件名，逐条判断；任何不在白名单里的一律不动。
 *   - <data>/patches/backup/**：保留最新 N 份（按 mtime）
 *   - <data>/manual-backup/**：保留最新 N 份
 *   - <data>/info.log、<data>/p115assistant_version：旧版遗留
 *   - <data>/updates/*.fpk：FPK 自更新已下线，旧安装包
 *
 * 幂等：每次运行按当前目录重新算；重复跑不会误删更多（保留份数以内永不删）。
 */

const fs = require("fs");
const path = require("path");

const KEEP_PATCH_BACKUPS = 5;
const KEEP_MANUAL_BACKUPS = 3;
const MIN_INTERVAL_MS = 30 * 60 * 1000;   // 至少间隔 30 分钟，避免重启风暴里反复扫盘

function dirSize(p) {
  let total = 0;
  const stack = [p];
  while (stack.length) {
    const cur = stack.pop();
    let entries = [];
    try { entries = fs.readdirSync(cur, { withFileTypes: true }); } catch (err) { continue; }
    for (const e of entries) {
      const full = path.join(cur, e.name);
      try {
        if (e.isDirectory()) stack.push(full);
        else total += fs.statSync(full).size;
      } catch (err) { /* 读不到就跳过 */ }
    }
  }
  return total;
}

function listByMtime(dir) {
  let entries = [];
  try { entries = fs.readdirSync(dir, { withFileTypes: true }); } catch (err) { return []; }
  const rows = entries.map((e) => {
    const full = path.join(dir, e.name);
    let mtimeMs = 0;
    try { mtimeMs = fs.statSync(full).mtimeMs; } catch (err) { /* 忽略 */ }
    return { name: e.name, full, mtimeMs, isDir: e.isDirectory() };
  });
  return rows.sort((a, b) => b.mtimeMs - a.mtimeMs);
}

/** 只允许删这两个备份目录里的条目：路径必须是它们的直接子项。 */
function isBackupEntry(dataDir, fullPath) {
  const parent = path.dirname(path.resolve(fullPath));
  const allowed = [
    path.resolve(path.join(dataDir, "patches", "backup")),
    path.resolve(path.join(dataDir, "manual-backup")),
  ];
  return allowed.includes(parent);
}

function runCleanup(options) {
  const opts = options || {};
  const dataDir = String(opts.dataDir || "");
  const keepPatch = Number.isFinite(opts.keepPatchBackups) ? opts.keepPatchBackups : KEEP_PATCH_BACKUPS;
  const keepManual = Number.isFinite(opts.keepManualBackups) ? opts.keepManualBackups : KEEP_MANUAL_BACKUPS;
  const logger = typeof opts.log === "function" ? opts.log : () => {};
  const summary = { removed: [], failures: [], freedBytes: 0, manifest: "" };
  if (!dataDir || !fs.existsSync(dataDir)) return summary;

  const targets = [];

  // ① 两个备份目录：保留最新 N 份
  for (const [dirName, keep] of [["patches/backup", keepPatch], ["manual-backup", keepManual]]) {
    const dir = path.join(dataDir, dirName);
    const rows = listByMtime(dir);
    targets.push(...rows.slice(keep));
  }

  // ② 明确遗留文件（只认这几个名字）
  for (const rel of ["info.log", "p115assistant_version"]) {
    const full = path.join(dataDir, rel);
    if (fs.existsSync(full)) targets.push({ name: rel, full, isDir: false, legacy: true });
  }

  // ③ updates/*.fpk（旧安装包，FPK 自更新已下线）
  const updatesDir = path.join(dataDir, "updates");
  for (const row of listByMtime(updatesDir)) {
    if (row.isDir) continue;
    if (!/\.fpk$/i.test(row.name)) continue;   // 目录里别的东西一律不动
    row.legacy = true;
    targets.push(row);
  }

  if (!targets.length) return summary;

  const manifestPath = path.join(dataDir, "patches", "cleanup-" + new Date().toISOString().replace(/[:.]/g, "-") + ".log");
  const lines = [
    "# 自动清理（热更后）" + new Date().toISOString(),
    "# 保留：patches/backup 最新 " + keepPatch + " 份；manual-backup 最新 " + keepManual + " 份",
    "# 只删备份与遗留（info.log / p115assistant_version / updates/*.fpk），不碰任何数据文件",
  ];

  for (const t of targets) {
    // 硬保护：备份条目必须在白名单目录下；遗留文件必须精确命中白名单
    const allowed = t.legacy === true
      ? path.dirname(path.resolve(t.full)) === path.resolve(dataDir) && ["info.log", "p115assistant_version"].includes(t.name)
        || (path.dirname(path.resolve(t.full)) === path.resolve(updatesDir) && /\.fpk$/i.test(t.name))
      : isBackupEntry(dataDir, t.full);
    if (!allowed) {
      summary.failures.push({ path: t.full, reason: "不在白名单，拒绝删除" });
      continue;
    }
    let size = 0;
    try { size = t.isDir ? dirSize(t.full) : fs.statSync(t.full).size; } catch (err) { size = 0; }
    try {
      fs.rmSync(t.full, { recursive: t.isDir === true, force: true });
      summary.removed.push({ path: t.full, size });
      summary.freedBytes += size;
      lines.push("dir\t" + size + "\t" + t.full);
    } catch (err) {
      summary.failures.push({ path: t.full, reason: String((err && err.message) || err) });
    }
  }

  lines.splice(3, 0, "# 共删除 " + summary.removed.length + " 项，合计 " + (summary.freedBytes / 1048576).toFixed(1) + " MB");
  try {
    fs.writeFileSync(manifestPath, lines.join("\n") + "\n");
    summary.manifest = manifestPath;
  } catch (err) { /* 清单写不了不影响删除结果 */ }

  logger(
    "自动清理：删除备份/遗留 " + summary.removed.length + " 项，" +
      (summary.freedBytes / 1048576).toFixed(1) + " MB" +
      (summary.failures.length ? "，失败 " + summary.failures.length + " 项" : "")
  );
  return summary;
}

/** 启动时判断要不要跑：开关开 + 距离上次至少 30 分钟。 */
function maybeRunStartupCleanup(options) {
  const opts = options || {};
  const dataDir = String(opts.dataDir || "");
  const enabled = opts.enabled !== false;
  if (!enabled || !dataDir) return { skipped: true, reason: "disabled" };
  const stampPath = path.join(dataDir, "patches", "last-cleanup.json");
  const now = Date.now();
  try {
    const st = JSON.parse(fs.readFileSync(stampPath, "utf8"));
    if (st && Number(st.at) > 0 && now - Number(st.at) < MIN_INTERVAL_MS) {
      return { skipped: true, reason: "throttled" };
    }
  } catch (err) { /* 没有记录 = 首次 */ }
  const summary = runCleanup(opts);
  try {
    fs.mkdirSync(path.dirname(stampPath), { recursive: true });
    fs.writeFileSync(stampPath, JSON.stringify({ at: now, removed: summary.removed.length, freed_bytes: summary.freedBytes }, null, 2) + "\n");
  } catch (err) { /* 记不上时间戳就下次再跑 */ }
  return Object.assign({ skipped: false }, summary);
}

module.exports = { runCleanup, maybeRunStartupCleanup, KEEP_PATCH_BACKUPS, KEEP_MANUAL_BACKUPS, MIN_INTERVAL_MS };
