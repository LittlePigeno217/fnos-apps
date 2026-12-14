"use strict";

/**
 * 反向删除后的本地空目录清理（只清本地，不碰云端）。
 * 7 条硬保护 / 最多上追 3 层 / 延迟 2 秒 / 非递归 rmdir / 失败只记 WARN。
 */

const fs = require("node:fs");
const path = require("node:path");

const MAX_DEPTH = 3;
const MAX_DEPTH_HARD = 5;
const DEFAULT_DELAY_MS = 2000;

function isUnder(child, root) {
  const rel = path.relative(root, child);
  return rel !== "" && !rel.startsWith("..") && !path.isAbsolute(rel);
}

/**
 * 同步清理（供延迟队列调用；测试可直接调用）。
 * root: 本次配对本地输出根；forbidden: 额外禁删目录集合（含各源根/根目录）；
 * opts: { delayMs, logger, ledger, depth }
 */
async function pruneEmptyDirs(strmPath, opts = {}) {
  const delayMs = Number.isFinite(opts.delayMs) ? opts.delayMs : DEFAULT_DELAY_MS;
  const depth = Math.min(MAX_DEPTH_HARD, Math.max(0, Number.isFinite(opts.depth) ? opts.depth : MAX_DEPTH));
  const logger = typeof opts.logger === "function" ? opts.logger : () => {};
  const ledger = typeof opts.ledger === "function" ? opts.ledger : () => {};
  const root = opts.root ? String(opts.root) : "";
  const forbidden = new Set(["/", "/vol1", ...(opts.forbidden || [])].map((x) => path.resolve(String(x))));
  if (!root || depth <= 0) return [];
  let realRoot;
  try { realRoot = fs.realpathSync(root); } catch { return []; }
  forbidden.add(path.resolve(root));
  forbidden.add(realRoot);
  let cur = path.dirname(String(strmPath || ""));
  let prevBase = path.basename(String(strmPath || ""));
  const plan = [];
  const pruned = [];
  for (let level = 1; level <= depth; level += 1) {
    if (!cur || cur === "/" || cur === ".") break;
    // 硬保护：不在输出根严格子目录内 / 命中禁删集合 / 上层目录
    if (!isUnder(cur, root) && !isUnder(cur, realRoot)) break;
    if (forbidden.has(path.resolve(cur))) break;
    let lp, real, st;
    try { lp = fs.lstatSync(cur); } catch (err) {
      if (err && err.code !== "ENOENT") logger("WARN", `清理空目录失败：${cur} ${err && err.code ? err.code : err}`);
      break;
    }
    if (lp.isSymbolicLink()) break;                    // 符号链接目录：跳过
    if (!lp.isDirectory()) break;
    try { real = fs.realpathSync(cur); } catch { break; }
    if (!isUnder(real, realRoot)) break;               // realpath 必须仍在允许根内
    if (real === realRoot || forbidden.has(real)) break;
    let entries;
    try { entries = fs.readdirSync(cur); } catch (err) {
      logger("WARN", `清理空目录失败：${cur} ${err && err.code ? err.code : err}`);
      break;
    }
    const onlyChild = entries.length === 1 && entries[0] === prevBase;
    if (entries.length > 0 && !onlyChild) break;       // 还有内容：不动，停止上追
    plan.push({ dir: cur, dev: lp.dev, ino: lp.ino });
    prevBase = path.basename(cur);
    cur = path.dirname(cur);
  }
  if (!plan.length) return [];
  if (delayMs > 0) await new Promise((r) => setTimeout(r, delayMs));
  for (const item of plan) {
    try {
      // 重新检查：仍是空目录、身份一致、仍是真实目录
      const lp2 = fs.lstatSync(item.dir);
      if (lp2.isSymbolicLink() || !lp2.isDirectory()) continue;
      if (lp2.dev !== item.dev || lp2.ino !== item.ino) continue;
      const real2 = fs.realpathSync(item.dir);
      if (!isUnder(real2, realRoot)) continue;
      if (fs.readdirSync(item.dir).length !== 0) continue;  // 有内容就放弃
      fs.rmdirSync(item.dir);                               // 非递归：非空时系统会拒绝
      pruned.push(item.dir);
      logger("INFO", `已清理空目录：${item.dir}（由删除 ${path.basename(String(strmPath || ""))} 触发）`);
      ledger(item.dir);
    } catch (err) {
      if (err && err.code === "ENOENT") continue;           // 已不存在视为达成目标
      logger("WARN", `清理空目录失败：${item.dir} ${err && err.code ? err.code : err}`);
    }
  }
  return pruned;
}

module.exports = { pruneEmptyDirs, MAX_DEPTH, MAX_DEPTH_HARD, DEFAULT_DELAY_MS };
