"use strict";

/**
 * 115网盘助手 FPK —— API 层（Node.js 版）。
 *
 * 把 MoviePilot-Plugins p115liteassistant 里 115 相关的核心能力重写为
 * 独立进程可调用的方法：登录（扫码）、浏览、上传（秒传/增量）、签到、
 * 302 取链、日志与飞书通知。方法签名对齐插件 Api 的语义：统一返回
 * { success, message, data }；错误一律捕获异常并返回 success=false，
 * 绝不向上抛。
 *
 * Python 版用线程与锁（threading.RLock / threading.Lock）；Node.js 单线程
 * 事件循环天然串行化这些互斥点，这里用简单布尔/自旋标记替代，语义一致。
 */

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");
const http = require("node:http");
const https = require("node:https");

const { U115Client, U115AccessLimitError, U115AuthError, U115IncompleteListingError, sleep } = require("./client");
const { Notifier } = require("./notify");
const { Store } = require("./store");
const { UploadDirty, UploadDirState } = require("./upload-incremental");
const { StrmDirState, fingerprintOf } = require("./strm-dir-state");
const { runShadow, formatReportLine } = require("./shadow");
// P0-4：删除意图台账（只读记录，绝不调用 115）。关闭态删除也留证据，
// 供重建判定一票否决「删了又回来」；同时承担 P0-1「先记账后清理」的落盘顺序。
const {
  DeleteIntentLedger, STATE_DELETED, STATE_ABSENT, STATE_UNRESOLVED, STATE_FAILED,
} = require("./intent-ledger");
// 1.7.7：待重建标记（放弃并重建后，自动删除必须停手，直到 .strm 真的回来）
const { RebuildPending } = require("./rebuild-pending");
// 统一记录模型（批 1，灰度）：schema/校验/文案/旧字段配对 + records.ndjson 旁路 sink。
// 默认关闭（P115_RECORDS_SINK），关闭时本模块不产生任何 IO、不建任何文件。
const recordModel = require("./record-model");
const { CheckinLedger } = require("./checkin-ledger");
const { RetransferJournal } = require("./retransfer-journal");
// v1.8.8：自动删除轮次台账（可查：每轮删了几条、几条转待确认及原因）
const autoDeleteRuns = require("./auto-delete-runs");
// 媒体账本子系统已于 2026-09-21 下线（FP-2）：ledger/ledger_verify/library_drop 三个 action、
// server/ledger.js 与正文字段删除；仅保留 posixDirname 供 STRM 记录生成云目录使用。
// 删除前已 grep 全仓库确认无其他引用（含 server.js 内 store/history 联动，无读点）。

// 路径小工具：取 POSIX 云路径的父目录（STRM 记录生成 cloud_dir 用），以 '/' 分隔。
// 原 ledger.js 一并下线（FP-2），此处内联唯一仍被核心 STRM 使用的小函数。
function posixDirname(value) {
  const text = String(value || "").replace(/\\/g, "/").replace(/\/+$/, "");
  const index = text.lastIndexOf("/");
  if (index < 0) return "";
  return text.slice(0, index);
}

/** 从 .strm 内容解析网盘坐标（反向删除兜底）：115 302 地址里的 pickcode/file_name。
 * 兼容 pc/name 别名；解析不出任何坐标返回 null（调用方标记 unresolved，绝不猜着删）。 */
function parseStrmCoordinates(text) {
  const raw = String(text || "").trim();
  if (!raw) return null;
  let query = "";
  try {
    query = new URL(raw).search || "";
  } catch {
    const index = raw.indexOf("?");
    query = index >= 0 ? raw.slice(index) : "";
  }
  if (!query) return null;
  let params;
  try {
    params = new URLSearchParams(query);
  } catch {
    return null;
  }
  const pickcode = String(params.get("pickcode") || params.get("pc") || "").trim();
  const name = String(params.get("file_name") || params.get("name") || "").trim();
  if (!pickcode && !name) return null;
  return { pickcode, name };
}

/** STRM 路径 sanitize（TOP4）：网盘文件/目录名不可信，可能含 ../、分隔符、控制字符 →
 * 逐段清洗，剔除路径穿越与非法字符，保证输出只落在目标目录内。 */
function sanitizeStrmSegment(seg) {
  let s = String(seg == null ? "" : seg).replace(/\u0000/g, "");
  // Windows 保留/路径分隔符与控制字符统一替换为下划线
  s = s.replace(/[\\/:*?"<>|\x00-\x1f]/g, "_");
  s = s.replace(/^\.+/, "").replace(/[ .]+$/, ""); // 去首点（防 ../ 与隐藏文件）、去尾空格/点
  if (s === "" || s === "." || s === "..") s = "_";
  return s;
}

function sanitizeStrmRel(rel) {
  return String(rel == null ? "" : rel)
    .replace(/\\/g, "/")
    .split("/")
    .map(sanitizeStrmSegment)
    .filter(Boolean)
    .join("/");
}

/** 由（已 sanitize 的）相对路径推导 .strm 输出名。.iso 保留全名后缀（对齐插件）；
 * 其余去掉最后一段扩展名。keepExt=true 时保留原扩展（用于同名不同扩展去冲突）。 */
function strmOutName(sanRel, keepExt) {
  if (sanRel.toLowerCase().endsWith(".iso")) return `${sanRel}.strm`;
  if (keepExt) return `${sanRel}.strm`;
  return sanRel.replace(/\.[^.]+$/, "") + ".strm";
}

/** STRM 附带网盘字幕（播放器自动加载）的扩展名白名单。 */
const SUBTITLE_EXT = new Set([".srt", ".ass", ".ssa", ".sup", ".vtt"]);

/** 是否为 Kodi/Emby/Jellyfin 风格固定刮削名（有界白名单，避免误复制截图等无关图片）。
 *  `season*` 系列支持任意前缀数字（如 season1.jpg / season01-poster.jpg）。 */
const FIXED_SCRAPE_NAMES = [
  /^movie\.nfo$/i,
  /^tvshow\.nfo$/i,
  /^poster\.(jpg|png)$/i,
  /^fanart\.(jpg|png)$/i,
  /^backdrop\.(jpg|png)$/i,
  /^folder\.(jpg|png)$/i,
  /^season\d*\.(jpg|png)$/i,
  /^season\d*-(poster|fanart)\.(jpg|png)$/i,
];

/** 成人库（JavBus/Emby 成人刮削）刮削后缀白名单（有界枚举，不无限放宽）。
 *  命名模式：媒体名去扩展 + `-<后缀>` + .jpg/.png/.webp（如 JUR-705 abc-poster.jpg）。 */
const SCRAPE_SUFFIXES = [
  "poster",
  "fanart",
  "thumb",
  "backdrop",
  "landscape",
  "cover",
  "banner",
  "boxart",
];

/** 1.6.10：判定"目录（含子树）里还有没有媒体"时用的扩展名超集。
 *  ⚠️ 口径与"要不要生成 STRM"**不是一回事**：
 *     · 生成 STRM 用配置里的 upload_media_extensions（窄）；
 *     · 判断"能不能证明目录已空"用「配置 ∪ 本超集」（宽）—— 用户把配置裁成 .mkv,.mp4 时，
 *       目录里一个 影片.avi 仍然算媒体，否则会把还在用的 poster.jpg 删掉。
 *     漏算（少认一个媒体）→ 误删封面（不可逆）；多算 → 只是少删一个封面（无害）。 */
const DEFAULT_MEDIA_EXT_SUPERSET = new Set([
  ".mp4", ".mkv", ".ts", ".iso", ".rmvb", ".avi", ".mov", ".mpeg", ".mpg",
  ".wmv", ".3gp", ".asf", ".m4v", ".m4a", ".flv", ".m2ts", ".tp", ".f4v",
  ".mts", ".vob", ".webm", ".ogm", ".mxf", ".rm", ".divx", ".mp2", ".mpe",
]);
/** 子树判定的边界：超深度/超条目一律当作"还有媒体"（fail-closed，不猜）。 */
const FIXED_SCRAPE_SCAN_MAX_DEPTH = 6;
const FIXED_SCRAPE_SCAN_MAX_ENTRIES = 20000;
/** 固定名清理的告警阈值：正常一轮极少有目录真的空了，几十个目录同时空更像配对/挂载异常。 */
const FIXED_SCRAPE_MAX_DIRS = 20;
const FIXED_SCRAPE_MAX_FILES = 50;

/** 判断网盘同目录下的附件是否属于「刮削元数据」：满足任一条件即可——
 *  1) 固定刮削名（movie.nfo / poster.jpg 等）；
 *  2) 与媒体文件去扩展同名（大小写不敏感）的 .nfo/.jpg/.png/.webp；
 *  3) 媒体名去扩展 + 成人库刮削后缀（-poster/-fanart/-thumb 等，大小写不敏感，
 *     .jpg/.png/.webp）——兼容成人库刮削命名「影片名-poster.jpg」。 */
function isScrapeSidecar(cloudName, mediaBaseLower) {
  const name = String(cloudName || "").trim();
  if (!name) return false;
  if (FIXED_SCRAPE_NAMES.some((re) => re.test(name))) return true;
  const suffix = path.extname(name).toLowerCase();
  if (![".nfo", ".jpg", ".png", ".webp"].includes(suffix)) return false;
  const base = path.basename(name, path.extname(name)).toLowerCase();
  if (base === mediaBaseLower) return true;
  if (!mediaBaseLower) return false;
  // 成人库「影片名-后缀」模式（字符串比较，避免媒体名含正则特殊字符问题）
  const prefix = `${mediaBaseLower}-`;
  if (!base.startsWith(prefix)) return false;
  return SCRAPE_SUFFIXES.includes(base.slice(prefix.length));
}

/** 1.6.11（#17）：配置里**存在**的配对 id 集合（含已禁用的）。
 *  用途：识别"配对已被删除、账本里还留着"的孤儿记录 —— 这些记录不该再产生意图、
 *  也不该把它们的 target_dir 当成扫描根。注意：**不动 records 本身**（那是产品决策）。 */
function mappingIdsInConfig(config) {
  const ids = new Set();
  const mappings = Array.isArray(config && config.strm_mappings) ? config.strm_mappings : [];
  for (const mapping of mappings) {
    if (!mapping || typeof mapping !== "object") continue;
    const id = String(mapping.id || "");
    if (id) ids.add(id);
  }
  return ids;
}

function ok(data, message) {
  return { success: true, message: message || "", data: data === undefined ? {} : data };
}

function error(message, extra) {
  return Object.assign({ success: false, message, data: {} }, extra || {});
}

/** STRM 任务计数字段（进度回调与最终对账共用，保证两边口径一致）。 */
const STRM_COUNT_KEYS = [
  "added", "updated", "removed", "skipped", "errors",
  "subtitles", "subtitles_skipped", "subtitles_errors",
  "scrapes", "scrapes_skipped", "scrapes_errors",
];

function okResponse() {
  return ok;
}

/** 网关层错误信封：与 Server 方法返回结构一致。 */
function gatewayError(message) {
  return error(message);
}

// 前端可安全接收配置字段的白名单（隐藏 cookie/tokens 等敏感值）。
const PUBLIC_CONFIG_FIELDS = new Set([
  "enabled",
  "records_sink_enabled",
  "dup_enabled",
  "version",
  "rate_limit_profile",
  "login_client_type",
  "upload_mappings",
  "upload_include_sidecars",
  "upload_generate_strm",
  "upload_delete_source",
  "strm_reverse_delete",
  "strm_shadow_ledger",
  "strm_auto_delete",
  "strm_deep_scan_minutes",
  "strm_shadow_interval_seconds",
  "strm_shadow_max_items",
  "upload_conflict_policy",
  "upload_media_extensions",
  "upload_sidecar_extensions",
  "upload_risk_profile",
  "watch_enabled",
  "strm_mappings",
  "strm_incremental",
  "strm_copy_sidecar",
  "strm_timing",
  "strm_cleanup_sidecars",
  "cleanup_after_hotfix",
  "strm_play_mode",
  "strm_base_url",
  "relay_port",
  "checkin_enabled",
  "checkin_time_range",
  "checkin_notify",
  "feishu_enabled",
  "feishu_webhook",
]);

// 日志里显示中文名，避免把配置键直接甩给用户（见 generated/log-technical-names.md）。
const CONFIG_LABELS = {
  enabled: "总开关", records_sink_enabled: "操作记录", dup_enabled: "查重功能",
  rate_limit_profile: "限流策略", upload_mappings: "上传配对",
  upload_include_sidecars: "附属文件", upload_generate_strm: "上传后生成 STRM",
  upload_delete_source: "上传后删除源文件", strm_reverse_delete: "联动删网盘",
  strm_delete_poll_seconds: "联动删网盘检查间隔", strm_intent_retention_days: "操作记录保留天数",
  strm_shadow_ledger: "同步情况检查",
strm_auto_delete: "自动删除",
  strm_shadow_interval_seconds: "同步检查间隔", strm_shadow_max_items: "同步检查条目上限",
  upload_conflict_policy: "身份冲突处理方式", upload_media_extensions: "媒体扩展名",
  upload_sidecar_extensions: "附属文件扩展名", upload_risk_profile: "上传风控",
  watch_enabled: "文件监听", strm_mappings: "STRM 配对", strm_incremental: "只生成新增",
  strm_copy_sidecar: "附带字幕与海报", strm_timing: "性能计时",
  cleanup_after_hotfix: "热更后自动清理备份",   strm_cleanup_sidecars: "清理附属文件", strm_play_mode: "播放方式", strm_base_url: "播放地址",
  relay_port: "中转端口", checkin_enabled: "自动签到", checkin_time_range: "签到时段",
  checkin_notify: "签到通知", feishu_enabled: "飞书通知", feishu_webhook: "飞书机器人地址",
};
const DELETE_SOURCE_LABELS = {
  sync: "同步清理", scan: "扫描清理", "scan-unresolved": "扫描清理（无法确认）",
  watch: "文件监听", "watch-unresolved": "文件监听（无法确认）",
  tombstone: "待删除记录", sweep: "例行巡检",
};
const deleteSourceLabel = (s) => DELETE_SOURCE_LABELS[String(s || "sync")] || "同步清理";

const configLabel = (k) => CONFIG_LABELS[String(k)] || String(k);

// 只允许用户从界面改这些键。
const EDITABLE_CONFIG_FIELDS = new Set([
  "enabled",
  "records_sink_enabled",
  "dup_enabled",
  "rate_limit_profile",
  "upload_mappings",
  "upload_include_sidecars",
  "upload_generate_strm",
  "upload_delete_source",
  "strm_reverse_delete",
  "strm_shadow_ledger",
  "strm_auto_delete",
  "strm_deep_scan_minutes",
  "strm_shadow_interval_seconds",
  "strm_shadow_max_items",
  "upload_conflict_policy",
  "upload_media_extensions",
  "upload_sidecar_extensions",
  "checkin_enabled",
  "checkin_time_range",
  "checkin_notify",
  "feishu_enabled",
  "feishu_webhook",
  "upload_risk_profile",
  "strm_mappings",
  "strm_incremental",
  "strm_copy_sidecar",
  "strm_timing",
  "strm_cleanup_sidecars",
  "cleanup_after_hotfix",
  "strm_play_mode",
  "strm_base_url",
  "relay_port",
]);

// 界面日志（logs/app.log / 日志页）的来源白名单：record-model 的 SOURCES 之外，
// 额外放行 STRM（历史调用方显式声明，不参与 sink 归一）与 DUP（查重操作）。
// 只用于界面展示层，sink 侧 STRM→SYNC 的归一逻辑不受影响。
const UI_LOG_SOURCES = new Set([...recordModel.SOURCES, "STRM", "DUP"]);

// ── STRM 反向删除（本地 .strm 已删 → 网盘媒体进 115 回收站）硬限制 ──
// 单轮最多处理 200 个候选，避免一次性对网盘发起过多删除；轮询间隔 5-300 秒。
const STRM_DELETE_MAX_PER_TICK = 200;
const STRM_DELETE_DEFAULT_SECONDS = 10;
const STRM_DELETE_MIN_SECONDS = 5;
const STRM_DELETE_MAX_SECONDS = 300;
// 墓碑连续失败上限：满 5 次标记 failed，保留待「立即处理」手动重试。
const STRM_DELETE_TOMBSTONE_MAX_ATTEMPTS = 5;
// 目录事件静默窗口：fs.watch 一次删除会连发多个事件，300ms 后统一复核。
const STRM_WATCH_DEBOUNCE_MS = 300;
// .strm 内 expires 距现在超过 3 天视为内容仍新鲜，同步不重写（避免每日全量重写）。
const STRM_FRESHNESS_MIN_SECONDS = 3 * 86400;
// 影子账本：strm_shadow_interval_seconds=0（仅启动跑一次）时索引仍会断点续扫，
// 未扫完就按 5s 短延迟继续推进，最多再推 20 轮（约 100s），避免索引永久卡在半截。
const SHADOW_INDEX_CATCHUP_DELAY_MS = 5000;
const SHADOW_INDEX_CATCHUP_MAX_ROUNDS = 20;

const DUP_SCHEMA_VERSION = 2;
// M1：编码/季集/分段标记常与数字连写（HDR10 / HEVC10 / DDP51 / SEASON-01），
// 番号提取前先剔除这些 token（含其后紧邻数字），避免被当成番号本体。
const DUP_ID_STOPWORDS = ["HDR", "HEVC", "AVC", "AAC", "DDP", "EAC", "AC3", "DTS", "ATMOS", "SEASON", "EP", "CD", "DISC", "PART", "VOL"];
const DUP_ID_STOPWORD_RE = new RegExp("\\b(?:" + DUP_ID_STOPWORDS.join("|") + ")\\d*\\b", "g");





/** 1.6.14：把"其他"拆开的全局计数器。只在分段计时开关打开时累加（PERF.on）。
 *  为什么用全局而不是逐个函数传参：像快照读写、日志落盘发生在**别的对象/定时器**里
 *  （_strmDeleteWatcher 的 tick），它们同步阻塞事件循环、直接抬高整轮同步的墙钟时间，
 *  但并不在任何一段的调用栈里 —— 只能在发生处计数，再在配对结束时取差值。 */
/** M0 观测：事件循环延迟直方图 + 网盘等待累计（只读，不改变任何行为）。 */
let __loopHist = null;
try {
  const { monitorEventLoopDelay } = require("node:perf_hooks");
  __loopHist = monitorEventLoopDelay({ resolution: 20 });
  __loopHist.enable();
} catch (err) { __loopHist = null; }
const CLOUD = { ms: 0, n: 0, max: 0 };
function cloudAdd(ms) {
  CLOUD.ms += ms; CLOUD.n += 1; if (ms > CLOUD.max) CLOUD.max = ms;
}
const CLOUD_BASE = 'c';
const PERF = {
  on: false,
  recordsReadMs: 0, recordsReadN: 0,   // 账本读（records.json parse）
  recordsWriteMs: 0, recordsWriteN: 0, // 账本写（stringify + 落盘）
  snapReadMs: 0, snapReadN: 0,         // 快照读（strm_watch_snapshot.json parse）
  snapWriteMs: 0, snapWriteN: 0,       // 快照写（stringify + 落盘）
  logMs: 0, logN: 0,                   // run-log 追加
  parseMs: 0, parseN: 0,               // .strm 内容解析（⊂ 写段）
  matchMs: 0, matchN: 0,               // 侧车匹配（mediaBaseByDir + isScrapeSidecar）
};
function perfAdd(msKey, nKey, t0) {
  if (!PERF.on) return;
  PERF[msKey] += Date.now() - t0;
  PERF[nKey] += 1;
}
function perfSnapshot() {
  return {
    recordsReadMs: PERF.recordsReadMs, recordsReadN: PERF.recordsReadN,
    recordsWriteMs: PERF.recordsWriteMs, recordsWriteN: PERF.recordsWriteN,
    snapReadMs: PERF.snapReadMs, snapReadN: PERF.snapReadN,
    snapWriteMs: PERF.snapWriteMs, snapWriteN: PERF.snapWriteN,
    logMs: PERF.logMs, logN: PERF.logN,
    parseMs: PERF.parseMs, parseN: PERF.parseN,
    matchMs: PERF.matchMs, matchN: PERF.matchN,
    cloudMs: CLOUD.ms, cloudN: CLOUD.n, cloudMax: CLOUD.max,
  };
}
// 逐目录监听上限：Node 的 recursive 监听不可靠，改为枚举子目录逐个 watch；超过上限只监听前 2000 个。
const STRM_WATCH_MAX_DIRS = 2000;
// 增量清理宽限：本轮同步开始前 5 秒内写入/记账的 .strm 一律不当作失效（防秒传新文件被旧清单误删）。
const STRM_SYNC_CLEANUP_GRACE_MS = 5000;

// ── 1.6.3 数据安全守卫（真机校验矩阵 DC/SC 批次的代码侧修复）────────────────
// 事件级根目录守卫：删除动作前必须证明「配对源输出根」本身可读且身份未变。
// 拒绝时一律不删、记 WARN、降为 pending_confirm（人工确认才动网盘）。
// 身份 = (dev, ino) + realpath，基线在启用/进程启动时对根目录做第一次观测时建立；
// 卸载重挂、软链改指向、上层整目录改名/替换都会让身份对不上 → 不删。
// 守卫每次都现探（stat + opendir 各一次系统调用，远低于一次 115 请求），
// 只对 WARN 日志做去重，避免一个坏挂载把日志刷爆。
const STRM_ROOT_GUARD_LOG_MS = 5000;
// 事件级熔断：同一输出根在窗口内出现大量「疑似失效」→ 停止自动删除，转人工确认。
// 依据：人工删一整季（常见 8-40 集）不应误触；单轮上限 200（STRM_DELETE_MAX_PER_TICK），
// 阈值取 1/4 = 50；窗口取两个 10s 轮询周期 = 30s。要调整改这两个常量即可（无新配置键）。
const STRM_BREAKER_WINDOW_MS = 30000;
const STRM_BREAKER_MAX_EVENTS = 50;
// 事件批次的执行冷却：同一输出根的事件先攒 STRM_WATCH_DRAIN_SETTLE_MS 再执行一次 drain。
// 目的是让「批量 rm/mv 产生的一串事件」在动网盘之前就被熔断整体看见 —— 逐个事件立即执行
// 会让先到的几十条在熔断触发前就被删掉。单文件删除仍约 300ms(防抖)+800ms(冷却)≈1.1s 执行，
// 与既有「1~2 秒内自动删除」的承诺一致；10s 轮询继续作为漏事件的兜底。
const STRM_WATCH_DRAIN_SETTLE_MS = 800;
const BROWSE_CACHE_TTL_MS = 90 * 1000;   // 1.6.6：浏览缓存 TTL（原来无 TTL；上传/联动删网盘后界面长期旧列表）
// 1.7.6：确认队列里「台账类」条目的网盘实况缓存（只读列目录，避免每次轮询都打 115）。
const CONFIRM_CLOUD_TTL_MS = 60 * 1000;
// ── 1.6.8 清理安全阀（对齐 MoviePilot p115strmhelper 的三道闸）────────────────
// 目的：把"删除的安全性"从"靠逐条记录"换成"靠统计学保护"。
// 阈值做成模块常量、不新增配置键（配置项已经够多，且这几个值需要"不可随手调大"）。
const STRM_CLEANUP_ABS_FLOOR = 10;        // 候选 ≤10 个时永不因比例触发（小配对/日常小改动不该被打断）
const STRM_CLEANUP_RATIO_MAX = 0.02;      // 候选 /(expected+候选) > 2% 视为异常（3013 库 ≈ 60 个）
const STRM_CLEANUP_CV_MAX = 1.0;          // 连续三次删除量的变异系数上限
const STRM_CLEANUP_CV_MIN_MEAN = 3;       // 均值 <3 时 CV 无意义（0/0/5 这类小打小闹一律放行）
const STRM_CLEANUP_WINDOW = 3;            // 观察窗口长度（与原版一致：三次稳定性）
const STRM_CLEANUP_GUARD_FILE = "strm_cleanup_guard";

function mask(value) {
  if (typeof value === "string" && value.length > 8) {
    return value.slice(0, 4) + "****" + value.slice(-4);
  }
  return value;
}

class FileWatcher {
  constructor(server) {
    this._server = server;
    this._interval = null;
    this._intervalMs = 30000;          // 轮询间隔
    this._stabilityMs = 60000;         // 文件稳定等待期（需保持 size 不变）
    this._snapshots = new Map();       // mappingId → { ts, snapshot: Map<relPath,size>, pending: Map<relPath,{firstSeen,stabilizing,size}> }
    this._started = false;
    // 持久化监听状态：区分「真正首次配置（只建基线）」与「重启恢复（补传未记录文件）」
    this._statePath = path.join(this._server.store._dir || ".", "watcher_state.json");
    this._state = this._loadState();
  }

  _loadState() {
    try { return JSON.parse(fs.readFileSync(this._statePath, "utf8")) || {}; }
    catch { return {}; }
  }

  _saveState() {
    try { fs.writeFileSync(this._statePath, JSON.stringify(this._state)); }
    catch { this._probe?.("watch_state_save"); /* 状态保存失败不影响监听 */ }
  }

  start() {
    if (this._interval) return;
    this._interval = setInterval(() => this._tick(), this._intervalMs);
    this._started = true;
    setImmediate(() => this._tick());  // 立即跑第一轮
    // P1 断点续跑：上次没传成功的文件所在配对，启动后立刻补跑一轮
    try {
      const ids = this._server._uploadDirty.mappingIds();
      if (ids.length) {
        for (const id of ids) this._server._uploadWorker.submit(id);
        console.log(`[FileWatcher] 发现 ${ids.length} 个配对有未完成上传，已续跑`);
      }
    } catch (err) { /* 续跑失败由下一轮轮询兜底 */ }
    console.log(`[FileWatcher] 已启动，轮询间隔 ${this._intervalMs / 1000}s`);
  }

  stop() {
    if (this._interval) { clearInterval(this._interval); this._interval = null; }
    this._snapshots.clear();
    this._started = false;
    console.log("[FileWatcher] 已停止");
  }

  status() {
    const entries = [];
    const seen = new Set();
    for (const [mappingId, snap] of this._snapshots) {
      const status = this._watcherMappingStatus(mappingId, snap);
      entries.push(status);
      seen.add(String(mappingId));
    }
    // 已启用、已配源目录、但还没跑到第一轮扫描 → starting（前端显示「启动中」，不显示「未监听」）
    const config = this._server.store.getConfig();
    for (const m of (config.upload_mappings || [])) {
      if (!m || typeof m !== "object" || m.enabled === false || !m.source) continue;
      const id = String(m.id || "");
      if (!id || seen.has(id)) continue;
      entries.push({ id, name: m.name || "?", source: m.source, enabled: true, files: 0, pending: 0, starting: true });
    }
    return { running: this._started, interval_ms: this._intervalMs, mappings: entries };
  }

  /** 清掉已不存在/已停用配对的快照（删配对、停用配对时调用）。 */
  pruneSnapshots(activeIds) {
    const keep = activeIds instanceof Set ? activeIds : new Set(Array.from(activeIds || []).map(String));
    for (const key of Array.from(this._snapshots.keys())) {
      if (!keep.has(String(key))) this._snapshots.delete(key);
    }
  }

  _watcherMappingStatus(mappingId, snap) {
    const config = this._server.store.getConfig();
    const mapping = (config.upload_mappings || []).find(m => String(m.id || "") === mappingId);
    const pending = [];  // {path, firstSeen}
    for (const [relPath, p] of snap.pending) pending.push({ path: relPath, first_seen: p.firstSeen });
    return {
      id: mappingId,
      name: mapping ? mapping.name : "?",
      source: mapping ? mapping.source : "?",
      enabled: mapping ? mapping.enabled !== false : false,
      files: snap.snapshot.size,
      pending: pending.length,
      pending_details: pending.slice(0, 5),
    };
  }

  async _tick() {
    if (!this._started) return;
    if (this._server._riskLimited()) {
      if (!this._riskSkipLogged) {
        this._riskSkipLogged = true;
        console.log("[FileWatcher] 风控冷却中，暂停扫描（冷却结束后自动恢复）");
      }
      return;
    }
    this._riskSkipLogged = false;
    const config = this._server.store.getConfig();
    const mappings = (config.upload_mappings || []).filter(m => m.enabled !== false);
    for (const mapping of mappings) {
      const mappingId = String(mapping.id || "");
      if (!mappingId) continue;
      try {
        const __mT0 = Date.now();
        const __mPerf0 = perfSnapshot();
        await this._scanMapping(mapping, config);
        const __mTotal = Date.now() - __mT0;
        if (__mTotal >= 2000) {
          const d = (k) => Math.max(0, (PERF[k] || 0) - (__mPerf0[k] || 0));
          console.log(`[文件监听] ${mapping.name} 本轮偏慢：用时 ${this._server._fmtMs(__mTotal)}，` +
            `记录读取 ${this._server._fmtMs(d("recordsReadMs"))}，清单写入 ${this._server._fmtMs(d("snapWriteMs"))}`);
        }
      } catch (err) {
        console.warn(`[FileWatcher] 扫描配对 ${mapping.name} 异常：${err.message}`);
      }
    }
  }

  async _scanMapping(mapping, config) {
    const mappingId = String(mapping.id || "");
    const [source, sourceErr] = this._server._authorizedLocalPath(mapping.source);
    if (source === null) return;  // 无效路径跳过
    if (!fs.existsSync(source)) return;
    if (!String(mapping.target_cid || "").trim()) return;   // 1.6.6：缺 target_cid 不再默认上传到根

    // 创建当前快照
    const now = Date.now();
    const currentSnapshot = new Map();
    const mediaExts = extensionSet(config.upload_media_extensions);
    const sidecarExts = extensionSet(config.upload_sidecar_extensions);
    const includeSidecars = config.upload_include_sidecars !== false;

    this._skippedDirs = 0;
    await this._scanDirAsync(source, source, (relPath, stat) => {
      const suffix = path.extname(relPath).toLowerCase();
      if (!suffix) return;
      if (!mediaExts.has(suffix) && !(includeSidecars && sidecarExts.has(suffix))) return;
      currentSnapshot.set(relPath, stat.size);
    }, { mappingId });

    // 获取或初始化该配对的快照状态
    if (!this._snapshots.has(mappingId)) {
      this._snapshots.set(mappingId, { ts: now, snapshot: new Map(), pending: new Map(), baseline: true });
    }
    const snap = this._snapshots.get(mappingId);
    const prevSnapshot = snap.snapshot;
    const pending = snap.pending;
    const isBaseline = snap.baseline;
    let hasNewFiles = false;

    if (isBaseline) {
      // 基线：区分首次配置与重启恢复。
      //  - 首次配置（watcher_state 无该配对）→ 只建快照，避免把目录历史文件突击上传
      //  - 重启恢复（watcher_state 已 active）→ 用持久化上传记录核对，把「无记录」文件
      //    视为待上传（补传），防止上传任务执行期间应用重启后剩余文件被基线吞掉
      const stateEntry = this._state[mappingId];
      const isFirst = !stateEntry || !stateEntry.active;
      if (!isFirst) {
        const records = this._server.store.getUploadRecords();
        const targetCid = String(mapping.target_cid || "0");
        for (const [relPath, size] of currentSnapshot) {
          // TOP6：必须用绝对路径核对账本——records 以绝对路径为键（上传扫描用
          // path.join(source, name) 落键），watcher 快照键是相对路径，直接用相对路径
          // 会让 statSync 相对 cwd 解析失败、pathKey 相对 homedir 解析错位，
          // 重启恢复时把「已上传文件」全部误判为待上传（整目录重传）。
          const absolutePath = path.join(source, relPath);
          try {
            if (!records.hasChanged(absolutePath, targetCid)) {
              this._skipTrace?.("UPLOAD", "上传", absolutePath, "S_ALREADY_UPLOADED", "记录里已有（大小/时间未变）");
              continue; // 已有记录：已上传过，跳过
            }
          } catch {
            /* 记录异常按待上传处理 */
          }
          if (!pending.has(relPath)) {
            pending.set(relPath, { firstSeen: now, size });
          }
        }
      }
      // 本轮基线后标记已监听，重启后即为「恢复」而非「首次」
      this._state[mappingId] = { active: true, ts: now };
      this._saveState();
    } else {
      // diff：新增/修改文件 → pending（等稳定）
      for (const [relPath, size] of currentSnapshot) {
        if (prevSnapshot.has(relPath)) {
          const prevSize = prevSnapshot.get(relPath);
          if (prevSize !== size && !pending.has(relPath)) {
            // 文件被修改：重置稳定期
            pending.set(relPath, { firstSeen: now, size });
          }
          continue;
        }
        // 新文件：首次发现
        if (!pending.has(relPath)) {
          pending.set(relPath, { firstSeen: now, size });
        }
      }
    }

    // 稳定性检查：pending 里的大小连续不变且超过稳定期 → 触发上传
    for (const [relPath, p] of pending) {
      const size = currentSnapshot.get(relPath);
      if (size === undefined) {
        // 文件已消失（被移动/删除），放弃追踪
        pending.delete(relPath);
        continue;
      }
      if (p.size !== size) {
        // 还在写：重置
        p.firstSeen = now;
        p.size = size;
        continue;
      }
      if (now - p.firstSeen >= this._stabilityMs) {
        // 稳定 → 记入脏集合（落盘，重启后可续传），再触发上传
        try {
          this._server._uploadDirty.add(path.join(source, relPath), {
            size,
            mappingId: String(mappingId),
            targetCid: String(mapping.target_cid || ""),
            reason: "watch",
          });
        } catch (err) { /* 脏集合写失败不影响上传 */ }
        pending.delete(relPath);
        hasNewFiles = true;
      }
    }

    // 更新快照（基线扫描后标记完成）
    snap.ts = now;
    snap.snapshot = currentSnapshot;
    snap.baseline = false;

    // P1：本轮扫描结束把目录状态与脏集合落盘（下一轮/重启后据此跳过未变目录）
    try {
      this._server._uploadDirState.flush();
      this._server._uploadDirty.flush();
    } catch (err) { /* 状态落盘失败不影响上传 */ }

    // 有稳定新文件 → 触发一次扫描
    if (hasNewFiles) {
      console.log(`[FileWatcher] 配对 ${mapping.name} 检测到新增文件，触发上传扫描`);
      this._server._uploadWorker.submit(mappingId);
    }
  }

  _scanDir(baseDir, directory, callback) {
    let names;
    try {
      names = fs.readdirSync(directory, { withFileTypes: true });
    } catch { return; }
    names.sort();
    for (const dirent of names) {
      if (dirent.name.startsWith(".")) continue;  // 跳过隐藏文件/目录
      const fullPath = path.join(directory, dirent.name);
      const relPath = path.relative(baseDir, fullPath);
      if (dirent.isDirectory()) {
        this._scanDir(baseDir, fullPath, callback);
      } else if (dirent.isFile()) {
        try {
          const stat = fs.statSync(fullPath);
          callback(relPath, stat);
        } catch { continue; }
      }
    }
  }

  /** 与 _scanDir 同规则（跳过隐藏项、只回调普通文件、同样的排序），
   *  但改用异步读取并每 25ms 让出事件循环：上传监听器每 30 秒要遍历整个媒体库目录，
   *  同步版本会把后端整段堵住。 */
  async _scanDirAsync(baseDir, directory, callback, options) {
    const opts = options || {};
    const mappingId = String(opts.mappingId || "");
    let lastYieldAt = Date.now();
    const yieldIfDue = async () => {
      if (Date.now() - lastYieldAt < 25) return;
      lastYieldAt = Date.now();
      await new Promise((resolve) => setImmediate(resolve));
    };
    const walk = async (dir) => {
      let names;
      try {
        names = await fs.promises.readdir(dir, { withFileTypes: true });
      } catch { return; }
      names.sort();
      // P1：目录 mtime + 直接子项数都没变、且没到深扫周期 → 整目录跳过逐文件 stat。
      // 依据：目录 mtime 只在新增/删除/改名时变（内容改写不变），所以内容级改动由
      // 周期深扫（默认 6 小时）与上传记录指纹兜底。
      if (mappingId) {
        let dirStat = null;
        try { dirStat = await fs.promises.stat(dir); } catch { dirStat = null; }
        const dirInfo = { mtimeMs: dirStat ? dirStat.mtimeMs : 0, childCount: names.length };
        // 只有「叶子目录」才能整段跳过：父目录的 mtime 不会因为深层新增文件而变化，
        // 跳过父目录会把整棵子树一起跳过（新文件永远发现不了、也不留日志）。
        const hasSubdir = names.some((d) => d.isDirectory());
        if (!hasSubdir && this._server._uploadDirState.canSkip(mappingId, dir, dirInfo)) {
          this._skippedDirs = (this._skippedDirs || 0) + 1;
          return;
        }
        this._server._uploadDirState.remember(mappingId, dir, dirInfo);
      }
      for (const dirent of names) {
        if (dirent.name.startsWith(".")) continue;  // 跳过隐藏文件/目录
        const fullPath = path.join(dir, dirent.name);
        const relPath = path.relative(baseDir, fullPath);
        if (dirent.isDirectory()) {
          await yieldIfDue();
          await walk(fullPath);
        } else if (dirent.isFile()) {
          await yieldIfDue();
          let stat = null;
          try {
            stat = await fs.promises.stat(fullPath);
          } catch { continue; }
          callback(relPath, stat);
        }
      }
    };
    await walk(directory);
  }
}
/**
 * STRM 反向删除监听（1.4.9：事件驱动 + 墓碑）。
 *
 * 事件：对每个启用配对的 target_dir 建立 fs.watch({recursive:true})；.strm 消失后
 * 300ms 复核仍不存在 → 立即写墓碑并处理。监听建立失败（ENOSPC、平台不支持递归等）
 * 只记 WARN，自动退回 10s 快照轮询，异常绝不冒泡。
 *
 * 墓碑：<data>/strm_delete_tombstones.json，key=绝对 .strm 路径。它是「删除意图」的
 * 持久事实源：删除成功后同步不得把 .strm 写回来；处理成功/网盘已不存在时移除，
 * 失败累加 attempts，满 5 次标记 failed 等手动重试。
 *
 * 快照 <data>/strm_watch_snapshot.json 继续记录磁盘上仍存在的 .strm 网盘坐标，
 * 用于发现停机期间被删的 .strm（转墓碑）以及进程重启后的兜底。
 */
class StrmDeleteWatcher {
  constructor(server) {
    this._server = server;
    this._timer = null;
    this._running = false;
    this._intervalMs = STRM_DELETE_DEFAULT_SECONDS * 1000;
    this._snapshot = null;
    this._tombstones = null;
    // D1：执行器互斥。_tick（定时/事件 drain）与 retryPending（手动）共用
    // _runAcc / _runSeen / _inflightPickcodes / _deletedThisTick 这批状态，
    // 同一时刻只允许一个执行器持有；后来者不排队（定时轮静默跳过，手动入口回 busy）。
    // 空串 = 空闲；"tick" / "manual" = 当前持有者。
    this._execOwner = "";
    this._lastTickAt = 0;
    this._lastResult = "";
    this._inflightPickcodes = new Set();
    this._deletedThisTick = new Set();
    // v1.8.8：本轮自动删除台账（轮内累计，轮末落盘；空轮不写）。
    // _runSeen 让"同一路径一轮只记一次"，先给出的原因最准（证据判定 > 兜底守卫）。
    this._runAcc = null;
    this._runSeen = new Map();
    this._watchTargets = new Map();   // dir -> { watcher, ok, error }
    this._watchTimers = new Map();    // 绝对路径 -> 300ms 防抖定时器
    this._selfUnlinks = new Map();    // 绝对路径 -> 自清理标记过期定时器
    // 1.6.5：同步增量清理（walkRemove）自删的路径 —— 给 _tick 快照推断用的带过期登记。
    // 与 _selfUnlinks 的区别：那个是 15s 一次性标记，只服务事件通道（同频）；
    // _tick 是另一个定时器（默认 10s 一轮，可配到 300s），生命周期不同频，所以单列一份带 TTL 的。
    // 绝对路径 -> 过期时间（epoch ms）。命中即消费，过期即失效，绝不跨进程（重启清空）。
    this._selfCleaned = new Map();
    this._unresolvedLogged = new Set(); // 解析不出网盘坐标的路径（每个只告警一次）
    this._baselineAt = 0;             // P0-0 删除判定基准（epoch ms），0=尚未建立
    this._lastResetReason = "";       // 最近一次基准重置原因（enable / start）
    this._lastBaselineReset = null;   // 最近一次基准重置结果（status 只读展示用）
    // 1.6.3 守卫状态（全部内存态，进程重启/开关重开即重建基线，不落盘、不新增配置键）
    this._rootIdentities = new Map(); // 输出根 -> { dev, ino, real, captured_at }
    this._rootGuardWarnAt = new Map(); // 日志去重：根/来源 -> 最近一次 WARN 时间
    this._breaker = new Map();        // 输出根 -> { hits: number[], tripped_at: number }
    this._rootDrainTimers = new Map(); // 输出根 -> 批次冷却定时器（攒够一批再 drain）
    this._guardDegraded = 0;          // 本次运行内「守卫拒绝 → 转待确认」计数（status 可见）
  }

  _dataFile(name) {
    const store = this._server.store || {};
    const dir = store.dir || store._dir;
    return dir ? path.join(dir, name) : null;
  }

  _snapshotPath() {
    return this._dataFile("strm_watch_snapshot.json");
  }

  _tombstonePath() {
    return this._dataFile("strm_delete_tombstones.json");
  }

  _baselineFilePath() {
    return this._dataFile("strm_delete_baseline.json");
  }

  /** P0-0：生效基准（epoch ms）。只有「基准之后仍在磁盘上出现过」的快照条目
   *  才允许推断成删除；基准之前就已经消失的差异一律不追认。 */
  _loadBaseline() {
    if (this._baselineAt > 0) return this._baselineAt;
    const file = this._baselineFilePath();
    if (!file) return this._baselineAt;
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      const at = parseInt(parsed && parsed.baseline_at, 10);
      if (Number.isFinite(at) && at > 0) this._baselineAt = at;
      // 重启后仍能展示上一次重置的规模（status().baseline_reset）。
      if (!this._lastBaselineReset && parsed && parsed.baseline_at) {
        this._lastBaselineReset = {
          at,
          reason: String(parsed.reason || ""),
          dropped_snapshot: parseInt(parsed.dropped_snapshot, 10) || 0,
          disarmed_tombstones: parseInt(parsed.disarmed_tombstones, 10) || 0,
          kept_watch_tombstones: parseInt(parsed.kept_watch_tombstones, 10) || 0,
        };
      }
    } catch { this._probe?.("baseline_load"); /* 首次运行或损坏：保持 0，由 start() 重建 */ }
    return this._baselineAt;
  }

  _saveBaseline(payload) {
    const file = this._baselineFilePath();
    if (!file) return;
    let tmpPath = "";   // 写盘失败时清理临时文件
    try {
      const tmp = `${file}.tmp`;
      tmpPath = tmp;
      fs.writeFileSync(tmp, JSON.stringify(payload));
      fs.renameSync(tmp, file);
      tmpPath = "";
    } catch (err) {
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      console.warn(`[STRM] 联动删网盘基准保存失败：${err.message}`);
    }
  }

  /** P0-0：重置删除判定基准，绝不追认历史删除。
   *
   *  reason="enable"（用户把开关从关拨到开）：全量 disarm —— 关闭期间删掉的 .strm
   *    在快照里留下的差异，以及关闭前就排队未执行的墓碑，一律不执行，等人工确认。
   *  reason="start"（进程启动）：只 disarm 无来源标记 / 快照推断型墓碑；保留
   *    origin="watch"（上一次运行期间用户实时删除、意图明确）的墓碑继续自动执行，
   *    避免每次重启把待办全变成人工确认。
   *
   *  同时清掉「快照里有、磁盘上已不存在」的旧条目：这些差异发生在基准之前，
   *  记录下来就会在下一轮被推断成删除，正是追溯删除的入口。
   */
  resetBaseline(reason) {
    const why = String(reason || "start");
    const now = Date.now();
    const snapshot = this._ensureSnapshot();
    let droppedSnapshot = 0;
    for (const filePath of Object.keys(snapshot)) {
      let exists = false;
      try { exists = fs.existsSync(filePath); } catch { exists = false; }
      if (!exists) {
        delete snapshot[filePath];
        droppedSnapshot += 1;
      }
    }
    this._saveSnapshot();
    const tombstones = this._ensureTombstones();
    let disarmed = 0;
    let kept = 0;
    for (const [key, tombstone] of Object.entries(tombstones)) {
      if (!tombstone || typeof tombstone !== "object") continue;
      const fromWatch = tombstone.origin === "watch";
      if (why === "enable" || !fromWatch) {
        if (tombstone.armed !== false) {
          tombstone.armed = false;
          tombstone.disarmed_at = now;
          tombstone.disarmed_reason = why;
          disarmed += 1;
        }
      } else if (tombstone.armed !== false) {
        kept += 1;
      }
      // 基准之前产生的墓碑即使继续执行，也必须晚于基准才允许动网盘
      if (!tombstone.baseline_at) tombstone.baseline_at = now;
      void key;
    }
    this._saveTombstones();
    this._baselineAt = now;
    this._lastResetReason = why;
    // 1.6.3：基准重置 = 重新开始信任的时点，根目录身份基线也必须重建，
    // 否则上一轮运行里被替换过的根目录会一直被判「身份不符」而永远只能人工确认。
    this._rootIdentities.clear();
    this._rootGuardWarnAt.clear();
    this._breaker.clear();
    this._selfCleaned.clear();   // 1.6.5：基准重置后旧的自清理登记一律作废（快照已重建，不再需要豁免）
    this._saveBaseline({
      baseline_at: now,
      reason: why,
      dropped_snapshot: droppedSnapshot,
      disarmed_tombstones: disarmed,
      kept_watch_tombstones: kept,
      updated_at: now,
    });
    if (droppedSnapshot || disarmed) {
      console.warn(
        `[STRM] 联动删网盘基准已重置（${why}）：丢弃 ${droppedSnapshot} 条历史差异快照，` +
        `冻结 ${disarmed} 条历史删除意图（不执行，需手动确认）`
      );
    } else {
      console.log(`[STRM] 联动删网盘基准已重置（${why}），无历史差异需要冻结`);
    }
    this._lastBaselineReset = {
      at: now,
      reason: why,
      dropped_snapshot: droppedSnapshot,
      disarmed_tombstones: disarmed,
      kept_watch_tombstones: kept,
    };
    return { baseline_at: now, dropped_snapshot: droppedSnapshot, disarmed };
  }

  _ensureSnapshot() {
    if (this._snapshot !== null) return this._snapshot;
    const tPerf = PERF.on ? Date.now() : 0;
    this._snapshot = {};
    const file = this._snapshotPath();
    if (!file) return this._snapshot;
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) this._snapshot = parsed;
    } catch { this._probe?.("snapshot_load"); /* 首次运行或快照损坏：从空快照开始 */ }
    if (tPerf) perfAdd("snapReadMs", "snapReadN", tPerf);
    return this._snapshot;
  }

  /** 上传成功后同步快照里该路径的网盘身份（重传覆盖换 pickcode 后，反向删除才不会当成失配）。 */
  updateSnapshotIdentity(filePath, identity) {
    try {
      const snapshot = this._ensureSnapshot();
      let key = "";
      try { key = path.resolve(String(filePath || "")); } catch (err) { key = ""; }
      if (!key) return false;
      const entry = snapshot[key];
      if (!entry || typeof entry !== "object") return false;
      const info = identity && typeof identity === "object" ? identity : {};
      if (info.pickcode) entry.pickcode = String(info.pickcode);
      if (info.name) entry.name = String(info.name);
      if (info.cloud_dir) entry.cloud_dir = String(info.cloud_dir);
      if (info.cloud_path) entry.cloud_path = String(info.cloud_path);
      if (info.source_cid) entry.source_cid = String(info.source_cid);
      const size = parseInt(info.size, 10) || 0;
      if (size > 0) entry.size = size;
      entry.seen_at = Date.now();
      entry.identity_synced_at = Date.now();
      this._saveSnapshot();
      return true;
    } catch (err) {
      return false;
    }
  }

  _saveSnapshot() {
    const file = this._snapshotPath();
    if (!file) return;
    let tmpPath = "";   // 写盘失败时清理临时文件
    const tPerf = PERF.on ? Date.now() : 0;
    try {
      const tmp = `${file}.tmp`;
      tmpPath = tmp;
      fs.writeFileSync(tmp, JSON.stringify(this._snapshot || {}));
      fs.renameSync(tmp, file);
      tmpPath = "";
    } catch (err) {
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      console.warn(`[STRM] 联动删网盘快照保存失败：${err.message}`);
    } finally {
      if (tPerf) perfAdd("snapWriteMs", "snapWriteN", tPerf);
    }
  }

  _ensureTombstones() {
    if (this._tombstones !== null) return this._tombstones;
    this._tombstones = {};
    const file = this._tombstonePath();
    if (!file) return this._tombstones;
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) this._tombstones = parsed;
    } catch { this._probe?.("tombstone_load"); /* 首次运行或墓碑损坏：从空开始 */ }
    return this._tombstones;
  }

  /** 只读快照：对比面板用（不触发落盘、不改状态）。 */
  tombstonesSnapshot() {
    return Object.assign({}, this._ensureTombstones());
  }

  _saveTombstones() {
    const file = this._tombstonePath();
    if (!file) return;
    let tmpPath = "";   // 写盘失败时清理临时文件
    try {
      const tmp = `${file}.tmp`;
      tmpPath = tmp;
      fs.writeFileSync(tmp, JSON.stringify(this._tombstones || {}));
      fs.renameSync(tmp, file);
      tmpPath = "";
    } catch (err) {
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      console.warn(`[STRM] 联动删网盘的待删除记录保存失败：${err.message}`);
    }
  }

  _intervalSeconds(config) {
    const raw = parseInt((config || this._server.store.getConfig()).strm_delete_poll_seconds, 10);
    if (!Number.isFinite(raw)) return STRM_DELETE_DEFAULT_SECONDS;
    return Math.min(STRM_DELETE_MAX_SECONDS, Math.max(STRM_DELETE_MIN_SECONDS, raw));
  }

  // ── 墓碑条目 ──

  _pickEntry(source) {
    const entry = source && typeof source === "object" ? source : {};
    return {
      mapping_id: String(entry.mapping_id || ""),
      name: String(entry.name || ""),
      pickcode: String(entry.pickcode || ""),
      cloud_dir: String(entry.cloud_dir || ""),
      cloud_path: String(entry.cloud_path || ""),
      source_cid: String(entry.source_cid || ""),
      target_dir: String(entry.target_dir || ""),
      ...(entry.dup_exact === true ? { dup_exact: true } : {}),
    };
  }

  /** 读取某绝对路径的墓碑（同步写回保护用）：pending / failed 都算。 */
  tombstoneFor(filePath) {
    if (!filePath) return null;
    const key = path.resolve(String(filePath));
    const tombstones = this._ensureTombstones();
    return tombstones[key] || null;
  }

  _addTombstone(filePath, entry, options) {
    const key = path.resolve(String(filePath));
    // 1.7.7：该路径正在等重建 → 任何自动推断都不得生成墓碑（显式确认 explicit 例外）。
    if (!(options && options.explicit) && this._server._isRebuildPending(key)) {
      console.log(`[STRM] 待重建中，忽略自动删除推断：${path.basename(key)}`);
      return null;
    }
    const tombstones = this._ensureTombstones();
    const existing = tombstones[key];
    if (existing && typeof existing === "object") {
      // 已存在（失败重试/重复事件）：刷新网盘坐标，保留重试状态
      Object.assign(existing, this._pickEntry(entry));
      existing.path = key;
      if (!existing.ts) existing.ts = Date.now();
      if (!existing.origin) existing.origin = (options && options.origin) || "watch";
      if (!existing.baseline_at) existing.baseline_at = this._loadBaseline() || Date.now();
      return existing;
    }
    const tombstone = this._pickEntry(entry);
    tombstone.path = key;
    tombstone.ts = Date.now();
    // D13：扫描级缺失（E2，origin="snapshot"）**不自动删**，进待确认列表；
    // 事件级（E1，origin="watch"）才是用户要的"删了 strm 就删网盘"。
    const origin = (options && options.origin) || "watch";
    tombstone.state = (options && options.state) || (origin === "snapshot" ? "pending_confirm" : "pending");
    tombstone.attempts = parseInt(options && options.attempts, 10) || 0;
    // P0-0：来源决定重置基准时是否冻结。watch=实时用户删除（意图明确）；
    // snapshot=轮询推断（可能是关闭期间的差异，重启时必须冻结）。
    tombstone.origin = origin;
    tombstone.armed = origin === "snapshot"
      ? false                                     // E2 永不自动执行，只能人工确认
      : !(options && options.armed === false);
    tombstone.baseline_at = this._loadBaseline() || Date.now();
    tombstones[key] = tombstone;
    this._saveTombstones();
    this._server._dualWriteProjection(filePath, "missing", {
      reason: origin === "snapshot" ? "扫描发现本地文件消失，等你处理" : "本地文件消失，等你处理",
      identity: entry || {},
    });
    return tombstone;
  }

  /** D13：是否为「待确认」条目（扫描级 E2，或历史遗留的 snapshot 型）。
   *  这类条目绝不自动调用 deleteFile，只能由用户显式确认后执行。 */
  _isPendingConfirm(tombstone) {
    if (!tombstone || typeof tombstone !== "object") return false;
    if (tombstone.state === "pending_confirm") return true;
    // 兼容上一版落盘的墓碑：origin=snapshot 且未失败的一律降级为待确认。
    return tombstone.origin === "snapshot" && tombstone.state !== "failed";
  }

  _deleteTombstone(key) {
    const tombstones = this._ensureTombstones();
    if (Object.prototype.hasOwnProperty.call(tombstones, key)) {
      delete tombstones[key];
      this._saveTombstones();
    }
  }

  _lookupTrackedEntry(filePath) {
    const snapshot = this._ensureSnapshot();
    if (snapshot[filePath]) return this._pickEntry(snapshot[filePath]);
    try {
      const records = this._server._getStrmRecords();
      for (const record of Object.values(records)) {
        if (record && typeof record === "object" && String(record.path || "") === filePath) {
          return this._pickEntry(record);
        }
      }
    } catch { this._skipTrace?.("REVERSE","查记录","","S_LEDGER_LOOKUP","记录暂不可读，按未跟踪处理"); /* 账本暂不可读：当作未跟踪 */ }
    return null;
  }

  // ── 目录事件监听 ──

  _enabledTargetDirs(config) {
    const mappings = Array.isArray(config && config.strm_mappings) ? config.strm_mappings : [];
    const dirs = [];
    const seen = new Set();
    for (const mapping of mappings) {
      if (!mapping || typeof mapping !== "object" || mapping.enabled === false) continue;
      const raw = String(mapping.target_dir || "").trim();
      if (!raw) continue;
      let dir;
      try { dir = path.resolve(raw); } catch { continue; }
      if (seen.has(dir)) continue;
      seen.add(dir);
      dirs.push(dir);
    }
    return dirs;
  }

  /** 本轮需要扫描的根目录：启用配对的 target_dir + 账本记录的 target_dir（兼容旧记录）。
   * 每条根尽量带上所属配对，供无账本 .strm 反推网盘坐标（source_path/source_cid）。 */
  /** 1.6.11（#17）：见模块级 mappingIdsInConfig()。 */
  _mappingIdsInConfig(config) {
    return mappingIdsInConfig(config);
  }

  _collectScanRoots(config, records) {
    const mappings = Array.isArray(config && config.strm_mappings) ? config.strm_mappings : [];
    const byId = new Map();
    for (const mapping of mappings) {
      if (!mapping || typeof mapping !== "object" || mapping.enabled === false) continue;
      const id = String(mapping.id || "");
      if (id) byId.set(id, mapping);
    }
    const roots = new Map();   // resolved dir -> { dir, mapping, mappingId }
    const add = (rawDir, mapping, mappingId) => {
      const raw = String(rawDir || "").trim();
      if (!raw) return;
      let dir;
      try { dir = path.resolve(raw); } catch { return; }
      const existing = roots.get(dir);
      if (existing) {
        if (!existing.mapping && mapping) {
          existing.mapping = mapping;
          existing.mappingId = String(mappingId || existing.mappingId || "");
        }
        return;
      }
      roots.set(dir, { dir, mapping: mapping || null, mappingId: String(mappingId || "") });
    };
    for (const mapping of mappings) {
      if (!mapping || typeof mapping !== "object" || mapping.enabled === false) continue;
      add(mapping.target_dir || mapping.targetDir, mapping, String(mapping.id || ""));
    }
    const knownIds = this._mappingIdsInConfig(config);
    for (const record of Object.values(records || {})) {
      if (!record || typeof record !== "object") continue;
      const mappingId = String(record.mapping_id || "");
      // 1.6.11（#17）：配对已删除 → 跳过该孤儿记录（否则会把废弃目录当扫描根）
      if (mappingId && !knownIds.has(mappingId)) continue;
      add(record.target_dir, byId.get(mappingId) || null, mappingId);
    }
    return Array.from(roots.values());
  }

  // ── 1.6.3 输出根守卫 + 事件级熔断 ──

  /** 建立/维护输出根的身份基线。首次观测即基线；已存在的不覆盖（否则被替换的
   *  目录会静默取得新身份，守卫就失去意义）。配对目录被移除时同步丢弃旧基线。 */
  _rememberRootIdentities(roots) {
    const live = new Set();
    for (const raw of roots || []) {
      let root;
      try { root = path.resolve(String(raw || "")); } catch { continue; }
      if (!root) continue;
      live.add(root);
      if (this._rootIdentities.has(root)) continue;
      let st;
      try { st = fs.statSync(root); } catch { continue; }
      if (!st.isDirectory()) continue;
      let real = root;
      try { real = fs.realpathSync(root); } catch { real = root; }
      this._rootIdentities.set(root, {
        dev: st.dev, ino: st.ino, real, captured_at: Date.now(),
      });
    }
    for (const root of Array.from(this._rootIdentities.keys())) {
      if (!live.has(root)) this._rootIdentities.delete(root);
    }
    for (const key of Array.from(this._rootGuardWarnAt.keys())) {
      if (!live.has(key.split("\u0000").pop())) this._rootGuardWarnAt.delete(key);
    }
    for (const root of Array.from(this._breaker.keys())) {
      if (!live.has(root)) this._breaker.delete(root);
    }
  }

  /** .strm 所属输出根：启用配对的 target_dir 中最长前缀匹配。归属不明返回 "". */
  _ownerRootFor(filePath) {
    let config;
    try { config = this._server.store.getConfig(); } catch { return ""; }
    let best = "";
    for (const dir of this._enabledTargetDirs(config)) {
      if (!pathWithinDirectory(dir, filePath)) continue;
      if (dir.length > best.length) best = dir;
    }
    return best;
  }

  /** 输出根是否「可读 + 身份与基线一致」。
   *  任一不满足 → { ok:false, reason }，调用方必须放弃自动删除（转人工确认）。
   *  注意故意不缓存正结果：卸载/替换发生在两次事件之间的概率不低。 */
  _verifyOutputRoot(root) {
    const key = String(root || "");
    if (!key) return { ok: false, reason: "不属于任何启用的 STRM 输出根" };
    let st;
    try { st = fs.statSync(key); } catch (err) {
      return { ok: false, reason: `输出根不可访问（${err.code || err.message}）` };
    }
    if (!st.isDirectory()) return { ok: false, reason: "输出根已不是目录（挂载点被替换）" };
    const base = this._rootIdentities.get(key);
    if (!base) return { ok: false, reason: "输出根缺少身份基线（未能可信观测到原始目录）" };
    if (st.dev !== base.dev || st.ino !== base.ino) {
      return {
        ok: false,
        reason: `输出根身份已变化（dev:ino ${base.dev}:${base.ino} → ${st.dev}:${st.ino}）`,
      };
    }
    let real = "";
    try { real = fs.realpathSync(key); } catch {
      return { ok: false, reason: "输出根无法解析真实路径（软链已断开）" };
    }
    if (base.real && real !== base.real) {
      return { ok: false, reason: `输出根真实路径已变化（${base.real} → ${real}）` };
    }
    // 可枚举性：挂载残留时 stat 仍可能成功，但目录读不出内容。
    let dir = null;
    try {
      dir = fs.opendirSync(key);
      dir.readSync();
    } catch (err) {
      return { ok: false, reason: `输出根不可读（${err.code || err.message}）` };
    } finally {
      try { if (dir) dir.closeSync(); } catch { /* 忽略 */ }
    }
    return { ok: true, reason: "" };
  }

  /** 熔断是否仍在生效（只读，不做计数）。执行前用它复核，避免「事件时未熔断、
   *  执行时已熔断」这一小段窗口里继续删。 */
  _breakerActive(root, now) {
    const key = String(root || "");
    if (!key) return true;
    const at = Number(now) || Date.now();
    const state = this._breaker.get(key);
    return Boolean(state && state.tripped_at && at - state.tripped_at < STRM_BREAKER_WINDOW_MS);
  }

  /** 熔断触发瞬间：把本根「窗口内刚生成、还没执行」的自动墓碑一并冻结。
   *
   *  这是本批的**主防线**。真实致命场景不是挂载断开（那条走轮询 + pending_confirm，安全），
   *  而是「根目录好端端可读、一批 .strm 被 rm/mv 并产生事件」：先到的几十个事件已经落了
   *  armed 墓碑，靠「只拦后续事件」根本来不及。所以触发时立刻把这批一起冻结，
   *  代价是多一次人工确认，收益是成批清理不会自动打到网盘。
   */
  _freezeBatchForRoot(root, reason, now) {
    const key = String(root || "");
    if (!key) return 0;
    const tombstones = this._ensureTombstones();
    const windowStart = now - STRM_BREAKER_WINDOW_MS;
    let frozen = 0;
    for (const [pathKey, tombstone] of Object.entries(tombstones)) {
      if (!tombstone || typeof tombstone !== "object") continue;
      if (tombstone.origin !== "watch") continue;
      if (tombstone.state === "failed" || tombstone.state === "pending_confirm") continue;
      if (tombstone.confirmed_at) continue;          // 用户已指名确认的不回收
      const ts = parseInt(tombstone.ts, 10) || 0;
      if (ts < windowStart) continue;                // 只冻结本窗口内新产生的
      if (!pathWithinDirectory(key, pathKey)) continue;
      tombstone.state = "pending_confirm";
      tombstone.armed = false;
      tombstone.guard_reason = String(reason || "");
      tombstone.guard_source = "watch-breaker";
      tombstone.guard_at = now;
      tombstone.batch_cooled = true;
      frozen += 1;
    }
    if (frozen) {
      // 被回溯冻结的条目同样是「守卫/熔断拦下、转人工确认」，要进同一计数，
      // 否则 status.guard_degraded 只统计触发之后的事件，看起来像漏拦。
      this._guardDegraded += frozen;
      this._saveTombstones();
    }
    return frozen;
  }

  /** 事件级批量冷却：同一输出根窗口内「疑似失效」超阈 → true（调用方转人工确认）。
   *  计数覆盖**所有**自动删除候选，与根目录可读性无关 —— 主场景正是「根可读 + 批量消失」。
   *  正常删一季（≤40 集）不会触发；整目录被 rm、批量 mv、脚本误删、编辑器批量改写才会。 */
  _breakerTripped(root, now) {
    const key = String(root || "");
    if (!key) return true;
    const at = Number(now) || Date.now();
    if (this._breakerActive(key, at)) return true;
    let state = this._breaker.get(key);
    if (!state) {
      state = { hits: [], tripped_at: 0 };
      this._breaker.set(key, state);
    }
    state.hits = state.hits.filter((ts) => at - ts < STRM_BREAKER_WINDOW_MS);
    state.hits.push(at);
    if (state.hits.length > STRM_BREAKER_MAX_EVENTS) {
      state.tripped_at = at;
      const reason =
        `批量冷却：同目录 ${STRM_BREAKER_WINDOW_MS / 1000}s 内 ${state.hits.length} 个 .strm 失效` +
        `（阈值 ${STRM_BREAKER_MAX_EVENTS}）`;
      const frozen = this._freezeBatchForRoot(key, reason, at);
      console.warn(
        `[STRM] 联动删网盘熔断：${key} 在 ${STRM_BREAKER_WINDOW_MS / 1000}s 内出现 ` +
        `${state.hits.length} 次疑似失效（阈值 ${STRM_BREAKER_MAX_EVENTS}），` +
        `已停止自动删除并冻结 ${frozen} 条等你决定`
      );
      this._server.recordLog(
        `联动删网盘暂停：${path.basename(key)} 短时间内 ${state.hits.length} 个 .strm 失效，` +
        `已冻结 ${frozen} 条待人工确认（网盘未改动）`,
        "WARN", "STRM"
      );
      return true;
    }
    return false;
  }

  /** 已存在的墓碑在执行前被拦下（批量冷却中 / 输出根校验未过）：
   *  冻结为待确认 + 意图留痕 + WARN（不重复建墓碑）。返回统一结果 guard_blocked。 */
  _deferTombstone(tombstone, filePath, reason, source, ownerRoot) {
    this._noteAutoDelete("pending", filePath, "guard:" + String(source || "defer"), reason);
    tombstone.state = "pending_confirm";
    tombstone.armed = false;
    tombstone.guard_reason = String(reason || "");
    tombstone.guard_source = String(source || "");
    tombstone.guard_at = Date.now();
    this._saveTombstones();
    this._server._markDeleteIntent(filePath, "pending", {
      source: String(source || ""),
      last_error: String(reason || ""),
    });
    this._guardDegraded += 1;
    const warnKey = `${source || ""}\u0000${ownerRoot || ""}`;
    const now = Date.now();
    if (now - (this._rootGuardWarnAt.get(warnKey) || 0) >= STRM_ROOT_GUARD_LOG_MS) {
      this._rootGuardWarnAt.set(warnKey, now);
      console.warn(`[STRM] 联动删网盘已拦截（${source}）：${reason} → 不删网盘，转人工确认`);
      this._server.recordLog(
        `联动删网盘已拦截：${path.basename(filePath)}（${reason}）；网盘未改动，已放进「等你决定」列表`,
        "WARN", "STRM"
      );
    }
    return "guard_blocked";
  }

  /** 守卫/熔断拦下时：不删、记 WARN、冻结为待人工确认（保留意图，继续否决重建）。 */
  _degradeToConfirm(filePath, entry, reason, source) {
    this._guardDegraded += 1;
    const tombstone = this._addTombstone(filePath, entry, {
      origin: "watch",
      armed: false,                 // 冻结：只有用户显式确认才可能动网盘
      state: "pending_confirm",
    });
    if (!tombstone) return "rebuild_pending";   // 1.7.7：待重建中，不进待确认队列
    tombstone.guard_reason = String(reason || "");
    tombstone.guard_source = String(source || "watch-guard");
    tombstone.guard_at = Date.now();
    tombstone.origin = "watch";
    // 已存在墓碑（重试/重复事件）时 _addTombstone 只刷新坐标，状态必须在这里强制覆盖：
    // 否则上一次的 state="pending"+armed=true 会让守卫形同虚设。
    tombstone.state = "pending_confirm";
    tombstone.armed = false;
    this._saveTombstones();
    this._server._markDeleteIntent(filePath, "pending", {
      source: String(source || "watch-guard"),
      last_error: String(reason || ""),
    });
    this._removeEntry(filePath);
    const warnKey = `${source || "watch-guard"}\u0000${this._ownerRootFor(filePath) || ""}`;
    const now = Date.now();
    const last = this._rootGuardWarnAt.get(warnKey) || 0;
    if (now - last >= STRM_ROOT_GUARD_LOG_MS) {
      this._rootGuardWarnAt.set(warnKey, now);
      console.warn(`[STRM] 联动删网盘已拦截（${source || "watch-guard"}）：${reason} → 不删网盘，转人工确认`);
      this._server.recordLog(
        `联动删网盘已拦截：${path.basename(filePath)}（${reason}）；网盘未改动，已放进「等你决定」列表`,
        "WARN", "STRM"
      );
    }
    return tombstone;
  }

  /** 递归扫描一个根目录下的全部 .strm，重建快照。
   *  坐标优先级：账本同路径记录 → .strm 内容参数（cloud_dir = 配对源路径 + 相对子目录）；
   *  两者都没有 → unresolved（只记一次日志，永不参与删除）。 */
  async _scanStrmRoot(rootInfo, recordsByPath, snapshot, diskPaths, scannedDirs) {
    // 每 25ms 让出一次事件循环：全量遍历 882 目录 / 3000+ 文件不再把后端整段堵住
    let lastYieldAt = Date.now();
    const yieldIfDue = async () => {
      if (Date.now() - lastYieldAt < 25) return;
      lastYieldAt = Date.now();
      await new Promise((resolve) => setImmediate(resolve));
    };
    const root = rootInfo.dir;
    const mapping = rootInfo.mapping;
    let sourceBase = mapping
      ? String(mapping.source_path || mapping.source_name || "").replace(/\\/g, "/")
      : "";
    if (sourceBase !== "/") sourceBase = sourceBase.replace(/\/+$/, "");
    const sourceCid = mapping ? String(mapping.source_cid || mapping.sourceCid || "") : "";
    const defaultMappingId = String(rootInfo.mappingId || (mapping ? mapping.id || "" : ""));
    const stack = [root];
    while (stack.length) {
      const dir = stack.pop();
      await yieldIfDue();
      let entries;
      try {
        entries = await fs.promises.readdir(dir, { withFileTypes: true });
      } catch {
        continue;   // 目录暂不可读：不计入 scannedDirs，本轮不做删除推断
      }
      scannedDirs.add(dir);
      for (const entry of entries) {
        if (!entry || !entry.name) continue;
        const fullPath = path.join(dir, entry.name);
        if (typeof entry.isSymbolicLink === "function" && entry.isSymbolicLink()) continue;
        if (typeof entry.isDirectory === "function" && entry.isDirectory()) {
          stack.push(fullPath);
          continue;
        }
        if (typeof entry.isFile !== "function" || !entry.isFile()) continue;
        await yieldIfDue();
        const lower = entry.name.toLowerCase();
        if (!lower.endsWith(".strm") || lower.endsWith(".tmp")) continue;
        diskPaths.add(fullPath);
        let st = null;
        try { st = await fs.promises.stat(fullPath); } catch { st = null; }
        const previous = snapshot[fullPath];
        const record = recordsByPath.get(fullPath);
        let coords = null;
        let mappingId = defaultMappingId;
        if (record) {
          mappingId = String(record.mapping_id || defaultMappingId);
          coords = {
            pickcode: String(record.pickcode || ""),
            name: String(record.name || ""),
            cloud_dir: String(record.cloud_dir || ""),
            cloud_path: String(record.cloud_path || ""),
            source_cid: String(record.source_cid || ""),
          };
        }
        if (!coords || (!coords.pickcode && !coords.name)) {
          let text = "";
          try { text = await fs.promises.readFile(fullPath, "utf8"); } catch { text = ""; }
          const parsed = parseStrmCoordinates(text);
          if (parsed) {
            const relDir = posixDirname(path.relative(root, fullPath).split(path.sep).join("/"));
            let cloudDir = "";
            if (sourceBase) {
              if (!relDir) cloudDir = sourceBase;
              else if (sourceBase === "/") cloudDir = `/${relDir}`;
              else cloudDir = `${sourceBase}/${relDir}`;
            }
            coords = {
              pickcode: parsed.pickcode,
              name: parsed.name,
              cloud_dir: cloudDir,
              cloud_path: cloudDir && parsed.name
                ? (cloudDir === "/" ? `/${parsed.name}` : `${cloudDir}/${parsed.name}`)
                : "",
              source_cid: sourceCid,
            };
          }
        }
        if (!coords || (!coords.pickcode && !coords.name)) {
          snapshot[fullPath] = {
            path: fullPath,
            mapping_id: mappingId,
            name: "",
            pickcode: "",
            cloud_dir: "",
            cloud_path: "",
            source_cid: String(sourceCid || ""),
            target_dir: String((record && record.target_dir) || root),
            unresolved: true,
            size: st ? st.size : 0,
            mtime: st ? st.mtimeMs : 0,
            first_seen: previous && previous.first_seen ? previous.first_seen : Date.now(),
            // seen_at：最近一次「确实在磁盘上看到」的时间。P0-0 只允许
            // seen_at >= 基准 的条目推断删除 —— 关闭期间消失的文件 seen_at 会停在关闭前。
            seen_at: Date.now(),
          };
          if (!this._unresolvedLogged.has(fullPath)) {
            this._unresolvedLogged.add(fullPath);
            // P0-5：扫描阶段的解析失败也进观测台账（每路径只记一次日志）。
            this._server._noteResolveFailure(
              fullPath, "scan_no_coords", { detail: "无记录且内容缺 pickcode/file_name" }, "scan"
            );
          }
          continue;
        }
        this._unresolvedLogged.delete(fullPath);
        snapshot[fullPath] = {
          path: fullPath,
          mapping_id: mappingId,
          name: String(coords.name || ""),
          pickcode: String(coords.pickcode || ""),
          cloud_dir: String(coords.cloud_dir || ""),
          cloud_path: String(coords.cloud_path || ""),
          source_cid: String(coords.source_cid || sourceCid || ""),
          target_dir: String((record && record.target_dir) || root),
          size: st ? st.size : 0,
          mtime: st ? st.mtimeMs : 0,
          first_seen: previous && previous.first_seen ? previous.first_seen : Date.now(),
          seen_at: Date.now(),
        };
      }
    }
  }

  /** 目录是否已被本轮扫描证明「真的没有这个文件」：只有根内、且最近存在的祖先目录
   * 在本轮成功扫描过，才允许把快照条目转成删除；目标目录未挂载/不可读时绝不误删。 */
  _deletionCovered(filePath, roots, scannedDirs) {
    let under = false;
    for (const info of roots) {
      if (pathWithinDirectory(info.dir, filePath)) { under = true; break; }
    }
    if (!under) return false;
    let dir = path.dirname(filePath);
    for (let depth = 0; depth < 64; depth += 1) {
      let exists = false;
      try { exists = fs.existsSync(dir); } catch { exists = false; }
      if (exists) return scannedDirs.has(dir);
      const up = path.dirname(dir);
      if (up === dir) return false;
      dir = up;
    }
    return false;
  }

  /** 枚举需要逐目录监听的目录（配对输出根 + 全部子目录），最多 STRM_WATCH_MAX_DIRS 个。 */
  _listWatchDirs(roots) {
    const dirs = [];
    const seen = new Set();
    const stack = [];
    for (const root of roots) {
      if (!root || seen.has(root)) continue;
      seen.add(root);
      stack.push(root);
    }
    while (stack.length && dirs.length < STRM_WATCH_MAX_DIRS) {
      const dir = stack.pop();
      dirs.push(dir);
      let entries;
      try {
        entries = fs.readdirSync(dir, { withFileTypes: true });
      } catch {
        continue;   // 目录暂不可读：仍监听该目录本身，子目录靠轮询兜底
      }
      const children = [];
      for (const entry of entries) {
        if (!entry || !entry.name) continue;
        if (typeof entry.isSymbolicLink === "function" && entry.isSymbolicLink()) continue;
        if (typeof entry.isDirectory !== "function" || !entry.isDirectory()) continue;
        children.push(path.join(dir, entry.name));
      }
      children.sort((a, b) => a.localeCompare(b));
      for (let i = children.length - 1; i >= 0; i -= 1) {
        const child = children[i];
        if (seen.has(child)) continue;
        seen.add(child);
        stack.push(child);
      }
    }
    if (dirs.length >= STRM_WATCH_MAX_DIRS) {
      console.warn(`[STRM] 联动删网盘：监听目录超过 ${STRM_WATCH_MAX_DIRS} 个，仅监听前 ${STRM_WATCH_MAX_DIRS} 个（其余靠轮询兜底）`);
    }
    return dirs.slice(0, STRM_WATCH_MAX_DIRS);
  }

  /** 按当前配置对齐监听目录：多配对同一目录只建一个 watch；新增子目录补监听、消失的关闭。
   * 逐目录 non-recursive：Node 的 recursive 监听在部分平台不覆盖监听后新建的子目录。 */
  syncWatchTargets() {
    if (!this._running) return;
    let config;
    try { config = this._server.store.getConfig(); } catch { return; }
    const roots = config.strm_reverse_delete === true ? this._enabledTargetDirs(config) : [];
    // 1.6.3：输出根身份基线随监听一并维护（关闭反向删除时 roots 为空 → 基线清空）
    this._rememberRootIdentities(roots);
    let desired;
    try {
      desired = new Set(this._listWatchDirs(roots));
    } catch (err) {
      console.warn(`[STRM] 联动删网盘：枚举监听目录失败（保持现有监听）：${err.message}`);
      return;
    }
    for (const [dir, info] of Array.from(this._watchTargets.entries())) {
      if (desired.has(dir)) continue;
      this._closeWatcher(dir, info);
    }
    for (const dir of desired) {
      if (this._watchTargets.has(dir)) continue;
      this._openWatcher(dir);
    }
  }

  _openWatcher(dir) {
    const info = { watcher: null, ok: false, error: "" };
    this._watchTargets.set(dir, info);
    try {
      // 1.6.7：记住打开时的 inode 身份。fs.watch 跟 inode 走、路径不跟 —— 目录被 mv 之后，
      // 陈旧 watcher 会继续以【旧路径】上报新目录里的事件（1.6.7 前因此落过 watch-unresolved）。
      try { const st = fs.statSync(dir); info.dev = st.dev; info.ino = st.ino; } catch { info.dev = -1; info.ino = -1; }
      // 逐目录 non-recursive：recursive 模式在部分平台不覆盖监听后新建的子目录。
      const watcher = fs.watch(dir, (eventType, filename) => {
        this._onWatchEvent(dir, info, eventType, filename);
      });
      watcher.on("error", (err) => {
        info.ok = false;
        info.error = String((err && err.message) || err);
        console.warn(`[STRM] 联动删网盘目录监听异常（已退回轮询）：${dir}：${info.error}`);
        try { watcher.close(); } catch { /* 忽略 */ }
        if (info.watcher === watcher) info.watcher = null;
      });
      info.watcher = watcher;
      info.ok = true;
      info.error = "";
    } catch (err) {
      // ENOSPC / 平台不支持 recursive / 目录暂不可读：退回轮询，不抛
      info.ok = false;
      info.error = String((err && err.message) || err);
      console.warn(`[STRM] 联动删网盘目录监听不可用（已退回轮询）：${dir}：${info.error}`);
    }
  }

  _closeWatcher(dir, info) {
    try {
      if (info && info.watcher) info.watcher.close();
    } catch { /* 忽略 */ }
    this._watchTargets.delete(dir);
  }

  _closeWatchers() {
    for (const [dir, info] of Array.from(this._watchTargets.entries())) {
      this._closeWatcher(dir, info);
    }
    for (const timer of this._watchTimers.values()) clearTimeout(timer);
    this._watchTimers.clear();
  }

  _onWatchEvent(dir, info, eventType, filename) {
    // 1.6.7：事件级 inode 校验。路径已被改名/搬迁走的陈旧 watcher，事件一律丢弃
    // （下一轮 syncWatchTargets 会关掉它并按新路径重开）。1 stat/事件，忽略不计。
    try {
      const st = fs.statSync(dir);
      if (!info) return;
      // 打开时没取到身份（极罕见的 stat 失败）→ 首次事件补记、按正常事件放行（宁可放行也不静默哑掉 E1）
      if (info.ino === -1 || info.dev === -1) { info.dev = st.dev; info.ino = st.ino; }
      else if (st.dev !== info.dev || st.ino !== info.ino) return;
    } catch { return; }   // 路径已不存在 = 陈旧 watcher
    let name = "";
    try { name = filename == null ? "" : String(filename); } catch { return; }
    if (!name || !name.toLowerCase().endsWith(".strm")) return;
    let fullPath;
    try {
      fullPath = path.resolve(path.isAbsolute(name) ? name : path.join(dir, name));
    } catch { return; }
    const previous = this._watchTimers.get(fullPath);
    if (previous) clearTimeout(previous);
    // 写入/改名会在几毫秒内连发多个事件：300ms 后统一复核文件是否真的消失
    const timer = setTimeout(() => {
      this._watchTimers.delete(fullPath);
      this._handleSettledPath(fullPath);
    }, STRM_WATCH_DEBOUNCE_MS);
    if (typeof timer.unref === "function") timer.unref();
    this._watchTimers.set(fullPath, timer);
  }

  /** 事件静默 300ms 后复核：仍不存在 → 写墓碑并立即处理；已存在 → 视为写入/恢复。 */
  _handleSettledPath(filePath) {
    const key = path.resolve(String(filePath));
    let exists = false;
    try { exists = fs.existsSync(key); } catch { exists = false; }
    if (exists) return;
    if (this._consumeSelfUnlink(key)) return;  // 同步自身清理产生的删除，不写墓碑
    let config;
    try { config = this._server.store.getConfig(); } catch { return; }
    const dup = this._server._dupSuppressedEntry?.(key);
    let entry;
    if (dup) {
      // 查重「只清本地」产生的删除：带 selfDeleted 标记，一律当自己人，不进反向删除
      if (dup.selfDeleted === true) {
        this.noteSelfCleaned(key);
        return false;   // 自己人删的：不排网盘、不建墓碑
      }
      if (dup.cloudDelete !== "pending" || config.strm_reverse_delete !== true || !dup.coords?.pickcode || !dup.coords?.source_cid) return false;
      if (this.tombstoneFor(key) || this._server._intents().get(key)) return true;
      entry = this._pickEntry({...dup.coords,name:"",dup_exact:true});
    } else entry = this._lookupTrackedEntry(key);
    // B4：这条网盘文件是用户在网盘页删的 → 不是「本地被删」，直接清账本，不排队、不删网盘。
    if (this._isCloudDeletedByUser(key, entry)) {
      this.noteSelfCleaned(key);
      this._removeEntry(key);
      this._removeRecordByPath(key);
      this._server.recordLog(
        "跳过联动删网盘（网盘文件是你在网盘页删的）：" + path.basename(key), "INFO", "STRM"
      );
      return false;
    }
    if (!entry || (!entry.pickcode && !entry.name)) {
      // P0-5：这里原来是静默跳过（一条 WARN 之后 return），是「删了又回来」的成因之二：
      // 不落意图 → _projectionBlocked 不拦 → 下一次同步把 .strm 原样建回来，且无从查询。
      // 现在：① 记解析失败（结构化日志 + 计数 + 状态可查）；② 仍然落一条「解析失败」意图，
      // 让重建判定一票否决。证据弱（本地无记录）但方向安全：宁可先不重建，也不能让用户
      // 看到文件自己回来；用户把文件放回即撤销意图（_tick 的存在性检查 / 关闭态扫描）。
      const reason = entry ? "missing_coords" : "no_local_record";
      this._server._noteResolveFailure(key, reason, entry, "watch");
      const recorded = this._server._recordDeleteIntent(key, entry || {}, "watch-unresolved");
      if (recorded) {
        this._server._markDeleteIntent(key, "unresolved", {
          source: "watch-unresolved",
          last_error: `网盘坐标解析失败：${reason}`,
        });
      }
      return;
    }
    // P0-4：无论开关状态，先落盘「删除意图」（绝不调用 115）。
    // 关闭态：只记录 → 重建判定据此一票否决，用户不会看到 .strm 自己回来。
    // 开启态：记录成功后才允许建墓碑，否则宁可这一轮不删，也不丢证据。
    const recorded = this._server._recordDeleteIntent(key, entry, "watch");
    if (config.strm_reverse_delete !== true) {
      if (recorded) {
        this._server.recordLog(
          `已记录删除标记（联动删网盘开关关闭，网盘未改动）：${path.basename(key)}`, "INFO", "STRM"
        );
      }
      return;
    }
    if (!recorded) {
      console.warn(`[STRM] 联动删网盘：删除意图落盘失败，本次不改动网盘：${path.basename(key)}`);
      return;
    }
    // 「只提醒」档：只留意图与日志，不建墓碑、不动网盘
    try {
      if (!this._server._autoDeleteEffective().enabled) {
        this._server.recordLog(
          "自动删除未启用（旧配置）：本地 STRM 已删，网盘未改动（" + path.basename(key) + "）", "INFO", "STRM"
        );
        return true;
      }
    } catch (err) { this._skipTrace?.("REVERSE","已落定路径","","S_SETTLED_HANDLE","状态读不到，按原流程处理"); /* 状态读不到就按原流程 */ }
    // 1.6.3：动网盘前的两道闸门（此前只有单路径 existsSync，挂载一断就整批误删）。
    // 闸门 1：输出根必须可读且身份未变 —— 根不可读时的「文件不存在」不是删除证据。
    const ownerRoot = this._ownerRootFor(key);
    const guard = this._verifyOutputRoot(ownerRoot);
    if (!guard.ok) {
      this._degradeToConfirm(key, entry, guard.reason, "watch-guard");
      return true;
    }
    // 闸门 2：同一根短时间内大量疑似失效 → 熔断，停止自动删除。
    if (this._breakerTripped(ownerRoot, Date.now())) {
      this._degradeToConfirm(
        key, entry,
        `${STRM_BREAKER_WINDOW_MS / 1000}s 内同目录失效数超过 ${STRM_BREAKER_MAX_EVENTS}（熔断）`,
        "watch-breaker"
      );
      return true;
    }
    // 1.7.7：待重建标记存在时 _addTombstone 返回 null → 不删快照、不排队执行。
    if (!this._addTombstone(key, entry, { origin: "watch", armed: true })) return false;
    this._removeEntry(key);
    this._scheduleDrain(ownerRoot);
    return true;
  }

  /** 同根事件合并执行：等这批事件都到齐（最后一个事件后再等 STRM_WATCH_DRAIN_SETTLE_MS）
   *  才跑一次 drain。批量 rm/mv 时熔断才能在「一条都没删」的阶段把整批冻住。 */
  _scheduleDrain(root) {
    const key = String(root || "");
    const previous = this._rootDrainTimers.get(key);
    if (previous) clearTimeout(previous);
    const timer = setTimeout(() => {
      this._rootDrainTimers.delete(key);
      this._tick().catch((err) => console.warn(`[STRM] 联动删网盘事件处理异常：${err.message}`));
    }, STRM_WATCH_DRAIN_SETTLE_MS);
    if (typeof timer.unref === "function") timer.unref();
    this._rootDrainTimers.set(key, timer);
  }

  /** 同步的增量清理删除 .strm 前调用：标记这是本应用自己删的。 */
  noteSelfUnlink(filePath) {
    if (!filePath) return;
    const key = path.resolve(String(filePath));
    const previous = this._selfUnlinks.get(key);
    if (previous) clearTimeout(previous);
    const timer = setTimeout(() => this._selfUnlinks.delete(key), 15000);
    if (typeof timer.unref === "function") timer.unref();
    this._selfUnlinks.set(key, timer);
  }

  clearSelfUnlink(filePath) {
    if (!filePath) return;
    const key = path.resolve(String(filePath));
    const timer = this._selfUnlinks.get(key);
    if (timer) clearTimeout(timer);
    this._selfUnlinks.delete(key);
  }

  /** 统一 key 口径：与 DeleteIntentLedger.key()、walkRemove 的 fullPath 保持一致。 */
  _selfCleanedKey(filePath) {
    try { return path.resolve(String(filePath)); } catch { return String(filePath); }
  }

  /** 同步增量清理（walkRemove）删除成功之后调用：登记「这个删除是本应用做的」。
   *  只用于豁免 _tick 的删除推断（不落意图、不进 pending_confirm），不参与任何删除判定。
   *  过期时间 = max(3 × 轮询间隔, 60s)：_tick 第一次看到缺失就会消费掉这条登记，
   *  3 个周期只是给「慢轮询配置 / 恰好错过一个周期」留余量；进程重启即全丢。 */
  noteSelfCleaned(filePath) {
    if (!filePath) return;
    const key = this._selfCleanedKey(filePath);
    const interval = Math.max(Number(this._intervalMs) || 0, 10000);
    this._selfCleaned.set(key, Date.now() + Math.max(interval * 3, 60000));
    if (this._selfCleaned.size > 2000) {
      const now = Date.now();
      for (const [k, exp] of this._selfCleaned) {
        if (exp <= now) this._selfCleaned.delete(k);
      }
      while (this._selfCleaned.size > 2000) {
        const oldest = this._selfCleaned.keys().next();
        if (oldest.done) break;
        this._selfCleaned.delete(oldest.value);
      }
    }
  }

  /** 命中即消费（一次性）：true 表示这条缺失是本应用自清理造成的，本轮不要推断成用户删除。 */
  _consumeSelfCleaned(filePath) {
    if (!filePath) return false;
    const key = this._selfCleanedKey(filePath);
    const exp = this._selfCleaned.get(key);
    if (exp === undefined) return false;
    this._selfCleaned.delete(key);
    return exp > Date.now();
  }

  /** 文件又出现了：把残留登记丢掉，避免它挡住「用户之后真的删了同一个路径」的判定。 */
  _dropSelfCleaned(filePath) {
    if (!this._selfCleaned.size || !filePath) return;
    this._selfCleaned.delete(this._selfCleanedKey(filePath));
  }

  _consumeSelfUnlink(key) {
    // 1.6.7：改成「TTL 内可重入」。同一 inode 上可能同时挂着两个 watcher（mv 目录 + 重建同名），
    // 一次 unlink 会产生两个事件；原来消费即删，第二个事件必然漏网（落 watch-unresolved）。
    // 现在命中后保留到 15s TTL 自然过期，TTL 内的重复事件同样豁免。
    return this._selfUnlinks.has(key);
  }

  // ── 生命周期 ──

  start() {
    if (this._timer) return;
    this._ensureSnapshot();
    this._ensureTombstones();
    // P0-0：本次运行内必须有一个「现在」的基准。进程启动时一律重建（停机期间的
    // 删除同样不追认）；若刚被 Server 以 "enable" 语义重置过，则不重复覆盖。
    this._loadBaseline();
    const justReset = this._lastResetReason !== "" && (Date.now() - this._baselineAt) < 10000;
    if (!justReset) this.resetBaseline("start");
    this._intervalMs = this._intervalSeconds() * 1000;
    this._running = true;
    this._timer = setInterval(() => {
      this._tick().catch((err) => console.warn(`[STRM] 联动删网盘轮询异常：${err.message}`));
    }, this._intervalMs);
    this.syncWatchTargets();
    try{  this._server._warnMappingTargetOverlaps(); } catch (err){  /* 告警失败不影响启动 */ }
    setImmediate(() => {
      this._tick().catch((err) => console.warn(`[STRM] 联动删网盘轮询异常：${err.message}`));
    });
    console.log(
      `[STRM] 联动删网盘已启动，检查间隔 ${this._intervalMs / 1000}s，目录监听 ${this._watchTargets.size} 个`
    );
  }

  stop() {
    if (this._timer) {
      clearInterval(this._timer);
      this._timer = null;
    }
    this._running = false;
    this._closeWatchers();
    for (const timer of this._rootDrainTimers.values()) clearTimeout(timer);
    this._rootDrainTimers.clear();
    for (const timer of this._selfUnlinks.values()) clearTimeout(timer);
    this._selfUnlinks.clear();
    this._selfCleaned.clear();   // 1.6.5：停止后不留豁免（重新开启即重建基准，旧登记一律作废）
    console.log("[STRM] 联动删网盘已停止");
  }

  status() {
    let enabled = false;
    try {
      enabled = this._server.store.getConfig().strm_reverse_delete === true;
    } catch { this._probe?.("status_config_read"); /* 配置暂不可读时按关闭处理 */ }
    const snapshot = this._ensureSnapshot();
    const tombstones = this._ensureTombstones();
    let pending = 0;
    let failed = 0;
    let frozen = 0;
    let pendingConfirm = 0;
    for (const tombstone of Object.values(tombstones)) {
      if (!tombstone || typeof tombstone !== "object") continue;
      if (tombstone.state === "failed") failed += 1;
      // D13：扫描级（E2）待确认单独计数，绝不混进「待执行」。
      else if (this._isPendingConfirm(tombstone)) pendingConfirm += 1;
      else pending += 1;
      // frozen 只表示「重置基准时冻结的历史意图」（armed=false 且仍属待执行）。
      // 熔断/守卫拦下的条目已经算进 pending_confirm，不能再重复计一次。
      if (tombstone.armed === false && tombstone.state !== "failed" && !this._isPendingConfirm(tombstone)) {
        frozen += 1;
      }
    }
    const watching = Array.from(this._watchTargets.entries()).map(([dir, info]) => ({
      dir,
      ok: info && info.ok === true,
      error: (info && info.error) || "",
    }));
    return {
      enabled,
      running: this._running,
      interval_s: Math.round(this._intervalMs / 1000),
      snapshot_count: Object.keys(snapshot).length,
      // 兼容旧字段：pending 只算「会自动执行」的待处理墓碑（failed / 待确认另列）
      pending,
      // frozen：重置基准时冻结的历史意图（armed=false），只能手动「立即处理」。
      // pending_confirm：D13 扫描级（E2）缺失，自动流程永不执行，等用户确认或放弃。
      tombstones: { pending, failed, frozen, pending_confirm: pendingConfirm },
      baseline_at: this._baselineAt || 0,
      // 最近一次基准重置（"已重置基准，忽略 N 条关闭期间的删除"的数据来源）
      baseline_reset: this._lastBaselineReset || null,
      // P0-4：删除意图台账（只读）。关闭态删除也会记在这里，用于一票否决重建。
      intents: this._server._intentStatus(),
      // 1.7.7：待重建清单（放弃并重建后等同步补齐的路径，界面上单独列一段）
      rebuild_pending: this._server._rebuildPendingList(),
      // D13：待确认队列（只读，界面直接渲染；处理走 strm_delete_resolve）
      confirm_queue: this.pendingConfirmList(50),
      watching,
      last_tick_at: this._lastTickAt,
      last_result: this._lastResult,
      // 1.6.3：本次运行内输出根守卫/熔断拦下的条目数（只读，便于排查挂载问题）
      guard_degraded: this._guardDegraded,
      // B4：自动删除开关的生效状态（界面据此显示开/关与触发条件）
      auto_delete: this._server._autoDeleteEffective(),
      // v1.8.8：自动删除轮次台账（每轮删了几条、几条转待确认及原因）
      auto_delete_runs: this.autoDeleteRunsReport(8),
    };
  }

  /** v1.8.8：开一轮自动删除台账（tick 或手动处理各一轮）。 */
  _beginAutoDeleteRun(trigger) {
    this._runAcc = {
      trigger: trigger === "manual" ? "manual" : "tick",
      deleted: 0, pending: 0, absent: 0, unresolved: 0, failed: 0,
      reasons: {}, items: [],
    };
    this._runSeen = new Map();
  }

  /** 记一条结果：pending 按原因归类；同一路径一轮只记一次（先给出的原因最准）。 */
  _noteAutoDelete(kind, filePath, reasonKey, detail) {
    if (!this._runAcc) return;
    const p = String(filePath || "");
    const seenKey = kind + "|" + p;
    if (this._runSeen.has(seenKey)) return;
    this._runSeen.set(seenKey, true);
    if (kind === "deleted") this._runAcc.deleted += 1;
    else this._runAcc.pending += 1;
    const rk = String(reasonKey || (kind === "deleted" ? "auto" : "pending"));
    if (kind !== "deleted") this._runAcc.reasons[rk] = (this._runAcc.reasons[rk] || 0) + 1;
    if (this._runAcc.items.length < autoDeleteRuns.MAX_ITEMS) {
      this._runAcc.items.push({ path: p, kind, reason: rk, detail: String(detail || "").slice(0, 120) });
    }
  }

  /** 只计数（网盘本来就没有 / 坐标解析不出 / 调用失败）。 */
  _bumpRun(field) {
    if (!this._runAcc) return;
    if (["absent", "unresolved", "failed"].indexOf(field) < 0) return;
    this._runAcc[field] += 1;
  }

  /** 轮末落盘：有动作才写；写盘失败只告警，绝不影响删除主流程。 */
  _flushAutoDeleteRun() {
    const acc = this._runAcc;
    this._runAcc = null;
    this._runSeen = new Map();
    if (!acc) return;
    const total = acc.deleted + acc.pending + acc.absent + acc.unresolved + acc.failed;
    if (!total) return;
    let effective = false;
    try { effective = this._server._autoDeleteEffective().enabled === true; } catch { /* 读不到按关闭记 */ }
    try {
      this._server.recordLog(
        `[STRM] 联动删网盘本轮：删除 ${acc.deleted}、待确认 ${acc.pending}、网盘已无 ${acc.absent}、解析失败 ${acc.unresolved}、失败 ${acc.failed}（自动删除${effective ? "开" : "关"}）`,
        acc.failed > 0 ? "WARN" : "INFO", "STRM"
      );
    } catch { /* 忽略 */ }
    const run = autoDeleteRuns.makeRun(Object.assign({}, acc, { tsMs: Date.now(), auto_delete: effective }));
    const res = autoDeleteRuns.append(this._server.store.dir, run);
    if (!res.written) console.warn("[STRM] 自动处理记录写入失败：" + (res.reason || ""));
  }

  /** 状态接口用：最近若干轮 + 汇总（读盘失败只回空，不让状态接口整体报错）。 */
  autoDeleteRunsReport(limit) {
    try {
      return autoDeleteRuns.report(this._server.store.dir, { limit: limit || 8, summaryRuns: 100 });
    } catch (err) {
      return { file: autoDeleteRuns.FILE_NAME, total: 0, runs: [], summary: null, error: err && err.message };
    }
  }

  // ── 执行器互斥（D1）──

  /** 尝试占用执行器。owner 为 "tick" / "manual"。成功返回 true。 */
  _acquireExec(owner) {
    if (this._execOwner) return false;
    this._execOwner = String(owner || "");
    return true;
  }

  /** 释放执行器。只释放自己持有的锁，避免误放别人的。 */
  _releaseExec(owner) {
    if (this._execOwner === String(owner || "")) this._execOwner = "";
  }

  /** 是否正有执行器在跑（供接口/测试判断忙闲）。 */
  execBusy() {
    return this._execOwner !== "";
  }

  // ── 轮询（事件失败/停机兜底）──

  async _tick() {
    if (!this._running) return;
    // D1：与 retryPending 互斥。定时轮撞上手动处理 → 本轮直接跳过，留给下一轮
    // （墓碑/快照都不动，不会丢推断，也不会与手动执行的计数串扰）。
    if (!this._acquireExec("tick")) return;
    this._deletedThisTick.clear();
    this._beginAutoDeleteRun("tick");
    // 本轮内的让出节流：快照比对同样是几千次文件检查
    let lastTickYield = Date.now();
    const yieldTick = () => {
      if (Date.now() - lastTickYield < 25) return false;
      lastTickYield = Date.now();
      return true;
    };
    try {
      const config = this._server.store.getConfig();
      if (config.strm_reverse_delete !== true) return;
      const snapshot = this._ensureSnapshot();
      const tombstones = this._ensureTombstones();
      const records = this._server._getStrmRecords();

      // 目录监听随目录树对齐：新增子目录补监听，消失的关闭（逐目录 non-recursive）
      this.syncWatchTargets();

      // 0) 本地 .strm 又出现（用户恢复）→ 撤销删除意图与墓碑，不碰网盘
      for (const key of Object.keys(tombstones)) {
        let exists = false;
        try { exists = fs.existsSync(key); } catch { exists = false; }
        if (exists) {
          delete tombstones[key];
          this._server._reviveDeleteIntent(key);
        }
      }

      // 0.5) P0-5：解析失败留下的意图，只要文件重新出现在磁盘上就撤销（避免永久否决重建）。
      this._server._reviveResolveFailedIfRestored();

      // 1) 以磁盘为准重建快照：遍历每个启用配对的输出目录，收集全部 .strm。
      //    坐标优先取账本；无账本则解析 .strm 内容（pickcode/file_name + 配对源路径反推云目录）。
      //    两者都解析不出 → unresolved，只记录、永不参与删除。
      const recordsByPath = new Map();
      for (const record of Object.values(records)) {
        if (!record || typeof record !== "object") continue;
        const recordPath = String(record.path || "").trim();
        if (!recordPath) continue;
        try { recordsByPath.set(path.resolve(recordPath), record); } catch { /* 非法路径忽略 */ }
      }
      const roots = this._collectScanRoots(config, records);
      const scannedDirs = new Set();
      const diskPaths = new Set();
      // M0 观测：本轮遍历/账本/网盘等待耗时，纯计量
      const __tickT0 = Date.now();
      const __tickPerf0 = perfSnapshot();
      for (const rootInfo of roots) {
        try {
          await this._scanStrmRoot(rootInfo, recordsByPath, snapshot, diskPaths, scannedDirs);
        } catch (err) {
          console.warn(`[STRM] 联动删网盘：扫描 ${rootInfo.dir} 失败（本轮不做删除推断）：${err.message}`);
        }
      }

      // 2) 先处理已有墓碑（事件刚写入的优先），再处理快照发现的删除。
      //    attempted 保证同一轮 tick 内同一条墓碑不会被第二次 drain 重复尝试。
      const attempted = new Set();
      let total = await this._drainTombstones(STRM_DELETE_MAX_PER_TICK, false, attempted);

      // 3) 快照有、磁盘已无 → 转墓碑。只有「本轮确实扫描过」的目录才允许推断删除，
      //    目标目录未挂载/不可读时保留快照，绝不误删网盘。
      for (const filePath of Object.keys(snapshot)) {
        const entry = snapshot[filePath] || {};
        if (yieldTick()) await new Promise((resolve) => setImmediate(resolve));
        let exists = false;
        try { await fs.promises.access(filePath); exists = true; } catch { exists = false; }
        let underRoots = false;
        for (const info of roots) {
          if (pathWithinDirectory(info.dir, filePath)) { underRoots = true; break; }
        }
        if (exists) {
          // 1.6.5：文件又出现了（用户恢复 / 被重建）——残留的自清理登记立刻作废，
          // 否则它会在 TTL 内挡住「用户随后真的删了这个路径」的判定（豁免过头＝漏判）。
          this._dropSelfCleaned(filePath);
          let parentScanned = false;
          try { parentScanned = scannedDirs.has(path.dirname(filePath)); } catch { parentScanned = false; }
          if (!underRoots || (parentScanned && !diskPaths.has(filePath))) delete snapshot[filePath];
          // D13：文件还在 → 清掉「缺失」累计。否则间歇缺失会累加到 2 轮，
          // 把正常文件误判成待确认删除（"连续 2 轮"必须是连续语义）。
          else if (entry.miss_count) {
            delete entry.miss_count;
            delete entry.last_miss_at;
          }
          continue;
        }
        if (!underRoots) { delete snapshot[filePath]; continue; }
        // 1.6.5：本轮/近期由同步自清理（walkRemove）删掉的路径，不是用户删除 ——
        // 既不落意图，也不进 pending_confirm。一次性消费：下一个轮次不再豁免。
        // 只有 walkRemove 会调用 noteSelfCleaned()，任何其它来源（用户 rm/mv、其它工具、
        // 挂载异常）都不在登记里，照常走下面的推断。
        if (this._consumeSelfCleaned(filePath) || this._server._dupSuppressedEntry?.(filePath)) { delete snapshot[filePath]; continue; }
        if (!this._deletionCovered(filePath, roots, scannedDirs)) continue;
        this._unresolvedLogged.delete(filePath);
        if (entry.unresolved || (!String(entry.pickcode || "") && !String(entry.name || ""))) {
          // P0-5：扫描级解析失败同样不许静默 —— 记解析失败 + 落「解析失败」意图 → 阻止重建。
          const reason = entry.unresolved ? "scan_unresolved" : "missing_coords";
          this._server._noteResolveFailure(filePath, reason, entry, "scan");
          if (this._server._recordDeleteIntent(filePath, entry, "scan-unresolved")) {
            this._server._markDeleteIntent(filePath, "unresolved", {
              source: "scan-unresolved",
              last_error: `网盘坐标解析失败：${reason}`,
            });
          }
          delete snapshot[filePath];
          continue;   // 解析不出网盘坐标：只记录、不删除
        }
        // P0-0：只认「基准之后仍在磁盘上出现过」的条目。关闭期间（或进程停机期间）
        // 被删掉的 .strm 其 seen_at 停在关闭前，这里直接不追认。
        const seenAt = parseInt(entry.seen_at, 10) || parseInt(entry.first_seen, 10) || 0;
        if (this._baselineAt > 0 && seenAt < this._baselineAt) {
          delete snapshot[filePath];
          continue;
        }
        // D13 防抖：单轮缺失可能只是挂载/网络瞬时不可见。连续 2 轮都确认缺失
        // 才进待确认列表，避免抖动把列表刷屏（E1 事件级不受影响）。
        const prevMiss = parseInt(entry.miss_count, 10) || 0;
        if (prevMiss + 1 < 2) {
          snapshot[filePath] = Object.assign({}, entry, {
            miss_count: prevMiss + 1,
            last_miss_at: Date.now(),
          });
          continue;
        }
        // B4：网盘文件是用户在网盘页删的 → 清掉本地残留与账本，不进待确认、不写意图
        if (this._isCloudDeletedByUser(filePath, entry)) {
          delete snapshot[filePath];
          this._removeRecordByPath(filePath);
          this._server.recordLog(
            "跳过联动删网盘（网盘文件是你在网盘页删的）：" + path.basename(filePath), "INFO", "STRM"
          );
          continue;
        }
        // 查重「只清本地」留下的删除：带标记的直接跳过，不进待确认、不写意图
        try {
          const dupEntry = this._server._dupSuppressedEntry?.(filePath);
          if (dupEntry && dupEntry.selfDeleted === true) {
            this.noteSelfCleaned(filePath);
            delete snapshot[filePath];
            continue;
          }
        } catch (err) { /* 抑制清单不可读时按原逻辑继续 */ }
        // P0-1/P0-4：先把删除意图写进台账（落盘成功才继续）。
        // 台账失败 → 不建墓碑、**也不删快照条目**，下一轮重新推断；绝不「先清证据再补记录」。
        if (!this._server._recordDeleteIntent(filePath, entry, "scan")) continue;
        delete snapshot[filePath];
        // 「只提醒」档：扫描发现缺失也只留意图，不排队
        try {
          if (!this._server._autoDeleteEffective().enabled) {
            this._server.recordLog(
              "自动删除未启用（旧配置）：本地 STRM 不见了，网盘未改动（" + path.basename(filePath) + "）", "INFO", "STRM"
            );
            continue;
          }
        } catch (err) { /* 读不到状态就按原流程 */ }
        // D13：扫描级缺失 = E2 → 待确认，不自动删除。
        this._addTombstone(filePath, entry, { origin: "snapshot", state: "pending_confirm" });
      }

      // 4) 本轮剩余额度内处理刚转出来的墓碑
      const remaining = STRM_DELETE_MAX_PER_TICK - total.processed;
      if (remaining > 0) {
        const second = await this._drainTombstones(remaining, false, attempted);
        total = {
          processed: total.processed + second.processed,
          deleted: total.deleted + second.deleted,
          skipped: total.skipped + second.skipped,
          failed: total.failed + second.failed,
        };
      }

      this._saveSnapshot();
      this._saveTombstones();
      this._lastTickAt = Date.now();
      this._lastResult = `本轮：删除 ${total.deleted}，跳过 ${total.skipped}，失败 ${total.failed}`;
      // M0 观测：轮询耗时拆细（只在本轮明显偏慢时输出一行）
      try {
        const __tickTotal = Date.now() - __tickT0;
        if (__tickTotal >= 2000) {
          const d = (k) => Math.max(0, (PERF[k] || 0) - (__tickPerf0[k] || 0));
          const cloudMs = Math.max(0, (CLOUD.ms || 0) - (__tickPerf0.cloudMs || 0));
          const cloudN = Math.max(0, (CLOUD.n || 0) - (__tickPerf0.cloudN || 0));
          console.log(
            `[自动检查] 本轮偏慢：用时 ${this._server._fmtMs(__tickTotal)}，` +
              `检查 ${scannedDirs.size} 个目录 / ${diskPaths.size} 个文件，` +
              `网盘请求 ${cloudN} 次共 ${this._server._fmtMs(cloudMs)}`
          );
        }
      } catch (err) { /* 观测失败不影响轮询 */ }
    } finally {
      this._flushAutoDeleteRun();
      this._releaseExec("tick");
    }
  }

  /** 用户显式确认执行。
   *  onlyPaths 有值 = 用户在待确认列表里指名确认（含 E2 扫描级），这才允许动网盘。
   *  onlyPaths 为空 = 「立即处理」按钮：只处理待执行/失败条目，**不**顺带把
   *  扫描级待确认一起删掉（D13：E2 必须逐个/显式确认，不能被一个按钮扫走）。
   *  D1：与 _tick 互斥；忙时直接返回 busy=true，由调用方提示「任务运行中」。 */
  async retryPending(onlyPaths) {
    let summary = { processed: 0, deleted: 0, skipped: 0, failed: 0, confirmed: 0 };
    // 手动入口不排队：正在跑定时轮/另一路手动处理 → 明确回 busy，不碰共享状态。
    if (!this._acquireExec("manual")) {
      return Object.assign(summary, { busy: true, message: "联动删网盘任务运行中，请稍后重试" });
    }
    this._beginAutoDeleteRun("manual");
    try {
      const config = this._server.store.getConfig();
      if (config.strm_reverse_delete !== true) return summary;
      const tombstones = this._ensureTombstones();
      const wanted = Array.isArray(onlyPaths) && onlyPaths.length
        ? new Set(onlyPaths.map((item) => {
          try { return path.resolve(String(item)); } catch { return String(item); }
        }))
        : null;
      // 手动「立即处理」= 用户显式意图：解冻历史意图。但「待确认（E2）转正」
      // 只在用户指名到具体路径时发生，否则一个按钮就能把扫描级条目全删掉。
      let unfrozen = 0;
      let confirmed = 0;
      for (const [key, tombstone] of Object.entries(tombstones)) {
        if (!tombstone || typeof tombstone !== "object") continue;
        if (wanted && !wanted.has(key)) continue;
        if (wanted && this._isPendingConfirm(tombstone)) {
          tombstone.state = "pending";
          tombstone.confirmed_at = Date.now();
          confirmed += 1;
        }
        // 冻结的历史意图（armed=false）在「立即处理」时解冻；但扫描级待确认
        // 不动它，等用户在列表里指名确认（否则等于绕过 D13 的显式授权）。
        if (tombstone.armed === false && (wanted || !this._isPendingConfirm(tombstone))) {
          tombstone.armed = true;
          tombstone.armed_at = Date.now();
          unfrozen += 1;
        }
      }
      if (unfrozen > 0 || confirmed > 0) {
        this._saveTombstones();
        this._server.recordLog(
          `手动处理：确认 ${confirmed} 条扫描级删除，解冻 ${unfrozen} 条历史标记`, "WARN", "STRM"
        );
      }
      // onlyPaths 模式下只处理被确认的条目：把其余 key 预填进 attempted，
      // 避免「只确认一条却连带执行整个队列」。
      const attempted = wanted
        ? new Set(Object.keys(tombstones).filter((key) => !wanted.has(key)))
        : undefined;
      // includeConfirmed 只在指名确认时打开：自动/「立即处理」都不碰 E2。
      summary = await this._drainTombstones(Number.MAX_SAFE_INTEGER, true, attempted, Boolean(wanted));
      summary.confirmed = confirmed;
      this._lastTickAt = Date.now();
      this._lastResult = `手动处理：删除 ${summary.deleted}，跳过 ${summary.skipped}，失败 ${summary.failed}`;
    } catch (err) {
      console.warn(`[STRM] 联动删网盘手动处理异常：${err.message}`);
    } finally {
      this._flushAutoDeleteRun();
      this._releaseExec("manual");
    }
    return summary;
  }

  /** D13「放弃并重建」：撤销待确认条目 → 下次同步正常重建 .strm，网盘不动。
   *  只处理待确认（E2）条目；E1 待执行条目要用「立即处理」，不能误放弃。 */
  dismissPending(onlyPaths) {
    const tombstones = this._ensureTombstones();
    const wanted = Array.isArray(onlyPaths) && onlyPaths.length
      ? new Set(onlyPaths.map((item) => {
        try { return path.resolve(String(item)); } catch { return String(item); }
      }))
      : null;
    let dismissed = 0;
    const dismissedPaths = [];
    for (const [key, tombstone] of Object.entries(tombstones)) {
      if (!tombstone || typeof tombstone !== "object") continue;
      if (wanted && !wanted.has(key)) continue;
      if (!this._isPendingConfirm(tombstone)) continue;
      dismissedPaths.push(key);
      delete tombstones[key];
      // 撤销意图：否则 _projectionBlocked 会继续拦着，文件永远不回来。
      this._server._reviveDeleteIntent(key);
      this._removeRecordByPath(key);
      dismissed += 1;
    }
    if (dismissed > 0) {
      this._saveTombstones();
      // B3/R6-1：放弃的路径给 24 小时「待重建保护」，期间不自动删网盘
      if (this._server._journalEnabled()) {
        try {
          this._server._setRebuildGuard(dismissedPaths, 24);
        } catch (err) { /* 保护打不上不影响放弃 */ }
      }
      // B3/R6-1：放弃的路径给 24 小时「待重建保护」，期间不自动删网盘
      if (this._server._journalEnabled()) {
        try {
          this._server._setRebuildGuard(Array.from(dismissedPaths), 24);
        } catch (err) { /* 保护打不上不影响放弃 */ }
      }
      this._server.recordLog(`已放弃 ${dismissed} 条待处理删除，下次同步会重建 STRM`, "INFO", "STRM");
    }
    return { dismissed };
  }

  /** 待确认列表（只读，供界面展示）：只列 E2，按发现时间倒序，最多 limit 条。 */
  pendingConfirmList(limit) {
    const tombstones = this._ensureTombstones();
    const max = Math.min(500, Math.max(1, parseInt(limit, 10) || 50));
    const items = [];
    const tombKeys = new Set();
    for (const [key, tombstone] of Object.entries(tombstones)) {
      tombKeys.add(key);
      if (!this._isPendingConfirm(tombstone)) continue;
      items.push({
        kind: "tombstone",
        path: key,
        name: String(tombstone.name || ""),
        pickcode: String(tombstone.pickcode || ""),
        cloud_dir: String(tombstone.cloud_dir || ""),
        cloud_path: String(tombstone.cloud_path || ""),
        origin: String(tombstone.origin || "snapshot"),
        state: String(tombstone.state || ""),
        source: "tombstone",
        detected_at: parseInt(tombstone.ts, 10) || 0,
        miss_count: parseInt(tombstone.miss_count, 10) || 0,
        // 1.6.3：守卫/熔断拦下的条目必须说清原因，否则用户不知道该查挂载还是查磁盘
        reason: String(tombstone.guard_reason || "")
          || "扫描发现本地 .strm 缺失（非事件级）",
      });
    }
    // 1.7.6：裸意图（台账 state=pending 且没有墓碑）以前既看不见、按钮也命中不了，
    // 却照样一票否决重建。这里把它们并入同一队列，交给同一组「删除网盘 / 放弃并重建」动作。
    try {
      const cache = this._server._confirmCloudCache instanceof Map ? this._server._confirmCloudCache : null;
      for (const entry of this._server._intents().list({ state: "pending" })) {
        const key = String((entry && entry.path) || "").trim();
        if (!key || tombKeys.has(key)) continue;
        const cached = cache ? cache.get(key) : null;
        items.push({
          kind: "ledger",
          path: key,
          name: String(entry.name || path.basename(key)),
          pickcode: String(entry.pickcode || ""),
          cloud_dir: String(entry.cloud_dir || ""),
          cloud_path: String(entry.cloud_path || ""),
          origin: "ledger",
          state: "pending",
          source: String(entry.source || ""),
          detected_at: parseInt(entry.recorded_at, 10) || 0,
          miss_count: 0,
          attempts: parseInt(entry.attempts, 10) || 0,
          last_error: String(entry.last_error || ""),
          cloud: cached ? cached.value : null,
          reason: "记录里的删除意图（从未执行过）",
        });
      }
    } catch (err) {
      console.warn(`[STRM] 读取待处理列表失败：${err.message}`);
    }
    items.sort((a, b) => b.detected_at - a.detected_at);
    return { total: items.length, items: items.slice(0, max) };
  }

  async _drainTombstones(limit, includeFailed, attempted, includeConfirmed) {
    const summary = {
      processed: 0, deleted: 0, skipped: 0, failed: 0,
      absent: 0, unresolved: 0, restored: 0, frozen: 0, confirmed: 0, guard_blocked: 0,
    };
    const tombstones = this._ensureTombstones();
    const keys = Object.keys(tombstones)
      .filter((key) => {
        if (attempted && attempted.has(key)) return false;
        const tombstone = tombstones[key];
        if (!tombstone || typeof tombstone !== "object") return false;
        // D13：扫描级（E2）待确认条目绝不自动执行，只有用户显式确认
        // （retryPending / strm_delete_resolve apply）才放行。
        if (!includeConfirmed && this._isPendingConfirm(tombstone)) return false;
        // P0-0：被冻结的墓碑（重置基准时写入的历史意图）不自动执行，
        // 只能由用户显式「立即处理」（retryPending 会先解冻）。
        if (tombstone.armed === false) return false;
        return includeFailed === true ? true : tombstone.state !== "failed";
      })
      .slice(0, Math.max(0, limit));
    for (const key of keys) {
      const tombstone = tombstones[key];
      if (!tombstone || typeof tombstone !== "object") continue;
      if (attempted) attempted.add(key);
      const pickcode = String(tombstone.pickcode || "");
      if (pickcode && (this._inflightPickcodes.has(pickcode) || this._deletedThisTick.has(pickcode))) {
        continue;
      }
      if (pickcode) this._inflightPickcodes.add(pickcode);
      try {
        const result = await this._processTombstone(key, tombstone);
        if (result === "off") break;   // 处理中途关闭开关：保留墓碑，立即停手
        summary.processed += 1;
        if (result === "deleted") {
          if (!tombstone.confirmed_at) this._noteAutoDelete("deleted", String(tombstone.path || key), "auto", "");
          summary.deleted += 1;
          if (pickcode) this._deletedThisTick.add(pickcode);
          try { this._server._scheduleEmptyDirPrune(String(tombstone.path || key)); } catch (err) { /* 清空目录失败不影响主流程 */ }
          try { this._server._noteReverseDeletedForIndex(tombstone); } catch (err) { /* 索引更新失败不影响主流程 */ }
          // B4：网盘实况与状态统计都变了，读缓存立即作废（下个轮询拿真实值）
          try { this._server._confirmCloudCache.clear(); } catch { /* 忽略 */ }
          try { this._server._strmDeleteStatusCache = null; } catch { /* 忽略 */ }
        } else if (result === "absent") {
          summary.absent += 1;
          summary.skipped += 1;
          this._bumpRun("absent");
        } else if (result === "restored") {
          summary.restored += 1;
        } else if (result === "guard_blocked") {
          // 1.6.3：输出根守卫拦下 → 未动网盘，已冻结为待确认（不算失败、不重试累加）
          summary.guard_blocked += 1;
          summary.skipped += 1;
        } else {
          // unresolved：坐标解析不出，未调用 115。单列，便于在界面上区分
          // 「网盘确实没有」（absent）与「我们根本不知道该删哪个」（unresolved）。
          summary.unresolved += 1;
          summary.skipped += 1;
          this._bumpRun("unresolved");
        }
      } catch (err) {
        summary.processed += 1;
        summary.failed += 1;
        this._bumpRun("failed");
        this._recordTombstoneFailure(key, tombstone, err);
      } finally {
        if (pickcode) this._inflightPickcodes.delete(pickcode);
      }
    }
    this._saveTombstones();
    return summary;
  }

  async _processTombstone(key, tombstone) {
    const filePath = String(tombstone.path || key);
    // 1.7.7：待重建中且用户没有显式确认 → 绝不动网盘（连墓碑一起撤掉，避免反复排队）。
    if (!tombstone.confirmed_at && this._server._isRebuildPending(filePath)) {
      this._deleteTombstone(key);
      this._removeEntry(filePath);
      console.log(`[STRM] 正在等重建：撤销旧的删除记录并跳过网盘删除：${path.basename(filePath)}`);
      return "rebuild_pending";
    }
    // 恢复竞态：真正处理前再确认 .strm 仍不存在；已恢复则撤销墓碑与删除意图。
    let exists = false;
    try { exists = fs.existsSync(key); } catch { exists = false; }
    if (exists) {
      this._server._reviveDeleteIntent(filePath);
      this._deleteTombstone(key);
      this._removeEntry(filePath);
      this._removeRecordByPath(filePath);
      return "restored";
    }
    const config = this._server.store.getConfig();
    if (config.strm_reverse_delete !== true) return "off";
    // 1.6.3：执行前复核两道闸门（事件到执行之间可能又删了一批 / 卸载了挂载点）。
    // 用户显式确认过的条目（confirmed_at）跳过：此时依据是用户意图，不是本地推断。
    if (!tombstone.confirmed_at) {
      const ownerRoot = this._ownerRootFor(filePath);
      // 闸门 1（主）：批量冷却。同根短时间内已被判定为批量失效 → 一条都不自动执行。
      if (this._breakerActive(ownerRoot, Date.now())) {
        return this._deferTombstone(
          tombstone, filePath,
          "批量冷却中：同目录短时间内失效过多，已转人工确认", "exec-breaker", ownerRoot
        );
      }
      // 闸门 2：输出根可读 + 身份未变（防挂载点被替换/指向别处）
      const guard = this._verifyOutputRoot(ownerRoot);
      if (!guard.ok) {
        return this._deferTombstone(tombstone, filePath, guard.reason, "exec-guard", ownerRoot);
      }
    }
    // P0-1：删除动作之前，意图必须已经落盘。事件/快照路径通常已写过，
    // 这里再确认一次（写失败 → 抛错走 failure 分支，绝不清任何本地记录）。
    if (!this._server._recordDeleteIntent(filePath, tombstone, "tombstone")) {
      throw new Error("删除记录写入失败，已中止本次删除");
    }
    const result = await this._deleteTrackedEntry(filePath, tombstone, config, {
      // 用户在待确认队列里点过「删除网盘」才会带 confirmed_at
      allowNameFallback: Boolean(tombstone.confirmed_at),
    });
    if (result === "deferred") {
      // 正在重传：跳过，不建待确认（下一轮还会再判）
      this._server.recordLog("联动删网盘跳过（正在重传）：" + path.basename(filePath) + "，本次不删", "WARN", "STRM");
      this._deleteTombstone(key);
      this._removeEntry(filePath);
      return "skipped";
    }
    if (result === "identity_mismatch") {
      // 身份不一致（典型是重传覆盖换了文件）：跳过并记日志，不建待确认
      this._server.recordLog(
        "联动删网盘跳过（身份不一致，可能被重传覆盖换过）：" + path.basename(filePath) + "，未删除网盘",
        "WARN", "STRM"
      );
      this._deleteTombstone(key);
      this._removeEntry(filePath);
      return "skipped";
    }
    if (result === "notify") {
      // 只提醒档：不动网盘，也不建待确认
      this._deleteTombstone(key);
      this._removeEntry(filePath);
      return "skipped";
    }
    // P0-1：先记账（写盘成功），再清墓碑/快照/账本。任何一步失败都保留证据。
    const stateByResult = { deleted: "deleted", absent: "absent", unresolved: "unresolved" };
    const outcomeState = stateByResult[result] || "unresolved";
    const persisted = this._server._markDeleteIntent(filePath, outcomeState, {
      source: "tombstone",
      last_error: result === "unresolved" ? "网盘坐标无法解析，未执行删除" : "",
    });
    if (!persisted) {
      throw new Error("删除结果没能写入记录，保留待删除项等下次重试");
    }
    // 网盘删除拿到确定结果 → 把抑制清单的 pending 改成明确状态（只补记录，不改删除行为）
    try { this._server._dupSuppressMarkCloud(filePath, outcomeState); } catch { this._skipTrace?.("REVERSE","墓碑处理","","S_TOMBSTONE_SUPPRESS","排除清单回写失败，删除结果不受影响"); /* 回写失败不影响删除结果 */ }
    this._deleteTombstone(key);
    this._removeEntry(filePath);
    // unresolved：保留账本记录（坐标仍不可解析，删记录等于丢证据）。
    // deleted / absent：网盘已无对应媒体，账本记录可以清掉。
    if (result === "deleted" || result === "absent") this._removeRecordByPath(filePath);
    return result;
  }

  _recordTombstoneFailure(key, tombstone, err) {
    const attempts = (parseInt(tombstone.attempts, 10) || 0) + 1;
    tombstone.attempts = attempts;
    tombstone.last_error = String((err && err.message) || err).slice(0, 300);
    tombstone.last_attempt_at = Date.now();
    const filePath = String(tombstone.path || key);
    console.warn(`[STRM] 联动删网盘失败（第 ${attempts} 次）${filePath}：${tombstone.last_error}`);
    if (attempts >= STRM_DELETE_TOMBSTONE_MAX_ATTEMPTS && tombstone.state !== "failed") {
      tombstone.state = "failed";
      const detail = `已重试 ${attempts} 次仍未成功：${path.basename(filePath)}（${tombstone.last_error}）`;
      // P0-2：失败必须同时进意图台账，界面（status.intents.by_state.failed）才看得见，
      // 不允许「本地清干净、网盘其实还在」的静默成功。
      this._server._markDeleteIntent(filePath, "failed", {
        attempts,
        last_error: tombstone.last_error,
        source: "tombstone",
      });
      try {
        this._server._appendHistory({
          ts: Date.now(), type: "strm", title: "联动删网盘失败", detail, ok: false,
        });
      } catch (historyErr) {
        console.warn(`[STRM] 联动删网盘失败历史写入失败：${historyErr.message}`);
      }
      this._server.recordLog(`联动删网盘失败已达 ${attempts} 次，保留待手动重试：${path.basename(filePath)}`, "WARN", "STRM");
    }
  }

  /** 按墓碑/快照坐标删除网盘媒体与附属。
   *  P0-2 返回四种结果（不再用含糊的 "skipped"）：
   *    "deleted"    删除成功（含字幕/刮削与空目录清理）
   *    "absent"     能确定网盘没有（目录链不存在 / 目录里没有该媒体）—— 可清账本
   *    "unresolved" 坐标解析不出（配对缺失 / 缺 cloud_dir / 不在配对源内）—— 保留账本
   *    抛错          调用失败（网络/接口异常）—— 由 _drainTombstones 记 failed
   *  本方法**不清理任何本地记录**：P0-1 要求调用方先写台账再清理。 */
  async _deleteTrackedEntry(filePath, entry, config, options) {
    const allowNameFallback = !!(options && options.allowNameFallback === true);
    const mappingId = String(entry.mapping_id || "");
    // 唯一保留的拦阻：这条正在重传（旧文件刚改名、新文件还没落）。
    // 其余判定（旧的五证据判定、保护期、一次性任务）全部去掉：开关打开就直删。
    if (this._server._retransferBusyPaths().has(filePath)) {
      this._server._skipTrace("REVERSE", "联动删网盘", filePath, "S_RETRANSFER_BUSY", "该文件正在重传，稍后重试");
      this._server.recordLog(
        "联动删网盘跳过（正在重传）：" + filePath + "，本次不删，稍后重试", "WARN", "STRM"
      );
      return "deferred";
    }
    const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
    const mapping = mappings.find(
      (item) => item && typeof item === "object" && String(item.id || "") === mappingId
    );
    // 1.7.10：解析优先级 —— ①配置配对（存在即用，行为与以前完全一致）；
    // ②记录自带的网盘坐标（source_cid + source_path，供「对指定目录生成一次」的 once:<cid> 记录）；
    // ③两者都没有 → unresolved（旧行为：只记录、绝不猜）。
    const recSourcePath = String(entry.source_path || "").trim();
    const recSourceCid = String(entry.source_cid || "").trim();
    let sourcePath = "";
    let sourceCid = "";
    if (mapping){ 
      sourcePath = String(mapping.source_path || mapping.source_name || "/");
      // 配对存在时以配对的源 cid 为准（记录里的 source_cid 只在配对缺失时使用）。
      sourceCid = String(mapping.source_cid || entry.source_cid || "0");
    } else if (recSourcePath && /^[0-9]+$/.test(recSourceCid)) {
      sourcePath = recSourcePath;
      sourceCid = recSourceCid;
      console.log("[STRM] 联动删网盘：配对 " + mappingId + " 不存在，改用记录自带网盘坐标（" + recSourcePath + "）");
    } else {
      // 旧格式的一次性记录（没有 source_path）或配对已删除：仍按原逻辑放弃处理。
      // P0-2：这是「不知道删哪个」，不是「网盘没有」→ unresolved（保留账本记录）。
      console.warn("[STRM] 联动删网盘跳过 " + filePath + "：配对 " + (mappingId || "(空)") + " 不存在");
      this._server._noteResolveFailure(filePath, "mapping_missing", entry, "delete");
      return "unresolved";
    }
    if (!String(entry.cloud_dir || "").trim()) {
      // 没有云目录坐标（无账本 + 内容解析失败/源根未知）：不敢猜根目录同名文件就是它。
      console.warn(`[STRM] 联动删网盘跳过 ${filePath}：缺少 cloud_dir 坐标`);
      this._server._noteResolveFailure(filePath, "cloud_dir_missing", entry, "delete");
      return "unresolved";
    }
    const segments = relativeCloudSegments(sourcePath, entry.cloud_dir);
    if (segments === null) {
      console.warn(`[STRM] 联动删网盘跳过 ${filePath}：云目录 ${entry.cloud_dir || "(空)"} 不在配对源内`);
      this._server._noteResolveFailure(filePath, "outside_mapping_source", entry, "delete");
      return "unresolved";
    }
    const client = this._server._getClient();
    // chain[0] 是配对源目录根，永不删除；chain 末尾是媒体所在目录。
    const chain = [{ cid: sourceCid, name: null }];
    let parentCid = sourceCid;
    for (const name of segments) {
      const items = await client.getDirList(parentCid);
      const found = (Array.isArray(items) ? items : []).find(
        (raw) => raw && typeof raw === "object" && U115Client._isDirectory(raw) && U115Client._itemName(raw) === name
      );
      const cid = found ? U115Client._itemId(found) : "";
      if (!cid) {
        // P0-2：网盘目录整条链已不存在 → 媒体必然不在 = absent（可安全清账本）。
        return "absent";
      }
      parentCid = String(cid);
      chain.push({ cid: parentCid, name });
    }
    const rawItems = await client.getDirList(parentCid);
    const items = Array.isArray(rawItems) ? rawItems : [];
    const pickcode = String(entry.pickcode || "");
    // 直删：按记录身份（pickcode）在目标目录里找文件；找不到就是网盘已无
    let media = null;
    if (pickcode) {
      media = items.find(
        (raw) => raw && typeof raw === "object" && !U115Client._isDirectory(raw) &&
          itemPickcode(raw) === pickcode
      );
    }
    if (!media && allowNameFallback === true && entry.dup_exact !== true) {
      // 只有用户显式确认过（tombstone.confirmed_at）才允许按同名兜底：
      // 重传覆盖会换掉网盘身份，自动按名字匹配会把刚传上来的新文件当成旧文件删掉。
      const name = String(entry.name || "");
      if (name) {
        media = items.find(
          (raw) => raw && typeof raw === "object" && !U115Client._isDirectory(raw) &&
            U115Client._itemName(raw) === name
        );
      }
    }
    if (!media && pickcode && entry.dup_exact !== true) {
      // 同名但身份不同 = 很可能被「重传覆盖」换过 → 不删，交待确认；
      // 连同名都没有才是真 absent（网盘确实没有这个文件）。
      const sameName = String(entry.name || "") ? items.find(
        (raw) => raw && typeof raw === "object" && !U115Client._isDirectory(raw) &&
          U115Client._itemName(raw) === String(entry.name || "")
      ) : null;
      if (sameName) {
        // 身份不一致（典型是「重传覆盖」换了文件）：跳过并记日志，不删、不转待确认
        this._server.recordLog(
          "联动删网盘跳过（身份不一致，可能被重传覆盖换过）：" + path.basename(filePath) + "，未删除网盘",
          "WARN", "STRM"
        );
        return "identity_mismatch";
      }
    }
    if (!media) {
      // P0-2：网盘媒体已不存在（或已被替换）= absent，不报错、不重试。
      // 与 unresolved 的区别：这里我们能确定目标目录、也确认里面没有这个媒体。
      return "absent";
    }
    const mediaName = U115Client._itemName(media);
    const mediaId = String(U115Client._itemId(media) || "");
    if (!mediaId) throw new Error("网盘媒体缺少文件 ID");
    const deleteIds = [mediaId];
    let sidecars = 0;
    for (const raw of items) {
      if (!raw || raw === media || typeof raw !== "object" || U115Client._isDirectory(raw)) continue;
      const name = U115Client._itemName(raw);
      const id = String(U115Client._itemId(raw) || "");
      if (!name || !id || name === mediaName || deleteIds.includes(id)) continue;
      if (!isStrmSidecar(name, mediaName)) continue;
      deleteIds.push(id);
      sidecars += 1;
    }
    await client.deleteFile(deleteIds);
    let dirs = 0;
    let sharedScrape = 0;
    try {
      const cleaned = await this._cleanupCloudDirs(client, chain, deleteIds, config);
      dirs = cleaned && typeof cleaned === "object" ? cleaned.dirs : cleaned;
      sharedScrape = cleaned && typeof cleaned === "object" ? cleaned.shared : 0;
    } catch (err) {
      console.warn(`[STRM] 联动删网盘：网盘媒体已删，目录清理失败 ${filePath}：${err.message}`);
    }
    const detail = `删除 1 个媒体 + ${sidecars} 个附属` +
      (sharedScrape ? ` + ${sharedScrape} 个目录共用刮削件` : "") +
      `，目录 ${dirs} 个`;
    try {
      this._server._appendHistory({
        ts: Date.now(),
        type: "strm",
        title: "联动删网盘",
        detail,
        ok: true,
      });
    } catch (err) {
      console.warn(`[STRM] 联动删网盘历史写入失败：${err.message}`);
    }
    this._server.recordLog(`联动删网盘：${detail}（${path.basename(filePath)}）`, "INFO", "STRM");
    return "deleted";
  }

  async _cleanupCloudDirs(client, chain, deletedIds, config) {
    const sourceCid = String(chain[0].cid);
    // B3/R8-1：有重传在进行时不动空目录（可能正是正在写的目录）
    if (this._server._retransferBusyPaths().size > 0) {
      console.warn("[STRM] 有文件正在重传，跳过空目录清理");
      return 0;
    }
    const parentCid = String(chain[chain.length - 1].cid);
    if (parentCid === sourceCid) return 0;  // 配对源目录根永不删除
    const mediaExts = extensionSet(config.upload_media_extensions);
    const gone = new Set(deletedIds.map(String));
    const listDir = async (cid) => {
      const items = await client.getDirList(cid);
      return Array.isArray(items) ? items : [];
    };
    const hasMedia = async (cid, seen) => {
      const items = await listDir(cid);
      for (const raw of items) {
        if (!raw || typeof raw !== "object") continue;
        const id = String(U115Client._itemId(raw) || "");
        if (id && gone.has(id)) continue;
        if (U115Client._isDirectory(raw)) {
          if (!id || seen.has(id)) continue;
          seen.add(id);
          if (await hasMedia(id, seen)) return true;
          continue;
        }
        const ext = path.extname(U115Client._itemName(raw)).toLowerCase();
        if (ext && mediaExts.has(ext)) return true;
      }
      return false;
    };
    const sees = new Set([parentCid]);
    if (await hasMedia(parentCid, sees)) return { dirs: 0, shared: 0 };
    // 该目录已无媒体：目录级共用刮削件（tvshow.nfo / poster.* / fanart.* / backdrop.* /
    // season*.nfo / movie.nfo / folder.*）跟着一起删，再删目录本身。
    let shared = 0;
    try {
      const dirItems = await listDir(parentCid);
      const sharedIds = [];
      for (const raw of dirItems) {
        if (!raw || typeof raw !== "object" || U115Client._isDirectory(raw)) continue;
        const id = String(U115Client._itemId(raw) || "");
        const name = U115Client._itemName(raw);
        if (!id || gone.has(id) || !name) continue;
        if (!isDirectoryLevelScrape(name)) continue;
        sharedIds.push(id);
      }
      if (sharedIds.length) {
        await client.deleteFile(sharedIds);
        for (const id of sharedIds) gone.add(id);
        shared = sharedIds.length;
      }
    } catch (err) {
      console.warn(`[STRM] 目录共用刮削件清理失败 ${parentCid}：${(err && err.message) || err}`);
    }
    await client.deleteFile([parentCid]);
    let dirs = 1;
    // 逐级向上：父目录已完全为空且不是配对源根 → 删除，继续向上。
    for (let i = chain.length - 2; i >= 1; i -= 1) {
      const ancestorCid = String(chain[i].cid);
      if (ancestorCid === sourceCid) break;
      if ((await listDir(ancestorCid)).length > 0) break;
      await client.deleteFile([ancestorCid]);
      dirs += 1;
    }
    return { dirs, shared };
  }

  /** B4：这条路径对应的网盘文件，是不是用户在网盘页删掉的（台账里带标记）。 */
  _isCloudDeletedByUser(filePath, entry) {
    const marked = (rec) => !!(rec && (rec.cloud_deleted_by_user === true || rec.identity_stale === true));
    if (marked(entry)) return true;
    try {
      const records = this._server._getStrmRecords();
      for (const rec of Object.values(records)) {
        if (!rec || typeof rec !== "object") continue;
        if (String(rec.path || "") !== String(filePath || "")) continue;
        if (marked(rec)) return true;
      }
    } catch (err) { this._skipTrace?.("REVERSE","判断云端删除","","S_CLOUD_DELETED_CHECK","读不到记录，按原流程判断"); /* 读不到账本按原流程 */ }
    return false;
  }

  _removeEntry(filePath) {
    const snapshot = this._ensureSnapshot();
    if (Object.prototype.hasOwnProperty.call(snapshot, filePath)) {
      delete snapshot[filePath];
      this._saveSnapshot();
    }
  }

  _removeRecordByPath(filePath) {
    try {
      const records = this._server._getStrmRecords();
      let changed = false;
      // 路径漂移（相对/绝对、含 ..、尾部斜杠、分隔符差异）会让严格字符串比较匹配不上，
      // 账本清不干净（P1-15）。统一用 resolve 归一化后比较，原严格相等保留作兜底。
      let target = "";
      try { target = filePath ? path.resolve(String(filePath)) : ""; } catch { target = ""; }
      const samePath = (raw) => {
        const text = String(raw || "");
        if (!text) return false;
        if (text === filePath) return true;
        if (!target) return false;
        try { return path.resolve(text) === target; } catch { return false; }
      };
      for (const key of Object.keys(records)) {
        const record = records[key];
        if (record && typeof record === "object" && samePath(record.path)) {
          delete records[key];
          changed = true;
        }
      }
      if (changed) this._server._saveStrmRecords(records);
    } catch (err) {
      console.warn(`[STRM] 联动删网盘记录清理失败 ${filePath}：${err.message}`);
    }
  }
}

class UploadWorker {
  /** 后台上传：串行消费一次扫描请求，避免与 HTTP 请求互相阻塞。 */
  constructor(runOnce, onIdle) {
    this._runOnce = runOnce;
    this._onIdle = onIdle || null;
    this._queue = [];
    this._running = false;
    this._cancelRequested = false;
  }

  submit(scope) {
    this._queue.push(scope);
    if (this._running) return;
    this._running = true;
    // Node 单线程事件循环天然串行：这里不能同步跑完整个队列（会阻塞网关），
    // 用微任务/Promise 链让出事件循环，真正的工作逐项执行。
    this._drain();
  }

  cancel() {
    // 协作取消：只对「当前正在执行的任务」置标记，队列中其余任务保留、继续执行。
    // TOP6：空闲时不置粘滞标记——否则该标记会在下一次 submit 时被 _drain 消费，
    // 把新入队的整个队列误当作「已取消」丢空。返回是否确有任务被取消。
    if (!this._running) return false;
    this._cancelRequested = true;
    return true;
  }

  cancelled() {
    return this._cancelRequested;
  }

  async _drain() {
    try {
      while (this._queue.length) {
        const scope = this._queue.shift();
        // 每个任务开始前清除取消标记：取消只作用于「当前任务」，不波及后续队列。
        this._cancelRequested = false;
        try {
          await this._runOnce(scope);
        } catch (err) {
          console.error(`上传扫描异常：${err.message}`);
        }
      }
    } finally {
      this._running = false;
      this._cancelRequested = false;
      // 队列自然清空 → 通知整轮上传完成（供「上传后生成 STRM」接线）
      if (typeof this._onIdle === "function") {
        try {
          this._onIdle();
        } catch (err) {
          console.error(`上传完成回调异常：${err.message}`);
        }
      }
    }
  }

  active() {
    return this._running;
  }

  pending() {
    return this._queue.length;
  }
}

class Server {
  constructor(store) {
    this.store = store;
    // 坏配置文件要让用户看见：Store 的解析失败/阻止回写事件进「日志」页
    try {
      store.setLogHandler((msg, level) => this.recordLog(msg, level || "ERROR", "SYSTEM"));
    } catch { /* 测试桩可能没有该钩子 */ }
    this._checkinLedgerInstance = null;   // 签到账本（懒加载，独立文件）
    this._checkinLedgerMigrated = false;
    this._notifier = new Notifier(() => store.getConfig());
    this._client = null;
    this._clientSignature = null;
    this._browseCache = new Map();
    this._confirmCloudCache = new Map();   // 1.7.6：确认队列台账条目的网盘实况缓存
    this._rebuildPendingStore = new RebuildPending({ dataDir: store.dir || store._dir || "" });
    // B1：重传事务记录（默认关闭；关闭时既不读盘也不写盘，任何判断都不看它）
    this._retransferJournal = new RetransferJournal({ dir: store.dir || store._dir || "" });
    this._ledgerWriteFailures = 0;
    // 旧配置升级：老版本里「自动删除 = 开」在新语义下风险更高，统一配对成「只提醒」，
    // 用户要自动删必须自己再开一次（迁移只做一次，写标记后不再改配置）。
    setImmediate(() => {
      try {
        // 三个值固定不再暴露：轮询 10 秒、记录留 90 天、重传记录恒开
        const cfgFixed = store.getConfig();
        if (
          Number(cfgFixed.strm_delete_poll_seconds) !== 10 ||
          Number(cfgFixed.strm_intent_retention_days) !== 90
        ) {
          store.updateConfig({
            strm_delete_poll_seconds: 10,
            strm_intent_retention_days: 90,
          });
        }
      } catch (err) { /* 固定值失败不影响启动 */ }
      try {
        // P1：三个已下线的配置键（记录开关 / 复查间隔 / 条数上限）从配置文件里清掉
        store.dropConfigKeys(["strm_delete_intent_record", "strm_intent_poll_seconds", "strm_intent_max_entries"]);
      } catch (err) { /* 清理失败不影响启动 */ }
      try {
        // 热更后自动清理：只删过期备份（patches/backup 留 5、manual-backup 留 3）与明确遗留
        // （info.log / p115assistant_version / updates/*.fpk），绝不碰数据文件。
        const cleanup = require("./cleanup");
        const cfgCleanup = store.getConfig();
        cleanup.maybeRunStartupCleanup({
          dataDir: store.dir || store._dir || "",
          enabled: cfgCleanup.cleanup_after_hotfix !== false,
          log: (msg) => this.recordLog(msg, "INFO", "SYSTEM"),
        });
      } catch (err) { /* 清理失败不影响启动 */ }
      try {
        const cfg0 = store.getConfig();
        if (cfg0.strm_auto_delete_migrated !== true) {
          const wasOn = cfg0.strm_auto_delete === true;
          store.updateConfig({ strm_auto_delete: false, strm_auto_delete_migrated: true });
          if (wasOn) {
            this.recordLog(
              "旧配置已升级：自动删除改按新规则直接执行；不想让它删网盘，请把联动删网盘开关关掉",
              "WARN", "STRM"
            );
          }
        }
      } catch (err) { /* 迁移失败按关闭处理即可，不阻塞启动 */ }
    });
    this._ledgerWriteLastError = "";
    this._ledgerWriteLastAt = 0;
    // B2：启动对账（只标记未完成事务，不动网盘、不动台账）。
    // 放到下一拍执行：构造期日志通道还没就绪，立刻写会丢日志。
    setImmediate(() => {
      try {
        const rec = this._reconcileRetransfers();
        if (rec && rec.checked > 0) console.warn("[STRM] 启动对账：发现 " + rec.checked + " 条未完成重传");
        this._scheduleSuppressReconcileOnce();
        this._syncProjectionCompare();
      } catch (err) {
        /* 对账失败不影响启动 */
      }
    });
    this._checkinBusy = false;
    this._checkinToday = null;
    this._checkinCheckedDate = "";
    this._uploadWorker = new UploadWorker(
      (job) => this._runWorkerJob(job),
      () => this._scheduleUploadStrmSync()
    );
    this._fileWatcher = new FileWatcher(this);
    this._riskState = {
      limited: false,          // 风控触发
      limitedAt: 0,            // 触发时间戳
      limitedUntil: 0,         // 冷却截止时间戳（epoch ms）
      limitedMessage: "",      // 错误描述
      consecutiveFailures: 0,  // 连续失败计数（非风控）
    };
    this._logTail = [];
    // 运行日志持久化（1.3.7）：结构化日志环除内存外落盘到 <data>/run-log.ndjson，
    // 每条 recordLog 追加一行 JSON，重启时读回 _logTail —— 对齐 checkin「落盘 + 启动读回」，
    // 使运行日志不因应用重启/热更而清空。上限与内存环一致（_logMax），追加累计到阈值压实一次界定文件大小。
    this._logMax = 2000;
    this._logFile = path.join(store.dir, "run-log.ndjson");
    // 统一日志：logs/app.log 单一文件（四段格式、5MB 轮转），内存环 1500；启动迁移 + 尾部回读。
    try {
      const { LogStore } = require("./logs");
      this._logStore = new LogStore(store.dir);
      this._logV2Migrate = this._logStore.init();
    } catch (err) {
      this._logStore = null;
      this._logV2Migrate = { ok: false, error: String((err && err.message) || err) };
    }
    // P1 上传增量：脏集合（断点续跑）+ 目录状态（未变目录跳过逐文件 stat）
    // P2：STRM 网盘目录状态（uet 收敛 + 指纹交叉校验 + 深扫兜底）
    // 反向删除重设计第一期：新投影状态表（只双写 + 对比，不参与任何判定）
    this._strmDirState = new StrmDirState({
      dataDir: store.dir,
      // 深扫兜底周期可配（分钟）：uet 未变的目录也会在这个周期后强制下钻一次
      wheelMs: () => {
        const raw = Number(this.store.getConfig().strm_deep_scan_minutes);
        const minutes = Number.isFinite(raw) && raw >= 1 ? raw : 1440;
        return Math.max(60 * 1000, minutes * 60 * 1000);
      },
    });
    // 取消强耦合：不依赖事务记录开关，重传进行中用内存集合自证（journal 只是附加来源）
    this._retransferInFlight = new Map();   // path -> 过期时间（10 分钟兜底，防漏清）
    this._uploadDirty = new UploadDirty({ dataDir: store.dir });
    this._uploadDirState = new UploadDirState({ dataDir: store.dir });
    this._logAppendCount = 0;   // 自上次压实以来的追加条数（达 _logMax 触发压实）
    this._logPersistErr = false; // 落盘失败仅静默记一次标记，绝不经 console 输出（会递归回 recordLog）
    // 统一记录模型旁路 sink（批 1，灰度）：开关关闭时 _recordsSink 为 null，recordLog 走原路径零新增 IO。
    let configSinkEnabled = false;
    try { configSinkEnabled = store.getConfig().records_sink_enabled === true; } catch { /* 配置不可读按关闭 */ }
    this._recordsSinkEnabled = recordModel.isSinkEnabled(process.env) || configSinkEnabled;
    this._recordsSink = this._recordsSinkEnabled
      ? new recordModel.RecordsSink({ dir: store.dir, max: this._logMax })
      : null;
    this._recordsSeq = 0;            // 进程内序号（写入新记录的 seq）
    this._recordsProcStart = Date.now(); // 进程启动基准，用于拼接记录 id
    this._recordsSinkInvalid = 0;    // 被校验拒绝的记录数（显式计数，不静默改写）
    this._recordsSinkLastError = null; // 最近一次校验拒绝详情
    this._recordsSinkErr = false;    // sink 运行时异常标记（静默降级）
    this._recordsSinkWriteErrors = 0; // sink 写盘失败次数（io_error，不影响主流程）
    // 批 3：迁移器。marker 存在 = 已迁移 → 读路径切新表、写路径冻结旧表（设计 §8 批 3）。
    // 惰性：不在构造期跑（构造期只算路径，零 IO）；由首个读 action / 首次历史写入触发一次。
    // 开关关闭 = 完全旧行为、零新增 IO；迁移异常只记标记，绝不影响主流程。
    this._recordsMarker = recordModel.recordsMarkerPath(store.dir);
    this._recordsMigrate = { ok: false, skipped: false, reason: "pending" };
    this._recordsMigrateDone = false;
    this._recordsFrozenFlag = false;
    this._recordsWriteFallback = 0;  // 新表写入未成功、回退旧表的次数（S1-②，可观测）
    this._recordsMigrateMs = 0;      // 首次迁移耗时（records_migration.ms）
    this._strmBusy = false;          // STRM 生成的并发闸（同步与一次性任务共用）
    this._dupBusy = false;           // 查重扫描/处理互斥闸
    this._dupQueueJob = null;        // 查重处理队列（内存打点，仅供 dup_queue 轮询；不落盘）
    this._dupQueueSeq = 0;           // 队列任务 id 自增序号
    this._dupSuppressCache = null;   // 投影抑制清单内存缓存（mtime+size 失效）
    this._strmJob = null;            // 当前/最近一次后台 STRM 任务（保留供前端轮询）
    this._strmQueue = [];            // 等待执行的 STRM 任务（严格串行）
    this._strmWorkerActive = false;  // 队列消费者是否在跑（避免并发消费）
    this._strmCancelFlag = false;    // 协作式取消标记（扫描/写入循环逐次检查）
    this._strmJobSeq = 0;            // 任务 id 自增序号
    this._currentTaskId = null;      // 当前执行任务的记录关联 id（历史/日志共用）
    this._strmJobCtx = new Map();    // jobId -> 任务上下文（配对快照/基础地址等，不进 job 对象）
    this._strmJobClearTimers = new Map(); // jobId -> 10 分钟清理定时器（独立存放，避免被 JSON 序列化）
    this._uploadStrmSyncTimer = null; // 「上传后生成 STRM」防抖定时器（上传空闲回调触发）
    this._uploadStrmRiskRetryTimer = null; // 冷却期兜底同步的「延后补跑」定时器（每轮冷却最多 1 次）
    this._strmRiskRetryUsed = false;       // 当前冷却周期是否已用掉那次延后补跑
    this._strmDeleteWatcher = new StrmDeleteWatcher(this); // STRM 联动删网盘（本地 .strm 消失 → 网盘进回收站）
    // P0-4：删除意图台账（关闭态也记录）。只读写自有 JSON，绝不调用 115。
    // 懒加载：首次用到才创建，避免纯读配置路径产生 IO。
    this._intentLedger = null;
    this._intentSweepTimer = null;   // 关闭态意图扫描定时器
    this._intentSweepBusy = false;
    this._intentSweepCursor = 0;
    // P0-5：网盘坐标解析失败的可观测台账（内存计数，不落盘；落盘由意图台账承担）。
    // 结构：total=去重后的路径数，by_reason=按原因分组，recent=最近 20 条（含 occurrences）。
    this._resolveFailures = { total: 0, by_reason: {}, recent: [], seen: new Map(), last_at: 0 };
    this._strmReverseDeleteLast = null;  // 上一次已知的开关状态（null=未知，进程刚启动）
    // P0 影子账本（1.6.0，只读观测）：不改变任何判定与行为，只在自有文件落盘报告。
    this._shadowTimer = null;
    this._shadowBusy = false;
    this._shadowLastReport = null;
    this._shadowLastAt = 0;
    this._shadowFirstRunDone = false;
    this._shadowWasRunning = false;
    this._shadowIndexCatchupRounds = 0;  // interval=0 时索引补扫已用轮数（P0-1，上限 20）
    this._redirectUrlCache = new Map();   // 匿名 302 取链 URL 缓存（pickcode|ua → {url, expireAt}）
    this._redirectInflight = new Map();   // 匿名 302 singleflight 并发去重（同 key 共享一次取链）
    this._redirectCacheMax = 2048;        // 缓存容量上限（超限裁剪最旧）
    this._streamUrlCache = new Map();     // stream 代理取链缓存（pickcode → {url, expireAt}，TTL 12s）
    this._streamCacheMax = 512;           // stream 缓存上限（超限裁剪最旧）
    // 统一日志管道：console 输出（上传/STRM/监听/风控/签到等执行日志）同步写入
    // 内存日志环（前端「日志」面板读取），2026-09-18。只包装一次。
    // 级别配对（设计 §4）：debug→DEBUG、log/info→INFO、warn→WARN、error→ERROR。
    // 批 2 起停用 _inferType：无显式 source 的 console 输出一律落 SYSTEM。
    if (!this._consoleHooked) {
      this._consoleHooked = true;
      const self = this;
      const originals = {
        log: console.log.bind(console),
        info: console.info.bind(console),
        debug: console.debug.bind(console),
        warn: console.warn.bind(console),
        error: console.error.bind(console),
      };
      // 日志降噪：console 只进进程日志文件，不再透传写入记录表（仅 error 保留一条，避免丢崩溃线索）。
      console.log = (...args) =>{  originals.log(...args); };
      console.info = (...args) =>{  originals.info(...args); };
      console.debug = (...args) =>{  originals.debug(...args); };
      console.warn = (...args) =>{  originals.warn(...args); };
      console.error = (...args) =>{  self.recordLog("系统错误：" + args.map(String).join(" "), "ERROR", "SYSTEM"); originals.error(...args); };
    }
    // 启动读回：把上次运行的持久化日志载入内存环（须在 console hook 之后，读回本身不产生日志）。
    this._loadPersistedLog();
  }

  // ── 风控预设（参考 115 轻量助手插件：请求级限速 + 任务级 abort + 冷却恢复）──
  static RISK_PROFILES = {
    conservative: { fileIntervalMs: 6000, instantIntervalMs: 2000, batchSize: 5, batchPauseMs: 30000, cooldownMs: 70 * 1000 },
    balanced:     { fileIntervalMs: 3000, instantIntervalMs: 1000, batchSize: 10, batchPauseMs: 15000, cooldownMs: 70 * 1000 },
    aggressive:   { fileIntervalMs: 1500, instantIntervalMs: 500,  batchSize: 20, batchPauseMs: 5000,  cooldownMs: 70 * 1000 },
  };

  _riskProfileConfig() {
    const config = this.store.getConfig();
    const profileName = String(config.upload_risk_profile || "conservative").toLowerCase();
    return Server.RISK_PROFILES[profileName] || Server.RISK_PROFILES.conservative;
  }

  _riskLimited() {
    const state = this._riskState;
    if (!state.limited) return false;
    if (Date.now() >= state.limitedUntil) {
      state.limited = false;
      state.limitedMessage = "";
      console.log("【风控】冷却期结束，恢复上传");
      this._appendHistory({
        ts: Date.now(), type: "upload", title: "风控冷却结束",
        detail: "已恢复上传能力", ok: true,
      });
      return false;
    }
    return true;
  }

  _riskPause(message) {
    const profile = this._riskProfileConfig();
    const state = this._riskState;
    // P0-1 C：仅当进入「新一轮冷却」时重置延后补跑额度；冷却被续期不算新周期。
    const wasLimited = state.limited && Date.now() < state.limitedUntil;
    if (!wasLimited) this._strmRiskRetryUsed = false;
    state.limited = true;
    state.limitedAt = Date.now();
    state.limitedUntil = Date.now() + profile.cooldownMs;
    state.limitedMessage = String(message || "115 触发风控/访问上限");
    state.consecutiveFailures = 0;
    console.log(`【风控】${state.limitedMessage}，暂停上传 ${Math.round(profile.cooldownMs / 1000)} 秒`);
    this._appendHistory({
      ts: Date.now(), type: "upload", title: "风控触发",
      detail: `${state.limitedMessage}；已暂停上传 ${Math.round(profile.cooldownMs / 1000)} 秒`, ok: false,
    });
  }

  _riskCooldownRemaining() {
    if (!this._riskState.limited) return 0;
    return Math.max(0, this._riskState.limitedUntil - Date.now());
  }

  _riskStatus() {
    return {
      limited: this._riskState.limited,
      remaining_ms: this._riskCooldownRemaining(),
      message: this._riskState.limited ? this._riskState.limitedMessage : "",
      consecutive_failures: this._riskState.consecutiveFailures,
      profile: this._riskProfileConfig(),
      profile_name: String(this.store.getConfig().upload_risk_profile || "conservative"),
    };
  }

  async _riskSleep(ms) {
    if (ms > 0) {
      // 分片等待，风控冷却中可提前退出
      const step = 250;
      let waited = 0;
      while (waited < ms) {
        if (this._riskLimited()) return;
        const chunk = Math.min(step, ms - waited);
        await sleep(chunk / 1000);
        waited += chunk;
      }
    }
  }

  // ── 客户端工厂：配置变化后自动重建，保持与插件「改完即生效」一致 ──
  _clientSignatureFromConfig() {
    const config = this.store.getConfig();
    return [
      String(config.cookie || ""),
      String(config.rate_limit_profile || "balanced"),
      String((config.tokens || {}).access_token || ""),
      String((config.tokens || {}).refresh_token || ""),
    ].join("\n");
  }

  /** M0：给网盘调用打点（只累计耗时，不改任何逻辑）。同实例只包一次。 */
  _instrumentClient(client) {
    if (!client || client.__perfWrapped) return client;
    const original = client._request;
    if (typeof original !== "function") return client;
    client._request = async (...args) => {
      const t0 = Date.now();
      try {
        return await original.apply(client, args);
      } finally {
        if (PERF.on) cloudAdd(Date.now() - t0);
      }
    };
    client.__perfWrapped = true;
    return client;
  }

  _getClient() {
    const signature = this._clientSignatureFromConfig();
    if (this._client === null || signature !== this._clientSignature) {
      const config = this.store.getConfig();
      this._client = new U115Client({
        cookie: String(config.cookie || ""),
        tokens: Object.assign({}, config.tokens || {}),
        client_type: String(config.login_client_type || ""),
        rate_limit_profile: String(config.rate_limit_profile || "balanced"),
        tokenSaver: (tokens) => this._onTokensChanged(tokens),
      });
      this._clientSignature = signature;
    }
    return this._instrumentClient(this._client);
  }

  _onTokensChanged(tokens) {
    try {
      const config = this.store.getConfig();
      config.tokens = Object.assign({}, tokens);
      if (this._client && this._client.clientType) {
        config.login_client_type = this._client.clientType;
      }
      this.store.saveConfig(config);
    } catch (err) {
      console.warn(`回写 115 token 失败：${err.message}`);
    }
  }

  _invalidateBrowseCache() {
    this._browseCache.clear();
  }

  // ── 配置 ──
  // fpk 安装版本：读 fnOS 构建注入的 config/bootstrap/p115assistant-version.env
  _fpkVersion() {
    try {
      const envPath = path.join(__dirname, "..", "config", "bootstrap", "p115assistant-version.env");
      const txt = fs.readFileSync(envPath, "utf8");
      const m = txt.match(/P115ASSISTANT_VERSION=([0-9.]+)/);
      if (m) return m[1];
    } catch { this._probe?.("fpk_version_read"); /* 读不到则回退 config.version */ }
    return "";
  }

  // 功能版本：优先信清单（runtime-manifest.json）和 VERSION，patches/current.json 不再当数据源
  // （它只记录「上次热更动作」，长时间不热更就会停在旧值，不能代表当前版本）。
  _functionVersion(configVersion) {
    const reads = {
      manifest: () => {
        const j = JSON.parse(require("fs").readFileSync(
          path.join(__dirname, "..", "runtime-manifest.json"), "utf8"
        ));
        return j && j.version;
      },
      versionFile: () => require("fs").readFileSync(path.join(__dirname, "..", "VERSION"), "utf8").trim(),
      bootstrapEnv: () => {
        const envPath = path.join(__dirname, "..", "config", "bootstrap", "p115assistant-version.env");
        const m = require("fs").readFileSync(envPath, "utf8").match(/P115ASSISTANT_VERSION=([0-9.]+)/);
        return m ? m[1] : "";
      },
    };
    return resolveFunctionVersion(reads, configVersion);
  }

  /** 纯函数：按「清单 → VERSION → bootstrap 环境文件 → 配置」顺序取第一个合法版本号。 */
  // （放在类外也行；这里保留成独立函数方便单测）
  /** 构建信息：版本 + 当前提交短号（清单在安装根，热更会一起更新）。 */
  _buildInfo() {
    const fallback = { commit: "", label: "" };
    try {
      // server 目录的上一层就是安装根：<install>/server/../runtime-manifest.json
      const file = path.join(__dirname, "..", "runtime-manifest.json");
      const j = JSON.parse(require("fs").readFileSync(file, "utf8"));
      const commit = String((j && j.commit) || "").trim();
      const version = String((j && j.version) || "").trim();
      if (!commit) return fallback;
      return { commit, label: version ? `v${version} · ${commit}` : commit };
    } catch (err) {
      return fallback;
    }
  }

  getConfig() {
    try {
      const config = this.store.getConfig();
      const publicConfig = {};
      for (const key of PUBLIC_CONFIG_FIELDS) {
        publicConfig[key] = config[key];
      }
      // fnos 凭据仅通过 fnos_status 告知「是否已配置」，不暴露值
      publicConfig.fnos_configured = !!(config.fnos_username && config.fnos_password);
      // fpk 安装版本（fnOS 构建注入 env；与热更新功能版本区分）
      publicConfig.fpk_version = this._fpkVersion() || publicConfig.version || "";
      // 功能版本（热更清单版本；左下角显示用）
      publicConfig.function_version = this._functionVersion(publicConfig.version || "1.0.0");
      // 界面显示用：版本 + 短提交号（构建时自动取；取不到就只有版本）
      const buildInfo = this._buildInfo();
      publicConfig.build_commit = buildInfo.commit;
      publicConfig.build_label = buildInfo.label || ("v" + (publicConfig.version || publicConfig.function_version || ""));
      if (publicConfig.feishu_webhook) {
        publicConfig.feishu_webhook = mask(publicConfig.feishu_webhook);
      }
      return ok(publicConfig);
    } catch (err) {
      console.error(`读取配置失败：${err.message}`);
      return error("读取配置失败");
    }
  }

  // ── 危险配置组合硬拦（1.6.3）────────────────────────────────────────────
  // 只做两条「失败模式是删数据」的高置信度组合；端口冲突、enabled=false×签到、
  // incremental×反向删除等体验类组合留到下一批。文案必须说清「为什么禁止 + 该改哪个」，
  // 并带出具体重叠目录 —— 前端提示同一份文案的后端来源就是这里。

  /** 两个本地目录是否重叠。返回 "" 表示不重叠；否则返回人类可读的重叠描述。 */
  _directoryOverlap(firstDir, secondDir) {
    let first;
    let second;
    try {
      first = path.resolve(String(firstDir || ""));
      second = path.resolve(String(secondDir || ""));
    } catch { return ""; }
    if (!first || !second || first === "." || second === ".") return "";
    if (first === second) return "两个目录是同一个";
    if (pathWithinDirectory(first, second)) return "输出目录在本地目录里面";
    if (pathWithinDirectory(second, first)) return "本地目录在输出目录里面";
    return "";
  }

  /** upload_delete_source 开启时，上传源与任何启用的 STRM 输出目录不得重叠。
   *  原因：字幕/刮削下载 → 上传 → 删本地源 → 下一轮再下载，形成自激循环，
   *  反复上传同一批文件、并可能把网盘已存在的内容当成新文件。 */
  _uploadDeleteSourceConflict(config) {
    if (!config || config.upload_delete_source !== true) return "";
    const sources = (Array.isArray(config.upload_mappings) ? config.upload_mappings : [])
      .filter((m) => m && typeof m === "object" && m.enabled !== false && String(m.source || "").trim())
      .map((m) => String(m.source));
    const targets = (Array.isArray(config.strm_mappings) ? config.strm_mappings : [])
      .filter((m) => m && typeof m === "object" && m.enabled !== false && String(m.target_dir || "").trim())
      .map((m) => String(m.target_dir));
    for (const source of sources) {
      for (const target of targets) {
        const overlap = this._directoryOverlap(source, target);
        if (!overlap) continue;
        return (
          "「上传后删除本地文件」开着时，本地目录和输出目录不能重叠：\n" +
          `本地目录：${source}\n输出目录：${target}\n重叠情况：${overlap}\n` +
          "这样字幕和海报会被「下载 → 上传 → 删本地 → 再下载」反复循环。请把输出目录挪到本地目录之外，" +
          "或关掉「上传后删除本地文件」。"
        );
      }
    }
    return "";
  }

  /** 1.8.7：重传覆盖与反向删除不再互斥（B4 放开）。
   *  原先互斥是因为反向删除在身份失配时会按名字兜底，可能误删刚重传的新文件；
   *  现在反向删除是直删、并在重传期间跳过相关文件，互斥不再需要，只在两者同开时提示一句。 */
  _reuploadReverseDeleteConflict(config) {
    // B4：不再拒绝同开。仅当两者同时打开且自动删除也开着时提示一次（不改配置、不阻断保存）。
    if (!config) return "";
    const policy = String(config.upload_conflict_policy || "ask");
    if (policy === "reupload" && config.strm_reverse_delete === true) {
      console.warn(
        "[STRM] 「重传覆盖」与「联动删网盘」同时开启：两者可同开；联动删网盘会直接删网盘，" +
          "程序自己删的文件（上传删源、查重、同步清理、重传换身份）会跳过"
      );
    }
    return "";
  }

  /** 保存前统一校验：返回 "" 表示通过；否则是可原样返回给用户的拒绝文案。 */
  _validateDangerousCombos(nextConfig, options) {
    const opts = options || {};
    if (opts.skipReupload !== true) {
      const reverseError = this._reuploadReverseDeleteConflict(nextConfig);
      if (reverseError) return reverseError;
    }
    return this._uploadDeleteSourceConflict(nextConfig);
  }

  async saveConfig(payload) {
    payload = payload || {};
    const updates = {};
    for (const [key, value] of Object.entries(payload)) {
      if (EDITABLE_CONFIG_FIELDS.has(key)) updates[key] = value;
    }
    // 三个固定值不再暴露：每次保存都按固定值落库（外部传了也不认，历史旧值一并纠正）
    updates.strm_delete_poll_seconds = 10;
    updates.strm_intent_retention_days = 90;
    // A3：不认识的键不能"静默成功"——以前强制写 3 个固定值，导致任何 payload 都更新非空、
    // 拼错键名也返回"配置已保存"，用户以为改了其实没改。
    const ignoredKeys = Object.keys(payload).filter((key) => !EDITABLE_CONFIG_FIELDS.has(key));
    if (Object.keys(payload).length && ignoredKeys.length === Object.keys(payload).length) {
      // 固定值仍要纠正落库（它们不该停在历史值），但不认识的键一律不认。
      try {
        this.store.updateConfig({
          strm_delete_poll_seconds: 10,
          strm_intent_retention_days: 90,
        });
      } catch (err) { /* 落库失败就如实报下面的错误 */ }
      return error(
        "没有可保存的配置项：这些键不认识（拼写错误或版本过旧）→ " + ignoredKeys.join("、") +
        "；本次没有写入任何值"
      );
    }
    const ignoredNote = ignoredKeys.length
      ? "（已忽略不认识的键：" + ignoredKeys.join("、") + "）"
      : "";
    // feishu_webhook 为 password 类型，fnOS 表单不回显当前值；空值表示“保持当前”，
    // 避免用户在运行设置修改其他项后误清空已有 Webhook（2026-09-18）。
    if (Object.prototype.hasOwnProperty.call(updates, "feishu_webhook") && !String(updates.feishu_webhook).trim()) {
      delete updates.feishu_webhook;
    }
    // relay_port 唯一权威（FP-1）：302 监听与 STRM URL 都以 config.relay_port 为准。
    // 留空视为恢复默认 3667；非 1-65535 整数直接拒绝，绝不落库非法端口。
    if (Object.prototype.hasOwnProperty.call(updates, "relay_port")) {
      const raw = String(updates.relay_port === undefined ? "" : updates.relay_port).trim();
      let port;
      if (raw === "") {
        port = 3667;
      } else {
        if (!/^\d+$/.test(raw)) return error("播放代理端口必须为 1-65535 的整数");
        port = parseInt(raw, 10);
        if (!Number.isFinite(port) || port < 1 || port > 65535) return error("播放代理端口必须为 1-65535 的整数");
      }
      updates.relay_port = port;
    }
    // STRM 反向删除检查间隔：留空恢复默认 10 秒；只接受 5-300 的整数。
    if (Object.prototype.hasOwnProperty.call(updates, "strm_delete_poll_seconds")) {
      const raw = String(updates.strm_delete_poll_seconds === undefined ? "" : updates.strm_delete_poll_seconds).trim();
      let seconds = STRM_DELETE_DEFAULT_SECONDS;
      if (raw !== "") {
        if (!/^\d+$/.test(raw)) return error("联动删网盘检查间隔必须为 5-300 秒");
        seconds = parseInt(raw, 10);
        if (!Number.isFinite(seconds) || seconds < STRM_DELETE_MIN_SECONDS || seconds > STRM_DELETE_MAX_SECONDS) {
          return error("联动删网盘检查间隔必须为 5-300 秒");
        }
      }
      updates.strm_delete_poll_seconds = seconds;
    }
    // P0-4 删除意图台账：只影响「记录」与保留期，不涉及任何网盘动作。
    // 1.6.13：分段计时是纯观测开关，默认开；只有明确 false 才关闭。
    if (Object.prototype.hasOwnProperty.call(updates, "strm_timing")) {
      updates.strm_timing = updates.strm_timing !== false;
    }
    // 1.6.9：连带清理侧车是破坏性能力，默认关。只有明确 true / "true" / 1 / "on" / "yes" 才开启，
    // 其余（false / 0 / "false" / 空串 / 缺省）一律视为关闭 —— 避免表单空值把它误开。
    if (Object.prototype.hasOwnProperty.call(updates, "strm_cleanup_sidecars")) {
      const raw = updates.strm_cleanup_sidecars;
      updates.strm_cleanup_sidecars =
        raw === true || raw === 1 || ["true", "1", "on", "yes"].includes(String(raw).trim().toLowerCase());
    }
    if (Object.prototype.hasOwnProperty.call(updates, "strm_intent_retention_days")) {
      const raw = String(updates.strm_intent_retention_days === undefined ? "" : updates.strm_intent_retention_days).trim();
      let days = 90;
      if (raw !== "") {
        if (!/^\d+$/.test(raw)) return error("删除意图保留天数必须为 1-3650 天");
        days = parseInt(raw, 10);
        if (!Number.isFinite(days) || days < 1 || days > 3650) {
          return error("删除意图保留天数必须为 1-3650 天");
        }
      }
      updates.strm_intent_retention_days = days;
    }
    if (!Object.keys(updates).length) {
      return error("没有可保存的配置项");
    }
    try {
      // 1.6.3：危险组合必须在落库前硬拦（直连接口保存同样生效，不依赖前端）。
      // 用「现状 + 本次更新」的合并结果校验，两个方向都能拦住：
      // 既拦「已开重传覆盖再打开反向删除」，也拦「已开反向删除再把策略改成重传覆盖」。
      const preview = Object.assign({}, this.store.getConfig(), updates);
      const comboError = this._validateDangerousCombos(preview);
      if (comboError) return error(comboError);
      // 联动：STRM 基础连接变更 → 防抖 2s 自动触发一次同步重写（免等 watch）
      const before = this.store.getConfig();
      // 三个固定值：不再对外暴露，外部传什么都按固定值落库
      updates.strm_delete_poll_seconds = 10;
      updates.strm_intent_retention_days = 90;
        const saved = this.store.updateConfig(updates);
      if (saved === false) {
        return error("配置没有保存：config.json 已损坏（已备份为 .corrupt-时间），先人工处理备份文件再改");
      }
      // 操作日志：只记「已保存」这个动作，绝不记录任何配置键名或值（凭据一律不外泄）。
      try {
        this.recordLog("设置已保存（来源：接口）", "INFO", "CONFIG");
      } catch { /* 日志失败不影响配置保存主流程 */ }
      const after = this.store.getConfig();
      this._syncWatcher();   // 常驻化：总开关（enabled）变更后对齐监听启停
      // STRM 反向删除：开关或检查间隔变更 → 立即启停/重设轮询定时器（关闭必须真正停止）。
      if (Object.prototype.hasOwnProperty.call(updates, "strm_reverse_delete") ||
          Object.prototype.hasOwnProperty.call(updates, "strm_delete_poll_seconds")) {
        this._syncStrmDeleteWatcher();
      }
      // P0-4 删除意图台账：记录开关/间隔/保留期变更 → 重建台账（应用新保留期）并重排扫描。
      if (Object.prototype.hasOwnProperty.call(updates, "strm_intent_retention_days")) {
        this._intentLedger = null;
        this._syncIntentSweeper();
      }
      // P0 影子账本：开关/间隔/上限变更 → 立即对齐定时器（关闭必须真正停止且不再写盘）。
      if (["strm_shadow_ledger", "strm_shadow_interval_seconds", "strm_shadow_max_items"].some(
        (k) => Object.prototype.hasOwnProperty.call(updates, k)
      )) {
        this._shadowFirstRunDone = false;
        this._syncShadowLedger();
      }
      const relayChanged = String(before.relay_port) !== String(after.relay_port);
      const linkChanged = ["strm_base_url", "relay_port"].some(
        (k) => String(before[k] === undefined ? "" : before[k]) !== String(after[k] === undefined ? "" : after[k])
      );
      this._client = null;
      this._clientSignature = null;
      const maskKeys = new Set(["cookie", "tokens", "fnos_password", "fnos_username", "feishu_webhook"]);
      const maskVal = (k, v) => {
        if (maskKeys.has(k)) return v === "" || v == null ? "(空)" : "***";
        const t = typeof v === "object" && v !== null ? JSON.stringify(v) : String(v);
        return t.length > 60 ? t.slice(0, 57) + "..." : t;
      };
      const diffs = Object.keys(updates)
        .filter((k) => String(before[k] === undefined ? "" : JSON.stringify(before[k])) !== String(after[k] === undefined ? "" : JSON.stringify(after[k])))
        .slice(0, 12)
        .map((k) => `${configLabel(k)}: ${maskVal(k, before[k])} → ${maskVal(k, after[k])}`);
      this.recordLog(
        `[设置] 已保存 ${Object.keys(updates).length} 项` +
          (diffs.length ? "；变更：" + diffs.join("；") : "（值未变化）"),
        "INFO", "CONFIG"
      );
      if (linkChanged) {
        clearTimeout(this._strmSyncTimer);
        this._strmSyncTimer = setTimeout(() => {
          this.strmSync({})
            .then((res) => {
              this.recordLog(
                `STRM 基础连接变更，自动同步：${res && res.success ? res.message : (res && res.message ? res.message : "无启用的配对或无需更新")}`,
                "INFO",
                "STRM"
              );
            })
            .catch((err) => console.warn(`自动 STRM 同步失败：${err.message}`));
        }, 2000);
      }
      // relay_port 变更 → 立即动态重绑 302 监听（relistener 由 main.js 注册）。
      // 新端口绑定失败时回退「新端口需重启生效」提示，配置保持已保存状态。
      if (relayChanged && typeof this._relistener === "function") {
        try {
          await this._relistener(after.relay_port);
          this.recordLog(`302 中转端口已切换：${after.relay_port}`, "INFO", "LINK");
          return ok(undefined, `配置已保存，播放代理端口已切换到 ${after.relay_port}`);
        } catch (err) {
          console.warn(`302 中转端口重绑失败：${err.message}`);
          this.recordLog(`302 中转端口重绑失败：${err.message}（新端口 ${after.relay_port} 将在应用重启后生效）`, "WARN", "LINK");
          return ok(undefined, `配置已保存；播放代理端口 ${after.relay_port} 绑定失败（可能被占用），将在应用重启后生效`);
        }
      }
      return ok(undefined, "配置已保存" + ignoredNote);
    } catch (err) {
      console.error(`保存配置失败：${err.message}`);
      return error("保存配置失败");
    }
  }

  // ── 登录 ──
  status() {
    try {
      const client = this._getClient();
      const config = this.store.getConfig();
      const authMode = client.tokens.access_token
        ? "open"
        : client.cookie
          ? "cookie"
          : "none";
      return ok({
        authenticated: Boolean(client.isAuthenticated()),
        auth_mode: authMode,
        client_type: client.clientType,
        login_client_type: config.login_client_type || "",
        user_id: cookieUserIdText(client),
        // M0 观测：事件循环延迟（p50/p99/max，毫秒），只读
        event_loop: this._loopStats(),
        // 第二批：探测型 catch 的计数（只读，不写日志）
        probes: this.probeStats(),
      });
    } catch (err) {
      console.error(`读取登录状态失败：${err.message}`);
      return error("读取登录状态失败");
    }
  }

  async qrcode(payload) {
    try {
      const clientType = String((payload || {}).client_type || "alipaymini");
      const result = await this._getClient().generateQrcode(clientType);
      if (!result.success) {
        return error(result.message || "获取二维码失败");
      }
      const content = String((result.data || {}).code_content || "");
      if (!content) {
        return error("115 未返回二维码内容");
      }
      this.recordLog("已生成 115 扫码登录二维码（等待手机确认）", "INFO", "LINK");
      return ok({
        content,
        client_type: (result.data || {}).client_type || clientType,
      });
    } catch (err) {
      console.error(`获取二维码失败：${err.message}`);
      this.recordLog("获取 115 二维码失败：" + err.message, "WARN", "LINK");
      return error(`获取二维码失败：${err.message}`);
    }
  }

  async checkLogin() {
    try {
      const client = this._getClient();
      const result = await client.checkLogin();
      if (!result.success) {
        return error(result.message || "检查登录状态失败");
      }
      const data = result.data || {};
      if (data.status === 2) {
        if (!this._loginAnnounced) {
          this._loginAnnounced = true;
          this.recordLog(
            "115 登录成功（扫码确认，客户端类型 " + String(client.clientType || clientType || "未知") + "）",
            "INFO", "LINK"
          );
        }
        const config = this.store.getConfig();
        config.tokens = client.exportTokens();
        config.login_client_type = client.clientType;
        if (client.cookie) config.cookie = client.cookie;
        this.store.saveConfig(config);
        this._invalidateBrowseCache();
        this._cloudIndex = null;   // B4：换了账号，旧索引里的媒体/路径都不再可信
        this._checkinToday = null;
      }
      return ok(data);
    } catch (err) {
      // 扫码浮层每 3s 轮询会频繁命中这里（超时/网络抖动属预期中间态）；
      // 同一错误只记一次 WARN，避免刷屏，同时不再「静默」。
      const msg = String(err && err.message || "");
      if (this._loginErrLogged !== msg) {
        this._loginErrLogged = msg;
        this.recordLog("115 登录状态检查失败：" + msg, "WARN", "LINK");
      }
      console.debug(`检查登录状态失败：${msg}`);
      return error("检查登录状态失败");
    }
  }

  logout() {
    try {
      const config = this.store.getConfig();
      config.cookie = "";
      config.tokens = {};
      config.login_client_type = "";
      this.store.saveConfig(config);
      this._client = null;
      this._clientSignature = null;
      this._invalidateBrowseCache();
      this._cloudIndex = null;   // B4：退出登录后云媒体索引立即作废
      this._loginAnnounced = false;
      this.recordLog("已退出 115 登录（本地凭据已清空）", "INFO", "LINK");
      return ok(undefined, "已退出登录");
    } catch (err) {
      console.error(`退出登录失败：${err.message}`);
      return error("退出登录失败");
    }
  }

  // ── 网盘浏览与管理 ──
  async diskList(cid) {
    try {
      const target = String(cid === undefined || cid === null ? "0" : (typeof cid === "object" ? cid.cid || "0" : cid));
      const hit = this._browseCache.get(target);   // 1.6.6：90s TTL
      if (hit && Date.now() - hit.at < BROWSE_CACHE_TTL_MS) this._browseTraceHit = (this._browseTraceHit || 0) + 1;
      else this._browseTraceMiss = (this._browseTraceMiss || 0) + 1;
      const tr = this._strmJob && this._strmJob._trace;
      if (hit && Date.now() - hit.at < BROWSE_CACHE_TTL_MS) {
        if (tr) tr.cacheHits += 1;
        return ok({ cid: target, items: JSON.parse(JSON.stringify(hit.items)) });
      }
      if (tr) tr.cacheMiss += 1;
      const items = [];
      for (const raw of await this._getClient().getDirList(target)) {
        if (!raw || typeof raw !== "object") continue;
        const name = String(U115Client._itemName(raw) || "").trim();
        const itemId = U115Client._itemId(raw);
        if (!name || !itemId) continue;
        const isDir = U115Client._isDirectory(raw);
        items.push({
          id: itemId,
          name,
          is_dir: isDir,
          size: isDir ? 0 : parseInt(U115Client._itemSize(raw) || 0, 10),
          mtime: parseInt(U115Client._itemMtime(raw) || 0, 10),
          pickcode: String(
            raw.pc || raw.pickcode || raw.pick_code || ""
          ),
        });
      }
      items.sort((a, b) => {
        if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
        return a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1;
      });
      this._browseCache.set(target, { items: JSON.parse(JSON.stringify(items)), at: Date.now() });   // 1.6.6
      return ok({ cid: target, items });
    } catch (err) {
      console.error(`列目录失败：${err.message}`);
      return error(`列目录失败：${err.message}`);
    }
  }

  async dirsOnly(cid) {
    try {
      const target = String(cid === undefined || cid === null ? "0" : (typeof cid === "object" ? cid.cid || "0" : cid));
      const result = await this.diskList(target);
      if (!result.success) return result;
      const items = result.data.items
        .filter((item) => item.is_dir)
        .map((item) => ({ name: item.name, cid: item.id }));
      items.sort((a, b) => (a.name.toLowerCase() < b.name.toLowerCase() ? -1 : 1));
      return ok({ cid: target, items });
    } catch (err) {
      console.error(`浏览目录失败：${err.message}`);
      return error(`浏览目录失败：${err.message}`);
    }
  }

  async diskMkdir(payload) {
    const data = payload || {};
    const name = String(data.name || "").trim();
    if (!name) return error("目录名不能为空");
    if (name.includes("/") || name === "." || name === "..") {
      return error("目录名里不能带路径分隔符");
    }
    const parentCid = String(data.cid || "").trim();   // 1.6.6：不再 String(|| "0") 静默落到网盘根
    if (!parentCid) return error("请先选定要新建目录的位置");
    try {
      await this._getClient().createChildDir(parentCid, name);
    } catch (err) {
      this._invalidateBrowseCache();   // 1.6.6：失败也刷（否则"已存在→失败→列表仍旧→再失败"死锁）
      console.error(`新建目录失败：${err.message}`);
      return error(`新建目录失败：${err.message}`);
    }
    this._invalidateBrowseCache();
    return ok(undefined, `已新建目录 ${name}`);
  }

  async diskRename(payload) {
    const data = payload || {};
    const fileId = String(data.file_id || "").trim();
    const name = String(data.name || "").trim();
    if (!fileId) return error("请先选择要重命名的文件");
    if (!name) return error("新名字不能为空");
    try {
      await this._getClient().renameItem(fileId, name);
    } catch (err) {
      this._invalidateBrowseCache();   // 1.6.6：失败也刷（可能与网盘实际状态不一致）
      console.error(`改名失败：${err.message}`);
      return error(`改名失败：${err.message}`);
    }
    this._invalidateBrowseCache();
    // 改名必须同步台账：否则下次同步会把改名后的文件当新文件，
    // 旧的 STRM 没人认领 → 变成孤儿。
    let sync = null;
    try {
      sync = await this._syncCloudRename(fileId, name);
    } catch (err) {
      this.recordLog("改名后同步记录失败：" + ((err && err.message) || err), "WARN", "STRM");
    }
    const extra = sync && sync.updated
      ? `（已同步 ${sync.updated} 条记录，STRM ${sync.renamed} 个已改名）`
      : "";
    return ok(sync || undefined, `已改名为 ${name}${extra}`);
  }

  /**
   * 网盘页改名后，把台账里指向这个网盘文件的记录一起改名：
   *  - strm 台账：name / cloud_path / rel / path（本地 STRM 同步改名 + 内容里的 file_name 重写）
   *  - 上传台账：条目里若存了网盘文件名，一并更新
   * 返回 { updated, renamed, skipped }：updated=改到的记录数，renamed=实际改名的本地文件数。
   */
  async _syncCloudRename(fileId, newName) {
    const targetId = String(fileId || "").trim();
    const nextName = String(newName || "").trim();
    if (!targetId || !nextName) return { updated: 0, renamed: 0, skipped: 0 };

    const records = this._getStrmRecords();
    const hits = [];
    for (const [key, rec] of Object.entries(records)) {
      if (!rec || typeof rec !== "object") continue;
      const recId = String(rec.cloud_fileid || rec.fileid || "");
      if (recId && recId === targetId) hits.push([key, rec]);
    }
    let updated = 0;
    let renamed = 0;
    let skipped = 0;
    const dirty = [];

    for (const [key, rec] of hits) {
      const oldName = String(rec.name || "");
      if (oldName === nextName) { skipped += 1; continue; }
      const oldCloudPath = String(rec.cloud_path || "");
      const cloudDir = String(rec.cloud_dir || "") || (oldCloudPath ? path.posix.dirname(oldCloudPath) : "");
      const newCloudPath = cloudDir ? path.posix.join(cloudDir, nextName) : nextName;

      // rel 是「网盘源根下的相对路径」：只换最后一段
      const oldRel = String(rec.rel || "");
      const newRel = oldRel ? path.posix.join(path.posix.dirname(oldRel), nextName) : nextName;

      // 本地 STRM：同目录 + 按新名字重新算输出名
      const oldPath = String(rec.path || "");
      let newPath = oldPath;
      if (oldPath) {
        const dirLocal = path.dirname(oldPath);
        newPath = path.join(dirLocal, strmOutName(nextName));
      }

      let localNote = "";
      if (oldPath && newPath !== oldPath) {
        try {
          if (fs.existsSync(oldPath)) {
            if (fs.existsSync(newPath)) {
              // 目标已存在：不覆盖，交给后续同步去对账
              localNote = "目标 STRM 已存在，未改名";
            } else {
              fs.renameSync(oldPath, newPath);
              renamed += 1;
            }
          }
          // 内容里的 file_name 换成新名字（sign/pickcode/expires 保持不动）
          const contentPath = fs.existsSync(newPath) ? newPath : (fs.existsSync(oldPath) ? oldPath : "");
          if (contentPath) {
            const raw = fs.readFileSync(contentPath, "utf8");
            const next = raw.replace(/([?&]file_name=)([^&\s]*)/i, (m, head) => head + encodeURIComponent(nextName));
            if (next !== raw) fs.writeFileSync(contentPath, next);
          }
        } catch (err) {
          skipped += 1;
          this.recordLog(
            "改名后更新 STRM 失败：" + path.basename(oldPath) + "（" + ((err && err.message) || err) + "）",
            "WARN", "STRM"
          );
        }
      }

      const next = Object.assign({}, rec, {
        name: nextName,
        cloud_path: newCloudPath,
        cloud_dir: cloudDir,
        rel: newRel,
        path: newPath,
      });
      delete records[key];
      records[`${String(rec.mapping_id || "")}:${newRel}`] = next;
      dirty.push(next);
      updated += 1;
      if (localNote) {
        this.recordLog("改名后" + localNote + "：" + nextName, "WARN", "STRM");
      }
    }

    if (updated) {
      this._saveStrmRecords(records);
      // 反向删除快照 + 查重抑制清单也要跟着改，否则会被当成「旧路径消失」
      for (const rec of dirty) {
        try {
          this._strmDeleteWatcher.updateSnapshotIdentity(String(rec.path || ""), {
            pickcode: rec.pickcode, cloud_path: rec.cloud_path, name: rec.name,
          });
        } catch (err) { this._skipTrace?.("STRM","云端改名","","S_CLOUD_RENAME","快照更新失败，记录不受影响"); /* 快照更新失败不影响台账 */ }
      }
    }

    if (updated) {
      this.recordLog(
        "改名已同步到记录：" + nextName + "（更新 " + updated + " 条，本地 STRM 改名 " + renamed + " 个）",
        "INFO", "STRM"
      );
    }
    return { updated, renamed, skipped };
  }

  /**
   * B4：网盘页人工删了网盘文件 → 按 pickcode 命中台账记录并标记。
   * 台账里只有 pickcode（从来没有 cloud_fileid），所以调用方必须先解析出 pickcode。
   * 标记字段：cloud_deleted_by_user（权威）+ identity_stale/stale_at（兼容旧读法）。
   */
  _markRecordsCloudDeleted(pickcodes) {
    const pcs = new Set((pickcodes || []).map((v) => String(v || "").trim()).filter(Boolean));
    if (!pcs.size) return 0;
    try {
      const records = this._getStrmRecords();
      let changed = 0;
      const now = Math.floor(Date.now() / 1000);
      for (const key of Object.keys(records)) {
        const rec = records[key];
        if (!rec || typeof rec !== "object") continue;
        const pc = String(rec.pickcode || "").trim();
        if (!pc || !pcs.has(pc)) continue;
        if (rec.cloud_deleted_by_user === true) continue;
        rec.cloud_deleted_by_user = true;
        rec.cloud_deleted_at = now;
        rec.identity_stale = true;
        rec.stale_at = now;
        changed += 1;
      }
      if (changed) this._saveStrmRecords(records);
      return changed;
    } catch (err) {
      return 0;
    }
  }

  async diskDelete(payload) {
    const data = payload || {};
    let rawIds = data.file_ids || data.ids;
    if (typeof rawIds === "string" || typeof rawIds === "number") {
      rawIds = [rawIds];
    }
    if (!Array.isArray(rawIds) || !rawIds.length) {
      return error("没有要删的文件");
    }
    const ids = [...new Set(rawIds.map((value) => String(value || "").trim()).filter(Boolean))];
    if (!ids.length) return error("没有要删的文件");
    const client = this._getClient();
    // B4：删除前先把 file_id 解析成 pickcode —— 台账里只存 pickcode，没有 file_id。
    // 解析放在删除前，删完就查不到了。解析失败不影响删除，只是那一条无法标记。
    const pickcodes = [];
    for (const id of ids) {
      try {
        const item = await client.getItemById(id);
        const pc = String((item && (item.pickcode || item.pc)) || "").trim();
        if (pc) pickcodes.push(pc);
      } catch (err) { this._skipTrace?.("REVERSE","云端删除","","S_CLOUD_DELETE_META","删除前读取云端身份失败，跳过该条"); /* 单个解析失败不阻断删除 */ }
    }
    try {
      await client.deleteFile(ids);
    } catch (err) {
      this._invalidateBrowseCache();   // 1.6.6：失败也刷（部分成功/超时都可能不一致）
      console.error(`删除失败：${err.message}`);
      return error(`删除失败：${err.message}`);
    }
    this._invalidateBrowseCache();
    // B3/R9-1/B4：人工删了网盘文件 → 按 pickcode 把台账记录标成「网盘已被用户删除」。
    // 标记之后，这个 .strm 将来消失时不会再被当成「用户删本地」去排队删网盘。
    const stale = this._markRecordsCloudDeleted(pickcodes);
    if (stale > 0) {
      this.recordLog(`网盘页删除 ${ids.length} 项，已把 ${stale} 条记录标为「网盘已由你删除」`, "INFO", "STRM");
    }
    // B2：云媒体索引要同步摘除（内存 + 落盘），否则 TTL 内统计和影子账本仍是旧数
    for (const pickcode of pickcodes) {
      try { this._noteReverseDeletedForIndex({ pickcode }); } catch { /* 索引更新失败不影响删除结果 */ }
    }
    // B4：确认队列的网盘实况缓存（60s）里这些 pickcode 的条目已失效
    if (pickcodes.length) this._confirmCloudCache.clear();
    return ok(undefined, `已删除 ${ids.length} 项`);
  }

  // ── 本地路径授权检查 ──
  browseLocal(query) {
    try {
      const roots = this._accessibleRoots();
      if (!roots.length) {
        return error("没有可访问的本地目录，请先在应用设置里选择本地目录");
      }
      const requested = String((query || {}).path || "");
      const base = roots[0];
      let current = path.resolve(base);
      if (requested) {
        const candidate = path.resolve(base, requested);
        if (candidate === base || candidate.startsWith(base + path.sep)) {
          current = candidate;
        } else {
          return error("目录超出应用可访问根目录");
        }
      }
      let stat;
      try {
        stat = fs.statSync(current);
      } catch {
        return error(`目录不存在或不可读: ${current}`);
      }
      if (!stat.isDirectory()) {
        return error(`不是目录: ${current}`);
      }
      let names = [];
      try {
        names = fs.readdirSync(current);
      } catch {
        /* 保持空 */
      }
      names.sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
      const items = [];
      for (const name of names) {
        if (name.startsWith(".")) continue;
        let st;
        try {
          st = fs.statSync(path.join(current, name));
        } catch {
          continue;
        }
        if (st.isDirectory()) {
          items.push({ name, path: path.relative(base, path.join(current, name)).split(path.sep).join("/") });
        }
      }
      return ok({
        base: String(base),
        current: current === base ? "" : path.relative(base, current).split(path.sep).join("/"),
        items,
      });
    } catch (err) {
      console.error(`浏览本地目录失败：${err.message}`);
      return error(`浏览本地目录失败：${err.message}`);
    }
  }

  // ── 本地路径授权检查 ──
  _accessibleRoots() {
    const raw =
      process.env.TRIM_DATA_ACCESSIBLE_PATHS || process.env.TRIM_DATA_SHARE_PATHS;
    if (!raw) return [];
    const roots = [];
    for (const part of String(raw).split(":")) {
      if (!part.trim()) continue;
      try {
        const root = path.resolve(part.trim());
        if (!roots.includes(root)) roots.push(root);
      } catch {
        /* 忽略不可解析的路径 */
      }
    }
    return roots;
  }

  /** 把配置里的本地路径规范化并检查边界；返回 [path, ""] 或 [null, 错误信息]。 */
  _authorizedLocalPath(value) {
    let candidate;
    try {
      candidate = path.resolve(String(value || ""));
    } catch (err) {
      return [null, `本地路径无效: ${err.message}`];
    }
    if (candidate === "/" || path.parse(candidate).root === candidate) {
      return [null, "不允许使用文件系统根目录作为配对目录"];
    }
    let stat;
    try {
      stat = fs.statSync(candidate);
    } catch {
      return [null, `目录不存在或不可读: ${candidate}`];
    }
    if (!stat.isDirectory()) {
      return [null, `目录不存在或不可读: ${candidate}`];
    }
    const roots = this._accessibleRoots();
    let inRoots = false;
    if (roots.length) {
      for (const root of roots) {
        if (candidate === root || candidate.startsWith(root + path.sep)) {
          inRoots = true; break;
        }
      }
    }
    // TOP6：收紧 ACL——原先「不在白名单则回退 fs.accessSync(R_OK) 就放行」过宽：
    // 应用以 root 运行时几乎任何目录都可读，等于白名单形同虚设。改为默认拒绝，
    // 只认 TRIM_DATA_ACCESSIBLE_PATHS/SHARE_PATHS 静态白名单内的路径。
    if (roots.length && !inRoots) {
      return [null, `目录不在应用可访问范围内（未在 TRIM_DATA_ACCESSIBLE_PATHS 白名单内）: ${candidate}`];
    }
    return [candidate, ""];
  }

  // ── 上传配对管理 ──
  uploadMappings() {
    const config = this.store.getConfig();
    const mappings = JSON.parse(JSON.stringify(config.upload_mappings || []));
    return ok({ mappings });
  }

  saveUploadMapping(payload) {
    const data = payload || {};
    const item = Object.assign({}, data);
    if (!String(item.name || "").trim()) {
      return error("配对名称不能为空");
    }
    const [source, errText] = this._authorizedLocalPath(item.source);
    if (source === null) return error(errText);
    item.source = String(source);
    const target = String(item.target_cid || "").trim();   // 1.6.6：目标目录必填，不再静默写 "0"
    if (!target) return error("请选择 115 目标目录（不允许留空）");
    item.target_cid = target;
    if (item.enabled === undefined) item.enabled = true;
    if (!String(item.id || "").trim()) {
      item.id = `${Math.floor(Date.now() / 1000)}-${Math.abs(hashString(source)) % 100000}`;
    }
    try {
      const config = this.store.getConfig();
      const mappings = (config.upload_mappings || []).filter((m) => m && typeof m === "object");
      const existing = mappings.find(
        (m) => String(m.id || "") === String(item.id || "")
      );
      if (existing) {
        Object.assign(existing, item);
      } else {
        mappings.push(item);
      }
      // 1.6.3：新增/修改上传源同样要过重叠校验 —— 现网 upload_delete_source 可能已开启，
      // 只守 save_config 会让「改配对」绕过硬拦。
      const overlapError = this._uploadDeleteSourceConflict(
        Object.assign({}, config, { upload_mappings: mappings })
      );
      if (overlapError) return error(overlapError);
      this.store.updateConfig({ upload_mappings: mappings });
      this._syncWatcher();   // 常驻化：配对变更后立即对齐监听启停
      // B3：改源目录/改名后，原源目录下的失败项已无归属，按新配对表清理
      this._pruneOrphanUploadFailures(this.store.getConfig());
      return ok({ id: item.id }, "配对已保存");
    } catch (err) {
      console.error(`保存上传配对失败：${err.message}`);
      return error(`保存配对失败：${err.message}`);
    }
  }

  deleteUploadMapping(payload) {
    const mappingId = String((payload || {}).id || "").trim();
    if (!mappingId) return error("请先选择要删除的上传配对");
    try {
      const config = this.store.getConfig();
      const mappings = (config.upload_mappings || []).filter(
        (m) => !(m && typeof m === "object" && String(m.id || "") === mappingId)
      );
      this.store.updateConfig({ upload_mappings: mappings });
      this._syncWatcher();   // 常驻化：删除后若已无可用配对则自动停监听
      // B3：删配对后清理属于它的失败项，否则上传失败清单会一直挂着无归属条目
      const pruned = this._pruneOrphanUploadFailures(this.store.getConfig());
      return ok({ pruned }, pruned > 0 ? `配对已删除，并清理 ${pruned} 条失败记录` : "配对已删除");
    } catch (err) {
      console.error(`删除上传配对失败：${err.message}`);
      return error(`删除配对失败：${err.message}`);
    }
  }

  // ---- 上传失败清单（1.2.1：失败文件可单条重试）----
  _recordUploadFailure(mapping, filePath, errorMessage) {
    try {
      const failures = this.store.getUploadFailures();
      failures[filePath] = {
        name: path.basename(filePath),
        mapping: String(mapping && mapping.name || ""),
        error: String(errorMessage || "").slice(0, 200),
        ts: Date.now(),
      };
      const keys = Object.keys(failures);
      if (keys.length > 200) {
        // 防膨胀：超出上限丢弃最旧的
        const drop = keys.sort((a, b) => failures[a].ts - failures[b].ts).slice(0, keys.length - 200);
        for (const k of drop) delete failures[k];
      }
      this.store.saveUploadFailures(failures);
    } catch (err) {
      console.warn(`记录上传失败清单异常：${err.message}`);
    }
  }

  _clearUploadFailure(filePath) {
    try {
      const failures = this.store.getUploadFailures();
      if (failures && Object.prototype.hasOwnProperty.call(failures, filePath)) {
        delete failures[filePath];
        this.store.saveUploadFailures(failures);
      }
    } catch (err) {
      console.warn(`清理上传失败清单异常：${err.message}`);
    }
  }

  /** B3：失败项靠路径归属配对（记录里的 mapping 只是名字快照，改名会漂）。
   *  配对删除/改源后，路径不再落在任何配对源目录内的条目一并清掉；返回清理条数。 */
  _pruneOrphanUploadFailures(config) {
    try {
      const failures = this.store.getUploadFailures();
      let pruned = 0;
      for (const filePath of Object.keys(failures)) {
        if (this._uploadMappingForPath(filePath, config)) continue;
        delete failures[filePath];
        pruned += 1;
      }
      if (pruned) this.store.saveUploadFailures(failures);
      return pruned;
    } catch (err) {
      console.warn(`清理无归属上传失败项异常：${err.message}`);
      return 0;
    }
  }

  /** 统一分隔符并去掉尾斜杠：NAS 上既有 /，也可能从别的系统带进来 \\ */
  _normLocalPath(p){
    return String(p == null ? "" : p).replace(/\\/g, "/").replace(/\/{2,}/g, "/").replace(/\/+$/, "");
  }

  /** 找这条本地路径属于哪个上传配对：多配对嵌套时取最长的源目录（最具体） */
  _uploadMappingForPath(filePath, config){
    const target = this._normLocalPath(filePath);
    if (!target) return null;
    const list = (config && Array.isArray(config.upload_mappings)) ? config.upload_mappings : [];
    let best = null;
    let bestLen = -1;
    for (const m of list){
      if (!m || typeof m !== "object" || !m.source) continue;
      const src = this._normLocalPath(m.source);
      if (!src) continue;
      if (target === src || target.startsWith(src + "/")){
        if (src.length > bestLen) { best = m; bestLen = src.length; }
      }
    }
    return best;
  }

  // POST 忽略（移除）单条上传失败记录：错误不会永久占着列表
  dismissUploadFailure(payload){
    const data = payload || {};
    const filePath = String(data.filePath || data.path || "").trim();
    if (!filePath) return error("缺少要忽略的文件路径");
    const failures = this.store.getUploadFailures();
    if (!Object.prototype.hasOwnProperty.call(failures, filePath)){
      return error("该文件不在失败清单中（可能已被移除）");
    }
    delete failures[filePath];
    this.store.saveUploadFailures(failures);
    this.recordLog("已忽略上传失败项：" + path.basename(filePath), "INFO", "UPLOAD");
    return ok({ filePath: filePath, remaining: Object.keys(failures).length });
  }

  // GET 上传失败清单
  uploadFailures() {
    const failures = this.store.getUploadFailures();
    const items = Object.keys(failures).map((p) => Object.assign({ path: p }, failures[p]))
      .sort((a, b) => (b.ts || 0) - (a.ts || 0));
    return ok({ count: items.length, items });
  }

  // POST 单文件重试：从失败清单移除 → 重新提交所属配对上传扫描（增量跳过已上传，效果=只重传该文件）
  retryUploadFailure(payload) {
    const data = payload || {};
    const filePath = String(data.filePath || data.path || "").trim();
    if (!filePath) return error("缺少要重试的文件路径");
    const failures = this.store.getUploadFailures();
    if (!Object.prototype.hasOwnProperty.call(failures, filePath)) {
      return error("该文件不在失败清单中（可能已重试成功）");
    }
    const config = this.store.getConfig();
    const mapping = this._uploadMappingForPath(filePath, config);
    if (!mapping){
      const total = (config.upload_mappings || []).filter((m) => m && m.source).length;
      return error("该文件不在任何配对的源目录内（当前 " + total + " 个配对）。可在该行点「忽略」移除此项。");
    }
    delete failures[filePath];
    this.store.saveUploadFailures(failures);
    const mappingId = String(mapping.id || mapping.name || "");
    this._uploadWorker.submit(mappingId);
    this.recordLog(`已重试上传：${path.basename(filePath)}`, "INFO", "UPLOAD");
    return ok({ filePath, mapping: mapping.name }, "已重新提交上传，结果见上传状态");
  }

  uploadStatus() {
    return ok({
      active: this._uploadWorker.active(),
      pending: this._uploadWorker.pending(),
      risk: this._riskStatus(),
      // P1：脏集合与目录状态（只读，界面可显示「待续传」条数）
      dirty: this._uploadDirty.stats(),
    });
  }

  // ── 实时文件监听 ──
  // 监听常驻化（1.2.9）：监听状态由上传配对驱动 —— 只要存在启用且配了源目录的配对，
  // 监听即常开；没有任何可用配对时自动关闭（空闲不轮询）。前端不再暴露开关，
  // watch_enabled 仅作为兼容字段随实际状态同步（旧配置有值不破坏）。
  _hasWatchableMappings(config) {
    config = config || this.store.getConfig();
    return (config.upload_mappings || []).some(
      (m) => m && typeof m === "object" && m.enabled !== false && m.source
    );
  }

  // 保存/删除配对、切换总开关、启动恢复后调用：把 watcher 实际启停对齐到「应否监听」。
  _syncWatcher() {
    try {
      const config = this.store.getConfig();
      const shouldWatch = Boolean(config.enabled) && this._hasWatchableMappings(config);
      let running = this._fileWatcher.status().running;
      if (shouldWatch && !running) {
        try {
          this._fileWatcher.start();
          running = this._fileWatcher.status().running;
          if (running) {
            this.recordLog("检测到上传配对，文件监听已自动开启", "DEBUG", "WATCH");
            this._watchStartRetries = 0;
          } else {
            this._noteWatchStartFailure("start 返回后仍未运行");
          }
        } catch (err) {
          this._noteWatchStartFailure(err && err.message ? err.message : String(err));
        }
      } else if (!shouldWatch && running) {
        this._fileWatcher.stop();
        running = this._fileWatcher.status().running;
        this.recordLog("无可用上传配对，文件监听已自动关闭（空闲不反复检查）", "INFO", "WATCH");
      }
      // 删除/停用配对后清掉对应快照；已启用未建快照的配对保持 starting 直到下一轮扫描
      if (shouldWatch) {
        const activeIds = new Set((config.upload_mappings || [])
          .filter((m) => m && typeof m === "object" && m.enabled !== false && m.source)
          .map((m) => String(m.id || "")));
        if (typeof this._fileWatcher.pruneSnapshots === "function") this._fileWatcher.pruneSnapshots(activeIds);
        if (running) {
          // 配对有增改：立刻补扫一轮，不等 30 秒定时 tick
          setImmediate(() => { try { if (typeof this._fileWatcher._tick === "function") this._fileWatcher._tick().catch(() => {}); } catch { /* 忽略 */ } });
        }
      } else {
        if (typeof this._fileWatcher.pruneSnapshots === "function") this._fileWatcher.pruneSnapshots(new Set());
      }
      // watch_enabled 是兼容字段：写的是「实际运行态」，不是「想不想监听」。
      // 这样界面读到的状态与真实一致，不会出现「显示监听中、其实停着」。
      if (Boolean(config.watch_enabled) !== running) {
        this.store.updateConfig({ watch_enabled: running });
      }
      // 想监听但没跑起来（例如启动时挂载还没就绪）→ 拉起重试定时器。
      if (shouldWatch && !running) this._scheduleWatchRetry();
      else this._clearWatchRetry();
    } catch (err) {
      console.warn(`同步文件监听状态失败：${err.message}`);
    }
  }

  /** 想监听却没跑起来时的重试调度：每 60 秒重试一次，最多 30 次（约 30 分钟）。 */
  _scheduleWatchRetry() {
    if (this._watchRetryTimer) return;
    this._watchStartRetries = Number(this._watchStartRetries) || 0;
    this._watchRetryTimer = setInterval(() => {
      const config = this.store.getConfig();
      const shouldWatch = Boolean(config.enabled) && this._hasWatchableMappings(config);
      if (!shouldWatch) { this._clearWatchRetry(); return; }
      if (this._fileWatcher.status().running) { this._clearWatchRetry(); return; }
      this._watchStartRetries += 1;
      if (this._watchStartRetries > 30) {
        this.recordLog(
          "文件监听仍未恢复（已重试 30 次），请检查上传配对的本地目录是否可访问",
          "ERROR", "WATCH"
        );
        this._clearWatchRetry();
        return;
      }
      try {
        this._fileWatcher.start();
        if (this._fileWatcher.status().running) {
          this.recordLog("文件监听已自动恢复（重试第 " + this._watchStartRetries + " 次）", "INFO", "WATCH");
          this.store.updateConfig({ watch_enabled: true });
          this._clearWatchRetry();
        }
      } catch (err) {
        this._noteWatchStartFailure(err && err.message ? err.message : String(err));
      }
    }, 60000);
    if (typeof this._watchRetryTimer.unref === "function") this._watchRetryTimer.unref();
  }

  _clearWatchRetry() {
    if (this._watchRetryTimer) {
      clearInterval(this._watchRetryTimer);
      this._watchRetryTimer = null;
    }
  }

  _noteWatchStartFailure(reason) {
    this._watchStartRetries = Number(this._watchStartRetries) || 0;
    // 前两次只写 WARN，之后每 5 次一条，避免刷屏
    if (this._watchStartRetries < 2 || this._watchStartRetries % 5 === 0) {
      this.recordLog("文件监听启动失败：" + reason + "（将每 60 秒自动重试）", "WARN", "WATCH");
    }
  }

  // STRM 反向删除：按配置启停/调整轮询定时器（启动恢复与 save_config 共用）。
  _syncStrmDeleteWatcher() {
    try {
      const config = this.store.getConfig();
      const shouldRun = config.strm_reverse_delete === true;
      const status = this._strmDeleteWatcher.status();
      const desiredSeconds = this._strmDeleteWatcher._intervalSeconds(config);
      // P0-0：区分「进程启动」与「用户显式关→开」。后者必须重置基准，
      // 否则关闭期间删掉的 .strm 会在重新开启时被一次性追溯删除。
      const previousFlag = this._strmReverseDeleteLast;
      this._strmReverseDeleteLast = shouldRun;
      if (shouldRun && !status.running) {
        const reason = previousFlag === false ? "enable" : "start";
        // 先重置意图台账（内存状态 + 落盘）；失败则不开启，绝不在旧意图上执行删除。
        try {
          this._intents().resetBaseline(reason);
        } catch (err) {
          console.warn(`[STRM] 删除意图基准重置失败，本次不开启联动删网盘：${err.message}`);
          this.recordLog("删除记录写入失败，联动删网盘未开启（保护网盘）", "ERROR", "STRM");
          return;
        }
        this._strmDeleteWatcher.resetBaseline(reason);
        this._strmDeleteWatcher.start();
        this.recordLog("联动删网盘监听已开启", "DEBUG", "STRM");
      } else if (shouldRun && status.interval_s !== desiredSeconds) {
        // 调整间隔不影响基准：不重置，避免把已排队意图误冻结。
        this._strmDeleteWatcher.stop();
        this._strmDeleteWatcher.start();
        this.recordLog(`STRM 联动删网盘检查间隔已调整为 ${desiredSeconds}s`, "INFO", "STRM");
      } else if (!shouldRun && status.running) {
        this._strmDeleteWatcher.stop();
        this.recordLog("STRM 联动删网盘监听已关闭", "INFO", "STRM");
      } else if (shouldRun && status.running) {
        // 间隔未变但配对增删/改目录：对齐 fs.watch 目标（幂等）。
        this._strmDeleteWatcher.syncWatchTargets();
      }
    } catch (err) {
      console.warn(`同步 STRM 联动删网盘状态失败：${err.message}`);
    } finally {
      // 关闭态需要独立扫描补记删除意图；开启态由 watch/轮询负责，扫描自动停。
      this._syncIntentSweeper();
    }
  }

  // ── 删除意图台账（P0-4 记录 / P0-1 先记后清）──────────────────────
  // 约束：这里绝不调用 115、绝不删除任何本地文件；只读写 <data>/strm_delete_intents.json。

  /** 懒建台账。配置不可读时用默认保留期（90 天 / 500 条）。 */
  _intents() {
    if (this._intentLedger) return this._intentLedger;
    let retentionDays;
    let maxEntries;
    try {
      const config = this.store.getConfig();
      retentionDays = parseInt(config.strm_intent_retention_days, 10);
      maxEntries = 500;   // 已固定：按天数淘汰，条数上限只做兜底
    } catch { /* 配置暂不可读：走模块默认值 */ }
    this._intentLedger = new DeleteIntentLedger({
      dataDir: this.store.dir || this.store._dir || null,
      retentionDays: Number.isFinite(retentionDays) ? retentionDays : undefined,
      maxEntries: Number.isFinite(maxEntries) ? maxEntries : undefined,
    });
    return this._intentLedger;
  }

  /** 记录删除意图：先落盘，成功才返回 true。失败一律返回 false，
   *  调用方必须据此放弃后续清理/删除（P0-1）。 */
  _recordDeleteIntent(filePath, entry, source) {
    const key = String(filePath || "");
    if (!key) return false;
    // 1.7.7：待重建中的路径，自动来源不再落「删除意图」（用户显式确认 tombstone 例外）。
    const autoSource = source !== "tombstone" && source !== "manual";
    if (autoSource && this._isRebuildPending(key) && this._rebuildPendingReason(key) === "dismiss") {
      console.log(`[STRM] 待重建中，不记删除意图：${path.basename(key)}（来源 ${source || "sync"}）`);
      return false;
    }
    try {
      const ledger = this._intents();
      const before = ledger.get(key);
      ledger.record(key, entry || {}, { source: source || "sync" });
      if (!before) {
        this.recordLog(`[联动删网盘] 已记录待删：${path.basename(key)}（来自${deleteSourceLabel(source)}）`, "INFO", "STRM");
      }
      this._dualWriteProjection(key, "deleted", { reason: "删除意图（来自" + deleteSourceLabel(source) + "）", identity: entry || {} });
      return true;
    } catch (err) {
      console.warn(`[STRM] 删除意图记录失败 ${key}：${err.message}`);
      this.recordLog(`删除标记记录失败，已放弃本次清理：${path.basename(key)}`, "ERROR", "STRM");
      return false;
    }
  }

  /** 第一期：把状态同步写进新表。任何异常都吞掉 —— 新表只做观测，不能影响老逻辑。 */
  /* 投影状态功能已移除：保留同名空操作，避免旧调用点崩溃 */
  _dualWriteProjection() {}
  _legacyProjectionState() { return null; }
  _seedProjectionFromLegacy() { return 0; }
  _projectionCompareRun() { return { at: Date.now(), checked: 0, diffs: [], legacy: 0, total: 0 }; }

  _markDeleteIntent(filePath, state, extra) {
    try {
      const ok = this._intents().mark(String(filePath || ""), state, extra || {});
      // 第一期双写：意图终态配对到新状态表
      const mapped = state === "deleted" || state === "absent" ? "deleted"
        : state === "failed" ? "failed"
        : "held";
      this._dualWriteProjection(filePath, mapped, { reason: "删除意图结果：" + String(state || "") });
      if (!ok) {
        console.warn(`[STRM] 删除意图状态未能落盘：${filePath} → ${state}`);
      }
      return ok;
    } catch (err) {
      console.warn(`[STRM] 删除意图状态更新失败 ${filePath}：${err.message}`);
      return false;
    }
  }

  /** 用户把 .strm 放回来了 → 撤销意图，后续可正常重建。 */
  _reviveDeleteIntent(filePath) {
    try {
      const revived = this._intents().revive(String(filePath || ""));
      if (revived) this._dualWriteProjection(filePath, "live", { reason: "文件回来了，撤销" });
      return revived;
    } catch (err) {
      console.warn(`[STRM] 撤销删除意图失败 ${filePath}：${err.message}`);
      return false;
    }
  }

  /** 重建投影是否被一票否决：墓碑（开关开启时）或删除意图（任何状态）任一命中即拦。
   *  四条重建通道（手动同步 / 上传空闲兜底全量 / 单文件即时生成 / 改配置自动同步）共用。 */
  /** B4：自动删除是否真的生效。开关打开但前置条件不满足 → 按关闭处理并告警一次。
   *  前置：反向删除已开、事务记录已开、至少一个启用的 STRM 配对。
   *  即使有人直接改配置文件把开关写成 true，这里也会把它降级成「一律转待确认」。 */
  _autoDeleteEffective() {
    const cfg = this.store.getConfig();
    if (cfg.strm_auto_delete !== true) return { enabled: false, reason: "switch_off" };
    const problems = [];
    if (cfg.strm_reverse_delete !== true) problems.push("联动删网盘未开启");
    // 取消强耦合：自动删除不再要求「事务记录」开关；是否正在重传由判定阶段自己查
    const maps = Array.isArray(cfg.strm_mappings)
      ? cfg.strm_mappings.filter((m) => m && typeof m === "object" && m.enabled !== false)
      : [];
    if (!maps.length) problems.push("没有启用的 STRM 配对");
    if (problems.length) {
      if (!this._autoDeleteWarned) {
        this._autoDeleteWarned = true;
        this.recordLog(
          "自动删除开关已打开，但条件不满足（" + problems.join("、") +
            "），本次运行按关闭处理：这些条目会进「等你决定」列表",
          "WARN", "STRM"
        );
      }
      return { enabled: false, reason: problems.join("、") };
    }
    return { enabled: true, reason: "" };
  }

  /** B4 证据⑤：该身份（pickcode）是否已被别的路径的记录占用。 */
  _pickcodeClaimedByOther(pickcode, filePath) {
    const pc = String(pickcode || "");
    if (!pc) return false;
    try {
      const records = this._getStrmRecords();
      for (const rec of Object.values(records)) {
        if (!rec || typeof rec !== "object") continue;
        if (String(rec.path || "") === String(filePath || "")) continue;
        if (String(rec.pickcode || "") === pc) return true;
      }
    } catch (err) {
      /* 读不到账本按未占用处理，交给其它证据把关 */
    }
    return false;
  }

  /** 被删除意图挡住重建时：记一条能看懂的日志，并把路径放进「待重建」清单（界面给出口）。 */
  _noteProjectionBlocked(filePath, outName) {
    const label = String(outName || path.basename(String(filePath || "")) || "");
    try {
      this._markRebuildPending([filePath], "deleted_intent");
    } catch (err) {
      /* 标记失败不影响主流程 */
    }
    try {
      this.recordLog(
        "该路径有删除记录（删除标记保护），本次不重建 STRM：" + label +
          "；如确认要重建，请在「联动删网盘」卡片下方「待重建」里点「放弃并重建」",
        "WARN", "STRM"
      );
    } catch (err) {
      /* 日志失败不影响主流程 */
    }
  }

  /** 统一入口：应用自己删的 STRM，按来源打标签。
   *  source: upload_delete_source（上传后删源）| dup（查重清理）
   *          | sync_cleanup（同步失效清理）| retransfer（重传换身份）
   *  只做登记：让删除检测（事件 / 轮询）知道「这是自己人干的」，不参与任何删除判定。 */
  _noteSelfDelete(filePath, source) {
    const key = String(filePath || "");
    if (!key) return false;
    const label = {
      upload_delete_source: "上传后删源",
      dup: "查重清理",
      sync_cleanup: "同步清理",
      retransfer: "重传换身份",
    }[String(source || "")] || String(source || "应用自删");
    try {
      this._strmDeleteWatcher.noteSelfUnlink(key);
      this._strmDeleteWatcher.noteSelfCleaned(key);
    } catch (err) { /* 监听器不可用也不影响主流程 */ }
    try {
      this.recordLog("应用自删（" + label + "）：" + path.basename(key), "DEBUG", "STRM");
    } catch (err) { /* 日志失败不影响主流程 */ }
    return true;
  }

  /** 删除没成功时把登记撤掉，避免「其实没删」却留下自删标签。 */
  _clearSelfDelete(filePath) {
    const key = String(filePath || "");
    if (!key) return false;
    try { this._strmDeleteWatcher.clearSelfUnlink(key); } catch (err) { /* 忽略 */ }
    return true;
  }

  _projectionBlocked(filePath) {
    if (!filePath) return false;
    let key;
    try { key = path.resolve(String(filePath)); } catch { return false; }
    // J2：切换后用新状态表判定；回退后继续用老表（墓碑 + 意图台账）
    let switched = false;
    try { switched = this.store.getConfig().strm_projection_authoritative === true; } catch { switched = false; }
    try {
      if (this._strmDeleteWatcher.tombstoneFor(key)) return true;
    } catch { this._skipTrace?.("REVERSE","删除判定","","S_TOMBSTONE_UNREADABLE","墓碑不可读，继续看意图记录"); /* 墓碑不可读：继续看意图台账 */ }
    try {
      if (this._dupSuppressCheck(key)) return true;
    } catch { this._skipTrace?.("REVERSE","删除判定","","S_SUPPRESS_UNREADABLE","排除清单不可读，本次不拦"); /* 抑制清单不可读：不拦 */ }
    try {
      if (this._intents().blocking(key)) return true;
    } catch { this._skipTrace?.("REVERSE","删除判定","","S_INTENT_UNREADABLE","意图记录不可读，按未拦处理"); /* 台账不可读：按未拦处理，避免整批 STRM 静默不生成 */ }
    return false;
  }

  _intentSweepSeconds(config) {
    const raw = 30;   // 已固定：合并进主轮询，不再单独配置
    if (!Number.isFinite(raw)) return 30;
    return Math.min(300, Math.max(10, raw));
  }

  /** 关闭态意图扫描的启停。开启态不跑（watch + 轮询已在记）。 */
  _syncIntentSweeper() {
    try {
      const config = this.store.getConfig();
      const wanted = config.strm_reverse_delete !== true;   // 记录开关已移除：恒开
      const seconds = this._intentSweepSeconds(config);
      if (!wanted) {
        if (this._intentSweepTimer) {
          clearTimeout(this._intentSweepTimer);
          this._intentSweepTimer = null;
        }
        this._intentSweepDelay = 0;
        return;
      }
      if (this._intentSweepTimer && this._intentSweepDelay === seconds) return;
      if (this._intentSweepTimer) clearTimeout(this._intentSweepTimer);
      this._intentSweepDelay = seconds;
      const schedule = (delay) => {
        this._intentSweepTimer = setTimeout(() => {
          this._sweepIntents()
            .catch((err) => console.warn(`[STRM] 删除意图扫描异常：${err.message}`))
            .finally(() => {
              if (this._intentSweepDelay === seconds) schedule(seconds * 1000);
            });
        }, delay);
        if (typeof this._intentSweepTimer.unref === "function") this._intentSweepTimer.unref();
      };
      schedule(Math.min(10000, seconds * 1000));   // 首次 10s 内跑一次
    } catch (err) {
      console.warn(`[STRM] 删除意图扫描定时器同步失败：${err.message}`);
    }
  }

  /** 关闭态扫描：账本里 path 不存在 → 记意图；path 存在且有意图 → 撤销（用户恢复）。
   *  只读账本 + existsSync；不调 115、不删文件、不改 .strm。 */
  async _sweepIntents() {
    if (this._intentSweepBusy) return { scanned: 0, missing: 0, revived: 0 };
    this._intentSweepBusy = true;
    const summary = { scanned: 0, missing: 0, revived: 0 };
    try {
      const config = this.store.getConfig();
      if (config.strm_reverse_delete === true) return summary;
      // 记录开关已移除：恒开，不再有「关闭记录」这条分支
      const ledger = this._intents();
      const records = this._getStrmRecords();
      // 1.6.11（#17）：配对已删除的孤儿记录不再产生删除意图（避免台账被永久污染）
      const knownIds = mappingIdsInConfig(config);
      const limit = 5000;   // 单轮扫描上限：万级账本也按 5k/轮 轮转，避免长时间占线程
      const list = Object.values(records || {}).filter((r) => r && typeof r === "object" && r.path);
      for (const record of list.slice(0, limit)) {
        const full = String(record.path || "").trim();
        if (!full) continue;
        const recMapping = String(record.mapping_id || "");
        if (recMapping && !knownIds.has(recMapping)) continue;
        let exists = false;
        try { exists = fs.existsSync(full); } catch { continue; }  // 读不到 ≠ 不存在
        if (exists) {
          if (ledger.blocking(full) && this._reviveDeleteIntent(full)) summary.revived += 1;
          continue;
        }
        summary.scanned += 1;
        if (ledger.blocking(full)) continue;
        summary.missing += 1;
        this._recordDeleteIntent(full, record, "sweep");
      }
      // 1.6.12（#18）：顺手把"过期、从没执行过、媒体也不在账本"的 pending 转成终态 absent
      const expired = this._expireStalePendingIntents(config, records);
      summary.expired = expired.expired;
      const last = this._intentSweepLastLogged || 0;
      if (summary.missing > 0 && Date.now() - last > 10 * 60 * 1000) {
        this._intentSweepLastLogged = Date.now();
        this.recordLog(
          `删除标记扫描：新增 ${summary.missing} 条（联动删网盘关闭，网盘未改动）`, "INFO", "STRM"
        );
      }
      return summary;
    } finally {
      this._intentSweepBusy = false;
    }
  }

  /** 1.6.12（#18 方案 A，收紧版）：把"从未执行、也不会执行、且已超保留期"的 pending 意图
   *  转成终态 absent（留痕），交给既有裁剪规则在**下一个保留期之后**真正删除。
   *
   *  五条判据（缺一不可）：
   *    ① state === pending
   *    ② attempts === 0                    —— 试过但失败的，留着（有诊断价值）
   *    ③ armed !== true                    —— 真要执行的，哪怕超期也不动
   *    ④ 该路径**已不在 strm_records 里**  —— 媒体不在账本，这条意图挡不住任何重建；
   *                                           媒体还在账本 = 未来可能重建 → 必须保留（关键护栏）
   *    ⑤ recorded_at < now - strm_intent_retention_days（**读配置**，用户改了就跟着变）
   *
   *  为什么"转 absent"而不是直接删（一个动作解决三件事）：
   *    · blocking() 与状态无关 → 转终态**仍然拦住重建**，不会出现方案 B 的批量复活；
   *    · 终态条目可被 strm_intent_max_entries 溢出淘汰（pending 永远不行）→ 台账终于有界；
   *    · mark() 会置 outcome_at=now，还要再过一整个保留期才被删 → 证据实际保留 ≈ 2×retention。
   *
   *  落盘时把原 state/attempts 记进 expired_from_*，审计能看出"这是降级的，不是网盘真的不存在"。
   *  淘汰时逐条留日志（路径 + 存在天数），不静默。 */
  _expireStalePendingIntents(config, records) {
    const out = { expired: 0, sample: [] };
    try {
      const days = Math.max(1, parseInt(config && config.strm_intent_retention_days, 10) || 90);
      const cutoff = Date.now() - days * 86400000;
      const ledger = this._intents();
      const recorded = new Set();
      for (const rec of Object.values(records || {})) {
        const p = rec && typeof rec === "object" ? String(rec.path || "").trim() : "";
        if (!p) continue;
        try { recorded.add(path.resolve(p)); } catch { /* 忽略非法路径 */ }
      }
      for (const entry of ledger.list({ state: "pending" })) {
        const key = String((entry && entry.path) || "");
        if (!key) continue;
        if ((parseInt(entry.attempts, 10) || 0) > 0) continue;   // ② 试过但失败 → 保留
        if (entry.armed === true) continue;                      // ③ 真要执行 → 不动
        const at = parseInt(entry.recorded_at, 10) || 0;
        if (!at || at >= cutoff) continue;                       // ⑤ 未超保留期
        let resolved;
        try { resolved = path.resolve(key); } catch { resolved = key; }
        if (recorded.has(resolved)) continue;                    // ④ 媒体仍在账本 → 保留
        const ageDays = Math.floor((Date.now() - at) / 86400000);
        if (!this._markDeleteIntent(key, "absent", {
          reason: "expired_pending",
          expired_from_state: entry.state,
          expired_from_attempts: parseInt(entry.attempts, 10) || 0,
        })) continue;
        out.expired += 1;
        if (out.sample.length < 20) out.sample.push({ path: key, days: ageDays });
      }
      if (out.expired > 0) {
        console.log(`[STRM] 过期删除意图转终态 ${out.expired} 条（>${days} 天、从未执行、媒体已不在记录）`);
        for (const item of out.sample) console.log(`[STRM]   过期意图：${item.path}（存在 ${item.days} 天）`);
        this.recordLog(
          `过期删除标记转结束 ${out.expired} 条（保留期 ${days} 天；未执行且媒体已不在记录）`,
          "INFO", "STRM"
        );
      }
    } catch (err) {
      console.warn(`[STRM] 过期意图清理失败（不影响本轮扫描）：${err.message}`);
    }
    return out;
  }

  /** 1.6.12：当前满足"可过期"条件的 pending 条数（只读，不改台账）。 */
  _countExpirablePending(ledger) {
    try {
      const config = this.store.getConfig();
      const days = Math.max(1, parseInt(config && config.strm_intent_retention_days, 10) || 90);
      const cutoff = Date.now() - days * 86400000;
      const recorded = new Set();
      for (const rec of Object.values(this._getStrmRecords() || {})) {
        const p = rec && typeof rec === "object" ? String(rec.path || "").trim() : "";
        if (!p) continue;
        try { recorded.add(path.resolve(p)); } catch { /* 忽略 */ }
      }
      let n = 0;
      for (const entry of ledger.list({ state: "pending" })) {
        if ((parseInt(entry.attempts, 10) || 0) > 0) continue;
        if (entry.armed === true) continue;
        const at = parseInt(entry.recorded_at, 10) || 0;
        if (!at || at >= cutoff) continue;
        let resolved;
        try { resolved = path.resolve(String(entry.path || "")); } catch { resolved = String(entry.path || ""); }
        if (recorded.has(resolved)) continue;
        n += 1;
      }
      return n;
    } catch {
      return 0;
    }
  }

  /** P0-5：把「解析失败（unresolved）」的意图与磁盘对齐。
   *  文件又出现 → 撤销意图（用户把 .strm 放回来了，不该继续拦着重建）。
   *  只处理 state=unresolved 且最多 50 条：正常删除意图（pending/deleted/absent/failed）
   *  不受影响，避免把用户的真实删除意图误撤销。 */
  _reviveResolveFailedIfRestored() {
    let entries;
    try {
      entries = this._intents().list({ state: "unresolved", limit: 50 });
    } catch { return 0; }
    if (!Array.isArray(entries) || !entries.length) return 0;
    let revived = 0;
    for (const entry of entries) {
      const filePath = String((entry && entry.path) || "").trim();
      if (!filePath) continue;
      let exists = false;
      try { exists = fs.existsSync(filePath); } catch { exists = false; }
      if (!exists) continue;
      if (this._reviveDeleteIntent(filePath)) revived += 1;
    }
    if (revived > 0) {
      this.recordLog(`解析失败的播放链接已恢复，撤销删除标记 ${revived} 条`, "INFO", "STRM");
    }
    return revived;
  }

  /** 只读状态：意图台账计数（供 /strm/delete/status 附带，不改前端结构）。 */
  _intentStatus() {
    try {
      const stats = this._intents().stats();
      return {
        enabled: true,
        total: stats.total,
        by_state: stats.by_state,
        retention_days: stats.retention_days,
        max_entries: stats.max_entries,
        baseline_at: stats.baseline_at,
        load_error: stats.load_error,
        write_error: stats.write_error,
        // P0-5：解析失败单独可见（不进 by_state，避免把「不知道删哪个」混进执行态计数）
        resolve_failures: this._resolveFailureStatus(),
      };
    } catch (err) {
      return { enabled: false, error: String(err.message || err) };
    }
  }

  /** P0-5：记录一次「网盘坐标解析失败」。
   *  这是 1.5.0 的静默点：解析不出坐标只打一条 WARN 就跳过，导致
   *  「墓碑空 + 网盘没删 + .strm 又被同步建回来」三现象同时出现且无从查询。
   *  现在：① 结构化日志（进日志页签，scope=STRM）；② 去重计数（同路径同原因只记一次，
   *  occurrences 累加，避免每 10 秒一轮把日志刷满）；③ 状态可查（strm_delete_status.intents.resolve_failures）。
   *  注意：本方法只观测，不改任何判定；「阻止重建」由调用方同时写删除意图实现。 */
  _noteResolveFailure(filePath, reason, detail, source) {
    try {
      const key = String(filePath || "").trim() || "(空路径)";
      const byReason = String(reason || "unknown");
      const bucket = this._resolveFailures;
      const now = Date.now();
      const existing = bucket.seen.get(key);
      if (existing && existing.reason === byReason) {
        existing.occurrences += 1;
        existing.last_at = now;
        bucket.last_at = now;
        return existing;
      }
      const item = {
        path: key,
        name: path.basename(key),
        reason: byReason,
        source: String(source || "unknown"),
        detail: String((detail && (detail.last_error || detail.detail || detail.message)) || "").slice(0, 200),
        first_at: now,
        last_at: now,
        occurrences: 1,
      };
      bucket.seen.set(key, item);
      bucket.total += 1;
      bucket.by_reason[byReason] = (bucket.by_reason[byReason] || 0) + 1;
      bucket.last_at = now;
      bucket.recent.unshift(item);
      if (bucket.recent.length > 20) bucket.recent.length = 20;
      this.recordLog(
        `网盘坐标解析失败（${byReason}）：${item.name}，已阻止 .strm 重建` +
          `${item.detail ? `；${item.detail}` : ""}`,
        "WARN",
        "STRM"
      );
      return item;
    } catch (err) {
      console.warn(`[STRM] 解析失败观测记录异常（不影响主流程）：${err.message}`);
      return null;
    }
  }

  /** P0-5：解析失败的只读快照（供状态接口与测试断言）。 */
  _resolveFailureStatus() {
    const bucket = this._resolveFailures;
    return {
      total: bucket.total,
      by_reason: Object.assign({}, bucket.by_reason),
      last_at: bucket.last_at,
      recent: bucket.recent.map((item) => ({
        path: item.path,
        name: item.name,
        reason: item.reason,
        source: item.source,
        detail: item.detail,
        first_at: item.first_at,
        last_at: item.last_at,
        occurrences: item.occurrences,
      })),
    };
  }


  // ── P0 影子账本（1.6.0）：只读观测 ─────────────────────────────────
  // 设计约束（见 generated/115pan-refactor-design.md §5-P0）：
  //   1) 只读：不写 config/既有账本、不调 115、不删任何文件；
  //   2) 关闭后不执行任何逻辑、不写任何文件，行为与 1.5.0 完全一致；
  //   3) 任何异常只记 WARN，绝不冒泡影响主流程。
  _shadowEnabled(config) {
    const cfg = config || this.store.getConfig();
    return cfg.strm_shadow_ledger !== false;
  }

  _shadowIntervalMs(config) {
    const cfg = config || this.store.getConfig();
    const seconds = parseInt(cfg.strm_shadow_interval_seconds, 10);
    if (!Number.isFinite(seconds)) return 3600 * 1000;
    if (seconds <= 0) return 0;            // 0 = 仅启动跑一次
    return Math.max(60, seconds) * 1000;   // 下限 60s，避免频繁读账本
  }

  /** 网盘实况索引（2026-12-12）：全树扫描 + 断点续扫 + 缓存。
   *  115 Open API 有访问上限（一次扫几百个目录会被限流），所以按「每轮少量目录」推进，
   *  进度落盘，下一轮接着扫；扫完一轮后结果缓存 TTL（默认 30 分钟）。
   *  只有完整扫过一轮的索引才用于「陈旧记录排除」，避免半截结果误判。 */
  async _cloudMediaIndex(force) {
    const cfg = this.store.getConfig();
    const ttlMs = (() => {
      const v = parseInt(cfg.strm_cloud_index_ttl_seconds, 10);
      return Number.isFinite(v) && v > 0 ? Math.max(60, v) * 1000 : 30 * 60 * 1000;
    })();
    const budget = (() => {
      const v = parseInt(cfg.strm_cloud_index_dirs_per_run, 10);
      return Number.isFinite(v) && v > 0 ? Math.min(200, Math.max(5, v)) : 120;
    })();
    const now = Date.now();
    if (!force && this._cloudIndex && this._cloudIndex.complete && now - this._cloudIndex.at < ttlMs) {
      return this._cloudIndex;
    }

    const statePath = require("path").join(this.store._dir || "", "cloud_index_state.json");
    let state = null;
    try { state = JSON.parse(require("fs").readFileSync(statePath, "utf8")); } catch (e) { state = null; }
    const maps = (cfg.strm_mappings || []).filter((m) => m && m.enabled !== false);
    const rootKey = maps.map((m) => String(m.source_cid || "")).join(",");
    // 旧的「扫了 1 个目录就 complete」状态不可信：没有文件且目录数过少时重扫
    const bogus = state && state.complete === true && (Number(state.dirs) <= 1 || !Array.isArray(state.files) || state.files.length === 0);
    const staleComplete = state && state.complete === true && ((now - Number(state.started_at || state.at || 0)) > ttlMs || force === true);
    // 状态缺失 / 根变化 / 伪造完成 / 旧完成态过期 / 显式 force 重建 → 丢弃旧状态重头扫
    if (!state || state.root_key !== rootKey || bogus || staleComplete) {
      state = {
        root_key: rootKey,
        started_at: now,
        queue: maps.map((m) => ({
          cid: String(m.source_cid || ""),
          path: String(m.source_name || m.source_path || "").replace(/\/+$/, ""),
          tries: 0,
        })),
        seen_cids: [],
        picks: [],
        paths: [],
        files: [],
        dirs: 0,
        errors: 0,
        complete: false,
      };
    }

    const client = this._getClient();
    // 配置里的 source_cid 可能是旧 id（父目录已不存在）：按路径名从根解析一次
    const resolveByPath = async (p) => {
      const segs = String(p || "").split("/").filter(Boolean);
      let cid = "0";
      for (const name of segs) {
        let list = [];
        try { list = await client.getDirList(cid); } catch (e) { return ""; }
        const hit = (list || []).find((it) => String(it.fc || "") === "0" && String(it.fn || "") === name);
        if (!hit) return "";
        cid = String(hit.fid || "");
      }
      return cid;
    };
    for (const job of state.queue.slice()) {
      if (!job.cid && job.path) job.cid = await resolveByPath(job.path);
    }
    const seen = new Set(state.seen_cids);
    const picks = new Set(state.picks);
    const paths = new Set(state.paths);
    const files = state.files || [];
    let processed = 0;
    while (state.queue.length && processed < budget) {
      const job = state.queue.shift();
      const cid = String(job.cid || "");
      if (!cid || seen.has(cid)) continue;
      seen.add(cid);
      state.dirs += 1;
      processed += 1;
      let items = [];
      try {
        items = await client.getDirList(cid);
      } catch (e) {
        state.errors += 1;
        // 失败不能当扫完：重排队（最多 3 次），下次接着试
        if (Number(job.tries || 0) < 3) {
          state.queue.push({ cid, path: job.path, tries: Number(job.tries || 0) + 1 });
        }
        continue;
      }
      for (const it of items || []) {
        const nm = String(it.fn || "");
        const isDir = String(it.fc || "") === "0";
        const fid = String(it.fid || "");
        if (isDir) {
          if (!seen.has(fid)) state.queue.push({ cid: fid, path: String(job.path || "") + "/" + nm });
          continue;
        }
        const ext = (nm.match(/\.[^.]+$/) || [""])[0].toLowerCase();
        if (!/\.(mp4|mkv|ts|iso|rmvb|avi|mov|mpeg|mpg|wmv|3gp|asf|m4v|flv|m2ts|tp|f4v)$/i.test(ext)) continue;
        const p = String(job.path || "") + "/" + nm;
        const pc = String(it.pc || "").toLowerCase();
        if (pc) picks.add(pc);
        paths.add(p.toLowerCase());
        files.push({ name: nm, path: p, size: Number(it.fs || 0), mtime: Number(it.upt || 0), pickcode: pc });
      }
      if (processed < budget) await new Promise((r) => setTimeout(r, 250)); // 轻微限速，避开访问上限
    }

    const complete = state.queue.length === 0;
    state.seen_cids = Array.from(seen);
    state.picks = Array.from(picks);
    state.paths = Array.from(paths);
    state.files = files;
    state.complete = complete;
    try {
      require("fs").mkdirSync(require("path").dirname(statePath), { recursive: true });
      require("fs").writeFileSync(statePath + ".tmp", JSON.stringify(state));
      require("fs").renameSync(statePath + ".tmp", statePath);
    } catch (e) { this._probe?.("index_progress_save"); /* 进度落盘失败：下一轮从头来，不影响结果正确性 */ }

    const index = {
      at: now,
      picks,
      paths,
      files,
      dirs: state.dirs,
      errors: state.errors,
      complete,
      remaining: state.queue.length,
    };
    // 只有完整索引才替换缓存用于判定；半截索引只用于进度展示
    if (complete) this._cloudIndex = index;
    if (complete) {
      this.recordLog(
        `网盘媒体索引已扫完：网盘上共 ${files.length} 个媒体、扫了 ${state.dirs} 个目录，缓存 ${Math.round(ttlMs / 60000)} 分钟`,
        "INFO", "SYSTEM"
      );
    }
    return complete ? index : (this._cloudIndex && this._cloudIndex.complete ? this._cloudIndex : Object.assign({}, index, { ready: false }));
  }

  async _runShadowOnce(forceIndex) {
    if (this._shadowBusy) return this._shadowLastReport;
    this._shadowBusy = true;
    try {
      const config = this.store.getConfig();
      if (!this._shadowEnabled(config)) return null;
      const cloudIndex = await this._cloudMediaIndex(forceIndex === true);
      const report = runShadow({
        store: this.store,
        config,
        parseCoords: parseStrmCoordinates,
        // 2026-12-12 口径：只统计媒体（排除 sidecar），媒体按「同名 .strm 是否存在」判
        mediaExtensions: config.upload_media_extensions,
        strmRoots: (Array.isArray(config.strm_mappings) ? config.strm_mappings : [])
          .filter((m) => m && m.enabled !== false)
          .map((m) => String(m.target_dir || ""))
          .filter(Boolean),
        // 2026-12-12：网盘侧以实况为准（带缓存），陈旧记录自动排除
        cloudIndex: {
          picks: cloudIndex.picks,
          paths: cloudIndex.paths,
          // P0-2：只有完整扫完的索引才算「实况就绪」，半截/空索引退回旧口径，避免误排除
          ready: cloudIndex.complete === true,
          complete: cloudIndex.complete,
          at: cloudIndex.at,
          files: cloudIndex.files,
        },
      });
      this._shadowLastReport = report;
      this._shadowLastAt = Date.now();
      if (report.written === false) {
        console.warn(`[SHADOW] 同步记录报告写入失败：${report.write_error || "unknown"}`);
      } else {
        this.recordLog(formatReportLine(report), "INFO", "SYSTEM", "SHADOW_REPORT");
      }
      return report;
    } catch (err) {
      console.warn(`[SHADOW] 同步记录观测失败（不影响主流程）：${err.message}`);
      return null;
    } finally {
      this._shadowBusy = false;
    }
  }

  /** 对外：手动触发一次对比（返回最新结果）。 */
  strmStateCompare() {
    try {
      return ok(this._projectionCompareRun());
    } catch (err) {
      return error("对比失败：" + err.message);
    }
  }

  /** J2：新旧状态表对比。启动 60 秒后跑一次，之后每 12 小时一次。 */
  _syncProjectionCompare() {
    try {
      clearTimeout(this._projectionCompareTimer);
      this._projectionCompareTimer = setTimeout(() => {
        try { this._projectionCompareRun(); } catch (err) { /* 对比失败不影响主流程 */ }
        this._projectionCompareTimer = setInterval(() => {
          try { this._projectionCompareRun(); } catch (err) { /* 同上 */ }
        }, 12 * 3600 * 1000);
        if (this._projectionCompareTimer.unref) this._projectionCompareTimer.unref();
      }, 60 * 1000);
      if (this._projectionCompareTimer.unref) this._projectionCompareTimer.unref();
    } catch (err) { /* 不阻塞启动 */ }
  }

  /** J2：切到新状态表（必须先满足判据）。 */
  strmStateSwitch() {
    let data = null;
    try { data = this._projectionCompareRun(); } catch (err) { return error("切换前对比失败：" + err.message); }
    if (!data.ready_to_switch) {
      const why = !data.compared_recently
        ? "最近 24 小时没有比对"
        : (Number(data.checked || 0) < 100
          ? "样本只有 " + Number(data.checked || 0) + " 条（至少要 100 条）"
          : data.zero_diff_days + " 天零差异（要满 7 天）");
      return error("还不能切换：" + why);
    }
    this.store.updateConfig({ strm_projection_authoritative: true });
    this.recordLog("已切换到新状态表（可随时回退）", "WARN", "STRM");
    return ok({ switched: true }, "已切换到新状态表");
  }

  /** J2：回退到老状态表。 */
  strmStateRollback() {
    this.store.updateConfig({ strm_projection_authoritative: false });
    this.recordLog("已回退到老状态表", "WARN", "STRM");
    return ok({ switched: false }, "已回退到老状态表");
  }

  /** 按配置启停影子账本定时器（启动恢复与 save_config 共用）。幂等。 */
  _syncShadowLedger() {
    try {
      clearTimeout(this._shadowTimer);
      this._shadowTimer = null;
      const config = this.store.getConfig();
      if (!this._shadowEnabled(config)) {
        if (this._shadowWasRunning) {
          // SHADOW 已并入 SYSTEM（设计 §2.2）；SHADOW_DISABLED 不在 29 个 event 内，按 SYSTEM_CONSOLE 记录。
          this.recordLog("同步记录已关闭（只读观测停止，行为与 1.5.0 一致）", "INFO", "SYSTEM");
        }
        this._shadowWasRunning = false;
        return;
      }
      this._shadowWasRunning = true;
      const intervalMs = this._shadowIntervalMs(config);
      this._shadowIndexCatchupRounds = 0;   // 重新排定时器时重置索引补扫计数，保证幂等
      // 首次延迟 8s：避开启动高峰（配对恢复 / 监听建立 / 302 绑定）。
      const firstDelay = this._shadowFirstRunDone ? 0 : 8000;
      const tick = async () => {
        try {
          if (!this._shadowEnabled()) return;  // 运行中被关闭：不再继续
          await this._runShadowOnce();
        } catch (err) {
          // _runShadowOnce 内部已兜底，这里再兜一层，保证定时器链不中断
          console.warn(`[SHADOW] 定时观测异常：${err.message}`);
        }
        if (intervalMs > 0) {
          this._shadowTimer = setTimeout(tick, intervalMs);
          if (this._shadowTimer.unref) this._shadowTimer.unref();
          return;
        }
        // P0-1：intervalMs=0（仅启动跑一次）时索引仍只扫一轮就停，324 个目录要 3 轮以上才能扫完。
        // 这里只在索引未扫完时按短延迟继续推进，扫完/到上限即停，不破坏「不做周期性观测」的语义。
        const indexDone = this._cloudIndex && this._cloudIndex.complete === true;
        const rounds = Number(this._shadowIndexCatchupRounds) || 0;
        if (indexDone || rounds >= SHADOW_INDEX_CATCHUP_MAX_ROUNDS) {
          this._shadowIndexCatchupRounds = 0;
          return;
        }
        this._shadowIndexCatchupRounds = rounds + 1;
        this._shadowTimer = setTimeout(tick, SHADOW_INDEX_CATCHUP_DELAY_MS);
        if (this._shadowTimer.unref) this._shadowTimer.unref();
      };
      this._shadowTimer = setTimeout(() => {
        this._shadowFirstRunDone = true;
        tick();
      }, firstDelay);
      if (this._shadowTimer.unref) this._shadowTimer.unref();
    } catch (err) {
      console.warn(`同步记录状态失败：${err.message}`);
    }
  }

  /** 只读接口：返回最近一次观测报告（无缓存时现算一次，不触网盘）。 */
  shadowReport() {
    try {
      const config = this.store.getConfig();
      if (!this._shadowEnabled(config)) {
        return ok({ enabled: false, mode: "shadow_readonly", note: "同步记录已关闭（strm_shadow_ledger=false）" });
      }
      const report = this._shadowLastReport;
      if (!report) {
        // 首次请求：后台现算（要扫网盘实况），本次先返回 pending，不阻塞接口
        void this._runShadowOnce();
        return ok({ enabled: true, pending: true, mode: "shadow_readonly", note: "首次检查需要扫一遍网盘，稍后刷新查看" });
      }
      return ok(Object.assign({ enabled: true }, report));
    } catch (err) {
      return error(`读取同步记录失败：${err.message}`);
    }
  }

  /** 手动刷新一次观测（只读派生 + 写自有报告文件，无网盘调用）。 */
  async shadowRebuild() {
    try {
      if (!this._shadowEnabled()) return error("影子比对功能已关闭，请先在设置里打开");
      const report = await this._runShadowOnce(false);
      if (!report) return error("同步记录观测失败，详见运行日志");
      return ok(Object.assign({ enabled: true }, report), "同步记录已刷新（只读，不影响任何行为）");
    } catch (err) {
      return error(`刷新同步记录失败：${err.message}`);
    }
  }

  watcherStart(payload) {
    try {
      const config = this.store.getConfig();
      // 总开关由运行设置唯一权威；不再隐式开启（2026-09-18）。
      if (!config.enabled) {
        return error("应用未启用，请在应用设置 → 运行设置开启「启用」后再启动监听");
      }
      const mappings = (config.upload_mappings || []).filter(
        (m) => m && typeof m === "object" && m.enabled !== false && m.source
      );
      if (!mappings.length) {
        return error("没有已启用、并且填了本地目录的配对");
      }
      this.store.updateConfig({ watch_enabled: true });
      this._fileWatcher.start();
      const status = this._fileWatcher.status();
      this.recordLog(`文件监听已启动（${status.mappings.length} 个配对）`, "INFO", "WATCH");
      return ok({ mappings: status.mappings.length }, "文件监听已启动，新增文件将自动上传");
    } catch (err) {
      console.error(`启动文件监听失败：${err.message}`);
      return error(`启动文件监听失败：${err.message}`);
    }
  }

  watcherStop() {
    try {
      this.store.updateConfig({ watch_enabled: false });
      this._fileWatcher.stop();
      this.recordLog("文件监听已停止", "INFO", "WATCH");
      return ok(undefined, "文件监听已停止");
    } catch (err) {
      console.error(`停止文件监听失败：${err.message}`);
      return error(`停止文件监听失败：${err.message}`);
    }
  }

  /** 反向删除成功后，立刻把刚删的媒体从云媒体索引（内存+落盘）摘掉，避免统计继续显示旧值。 */
  /** 强制全量重建云媒体索引：丢弃旧状态、分批跑完（最多 40 批）。 */
  async cloudIndexRebuildAll() {
    try { this._cloudIndex = null; } catch { /* 忽略 */ }
    let last = null;
    for (let i = 0; i < 40; i += 1) {
      last = await this._cloudMediaIndex(i === 0);
      if (last && last.complete) break;
    }
    const files = last && Array.isArray(last.files) ? last.files.length : 0;
    this.recordLog(`云媒体索引已全量重建：${files} 个媒体`, "INFO", "SYNC");
    return ok({ files, complete: !!(last && last.complete), at: last && last.at });
  }

  _noteReverseDeletedForIndex(tombstone) {
    const pickcode = String((tombstone && tombstone.pickcode) || "");
    const cloudPath = String((tombstone && tombstone.cloud_path) || "");
    if (!pickcode && !cloudPath) return;
    const hit = (f) => (pickcode && f && f.pickcode === pickcode) || (cloudPath && f && f.path === cloudPath);
    try {
      if (this._cloudIndex && Array.isArray(this._cloudIndex.files)) {
        const before = this._cloudIndex.files.length;
        this._cloudIndex.files = this._cloudIndex.files.filter((f) => !hit(f));
        // picks/paths 在 _cloudMediaIndex 里是 Set：对 Set 用 delete obj[key] 只删对象属性，
        // 不会移除成员（P1-9）。Set 走 .delete()，非 Set（旧结构/数组）按数组过滤。
        if (pickcode) {
          if (this._cloudIndex.picks instanceof Set) this._cloudIndex.picks.delete(pickcode);
          else if (Array.isArray(this._cloudIndex.picks)) this._cloudIndex.picks = this._cloudIndex.picks.filter((x) => String(x) !== pickcode);
        }
        if (cloudPath) {
          if (this._cloudIndex.paths instanceof Set) this._cloudIndex.paths.delete(cloudPath);
          else if (Array.isArray(this._cloudIndex.paths)) this._cloudIndex.paths = this._cloudIndex.paths.filter((x) => String(x) !== cloudPath);
        }
        this._cloudIndex.at = Date.now();
        const removed = before - this._cloudIndex.files.length;
        if (removed > 0) this.recordLog(`云媒体索引已就地更新：移除 ${removed} 条（${cloudPath || pickcode}）`, "DEBUG", "SYNC");
      }
    } catch (err) { /* 忽略 */ }
    try {
      const fs = require("node:fs");
      const pth = require("node:path");
      const file = pth.join(this.store._dir || this.store.dir || "", "cloud_index_state.json");
      if (!fs.existsSync(file)) return;
      const st = JSON.parse(fs.readFileSync(file, "utf8"));
      if (st && Array.isArray(st.files)) {
        st.files = st.files.filter((f) => !hit(f));
        // 落盘的 picks/paths 是数组：delete arr[key] 只会留空洞（undefined），
        // 必须用 filter 真正移除（P1-9）。
        if (pickcode && Array.isArray(st.picks)) st.picks = st.picks.filter((p) => String(p) !== pickcode);
        if (cloudPath && Array.isArray(st.paths)) st.paths = st.paths.filter((p) => String(p) !== cloudPath);
        st.at = Date.now();
        const tmp = file + ".tmp";
        fs.writeFileSync(tmp, JSON.stringify(st));
        fs.renameSync(tmp, file);
      }
    } catch (err) { /* 落盘失败下一轮全量扫描会校正 */ }
  }

  _scheduleEmptyDirPrune(strmPath) {
    const cfg = this.store.getConfig() || {};
    const roots = (cfg.strm_mappings || []).filter((m) => m && m.target_dir).map((m) => m.target_dir);
    const pth = require("node:path");
    const root = roots.find((r) => { try { const rel = pth.relative(r, strmPath); return rel && !rel.startsWith("..") && !pth.isAbsolute(rel); } catch { return false; } });
    if (!root) return;
    const forbidden = [
      this.store.dir, pth.join(this.store.dir, ".."),
      ...roots,
      ...(cfg.upload_mappings || []).map((m) => m && m.source).filter(Boolean),
    ];
    const { pruneEmptyDirs } = require("./empty-dir-prune");
    pruneEmptyDirs(strmPath, {
      root, forbidden,
      logger: (lvl, msg) => this.recordLog(msg, lvl === "WARN" ? "WARN" : "INFO", "STRM"),
      ledger: (dir) => { try { fs.appendFileSync(pth.join(this.store.dir, "strm_pruned_dirs.ndjson"), JSON.stringify({ at: new Date().toISOString(), dir, by: strmPath }) + "\n"); } catch { /* 台账写失败忽略 */ } },
    }).catch(() => {});
  }





  watcherStatus() {
    try {
      const config = this.store.getConfig();
      // 常驻化后：running 反映 watcher 真实运行态；enabled 保留兼容字段（watch_enabled）。
      const running = this._fileWatcher.status().running;
      return ok({
        // enabled 与 running 同源：界面只可能看到真实状态，不会「显示监听中其实停着」
        enabled: running,
        running,
        wanted: Boolean(config.enabled) && this._hasWatchableMappings(config),
        has_mappings: this._hasWatchableMappings(config),
        watch: this._fileWatcher.status(),
        risk: this._riskStatus(),
      });
    } catch (err) {
      console.error(`读取文件监听状态失败：${err.message}`);
      return error(`读取文件监听状态失败：${err.message}`);
    }
  }

  // 协作取消：上传任务只响应安全检查点，不强杀正在执行的请求
  taskCancel(payload) {
    const kind = String((payload || {}).kind || "").trim();
    if (kind && kind !== "upload") {
      return error("这类任务不能取消");
    }
    const wasRunning = this._uploadWorker.cancel();
    const pending = this._uploadWorker.pending();
    if (!wasRunning) {
      return ok(
        { cancelled: false, active: false, pending },
        "当前没有正在执行的上传任务（队列已保留，如有）"
      );
    }
    return ok(
      { cancelled: true, active: this._uploadWorker.active(), pending },
      "已请求当前上传任务在下一个安全检查点停止（其余队列保留）"
    );
  }

  uploadSweep(payload) {
    try {
      const config = this.store.getConfig();
      // 总开关由运行设置唯一权威；不再隐式开启（2026-09-18）。
      if (!config.enabled) {
        return error("应用未启用，请在应用设置 → 运行设置开启「启用」后再上传");
      }
      const mappings = config.upload_mappings || [];
      const enabled = mappings.filter((m) => m && typeof m === "object" && m.enabled !== false);
      if (!enabled.length) {
        return error("没有已启用的配对");
      }
      for (const mapping of enabled) {
        const mappingId = String(mapping.id || "default");
        this._uploadWorker.submit(mappingId);
      }
      this.recordLog(`上传扫描已开始（${enabled.length} 个配对加入）`, "INFO", "UPLOAD");
      return ok({ queued: enabled.length }, "上传扫描已开始");
    } catch (err) {
      console.error(`开始上传扫描失败：${err.message}`);
      return error(`开始上传扫描失败：${err.message}`);
    }
  }

  async _runUploadScanOnce(mappingId) {
    const config = this.store.getConfig();
    const mapping = (config.upload_mappings || []).find(
      (m) => m && typeof m === "object" && String(m.id || "") === mappingId
    );
    if (!mapping) return `配对不存在：${mappingId}`;
    return this._runUploadMapping(mapping, config);
  }

  /**
   * 上传一条配对。配置里的配对与「指定目录上传一次」共用这一条路径 —— 单一事实源：
   * 增量判断、秒传、风控节流、身份冲突处理全在这一个循环里，别处不再复制第二套上传实现。
   */
  async _runUploadMapping(mapping, config, requestedPath = "") {
    config = config || this.store.getConfig();
    const [source, sourceErr] = this._authorizedLocalPath(mapping.source);
    if (source === null) {
      return `配对「${mapping.name}」的本地目录不可用：${sourceErr}`;
    }
    let targetCid = String(mapping.target_cid || "").trim();   // 1.6.6：不再兜底到网盘根
    if (!requestedPath && !targetCid) return `配对「${mapping.name}」缺少 115 目标目录（target_cid），已跳过（不会上传到根目录）`;
    const includeSidecars = config.upload_include_sidecars !== false;
    const mediaExts = extensionSet(config.upload_media_extensions);
    const sidecarExts = extensionSet(config.upload_sidecar_extensions);

    console.log(`开始上传扫描：${source} -> ${requestedPath || targetCid}`);
    try {
      const client = this._getClient();
      // 显式目标路径仅从一次性任务传入，不改变已配置配对跟随 CID 的行为。
      const resolveExplicitDir = async (value) => {
        try {
          const cloudPath = normalizeUploadOnceTargetPath(value);
          const dir = await client.ensureRemoteDir(cloudPath);
          const cid = String(dir?.fileid ?? "").trim();
          if (dir?.type !== "dir" || dir.path !== cloudPath || !/^\d+$/.test(cid) ||
              (/^0+$/.test(cid) !== (cloudPath === "/"))) {
            throw new Error("返回的目录与上传目标不一致");
          }
          return { ...dir, fileid: cid };
        } catch (err) {
          if (err instanceof U115AccessLimitError) this._riskPause(err.message);
          throw new Error(`无法定位或创建 115 目标目录：${err.message}；本批上传已中止`);
        }
      };
      const targetDir = requestedPath
        ? await resolveExplicitDir(requestedPath)
        : (targetCid !== "0" ? await client.getItemById(targetCid) : { fileid: "0", path: "/", type: "dir" });
      if (requestedPath) {
        targetCid = targetDir.fileid;
        mapping = { ...mapping, target_cid: targetCid, target_path: targetDir.path };
      }
      if (!targetDir || typeof targetDir !== "object" || targetDir.type !== "dir") {
        return `配对「${mapping.name}」的输出目录不可用`;
      }
      const records = this.store.getUploadRecords();
      let uploaded = 0;
      let reused = 0;
      let failed = 0;
      let unchanged = 0;
      let conflicts = 0;
      const filesToUpload = [];

      const walk = (directory) => {
        let names;
        try {
          names = fs.readdirSync(directory);
        } catch {
          return;
        }
        names.sort();
        for (const name of names) {
          const filePath = path.join(directory, name);
          let stat;
          try {
            stat = fs.statSync(filePath);
          } catch {
            continue;
          }
          if (stat.isDirectory()) {
            walk(filePath);
            continue;
          }
          if (!stat.isFile()) continue;
          const suffix = path.extname(name).toLowerCase();
          if (suffix === "") {
            // 无扩展名文件按非媒体处理
            continue;
          }
          if (mediaExts.has(suffix)) {
            filesToUpload.push(filePath);
          } else if (includeSidecars && sidecarExts.has(suffix)) {
            filesToUpload.push(filePath);
          } else {
            continue;
          }
        }
      };
      walk(source);

      const profile = this._riskProfileConfig();
      let batchCount = 0;
      let abortedByRisk = false; // P0-1：本轮是否被「风控冷却」中止（区别于正常扫完）
      for (const filePath of filesToUpload) {
        if (this._uploadWorker.cancelled()) break;
        if (this._riskLimited()) {
          abortedByRisk = true;
          console.log("【风控】风控冷却中，中止本次上传扫描（本轮未完成，历史记为失败）");
          break;
        }
        if (!records.hasChanged(filePath, targetCid)) {
          // 增量未变化：仍要校验记录与网盘身份是否一致（参考插件同款语义）。
          // 记录里没有 pickcode 就无从校验，直接跳过。
          const record = records.get(filePath);
          const recordedPickcode = String(record.pickcode || "").trim();
          unchanged += 1;
          if (!recordedPickcode) continue;
          const fileTarget = remapRelativePath(filePath, source, targetDir).replace(/\/+$/, "") + "/" + path.basename(filePath);
          try {
            const remote = await client.getItem(fileTarget);
            const remotePickcode = remote ? String(remote.pickcode || "") : "";
            if (remote && remotePickcode && remotePickcode !== recordedPickcode) {
              conflicts += 1;
              await this._handleIdentityConflict(
                null, filePath, fileTarget, record, { pickcode: remotePickcode }
              );
            }
          } catch (err) {
            // getItem 对不存在的路径返回 null；其余异常（限流/授权等）按参考插件
            // 的兜底挂清单，不中断整个扫描。
            conflicts += 1;
            await this._handleIdentityConflict(
              err, filePath, fileTarget, record, null
            );
          }
          continue;
        }
        // 显式目标的子目录也必须解析到正确位置；失败走批级异常，不发上传请求。
        let explicitParent;
        if (requestedPath) {
          const parentCloudPath = remapRelativePath(filePath, source, targetDir);
          explicitParent = parentCloudPath === targetDir.path ? targetDir : await resolveExplicitDir(parentCloudPath);
          if (parentCloudPath !== targetDir.path && explicitParent.fileid === targetCid) {
            throw new Error("115 子目录解析回到目标根目录，本批上传已中止");
          }
        }
        try {
          const parentDir = explicitParent || await client.ensureRemoteDir(remapRelativePath(filePath, source, targetDir));
          // 重传前先让位：同名旧文件改名备份，上传成功后再删（失败可回滚），
          // 保证目录里最终只有一个同名文件，不依赖「内容不变」这个前提。
          const dirId = String((parentDir && (parentDir.fileid || parentDir.cid || parentDir.id)) || "");
          const localName = path.basename(filePath);
          // 逐条读取当前记录与冲突策略：文件变化的重传路径也要走三档，
          // 不能「未变化时才问、变化了就直接覆盖网盘」。
          const conflictPolicy = String(config.upload_conflict_policy || "ask").trim();
          const currentRecord = typeof records.get === "function" ? records.get(filePath) : null;
          const recordedPickcode = String((currentRecord && currentRecord.pickcode) || "").trim();
          const fileTargetPath = remapRelativePath(filePath, source, targetDir).replace(/\/+$/, "") + "/" + localName;
          // B2：开关打开时先把事务落盘，落盘失败就放弃这次重传（不删、不传）
          const journalOn = this._journalEnabled();
          let txId = "";
          if (journalOn) {
            const begun = this._beginRetransfer(filePath, {
              mapping_id: String(mapping.id || ""),
              target_dir: typeof targetDir === "string"
                ? targetDir
                : String((parentDir && (parentDir.path || parentDir.name)) || targetCid || ""),
              local_name: localName,
              old_pickcode: String((typeof records.get === "function" && records.get(filePath) || {}).pickcode || ""),
            });
            if (!begun || begun.ok === false) {
              failed += 1;
              // C6：失败清单要能看见这一类，否则界面显示"失败 0"但实际没传
              this._recordUploadFailure(mapping, filePath, "重传事务落盘失败：" + ((begun && begun.error) || "unknown"));
              this.recordLog(
                "重传事务落盘失败，已放弃本次重传：" + localName + "（" + ((begun && begun.error) || "unknown") + "）",
                "ERROR", "STRM"
              );
              continue;
            }
            txId = begun.id;
            this._stageRetransfer(txId, "deleting", {});
          }
          // 取消强耦合：重传窗口内自己标记「正在重传」，判定阶段据此不自动删（不依赖事务记录开关）
          this._markRetransferBusy(filePath);
          let slot = { ok: true, parked: null, skipped: true };
          try {
            slot = await this._parkCloudDuplicate(client, dirId, localName, {
              onSameName: (remote, remotePickcode, sameCount) => {
                // C7：同名文件多于一个 → 不猜、不删、不上传，交给用户处理
                if (Number(sameCount) > 1) { this._skipTrace?.("UPLOAD","上传",filePath,"S_IDENTITY_MULTIPLE","多候选"); return { proceed: false, reason: "identity_conflict_multiple", policy: "multiple" }; }
                // 记录里没有身份或远端没有身份 → 无从判定，按原路径上传
                if (!recordedPickcode || !remotePickcode) return { proceed: true };
                if (remotePickcode === recordedPickcode) return { proceed: true };
                if (conflictPolicy === "ask") {
                  this._skipTrace?.("UPLOAD", "上传", String(filePath || ""), "S_IDENTITY_ASK", "身份冲突，按「询问」挂起");
                  return { proceed: false, reason: "identity_conflict_ask", policy: "ask" };
                }
                if (conflictPolicy === "adopt") {
                  this._skipTrace?.("UPLOAD", "上传", String(filePath || ""), "S_IDENTITY_ADOPT", "身份冲突，按「采用远端」跳过上传");
                  return { proceed: false, reason: "identity_conflict_adopt", policy: "adopt" };
                }
                return { proceed: true };   // reupload：照旧覆盖
              },
            });
          } catch (parkErr) {
            // 列目录/改名失败：不删除、不猜测，按原流程上传；自我校验会跳过
            this.recordLog(
              "上传前无法检查同名文件：" + localName + "（" + ((parkErr && parkErr.message) || parkErr) +
                "），本次不删除任何文件，直接上传",
              "WARN", "UPLOAD"
            );
            slot = { ok: true, parked: null, skipped: true };
          }
          // 复用让位判定的目录列表：把台账里 24 位/空身份按 同名+同大小 回填成真实 17 位
          if (slot && Array.isArray(slot.listing) && slot.listing.length) {
            try {
              let localSize = 0;
              try { localSize = fs.statSync(filePath).size; } catch { /* 读不到就按记录大小 */ }
              if (this._reconcileRecordIdentity(records, filePath, localName, slot.listing, localSize)) {
                this.store.saveUploadRecords(records);
              }
            } catch { /* 回填失败不影响上传 */ }
          }
          // 三档把上传拦在这里：不上传、不删除、不改网盘（询问/采用远端两条）
          if (slot && slot.deferred === true) {
            conflicts += 1;
            if (journalOn) this._failRetransfer(txId, "identity_policy: " + String(slot.policy || "ask"));
            this._clearRetransferBusy(filePath);
            const remotePc = String(slot.remotePickcode || "");
            if (slot.policy === "adopt") {
              try {
                // 必须改本轮正在用的 records 实例：本轮结束会整体落盘，
                // 另外开一份再存会被覆盖回去。
                records.updateMetadata(filePath, { pickcode: remotePc });
                this.store.saveUploadRecords(records);
              } catch (err) { /* 记录改不动就下一轮再对账 */ }
              this.recordLog(
                "身份冲突（文件已变化）按「采用远端」处理：不上传、不删除，记录里的身份已改成网盘现有文件：" +
                  localName,
                "INFO", "UPLOAD"
              );
            } else if (slot.policy === "multiple") {
              this.recordLog(
                "上传前发现网盘同一目录有多个同名文件，无法安全让位：本次不上传、不删除任何文件，请先在网盘里清理重复项（" +
                  localName + "）",
                "WARN", "UPLOAD"
              );
              await this._handleIdentityConflict(
                new Error("网盘同一目录有多个同名文件，无法确定要替换哪一个"),
                filePath, fileTargetPath, currentRecord, { pickcode: "" }
              );
            } else {
              await this._handleIdentityConflict(
                new Error("文件已变化，且网盘同名文件的身份与记录对不上"),
                filePath, fileTargetPath, currentRecord, { pickcode: remotePc }
              );
            }
            continue;
          }
          if (slot.ok !== true) {
            this._failRetransfer(txId, "park_failed: " + String(slot.reason || ""));
            failed += 1;
            this._recordUploadFailure(mapping, filePath, "上传前检查失败：" + String(slot.reason || ""));
            this.recordLog(
              "上传前检查失败：" + localName + "（" + slot.reason + "），本轮不上传、不删除任何文件",
              "WARN", "UPLOAD"
            );
            continue;
          }
          if (journalOn) {
            this._stageRetransfer(txId, "uploading", {
              parked: slot.parked ? String(slot.parked.backupName || "") : "",
            });
          }
          let result;
          try {
            result = await client.uploadFile(parentDir, filePath);
          } catch (uploadErr) {
            this._failRetransfer(txId, "upload_error: " + String((uploadErr && uploadErr.message) || uploadErr));
            await this._restoreParkedDuplicate(client, dirId, slot.parked, localName);
            throw uploadErr;
          }
          this._clearRetransferBusy(filePath);
          if (result.success) {
            let deletedSource = false;
            if (result.reused) {
              reused += 1;
            } else {
              uploaded += 1;
            }
            records.markUploaded(filePath, targetCid, undefined, {
              method: result.reused ? "reused" : "upload",
              pickcode: this._pickcodeForLedger((result.fileItem && result.fileItem.pickcode) || ""),
              name: path.basename(filePath),
            });
            this._riskState.consecutiveFailures = 0;
            this._clearUploadFailure(filePath);
            try { this._uploadDirty.remove(filePath); } catch (err) { this._probe?.("upload_dirty_remove"); /* 脏集合清理失败不影响上传 */ }
            // TOP5：先把账本落盘、再删源。markUploaded 只改内存，若在整批结束前
            // （大目录 + 风控拖时窗口）崩溃或热升级被杀，会「源已删而账本未落盘」→
            // 账本与网盘脱节。改为每项上传成功即增量落盘，崩溃最多丢最后一项。
            // P1-10：落盘可能因坏文件保护返回 false，此时绝不能继续删源/删让位备份，
            // 否则「源已删而账本没落盘」无从恢复。抛出后走下面的 catch：记失败、不删源，
            // 下一轮增量会重试（记录仍在内存里，整轮结束还会再尝试落盘一次）。
            if (this.store.saveUploadRecords(records) === false) {
              throw new Error("上传记录写盘失败，保留源文件不删除");
            }
            if (journalOn) {
              this._stageRetransfer(txId, "uploaded", {
                new_pickcode: String((result.fileItem && result.fileItem.pickcode) || ""),
                new_fileid: String((result.fileItem && result.fileItem.fileid) || ""),
              });
            }
            // 新文件已落地：删掉让位的旧文件，并自校验目录里只剩一个同名
            const parkedResult = await this._finalizeParkedDuplicate(client, dirId, slot.parked, localName, result);
            if (journalOn) {
              this._stageRetransfer(txId, "old_deleted", {
                old_deleted: Boolean(parkedResult && parkedResult.verified !== false),
                verify: parkedResult || null,
              });
            }
            // 上传后生成 STRM（单文件粒度）：媒体落盘后立即生成对应 .strm
            // relPath 用本地相对源目录路径（remap 保持相对结构，网盘/本地一致）
            this._maybeAutoStrmForFile(mapping, path.relative(source, filePath),
              this._uploadedFileFacts(filePath, result), txId);
            // upload_delete_source：上传成功后删除本地源文件（只删成功项）
            // 此处执行时账本已落盘，删源后即便崩溃也不会丢失该项上传记录。
            if (config.upload_delete_source) {
              try {
                // 与本应用其它自删来源一致：先打「应用自删（上传后删源）」标签
                this._noteSelfDelete(filePath, "upload_delete_source");
                fs.unlinkSync(filePath);
                deletedSource = true;
              } catch (delErr) {
                this.recordLog(`[上传] ${path.basename(filePath)} 删除源文件失败：${delErr.message}`, "WARN", "UPLOAD");
              }
            }
            // 一个文件只记一条：上传结果 + 是否顺带删源
            this.recordLog(
              `[上传] ${path.basename(filePath)} → ${result.reused ? "秒传" : "已上传"}` +
                (deletedSource ? "，已删除源文件" : ""),
              "INFO", "UPLOAD"
            );
          } else {
            this._failRetransfer(txId, "upload_failed: " + String(result.message || ""));
            await this._restoreParkedDuplicate(client, dirId, slot.parked, localName);
            failed += 1;
            this._recordUploadFailure(mapping, filePath, "上传失败：" + String(result.message || "网盘未给出原因"));
            this._riskState.consecutiveFailures += 1;
            try { this._uploadDirty.markAttempt(filePath, result.message || "上传失败"); } catch (e) { /* 忽略 */ }
            this._clearRetransferBusy(filePath);
            this.recordLog(`[上传] ${path.basename(filePath)} 失败：${result.message}`, "WARN", "UPLOAD");
          }
          // 风控冷却：上传后等待文件级间隔
          const delayMs = result.reused ? profile.instantIntervalMs : profile.fileIntervalMs;
          await this._riskSleep(delayMs);
          // 批间暂停
          batchCount += 1;
          if (batchCount % profile.batchSize === 0) {
            console.log(`【风控】已上传 ${batchCount} 个文件，批间暂停 ${Math.round(profile.batchPauseMs / 1000)} 秒`);
            await this._riskSleep(profile.batchPauseMs);
          }
        } catch (err) {
          if (err instanceof U115AccessLimitError) {
            // 参考插件 abort_on 模式：风控/授权错误立即中止整个扫描，不重试
            failed += 1;
            try { this._uploadDirty.markAttempt(filePath, err.message); } catch (e) { /* 忽略 */ }
            this._recordUploadFailure(mapping, filePath, `风控中止：${err.message}`);
            this._riskPause(err.message);
            this.store.saveUploadRecords(records);
            const summary = `因风控中止：新增 ${uploaded}，秒传 ${reused}，失败 ${failed}，冲突 ${conflicts}，未变更 ${unchanged}`;
            console.log(`配对 ${mapping.name} 扫描中止：${err.message}`);
            this._appendHistory({
              ts: Date.now(), type: "upload", title: `上传扫描中止：${mapping.name}`,
              detail: summary, ok: false,
            });
            return summary;
          } else if (err instanceof U115AuthError) {
            // 授权失效也中止
            failed += 1;
            this._recordUploadFailure(mapping, filePath, "授权失效：" + err.message);
            console.error(`上传授权失效 ${path.basename(filePath)}：${err.message}`);
            this.store.saveUploadRecords(records);
            const summary = `因授权失效中止：新增 ${uploaded}，秒传 ${reused}，失败 ${failed}，冲突 ${conflicts}，未变更 ${unchanged}`;
            this._appendHistory({
              ts: Date.now(), type: "upload", title: `上传扫描中止：${mapping.name}`,
              detail: summary, ok: false,
            });
            return summary;
          }
          // 其他异常仅计数，不中断（参照插件支持：普通上传失败不中止扫描）
          failed += 1;
          this._riskState.consecutiveFailures += 1;
          this._recordUploadFailure(mapping, filePath, err.message);
          this.recordLog(`[上传] ${path.basename(filePath)} 异常：${err.message}`, "WARN", "UPLOAD");
          await this._riskSleep(profile.fileIntervalMs);
        }
      }
      this.store.saveUploadRecords(records);
      const counts = `新增 ${uploaded}，秒传 ${reused}，失败 ${failed}，冲突 ${conflicts}，未变更 ${unchanged}`;
      this._flushSkipTrace?.("上传");
      const summary = abortedByRisk
        ? `因风控冷却中止（本轮未完成）：${counts}`
        : (this._uploadWorker.cancelled() ? `已按请求停止：${counts}` : counts);
      console.log(`配对 ${mapping.name} 扫描${abortedByRisk ? "中止" : "完成"}：${summary}`);
      this.recordLog(`[上传] 配对「${mapping.name}」本轮：${summary}`, abortedByRisk ? "WARN" : "INFO", "UPLOAD");
      this._appendHistory({
        ts: Date.now(),
        type: "upload",
        title: `上传扫描：${mapping.name}`,
        detail: summary,
        ok: abortedByRisk ? false : failed === 0,
      });
      return summary;
    } catch (err) {
      console.error(`上传扫描异常：${err.message}`);
      this._appendHistory({
        ts: Date.now(),
        type: "upload",
        title: `上传扫描：${mapping.name}`,
        detail: err.message,
        ok: false,
      });
      return `上传扫描异常: ${err.message}`;
    }
  }

  // ── 上传身份冲突（与插件 upload_conflicts / resolve_upload_conflicts 对齐）──
  uploadConflicts() {
    try {
      const conflicts = this.store.getUploadConflicts();
      const config = this.store.getConfig();
      const items = Object.values(conflicts)
        .filter((item) => item && typeof item === "object")
        .sort((a, b) =>
          String(a.first_seen || "").localeCompare(String(b.first_seen || ""))
        );
      return ok({
        policy: String(config.upload_conflict_policy || "ask"),
        count: items.length,
        items,
      });
    } catch (err) {
      console.error(`读取上传冲突失败：${err.message}`);
      return error(`读取上传冲突失败：${err.message}`);
    }
  }

  resolveUploadConflicts(payload) {
    payload = payload || {};
    const action = String(payload.action || "").trim();
    const actionLabels = { adopt: "采用远端", reupload: "重传覆盖", dismiss: "先不管" };
    if (!actionLabels[action]) return error("未知的处理方式");
    const paths = (payload.paths || [])
      .map((value) => String(value || "").trim())
      .filter(Boolean);
    if (!paths.length) return error("没有选择要处理的冲突");
    let records;
    const conflicts = this.store.getUploadConflicts();
    try {
      records = this.store.getUploadRecords();
    } catch (err) {
      return error(`读取上传记录失败：${err.message}`);
    }
    // 单个动作完成后再统一写回（插件语义：先处理完每个路径再持久化）。
    const processPath = async (p) => {
      const conflict = conflicts[p];
      if (!conflict || typeof conflict !== "object") {
        return { failed: { path: p, message: "冲突不存在或已处理" } };
      }
      const target = String(conflict.target || "");
      try {
        if (action === "adopt") {
          const record = records.get(p);
          if (!record || !Object.keys(record).length) {
            throw new Error("上传记录不存在，无法采用远端");
          }
          const remotePickcode = String(conflict.remote_pickcode || "").trim();
          if (!remotePickcode) {
            throw new Error("这条冲突里没有网盘文件标识，请选「重传覆盖」或等下一轮上传");
          }
          records.updateMetadata(p, { pickcode: remotePickcode });
        } else if (action === "reupload") {
          const fileItem = target ? (await this._getClient().getItem(target)) : null;
          const fileId = fileItem && String(fileItem.fileid || "").trim();
          if (fileId) {
            await this._getClient().deleteFile(fileId);
          }
          records.remove(p);
        }
        // dismiss 不需要任何动作：只把条目摘掉
      } catch (err) {
        return { failed: { path: p, message: String(err.message || err) } };
      }
      delete conflicts[p];
      return { resolved: p };
    };
    const run = async () => {
      const resolved = [];
      const failed = [];
      for (const p of paths) {
        const outcome = await processPath(p);
        if (outcome.failed) failed.push(outcome.failed);
        else if (outcome.resolved) resolved.push(outcome.resolved);
      }
      this.store.saveUploadRecords(records);
      this.store.saveUploadConflicts(conflicts);
      const label = actionLabels[action];
      if (failed.length) {
        return ok(
          { resolved, failed },
          `${label}完成 ${resolved.length} 个，${failed.length} 个没成`
        );
      }
      return ok({ resolved, failed: [] }, `${label}完成 ${resolved.length} 个`);
    };
    return run().catch((err) => error(`处理上传冲突失败：${String(err.message || err)}`));
  }

  // 记录一条身份冲突（本地路径 → 冲突详情）；新发现返回 true。
  _recordIdentityConflict(filePath, target, reason, recordedPickcode, remotePickcode, recordedSize) {
    const conflicts = this.store.getUploadConflicts();
    const now = new Date().toISOString().slice(0, 19);
    const isNew = !conflicts[filePath];
    const entry = Object.assign({}, conflicts[filePath] || {});
    entry.path = filePath;
    entry.target = String(target || "");
    entry.reason = String(reason || "");
    entry.recorded_pickcode = String(recordedPickcode || "");
    entry.remote_pickcode = String(remotePickcode || "");
    entry.recorded_size = recordedSize;
    entry.last_seen = now;
    if (isNew) entry.first_seen = now;
    conflicts[filePath] = entry;
    // 顺手清掉本地文件已经消失的旧冲突：文件都没了，分歧自然不存在。
    const alive = {};
    for (const [p, item] of Object.entries(conflicts)) {
      if (p === filePath || fs.existsSync(p)) alive[p] = item;
    }
    this.store.saveUploadConflicts(alive);
    return isNew;
  }

  // 身份冲突默认策略处理（与插件 _handle_upload_conflict 对齐）：
  // ask 挂清单等拍板；adopt 认远端；reupload 删远端重传。
  async _handleIdentityConflict(err, filePath, target, record, remote) {
    filePath = String(filePath || "");
    const policy = String(
      this.store.getConfig().upload_conflict_policy || "ask"
    ).trim();
    const remotePickcode = String(remote && (remote.pickcode || "")).trim();
    const recordedPickcode = String((record && record.pickcode) || "").trim();
    const recordedSize = record && record.size;
    const reason = err
      ? String(err.message || err)
      : "上传记录和 115 上的文件对不上（这个位置的文件曾被换过）";
    try {
      if (policy === "adopt" && filePath) {
        // 同名文件按「采用远端」处理：不是上传失败，要说清楚，避免用户以为没传上去
        this.recordLog(
          "已存在相同文件，本次未重新上传，已采用网盘现有文件：" + path.basename(filePath),
          "INFO", "UPLOAD"
        );
        // 远端是权威：把记录的 Pickcode 改成远端现状。
        const adrecords = this.store.getUploadRecords();
        adrecords.updateMetadata(filePath, { pickcode: remotePickcode });
        this.store.saveUploadRecords(adrecords);
        console.warn(`【目录上传】身份冲突已按默认策略采用远端：${target}，下一轮增量会自动重新校验`);
        this.recordLog("已存在相同文件，本次未重新上传，已采用网盘现有文件：" + path.basename(String(target || "")), "INFO", "UPLOAD");
        return;
      }
      if (policy === "reupload" && filePath && target) {
        // 本地是权威：清掉本地记录，让下一轮增量重新上传。
        // 不再预先删除远端——上传时会先把同名旧文件改名备份，成功后再删、失败回滚，
        // 避免「旧的已经没了、新的又没传上去」的空窗。
        const rurecords = this.store.getUploadRecords();
        rurecords.remove(filePath);
        this.store.saveUploadRecords(rurecords);
        console.warn(`【目录上传】身份冲突已按默认策略重传：${target}（下一轮增量会先把旧文件改名备份再上传）`);
        return;
      }
    } catch (handlerErr) {
      console.error(`【目录上传】身份冲突自动处理失败，改为挂清单：${target}，原因：${handlerErr.message}`);
    }
    const isNew = this._recordIdentityConflict(
      filePath, target, reason, recordedPickcode, remotePickcode, recordedSize
    );
    if (isNew) {
      console.warn(`【目录上传】发现上传身份冲突，已挂到清单待处理：${target}，原因：${reason}`);
    }
  }

  // 从上传记录里的 pickcode 恢复远端文件 ID。
  _itemIdFromRecord(record) {
    return String(record.pickcode_identity_fileid || record.fileid || "").trim();
  }

  // ── 功能热更数据目录 ──
  // FPK 自更新（check_update/download_update/apply_update）已于 2026-09-21 下线（FP-4），
  // fpk 升级唯一通道为 App Center UI；本方法仅供 applyHotfix 落 patches/ 备份与 current.json。
  _updateDataDir() {
    return this.store._dir || "/vol1/@appdata/p115assistant";
  }

  // ── 功能热更新（不更新 fpk，直接热更运行时文件）──
  _appDir() {
    return process.env.TRIM_APPDEST || "/vol1/@appcenter/p115assistant";
  }

  async checkHotfix() {
    try {
      const hotfix = require("./hotfix");
      const res = await hotfix.checkHotfix(this._appDir());
      return ok(res);
    } catch (err) {
      console.error(`检查功能更新失败：${err.message}`);
      return error(`检查功能更新失败：${err.message}`);
    }
  }

  async applyHotfix() {
    if (this._hotfixBusy) {
      return error("功能更新正在执行中，请稍候");
    }
    this._hotfixBusy = true;
    try {
      const hotfix = require("./hotfix");
      const cfg = this.store.getConfig();
      const res = await hotfix.applyHotfix(
        this._appDir(),
        this._updateDataDir(),
        {
          username: String(cfg.fnos_username || ""),
          password: String(cfg.fnos_password || ""),
        }
      );
      if (res && res.applied && res.applied.length) {
        this.recordLog(`功能热更新：应用 ${res.applied.length} 个文件（v${res.version || ""}）`, "INFO", "SYSTEM");
      }
      if (res && res.restarting) {
        // 由 fnOS 进程管理器拉起（trim-cli 重启失败也走此路径，无需配置 fnOS 凭据）
        setTimeout(() => process.exit(0), 2500);
      }
      return ok(res, (res && res.message) || "");
    } catch (err) {
      console.error(`功能热更新失败：${err.message}`);
      return error(`功能热更新失败：${err.message}`);
    } finally {
      this._hotfixBusy = false;
    }
  }

  // ── 签到 ──
  _markCheckinSuccess(source) {
    const now = new Date();
    this._writeCheckinState({
      lastDate: this._localDateKey(now),
      lastAt: now.toISOString(),
      source: source === "auto" ? "auto" : "manual",
    });
  }

  async checkinNow(source = "manual") {
    if (source === "manual") {
      const cfg = this.store.getConfig();
      if (cfg.enabled !== true) {
        return error("应用未启用：请先在设置 →「运行」里打开总开关，再手动签到");
      }
      if (cfg.checkin_enabled === false) {
        return error("自动签到已关闭：手动签到也要先打开签到开关（设置 → 签到）");
      }
    }
    if (this._checkinBusy) return error("签到正在执行中，请稍候");
    this._checkinBusy = true;
    try {
      const result = await this._getClient().checkin();
      this._checkinToday = true;
      this._markCheckinSuccess(source);
      if (result.already) {
        const detail = `今日已签到（跳过），连续 ${result.continuous_day || 0} 天，已获 ${result.points_num || 0} 点`;
        console.log(`签到完成：${detail}`);
        this._appendHistory({
          ts: Date.now(),
          type: "checkin",
          title: "每日签到",
          detail,
          skipped: true,
          ok: true,
        });
        return ok(result, result.message || "今日已签到");
      }
      const detail = `连续 ${result.continuous_day || 0} 天，获得 ${result.points_num || 0} 点`;
      console.log(`签到完成：${detail}`);
      if (this.store.getConfig().checkin_notify === true) {
        await this._notifier.notify("每日签到", detail);
      }
      this._appendHistory({
        ts: Date.now(),
        type: "checkin",
        title: "每日签到",
        detail,
        ok: true,
      });
      return ok(result, result.message || "签到完成");
    } catch (err) {
      console.error(`签到失败：${err.message}`);
      this._appendHistory({
        ts: Date.now(),
        type: "checkin",
        title: "每日签到",
        detail: err.message,
        ok: false,
      });
      return error(`签到失败：${err.message}`);
    } finally {
      this._checkinBusy = false;
    }
  }

  // ── STRM 配对管理 ──
  strmMappings() {
    const config = this.store.getConfig();
    const mappings = JSON.parse(JSON.stringify(config.strm_mappings || []));
    return ok({ mappings });
  }

  /** 输出目录重叠检查（B0/R10-1）：启用中的配对里，target_dir 相同或互为前缀都算冲突。
   *  返回 [{ idA, idB, dirA, dirB, same }]。 */
  _mappingTargetOverlaps(mappings) {
    const norm = (p) => String(p || "").replace(/\\/g, "/").replace(/\/+$/, "");
    const list = (Array.isArray(mappings) ? mappings : []).filter(
      (m) => m && m.enabled !== false && norm(m.target_dir)
    );
    const out = [];
    for (let i = 0; i < list.length; i += 1) {
      for (let j = i + 1; j < list.length; j += 1) {
        const a = norm(list[i].target_dir);
        const b = norm(list[j].target_dir);
        if (!a || !b) continue;
        const same = a === b;
        const nested = !same && (a.startsWith(b + "/") || b.startsWith(a + "/"));
        if (!same && !nested) continue;
        out.push({
          idA: String(list[i].id || ""),
          idB: String(list[j].id || ""),
          nameA: String(list[i].name || ""),
          nameB: String(list[j].name || ""),
          dirA: a,
          dirB: b,
          same: same,
        });
      }
    }
    return out;
  }

  /** 启动时把"存量同目录"打成一条 WARN（不拦、不改配置、不写待确认）。 */
  _warnMappingTargetOverlaps() {
    try {
      const config = this.store.getConfig();
      const overlaps = this._mappingTargetOverlaps(config.strm_mappings);
      if (!overlaps.length) return 0;
      const sample = overlaps
        .slice(0, 3)
        .map((o) => `${o.nameA || o.idA} ↔ ${o.nameB || o.idB}${o.same ? "（同一目录）" : "（嵌套）"}：${o.same ? o.dirA : o.dirA + " / " + o.dirB}`)
        .join("；");
      this.recordLog(
        `检测到 ${overlaps.length} 组配对指向同一输出目录（存量配置，继续可用）：${sample}。` +
          "这些路径上若同一 .strm 被多条记录引用，联动删网盘不会自动执行，会进「等你决定」列表。",
        "WARN", "STRM"
      );
      return overlaps.length;
    } catch (err) {
      return 0;
    }
  }

  saveStrmMapping(payload) {
    payload = payload || {};
    try {
      const config = this.store.getConfig();
      const mappings = Array.isArray(config.strm_mappings) ? JSON.parse(JSON.stringify(config.strm_mappings)) : [];
      const entryId =
        String(payload.id || "").trim() ||
        `${Date.now()}-${Math.floor(Math.random() * 90000 + 10000)}`;
      const sourceCid = String(payload.source_cid || "").trim();
      const targetDir = String(payload.target_dir || "").trim();
      if (!sourceCid) return error("115 目录不能为空");
      if (!targetDir) return error("输出目录不能为空");
      // 输出目录必须可访问
      const [targetResolved, targetErr] = this._authorizedLocalPath(targetDir);
      if (targetResolved === null) return error(targetErr);
      const existingIndex = mappings.findIndex((m) => String(m.id || "") === entryId);
      // 源路径留空会让反向删除判「云目录不在配对源内」直接跳过：不静默保存，明确要求补全。
      const sourceName = String(payload.source_name || "").trim();
      if (!sourceName) {
        return error("缺少源路径：请在上方「115 目录」里重新选择一次（选完会自动补全源路径）。留空会导致联动删网盘跳过该配对，删本地 .strm 时不动网盘。");
      }
      const entry = {
        id: entryId,
        name: String(payload.name || "STRM 配对").trim() || "STRM 配对",
        source_cid: sourceCid,
        source_name: sourceName,
        target_dir: targetResolved,
        enabled: payload.enabled !== false,
      };
      if (existingIndex >= 0) mappings[existingIndex] = entry;
      else mappings.push(entry);
      // B0/R10-1：只拦「这次保存新造出来的」同目录/嵌套冲突。
      // 存量已经是双配对同目录的，编辑时照旧放行（否则用户现有配置改不动）。
      const pairKey = (o) => [o.idA, o.idB].sort().join("|") + "|" + (o.same ? "same" : "nested") + "|" + o.dirA + "|" + o.dirB;
      const beforePairs = new Set(this._mappingTargetOverlaps(config.strm_mappings).map(pairKey));
      const freshOverlaps = this._mappingTargetOverlaps(mappings).filter((o) => !beforePairs.has(pairKey(o)));
      if (freshOverlaps.length) {
        const o = freshOverlaps[0];
        const other = String(o.idA || "") === entryId ? o.nameB : o.nameA;
        const where = o.same ? o.dirA : o.dirA + " / " + o.dirB;
        return error(
          `输出目录和配对「${other}」${o.same ? "是同一个目录" : "有包含关系"}：${where}。` +
            "同一目录挂两个配对会让同一个 .strm 被两条记录引用，删除时可能认错网盘文件；请换一个输出目录。"
        );
      }
      // 1.6.3：新增/修改 STRM 输出目录同样要过重叠校验（同上：改配对不能绕过硬拦）。
      const overlapError = this._uploadDeleteSourceConflict(
        Object.assign({}, config, { strm_mappings: mappings })
      );
      if (overlapError) return error(overlapError);
      this.store.updateConfig({ strm_mappings: mappings });
      // 配对目录变化后立即对齐目录事件监听（幂等，失败只退回轮询）。
      this._strmDeleteWatcher.syncWatchTargets();
      return ok({ id: entryId }, "配对已保存");
    } catch (err) {
      console.error(`保存 STRM 配对失败：${err.message}`);
      return error(`保存配对失败：${err.message}`);
    }
  }

  deleteStrmMapping(payload) {
    payload = payload || {};
    const entryId = String(payload.id || "").trim();
    if (!entryId) return error("请先选择要删除的 STRM 配对");
    try {
      const config = this.store.getConfig();
      const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
      const next = mappings.filter((m) => String(m.id || "") !== entryId);
      if (next.length === mappings.length) return error("配对不存在");
      this.store.updateConfig({ strm_mappings: next });
      this._strmDeleteWatcher.syncWatchTargets();
      return ok(undefined, "配对已删除");
    } catch (err) {
      console.error(`删除 STRM 配对失败：${err.message}`);
      return error(`删除配对失败：${err.message}`);
    }
  }

  strmStatus() {
    return ok({
      incremental: this.store.getConfig().strm_incremental !== false,
      base_url: this._resolveStrmBaseUrl(),
      relay_port: this._relayPort(),
      manual_base_url: this.store.getConfig().strm_base_url || "",
      // 自动推导状态：true=未配置 strm_base_url（全部自动），false=用户手动填写了基础地址
      auto_base_url: !this.store.getConfig().strm_base_url,
      // 后台任务快照（保留原有字段，仅追加）：前端轮询进度用
      job: this._strmJob,
      // 1.6.8：清理安全阀状态（只读）。tripped=最近一轮是否被拦；held 里是原因/比例/样例。
      cleanup_guard: this._cleanupGuardStatus(),
      // B1：台账写入可见性（失败次数/最近错误）与事务记录摘要（开关关闭时只报 enabled=false）
      ledger_write: this._ledgerWriteStatus(),
      journal: {
        enabled: this._journalEnabled(),
        stats: this._journalEnabled() ? this._journalStatsSafe() : { total: 0, open: 0, byState: {}, load_error: "" },
      },
    });
  }

  /** 1.6.8：清理安全阀状态的只读视图（供 strmStatus 暴露，不写盘）。 */
  _cleanupGuardStatus() {
    try {
      const data = this._readCleanupGuard();
      const mappings = data && data.mappings && typeof data.mappings === "object" ? data.mappings : {};
      const out = {};
      let tripped = false;
      for (const [id, entry] of Object.entries(mappings)) {
        if (!entry || typeof entry !== "object") continue;
        const held = entry.held && typeof entry.held === "object" ? entry.held : null;
        if (held && Number(held.count) > 0) tripped = true;
        out[id] = {
          window: Array.isArray(entry.window) ? entry.window : [],
          last_verdict: String(entry.last_verdict || ""),
          held: held
            ? {
                at: Number(held.at) || 0,
                count: Number(held.count) || 0,
                ratio: Number(held.ratio) || 0,
                reason: String(held.reason || ""),
                sample: Array.isArray(held.sample) ? held.sample : [],
                failures: Array.isArray(held.failures) ? held.failures : [],
                force_rejected: held.force_rejected === true,
              }
            : null,
          forced_at: Number(entry.forced_at) || 0,
          forced_count_24h: this._cleanupForcedCount24h(entry),
        };
      }
      return {
        tripped,
        thresholds: {
          abs_floor: STRM_CLEANUP_ABS_FLOOR,
          ratio_max: STRM_CLEANUP_RATIO_MAX,
          cv_max: STRM_CLEANUP_CV_MAX,
          cv_min_mean: STRM_CLEANUP_CV_MIN_MEAN,
          window: STRM_CLEANUP_WINDOW,
        },
        mappings: out,
      };
    } catch (err) {
      return { tripped: false, error: String(err.message || err), mappings: {} };
    }
  }

  /** 1.6.8：强制放行本轮清理安全阀（整轮放行，不是逐条确认）。
   *  语义：我知道这批删除是正常的 → 立即触发一次同步，并对指定配对跳过三道闸。
   *  审计：run-log WARN + history（由 _runStrmMapping 在强制且本应被拦时写入）+ guard 里 forced_*。 */
  async strmCleanupForce(payload) {
    const data = payload || {};
    const mappingId = String(data.mapping_id || "").trim();
    try {
      this.recordLog(
        `收到强制清理请求（${mappingId || "全部配对"}）：本轮跳过清理安全阀`,
        "WARN", "STRM"
      );
      return await this.strmSync({ mapping_id: mappingId, force_cleanup: true });
    } catch (err) {
      console.error(`强制清理失败：${err.message}`);
      return error(`强制清理失败：${err.message}`);
    }
  }

  /** 1.7.7：待重建标记（只读判定 + 写入/清除）。标记存在期间：允许重建，禁止自动删网盘。 */
  _rebuildPending() {
    if (!this._rebuildPendingStore) {
      this._rebuildPendingStore = new RebuildPending({ dataDir: this.store.dir || this.store._dir || "" });
    }
    return this._rebuildPendingStore;
  }
  /** 待重建标记的来源（dismiss=用户点过放弃；deleted_intent=仅界面提示用）。 */
  _rebuildPendingReason(filePath) {
    try {
      const key = String(filePath || "");
      for (const item of this._rebuildPendingList()) {
        if (String(item && item.path) === key) return String(item.reason || "");
      }
      return "";
    } catch (err) {
      return "";
    }
  }

  _isRebuildPending(filePath) {
    try { return this._rebuildPending().has(filePath); } catch { return false; }
  }
  _markRebuildPending(paths, reason) {
    try {
      const added = this._rebuildPending().add(paths, reason);
      for (const p of Array.isArray(paths) ? paths : [paths]) {
        this._dualWriteProjection(p, "held", { reason: "待重建（" + String(reason || "") + "）", hold_until: Date.now() + 24 * 3600 * 1000 });
      }
      return added;
    } catch (err) {
      console.warn(`[STRM] 待重建标记写入失败：${err.message}`);
      return 0;
    }
  }
  _clearRebuildPending(filePath) {
    try {
      const cleared = this._rebuildPending().clear(filePath);
      if (cleared) this._dualWriteProjection(filePath, "live", { reason: "重建完成" });
      return cleared;
    } catch { return false; }
  }
  _rebuildPendingList() {
    try { return this._rebuildPending().list(); } catch { return []; }
  }

  // GET STRM 反向删除状态：前端状态行轮询（每 5s，仅 STRM 页签激活时）。
  async strmDeleteStatus() {
    // 两秒缓存：界面轮询很密，台账统计不必每次都全量重算（同步期间尤其明显）
    const nowMs = Date.now();
    if (this._strmDeleteStatusCache && nowMs - this._strmDeleteStatusCache.at < 2000) {
      return this._strmDeleteStatusCache.data;
    }
    try {
      const status = this._strmDeleteWatcher.status();
      // 1.6.11（#18）：台账成分可见 —— pending 里有多少"从未尝试执行（attempts==0）"。
      // 1.7.6：台账类待确认条目补网盘实况（只读列目录 + 60s 缓存），
      // 让界面能直接显示「网盘还在/已不在 + 大小」。
      status.intent_ledger = this._intentLedgerSummary();
      // E6：熔断阈值不再只写死在代码里——状态接口报出来，排查时知道为什么停
      status.breaker = {
        window_ms: STRM_BREAKER_WINDOW_MS,
        max_events: STRM_BREAKER_MAX_EVENTS,
      };
      await this._enrichConfirmCloud(status.confirm_queue);
      const result = ok(status);
      this._strmDeleteStatusCache = { at: Date.now(), data: result };
      return result;
    } catch (err) {
      return error(`读取联动删网盘状态失败：${err.message}`);
    }
  }

  /** 1.7.6：给确认队列里的「台账类」条目补网盘实况（只读，不触发任何删除）。 */
  async _enrichConfirmCloud(queue) {
    if (!queue || !Array.isArray(queue.items)) return;
    for (const item of queue.items) {
      if (!item || item.kind !== "ledger") continue;
      try {
        item.cloud = await this._confirmCloudStat(item.path, item);
      } catch (err) {
        item.cloud = { exists: null, size: 0, error: String(err.message || err) };
      }
    }
  }

  /** 逐级列网盘目录，确认该意图对应的网盘文件是否还在、多大。只读。 */
  async _confirmCloudStat(pathKey, entry) {
    const cache = this._confirmCloudCache;
    const hit = cache.get(pathKey);
    if (hit && Date.now() - hit.at < CONFIRM_CLOUD_TTL_MS) return hit.value;
    let value = { exists: null, size: 0, error: "" };
    try {
      const config = this.store.getConfig();
      const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
      const cloudDir = String(entry.cloud_dir || "");
      const cloudPath = String(entry.cloud_path || "");
      const srcOf = (m) => String((m && (m.source_name || m.source_path)) || "/").replace(/\/+$/, "") || "/";
      const mapping = mappings.find((m) => cloudPath && cloudPath.startsWith(srcOf(m) + "/"))
        || mappings.find((m) => String((m && m.source_cid) || "") === String(entry.source_cid || ""));
      if (!mapping) {
        value = { exists: null, size: 0, error: "找不到对应的 STRM 配对" };
      } else {
        const segments = relativeCloudSegments(srcOf(mapping), cloudDir);
        if (segments === null) {
          value = { exists: null, size: 0, error: "云目录不在配对源内" };
        } else {
          const client = this._getClient();
          let cid = String(entry.source_cid || mapping.source_cid || "0");
          let missing = false;
          for (const name of segments) {
            const rows = await client.getDirList(cid);
            const dir = (Array.isArray(rows) ? rows : []).find(
              (raw) => raw && typeof raw === "object" && U115Client._isDirectory(raw) && U115Client._itemName(raw) === name
            );
            if (!dir){ missing = true; break; }
            cid = String(U115Client._itemId(dir));
          }
          if (missing) {
            value = { exists: false, size: 0, error: "" };
          } else {
            const rows = await client.getDirList(cid);
            const pickcode = String(entry.pickcode || "");
            const wantedName = String(entry.name || path.basename(cloudPath));
            const file = (Array.isArray(rows) ? rows : []).find(
              (raw) => raw && typeof raw === "object" && !U115Client._isDirectory(raw) &&
                ((pickcode && itemPickcode(raw) === pickcode) || (!pickcode && U115Client._itemName(raw) === wantedName))
            );
            value = file
              ? { exists: true, size: parseInt(U115Client._itemSize(file) || 0, 10) || 0, error: "" }
              : { exists: false, size: 0, error: "" };
          }
        }
      }
    } catch (err) {
      value = { exists: null, size: 0, error: String(err.message || err).slice(0, 120) };
    }
    cache.set(pathKey, { at: Date.now(), value });
    return value;
  }

  /** 1.6.11（#18）：删除意图台账的成分摘要（只读，不做任何淘汰）。 */
  _intentLedgerSummary() {
    try {
      const ledger = this._intents();
      const now = Date.now();
      const pending = ledger.list({ state: "pending" });
      let oldest = 0;
      let neverAttempted = 0;
      for (const entry of pending) {
        const at = parseInt(entry && entry.recorded_at, 10) || 0;
        if (at && (oldest === 0 || at < oldest)) oldest = at;
        if ((parseInt(entry && entry.attempts, 10) || 0) === 0) neverAttempted += 1;
      }
      const total = (ledger.list({}) || []).length;
      return {
        total: total,
        pending: pending.length,
        pending_never_attempted: neverAttempted,
        oldest_pending_days: oldest ? Math.floor((now - oldest) / 86400000) : 0,
        retention_days: parseInt(this.store.getConfig().strm_intent_retention_days, 10) || 90,
        // 1.6.12：过期的 pending 只**转成终态 absent**（留痕、仍拦重建），不直接删除；
        // 真正的删除仍由既有裁剪规则（保留期 / max_entries）完成。
        auto_expire: false,
        expire_mode: "to_absent_only",
        pending_expirable: this._countExpirablePending(ledger),
      };
    } catch (err) {
      return { error: String(err.message || err) };
    }
  }

  // POST STRM 反向删除「立即处理」：跳过等待，处理全部 pending + failed 墓碑。
  async strmReverseRetry() {
    try {
      const config = this.store.getConfig();
      if (config.strm_reverse_delete !== true) {
        return error("联动删网盘未开启，请先打开开关");
      }
      const summary = await this._strmDeleteWatcher.retryPending();
      // D1：手动入口与定时轮互斥，忙时不排队、直接告诉用户稍后再试。
      if (summary.busy) return error(summary.message || "联动删网盘任务运行中，请稍后重试");
      // B4：状态接口 2s 缓存，写后必须失效，否则「立即处理」后界面还显示旧的待处理数
      this._strmDeleteStatusCache = null;
      this._confirmCloudCache.clear();
      return ok(summary, `处理完成：删除 ${summary.deleted}，跳过 ${summary.skipped}，失败 ${summary.failed}`);
    } catch (err) {
      return error(`联动删网盘处理失败：${err.message}`);
    }
  }

  // POST STRM 反向删除「待确认」处理：D13 扫描级（E2）缺失的唯一出口。
  // payload: { action: "confirm" | "dismiss", paths: [...] }
  //   confirm = 确认删除网盘（用户显式授权，才允许 deleteFile）
  //   dismiss = 放弃删除，撤销意图，下次同步重建 .strm（网盘不动）
  async strmDeleteResolve(payload) {
    try {
      const data = payload || {};
      const action = String(data.action || "").trim();
      if (action !== "confirm" && action !== "dismiss") {
        return error("未知的处理方式");
      }
      const paths = (Array.isArray(data.paths) ? data.paths : [])
        .map((value) => String(value || "").trim())
        .filter(Boolean);
      if (!paths.length) return error("没有选择要处理的条目");
      // 1.7.6：裸意图（台账 pending、无墓碑）也要能处理。
      //  - 放弃并重建：墓碑队列命中不到这类条目，直接撤销台账意图即可解除重建拦截；
      //  - 删除网盘：先按台账坐标补一条待确认墓碑，再交给既有 retryPending 执行器。
      if (action === "dismiss") {
        const summary = this._strmDeleteWatcher.dismissPending(paths);
        let revoked = 0;
        for (const p of paths) {
          try {
            if (this._intents().blocking(p) && this._reviveDeleteIntent(p)) revoked += 1;
          } catch { /* 单条失败不影响其它 */ }
        }
        summary.dismissed = (summary.dismissed || 0) + revoked;
        summary.revoked = revoked;
        // 1.7.7：放弃并重建 → 打「待重建」标记：允许重建，但自动删网盘必须停手，
        // 直到 .strm 真的写回来（或 24h 兜底过期）。
        summary.rebuild_pending = this._markRebuildPending(paths, "dismiss");
        // 1.7.9：抑制清单是同路径重建的第三道闸：不清掉它，用户点了「放弃并重建」仍然建不出来
        //        （真机现象：strm_once 报「跳过 1」，必须手工去查重页移除才能生成）。
        let suppressionRemoved = 0;
        for (const p of paths) {
          try {
            const entry = this._dupSuppressedEntry(p);
            if (!entry) continue;
            if (!this._dupSuppressRemove(p)) continue;
            suppressionRemoved += 1;
            try {
              this._dupAuditAppend({ at: new Date().toISOString(), action: "suppress_remove_dismiss", path: p,
                groupKey: String(entry.groupKey || ""), cloudDelete: String(entry.cloudDelete || "") });
            } catch { /* 审计写失败不影响主流程 */ }
          } catch (err) {
            console.warn(`[STRM] 放弃并重建时清理排除项失败 ${p}：${err.message}`);
          }
        }
        summary.suppression_removed = suppressionRemoved;
        // B4：放弃并重建改动了队列/意图，读缓存失效
        this._strmDeleteStatusCache = null;
        this._confirmCloudCache.clear();
        const suppressNote = suppressionRemoved > 0 ? `，并已一并清除 ${suppressionRemoved} 条对应的重复记录` : "";
        return ok(summary, `已放弃 ${summary.dismissed} 条，下次生成会重建${suppressNote}`);
      }
      const config = this.store.getConfig();
      if (config.strm_reverse_delete !== true) {
        return error("联动删网盘未开启，请先打开开关");
      }
      const promoted = this._promoteLedgerIntentsToTombstones(paths);
      const beforeTb = new Map();
      for (const p of paths) { try { const tb = this._strmDeleteWatcher.tombstoneFor(p); if (tb) beforeTb.set(p, tb); } catch { /* 忽略 */ } }
      const summary = await this._strmDeleteWatcher.retryPending(paths);
      summary.promoted = promoted;
      if (summary.deleted > 0) {
        for (const [p, tb] of beforeTb) {
          let still = null;
          try { still = this._strmDeleteWatcher.tombstoneFor(p); } catch { /* 忽略 */ }
          if (!still) { try { this._noteReverseDeletedForIndex(tb); } catch { /* 忽略 */ } }
        }
      }
      // B4：待确认处理改动了队列与网盘实况，两处缓存都要失效
      this._strmDeleteStatusCache = null;
      this._confirmCloudCache.clear();
      return ok(summary, `处理完成：删除 ${summary.deleted}，跳过 ${summary.skipped}，失败 ${summary.failed}`);
    } catch (err) {
      return error(`处理待处理删除失败：${err.message}`);
    }
  }

  /** 1.7.6：把「台账里有 pending 意图、但没有墓碑」的路径补成待确认墓碑。
   *  只补坐标可用的条目；补完由 retryPending 走既有执行器（不新写任何删除逻辑）。 */
  _promoteLedgerIntentsToTombstones(paths) {
    let promoted = 0;
    const watcher = this._strmDeleteWatcher;
    for (const p of paths) {
      try {
        if (watcher.tombstoneFor(p)) continue;
        const entry = this._intents().get(p);
        if (!entry || entry.state !== "pending") continue;
        if (!String(entry.pickcode || "") && !String(entry.cloud_dir || "")) continue;
        this._clearRebuildPending(p);   // 用户显式要删网盘 → 解除待重建标记
        watcher._addTombstone(p, entry, { origin: "snapshot", state: "pending_confirm", explicit: true });
        promoted += 1;
      } catch (err) {
        console.warn(`[STRM] 删除记录转待删除项失败 ${p}：${err.message}`);
      }
    }
    return promoted;
  }

  // ── STRM 基础地址：独立 302 播放中转端口（2026-09-18）──
  // 绕开 fnOS 网关对 /app/* 的强制认证；播放器直连本端口匿名取链。
  // 基础地址（strm_base_url）可由用户手动填写，仅取 host；端口自动补充 relay_port。
  _resolveStrmBaseUrl() {
    const host = this._relayHost();
    const port = this._relayPort();
    return `http://${host}:${port}`;
  }

  _relayPort() {
    // 应用设置（wizard 运行设置 / 前端 save_config）优先，其次环境变量，最后默认 3667
    const cfg = parseInt(this.store.getConfig().relay_port, 10);
    if (Number.isFinite(cfg) && cfg > 0 && cfg < 65536) return cfg;
    const p = parseInt(process.env.P115_RELAY_PORT || "3667", 10);
    return Number.isFinite(p) && p > 0 ? p : 3667;
  }

  // 302 监听端口唯一权威（FP-1）：main.js 启动与 save_config 动态重绑都经它取当前值。
  relayPort() {
    return this._relayPort();
  }

  _relayHost() {
    // 优先用已配置的 strm_base_url 里的 IP（用户手动填写，支持 http(s):// 前缀或裸 host）；
    // 否则取本机默认路由网卡 IP
    const configured = String(this.store.getConfig().strm_base_url || "").trim().replace(/\/+$/, "");
    if (configured) {
      try {
        const u = new URL(/^https?:\/\//i.test(configured) ? configured : `http://${configured}`);
        if (u.hostname) return u.hostname;
      } catch { this._probe?.("relay_host_parse"); /* 非法配置忽略，回退自动检测 */ }
    }
    const ifaces = require("node:os").networkInterfaces();
    // 优先真实网卡：跳过虚拟/容器/隧道网卡（docker0/bridge/tailscale 等），
    // 避免自动检测选中 docker0 等导致 STRM 地址不可达（2026-09-19 优化）
    const skip = /^(docker|veth|br-|virbr|kube|tailscale|tun|utun|tap|vnic|lo)/i;
    for (const name of Object.keys(ifaces)) {
      for (const info of ifaces[name] || []) {
        if (info.family === "IPv4" && !info.internal && !skip.test(name)) return info.address;
      }
    }
    // 兜底：全是虚拟网卡时退回到任意非内网 IPv4
    for (const name of Object.keys(ifaces)) {
      for (const info of ifaces[name] || []) {
        if (info.family === "IPv4" && !info.internal) return info.address;
      }
    }
    return "127.0.0.1";
  }

  // ── STRM 同步：扫描 115 目录树 -> 生成 .strm 文件（对齐插件 strm.py 语义）──
  // 后台化（1.4.7）：strmSync 只做校验 + 入队，立即返回 job_id；由 _strmRunLoop 串行消费。
  // 前端通过 strm_job 轮询进度、strm_cancel 协作式取消；一次性的 strmOnce 仍同步执行。
  async strmSync(payload) {
    payload = payload || {};
    this._strmTraceT0 = Date.now();
    this._strmTraceFiles = 0;
    try { this.recordLog(`[同步跟踪] 本轮开始（${payload.force ? "全量" : "增量"}）`, "INFO", "STRM"); } catch (e) {}
    const config = this.store.getConfig();
    const baseUrl = this._resolveStrmBaseUrl();
    if (!baseUrl) return error("无法确定 STRM 基础地址（请通过应用页面访问后再生成）");
    let mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
    const mappingId = String(payload.mapping_id || "").trim();
    if (mappingId) {
      mappings = mappings.filter((m) => String(m.id || "") === mappingId);
    }
    mappings = mappings.filter((m) => m && typeof m === "object" && m.enabled !== false);
    if (!mappings.length) return error("没有已启用的配对");
    // P2：全量只允许手动按钮触发；自动路径（定时/事件/补齐）请求 full 一律降级并告警
    const modeRaw = String(payload.mode || "").trim().toLowerCase();
    let mode = modeRaw === "full" ? "full" : "incremental";
    if (mode === "full" && payload.confirm_full !== true) {
      mode = "incremental";
      this.recordLog(
        "自动路径请求全量扫描已被降级为增量（全量只允许点「立即生成」触发）",
        "WARN", "STRM"
      );
    }
    // 排队允许并发提交：不再用 _strmBusy 拒绝，改为串行队列
    const job = this._strmCreateJob(mappings);
    this._strmJobCtx.set(job.id, {
      mappings,
      baseUrl,
      mode,
      incremental: config.strm_incremental !== false,
      mediaExts: extensionSet(config.upload_media_extensions),
      // 1.6.8：强制放行本轮清理安全阀（仅由 strm_cleanup_force 置 true）
      forceCleanup: payload.force_cleanup === true,
    });
    this._strmQueue.push(job);
    const queueLength = this._strmQueue.length;
    this.recordLog(`[STRM] 已加入生成队列 → 任务 #${String(job.id).split("-").pop()}（前面 ${Math.max(0, queueLength - 1)} 个）`, "INFO", "STRM");
    if (!this._strmWorkerActive) {
      this._strmWorkerActive = true;
      this._strmRunLoop().catch((err) => {
        // 兜底：队列消费者绝不以未捕获异常收场（unhandledRejection）
        this._strmWorkerActive = false;
        console.error(`STRM 队列执行异常：${err.message}`);
      });
    }
    return ok({ queued: true, job_id: job.id, queue: queueLength }, "已加入生成队列");
  }

  _strmDirsTotals() {
    try {
      return JSON.parse(fs.readFileSync(path.join(this.store.dir || this.store._dir || "", "strm_dirs_total.json"), "utf8")) || {};
    } catch { return {}; }
  }

  _strmRememberDirsTotal(mappingId, total) {
    try {
      const file = path.join(this.store.dir || this.store._dir || "", "strm_dirs_total.json");
      const cur = this._strmDirsTotals();
      cur[String(mappingId)] = Number(total) || 0;
      fs.writeFileSync(file, JSON.stringify(cur));
    } catch { /* 记录失败不影响同步 */ }
  }

  _strmCreateJob(mappings) {
    this._strmJobSeq += 1;
    return {
      id: `${Date.now()}-${this._strmJobSeq}`,
      state: "queued",
      createdAt: Date.now(),
      startedAt: null,
      finishedAt: null,
      mappingTotal: mappings.length,
      mappingIndex: 0,
      mappingName: "",
      phase: "scan",
      dirsScanned: 0,
      filesFound: 0,
      added: 0,
      updated: 0,
      removed: 0,
      skipped: 0,
      errors: 0,
      subtitles: 0,
      subtitles_skipped: 0,
      subtitles_errors: 0,
      scrapes: 0,
      scrapes_skipped: 0,
      scrapes_errors: 0,
      message: "",
    };
  }

  // 串行消费队列：一个任务执行完再取下一个。取消只影响当前任务，后续排队任务照常执行。
  async _strmRunLoop() {
    try {
      while (this._strmQueue.length) {
        const job = this._strmQueue.shift();
        const ctx = this._strmJobCtx.get(job.id);
        this._strmJobCtx.delete(job.id);
        if (!ctx) continue;
        // 上一个已结束任务让位：清掉它的延迟清理定时器，由本任务接管 _strmJob
        if (this._strmJob && this._strmJob.id !== job.id) {
          const prevTimer = this._strmJobClearTimers.get(this._strmJob.id);
          if (prevTimer) {
            clearTimeout(prevTimer);
            this._strmJobClearTimers.delete(this._strmJob.id);
          }
        }
        this._strmJob = job;
        job.state = "running";
        job.startedAt = Date.now();
        try {
          if (this._strmHeartbeat) clearInterval(this._strmHeartbeat);
          this._strmHeartbeat = setInterval(() => {
            const j = this._strmJob;
            if (!j || j.state !== "running") return;
            console.log(`[HEARTBEAT] phase=${j.phase} 目录 ${j.dirsScanned || 0} 媒体 ${j.filesFound || 0} 已用时 ${Math.round((Date.now() - (j.startedAt || Date.now())) / 1000)}s`);
          }, 5000);
        } catch { /* 心跳失败不影响任务 */ }
        // SYNC-TRACE：只观测，不影响任何判定
        job._trace = { t0: job.startedAt, lastFiles: 0, lastChangeAt: job.startedAt, cacheHits: 0, cacheMiss: 0 };
        try {
          const totals = this._strmDirsTotals();
          const first = (this._strmJobCtx.get(job.id) || {}).mappings || [];
          const mid = first[0] && first[0].id ? String(first[0].id) : "";
          job.dirsTotal = Number(totals[mid] || 0);
        } catch { /* 没有历史就不显示总数 */ }
        this.recordLog(`[同步跟踪] 本轮开始 job=${job.id} 配对=${job.mappingTotal} 个`, "INFO", "STRM");
        this._lastCleanupBlockedMessage = "";   // 1.7.8：每个任务开始清一次，避免串消息
        job.finishedAt = null;
        this._strmCancelFlag = false;   // 每个任务独立取消语义
        this._strmBusy = true;
        this._currentTaskId = job.id ? String(job.id) : null;
        try {
          // P1 方案 A：整批共用一份访问上限状态，首个 429 即中止本批，
          // 不再让每个请求各自重试。作用域结束由 runWithAccessLimitState 的 finally 还原。
          const limitClient = this._getClient();
          await limitClient.runWithAccessLimitState(
            limitClient.newAccessLimitState(),
            () => this._strmExecuteJob(job, ctx)
          );
        } catch (err) {
          job.state = "error";
          job.message = `STRM 生成异常：${err.message}`;
          console.error(`[STRM] 任务 ${job.id} 异常：${err.message}`);
        } finally {
          this._strmBusy = false;
          this._strmCancelFlag = false;
          this._currentTaskId = null;
          if (!job.finishedAt) job.finishedAt = Date.now();
          this._strmScheduleJobClear(job);
        }
      }
    } finally {
      this._strmWorkerActive = false;
      // 收尾竞态：入队恰发生在 finally 之前时，strmSync 看到 worker 活跃不会启动 → 这里补启
      if (this._strmQueue.length) {
        this._strmWorkerActive = true;
        this._strmRunLoop().catch((err) => {
          this._strmWorkerActive = false;
          console.error(`STRM 队列执行异常：${err.message}`);
        });
      }
    }
  }

  async _strmExecuteJob(job, ctx) {
    this._currentTaskId = job && job.id ? String(job.id) : this._currentTaskId;
    const totals = { added: 0, updated: 0, removed: 0, skipped: 0, errors: 0, subtitles: 0, subtitles_skipped: 0, subtitles_errors: 0, scrapes: 0, scrapes_skipped: 0, scrapes_errors: 0 };
    // 已完成配对的精确累计：进度回调负责实时展示，配对返回后再按返回值对账
    const settled = { added: 0, updated: 0, removed: 0, skipped: 0, errors: 0, subtitles: 0, subtitles_skipped: 0, subtitles_errors: 0, scrapes: 0, scrapes_skipped: 0, scrapes_errors: 0 };
    let riskMessage = "";
    const client = this._getClient();
    for (let i = 0; i < ctx.mappings.length; i += 1) {
      if (this._strmCancelled()) break;
      const mapping = ctx.mappings[i];
      job.mappingIndex = i + 1;
      job.mappingName = String(mapping.name || "");
      job.phase = "scan";
      const sourceCid = String(mapping.source_cid || "");
      const targetDir = String(mapping.target_dir || "");
      const [targetResolved, targetErr] = this._authorizedLocalPath(targetDir);
      if (targetResolved === null || !sourceCid) {
        totals.errors += 1;
        job.errors += 1;
        settled.errors += 1;
        console.warn(`[STRM] 配对 ${mapping.name} 无效：${targetErr || "源目录缺失"}`);
        continue;
      }
      console.log(`[STRM] 开始同步 ${mapping.name}: ${sourceCid} -> ${targetDir}`);
      try {
        const result = await this._runStrmMapping(
          client, mapping, sourceCid, targetResolved, ctx.baseUrl, ctx.incremental, ctx.mediaExts,
          (delta) => this._strmApplyProgress(job, delta),
          { forceCleanup: ctx.forceCleanup === true, mode: ctx.mode || "incremental" }
        );
        for (const key of STRM_COUNT_KEYS) {
          totals[key] += Number(result[key] || 0);
          settled[key] += Number(result[key] || 0);
        }
        // 以配对最终计数对账（覆盖进度回调的瞬时偏差：失败写入、sidecar 等）
        for (const key of STRM_COUNT_KEYS) job[key] = settled[key];
      } catch (err) {
        if (err instanceof U115AccessLimitError) {
          riskMessage = err.message;
          // 限流上抛时 _runStrmMapping 已把「本配对已完成部分」附在 err.partialCounts：
          // 先并回 totals/settled，再统一计 1 次限流错误，避免 totals 丢掉 added/errors 等部分计数。
          const partial = err.partialCounts && typeof err.partialCounts === "object" ? err.partialCounts : null;
          if (partial) {
            for (const key of STRM_COUNT_KEYS) {
              totals[key] += Number(partial[key] || 0);
              settled[key] += Number(partial[key] || 0);
            }
          }
          // P0-1：限流是「没做完」，不是「做完了」——必须计入错误，否则 job/历史都说 0 错误
          totals.errors += 1;
          job.errors += 1;
          settled.errors += 1;
          if (partial) {
            // 以本配对权威计数对账 job，保证 job 与 totals/历史口径一致（errors 仍为 N+1）。
            for (const key of STRM_COUNT_KEYS) job[key] = settled[key];
          }
          this._riskPause(err.message);
          break;
        }
        totals.errors += 1;
        job.errors += 1;
        // 保留该配对已上报的部分进度，作为后续配对的对账基线
        for (const key of STRM_COUNT_KEYS) settled[key] = Number(job[key]) || 0;
        console.warn(`[STRM] 配对 ${mapping.name} 同步异常：${err.message}`);
      }
    }
    job.phase = "finalize";
    const cancelled = this._strmCancelled();
    job.state = cancelled ? "cancelled" : (riskMessage ? "error" : "done");
    job.message = cancelled ? "STRM 生成已取消" : (riskMessage || this._lastCleanupBlockedMessage || "");
    job.finishedAt = Date.now();
    try { if (this._strmHeartbeat) { clearInterval(this._strmHeartbeat); this._strmHeartbeat = null; } } catch { /* 忽略 */ }
    const sideSummary =
      `字幕 ${totals.subtitles}/${totals.subtitles_skipped}/${totals.subtitles_errors}，` +
      `刮削 ${totals.scrapes}/${totals.scrapes_skipped}/${totals.scrapes_errors}`;
    const detail = `${cancelled ? "已取消，" : (riskMessage ? "限流中止（未完成），" : "")}新增 ${totals.added}，更新 ${totals.updated}，删除 ${totals.removed}，跳过 ${totals.skipped}，错误 ${totals.errors}；${sideSummary}`;
    const okFlag = !cancelled && totals.errors === 0;
    this._appendHistory({ ts: Date.now(), type: "strm", title: "STRM 生成", detail, ok: okFlag });
    const stateWord = cancelled ? "已取消" : (riskMessage ? "中止（未完成）" : "完成");
    if (job._trace) {
      const tr = job._trace;
      const totalMs = Date.now() - tr.t0;
      this.recordLog(`[同步跟踪] 队列任务结束 用时 ${Math.round(totalMs / 1000)}s 目录 ${job.dirsScanned} 文件 ${job.filesFound}` +
        ` filesFound 最后变化 ${Math.round((tr.lastChangeAt - tr.t0) / 1000)}s` +
        ` 90s缓存 命中 ${tr.cacheHits} / 未命中 ${tr.cacheMiss}`, "INFO", "STRM");
    }
    this.recordLog(`STRM 同步${stateWord}：${detail}`, okFlag ? "INFO" : "WARN", "STRM");
    this._flushSkipTrace?.("STRM 同步");
    this._currentTaskId = null;
    return totals;
  }

  // 保留已结束任务 10 分钟供前端轮询；下一个任务启动或超时后清理。
  // 定时器放在独立 Map（不挂 job 上），否则会被 strmJob() 的 JSON 响应序列化出去。
  _strmScheduleJobClear(job) {
    if (!job || !job.id) return;
    const timer = setTimeout(() => {
      this._strmJobClearTimers.delete(job.id);
      if (this._strmJob && this._strmJob.id === job.id) this._strmJob = null;
    }, 10 * 60 * 1000);
    if (timer && typeof timer.unref === "function") timer.unref();
    this._strmJobClearTimers.set(job.id, timer);
  }

  // 进度回调入口：只累加增量，任务对象是唯一事实源
  _strmApplyProgress(job, delta) {
    if (!job || !delta || typeof delta !== "object") return;
    if (delta.phase) job.phase = String(delta.phase);
    if (delta.dirsTotal != null) job.dirsTotal = Number(delta.dirsTotal) || 0;
    for (const key of STRM_COUNT_KEYS) {
      const value = Number(delta[key]);
      if (Number.isFinite(value) && value !== 0) job[key] = (Number(job[key]) || 0) + value;
    }
    const dirs = Number(delta.dirsScanned);
    if (Number.isFinite(dirs) && dirs !== 0) job.dirsScanned = (Number(job.dirsScanned) || 0) + dirs;
    const files = Number(delta.filesFound);
    if (Number.isFinite(files) && files !== 0) {
      job.filesFound = (Number(job.filesFound) || 0) + files;
      const tr = job._trace;
      if (tr && job.filesFound !== tr.lastFiles) {
        tr.lastFiles = job.filesFound;
        tr.lastChangeAt = Date.now();
        this.recordLog(`[同步跟踪] filesFound=${job.filesFound}（+${files}） 用时 ${Date.now() - tr.t0}ms`, "INFO", "STRM");
      }
    }
  }

  // 协作式取消：仅响应 strm_cancel 的后台任务取消标记
  _strmCancelled() {
    return this._strmCancelFlag === true;
  }

  strmJob() {
    return ok({ job: this._strmJob, queue: this._strmQueue.length });
  }

  strmCancel() {
    const running = this._strmJob && this._strmJob.state === "running";
    // C8：排在后面还没开始的任务也没必要再跑——一起取消，别让用户以为点了取消还会继续
    let dropped = 0;
    if (Array.isArray(this._strmQueue) && this._strmQueue.length) {
      for (const job of this._strmQueue) {
        try {
          job.state = "cancelled";
          job.message = "已取消（排队时未开始执行）";
          job.finishedAt = Date.now();
        } catch (err) { /* 单个失败不影响整体 */ }
      }
      dropped = this._strmQueue.length;
      this._strmQueue.length = 0;
    }
    if (running) {
      this._strmCancelFlag = true;
      this.recordLog(
        "收到 STRM 同步取消请求，正在停止…" + (dropped ? `（同时取消排队中的 ${dropped} 个任务）` : ""),
        "WARN", "STRM"
      );
      return ok({ cancelling: true, dropped }, "正在取消 STRM 生成…" + (dropped ? `（另有 ${dropped} 个排队任务已取消）` : ""));
    }
    if (dropped) {
      this.recordLog(`已取消排队中的 ${dropped} 个 STRM 任务（没有正在执行的任务）`, "INFO", "STRM");
      return ok({ cancelling: false, dropped }, `已取消排队中的 ${dropped} 个任务`);
    }
    return ok({ cancelling: false, dropped: 0 }, "当前没有正在执行的 STRM 任务");
  }

  /** 1.6.13：分段计时的容器。关闭时返回 null，所有记账点都被 `if (timing)` 跳过（零行为变化）。
   *  开销：每文件 2 次 Date.now()（9819 文件 ≈ 2 万次 ≈ 1–2 ms），可忽略。 */
  /** 启动完成后重置事件循环直方图：启动期的初始化开销不该算进服务期指标。 */
  resetLoopStats() {
    try { if (__loopHist) __loopHist.reset(); } catch (err) {}
  }

  /** M0：事件循环延迟（毫秒，自监控启动以来）。返回 null 表示监控不可用。 */
  _loopStats() {
    try {
      if (!__loopHist) return null;
      const toMs = (ns) => (Number(ns) || 0) / 1e6;
      return {
        p50: toMs(__loopHist.percentile(50)),
        p99: toMs(__loopHist.percentile(99)),
        max: toMs(__loopHist.max),
        mean: toMs(__loopHist.mean),
      };
    } catch (err) { return null; }
  }

  _strmTiming() {
    try {
      if (this.store.getConfig().strm_timing === false) {
        PERF.on = false;   // 1.6.14：关掉时连明细计数器一起停（零开销）
        return null;
      }
    } catch { /* 配置读不到 → 按开启处理 */ }
    PERF.on = true;   // 1.6.14：开启全局明细计数器（关闭时所有 perfAdd 直接 return）
    return {
      t0: Date.now(),
      perf0: perfSnapshot(),   // "其他"明细的基线（差值 = 本轮期间发生的明细耗时）
      scanMs: 0, scanN: 0,     // 扫描：getDirList
      writeMs: 0, writeN: 0,   // 写：stat + read + 比较 + 写入
      sideMs: 0, sideN: 0,     // 侧车：本地 stat 比对
      dlMs: 0, dlN: 0,         // 侧车：下载
      cleanMs: 0, cleanN: 0,   // 清理：walkRemove + 安全阀 + 删除 + 固定名
    };
  }

  /** 写文件阶段的文件操作超时（毫秒）。超时 = 存储卡住，跳过该文件、下一轮再处理。 */
  _strmFsTimeoutMs() {
    const raw = Number(this.store.getConfig().strm_fs_timeout_ms);
    if (Number.isFinite(raw) && raw >= 200 && raw <= 60000) return Math.round(raw);
    return 5000;
  }

  /** 异步文件操作 + 超时。超时抛 code=FS_TIMEOUT 的错误，由调用方跳过该文件。
   *  注意：底层调用无法真正取消（线程池里的那次 IO 还会跑完），但事件循环不再被堵。 */
  async _fsOp(promise, label) {
    const ms = this._strmFsTimeoutMs();
    let timer = null;
    const timeout = new Promise((resolve, reject) => {
      timer = setTimeout(() => {
        const err = new Error(`文件操作超时（${ms}ms）：${label}`);
        err.code = "FS_TIMEOUT";
        reject(err);
      }, ms);
    });
    try {
      return await Promise.race([promise, timeout]);
    } finally {
      if (timer) clearTimeout(timer);
    }
  }


  /** 只负责把一个媒体条目对应的附件（字幕/刮削）落盘；由写 .strm 之前的预扫调用。
   *  口径与原来逐个文件处理时完全一致：字幕按媒体名匹配、刮削按目录去重。 */
  async _copySidecarsForTarget(client, target, outName, sidecarMap, counts, sidecarFailed, sidecarScrapeDone, timing, report) {
    // 附带网盘 sidecar（字幕 + 刮削）：同目录匹配 → 下载/跳过/计数，播放器自动加载。
    // 无论 .strm 本次是否重写（内容一致跳过）都会检查 sidecar 自身状态：
    // 既有的 size 一致 → 跳过计数；缺失/不同 → 补下载（覆盖上次失败或后添加的附件）。
    const copySidecar =
      this.store.getConfig().strm_copy_sidecar ??
      this.store.getConfig().strm_add_subtitles !== false;
    if (copySidecar) {
      const relOut = String(outName).replace(/\\/g, "/");
      const dirKey = path.posix.dirname(relOut);
      const sidecars = sidecarMap.get(dirKey === "." ? "" : dirKey) || [];
      if (sidecars.length) {
        // 附属文件下载/跳过/失败同样计入任务进度（1.4.9 修复前端字幕/刮削数一直为 0）。
        const before = {
          subtitles: counts.subtitles,
          subtitles_skipped: counts.subtitles_skipped,
          subtitles_errors: counts.subtitles_errors,
          scrapes: counts.scrapes,
          scrapes_skipped: counts.scrapes_skipped,
          scrapes_errors: counts.scrapes_errors,
        };
        const base = path.basename(relOut).replace(/\.strm$/i, "").toLowerCase();
        const outDir = path.dirname(target.outputPath);
        for (const sidecar of sidecars) {
          if (sidecar.kind === "subtitle") {
            if (path.basename(sidecar.name).replace(/\.[^.]+$/, "").toLowerCase() !== base) continue;
            counts.subtitles_skipped += await this._copySidecarFile(client, sidecar, outDir, counts, "字幕", sidecarFailed, timing);
          } else {
            // 同一目录下所有媒体文件的 outDir 相同，刮削件的落盘路径也相同 → 每轮只处理一次。
            // 判据不影响"哪些文件会被复制"：原来命中过的，改完仍由该目录的第一个媒体文件复制。
            const scrapeKey = `${dirKey}\u0000${sidecar.pickcode || sidecar.name}`;
            if (sidecarScrapeDone.has(scrapeKey)) continue;
            sidecarScrapeDone.add(scrapeKey);
            counts.scrapes_skipped += await this._copySidecarFile(client, sidecar, outDir, counts, "刮削", sidecarFailed, timing);
          }
        }
        const delta = {
          subtitles: counts.subtitles - before.subtitles,
          subtitles_skipped: counts.subtitles_skipped - before.subtitles_skipped,
          subtitles_errors: counts.subtitles_errors - before.subtitles_errors,
          scrapes: counts.scrapes - before.scrapes,
          scrapes_skipped: counts.scrapes_skipped - before.scrapes_skipped,
          scrapes_errors: counts.scrapes_errors - before.scrapes_errors,
        };
        if (report && Object.values(delta).some((value) => value !== 0)) {
          report(Object.assign({ phase: "write" }, delta));
        }
      }
    }
  }

  /** 毫秒 → 人类可读（保留 1 位小数，够判断量级） */
  _fmtMs(ms) {
    const v = Math.max(0, Number(ms) || 0);
    if (v < 1000) return `${Math.round(v)}ms`;
    if (v < 60000) return `${(v / 1000).toFixed(1)}s`;
    return `${Math.floor(v / 60000)}m${Math.round((v % 60000) / 1000)}s`;
  }

  /** 输出一条汇总行（耗时 / 次数 / 单次均值），并原样返回 counts（便于替换 `return counts`）。 */
  _strmTimingDone(mapping, timing, counts) {
    if (!timing) return counts;
    try {
      const total = Date.now() - timing.t0;
      const avg = (ms, n) => (n > 0 ? Math.round(ms / n) : 0);
      const parts = [];
      parts.push(`总计 ${this._fmtMs(total)}`);
      parts.push(`扫描 ${this._fmtMs(timing.scanMs)}/${timing.scanN}次/${avg(timing.scanMs, timing.scanN)}ms`);
      parts.push(`写 ${this._fmtMs(timing.writeMs)}/${timing.writeN}个/${avg(timing.writeMs, timing.writeN)}ms`);
      parts.push(`侧车stat ${this._fmtMs(timing.sideMs)}/${timing.sideN}次/${avg(timing.sideMs, timing.sideN)}ms`);
      parts.push(`侧车下载 ${this._fmtMs(timing.dlMs)}/${timing.dlN}次/${avg(timing.dlMs, timing.dlN)}ms`);
      parts.push(`清理 ${this._fmtMs(timing.cleanMs)}/${timing.cleanN}轮/${avg(timing.cleanMs, timing.cleanN)}ms`);
      const known = timing.scanMs + timing.writeMs + timing.sideMs + timing.dlMs + timing.cleanMs;
      const p0c = timing.perf0 || {};
      const cloudMs = Math.max(0, (CLOUD.ms || 0) - (p0c.cloudMs || 0));
      const cloudN = Math.max(0, (CLOUD.n || 0) - (p0c.cloudN || 0));
      parts.push(`网盘等待 ${this._fmtMs(cloudMs)}/${cloudN}次(⊂扫描)`);
      parts.push(`其他 ${this._fmtMs(total - known)}`);
      const loop = this._loopStats();
      if (loop) parts.push(`事件循环 p99 ${Math.round(loop.p99)}ms/最大 ${Math.round(loop.max)}ms`);
      const line = `[STRM][timing] 配对 ${String((mapping && mapping.name) || "")} | ${parts.join(" | ")}`;
      console.log(line);

      // 1.6.14：把"其他"拆开。"账本/快照"是同步阻塞工作（可能来自定时器），会直接抬高墙钟时间；
      // "内容解析"⊂ 写段、"日志"可能与其它段重叠 —— 这两项只用于定位，不参与下面的求差。
      const p0 = timing.perf0 || {};
      const d = (k) => Math.max(0, (PERF[k] || 0) - (p0[k] || 0));
      const dn = (k) => Math.max(0, (PERF[k] || 0) - (p0[k] || 0));
      const books = d("recordsReadMs") + d("recordsWriteMs");
      const snaps = d("snapReadMs") + d("snapWriteMs");
      const matches = d("matchMs");
      const detail = [
        `记录读 ${this._fmtMs(d("recordsReadMs"))}/${dn("recordsReadN")}次`,
        `记录写 ${this._fmtMs(d("recordsWriteMs"))}/${dn("recordsWriteN")}次`,
        `快照读 ${this._fmtMs(d("snapReadMs"))}/${dn("snapReadN")}次`,
        `快照写 ${this._fmtMs(d("snapWriteMs"))}/${dn("snapWriteN")}次`,
        `侧车匹配 ${this._fmtMs(matches)}/${dn("matchN")}次`,
        `日志 ${this._fmtMs(d("logMs"))}/${dn("logN")}次`,
        `内容解析 ${this._fmtMs(d("parseMs"))}/${dn("parseN")}次(⊂写)`,
      ];
      const residual = Math.max(0, (total - known) - (books + snaps + matches));
      detail.push(`JSON合计 ${this._fmtMs(books + snaps)}`);
      const detailLine =
        `[STRM][timing] 明细 配对 ${String((mapping && mapping.name) || "")} | ` +
        detail.join(" | ") + ` | 其他未归类 ${this._fmtMs(residual)}`;
      console.log(detailLine);
      this.recordLog(
        `其他明细：${detail.join("；")}；其他未归类 ${this._fmtMs(residual)}` +
        `（配对 ${String((mapping && mapping.name) || "")}）`,
        "INFO", "STRM"
      );
      this.recordLog(
        `分段计时：${parts.join("；")}（配对 ${String((mapping && mapping.name) || "")}）`,
        "INFO", "STRM"
      );
    } catch (err) {
      console.warn(`[STRM] 分段计时输出失败（不影响同步）：${err.message}`);
    }
    return counts;
  }

  async _runStrmMapping(client, mapping, sourceCid, targetDir, baseUrl, incremental, mediaExts, progress, options) {
    // 本轮同步开始时刻：清理时晚于它的 .strm（或晚于它记账的记录）都算「本轮新增」，
    // 不参与失效清理——防止扫描 08:48 开始、09:32 秒传生成的新 .strm 被同一轮清理误删。
    const syncStartedAt = Date.now();
    // B3/R3-1：本轮开始时快照一次「正在重传的路径」，后续清理/记账统一跳过
    const busyPaths = this._retransferBusyPaths();
    // 事件循环让出：同步里有大量同步文件调用，连续跑会把接口一起堵住
    let lastYieldAt = Date.now();
    const yieldIfDue = async () => {
      if (Date.now() - lastYieldAt < 25) return;
      lastYieldAt = Date.now();
      await new Promise((resolve) => setImmediate(resolve));
    };
    const timing = this._strmTiming();   // 1.6.13：null = 关闭，后续全部 if (timing) 跳过
    const counts = { added: 0, updated: 0, removed: 0, skipped: 0, errors: 0, fs_timeout_skipped: 0, cleanup_skipped: 0, sidecars_removed: 0, sidecars_errors: 0, fixed_scrapes_removed: 0, fixed_scrapes_errors: 0, subtitles: 0, subtitles_skipped: 0, subtitles_errors: 0, scrapes: 0, scrapes_skipped: 0, scrapes_errors: 0 };
    const mappingId = String(mapping.id || sourceCid || "default");
    // 进度回调（可选）：只报增量，由调用方累计；回调异常绝不影响同步主流程
    const report = typeof progress === "function"
      ? (patch) => { try { progress(patch); } catch (err) { console.warn(`[STRM] 进度回调异常：${err.message}`); } }
      : null;
    // 源目录的云路径：账本核对要靠它把本地 .strm 对回云上的目录
    const sourcePath = await this._resolveSourcePath(client, mapping, sourceCid);
    // 1) 递归收集 115 目录树中的媒体文件（不依赖 cache，直接走 getDirList）
    const cloudFiles = [];   // { relPath, pickcode, name, size, mtime, cloudPath, cloudDir }
    // 网盘同目录附件收集（dirPrefix -> [{ name, pickcode, size }]）：字幕 → 播放器自动加载；
    // 刮削元数据（nfo/海报/背景等）→ 供播放器建立媒体库封面与简介。写 .strm 后按需下载。
    const sidecarMap = new Map(); // dirPrefix -> [{ name, pickcode, size, kind: "subtitle"|"scrape" }]
    const seenDirs = new Set();
    const stack = [{ cid: sourceCid, prefix: "", uet: 0 }];
    seenDirs.add(String(sourceCid));
    // P2 增量：本轮真正列过的网盘目录前缀（清理只在这些目录里动手）
    const mode = String((options && options.mode) || "incremental");
    const fullMode = mode === "full";
    const scannedPrefixes = new Set([""]);
    const skippedPrefixes = new Set();   // 因 uet 未变被跳过的网盘目录（其下不改判失效）
    const dirState = this._strmDirState;
    const stateKey = String(mappingId || sourceCid);
    let skippedCloudDirs = 0;
    // 1.6.3 W1：分页可能「静默不完整」（空 batch / 中途短页）。一旦客户端显式抛
    // U115IncompleteListingError，本轮必须整体放弃：不写回、不进清理、不删除任何东西。
    // 因为清理判定是「网盘没扫到 = 已失效」，拿部分列表当全集就是删有效 .strm 的入口。
    try {
    while (stack.length) {
      if (this._strmCancelled()) break;
      const current = stack.pop();
      const tScan = timing ? Date.now() : 0;
      const items = await client.getDirList(current.cid);
      if (timing) { timing.scanMs += Date.now() - tScan; timing.scanN += 1; }
      scannedPrefixes.add(String(current.prefix || ""));
      // P2：人账本轮看到的目录状态（uet + 子项数 + 清单指纹），供下一轮收敛
      try {
        const fp = fingerprintOf(
          items,
          (it) => U115Client._itemName(it),
          (it) => U115Client._itemSize(it) || 0,
          (it) => U115Client._itemMtime(it) || 0
        );
        const prevFp = dirState.fingerprintOfPrev(stateKey, current.cid);
        if (!fullMode && prevFp && prevFp !== fp && current.uet) {
          // uet 说没变但我们仍然进来了，且清单指纹变了 → 改名/移动，照常处理本目录
          console.log(`[STRM] 增量：目录清单指纹变化（uet 未变）→ 按已变更处理 cid=${current.cid}`);
        }
        dirState.remember(stateKey, current.cid, {
          uet: current.uet || 0,
          childCount: items.length,
          fingerprint: fp,
        });
      } catch (err) { this._skipTrace?.("STRM","记录目录状态","","S_STRM_DIR_STATE","目录状态记录失败，本轮按已变更处理"); /* 状态记录失败不影响同步 */ }
      if (report) {
        const mediaFound = (Array.isArray(items) ? items : []).filter((it) => {
          if (!it || typeof it !== "object") return false;
          if (U115Client._isDirectory(it)) return false;
          const nm = String(U115Client._itemName(it) || "");
          const ext = path.extname(nm).toLowerCase();
          return mediaExts.has(ext);
        }).length;
        report({ phase: "scan", dirsScanned: 1, filesFound: mediaFound });
      }
      if (this._strmTraceT0 && cloudFiles.length > (this._strmTraceFiles || 0)) {
        this._strmTraceFiles = cloudFiles.length;
        try {
          this.recordLog(`[同步跟踪] filesFound=${cloudFiles.length} 用时 ${Date.now() - this._strmTraceT0}ms 目录=${current.prefix || "/"}`,
            "INFO", "STRM");
        } catch (e) {}
      }
      for (const raw of items) {
        if (!raw || typeof raw !== "object") continue;
        const name = String(U115Client._itemName(raw) || "").trim();
        if (!name) continue;
        const itemId = U115Client._itemId(raw);
        if (U115Client._isDirectory(raw)) {
          if (itemId && !seenDirs.has(itemId)) {
            seenDirs.add(itemId);
            const childPrefix = current.prefix ? `${current.prefix}/${name}` : name;
            const childUet = U115Client._itemMtime(raw) || 0;
            let enter = true;
            try {
              enter = dirState.shouldEnter(stateKey, itemId, childUet, null, fullMode);
            } catch (err) { enter = true; }
            if (enter) stack.push({ cid: itemId, prefix: childPrefix, uet: childUet });
            else { skippedCloudDirs += 1; skippedPrefixes.add(childPrefix); }
          }
          continue;
        }
        const pickcode = String(raw.pc || raw.pickcode || raw.pick_code || "").trim();
        if (!pickcode) continue;
        const suffix = path.extname(name).toLowerCase();
        // 字幕/刮削附件单独收集：生成 STRM 时按同目录匹配，下载到本地供播放器加载
        if (SUBTITLE_EXT.has(suffix)) {
          const dirKey = current.prefix || "";
          if (!sidecarMap.has(dirKey)) sidecarMap.set(dirKey, []);
          sidecarMap.get(dirKey).push({
            name,
            pickcode,
            size: parseInt(U115Client._itemSize(raw) || 0, 10) || 0,
            kind: "subtitle",
          });
          continue;
        }
        // 刮削附件无条件收集为候选（不做匹配），待 cloudFiles 收集完成后统一过滤，
        // 消除对 getDirList 返回顺序的依赖（刮削先于媒体列出也不漏收集）。
        if ([".nfo", ".jpg", ".png", ".webp"].includes(suffix)) {
          const dirKey = current.prefix || "";
          if (!sidecarMap.has(dirKey)) sidecarMap.set(dirKey, []);
          sidecarMap.get(dirKey).push({
            name,
            pickcode,
            size: parseInt(U115Client._itemSize(raw) || 0, 10) || 0,
            kind: "scrape",
          });
          continue;
        }
        if (!suffix || !mediaExts.has(suffix)) continue;
        const relPath = current.prefix ? `${current.prefix}/${name}` : name;
        const cloudPath = sourcePath
          ? (sourcePath === "/" ? `/${relPath}` : `${sourcePath}/${relPath}`)
          : "";
        cloudFiles.push({
          relPath,
          name,
          pickcode,
          size: parseInt(U115Client._itemSize(raw) || 0, 10) || 0,
          mtime: parseInt(U115Client._itemMtime(raw) || 0, 10) || 0,
          cloudPath,
          cloudDir: cloudPath ? posixDirname(cloudPath) : "",
        });
      }
    }
    } catch (err) {
      if (err instanceof U115IncompleteListingError) {
        console.warn(
          `[STRM] 配对 ${mapping.name} 网盘目录分页不完整，本轮整体放弃判定（不写回/不清理/不删除）：${err.message}`
        );
        this.recordLog(
          `STRM 同步：配对 ${mapping.name} 网盘列表不完整，本轮已整体放弃（未删除任何文件）`,
          "WARN", "STRM"
        );
        counts.errors += 1;
        return this._strmTimingDone(mapping, timing, counts);
      }
      // 限流上抛时把本阶段已完成的计数带给上层合并，避免 totals 丢掉整个配对的部分成果。
      if (err instanceof U115AccessLimitError) err.partialCounts = Object.assign({}, counts);
      throw err;
    }
    // 扫描阶段被取消：不进入写入/清理，避免取消后仍产生新文件
    if (this._strmCancelled()) return this._strmTimingDone(mapping, timing, counts);

    // 刮削候选统一过滤：cloudFiles 已收集完毕，按同目录媒体 base 匹配（isScrapeSidecar），
    // 任一媒体命中即保留，全不匹配则移除。dirKey 语义：空字符串 = 根目录。
    const tMatch = PERF.on ? Date.now() : 0;
    console.log(`[TRANS] scan-done dirs=${scannedPrefixes.size} files=${cloudFiles.length} t=${Date.now()}`);
    const mediaBaseByDir = new Map();
    for (const f of cloudFiles) {
      const d = f.relPath.includes("/") ? f.relPath.slice(0, f.relPath.lastIndexOf("/")) : "";
      const base = path.basename(f.name).replace(/\.[^.]+$/, "").toLowerCase();
      if (!mediaBaseByDir.has(d)) mediaBaseByDir.set(d, new Set());
      mediaBaseByDir.get(d).add(base);
    }
    console.log(`[TRANS] media-index t=${Date.now()} dirs=${mediaBaseByDir.size}`);
    for (const [dirKey, candidates] of sidecarMap) {
      const kept = candidates.filter((candidate) => {
        if (candidate.kind !== "scrape") return true;
        const bases = mediaBaseByDir.get(dirKey) || new Set();
        return Array.from(bases).some((base) => isScrapeSidecar(candidate.name, base));
      });
      if (kept.length !== candidates.length) sidecarMap.set(dirKey, kept);
    }
    if (tMatch) perfAdd("matchMs", "matchN", tMatch);

    // 2) 生成 STRM 内容并写入目标目录（保持相对路径、.iso 特例对齐插件）
    // TOP4：文件名先 sanitize（防路径穿越）；同名不同扩展（a.mp4 / a.mkv → a.strm）
    // 会互相覆盖并被增量清理误删 → 冲突时保留原扩展（a.mp4.strm / a.mkv.strm），
    // 仍冲突再追加 -N 序号，保证一网盘文件对应唯一 .strm，绝不静默覆盖。
    console.log(`[TRANS] sidecar-filter t=${Date.now()}`);
    const expectedByRel = new Map();
    // 预处理：sanitize + 统计基础输出名出现次数（判定是否需要保留扩展去冲突）
    const __tPrep0 = Date.now();
    const prepared = cloudFiles.map((file) => {
      const sanRel = sanitizeStrmRel(file.relPath);
      return { file, sanRel, base: strmOutName(sanRel, false) };
    });
    console.log(`[TRANS] prep-map ${Date.now() - __tPrep0}ms`);
    const baseCount = new Map();
    for (const p of prepared) baseCount.set(p.base, (baseCount.get(p.base) || 0) + 1);
    // 稳定顺序：按 sanRel + pickcode 排序，保证冲突去重结果与遍历顺序无关（可复现）
    // 4096 条路径排序用 localeCompare 极慢（全量实测该段约 7.9 秒）；
    // 这里只需稳定可复现的顺序，直接用码点比较即可（同一进程内结果一致）。
    prepared.sort((a, b) => {
      if (a.sanRel === b.sanRel) {
        const pa = String(a.file.pickcode), pb = String(b.file.pickcode);
        return pa < pb ? -1 : (pa > pb ? 1 : 0);
      }
      return a.sanRel < b.sanRel ? -1 : 1;
    });
    console.log(`[TRANS] prep-sort-after ${Date.now() - __tPrep0}ms`);
    let __nameMs = 0;
    for (const { file, sanRel, base } of prepared) {
      if (!sanRel) { // 名称清洗后为空，跳过
        counts.errors += 1;
        if (report) report({ phase: "write", errors: 1 });
        continue;
      }
      // 同基础名多文件 → 保留原扩展以区分（a.mp4.strm / a.mkv.strm）
      const __tn = Date.now();
      let outName = baseCount.get(base) > 1 ? strmOutName(sanRel, true) : base;
      __nameMs += Date.now() - __tn;
      // 仍冲突（sanitize 后完全同名）→ 追加 -N 序号，杜绝静默覆盖
      if (expectedByRel.has(outName)) {
        const stem = outName.replace(/\.strm$/i, "");
        let n = 1;
        while (expectedByRel.has(`${stem}-${n}.strm`)) n += 1;
        outName = `${stem}-${n}.strm`;
      }
      const outputPath = path.join(targetDir, outName);
      // 防路径穿越兜底：输出必须落在 targetDir 内，否则丢弃
      const resolved = path.resolve(outputPath);
      if (resolved !== path.resolve(targetDir) && !resolved.startsWith(path.resolve(targetDir) + path.sep)) {
        counts.errors += 1;
        if (report) report({ phase: "write", errors: 1 });
        console.warn(`[STRM] 丢弃越界输出路径：${outName}`);
        continue;
      }
      const expires = this._redirectSignExpires(); // TTL（v2）
      const sign = this.buildRedirectSignature(file.pickcode, expires);
      const qs = new URLSearchParams({ pickcode: file.pickcode, file_name: file.name, expires, sign });
      // STRM 内容完全对齐插件 115 轻量助手（strm.py build_strm_url）：
      //   {base}/api/v1/plugin/P115LiteAssistant/redirect?pickcode=..&file_name=..&sign=..
      const content = `${baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?${qs.toString()}\n`;
      expectedByRel.set(outName, { content, outputPath, sign, file });
    }

    // 2.5) P0-4/P0-1：写回之前先对账。判据必须窄，否则会把「目录临时不可读」
    //      误判成「用户删除」，从而永久阻止重建：
    //        ① 只认本配对、本轮网盘确实扫描到的输出（expectedByRel）；
    //        ② 账本里有这条记录（首次生成不算删除）；
    //        ③ 输出根目录本轮可读（不可读=未挂载，整段跳过）；
    //        ④ 磁盘上确实没有这个文件。
    //      命中即落盘删除意图；写回循环据此跳过（关闭态同样生效）。
    //      必须在第 3 步之前做：一旦先写回，文件又「存在」了，第 5 步的
    //      existsSync 清理就再也发现不了这次删除（现象②的成因）。
    let intentBlocked = 0;
    try {
      let targetDirReadable = true;
      try { fs.readdirSync(targetDir); } catch { targetDirReadable = false; }
      if (targetDirReadable) {
        const recordsBeforeWrite = this._getStrmRecords();
        const recordByPath = new Map();
        for (const record of Object.values(recordsBeforeWrite)) {
          if (!record || typeof record !== "object") continue;
          if (String(record.mapping_id || "") !== mappingId) continue;
          const recordPath = String(record.path || "").trim();
          if (!recordPath) continue;
          try { recordByPath.set(path.resolve(recordPath), record); } catch { /* 忽略 */ }
        }
        // 性能：逐文件 existsSync 在 FUSE 上约 2.5ms/次，3067 个文件≈8 秒同步阻塞。
        // 改成 64 并发异步 access + 每批让出事件循环，页面不再被这段卡住。
        // 性能：3067 次逐文件 stat 在 FUSE 上约 8 秒；改为整树一次 readdir 建集合（约 70ms）。
        const existingPaths = new Set();
        const walkExisting = (dir) => {
          let list = [];
          try { list = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
          for (const ent of list) {
            const p = path.join(dir, ent.name);
            if (ent.isDirectory()) walkExisting(p);
            else existingPaths.add(path.resolve(p));
          }
        };
        walkExisting(targetDir);
        for (const target of expectedByRel.values()) {
          if (this._strmCancelled()) break;
          const outputPath = path.resolve(target.outputPath);
          if (existingPaths.has(outputPath)) continue;
          const record = recordByPath.get(outputPath);
          if (!record) continue;   // 首次生成，不是删除
          if (this._projectionBlocked(outputPath)) { intentBlocked += 1; continue; }
          if (this._recordDeleteIntent(outputPath, record, "sync")) intentBlocked += 1;
        }
      }
    } catch (err) {
      console.warn(`[STRM] 同步前删除意图对账失败（本轮按原逻辑写回）：${err.message}`);
    }
    if (intentBlocked > 0) {
      console.log(`[STRM] 同步前对账：${intentBlocked} 个投影已被删除，本轮不写回`);
    }

    // 3) 写文件（增量：内容一致或签名仍新鲜 → 跳过）
    const tombstoneSkipLogged = new Set();
    // 1.7.8：写失败明细（最多 20 条），供清理安全阀说明「为什么不能清理」。
    const writeFailures = [];
    let writeFailureCount = 0;
    // 1.6.5：本轮由 walkRemove（同步自身的失效清理）删掉的路径。它们是本应用删的，
    // 不是用户删的 —— 第 5 步的账本清理不得据此写删除意图（否则 revoff 被自清理污染）。
    const removedByCleanup = new Set();
    // 1.6.4 性能：刮削侧车每轮同步内按 (目录, 侧车) 去重。侧车落盘路径只由「同目录 + 文件名」
    // 决定，与触发它的媒体文件无关；原来每个媒体文件都把同目录全部侧车 stat/下载一遍
    // （O(媒体数 × 侧车数)），同一文件被反复 stat 并反复排队 download_link（1 QPS）。
    const sidecarScrapeDone = new Set();
    // 1.6.4 性能：失败负缓存（作用域＝本次同步，Set 随函数返回即失效，不落盘、不跨会话）。
    const sidecarFailed = new Set();
    // 1.10.x：先把封面/刮削/字幕全部落盘，再写 .strm。
    // 这样播放器扫到 STRM 时，同目录附件已经就位，不会出现「先有壳、后补图」。
    const createdDirs = new Set();
    let sidecarLimitErr = null;
    const copySidecarConfig =
      this.store.getConfig().strm_copy_sidecar ?? this.store.getConfig().strm_add_subtitles !== false;
    if (copySidecarConfig) {
      for (const [sideOutName, sideTarget] of expectedByRel) {
        if (this._strmCancelled() || sidecarLimitErr) break;
        await yieldIfDue();
        try {
          await this._copySidecarsForTarget(
            client, sideTarget, sideOutName, sidecarMap, counts, sidecarFailed, sidecarScrapeDone, timing, report
          );
        } catch (err) {
          // 上游限流不是「附件失败」：必须原样上抛，由任务终态统一记 error（与写 .strm 同口径）
          if (err instanceof U115AccessLimitError) {
            // 限流不在预扫阶段立即中断：.strm 写入是本地操作，跑完再统一上抛，
            // 这样计数口径与改造前一致（普通写失败照常累计，限流最后记 1 次）。
            sidecarLimitErr = err;
            break;
          }
          // 其它附件失败只影响附件，不挡 .strm 写入（与原行为一致：逐文件 try 里也是单独计数）
          counts.errors += 1;
          if (report) report({ phase: "write", errors: 1 });
          console.warn(`[STRM] 附件写入失败 ${sideTarget.outputPath}：${err.message}`);
        }
      }
    }
    console.log(`[TRANS] write-start expected=${expectedByRel.size} nameMs=${__nameMs} t=${Date.now()}`);
    for (const [outName, target] of expectedByRel) {
      if (this._strmCancelled()) break;
      await yieldIfDue();
      try {
        // 删除意图优先（墓碑 + 台账，四条重建通道共用同一判定）：
        // 用户删掉的 .strm 绝不写回，否则删除意图被同步复活。
        if (this._projectionBlocked(target.outputPath)) {
          counts.skipped += 1;
          this._skipTrace?.("STRM", "生成 STRM", target.outputPath, "S_TOMBSTONE_OR_INTENT", "有删除意图/墓碑，不写回");
          if (report) report({ phase: "write", skipped: 1 });
          if (!tombstoneSkipLogged.has(target.outputPath)) {
            tombstoneSkipLogged.add(target.outputPath);
            this._noteProjectionBlocked(target.outputPath, outName);
          }
          continue;
        }
        const tWrite = timing ? Date.now() : 0;
        let current = "";
        try {
          const dirKey = path.dirname(target.outputPath);
          if (!createdDirs.has(dirKey)) {
            await this._fsOp(fs.promises.mkdir(dirKey, { recursive: true }), "mkdir");
            createdDirs.add(dirKey);
          }
          // 直接读：不存在（ENOENT）按空内容处理，省掉一次 stat
          current = await this._fsOp(fs.promises.readFile(target.outputPath, "utf8"), "read");
          if (current.length >= 8192) current = "";   // 与原实现一致：超大内容视为无效，按需重写
        } catch (err) {
          if (err && (err.code === "ENOENT" || err.code === "EISDIR")) current = "";
          if (err && err.code === "FS_TIMEOUT") {
            // 存储卡住：跳过这个文件，下一轮同步再处理（不写、不删、不记账）
            counts.fs_timeout_skipped += 1;
            this._skipTrace?.("STRM", "生成 STRM", target.outputPath, "S_FS_TIMEOUT", "存储读取超时，下一轮再处理");
            if (timing) { timing.writeMs += Date.now() - tWrite; timing.writeN += 1; }
            console.warn(`[STRM] 文件操作超时，跳过 ${target.outputPath}：${err.message}（下一轮再处理）`);
            this.recordLog(
              "读取超时，已跳过该文件、下一轮同步再处理：" + path.basename(String(target.outputPath || "")),
              "WARN", "STRM"
            );
            continue;
          }
          /* 不存在或其它错误：按原逻辑当空内容处理 */
        }
        // 1.4.9：pickcode/基址一致且 expires 仍 >3 天 → 视为未变化。
        // 每日 expires 漂移不再触发全量重写，避免同步期间把用户删除的 .strm 复活。
        const writeSkip = current === target.content ||
          this._strmContentFresh(current, target.file.pickcode, baseUrl);
        if (timing) { timing.writeMs += Date.now() - tWrite; timing.writeN += 1; }
        if (writeSkip) {
          counts.skipped += 1;
          this._skipTrace?.("STRM", "生成 STRM", target.outputPath, "S_UNCHANGED", "内容未变化");
          if (report) report({ phase: "write", skipped: 1 });
        } else {
          if (incremental && current) {
            counts.updated += 1;
            if (report) report({ phase: "write", updated: 1 });
          } else if (!current) {
            counts.added += 1;
            if (report) report({ phase: "write", added: 1 });
          } else {
            // 全量同步 + 关增量：文件已存在且内容需重写，同样计为更新，避免漏计
            counts.updated += 1;
            if (report) report({ phase: "write", updated: 1 });
          }
          const tmp = `${target.outputPath}.${process.pid}.tmp`;
          try {
            const __tw = Date.now();
            await this._fsOp(fs.promises.writeFile(tmp, target.content), "write");
            const __wMs = Date.now() - __tw;
            if (__wMs > 2000) console.log(`[BLOCK] write ${target.outputPath} ${__wMs}ms`);
            const __tr = Date.now();
            await this._fsOp(fs.promises.rename(tmp, target.outputPath), "rename");
            const __rMs = Date.now() - __tr;
            if (__rMs > 2000) console.log(`[BLOCK] rename ${target.outputPath} ${__rMs}ms`);
          } catch (writeErr) {
            try { await fs.promises.unlink(tmp); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ }
            if (writeErr && writeErr.code === "FS_TIMEOUT") {
              counts.fs_timeout_skipped += 1;
              console.warn(`[STRM] 写入超时，跳过 ${target.outputPath}（下一轮再处理）`);
              this.recordLog(
                "写入超时，已跳过该文件、下一轮同步再处理：" + path.basename(String(target.outputPath || "")),
                "WARN", "STRM"
              );
              continue;
            }
            throw writeErr;
          }
        }
        // 1.7.7：该路径已存在于磁盘 → 重建完成，清掉「待重建」标记。
        if (this._isRebuildPending(target.outputPath)) {
          let existsNow = false;
          try { existsNow = fs.existsSync(target.outputPath); } catch { existsNow = false; }
          if (existsNow) this._clearRebuildPending(target.outputPath);
        }
      } catch (err) {
        counts.errors += 1;
        if (report) report({ phase: "write", errors: 1 });
        // P0-2 B1：上游限流不是「单个文件写入失败」。上面刚按普通失败记的 1 个错误
        // 必须先回退（净增 0），再上抛；否则 _strmExecuteJob 的限流分支会再 +1 → 双计。
        // 回退后由上层统一计一次：job.errors / totals.errors 各 +1，任务终态落 error。
        if (err instanceof U115AccessLimitError) {
          counts.errors -= 1;
          if (report) report({ phase: "write", errors: -1 });
          // 回退后再快照：本配对已完成的计数（含普通写失败）由上层并回 totals。
          err.partialCounts = Object.assign({}, counts);
          throw err;
        }
        // 1.9.10：写入失败的报错带上出错位置（栈第一帧），否则「name is not defined」这类
        //  ReferenceError 只有一句话，完全看不出是哪个变量在哪一行。
        const __frame = String(err && err.stack || "").split("\n").find((line) => /\bat .*\(?\//.test(line));
        console.warn(`[STRM] 写入失败 ${target.outputPath}：${err.message}${__frame ? "（" + __frame.trim() + "）" : ""}`);
        writeFailureCount += 1;
        if (writeFailures.length < 20) writeFailures.push(`${outName}：${err.message}`);
      }
    }
    // 审查第 1 条：写入失败按批聚合成一条 WARN 进记录（console 早就不入库，界面看不到）
    if (writeFailureCount > 0) {
      const reasons = new Map();
      for (const line of writeFailures) {
        const msg = String(line).split("：").slice(1).join("：") || String(line);
        reasons.set(msg, (reasons.get(msg) || 0) + 1);
      }
      const top = Array.from(reasons.entries()).sort((a, b) => b[1] - a[1]).slice(0, 3)
        .map(([msg, n]) => `${msg}${n > 1 ? "（" + n + " 次）" : ""}`).join("；");
      this.recordLog(
        `STRM 写入失败 ${writeFailureCount} 个（配对 ${mapping.name}）：${top}` +
          (writeFailures.length < writeFailureCount ? `；另有 ${writeFailureCount - writeFailures.length} 个同类未列出` : ""),
        "WARN", "STRM"
      );
    }

    // 预扫阶段的限流：等 .strm 循环跑完再上抛（计数口径与改造前一致）
    if (sidecarLimitErr) {
      sidecarLimitErr.partialCounts = Object.assign({}, counts);
      throw sidecarLimitErr;
    }
    // 写入阶段被取消：跳过失效清理与记账，已写文件由下次同步修正
    if (this._strmCancelled()) return this._strmTimingDone(mapping, timing, counts);

    // 4) 增量清理：删除目标目录中本配对产生的、网盘已不存在的 .strm。
    //    只碰「本配对拥有」的文件（记录里没有，或记录就属于本配对）：多条配对共用一个输出
    //    目录时，不能把别人生成的 STRM 当失效删掉。
    const records = this._getStrmRecords();
    const ownedByOthers = new Set();
    for (const record of Object.values(records)) {
      if (!record || typeof record !== "object") continue;
      if (String(record.mapping_id || "") === mappingId) continue;
      const owned = String(record.path || "").trim();
      if (owned) ownedByOthers.add(owned);
    }
    const recordsByPath = new Map();
    for (const record of Object.values(records)) {
      if (!record || typeof record !== "object") continue;
      const recordPath = String(record.path || "").trim();
      if (!recordPath) continue;
      try { recordsByPath.set(path.resolve(recordPath), record); } catch { /* 忽略非法路径 */ }
    }
    if (report) report({ phase: "finalize" });
    const tClean = timing ? Date.now() : 0;
    if (incremental) {
      // 1.6.8：把"边扫边删"改成"先收集候选 → 过三道安全阀 → 再统一删除"。
      // 未触发阀门时，下面的删除循环与 1.6.7 **逐条等价**（同一遍历顺序、同一计数、
      // 同一 noteSelfUnlink/noteSelfCleaned 登记、同一失败处理）。
      const cleanupCandidates = [];
      const walkCollect = (directory) => {
        if (this._strmCancelled()) return;
        let names;
        try { names = fs.readdirSync(directory); } catch { return; }
        for (const name of names) {
          if (this._strmCancelled()) return;
          const fullPath = path.join(directory, name);
          let st;
          try { st = fs.statSync(fullPath); } catch { continue; }
          if (st.isDirectory()) { walkCollect(fullPath); continue; }
          if (!st.isFile()) continue;
          if (!name.toLowerCase().endsWith(".strm")) continue;
          const relPart = path.relative(targetDir, fullPath).split(path.sep).join("/");
          if (expectedByRel.has(relPart)) continue;
          // P2 增量：本轮「因 uet 未变被跳过」的网盘目录，其下的文件不改判失效；
          // 网盘已经不存在、或从没出现在列表里的目录不算跳过 → 照旧按失效清理。
          if (!fullMode && skippedPrefixes.size) {
            const relDir = path.posix.dirname(String(relPart).replace(/\\/g, "/"));
            const dirKey = relDir === "." ? "" : relDir;
            let underSkipped = false;
            for (const p of skippedPrefixes) {
              if (dirKey === p || dirKey.startsWith(p + "/")) { underSkipped = true; break; }
            }
            if (underSkipped) continue;
          }
          if (ownedByOthers.has(fullPath)) continue;   // 别的配对的地盘，不碰
          // 本轮新增保护：本次同步开始前 5 秒内写入的 .strm，或本轮刚记账的记录，一律跳过。
          const record = recordsByPath.get(path.resolve(fullPath));
          const recordSyncedMs = record ? (parseInt(record.synced_at, 10) || 0) * 1000 : 0;
          if (st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS ||
              recordSyncedMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS) {
            counts.cleanup_skipped += 1;
            if (report) report({ phase: "finalize", cleanup_skipped: 1 });
            this._skipTrace?.("STRM", "清理失效 STRM", fullPath, "S_NEW_FILE_PROTECTION", "本轮新增，保护 5 秒");
            console.log(`[STRM] 清理跳过（本轮新增）：${relPart}`);
            continue;
          }
          cleanupCandidates.push({ fullPath, relPart });
        }
      };
      const __twc = Date.now();
      walkCollect(targetDir);
      if (Date.now() - __twc > 2000) console.log(`[BLOCK] cleanup-walk ${Date.now() - __twc}ms`);

      // 1.6.8 清理安全阀：① 本轮有 .strm 写失败 → 不清理；② 删除比例超阈值 → 不清理；
      // ③ 连续三次删除量 CV 不稳 → 不清理。三者任一触发都只"拦住并暴露"，绝不擅自删除。
      const guard = this._cleanupGuard(mappingId, {
        candidateCount: cleanupCandidates.length,
        expectedCount: expectedByRel.size,
        errors: counts.errors,
        failures: writeFailures.slice(0, 5),
        force: Boolean(options && options.forceCleanup),
        sample: cleanupCandidates.slice(0, 20).map((item) => item.relPart),
      });
      let sidecarCtx = null;
      // D6 统计（强制清理的独立核对结果），在下面的 else 分支里累加
      let verifiedGone = 0;
      let verifySkipped = 0;
      // 1.6.10：本轮"确实删掉过 .strm"的目录（去重）——只有这些目录才可能触发固定名清理
      const touchedDirs = new Set();
      if (guard.trip) {
        // ⚠️ 绝不能把这些条目塞进 pending_confirm / tombstones：
        //    那个队列的语义是「本地 .strm 已消失 → 人工确认后删【网盘】」；
        //    而清理要删的是【本地】.strm，方向完全相反。复用它 = 用户点"确认"就删网盘文件。
        // 1.7.8：写失败时 force 也放不过 —— 明确告诉用户「先排查再清理」，并带上失败样例。
        const failSample = Array.isArray(guard.failure_sample) ? guard.failure_sample.slice(0, 3) : [];
        const failNote = guard.reason === "fail_writes"
          ? `本轮有写操作失败，请先排查后再清理${failSample.length ? '（' + failSample.join('；') + '）' : ''}`
          : "可调 strm_cleanup_force 强制放行";
        this._lastCleanupBlockedMessage = guard.reason === "fail_writes"
          ? "本轮有写操作失败，请先排查后再清理"
          : "";
        const pct = (guard.ratio * 100).toFixed(2);
        console.warn(
          `[STRM] 清理被安全阀拦下：配对 ${mapping.name}，候选 ${guard.removed} 个（${pct}%），` +
          `原因 ${guard.reason}；本轮未删除任何文件；${failNote}`
        );
        this.recordLog(
          `清理被安全阀拦下：候选 ${guard.removed} 个（${pct}%），原因 ${guard.reason}；` +
          `未删除任何文件；${failNote}`,
          "WARN", "STRM"
        );
        try {
          this._appendHistory({
            ts: Date.now(), type: "strm", title: "清理被安全阀拦下",
            detail: `配对 ${mapping.name}：候选 ${guard.removed} 个（${pct}%），原因 ${guard.reason}（未删除任何文件；${failNote}）`,
            ok: false,
          });
        } catch (err) {
          console.warn(`[STRM] 清理审计历史写入失败：${err.message}`);
        }
      } else {
        if (guard.forced && guard.reason) {
          // 强制放行但仍记录"本应被拦"的理由与量级，供事后判断阀门是否误配
          this.recordLog(
            `强制放行清理：配对 ${mapping.name}，候选 ${guard.removed} 个（${(guard.ratio * 100).toFixed(2)}%），` +
            `本应因 ${guard.reason} 被拦；本次已跳过安全阀`,
            "WARN", "STRM"
          );
        }
        // 1.6.9：连带清理侧车（默认关）。只影响"删不删侧车"，**不影响安全阀口径**（仍只数 .strm）。
        const cleanupSidecars = this.store.getConfig().strm_cleanup_sidecars === true;
        sidecarCtx = cleanupSidecars
          ? {
              targetDir,
              syncStartedAt,
              counts,
              mediaExts,
              recordsByPath,
              candidateSet: new Set(cleanupCandidates.map((item) => path.resolve(item.fullPath))),
              survivingBasesByDir: new Map(),
              stats: { total: 0, maxPerMedia: 0, maxName: "" },
            }
          : null;
        // D6：强制清理跳过安全阀后，删哪些不能只信"本轮扫描没看到它"。
        // 每个候选都独立回查网盘：确认网盘确实没有这个媒体才删本地；查不到/查不动一律不删（fail-closed）。
        const forceVerify = Boolean(options && options.forceCleanup);
        let verifyBudget = forceVerify ? 200 : 0;
        verifiedGone = 0;
        verifySkipped = 0;
        for (const candidate of cleanupCandidates) {
          await yieldIfDue();
          const { fullPath, relPart } = candidate;
          if (forceVerify) {
            const rec = recordsByPath.get(path.resolve(fullPath));
            const cloudPath = rec ? String(rec.cloud_path || "").trim() : "";
            if (!cloudPath) {
              verifySkipped += 1;
              counts.cleanup_skipped += 1;
              if (report) report({ phase: "finalize", cleanup_skipped: 1 });
              this.recordLog("强制清理跳过（记录里没有网盘坐标，无法独立核对）：" + relPart, "WARN", "STRM");
              continue;
            }
            if (verifyBudget <= 0) {
              verifySkipped += 1;
              counts.cleanup_skipped += 1;
              if (report) report({ phase: "finalize", cleanup_skipped: 1 });
              continue;   // 超出本轮核对额度：剩下的留到下一轮
            }
            verifyBudget -= 1;
            let exists = null;
            try {
              const item = await client.getItem(cloudPath);
              exists = item ? true : false;
            } catch (err) {
              exists = null;    // 查不动 → 不删
            }
            if (exists === true) {
              verifySkipped += 1;
              counts.cleanup_skipped += 1;
              if (report) report({ phase: "finalize", cleanup_skipped: 1 });
              this.recordLog("强制清理跳过（网盘文件还在）：" + relPart, "WARN", "STRM");
              continue;
            }
            if (exists === null) {
              verifySkipped += 1;
              counts.cleanup_skipped += 1;
              if (report) report({ phase: "finalize", cleanup_skipped: 1 });
              this.recordLog("强制清理跳过（网盘核对失败，按不删处理）：" + relPart, "WARN", "STRM");
              continue;
            }
            verifiedGone += 1;
          }
          // B3/R3-1：正在重传的路径不算「网盘已删」，本轮清理跳过它
          if (busyPaths.size > 0 && busyPaths.has(fullPath)) {
            counts.cleanup_skipped += 1;
            if (report) report({ phase: "finalize", cleanup_skipped: 1 });
            console.log("[STRM] 重传进行中，跳过失效清理：" + relPart);
            continue;
          }
          try {
            // ⚠️ 顺序不能反：**先删侧车、再删 .strm**。
            //    反过来的话，一旦侧车删失败就再也找不到这个媒体的文件名线索 → 永久残留；
            //    而先删侧车失败时 .strm 还在，下一轮还会重试。
            if (sidecarCtx) this._removeMediaSidecars(sidecarCtx, candidate);
            // 本应用自己的增量清理：先打「应用自删（同步清理）」标签再删；
            // 同时登记给 _tick 的快照推断，并把路径记进本轮集合供账本清理豁免。
            this._noteSelfDelete(fullPath, "sync_cleanup");
            fs.unlinkSync(fullPath);
            removedByCleanup.add(path.resolve(fullPath));
            touchedDirs.add(path.dirname(fullPath));
            counts.removed += 1;
            if (report) report({ phase: "finalize", removed: 1 });
            this._cleanupSamples = this._cleanupSamples || [];
            if (this._cleanupSamples.length < 3) this._cleanupSamples.push(relPart);
          } catch (err) {
            this._clearSelfDelete(fullPath);
            counts.errors += 1;
            if (report) report({ phase: "finalize", errors: 1 });
            console.warn(`[STRM] 删除失败 ${relPart}：${err.message}`);
          }
        }
      }
      if (this._cleanupSamples && this._cleanupSamples.length) {
        this.recordLog(
          `[STRM] 失效清理：本轮删除 ${counts.removed} 个` +
            (this._cleanupSamples.length ? `（样本：${this._cleanupSamples.join("、")}）` : ""),
          "INFO", "STRM"
        );
        this._cleanupSamples = null;
      }
      if (Boolean(options && options.forceCleanup) && (verifiedGone || verifySkipped)) {
        this.recordLog(
          `强制清理：独立核对通过 ${verifiedGone} 个、跳过 ${verifySkipped} 个（网盘还在/核对失败/超出本轮额度）`,
          verifiedGone ? "INFO" : "WARN", "STRM"
        );
      }
      if (this._strmCancelled()) {
        // 1.6.5：取消恰好落在清理之后、第 5 步之前时，已删文件的记录还只在内存里。
        // 直接返回 → 记录不落盘 → 下一次关闭态扫描（每 30s）把「记录在、文件不在」补记成
        // source=sweep 意图（等于缺陷从另一条通道复现）。这里先按第 5 步同一口径清掉这些记录再落盘：
        // 只删记录、不写意图。
        if (removedByCleanup.size) {
          for (const key of Object.keys(records)) {
            const rec = records[key];
            const p = rec && typeof rec === "object" ? String(rec.path || "") : "";
            if (p && removedByCleanup.has(path.resolve(p))) delete records[key];
          }
          try {
            this._saveStrmRecords(records);
          } catch (err) {
            console.warn(`[STRM] 取消后清理记录失败（下次同步会补清）：${err.message}`);
          }
        }
        return this._strmTimingDone(mapping, timing, counts);
      }
      // 1.6.10：固定名刮削件（poster.jpg / fanart.jpg / movie.nfo / season*）
      // **只在「该目录（含子树）已经一个媒体都不剩」时才删**。放在这里是因为
      // "最后一个媒体"只有整个删除循环结束后才知道；上面取消分支已 return，故取消时整段跳过。
      if (sidecarCtx && touchedDirs.size) {
        const mediaExtSuperset = new Set([...DEFAULT_MEDIA_EXT_SUPERSET, ...(mediaExts || [])]);
        let dirsCleared = 0;
        for (const dir of touchedDirs) {
          try {
            const budget = { n: 0, errors: 0 };
            if (this._subtreeHasMedia(dir, mediaExtSuperset, 0, budget)) {
              // 判定中遇到读不动/stat 失败：计入 errors（可见），并且**不删**（fail-closed）
              if (budget.errors) counts.fixed_scrapes_errors += budget.errors;
              continue;
            }
            const n = this._removeFixedScrapes(dir, { counts, syncStartedAt, targetDir });
            if (n > 0) dirsCleared += 1;
          } catch (err) {
            counts.fixed_scrapes_errors += 1;
            console.warn(`[STRM] 固定名清理异常（不影响已删的 .strm）：${err.message}`);
          }
        }
        if (counts.fixed_scrapes_removed > 0 || counts.fixed_scrapes_errors > 0) {
          console.log(
            `[STRM] 固定名清理：删除${counts.fixed_scrapes_removed}，失败${counts.fixed_scrapes_errors}` +
            `（涉及${dirsCleared} 个目录）`
          );
          if (dirsCleared > FIXED_SCRAPE_MAX_DIRS || counts.fixed_scrapes_removed > FIXED_SCRAPE_MAX_FILES) {
            console.warn(
              `[STRM] 本轮在${dirsCleared} 个目录删除了固定名刮削件（共${counts.fixed_scrapes_removed} 个）；` +
              `若不符合预期，请检查配对路径与挂载状态`
            );
          }
        }
      }
      if (counts.removed > 0 || counts.cleanup_skipped > 0) {
        console.log(`[STRM] 失效清理：删除 ${counts.removed}，跳过本轮新增 ${counts.cleanup_skipped}`);
      }
      if (counts.sidecars_removed > 0 || counts.sidecars_errors > 0) {
        console.log(`[STRM] 连带清理侧车：删除 ${counts.sidecars_removed}，失败 ${counts.sidecars_errors}`);
        if (sidecarCtx && (counts.sidecars_removed > 50 || sidecarCtx.stats.maxPerMedia > 20)) {
          console.warn(
            `[STRM] 连带清理侧车数量偏多：本轮 ${counts.sidecars_removed} 个` +
            `（单条最多 ${sidecarCtx.stats.maxPerMedia} 个：${sidecarCtx.stats.maxName}）；` +
            `若不符合预期请检查 strm_cleanup_sidecars`
          );
        }
      }
    }

    if (timing) { timing.cleanMs += Date.now() - tClean; timing.cleanN += 1; }

    // 5) 记账：每个生成出来的 .strm 一条记录，媒体账本与网盘核对都读它。
    //    文件没换过（同一 pickcode）就保留上一轮的核对结果，不必重问 115。
    const nowSec = Math.floor(Date.now() / 1000);
    for (const [outName, target] of expectedByRel) {
      await yieldIfDue();
      // B3/R3-1：正在重传的路径不写回（避免半轮同步把旧身份写回去）
      // P0-6：原代码误用了未定义的 outPath（busyPaths 非空时抛 ReferenceError），改用本轮输出绝对路径
      if (busyPaths.size > 0 && busyPaths.has(target.outputPath)) {
        counts.skipped += 1;
        if (report) report({ phase: "finalize", skipped: 1 });
        continue;
      }
      this._upsertStrmRecord(records, {
        mapping_id: mappingId,
        mapping_name: String(mapping.name || ""),
        rel: outName,
        path: target.outputPath,
        name: target.file.name,
        size: target.file.size,
        mtime: target.file.mtime,
        pickcode: target.file.pickcode,
        cloud_path: target.file.cloudPath,
        cloud_dir: target.file.cloudDir,
        source_cid: String(sourceCid),
        source_path: String(mapping.source_path || mapping.source_name || ""),
        target_dir: String(targetDir),
        synced_at: nowSec,
      });
    }
    // 磁盘上已经不存在的记录：P0-1 先写删除意图（落盘成功），再清账本。
    // 反序（先清账本再记）会在中途失败时同时丢掉「文件没了」和「该删网盘」的证据。
    // 输出目录不可读（未挂载/权限变更）时整段跳过：existsSync 为 false 不代表用户删了。
    const __tSave0 = Date.now();
    let outDirReadable = true;
    try { fs.readdirSync(targetDir); } catch { outDirReadable = false; }
    if (!outDirReadable) {
      console.warn(`[STRM] 输出目录不可读，跳过记录清理与意图记录：${targetDir}`);
    }
    for (const key of outDirReadable ? Object.keys(records) : []) {
      const record = records[key];
      if (!record || typeof record !== "object") { delete records[key]; continue; }
      if (String(record.mapping_id || "") !== mappingId) continue;
      const owned = String(record.path || "");
      if (!owned) continue;
      let exists = true;
      try { exists = fs.existsSync(owned); } catch { exists = true; }
      if (exists) continue;
      // 1.6.5：同步自身的失效清理已经处理过这个文件 —— 只清账本记录，绝不写「用户删除」意图。
      if (removedByCleanup.has(path.resolve(owned))) { delete records[key]; continue; }
      if (!this._recordDeleteIntent(owned, record, "sync")) continue;   // 记账失败 → 保留记录
      delete records[key];
    }
    this._saveStrmRecords(records);
    if (Date.now() - __tSave0 > 500) console.log(`[BLOCK] 记录保存 ${Date.now() - __tSave0}ms（${Object.keys(records).length} 条）`);
    const __tFlush0 = Date.now();
    try {
      if (fullMode) dirState.markFull(Date.now());
      if (fullMode) this._strmRememberDirsTotal(mappingId, scannedPrefixes.size);
      if (Date.now() - __tFlush0 > 500) console.log(`[BLOCK] 目录状态落盘 ${Date.now() - __tFlush0}ms`);
      // 硬规则：全量生成结束后对齐两个账本的身份（只改 pickcode，以云端列目录为准）
      if (fullMode) {
        const __tAlign = Date.now();
        try { this._alignLedgerIdentities(); } catch { /* 对齐失败不影响同步结果 */ }
        if (Date.now() - __tAlign > 500) console.log(`[BLOCK] 身份对齐 ${Date.now() - __tAlign}ms`);
      }
      dirState.flush();
    } catch (err) { this._probe?.("strm_dir_state_flush"); /* 状态落盘失败不影响同步 */ }
    console.log(
      `[STRM][sync] mode=${mode} 目录 扫 ${scannedPrefixes.size}/跳 ${skippedCloudDirs}` +
        ` 文件 ${expectedByRel.size}`
    );
    if (this._strmTraceT0) {
      const ms = Date.now() - this._strmTraceT0;
      try {
        this.recordLog(`[同步跟踪] 本轮结束 用时 ${Math.round(ms / 1000)}s 目录 ${scannedPrefixes.size} 文件 ${expectedByRel.size}` +
          ` filesFound 最后变化 ${this._strmTraceFiles || 0} 90s缓存 命中 ${this._browseTraceHit || 0} / 未命中 ${this._browseTraceMiss || 0}`,
          "INFO", "STRM");
      } catch (e) {}
      this._strmTraceT0 = 0;
    }
    return this._strmTimingDone(mapping, timing, counts);
  }

  /**
   * 下载一个 sidecar 实体（字幕/刮削）到 STRM 同目录。
   * 跳过判定沿用「本地存在且 size 一致」；下载后核对字节数（截断下载会被拒绝）。
   * 返回 1 表示「跳过」（计入 skipped 计数），0 表示成功或失败（失败计入 errors）。
   */
  /** 1.6.9：从一条 .strm 反推它对应的媒体 base（小写）。推不出来返回 ""（调用方必须放弃删侧车）。
   *  优先级：① 账本 record.name（网盘真实文件名）→ 去最后一个扩展名；
   *          ② 磁盘名去 .strm 后，若仍以「已知媒体扩展名」结尾，再剥一层。
   *  ⚠️ 冲突/.iso 形态的 .strm 叫 "影片.mkv.strm"：只去 .strm 会得到 "影片.mkv"，
   *     而真正的同名侧车叫 "影片.nfo" —— 必须再剥一层媒体扩展名才命中。
   *  ⚠️ 剥不出来就返回 ""：宁可留残留，也不猜（猜错=删别人的文件）。 */
  _mediaBaseFromStrm(strmPath, record, mediaExts) {
    const fromRecord = String((record && record.name) || "").trim();
    if (fromRecord) {
      const dot = fromRecord.lastIndexOf(".");
      return dot > 0 ? fromRecord.slice(0, dot).toLowerCase() : fromRecord.toLowerCase();
    }
    const fileName = path.basename(String(strmPath || ""));
    if (!/\.strm$/i.test(fileName)) return "";
    let stem = fileName.replace(/\.strm$/i, "");
    const dot = stem.lastIndexOf(".");
    if (dot > 0) {
      const ext = stem.slice(dot).toLowerCase();
      if (!mediaExts || !mediaExts.has(ext)) return "";   // 剥不出来 → 不猜
      stem = stem.slice(0, dot);
    }
    return stem.trim().toLowerCase();
  }

  /** 1.6.9：从 .strm 推「完整媒体文件名」（如 影片.mkv），用于"完整前缀"匹配。
   *  账本优先；磁盘名只在"去 .strm 后仍带媒体扩展名"时可用，否则返回 ""（单扩展名推不出）。 */
  _mediaFullNameFromStrm(strmPath, record, mediaExts) {
    const fromRecord = String((record && record.name) || "").trim();
    if (fromRecord) return fromRecord.toLowerCase();
    const fileName = path.basename(String(strmPath || ""));
    if (!/\.strm$/i.test(fileName)) return "";
    const stem = fileName.replace(/\.strm$/i, "");
    const dot = stem.lastIndexOf(".");
    if (dot > 0 && mediaExts && mediaExts.has(stem.slice(dot).toLowerCase())) return stem.toLowerCase();
    return "";
  }

  /** 1.6.9：连带删除「只属于这个媒体」的侧车。
   *  范围（只有这三类可删）：
   *    ① base 同名：影片.nfo / 影片.jpg / 影片.png / 影片.webp / 影片.srt（字幕扩展名）
   *    ② base + 刮削后缀：影片-poster.jpg / 影片-fanart.png（SCRAPE_SUFFIXES）
   *    ③ 完整媒体名前缀：影片.mkv.nfo / 影片.mp4-poster.jpg（无歧义，优先放行）
   *  绝不删：FIXED_SCRAPE_NAMES（poster.jpg / fanart.jpg / movie.nfo / season*.jpg …）——
   *          这些是目录级/剧集级共用的，删掉等于毁掉整个目录的封面。
   *  护栏：同 base 仍有存活 .strm 时，①②一律跳过（同片多版本 a.mp4 / a.mkv 的现实场景）。
   *  失败语义：任何错误都只计数 + WARN，**绝不抛**（侧车是附带清理，不能阻断 .strm 删除）。
   *  注意：侧车不在 strm_records 账本里 → 不写意图、不动账本。 */
  _removeMediaSidecars(ctx, candidate) {
    const { targetDir, syncStartedAt, counts } = ctx;
    const strmPath = candidate.fullPath;
    try {
      const record = ctx.recordsByPath.get(path.resolve(strmPath));
      const base = this._mediaBaseFromStrm(strmPath, record, ctx.mediaExts);
      const fullName = this._mediaFullNameFromStrm(strmPath, record, ctx.mediaExts);
      if (!base && !fullName) return 0;      // 推不出来 → 一个都不删

      const dir = path.resolve(path.dirname(strmPath));
      const root = path.resolve(targetDir);
      if (dir !== root && !dir.startsWith(root + path.sep)) return 0;   // 防越界

      // 同 base 仍存活的 .strm（本轮要删的都不算存活）→ base 级匹配禁用
      let surviving = ctx.survivingBasesByDir.get(dir);
      if (!surviving) {
        surviving = new Set();
        let all = [];
        try { all = fs.readdirSync(dir); } catch { all = []; }
        for (const name of all) {
          if (!name.toLowerCase().endsWith(".strm")) continue;
          const full = path.resolve(path.join(dir, name));
          if (ctx.candidateSet.has(full)) continue;
          const sibBase = this._mediaBaseFromStrm(
            full, ctx.recordsByPath.get(full), ctx.mediaExts
          );
          if (sibBase) surviving.add(sibBase);
        }
        ctx.survivingBasesByDir.set(dir, surviving);
      }

      let names = [];
      try {
        names = fs.readdirSync(dir);
      } catch (err) {
        counts.sidecars_errors += 1;
        console.warn(`[STRM] 连带清理侧车：目录不可读 ${dir}：${err.message}`);
        return 0;
      }

      let removed = 0;
      for (const name of names) {
        const lower = name.toLowerCase();
        if (lower.endsWith(".strm")) continue;                       // 绝不碰别的投影
        if (FIXED_SCRAPE_NAMES.some((re) => re.test(name))) continue; // 固定名永远赢
        const ext = path.extname(name).toLowerCase();
        const isSub = SUBTITLE_EXT.has(ext);
        const isScrapeExt = ext === ".nfo" || ext === ".jpg" || ext === ".png" || ext === ".webp";
        if (!isSub && !isScrapeExt) continue;                        // 白名单外不删

        const full = path.join(dir, name);
        let st;
        try { st = fs.statSync(full); } catch { continue; }
        if (!st.isFile()) continue;                                  // 目录/符号链接不碰
        if (st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS) continue;  // 5 秒宽限

        const stem = name.slice(0, name.length - ext.length).toLowerCase();
        const isImageExt = ext === ".jpg" || ext === ".png" || ext === ".webp";
        const suffixOf = (prefix) => (stem.startsWith(prefix) ? stem.slice(prefix.length) : null);

        // ③ 完整媒体名前缀：影片.mkv.nfo / 影片.mp4-poster.jpg（无歧义，永远放行）
        let byFullName = false;
        if (fullName) {
          if (stem === fullName) {
            byFullName = true;
          } else {
            const sfx = suffixOf(`${fullName}-`);
            if (sfx !== null && isImageExt && SCRAPE_SUFFIXES.includes(sfx)) byFullName = true;
          }
        }

        // ①② base 级匹配：仅当同 base 没有存活投影时才允许
        let byBase = false;
        if (!surviving.has(base)) {
          if (stem === base) {
            byBase = true;
          } else {
            const sfx = suffixOf(`${base}-`);
            if (sfx !== null && isImageExt && SCRAPE_SUFFIXES.includes(sfx)) byBase = true;
          }
        }

        if (!byFullName && !byBase) continue;

        try {
          fs.unlinkSync(full);
          counts.sidecars_removed += 1;
          removed += 1;
          console.log(`[STRM] 连带删除侧车：${path.relative(targetDir, full)}`);
        } catch (err) {
          if (err && err.code === "ENOENT") {
            counts.sidecars_removed += 1;   // 并发/重试：已不存在视为成功
            removed += 1;
          } else {
            counts.sidecars_errors += 1;
            console.warn(`[STRM] 连带删除侧车失败 ${name}：${err.message}`);
          }
        }
      }
      if (removed > 0) {
        ctx.stats.total += removed;
        if (removed > ctx.stats.maxPerMedia) {
          ctx.stats.maxPerMedia = removed;
          ctx.stats.maxName = path.relative(targetDir, strmPath);
        }
      }
      return removed;
    } catch (err) {
      counts.sidecars_errors += 1;
      console.warn(`[STRM] 连带清理侧车异常（不影响 .strm 删除）：${err.message}`);
      return 0;
    }
  }

  /** 1.6.10：判断目录（含子树）里是否还存在媒体。**fail-closed**：
   *  readdir 抛错 / 符号链接 / 超深度 / 超条目 / lstat 失败 —— 一律返回 true（当作还有媒体）。
   *  ⚠️ 这与安全阀状态文件的 fail-open 是**相反**的策略，但两个都对：
   *     · 安全阀：宁可漏拦，也不能永久卡死（状态坏了就放行）；
   *     · 固定名判定：宁可少删，也不能多删（拿不准就当还有媒体）。
   *     请勿"统一"成同一种策略。
   *  为什么要递归：剧集根目录 `Show/` 里常常只有 poster.jpg + tvshow.nfo + `Season 01/`，
   *  根层一个 .strm 都没有。只看本层 → 判空 → 删掉整部剧的封面（不可逆）。 */
  _subtreeHasMedia(dir, mediaExt, depth, budget) {
    if (depth > FIXED_SCRAPE_SCAN_MAX_DEPTH) return true;         // 超深度 → 当作还有
    let names;
    try {
      names = fs.readdirSync(dir);
    } catch {
      budget.errors = (budget.errors || 0) + 1;                    // 读不动：计数 + 当作还有
      return true;
    }
    for (const name of names) {
      budget.n += 1;
      if (budget.n > FIXED_SCRAPE_SCAN_MAX_ENTRIES) return true;   // 超条目 → 当作还有
      const full = path.join(dir, name);
      let st;
      try {
        st = fs.lstatSync(full);                                  // lstat：不跟随符号链接
      } catch {
        budget.errors = (budget.errors || 0) + 1;                  // stat 失败：计数 + 当作还有
        return true;
      }
      if (st.isSymbolicLink()) return true;                       // 符链 → 当作还有（不猜）
      if (st.isDirectory()) {
        if (this._subtreeHasMedia(full, mediaExt, depth + 1, budget)) return true;
        continue;
      }
      if (!st.isFile()) continue;
      const lower = name.toLowerCase();
      if (lower.endsWith(".strm")) return true;                   // 投影 = 网盘还有这个媒体
      if (mediaExt.has(path.extname(lower))) return true;         // 真实媒体文件也算
    }
    return false;
  }

  /** 1.6.10：删除某个目录**本层**的固定名刮削件（poster.jpg / fanart.jpg / movie.nfo / season*）。
   *  只在"该目录子树已无媒体"时由调用方触发；不递归、不删目录、失败只计数不抛。 */
  _removeFixedScrapes(dir, ctx) {
    const { counts, syncStartedAt, targetDir } = ctx;
    let names;
    try {
      names = fs.readdirSync(dir);
    } catch (err) {
      counts.fixed_scrapes_errors += 1;
      console.warn(`[STRM] 固定名清理：目录不可读 ${dir}：${err.message}`);
      return 0;
    }
    let removed = 0;
    for (const name of names) {
      if (!FIXED_SCRAPE_NAMES.some((re) => re.test(name))) continue;   // 只认白名单
      const full = path.join(dir, name);
      let st;
      try {
        st = fs.lstatSync(full);
      } catch {
        counts.fixed_scrapes_errors += 1;
        continue;
      }
      if (!st.isFile()) continue;                                     // 目录/符链不碰
      if (st.mtimeMs >= syncStartedAt - STRM_SYNC_CLEANUP_GRACE_MS) continue;  // 5 秒宽限
      try {
        fs.unlinkSync(full);
        counts.fixed_scrapes_removed += 1;
        removed += 1;
        console.log(`[STRM] 目录已无媒体，清理固定名刮削件：${path.relative(targetDir, full)}`);
      } catch (err) {
        if (err && err.code === "ENOENT") {
          counts.fixed_scrapes_removed += 1;                          // 并发/重试：已不存在视为成功
          removed += 1;
        } else {
          counts.fixed_scrapes_errors += 1;
          console.warn(`[STRM] 固定名清理失败 ${name}：${err.message}`);
        }
      }
    }
    return removed;
  }

  async _copySidecarFile(client, sidecar, outDir, counts, label, failed, timing) {
    // 1.6.4：失败负缓存（`failed` 由调用方按「单次同步」持有，同步结束即丢弃，绝不跨会话）。
    // 键取 pickcode + 期望大小，而不是路径：网盘同名文件被替换后（pickcode / size 变）必须重试。
    // 命中说明这次同步里同一个侧车已经失败过，直接放弃，不再占 download_link 的 1 QPS 额度。
    const failKey = `${sidecar.pickcode || ""}\u0000${sidecar.size || 0}`;
    const outPath = path.join(outDir, sidecar.name);
    let skip = false;
    const tSide = timing ? Date.now() : 0;
    try {
      const st = fs.statSync(outPath);
      if (st.isFile() && st.size === sidecar.size) skip = true;
    } catch { /* 不存在则下载 */ }
    if (timing) { timing.sideMs += Date.now() - tSide; timing.sideN += 1; }
    if (skip) return 1;
    // 本地已一致 → 照常计「跳过」（上面的分支先返回），不受失败缓存影响；
    // 只有"这次同步已经下载失败过"才跳过重试，避免占住 download_link 的 1 QPS。
    if (failed && failed.has(failKey)) return 0;
    const tDl = timing ? Date.now() : 0;
    try {
      const __td = Date.now();
      await client.downloadFile(sidecar.pickcode, outPath, true, sidecar.size);
      const __dMs = Date.now() - __td;
      if (__dMs > 2000) console.log(`[BLOCK] sidecar-download ${outPath} ${__dMs}ms`);
      if (timing) { timing.dlMs += Date.now() - tDl; timing.dlN += 1; }
      if (sidecar.kind === "subtitle") counts.subtitles += 1;
      else counts.scrapes += 1;
      return 0;
    } catch (err) {
      // P0-2 B1：上游限流不是「单个附件下载失败」。这里吞掉会让整轮限流伪装成
      // 普通失败（任务 done），必须原样上抛给写回阶段与任务终态统一处理。
      if (err instanceof U115AccessLimitError) throw err;
      if (failed) failed.add(failKey);
      if (sidecar.kind === "subtitle") counts.subtitles_errors += 1;
      else counts.scrapes_errors += 1;
      console.warn(`[STRM] ${label}下载失败 ${sidecar.name}: ${err.message}`);
      return 0;
    }
  }

  /**
   * 源 115 目录的云路径。配对里存了面包屑就直接用；没存就现场问一次
   * （每次同步只多一个请求，换来记录里带上云目录 —— 网盘核对全靠它）。
   */
  async _resolveSourcePath(client, mapping, sourceCid) {
    const stored = String((mapping && (mapping.source_path || mapping.source_name)) || "").trim();
    if (stored.startsWith("/")) return stored.replace(/\/+$/, "") || "/";
    if (String(sourceCid) === "0") return "/";
    try {
      const item = await client.getItemById(String(sourceCid));
      const resolved = item ? String(item.path || "").trim() : "";
      if (resolved.startsWith("/")) return resolved.replace(/\/+$/, "") || "/";
    } catch (err) {
      console.warn(`[STRM] 解析源目录云路径失败（${sourceCid}）：${err.message}`);
    }
    return "";
  }

  // ── STRM 记录读写 ──
  /** 统一写入/更新一条 .strm 账本（key=mappingId:rel）。
   * 同一 pickcode 视为同一文件，保留上一轮核对结果；换文件则清空核对状态。 */
  /** 上传成功后把「该本地路径」的网盘身份刷新成新值（重传覆盖会让 pickcode 变）。
   *  幂等：值没变就不写盘；失败只记日志、绝不删原记录。 */
  /** 上传成功后要写进台账的身份事实：name / pickcode / size / mtime。
   *  fileItem 里只有 id 和 pickcode，size/mtime 以本地文件为准（上传成功即字节一致）。 */
  /** 上传前把该目录里「同名旧文件」改名让位（不删除，可回滚）。 */
  /** 硬规则：全量生成结束后，上传台账与 strm_records 的 pickcode 必须一致。
   * 以 strm_records（= 云端列目录拿到的真实身份）为准，回写上传台账里过期的身份。
   * 只改 pickcode 字段，不动大小/时间/路径。 */
  _alignLedgerIdentities() {
    let changed = 0;
    const samples = [];
    try {
      const config = this.store.getConfig();
      const strm = this.store.getStrmRecords() || {};
      const upStore = this.store.getUploadRecords();
      const up = upStore && typeof upStore.toDict === "function" ? upStore.toDict() : null;
      if (!up) return { changed: 0, samples };
      const srcRoots = (config.upload_mappings || [])
        .filter((m) => m && m.enabled !== false)
        .map((m) => String(m.source || "").replace(/\/+$/, ""))
        .filter(Boolean);
      const byLocalPath = new Map();
      const byNameSize = new Map();   // 兜底：同名+同大小（唯一时才用）
      for (const rec of Object.values(strm)) {
        if (!rec || typeof rec !== "object") continue;
        const pc = String(rec.pickcode || "");
        const rel = String(rec.rel || "");
        const name = String(rec.name || "");
        if (!pc || !rel || !name) continue;
        const relDir = rel.includes("/") ? rel.slice(0, rel.lastIndexOf("/")) : "";
        for (const root of srcRoots) {
          byLocalPath.set(root + "/" + (relDir ? relDir + "/" : "") + name, pc);
        }
        const nk = name.toLowerCase() + "|" + (Number(rec.size) || 0);
        if (byNameSize.has(nk)) byNameSize.set(nk, null);   // 多个同名同大小 → 不猜
        else byNameSize.set(nk, pc);
      }
      const stamp = new Date().toISOString();
      for (const [filePath, rec] of Object.entries(up)) {
        if (!rec || typeof rec !== "object") continue;
        let want = byLocalPath.get(filePath);
        if (!want) {
          const nk = path.basename(filePath).toLowerCase() + "|" + (Number(rec.size) || 0);
          want = byNameSize.get(nk) || "";
        }
        if (!want) continue;
        if (String(rec.pickcode || "") === want) continue;
        if (samples.length < 5) samples.push({ path: filePath, from: String(rec.pickcode || ""), to: want });
        upStore.updateMetadata(filePath, { pickcode: want, identity_status: "aligned", identity_aligned_at: stamp });
        changed += 1;
      }
      if (changed) {
        this.store.saveUploadRecords(upStore);
        this.recordLog(`全量生成后身份对齐：回写 ${changed} 条上传记录的文件编号（以云端列目录为准）`, "WARN", "UPLOAD");
      }
    } catch (err) {
      this.recordLog("全量生成后身份对齐失败：" + err.message, "WARN", "UPLOAD");
    }
    return { changed, samples };
  }

  /** 上传响应里的 pickcode 有两种编码：17 位（与列目录一致）和 24 位十六进制（对不上）。
   * 只有 17 位才写台账；24 位留空，等下一次列目录按「同名 + 同大小」回填，避免身份永远对不上。 */
  _pickcodeForLedger(raw) {
    const pc = String(raw || "").trim();
    if (!pc) return "";
    if (/^[0-9a-fA-F]{24}$/.test(pc)) return "";
    return /^[0-9A-Za-z]{17}$/.test(pc) ? pc : "";
  }

  /** 用一次已有的目录列表，把台账里「身份为空/24 位」的记录按 同名+同大小 回填成真实 17 位 id。 */
  _reconcileRecordIdentity(records, filePath, localName, items, localSize) {
    if (!records || !items || !Array.isArray(items)) return false;
    const rec = records.get ? records.get(filePath) : null;
    if (!rec || typeof rec !== "object") return false;
    const cur = String(rec.pickcode || "");
    if (cur && !/^[0-9a-fA-F]{24}$/.test(cur)) return false;   // 已经是正常身份
    const size = Number(localSize || rec.size || 0);
    const same = items.filter((it) => it && typeof it === "object" &&
      U115Client._isDirectory(it) !== true && U115Client._itemName(it) === String(localName || "") &&
      (!size || Number(U115Client._itemSize(it) || 0) === size));
    if (same.length !== 1) return false;   // 多个候选不猜
    const pc = this._pickcodeForLedger(itemPickcode(same[0]));
    if (!pc) return false;
    records.updateMetadata(filePath, { pickcode: pc });
    return true;
  }

  async _parkCloudDuplicate(client, dirId, localName, options) {
    const name = String(localName || "");
    if (!dirId || !name) return { ok: true, dirId: "", parked: null, skipped: true };
    const items = await client.getDirList(dirId);
    const same = (Array.isArray(items) ? items : []).filter(
      (it) => it && typeof it === "object" && U115Client._isDirectory(it) !== true &&
        U115Client._itemName(it) === name
    );
    if (same.length === 0) return { ok: true, dirId: dirId, parked: null, listing: Array.isArray(items) ? items : [] };
    // 复用这次目录列表做身份冲突判定（不再多发一次请求，保证上传不变慢）：
    // 调用方给 onSameName 时，先问一句再决定要不要让位。
    const onSameName = options && typeof options.onSameName === "function" ? options.onSameName : null;
    if (onSameName && same.length >= 1) {
      const remote = same.length === 1 ? same[0] : null;
      const remotePickcode = remote ? String(itemPickcode(remote) || "") : "";
      let verdict = null;
      try {
        verdict = await onSameName(remote, remotePickcode, same.length);
      } catch (err) {
        verdict = { proceed: true };   // 判定本身出错就走原路径，绝不因此卡住上传
      }
      if (verdict && verdict.proceed === false) {
        return {
          ok: false,
          deferred: true,
          dirId: dirId,
          parked: null,
          reason: String(verdict.reason || "identity_conflict"),
          remotePickcode: remotePickcode,
          policy: String(verdict.policy || ""),
        };
      }
    }
    if (same.length > 1) {
      return {
        ok: false,
        dirId: dirId,
        parked: null,
        reason: "目录里已有 " + same.length + " 个同名文件，无法确定要换哪个，已中止（未删除任何文件）",
      };
    }
    const target = same[0];
    const id = String(U115Client._itemId(target) || "");
    if (!id) return { ok: false, dirId: dirId, parked: null, reason: "同名文件缺少文件 ID" };
    const backupName = name + ".p115-old-" + Date.now() + ".tmp";
    await client.renameItem(id, backupName);
    return {
      ok: true,
      dirId: dirId,
      parked: { id: id, backupName: backupName, pickcode: String(itemPickcode(target) || "") },
      listing: Array.isArray(items) ? items : [],
    };
  }

  /** 上传失败 → 把让位的旧文件改回原名（新文件已出现时不动，避免反而造出同名两份）。 */
  async _restoreParkedDuplicate(client, dirId, parked, localName) {
    if (!parked || !parked.id) return { restored: false, reason: "no_parked" };
    try {
      const items = await client.getDirList(dirId);
      const occupied = (Array.isArray(items) ? items : []).some(
        (it) => it && typeof it === "object" && U115Client._isDirectory(it) !== true &&
          U115Client._itemName(it) === String(localName || "")
      );
      if (occupied) {
        this.recordLog(
          "上传失败但目录里已存在同名文件，旧文件保持改名状态 " + parked.backupName + "（未删除）",
          "ERROR", "UPLOAD"
        );
        return { restored: false, reason: "occupied" };
      }
      await client.renameItem(parked.id, String(localName || ""));
      return { restored: true };
    } catch (err) {
      this.recordLog(
        "恢复旧文件名失败：" + parked.backupName + "（" + ((err && err.message) || err) + "），文件未删除，请手工改回",
        "ERROR", "UPLOAD"
      );
      return { restored: false, reason: String((err && err.message) || err) };
    }
  }

  /** 上传成功 → 删掉让位的旧文件，并自校验「该目录下只有一个同名文件」。 */
  async _finalizeParkedDuplicate(client, dirId, parked, localName, result) {
    const name = String(localName || "");
    if (parked && parked.id) {
      try {
        await client.deleteFile([parked.id]);
      } catch (err) {
        this.recordLog(
          "旧文件删除失败：" + parked.backupName + "（" + ((err && err.message) || err) +
            "）；新文件已上传，旧文件仍以改名形式保留",
          "ERROR", "UPLOAD"
        );
      }
    }
    if (!dirId || !name) return { verified: false, reason: "no_dir" };
    try {
      const items = await client.getDirList(dirId);
      const same = (Array.isArray(items) ? items : []).filter(
        (it) => it && typeof it === "object" && U115Client._isDirectory(it) !== true &&
          U115Client._itemName(it) === name
      );
      const newPick = String((result && result.fileItem && result.fileItem.pickcode) || "");
      if (same.length !== 1) {
        this.recordLog(
          "上传后自校验失败：" + name + " 在网盘有 " + same.length +
            " 个同名文件（应为 1），已保留现场未删除任何文件",
          "ERROR", "UPLOAD"
        );
        return { verified: false, reason: "count=" + same.length };
      }
      const only = String(itemPickcode(same[0]) || "");
      // 115 上传接口与列目录返回的标识是两种编码，不能直接字面比较：
      // 同形才比身份；不同形只按「同名数量」判定，并留一条 WARN 便于排障。
      if (newPick && only && only !== newPick) {
        this.recordLog(
          "上传后自校验：" + name + " 同名数量正确（1 个），但两种接口的身份编码不同（" + only + " / " + newPick +
            "），按数量判定通过",
          "WARN", "UPLOAD"
        );
        return { verified: true, count: 1, pickcode_forms_differ: true };
      }
      return { verified: true, count: 1 };
    } catch (err) {
      this.recordLog(
        "上传后自校验无法执行：" + name + "（" + ((err && err.message) || err) + "），未做任何删除",
        "WARN", "UPLOAD"
      );
      return { verified: false, reason: String((err && err.message) || err) };
    }
  }

  _uploadedFileFacts(filePath, result) {
    const item = (result && result.fileItem) || {};
    let size = parseInt((item && item.size) || 0, 10) || 0;
    let mtime = parseInt((item && item.mtime) || 0, 10) || 0;
    if (!size || !mtime) {
      try {
        const st = fs.statSync(String(filePath || ""));
        if (!size) size = Number(st.size) || 0;
        if (!mtime) mtime = Math.round(Number(st.mtimeMs) || 0);
      } catch (err) { /* 源文件已被删（如上传后删源）：保持 0，等下次同步补 */ }
    }
    return {
      name: path.basename(String(filePath || "")),
      pickcode: String((item && item.pickcode) || ""),
      size: size,
      mtime: mtime,
    };
  }

  _syncStrmIdentityForPath(localPath, identity) {
    const info = identity && typeof identity === "object" ? identity : {};
    let target = "";
    try{  target = path.resolve(String(localPath || "")); } catch (err){  target = ""; }
    if (!target) return{  updated: 0, reason: "no_path" };
    const nextPick = String(info.pickcode || "");
    if (!nextPick) return{  updated: 0, reason: "no_pickcode" };
    let updated = 0;
    try {
      const records = this._getStrmRecords();
      const nowSec = Math.floor(Date.now() / 1000);
      for (const key of Object.keys(records)) {
        const rec = records[key];
        if (!rec || typeof rec !== "object") continue;
        let recPath = "";
        try{  recPath = path.resolve(String(rec.path || "")); } catch (err){  recPath = ""; }
        if (recPath !== target) continue;
        // 只比较身份字段：synced_at 参与比较会让重跑永远「有变化」，破坏幂等
        const want = {
          pickcode: nextPick,
          cloud_dir: String(info.cloud_dir || rec.cloud_dir || ""),
          cloud_path: String(info.cloud_path || rec.cloud_path || ""),
          source_cid: String(info.source_cid || rec.source_cid || ""),
          size: parseInt(info.size, 10) || parseInt(rec.size, 10) || 0,
          mtime: parseInt(info.mtime, 10) || 0,
        };
        let changed = false;
        for (const field of Object.keys(want)) {
          const before = rec[field] === undefined ? "" : rec[field];
          if (String(before) !== String(want[field])) {
            rec[field] = want[field];
            changed = true;
          }
        }
        if (!changed) continue;
        rec.synced_at = nowSec;
        rec.identity_synced_at = nowSec;
        updated += 1;
      }
      if (updated > 0) this._saveStrmRecords(records);
    } catch (err) {
      this.recordLog(
        "上传后更新 STRM 身份失败：" + path.basename(target) + "（" + ((err && err.message) || err) + "）；原记录保持不变",
        "WARN", "STRM"
      );
      return{  updated: 0, error: String((err && err.message) || err) };
    }
    try{  this._strmDeleteWatcher.updateSnapshotIdentity(target, info); } catch (err){  this._skipTrace?.("STRM","同步 STRM 身份","","S_STRM_IDENTITY","快照身份更新失败，记录照常写入"); /* 快照失败不影响台账 */ }
    return{  updated: updated };
  }

  _upsertStrmRecord(records, entry) {
    const mappingId = String(entry.mapping_id || "");
    const rel = String(entry.rel || "");
    const key = `${mappingId}:${rel}`;
    const previous = records[key];
    const sameFile = previous && String(previous.pickcode || "") === String(entry.pickcode || "");
    const record = {
      mapping_id: mappingId,
      mapping_name: String(entry.mapping_name || ""),
      rel,
      path: String(entry.path || ""),
      name: String(entry.name || ""),
      size: parseInt(entry.size, 10) || 0,
      mtime: parseInt(entry.mtime, 10) || 0,
      pickcode: String(entry.pickcode || ""),
      cloud_path: String(entry.cloud_path || ""),
      cloud_dir: String(entry.cloud_dir || ""),
      source_cid: String(entry.source_cid || ""),
      // 1.7.10：记录自带「源根路径」，一次性生成（once:<cid>）没有配置配对时可据此解析网盘坐标。
      // 旧记录没有这个字段 → 空串，解析逻辑自动退回配对（向后兼容）。
      source_path: String(entry.source_path || (previous && previous.source_path) || ""),
      target_dir: String(entry.target_dir || ""),
      synced_at: parseInt(entry.synced_at, 10) || Math.floor(Date.now() / 1000),
      verify_state: sameFile ? String(previous.verify_state || "") : "",
      verify_at: sameFile ? (parseInt(previous.verify_at || 0, 10) || 0) : 0,
    };
    records[key] = record;
    return record;
  }

  // ── 查重（只读）：统一类型 T1–T7/T9（A 批，纯列示；T8 只统计排除）──
  _dupNormalizePath(p) {
    const n = path.normalize(String(p || "")).replace(/\\/g, "/").toLowerCase();
    return n.replace(/\.([a-z0-9]{1,5})-(\d+)\.strm$/, ".$1.strm");   // 只剥 .mkv-1.strm 这类重复下载后缀
  }
  _dupNormalizeStrm(text) {
    return String(text || "").replace(/\r\n/g, "\n")
      .replace(/([?&])(sign|signature|expires|expire|expire_at|time|t|auth|token|uid|userid)=([^&\s"'<>]+)/gi,
        (m, sep, key) => sep + key + "=*")
      .replace(/"(sign|signature|expires|expire|expire_at|time|t|auth|token|uid|userid)"\s*:\s*"[^"]*"/gi,
        (m, key) => '"' + key + '":"*"')
      .replace(/\?([^#\s]+)/g, (m, q) => "?" + q.split("&").sort().join("&"))
      .trim();
  }
  _dupNameNorm(s) {
    return String(s || "").normalize("NFKC").toUpperCase()
      .replace(/[‐‑‒–—―−]/g, "-")
      .replace(/\s+/g, " ")
      .trim();
  }
  _dupBaseName(p) {
    const raw = String(p || "");
    const base = path.basename(raw);
    const ext = path.extname(base);
    return ext && ext.length <= 6 ? base.slice(0, -ext.length) : base;
  }
  _dupIdCandidates(entry) {
    const out = [];
    const add = (v) => {
      const s = String(v || "").trim();
      if (s) out.push(s);
    };
    add(entry.name);
    if (entry.cloudPath) add(this._dupBaseName(entry.cloudPath));
    add(this._dupBaseName(entry.path));
    let dir = path.dirname(entry.path);
    // 输出根及其祖先不是媒体名，不把挂载点或临时目录编号当作番号。
    for (let i = 0; i < 3 && entry.root && dir !== entry.root && pathWithinDirectory(entry.root,dir); i += 1) {
      add(path.basename(dir));
      dir = path.dirname(dir);
    }
    add(path.basename(String(entry.rel || "")));
    return out;
  }
  _dupIdSuffixType(suffix) {
    const s = String(suffix || "").toUpperCase();
    if (!s) return "";
    if (s === "C" || s === "CH" || s === "UC") return "tag";
    if (/^\d{1,3}$/.test(s)) return "ep";
    return "body";
  }
  _dupEpSuffix(rest) {
    const t = this._dupNameNorm(rest);
    let m;
    if ((m = /\bS(\d{1,2})[ ._-]?E(\d{1,3})\b/.exec(t))) {
      return "S" + String(parseInt(m[1], 10)).padStart(2, "0") + "E" + String(parseInt(m[2], 10)).padStart(2, "0");
    }
    if ((m = /第\s*(\d{1,4})\s*[集话話期]/.exec(t))) return "E" + String(parseInt(m[1], 10));
    if ((m = /\b(?:CD|DISC|DISK)[-_. ]?(\d{1,2})\b/.exec(t))) return "D" + String(parseInt(m[1], 10));
    if ((m = /[-_. ](\d{1,3})\s*$/.exec(t))) return "E" + String(parseInt(m[1], 10));
    if ((m = /[-_. ]([A-D])\s*$/.exec(t))) return "P" + m[1];
    return "";
  }
  _dupParseId(text) {
    const s = this._dupNameNorm(text);
    if (!s) return null;
    // 先用停用词剔除编码/季集/分段标记，再跑番号正则（M1）。
    const idText = s.replace(DUP_ID_STOPWORD_RE, " ").replace(/\s+/g, " ").trim();
    if (!idText) return null;
    let body = "";
    let epSuffix = "";
    let m = null;
    if ((m = /\bFC2[-_ ]?PPV[-_ ]?(\d{5,7})\b/.exec(idText))) {
      body = "FC2-PPV-" + m[1];
    } else if ((m = /\bHEYZO[-_ ]?(\d{3,4})\b/.exec(idText))) {
      body = "HEYZO-" + m[1];
    } else if ((m = /\b([A-Z]{2,6})-?(\d{2,5})(?:[-_ ]?([A-Z]{1,3}|\d{1,2}))?\b/.exec(idText))) {
      body = m[1] + "-" + m[2];
      const suffix = String(m[3] || "").toUpperCase();
      const st = this._dupIdSuffixType(suffix);
      if (st === "ep") epSuffix = "E" + String(parseInt(suffix, 10));
      else if (st === "body") body += "-" + suffix;
    }
    if (!body) {
      const tv = this._dupParseTvId(s);
      if (tv) return tv;
      return null;
    }
    const matched = m ? m[0] : "";
    // 集数后缀仍从原文（未剔除停用词）计算，保留 CD1 / DISC1 等既有语义。
    const at = matched ? s.indexOf(matched) : -1;
    const rest = at >= 0 ? (s.slice(0, at) + " " + s.slice(at + matched.length)) : s;
    if (!epSuffix) epSuffix = this._dupEpSuffix(rest);
    return { idBody: body, epSuffix };
  }
  /** 剧集分支：剧名 + SxxExx / 第N集；不把分辨率、容器、发布组带进 key。
   *  多集连播（S01E01-E02）取**起始集**，一班一集；预告/花絮/SP 等直接不参与分组。 */
  _dupParseTvId(text) {
    const s = String(text || "").normalize("NFKC").toUpperCase();
    if (!s) return null;
    // 排除清单：出现即不参与剧集分组（避免正片与花絮/预告被合并）
    if (/(TRAILER|TEASER|PREVIEW|SAMPLE|FEATURETTE|NCOP|NCED|BEHIND[ ._-]?THE[ ._-]?SCENES)/.test(s)) return null;
    if (/(预告|預告|花絮|样片|樣片|特典|特别篇|特別篇|幕后|幕後|访谈|訪談)/.test(s)) return null;
    if (/\b(SP|OVA)\b/.test(s)) return null;
    let season = "", ep = null;
    let m = /S(\d{1,2})[ ._-]?E(\d{1,3})(?:[ ._-]?E(\d{1,3}))?/.exec(s);
    if (m) {
      season = "S" + String(parseInt(m[1], 10)).padStart(2, "0");
      ep = "E" + String(parseInt(m[2], 10)).padStart(2, "0");
    }
    else {
      m = /第\s*(\d{1,4})\s*[集话話期]/.exec(s);
      if (m) ep = "E" + String(parseInt(m[1], 10)).padStart(2, "0");
    }
    if (!ep) return null;
    // 剧名：删掉季集片段与括号/年份/清晰度等噪声，只留片名
    let name = s;
    if (m) name = name.slice(0, m.index) + " " + name.slice(m.index + m[0].length);
    name = name.replace(/[(（\[【][^)）\]】]*[)）\]】]/g, " ")
      // 注：不移除年份——「盲侠大律师2020」这类年份属于剧名，移除会导致不同剧被合并
      .replace(/\b(2160P|1080P|720P|480P|4K|8K|HDR|SDR|HEVC|X265|X264|AVC|AAC|DDP|AC3|DTS|ATMOS|WEB-DL|WEBRIP|BLURAY|REMUX|HDTV)\b/g, " ")
      .replace(/第\s*\d+\s*[集话話期]/g, " ")
      .replace(/\b(MKV|MP4|AVI|TS|RMVB|MOV|FLV|WMV|M2TS)\b/g, " ")
      .replace(/[-_.]+/g, " ")
      .replace(/\s+/g, " ").trim();
    if (!name || name.length < 1) return null;
    return { idBody: "剧:" + name, epSuffix: season + ep };
  }

  /** 组内版本标签（只做展示，不参与分组）：例如 1080p/mkv、2160p/mp4。 */
  _dupVariantLabel(filePath) {
    const base = String(path.basename(String(filePath || "")) || "");
    const noStrm = base.replace(/\.strm$/i, "");
    const mi = /(2160P|1080P|720P|480P|4K|8K)/i.exec(noStrm);
    const ext = path.extname(noStrm).replace(".", "").toLowerCase();
    const res = mi ? mi[1].toLowerCase() : "";
    if (!res && !ext) return "";
    return [res, ext].filter(Boolean).join("/");
  }

  _dupIdInfo(entry) {
    for (const text of this._dupIdCandidates(entry)) {
      const parsed = this._dupParseId(text);
      if (parsed) return parsed;
    }
    return null;
  }
  _dupGroupId(files) {
    return crypto.createHash("sha1").update(JSON.stringify(files.map(f => f.path).sort())).digest("hex");
  }
  _dupReportPath() {
    return path.join(this.store.dir, "dup_report.json");
  }
  _dupReadReport() {
    try {
      const report = JSON.parse(fs.readFileSync(this._dupReportPath(), "utf8"));
      return report?.schemaVersion === DUP_SCHEMA_VERSION && Array.isArray(report.groups) ? report : null;
    } catch { return null; }
  }
  /** B1：删除成功后把结果增量应用到报告快照并写回，避免重进页面时已删项复活。
   *  只从分组里摘掉该路径，分组为空就整组移除；报告 JSON 结构不变。 */
  _dupApplyResultToReport(results) {
    const paths = new Set((results || []).filter(r => r && r.ok === true && r.local === "deleted")
      .map(r => String(r.path || "")).filter(Boolean));
    if (!paths.size) return false;
    try {
      const rep = this._dupReadReport();
      if (!rep) return false;
      let changed = false;
      rep.groups = rep.groups.filter(g => {
        if (!g || !Array.isArray(g.files)) return true;
        const before = g.files.length;
        g.files = g.files.filter(f => !paths.has(String(f?.path || "")));
        if (g.files.length !== before) {
          changed = true;
          g.totalBytes = g.files.reduce((n, f) => n + (Number(f?.size) || 0), 0);
        }
        return g.files.length > 0;
      });
      if (!changed) return false;
      fs.writeFileSync(this._dupReportPath(), JSON.stringify(rep) + "\n");
      return true;
    } catch { return false; }
  }
  _dupDiskId(stat) {
    return stat ? [stat.dev, stat.ino, stat.mode, stat.nlink, stat.size, stat.mtimeMs, stat.ctimeMs].join(":") : "";
  }
  _dupLedgerPath() {
    return this.store.strmRecordsFilePath();
  }


  _dupLedgerMtime() {
    try { return fs.statSync(this._dupLedgerPath()).mtimeMs; }
    catch (err) { if (err.code === "ENOENT") return 0; throw err; }
  }
  _dupReadLedger(requirePresent = false) {
    // Store 的通用读取吞解析错误；处理入口必须区分空账本与读取失败。
    try {
      const raw = JSON.parse(fs.readFileSync(this._dupLedgerPath(), "utf8"));
      if (!raw || typeof raw !== "object" || Array.isArray(raw)) throw new Error("记录格式无效");
      return raw;
    } catch (err) { if (!requirePresent && err.code === "ENOENT") return {}; throw err; }
  }
  _dupRoots(config) {
    const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
    return mappings.filter(m => m && m.enabled !== false && m.target_dir)
      .map(m => path.resolve(String(m.target_dir)))
      .filter(root => root !== path.parse(root).root && this._authorizedLocalPath(root)[0] !== null);
  }
  _dupTrackedFile(file, roots) {
    return roots.some(root => pathWithinDirectory(root, file)) &&
      !pathWithinDirectory(path.join(this.store.dir, "trash"), file) && /\.strm$/i.test(file);
  }
  _dupCoords(record, config, file) {
    const pickcode = String(record?.pickcode || record?.pick_code || "").trim();
    const source_cid = String(record?.source_cid ?? "").trim();
    const mapping_id = String(record?.mapping_id || "");
    const cloud_dir = String(record?.cloud_dir || "").trim();
    const target_dir = String(record?.target_dir || "");
    // 目录 ID 不能唯一确定媒体；只有完整可信账本坐标才交给监听器。
    if (!/^[a-z0-9]+$/i.test(pickcode) || !/^\d+$/.test(source_cid) || !cloud_dir || !mapping_id) return null;
    const mapping = (Array.isArray(config.strm_mappings) ? config.strm_mappings : []).find(m =>
      m && m.enabled !== false && String(m.id || "") === mapping_id && m.target_dir && pathWithinDirectory(m.target_dir, file));
    if (!mapping || relativeCloudSegments(String(mapping.source_path || mapping.source_name || "/"), cloud_dir) === null ||
        String(mapping.source_cid ?? "") !== source_cid) return null;
    return { pickcode, source_cid, mapping_id, cloud_dir, target_dir, name: "", dup_exact: true };
  }
  async _dupScanCurrent(config = this.store.getConfig()) {
    const ledgerMtime = this._dupLedgerMtime();
    const raw = this._dupReadLedger();
    const roots = this._dupRoots(config);
    const entries = new Map();
    const orphanLedger = {count:0,samples:[]};
    const orphanOther = {count:0,nonRegular:0,hardLink:0,realpathMismatch:0,lstatError:0,realpathError:0};
    const skipOther = reason => { orphanOther.count++; orphanOther[reason]++; };
    let index = 0;
    for (const record of Object.values(raw)) {
      if (typeof record?.path !== "string" || !path.isAbsolute(record.path)) continue;
      const file = path.resolve(record.path);
      if (record.path !== file || !this._dupTrackedFile(file, roots)) continue;
      let e = entries.get(file);
      if (e) { e.records.push(record); continue; }
      let stat;
      try { stat = await fs.promises.lstat(file); }
      catch (err) {
        if (err?.code === "ENOENT") {
          orphanLedger.count++;
          if (orphanLedger.samples.length < 3) orphanLedger.samples.push(file);
        } else skipOther("lstatError");
        continue;
      }
      if (!stat.isFile()) { skipOther("nonRegular"); continue; }
      if (stat.nlink !== 1) { skipOther("hardLink"); continue; }
      let real;
      try { real = fs.realpathSync(file); }
      catch { skipOther("realpathError"); continue; }
      if (real !== file) { skipOther("realpathMismatch"); continue; }
      e = { path: file, size: stat.size, mtime: stat.mtimeMs, diskId: this._dupDiskId(stat), records: [record] };
      entries.set(file,e);
      if (++index % 200 === 0) await new Promise(resolve => setImmediate(resolve));
    }
    // 各种判据只是内部分桶，同一文件出现在多个桶时合并，外部不暴露类型码。
    const parent = new Map(), flags = new Map(), buckets = new Map();
    const find = key => {
      let p = key;
      while (parent.get(p) !== p) p = parent.get(p);
      while (parent.get(key) !== key) { const next = parent.get(key); parent.set(key,p); key = next; }
      return p;
    };
    const bucket = (type,key,file) => {
      if (!key) return;
      const tag = JSON.stringify([type,key]);
      if (!buckets.has(tag)) buckets.set(tag,{type,paths:new Set()});
      buckets.get(tag).paths.add(file);
    };
    index = 0;
    for (const e of entries.values()) {
      parent.set(e.path,e.path);
      const pickcodes = new Set(e.records.map(r => String(r.pickcode || r.pick_code || "")).filter(Boolean));
      e.pickcode = pickcodes.size === 1 ? [...pickcodes][0] : "";
      if (e.records.length > 1) flags.set(e.path,new Set(["path"]));
      bucket("path",this._dupNormalizePath(e.path),e.path);
      bucket("source",e.pickcode,e.path);
      const record = e.records[0];
      const root = roots.filter(r=>pathWithinDirectory(r,e.path)).sort((a,b)=>b.length-a.length)[0];
      const id = this._dupIdInfo({ path:e.path, root, name:record.name, cloudPath:record.cloud_path, rel:record.rel });
      if (id) bucket("number",JSON.stringify([id.idBody,id.epSuffix]),e.path);
      try {
        const text = await fs.promises.readFile(e.path,"utf8");
        const fingerprint = crypto.createHash("sha1").update(this._dupNormalizeStrm(text)).digest("hex");
        bucket("content",fingerprint,e.path);
      } catch { /* 不可读正文不参与指纹分桶 */ }
      if (++index % 200 === 0) await new Promise(resolve => setImmediate(resolve));
    }
    const connect = (paths,type) => {
      if (paths.length < 2) return;
      const first = find(paths[0]);
      for (const file of paths) {
        parent.set(find(file),first);
        if (!flags.has(file)) flags.set(file,new Set());
        flags.get(file).add(type);
      }
    };
    for (const {type,paths} of buckets.values()) {
      if (type !== "content") { connect([...paths],type); continue; }
      // 归一化正文相同但已知 pickcode 不同，不按内容合并。
      const known = new Set([...paths].map(f => entries.get(f).pickcode).filter(Boolean));
      if (known.size <= 1) connect([...paths],type);
      else {
        const byPickcode = new Map();
        for (const file of paths) {
          const pickcode = entries.get(file).pickcode;
          if (!byPickcode.has(pickcode)) byPickcode.set(pickcode,[]);
          byPickcode.get(pickcode).push(file);
        }
        for (const files of byPickcode.values()) connect(files,type);
      }
    }
    const components = new Map();
    for (const e of entries.values()) {
      if (!flags.has(e.path)) continue;
      const root = find(e.path);
      if (!components.has(root)) components.set(root,[]);
      components.get(root).push(e);
    }
    const groups = [];
    for (const component of components.values()) {
      const files = component.sort((a,b) => a.path.localeCompare(b.path)).map(e => ({
        path:e.path,size:e.size,mtime:e.mtime,hasCoords:!!this._dupUnambiguousCoords(e.records,config,e.path),variant:this._dupVariantLabel(e.path),
      }));
      const evidence = new Set(component.flatMap(e => [...flags.get(e.path)]));
      const note = files.length === 1 ? "同一个本地路径重复入库" : evidence.size !== 1 ? `${files.length} 个文件可能重复` :
        evidence.has("number") ? `${files.length} 个文件指向同一部片` :
        evidence.has("source") ? `${files.length} 个文件指向同一个网盘文件` :
        evidence.has("content") ? `${files.length} 个文件内容相同` : `${files.length} 个文件的路径相同`;
      groups.push({groupKey:this._dupGroupId(files),note,files,totalBytes:files.reduce((n,f)=>n+f.size,0)});
    }
    groups.sort((a,b)=>a.groupKey.localeCompare(b.groupKey));
    if (ledgerMtime !== this._dupLedgerMtime() || JSON.stringify(raw) !== JSON.stringify(this._dupReadLedger())) {
      throw new Error("扫描期间记录变化，请重试");
    }
    return { report:{schemaVersion:DUP_SCHEMA_VERSION,scannedAt:new Date().toISOString(),ledgerMtime,scannedFiles:entries.size,orphanLedger,orphanOther,groups},entries,raw };
  }
  _dupUnambiguousCoords(records, config, file) {
    const all = records.map(r => this._dupCoords(r,config,file));
    return all.length && all[0] && all.every(c => c && JSON.stringify(c) === JSON.stringify(all[0])) ? all[0] : null;
  }
  async dupScan() {
    if (this._dupBusy) return error("查重任务正在执行，请稍候");
    const config = this.store.getConfig();
    if (config.enabled !== true) return error("应用未启用：请先在设置 →「运行」里打开总开关，再扫描查重");
    if (config.dup_enabled === false) return error("查重功能未启用");
    this._dupBusy = true;
    try {
      const {report} = await this._dupScanCurrent(config);
      fs.writeFileSync(this._dupReportPath(),JSON.stringify(report)+"\n");
      this.recordLog(`查重扫描完成：检查 ${report.scannedFiles} 个本地文件，发现 ${report.groups.length} 组`,"INFO","SYSTEM");
      return ok(report);
    } catch (err) { return error("查重扫描失败：" + err.message); }
    finally { this._dupBusy = false; }
  }
  async dupExecute(payload) {
    if (this._dupBusy) return error("查重任务正在执行，请稍候");
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    // B3/R4-1：有文件正在重传时不动查重（删本地源会让事务中途失败）
    if (this._journalEnabled() && this._retransferBusyPaths().size > 0) {
      return error("有文件正在重传，请等重传完成后再执行查重删除");
    }
    // 严格拒绝旧请求契约，旧页面的预览请求绝不能变成实际移动。
    // 契约：只接受 items（必填）与 scope（批量必填）；其它键（dryRun/confirm 等旧契约）一律拒绝
    const payloadKeys = payload && typeof payload === "object" ? Object.keys(payload) : [];
    const unknownKey = payloadKeys.some((k) => k !== "items" && k !== "scope");
    if (!payload || unknownKey || !Array.isArray(payload.items) || !payload.items.length) {
      return error("页面版本过旧，请刷新后再试");
    }
    const items = payload.items;
    if (items.length > 50) return error("单次最多 50 个，请分批处理");
    this._dupBusy = true;
    try {
      const {report,entries,raw} = await this._dupScanCurrent();
      const limit = Math.max(1,Math.min(50,Math.floor(Object.keys(raw).length * 0.02)));
      if (items.length > limit) return error(`单次最多 ${limit} 个，请分批处理`);
      // 2026-12-08：批量必须由用户当面选择作用范围，缺省/非法一律拒绝（不允许默认继承全局反向删除开关）
      const rawScope = payload && typeof payload === "object" ? payload.scope : undefined;
      if (items.length > 1 && rawScope !== "local" && rawScope !== "cloud")
        return error("请先选择删除范围：仅本地，或本地+网盘");
      if (rawScope !== undefined && rawScope !== "local" && rawScope !== "cloud")
        return error("删除范围取值非法，请选择「仅本地」或「本地+网盘」");
      if (rawScope === "cloud" && this.store.getConfig().strm_reverse_delete !== true)
        return error("当前未开启联动删网盘，无法连带删除网盘；请改为仅删本地");
      const scopeLocalOnly = rawScope === "local";
      this._dupQueueBegin(items);
      const groups = new Map(report.groups.map(g=>[g.groupKey,new Set(g.files.map(f=>f.path))]));
      const previous = new Map((this._dupReadReport()?.groups || []).filter(g=>Array.isArray(g?.files))
        .map(g=>[g.groupKey,new Set(g.files.map(f=>f?.path))]));
      const currentGroup = (key,file) => {
        if (groups.get(key)?.has(file)) return true;
        const old = previous.get(key);
        return !!old?.has(file) && [...groups.values()].some(g=>g.has(file) && [...g].every(p=>old.has(p)));
      };
      const seen = new Set(), results = [];
      for (const item of items) {
        const input = typeof item?.path === "string" ? item.path : "";
        const groupKey = typeof item?.groupKey === "string" ? item.groupKey : "";
        const codeOf = (r) => r.indexOf("仅支持绝对路径") >= 0 ? "invalid_path"
          : r.indexOf("任务在运行") >= 0 ? "busy"
          : r.indexOf("历史删除记录") >= 0 ? "blocked_history"
          : r.indexOf("不在启用的 STRM 输出目录") >= 0 ? "not_tracked"
          : "rejected";
        const reject = reason => {
          results.push({path:input,ok:false,local:"failed",cloud:"n/a",reason,code:codeOf(String(reason)) });
          this._dupQueueSettle(results[results.length - 1]);
          // 拦截（条件不满足放弃删除）不得静默：交给聚合器，同类原因一轮只落一条
          const skipCode = "S_DUP_" + String(codeOf(String(reason)) || "rejected").toUpperCase();
          this._skipTrace?.("DUP", "查重删除", input, skipCode, String(reason));
        };
        if (!path.isAbsolute(input) || path.resolve(input) !== input || !/\.strm$/i.test(input)) { reject("仅支持绝对路径的 .strm 文件"); continue; }
        if (seen.has(input)) { reject("同一路径重复提交"); continue; }
        seen.add(input);
        try {
          const stat = fs.lstatSync(input);
          if (!stat.isFile() || stat.nlink !== 1 || fs.realpathSync(input) !== input) { reject("不是可移除的普通文件（符号链接或硬链接）"); continue; }
          const config = this.store.getConfig();
          if (config.dup_enabled === false || !this._dupTrackedFile(input,this._dupRoots(config))) { reject("不在启用的 STRM 输出目录"); continue; }
          if (this._strmBusy) { reject("当前有同步任务在运行，等它结束后再试"); continue; }
          if (this._uploadWorker?.active()) { reject("当前有上传任务在运行，等它结束后再试"); continue; }
          if (this._projectionBlocked(input)) { reject("该文件有历史删除记录，先到查重页「排除清单」里移除对应记录再试"); continue; }
          if (!currentGroup(groupKey,input)) { reject("分组已变化，请重新扫描"); continue; }
          const entry = entries.get(input);
          if (this._dupDiskId(stat) !== entry.diskId) { reject("文件状态已变化，请重新扫描"); continue; }
          const ledger = this._dupLedgerSnapshot(input);
          if (JSON.stringify(ledger.map(([,r])=>r)) !== JSON.stringify(entry.records)) { reject("记录条目变化，请重新扫描"); continue; }
          const coords = this._dupUnambiguousCoords(ledger.map(([,r])=>r),config,input);
          // 安全默认：只有明确选「本地+网盘」才把网盘交给反向删除；
          // 单条提交没带范围时一律按「仅本地」处理（否则会把查重的「只清本地」变成删网盘）
          const noCloud = rawScope !== "cloud" || item?.noCloud === true;
          this._dupQueueMark(input, "deleting_local");
          const applied = await this._dupExecuteApply({path:input,groupKey,coords,diskId:entry.diskId,reverse:config.strm_reverse_delete === true,noCloud });
          results.push(applied);
          this._dupQueueSettle(applied);
        } catch (err) { reject(err.code === "ENOENT" ? "文件不存在" : (err.message || "无法读取文件状态")); }
      }
      const summary = {
        localDeleted: results.filter((r) => r.local === "deleted").length,
        cloudQueued: results.filter((r) => r.cloud === "pending").length,
        failed: results.filter((r) => r.ok === false).length,
      };
      this._flushSkipTrace?.("查重");
      // B1：报告快照回写已删项（与账本同一步成功后落盘）；B4：有云端删除排队时清确认队列的网盘实况缓存
      this._dupApplyResultToReport(results);
      if (results.some(r => r && r.cloud === "pending")) this._confirmCloudCache.clear();
      return ok({ results, scope: scopeLocalOnly ? "local" : (rawScope === "cloud" ? "cloud" : "default"), summary });
    } catch (err) { return error("查重处理失败："+err.message); }
    finally { this._dupQueueEnd(); this._dupBusy = false; }
  }

  /** 移除失效记录：账本里本地文件已不存在（ENOENT）的条目删掉，返回删了几条。
   *  只处理「受管目录内的 .strm」，其它条目原样保留；写入用临时文件 + rename，避免半截账本。 */
  async dupPruneOrphans() {
    const file = this._dupLedgerPath();
    let raw;
    try {
      raw = this._dupReadLedger(true);
    } catch (err) {
      if (err && err.code === "ENOENT") return ok({ removed: 0, remaining: 0 });
      return error("读取记录失败：" + ((err && err.message) || err));
    }
    const config = this.store.getConfig();
    const roots = this._dupRoots(config);
    const removed = [];
    for (const key of Object.keys(raw)) {
      const rec = raw[key];
      const p = String((rec && rec.path) || "");
      if (!p || !path.isAbsolute(p)) continue;
      const full = path.resolve(p);
      if (!this._dupTrackedFile(full, roots)) continue;
      try {
        await fs.promises.lstat(full);
      } catch (err) {
        if (err && err.code === "ENOENT") { delete raw[key]; removed.push(full); }
      }
    }
    if (!removed.length) {
      this._dupResetOrphanReport();
      return ok({ removed: 0, remaining: Object.keys(raw).length });
    }
    const tmp = file + ".tmp";
    try {
      fs.writeFileSync(tmp, JSON.stringify(raw, null, 2), "utf8");
      fs.renameSync(tmp, file);
    } catch (err) {
      try { fs.unlinkSync(tmp); } catch { /* 忽略 */ }
      return error("清理失效记录失败：" + ((err && err.message) || err));
    }
    try { this._dupAuditAppend({ at: new Date().toISOString(), action: "orphan_prune", count: removed.length }); } catch { /* 审计失败不影响清理 */ }
    this._dupResetOrphanReport();
    return ok({ removed: removed.length, remaining: Object.keys(raw).length });
  }

  /** 清理后把缓存报告里的失效计数归零，刷新即可看到「另有 0 条」 */
  _dupResetOrphanReport() {
    try {
      const rep = this._dupReadReport();
      if (!rep) return;
      rep.orphanLedger = { count: 0, samples: [] };
      fs.writeFileSync(this._dupReportPath(), JSON.stringify(rep) + "\n");
    } catch { /* 忽略：报告更新失败不影响清理结果 */ }
  }
  async dupReport() {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    const report = this._dupReadReport();
    if (report) return ok(report);
    if (!fs.existsSync(this._dupReportPath())) return error("尚未查重，请先扫描");
    return this.dupScan();
  }

  _getStrmRecords() {
    const tPerf = PERF.on ? Date.now() : 0;
    try {
      // 顶层 + 每条记录各拷贝一层：调用方会改记录字段，不能直接改缓存对象；
      // 5977 条浅拷贝约几毫秒，仍比重复解析 5.9MB（实测 26–50ms）便宜，且不会污染缓存。
      const src = this.store.getStrmRecords();
      const out = {};
      for (const key of Object.keys(src)) {
        const rec = src[key];
        out[key] = rec && typeof rec === "object" && !Array.isArray(rec) ? Object.assign({}, rec) : rec;
      }
      return out;
    } catch (err) {
      console.warn(`[STRM] 读取记录失败：${err.message}`);
      return {};
    } finally {
      if (tPerf) perfAdd("recordsReadMs", "recordsReadN", tPerf);
    }
  }

  /** 台账写盘。返回 boolean：调用方可据此决定要不要继续下一步（B1 起失败必须可见）。 */
  _saveStrmRecords(records) {
    const tPerf = PERF.on ? Date.now() : 0;
    try {
      this.store.saveStrmRecords(records);
      return true;
    } catch (err) {
      this._noteLedgerWriteFailure(err);
      return false;
    } finally {
      if (tPerf) perfAdd("recordsWriteMs", "recordsWriteN", tPerf);
    }
  }

  /** 台账写失败：计数 + 一条 ERROR 日志，界面状态行会显示，绝不静默。 */
  _noteLedgerWriteFailure(err) {
    const message = String((err && err.message) || err || "未知错误");
    this._ledgerWriteFailures += 1;
    this._ledgerWriteLastError = message;
    this._ledgerWriteLastAt = Date.now();
    console.warn("[STRM] 保存记录失败（第 " + this._ledgerWriteFailures + " 次）：" + message);
    try {
      this.recordLog(
        "记录写入失败（第 " + this._ledgerWriteFailures + " 次）：" + message + "；本次改动没落盘，下次同步会重试",
        "ERROR", "STRM"
      );
    } catch (logErr) {
      /* 日志再失败也不放大 */
    }
  }

  /** 台账写入状态（界面/接口读取）。 */
  _ledgerWriteStatus() {
    return {
      failures: this._ledgerWriteFailures,
      last_error: this._ledgerWriteLastError,
      last_at: this._ledgerWriteLastAt ? new Date(this._ledgerWriteLastAt).toISOString() : "",
    };
  }

  // ── B1 事务记录：开关关闭时全部退化为 no-op，不读盘、不写盘、不参与任何判断 ──
  _journalEnabled() {
    return false;   // 重传记录功能已移除，操作记录恒关
  }

  _journalBegin(id, payload) {
    if (!this._journalEnabled()) return { ok: true, disabled: true, gen: 0, id: String(id || "") };
    try {
      return this._retransferJournal.begin(id, payload);
    } catch (err) {
      this.recordLog("操作记录写入失败：" + ((err && err.message) || err) + "（本次重传按原流程继续）", "ERROR", "STRM");
      return { ok: false, error: String((err && err.message) || err) };
    }
  }

  _journalUpdate(id, state, patch) {
    if (!this._journalEnabled()) return { ok: true, disabled: true };
    try {
      return this._retransferJournal.update(id, state, patch);
    } catch (err) {
      this.recordLog("操作记录更新失败：" + ((err && err.message) || err), "ERROR", "STRM");
      return { ok: false, error: String((err && err.message) || err) };
    }
  }

  _journalStage(id, patch) {
    if (!this._journalEnabled()) return { ok: true, disabled: true };
    try {
      return this._retransferJournal.stage(id, patch);
    } catch (err) {
      this.recordLog("操作记录暂存失败：" + ((err && err.message) || err), "ERROR", "STRM");
      return { ok: false, error: String((err && err.message) || err) };
    }
  }

  /** B2：开启一条重传事务（落盘成功才允许后续动网盘）。 */
  _beginRetransfer(filePath, meta) {
    const id = "rt-" + Date.now() + "-" + Math.random().toString(36).slice(2, 8);
    const payload = Object.assign({
      file: String(filePath || ""),
      started_at: Date.now(),
    }, meta || {});
    const res = this._journalBegin(id, payload);
    if (res && res.ok !== false) res.id = id;
    return res;
  }

  _stageRetransfer(id, state, patch) {
    if (!id) return { ok: true, skipped: true };
    const payload = Object.assign({ state: String(state || "") }, patch || {});
    return this._journalStage(id, payload);
  }

  _finishRetransfer(id, patch) {
    if (!id || !this._journalEnabled()) return { ok: true, disabled: true };
    try {
      return this._retransferJournal.finish(id, patch || {});
    } catch (err) {
      this.recordLog("操作记录收尾失败：" + ((err && err.message) || err), "ERROR", "STRM");
      return { ok: false };
    }
  }

  _failRetransfer(id, reason) {
    if (!id || !this._journalEnabled()) return { ok: true, disabled: true };
    try {
      return this._retransferJournal.fail(id, reason);
    } catch (err) {
      this.recordLog("操作记录置失败状态出错：" + ((err && err.message) || err), "ERROR", "STRM");
      return { ok: false };
    }
  }

  /** 启动对账：把上次没走完的事务标出来（只记录，不动网盘、不动台账）。 */
  _reconcileRetransfers() {
    if (!this._journalEnabled()) return { checked: 0, disabled: true };
    let open = [];
    // K3：对账不只逐条标 interrupted，最后给一条汇总，让人知道要不要人工看一眼
    try {
      open = this._retransferJournal.list({ open: true });
    } catch (err) {
      this.recordLog("重启对账读取事务失败：" + ((err && err.message) || err), "ERROR", "STRM");
      return { checked: 0, error: String((err && err.message) || err) };
    }
    for (const entry of open) {
      try {
        this._retransferJournal.update(entry.id, entry.state, {
          recovered_at: Date.now(),
          interrupted: true,
        });
      } catch (err) {
        /* 单条标记失败不影响其它 */
      }
      try {
        this.recordLog(
          "重启发现未完成的重传：" + String(entry.file || entry.id) + "，停在 " + String(entry.state || "") +
            " 阶段（未做任何网盘操作，请人工确认）",
          "WARN", "STRM"
        );
      } catch (logErr) {
        console.warn("[STRM] 重启发现未完成重传：" + String(entry.id) + " @ " + String(entry.state || ""));
      }
    }
    if (open.length) {
      this.recordLog(
        `启动对账：发现 ${open.length} 条未完成的重传，已标为中断（不会自动重传，需要时请手动重跑）`,
        "WARN", "STRM"
      );
    }
    return { checked: open.length };
  }

  /** B3：当前未完成重传涉及的本地路径（开关关闭时恒为空集）。 */
  /** 正在重传的路径：内存集合（不依赖事务记录开关）+ 事务记录里未完成的（开关打开时才有）。 */
  _retransferBusyPaths() {
    const out = new Set();
    try {
      const now = Date.now();
      for (const [p, until] of this._retransferInFlight || []) {
        const key = String(p || "");
        if (!key) continue;
        if (Number(until) > now) out.add(key);
        else this._retransferInFlight.delete(key);   // 过期自动清，防漏清残留
      }
    } catch (err) { /* 内存集合异常也继续看操作记录 */ }
    if (this._journalEnabled()) {
      try {
        for (const e of this._retransferJournal.list({ open: true })) {
          const p = String((e && e.file) || "");
          if (p) out.add(p);
        }
      } catch (err) {
        /* 读不到就当没有：不因为事务文件坏了把同步整个卡死 */
      }
    }
    return out;
  }

  /** 标记/清除「这条正在重传」：重传窗口前后各调一次（与事务记录开关无关）。 */
  _markRetransferBusy(filePath) {
    const key = String(filePath || "");
    if (!key) return;
    this._retransferInFlight.set(key, Date.now() + 10 * 60 * 1000);
  }

  _clearRetransferBusy(filePath) {
    const key = String(filePath || "");
    if (!key) return;
    this._retransferInFlight.delete(key);
  }

  /** B3/R6：给路径打 24 小时「待重建保护」（期间不自动删网盘）。 */
  _setRebuildGuard(paths, hours) {
    const list = Array.isArray(paths) ? paths : [paths];
    const span = (Number(hours) > 0 ? Number(hours) : 24) * 60 * 60 * 1000;
    const until = Date.now() + span;
    try {
      const records = this._getStrmRecords();
      let changed = 0;
      for (const raw of list) {
        let target = String(raw || "");
        try { target = path.resolve(target); } catch (err) {}
        for (const key of Object.keys(records)) {
          const rec = records[key];
          if (!rec) continue;
          const recPath = String(rec.path || "");
          let resolved = recPath;
          try { resolved = path.resolve(recPath); } catch (err) {}
          if (resolved !== target) continue;
          rec.rebuild_guard_until = until;
          changed += 1;
        }
      }
      if (changed) this._saveStrmRecords(records);
      return changed;
    } catch (err) {
      return 0;
    }
  }

  /** B3/R6-2：重传提交后清掉该路径的重建保护（身份已换新，保护失去意义）。 */
  _clearRebuildGuard(paths) {
    const list = Array.isArray(paths) ? paths : [paths];
    try {
      const records = this._getStrmRecords();
      let changed = 0;
      for (const raw of list) {
        let target = String(raw || "");
        try { target = path.resolve(target); } catch (err) {}
        for (const key of Object.keys(records)) {
          const rec = records[key];
          if (!rec || !rec.rebuild_guard_until) continue;
          let resolved = String(rec.path || "");
          try { resolved = path.resolve(resolved); } catch (err) {}
          if (resolved !== target) continue;
          delete rec.rebuild_guard_until;
          changed += 1;
        }
      }
      if (changed) this._saveStrmRecords(records);
      return changed;
    } catch (err) {
      return 0;
    }
  }

  _journalStatsSafe() {
    try {
      return this._retransferJournal.stats();
    } catch (err) {
      return { total: 0, open: 0, byState: {}, load_error: String((err && err.message) || err) };
    }
  }

  _journalTransient(id) {
    if (!this._journalEnabled()) return false;
    try {
      return this._retransferJournal.transient(id);
    } catch (err) {
      return false;
    }
  }

  /** 事务记录只读接口（界面/排障用）。 */
  retransferJournal(payload) {
    const data = payload || {};
    const enabled = this._journalEnabled();
    let stats = { total: 0, open: 0, byState: {}, load_error: "" };
    let entries = [];
    if (enabled) {
      try {
        stats = this._retransferJournal.stats();
        entries = this._retransferJournal.list({ open: data.open === true, limit: 500 });
      } catch (err) {
        stats.load_error = String((err && err.message) || err);
      }
    }
    return ok({ enabled: enabled, stats: stats, entries: entries, ledger_write: this._ledgerWriteStatus() });
  }

  // ── 查重第 3 批：处理（回收区）、还原、审计 ──
  _dupSuppressFile() {
    const dir = this.store.dir || this.store._dir || "";
    return dir ? path.join(dir, "strm_projection_suppress.json") : "";
  }
  _dupSuppressRead() {
    const file = this._dupSuppressFile();
    if (!file) return { entries: [] };
    let stat;
    try { stat = fs.statSync(file); } catch { return { entries: [] }; }
    const cache = this._dupSuppressCache;
    if (cache && cache.file === file && cache.mtimeMs === stat.mtimeMs && cache.size === stat.size) return cache.data;
    let data = { entries: [] };
    try {
      const parsed = JSON.parse(fs.readFileSync(file, "utf8"));
      if (parsed && Array.isArray(parsed.entries)) {
        data = { entries: parsed.entries.filter((e) => e && typeof e.path === "string") };
      }
    } catch { this._probe?.("suppress_read"); /* 坏文件按空处理 */ }
    this._dupSuppressCache = { file, mtimeMs: stat.mtimeMs, size: stat.size, data };
    return data;
  }
  _dupSuppressWrite(data) {
    const file = this._dupSuppressFile();
    if (!file) return false;
    const payload = { entries: data.entries, updatedAt: new Date().toISOString() };
    const tmp = file + ".tmp-" + process.pid;
    try {
      fs.writeFileSync(tmp, JSON.stringify(payload, null, 2) + "\n");
      fs.renameSync(tmp, file);
    } catch (writeErr) {
      try { fs.unlinkSync(tmp); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ }
      throw writeErr;
    }
    this._dupSuppressCache = null;
    return true;
  }
  /** 第 1 步：写抑制清单（投影侧据此不再重建）。 */
  _dupSuppressAdd(filePath, groupKey, handoff) {
    const key = path.resolve(String(filePath));
    const data = this._dupSuppressRead();
    const entries = data.entries.filter((e) => path.resolve(e.path) !== key);
    entries.push({ path: key, reason: "dup_execute_trash", at: new Date().toISOString(), groupKey: String(groupKey || ""), ...handoff });
    if (!this._dupSuppressWrite({ entries })) throw new Error("排除清单不可写");
    this._dualWriteProjection(key, "held", { reason: "查重产物，先留着" });
  }
  _dupSuppressRemove(filePath) {
    const key = path.resolve(String(filePath));
    const data = this._dupSuppressRead();
    const entries = data.entries.filter((e) => path.resolve(e.path) !== key);
    if (entries.length === data.entries.length) return false;
    this._dupSuppressWrite({ entries });
    this._dualWriteProjection(key, "live", { reason: "抑制解除" });
    return true;
  }
  /** 网盘删除拿到确定结果后回写抑制清单：pending → deleted/absent/unresolved。
   *  只改记录字段，不触发网盘动作，也不移除抑制项。 */
  _dupSuppressMarkCloud(filePath, state) {
    const key = path.resolve(String(filePath));
    const data = this._dupSuppressRead();
    const entry = data.entries.find((e) => path.resolve(e.path) === key);
    if (!entry) return false;
    entry.cloudDelete = String(state || "");
    entry.cloud_checked_at = new Date().toISOString();
    this._dupSuppressWrite({ entries: data.entries });
    return true;
  }

  /** 只清理明确是测试残留的抑制项；真实媒体一律不动。 */
  _dupSuppressPruneTest() {
    const TEST_RE = /(_selftest|\/test-|test-movie|b0测试片|片C|VERIFY-E2E|p115-verify|p115-sidecar-TEST|_b0src|_fix3src|_verify_e2e|\/_t3|\/_b4)/i;
    const data = this._dupSuppressRead();
    const kept = [];
    const removed = [];
    for (const e of data.entries) {
      const p = String(e.path || "");
      if (TEST_RE.test(p)) removed.push(p); else kept.push(e);
    }
    if (removed.length && !this._dupSuppressWrite({ entries: kept })) {
      return { ok: false, removed: 0, kept: kept.length, removedPaths: [] };
    }
    return { ok: true, removed: removed.length, kept: kept.length, removedPaths: removed };
  }

  _dupSuppressedEntry(filePath) {
    const key = path.resolve(String(filePath));
    return this._dupSuppressRead().entries.find(e => path.resolve(e.path) === key) || null;
  }
  _dupSuppressCheck(filePath) {
    const key = path.resolve(String(filePath));
    return this._dupSuppressRead().entries.some((e) => path.resolve(e.path) === key);
  }
  _dupLedgerSnapshot(filePath) {
    const records = this._getStrmRecords() || {};
    const pairs = [];
    for (const key of Object.keys(records)) {
      const record = records[key];
      if (record && typeof record === "object" && String(record.path || "") === filePath) {
        pairs.push([key, JSON.parse(JSON.stringify(record))]);
      }
    }
    return pairs;
  }
  /** 清理查重历史前的预览：要清多少、关键文件各多少条。 */
  dupClearPreview() {
    try {
      const report = this._dupReadReport();
      const groups = report && Array.isArray(report.groups) ? report.groups : [];
      const files = groups.reduce((a, g) => a + (Array.isArray(g && g.files) ? g.files.length : 0), 0);
      const audit = this._dupAuditCount();
      const guard = this._dupClearGuardStats();
      return ok({ groups: groups.length, files, audit, suppress: guard["抑制清单"].entries, guard });
    } catch (err) {
      return error("读取查重历史失败：" + err.message);
    }
  }

  _dupClearGuardFiles() {
    const dir = this.store.dir || this.store._dir || "";
    const p = (n) => path.join(dir, n);
    return [
      ["抑制清单", this._dupSuppressFile()],
      ["上传台账", p("p115assistant_upload_records.json")],
      ["意图台账", p("strm_delete_intents.json")],
      ["墓碑", p("strm_delete_tombstones.json")],
      ["重传记录", p("retransfer_journal.json")],
    ];
  }

  _dupClearGuardStats() {
    const out = {};
    for (const [name, file] of this._dupClearGuardFiles()) {
      let hash = "";
      let entries = 0;
      try {
        const buf = fs.readFileSync(file);
        hash = crypto.createHash("sha256").update(buf).digest("hex");
        try {
          const parsed = JSON.parse(buf.toString("utf8"));
          if (parsed && typeof parsed === "object") {
            if (Array.isArray(parsed)) entries = parsed.length;
            else if (parsed.entries && typeof parsed.entries === "object") entries = Object.keys(parsed.entries).length;
            else entries = Object.keys(parsed).length;
          }
        } catch { entries = buf.toString("utf8").split("\n").filter(Boolean).length; }
      } catch { hash = ""; }
      out[name] = { file, hash, entries };
    }
    return out;
  }

  /** 清理查重历史：清 dup_report.json + dup_audit.ndjson；5 类关键文件有任何变化就回滚报错。 */
  dupClearHistory() {
    const reportFile = this._dupReportPath();
    const auditFile = this._dupAuditFile();
    if (!reportFile || !auditFile) return error("数据目录不可用，无法清理");
    const before = this._dupClearGuardStats();
    let groups = 0, files = 0;
    try {
      const r = this._dupReadReport();
      if (r && Array.isArray(r.groups)) {
        groups = r.groups.length;
        files = r.groups.reduce((a, g) => a + (Array.isArray(g && g.files) ? g.files.length : 0), 0);
      }
    } catch { this._skipTrace?.("DUP","清理查重历史","","S_DUP_CLEAR_READ","读取查重结果失败，按 0 条处理"); /* 读失败按 0 处理 */ }
    const auditN = this._dupAuditCount();
    const backup = {};
    for (const f of [reportFile, auditFile]) {
      try { backup[f] = fs.readFileSync(f); } catch { backup[f] = null; }
    }
    const writeAtomic = (file, text) => {
      const tmp = file + "." + process.pid + ".tmp";
      fs.writeFileSync(tmp, text);
      fs.renameSync(tmp, file);
    };
    try {
      writeAtomic(reportFile, JSON.stringify({
        schemaVersion: DUP_SCHEMA_VERSION, scannedAt: null, ledgerMtime: 0,
        scannedFiles: 0, orphanLedger: 0, orphanOther: 0, groups: [],
      }, null, 2));
      writeAtomic(auditFile, "");
    } catch (err) {
      for (const [f, buf] of Object.entries(backup)) { try { if (buf) fs.writeFileSync(f, buf); } catch { /* 尽力恢复 */ } }
      return error("清理失败（已尝试恢复）：" + err.message);
    }
    const after = this._dupClearGuardStats();
    const changed = Object.keys(before).filter((k) => before[k].hash !== after[k].hash);
    if (changed.length) {
      for (const [f, buf] of Object.entries(backup)) { try { if (buf) fs.writeFileSync(f, buf); } catch { /* 尽力恢复 */ } }
      return error("清理被回滚：关键文件发生变化（" + changed.join("、") + "），已恢复查重历史");
    }
    this.recordLog(`清理查重历史：清空 ${groups} 组结果、${auditN} 条审计；排除清单与记录未变`, "WARN", "DUP");
    return ok({ groups, files, audit: auditN }, `已清空查重历史（${groups} 组、${files} 个文件、${auditN} 条审计）`);
  }

  _dupAuditCount() {
    const file = this._dupAuditFile();
    if (!file) return 0;
    try { return fs.readFileSync(file, "utf8").split("\n").filter((l) => l.trim()).length; } catch { return 0; }
  }

  /* 跳过原因留痕（第一批）：同因聚合 + 单轮上限，避免日志暴涨。
   * 每个跳过点只调用 _skipTrace()，轮次结束时 _flushSkipTrace() 统一落一条 WARN：
   *   [跳过] 上传 · 上传 12 个（S_ALREADY_UPLOADED）：已上传过；样本 a.mkv、b.mkv
   * 超过单轮 50 条同类上限的只记一条汇总。 */
  _probe(name) {
    if (!this._probeCounts) this._probeCounts = new Map();
    const k = String(name || "unknown");
    this._probeCounts.set(k, (this._probeCounts.get(k) || 0) + 1);
  }

  probeStats() {
    return Object.fromEntries(Array.from(this._probeCounts || new Map()).sort((a, b) => b[1] - a[1]));
  }

  _skipTrace(category, action, target, code, reason) {
    if (!this._skipAgg) this._skipAgg = new Map();
    const key = `${category}|${action}|${code}`;
    let rec = this._skipAgg.get(key);
    if (!rec) {
      rec = { category, action, code, reason: String(reason || ""), count: 0, samples: [] };
      this._skipAgg.set(key, rec);
    }
    rec.count += 1;
    const name = String(target || "").split("/").pop();
    if (name && rec.samples.length < 3 && !rec.samples.includes(name)) rec.samples.push(name);
  }

  _flushSkipTrace(roundLabel) {
    const agg = this._skipAgg;
    this._skipAgg = new Map();
    if (!agg || !agg.size) return 0;
    const items = Array.from(agg.values()).sort((a, b) => b.count - a.count);
    const MAX_LINES = 50;
    let lines = 0, overflow = 0;
    for (const it of items) {
      if (lines >= MAX_LINES) { overflow += it.count; continue; }
      this.recordLog(
        `[跳过] ${it.category} · ${it.action} ${it.count} 个（result=skipped reason_code=${it.code}）：${it.reason}` +
          (it.samples.length ? `；样本 ${it.samples.join("、")}` : ""),
        "WARN", "SYSTEM"
      );
      lines += 1;
    }
    if (overflow) this.recordLog(`[跳过] 另有 ${overflow} 个同类未列出（超过单轮 ${MAX_LINES} 条上限）`, "WARN", "SYSTEM");
    if (roundLabel) console.log(`[跳过] ${roundLabel}：${lines} 类 / ${items.reduce((a, b) => a + b.count, 0)} 个`);
    return lines;
  }

  _dupAuditFile() {
    const dir = this.store.dir || this.store._dir || "";
    return dir ? path.join(dir, "dup_audit.ndjson") : "";
  }
  _dupAuditAppend(entry) {
    const file = this._dupAuditFile();
    if (!file) return;
    try { fs.appendFileSync(file, JSON.stringify(entry) + "\n"); } catch (err) { console.warn("[DUP] 审计写入失败：" + err.message); }
  }
  _dupAuditEntries(limit) {
    const file = this._dupAuditFile();
    if (!file || !fs.existsSync(file)) return [];
    const lines = fs.readFileSync(file, "utf8").split("\n").filter((line) => line.trim());
    const items = [];
    for (const line of lines.slice(-Math.max(1, limit || 50))) {
      try { items.push(JSON.parse(line)); } catch { /* 坏行跳过 */ }
    }
    return items;
  }

  // ── 查重处理队列（实时视图；状态真值一律取意图台账，不取执行瞬间快照）──
  /** 只读快照：与 dupCloudStatus 同款，不触发 _intents().get() 的坏文件改名副作用。 */
  _dupIntentSnapshot() {
    const read = name => {
      try {
        const raw = JSON.parse(fs.readFileSync(path.join(this.store.dir, name), "utf8"));
        return raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
      } catch { return {}; }
    };
    return {
      intents: read("strm_delete_intents.json").entries || {},
      tombstones: read("strm_delete_tombstones.json"),
    };
  }
  _dupQueueBegin(items) {
    this._dupQueueSeq = (this._dupQueueSeq || 0) + 1;
    const job = {
      id: `dq-${Date.now()}-${this._dupQueueSeq}`,
      started_at: Date.now(),
      finished_at: 0,
      total: Array.isArray(items) ? items.length : 0,
      done: 0,
      items: new Map(),
    };
    for (const item of Array.isArray(items) ? items : []) {
      const p = typeof item?.path === "string" ? item.path : "";
      if (!p) continue;
      job.items.set(p, {
        path: p,
        groupKey: typeof item?.groupKey === "string" ? item.groupKey : "",
        phase: "queued",
        reason: "",
        at: Date.now(),
      });
    }
    // 同一路径重复提交会被 Map 去重，总数按去重后的条目数计
    job.total = job.items.size;
    this._dupQueueJob = job;
  }
  _dupQueueMark(filePath, phase) {
    const job = this._dupQueueJob;
    const item = job && job.items ? job.items.get(filePath) : null;
    if (!item) return;
    item.phase = phase;
    item.at = Date.now();
  }
  _dupQueueSettle(result) {
    const job = this._dupQueueJob;
    const item = job && job.items && result ? job.items.get(result.path) : null;
    if (!item) return;
    // 同一路径可能被重复提交/重复结算：已是终态则保留首次结果，done 不重复累加
    if (item.phase === "done_local" || item.phase === "waiting_cloud" || item.phase === "failed") return;
    item.phase = result.ok ? (result.cloud === "pending" ? "waiting_cloud" : "done_local") : "failed";
    item.cloud = String(result.cloud || "");
    item.reason = String(result.reason || "");
    item.at = Date.now();
    job.done += 1;
  }
  _dupQueueEnd() {
    const job = this._dupQueueJob;
    if (!job) return;
    for (const item of job.items.values()) {
      if (item.phase === "queued") { item.phase = "failed"; item.reason = "任务中断"; }
    }
    job.finished_at = Date.now();
  }
  _dupQueueText(state, reason) {
    const detail = String(reason || "");
    switch (state) {
      case "queued": return "排队中";
      case "deleting_local": return "正在删除本地";
      case "waiting_cloud": return "等待网盘删除…";
      case "done_both": return detail ? `完成（本地+网盘已删）· ${detail}` : "完成（本地+网盘已删）";
      case "done_local": return detail ? `完成（仅删本地）· ${detail}` : "完成（仅删本地）";
      case "failed": return detail ? `失败：${detail}` : "失败";
      default: return detail ? `状态未知（${detail}）` : "状态未知";
    }
  }
  /** 单条状态推导：台账 > 墓碑 > 审计快照。返回 {state, reason}。 */
  _dupQueueState(filePath, snapshot, auditEntry) {
    const key = path.resolve(String(filePath));
    const intent = snapshot && snapshot.intents ? snapshot.intents[key] : null;
    const tombstone = snapshot && snapshot.tombstones ? snapshot.tombstones[key] : null;
    const state = intent && intent.state;
    const clean = value => String(value || "")
      .replace(/https?:\/\/\S+/gi, "[链接]").replace(/[\r\n]+/g, " ").slice(0, 240);
    if (state === "deleted") return { state: "done_both", reason: "" };
    if (state === "absent") return { state: "done_both", reason: "网盘文件已不存在" };
    if (state === "failed" || state === "unresolved") {
      return {
        state: "failed",
        reason: clean(intent.last_error) || (state === "unresolved" ? "网盘坐标无法解析，未执行删除" : "联动删网盘未完成"),
      };
    }
    if (state === "pending") {
      if (tombstone && ["pending", "pending_confirm"].includes(tombstone.state)) {
        return { state: "waiting_cloud", reason: clean(tombstone.last_error || intent.last_error) };
      }
      let reverse = false;
      try { reverse = this.store.getConfig().strm_reverse_delete === true; } catch { reverse = false; }
      return { state: "unknown", reason: reverse ? "已排队但未建立网盘任务" : "联动删网盘已关闭，网盘状态未确认" };
    }
    // 台账没有该路径：只能退回审计快照（写时状态），并对 pending 降级，避免永久“处理中”。
    const cloud = String(auditEntry?.cloud || "");
    if (cloud === "pending") return { state: "unknown", reason: "未找到删除意图，网盘状态未确认" };
    if (auditEntry && auditEntry.ok === false) return { state: "failed", reason: clean(auditEntry.error) || "处理失败" };
    if (auditEntry && auditEntry.deleted === "unlinked") return { state: "done_local", reason: clean(auditEntry.reason) };
    return { state: "unknown", reason: "" };
  }
  async dupQueue() {
    try {
      if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
      const snapshot = this._dupIntentSnapshot();
      const latest = new Map();
      for (const entry of this._dupAuditEntries(50)) {
        if (!entry || typeof entry !== "object") continue;
        const p = typeof entry.path === "string" ? entry.path : "";
        if (!p) continue;
        latest.set(p, entry);   // 同一路径多次执行：后写覆盖 = 最新
      }
      const job = this._dupQueueJob;
      const jobItems = job ? job.items : new Map();
      const paths = new Set([...latest.keys(), ...jobItems.keys()]);
      const active = [];
      const history = [];
      for (const p of paths) {
        const live = jobItems.get(p) || null;
        const auditEntry = latest.get(p) || null;
        let state, reason = "", at = 0, groupKey = "";
        if (live && (live.phase === "queued" || live.phase === "deleting_local")) {
          state = live.phase;
          at = live.at || 0;
          groupKey = live.groupKey || "";
        } else if (!auditEntry && live && live.phase === "failed") {
          state = "failed";
          reason = live.reason || "";
          at = live.at || 0;
          groupKey = live.groupKey || "";
        } else {
          const mapped = this._dupQueueState(p, snapshot, auditEntry);
          state = mapped.state;
          reason = mapped.reason || "";
          at = (auditEntry && Date.parse(auditEntry.at)) || (live && live.at) || 0;
          groupKey = String((auditEntry && auditEntry.groupKey) || (live && live.groupKey) || "");
        }
        const text = this._dupQueueText(state, reason);
        const row = {
          path: p, groupKey, state, text, reason, at,
          ok: state === "done_both" || state === "done_local",
        };
        if (state === "queued" || state === "deleting_local" || state === "waiting_cloud") active.push(row);
        else history.push(row);
      }
      active.sort((a, b) => a.at - b.at);
      history.sort((a, b) => b.at - a.at);
      return ok({
        active: Boolean(job && !job.finished_at) || active.length > 0,
        job: job ? {
          id: job.id, started_at: job.started_at, finished_at: job.finished_at,
          total: job.total, done: job.done, running: !job.finished_at,
        } : null,
        items: active,
        history: history.slice(0, 20),
        poll_after_ms: 2000,
      });
    } catch (err) {
      return error("读取处理队列失败：" + err.message);
    }
  }
  /** 单路径「台账 + 墓碑 → cloud/reason」。dupCloudStatus 专用（dup_audit 已下线）。
   *  fallbackCloud：台账没有该路径时沿用的原值；只有 pending 会被降级为 unknown（避免永久假象）。 */
  _dupCloudFromLedger(filePath, intents, tombstones, fallbackCloud) {
    const file = String(filePath || "");
    let key = file;
    try { key = path.resolve(file); } catch { /* 非法路径按原样查 */ }
    const intent = intents ? intents[key] : null;
    const tombstone = tombstones ? tombstones[key] : null;
    const state = intent && intent.state;
    const reason = String((tombstone && tombstone.last_error) || (intent && intent.last_error) || "")
      .replace(/https?:\/\/\S+/gi, "[链接]").replace(/[\r\n]+/g, " ").slice(0, 240);
    if (state === "deleted") return { path: file, cloud: "done" };
    if (state === "absent") return { path: file, cloud: "done", reason: "网盘文件已不存在" };
    if (["failed", "unresolved"].includes(state) || (tombstone && tombstone.state === "failed")) {
      return { path: file, cloud: "failed", reason: reason || "联动删网盘未完成" };
    }
    if (state === "pending") {
      if (tombstone && ["pending", "pending_confirm"].includes(tombstone.state)) {
        return { path: file, cloud: "pending", ...(reason ? { reason } : {}) };
      }
      let reverse = false;
      try { reverse = this.store.getConfig().strm_reverse_delete === true; } catch { reverse = false; }
      return {
        path: file,
        cloud: "unknown",
        reason: reverse ? "已排队但没有网盘删除任务，网盘状态未确认" : "联动删网盘已关闭，网盘状态未确认",
      };
    }
    // 只有墓碑、没有台账：墓碑本身就是队列，仍按 pending 显示。
    if (tombstone && ["pending", "pending_confirm"].includes(tombstone.state)) {
      return { path: file, cloud: "pending", ...(reason ? { reason } : {}) };
    }
    if (!state && fallbackCloud) {
      if (fallbackCloud === "pending") {
        return { path: file, cloud: "unknown", reason: "未找到删除意图，网盘状态未确认" };
      }
      return { path: file, cloud: String(fallbackCloud), ...(reason ? { reason } : {}) };
    }
    return { path: file, cloud: "unknown", ...(reason ? { reason } : {}) };
  }
  dupCloudStatus(payload) {
    const paths = payload?.paths;
    if (!Array.isArray(paths) || paths.length < 1 || paths.length > 50 ||
        paths.some(p => typeof p !== "string" || !path.isAbsolute(p) || path.resolve(p) !== p ||
          p.length > 4096 || p.includes("\0") || !/\.strm$/i.test(p))) {
      return error("一次最多处理 50 个本地 STRM");
    }
    // 只读落盘快照：正常台账加载遇到损坏文件会重命名，这里不能产生该副作用。
    const snapshot = this._dupIntentSnapshot();
    const items = [...new Set(paths)].map(file =>
      this._dupCloudFromLedger(file, snapshot.intents, snapshot.tombstones));
    return ok({items});
  }

  /** 逐条执行：先抑制，确认本地文件删除成功后再清账本并回读。 */
  _dupExecuteApply(item) {
    const {path:p,groupKey,coords,diskId,reverse,noCloud} = item;
    const watcher = this._strmDeleteWatcher;
    const handoff = reverse && coords && noCloud !== true;   // noCloud：用户要求仅删本地，不交联动删网盘
    const self = !handoff;
    let suppressed = false;
    try {
      if (self) this._noteSelfDelete(p, "dup");
      // ① 抑制项同时带「查重自己删的」标记：反向删除看到就跳过，绝不判成用户删除
      this._dupSuppressAdd(p,groupKey,{
        cloudDelete: handoff ? "staged" : "skipped",
        coords: null,
        origin: "dup",
        selfDeleted: self,
      });
      suppressed = true;
      // 在不可逆操作前紧邻复核文件身份，不跟随符号链接或删除新替换的文件。
      if (fs.realpathSync(p) !== p || this._dupDiskId(fs.lstatSync(p)) !== diskId) throw new Error("文件状态已变化，请重新扫描");
      fs.unlinkSync(p); // ② 仅删除已复核的本地 .strm
    } catch (err) {
      const reason = err.message;
      if (suppressed) try { this._dupSuppressRemove(p); } catch { this._skipTrace?.("DUP","查重删除","","S_DUP_SUPPRESS","排除项回滚失败，保留主错误"); /* 保留主错误 */ }
      if (self) watcher.clearSelfUnlink(p);
      this._dupAuditAppend({at:new Date().toISOString(),action:"execute",path:p,groupKey,ok:false,error:reason,cloud:"n/a",cloudDelete:"skipped"});
      return {path:p,ok:false,local:"failed",cloud:"n/a",reason:"处理失败："+reason};
    }
    // ③ 文件已经删掉：沿用既有的账本写入，严格读回（整个账本不见也不算成功）。
    let ledgerFailure;
    try {
      watcher._removeRecordByPath(p);
      if (Object.values(this._dupReadLedger(true)).some(r=>r?.path===p)) {
        ledgerFailure = "文件已删，记录未删：对应条目仍在 strm_records";
      }
    } catch (err) {
      ledgerFailure = "文件已删，但未能确认记录已删：" + err.message;
    }
    if (ledgerFailure) {
      // 保留投影抑制，不重建本地文件；staged/skipped 抑制项不允许 watcher 猜测网盘删除。
      const reason = ledgerFailure + "；已保留投影抑制，未触发网盘删除";
      this._dupAuditAppend({at:new Date().toISOString(),action:"execute",path:p,groupKey,ok:false,error:reason,deleted:"unlinked",ledger:"failed",cloud:"skipped",cloudDelete:"skipped"});
      return {path:p,ok:false,local:"deleted",ledger:"failed",cloud:"skipped",reason};
    }
    // 只交给监听器已确定的本地消失事件；它负责落意图并异步排队。
    // 正常 fs.watch 的重复事件会由监听器去重。
    let cloud = coords && !reverse ? "n/a" : "skipped", reason;
    if (handoff) {
      try {
        this._dupSuppressAdd(p,groupKey,{cloudDelete:"pending",coords});
        if (watcher._handleSettledPath(p)) cloud = "pending";
      } catch { this._skipTrace?.("DUP","查重删除","","S_DUP_HANDOFF","交接联动删网盘失败，本地已删除但网盘未排队"); /* 本地已完成，不能误报网盘已排队 */ }
      if (cloud !== "pending") {
        try { this._dupSuppressAdd(p,groupKey,{cloudDelete:"skipped",coords:null}); } catch { this._skipTrace?.("DUP","查重删除","","S_DUP_SUPPRESS","排除项写入失败，保持现有排除状态"); /* 保持现有抑制 */ }
        reason = "本地已删除，未确认联动删网盘已排队";
      }
    } else if (!coords) reason = "缺少唯一的网盘坐标，仅移除本地文件";
    else if (noCloud === true) {
      // 用户显式要求"仅删本地"：网盘保留，但要留痕（审计 + 运行日志），便于事后解释
      reason = "按用户要求仅删本地，网盘文件保留";
      try { this.recordLog(`查重删除（仅本地）：${path.basename(p)}，按用户要求未删除网盘`, "INFO", "DUP"); } catch { /* 日志失败不影响结果 */ }
    }
    this._dupAuditAppend({at:new Date().toISOString(),action:"execute",path:p,groupKey,ok:true,error:"",deleted:"unlinked",cloud,cloudDelete:cloud === "pending" ? "pending" : "skipped"});
    return {path:p,ok:true,local:"deleted",cloud,...(reason ? {reason} : {})};
  }
  // 兼容旧客户端入口；不触碰历史回收文件，历史记录见 dup_audit.ndjson 与处理队列。
  dupRestore() {
    return error("已删除的本地文件无法还原");
  }
  dupPurge() {
    return error("历史删除记录不受影响");
  }

  // ── 抑制清单（查重删除留下的"禁止重建"记录）只读列表 + 移除单条 ──
  // 文件路径固定为 <DATA>/strm_projection_suppress.json（_dupSuppressFile），不接受任何客户端传入的路径。
  dupSuppress() {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    try {
      const entries = this._dupSuppressRead().entries
        .slice()
        .sort((a, b) => String(b.at || "").localeCompare(String(a.at || "")));
      const byState = { pending: 0, staged: 0, skipped: 0, other: 0 };
      for (const entry of entries) {
        const state = String((entry && entry.cloudDelete) || "");
        if (Object.prototype.hasOwnProperty.call(byState, state)) byState[state] += 1;
        else byState.other += 1;
      }
      return ok({ total: entries.length, byState, items: entries });
    } catch (err) {
      return error("读取排除清单失败：" + err.message);
    }
  }

  /** G5：抑制清单里的 pending 长期不收敛（以前只有手工接口、没有调度）。
   *  启动后延迟跑一次有界对账（最多 100 条），之后靠用户手动；失败只记日志不重试。 */
  _scheduleSuppressReconcileOnce() {
    if (this._suppressReconcileTimer) return;
    this._suppressReconcileTimer = setTimeout(async () => {
      this._suppressReconcileTimer = null;
      try {
        const cfg = this.store.getConfig();
        if (cfg.enabled !== true || cfg.dup_enabled === false) return;
        const data = this._dupSuppressRead();
        const pending = data.entries.filter((e) => String((e && e.cloudDelete) || "") === "pending"
          && e.coords && e.coords.pickcode && e.coords.source_cid).length;
        if (!pending) return;
        const r = await this.dupSuppressReconcile({ limit: 100 });
        if (r && r.success) {
          const d = r.data || {};
          if (Number(d.checked) > 0) {
            this.recordLog(
              `启动后自动核对排除清单 ${d.checked} 条：网盘已无 ${Number(d.absent) || 0}、仍在 ${Number(d.present) || 0}、失败 ${Number(d.failed) || 0}`,
              "INFO", "SYSTEM"
            );
          }
        }
      } catch (err) { /* 对账失败不重试、不影响启动 */ }
    }, 60 * 1000);
    if (typeof this._suppressReconcileTimer.unref === "function") this._suppressReconcileTimer.unref();
  }

  /** 清理抑制清单里的测试残留（只匹配明确测试路径；真实记录不动）。 */
  dupSuppressPruneTest(payload) {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    const data = payload && typeof payload === "object" ? payload : {};
    if (Object.keys(data).length > 0) return error("该操作不需要任何参数");
    try {
      const r = this._dupSuppressPruneTest();
      if (!r.ok) return error("排除清单不可写，未做任何修改");
      try { this.recordLog("清理测试排除记录 " + r.removed + " 条，保留 " + r.kept + " 条", "INFO", "SYSTEM"); } catch { /* 日志失败不影响结果 */ }
      return ok(r, "已清理 " + r.removed + " 条测试排除记录");
    } catch (err) {
      return error("清理测试排除记录失败：" + err.message);
    }
  }

  /** 对账：把 pending 的抑制项按网盘实际状态改成 absent/present（只读网盘 + 改本地记录）。 */
  async dupSuppressReconcile(payload) {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    const body = payload && typeof payload === "object" ? payload : {};
    for (const k of Object.keys(body)) {
      if (k !== "limit") return error("只接受 limit 参数");
    }
    const limit = Math.min(100, Math.max(1, parseInt(body.limit, 10) || 40));
    const data = this._dupSuppressRead();
    const all = data.entries.filter((e) => String(e.cloudDelete || "") === "pending" && e.coords && e.coords.pickcode && e.coords.source_cid);
    const targets = all.slice(0, limit);
    if (!targets.length) return ok({ checked: 0, absent: 0, present: 0, failed: 0 }, "没有待核对的记录");
    const config = this.store.getConfig();
    const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
    const client = this._getClient();
    let absent = 0, present = 0, failed = 0;
    for (const e of targets) {
      const coords = e.coords || {};
      try {
        const mapping = mappings.find((m) => m && String(m.id || "") === String(coords.mapping_id || ""));
        const srcPath = String((mapping && (mapping.source_name || mapping.source_path)) || "").replace(/\/+$/, "");
        let dir = String(coords.cloud_dir || "").replace(/\/+$/, "");
        if (!dir) { failed += 1; continue; }
        if (srcPath && (dir === srcPath || dir.indexOf(srcPath + "/") === 0)) dir = dir.slice(srcPath.length);
        const segs = dir.split("/").filter(Boolean);
        let cid = String(coords.source_cid || "");
        let missing = false;
        for (const name of segs) {
          const items = await client.getDirList(cid);
          const found = (Array.isArray(items) ? items : []).find((raw) =>
            raw && typeof raw === "object" && U115Client._isDirectory(raw) && U115Client._itemName(raw) === name);
          if (!found || !U115Client._itemId(found)) { missing = true; break; }
          cid = String(U115Client._itemId(found));
        }
        if (!missing) {
          const items = await client.getDirList(cid);
          const hit = (Array.isArray(items) ? items : []).find((raw) =>
            raw && typeof raw === "object" && !U115Client._isDirectory(raw) && itemPickcode(raw) === String(coords.pickcode));
          if (hit) present += 1; else absent += 1;
          e.cloudDelete = hit ? "present" : "absent";
        } else {
          absent += 1;
          e.cloudDelete = "absent";
        }
        e.cloud_checked_at = new Date().toISOString();
      } catch (err) {
        failed += 1;
      }
      if (absent + present + failed >= 10 && (absent + present + failed) % 10 === 0) {
        try { this._dupSuppressWrite({ entries: data.entries }); } catch { /* 分批写失败留给末尾统一报错 */ }
      }
    }
    try {
      this._dupSuppressWrite({ entries: data.entries });
      this.recordLog("排除清单核对完成：网盘已无 " + absent + " 条，仍在网盘 " + present + " 条，失败 " + failed + " 条", "INFO", "SYSTEM");
    } catch (err) {
      return error("核对结果写回失败：" + err.message);
    }
    return ok({ checked: targets.length, absent, present, failed, remaining: Math.max(0, all.length - targets.length) }, "核对完成：" + absent + " 条网盘已无，" + present + " 条仍在网盘，剩余 " + Math.max(0, all.length - targets.length) + " 条");
  }

  dupSuppressClear(payload) {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    const data = payload && typeof payload === "object" ? payload : {};
    if (Object.keys(data).length > 0) return error("该操作不需要任何参数，请刷新页面后重试");
    try {
      const cleared = this._dupSuppressRead().entries.length;
      if (!this._dupSuppressWrite({ entries: [] })) return error("排除清单不可写，未做任何修改");
      try { this.recordLog(`清空了 ${cleared} 条排除记录`, "INFO", "SYSTEM"); } catch { /* 日志失败不影响结果 */ }
      try { this._dupAuditAppend({ at: new Date().toISOString(), action: "suppress_clear", path: "", groupKey: "", cloudDelete: "", ok: true, error: "", cloud: "n/a" }); } catch { /* 审计失败不影响结果 */ }
      return ok({ cleared });
    } catch (err) {
      return error("清空排除记录失败：" + err.message);
    }
  }

  /** 移除单条抑制记录：按规范化绝对路径精确匹配。
   *  只改抑制清单，不动本地文件、不动网盘文件；移除后该路径可能被下次同步重新生成。 */
  dupSuppressRemove(payload) {
    if (this.store.getConfig().dup_enabled === false) return error("查重功能未启用");
    const raw = payload && typeof payload === "object" ? payload.path : "";
    if (typeof raw !== "string" || !raw || raw.length > 4096 || raw.includes("\0") || !path.isAbsolute(raw)) {
      return error("要移除的排除条目无效（需要完整的绝对路径）");
    }
    let key;
    try { key = path.resolve(raw); } catch { return error("要移除的排除条目无效（路径无法解析）"); }
    // 未规范化的路径（含 .. 段）一律拒绝：唯一键必须是规范化后的绝对路径，杜绝靠路径变形试探文件系统。
    if (key !== raw) return error("要移除的排除条目无效（路径必须已规范化）");
    try {
      const before = this._dupSuppressRead().entries;
      const removedEntry = before.find((entry) => path.resolve(entry.path) === key);
      if (!removedEntry) return error("未找到该排除条目（可能已被移除）");
      const entries = before.filter((entry) => path.resolve(entry.path) !== key);
      if (!this._dupSuppressWrite({ entries })) return error("排除清单不可写，未做任何修改");
      try {
        this._dupAuditAppend({
          at: new Date().toISOString(), action: "suppress_remove", path: key,
          groupKey: String(removedEntry.groupKey || ""), cloudDelete: String(removedEntry.cloudDelete || ""),
          ok: true, error: "", cloud: "n/a",
        });
      } catch { /* 审计写失败不影响移除结果 */ }
      return ok({
        removed: 1,
        remaining: entries.length,
        entry: removedEntry,
        hint: "该操作不删除网盘文件；移除后对应文件可能被下次同步重新生成，下次查重会再次出现",
      });
    } catch (err) {
      return error("移除排除条目失败：" + err.message);
    }
  }

  // ── 1.6.8 清理安全阀状态（<DATA>/strm_cleanup_guard.json，按配对记忆最近三次候选数）──
  _cleanupGuardFile() {
    const dir = this.store.dir || this.store._dir || "";
    return dir ? path.join(dir, `${STRM_CLEANUP_GUARD_FILE}.json`) : "";
  }

  /** 读安全阀状态。文件损坏 → 改名留档 + 按空处理（fail-open：宁可漏拦，也不能永久卡死）。 */
  _readCleanupGuard() {
    const file = this._cleanupGuardFile();
    const blank = { schema: 1, updated_at: 0, mappings: {} };
    if (!file) return blank;
    let raw = "";
    try {
      raw = fs.readFileSync(file, "utf8");
    } catch {
      return blank;   // 不存在 = 首次运行
    }
    try {
      const parsed = JSON.parse(raw);
      const mappings =
        parsed && typeof parsed === "object" && parsed.mappings &&
        typeof parsed.mappings === "object" && !Array.isArray(parsed.mappings)
          ? parsed.mappings
          : {};
      return { schema: 1, updated_at: parseInt(parsed && parsed.updated_at, 10) || 0, mappings };
    } catch (err) {
      try { fs.renameSync(file, `${file}.corrupt-${Date.now()}`); } catch { /* 改名失败也继续 */ }
      console.warn(`[STRM] 清理安全阀状态损坏，已留档并按空状态继续（本轮不拦）：${err.message}`);
      return blank;
    }
  }

  _writeCleanupGuard(data) {
    const file = this._cleanupGuardFile();
    if (!file) return;
    let tmpPath = "";   // 写盘失败时清理临时文件
    const payload = Object.assign({ schema: 1 }, data, { updated_at: Date.now() });
    const tmp = `${file}.tmp`;
    tmpPath = tmp;
    try {
      fs.writeFileSync(tmp, JSON.stringify(payload));
      fs.renameSync(tmp, file);
    tmpPath = "";
    } catch (err) {
    if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      console.warn(`[STRM] 清理安全阀状态写入失败（本轮结论不落盘）：${err.message}`);
    }
  }

  /** 24 小时内被强制放行的次数（用于"阀门可能误配"的告警）。 */
  _cleanupForcedCount24h(entry) {
    const at = Number(entry && entry.forced_at) || 0;
    if (!at || Date.now() - at > 24 * 3600 * 1000) return 0;
    return Math.max(0, parseInt(entry && entry.forced_count_24h, 10) || 0);
  }

  /** 1.6.8 清理安全阀：三道闸 + 落盘观察窗口。
   *  返回 { trip, reason, removed, expected, forced, ratio, cv, mean }，reason 为空表示放行。
   *  注意：这里只做判定与记账，**不删任何文件**（删除由调用方在 trip=false 时执行）。 */
  _cleanupGuard(mappingId, opts) {
    const o = opts || {};
    const removed = Math.max(0, parseInt(o.candidateCount, 10) || 0);
    const expected = Math.max(0, parseInt(o.expectedCount, 10) || 0);
    const errors = Math.max(0, parseInt(o.errors, 10) || 0);
    const force = o.force === true;
    const key = String(mappingId || "default");
    const data = this._readCleanupGuard();
    const prevRaw = data.mappings[key];
    const prev = prevRaw && typeof prevRaw === "object" ? prevRaw : {};
    const windowPrev = Array.isArray(prev.window)
      ? prev.window.filter((w) => w && typeof w === "object").slice(-STRM_CLEANUP_WINDOW)
      : [];

    const total = expected + removed;
    const ratio = total > 0 ? removed / total : 0;
    let reason = "";
    let mean = 0;
    let cv = 0;
    if (removed > 0) {
      if (errors > 0) {
        reason = "fail_writes";                                   // V1：本轮有 .strm 写失败
      } else if (removed > STRM_CLEANUP_ABS_FLOOR && ratio > STRM_CLEANUP_RATIO_MAX) {
        reason = "ratio";                                         // V2：比例超阈值
      } else {
        // V3：把本次并入窗口，满 3 条才判；均值 < MIN_MEAN 一律放行（CV 在均值趋零时必然爆炸）
        const series = windowPrev.map((w) => Math.max(0, parseInt(w.removed, 10) || 0))
          .concat([removed]).slice(-STRM_CLEANUP_WINDOW);
        if (removed > STRM_CLEANUP_ABS_FLOOR && series.length >= STRM_CLEANUP_WINDOW) {
          mean = series.reduce((a, b) => a + b, 0) / series.length;
          if (mean >= STRM_CLEANUP_CV_MIN_MEAN) {
            const variance = series.reduce((a, b) => a + (b - mean) * (b - mean), 0) / series.length;
            cv = Math.sqrt(variance) / mean;
            if (cv > STRM_CLEANUP_CV_MAX) reason = "cv";
          }
        }
      }
    }
    // 1.7.8：force 只允许跳过「比例异常」和「历史波动」两道闸；
    // 「本轮有写失败」永远不可跳过 —— 写失败说明目录/磁盘状态不可信，此时删文件最容易出事。
    const forceAccepted = force && reason !== "fail_writes";
    const forceRejected = force && reason === "fail_writes";
    const trip = reason !== "" && !forceAccepted;

    const window = windowPrev
      .concat([{ at: Date.now(), removed, expected }])
      .slice(-STRM_CLEANUP_WINDOW);
    const next = {
      window,
      last_verdict: forceRejected
        ? "fail_writes_force_rejected"
        : (force ? (reason ? `forced_${reason}` : "forced") : (trip ? reason : "pass")),
    };
    if (trip) {
      next.held = {
        at: Date.now(),
        count: removed,
        ratio: Number(ratio.toFixed(4)),
        reason,
        sample: Array.isArray(o.sample) ? o.sample.slice(0, 20) : [],
        failures: Array.isArray(o.failures) ? o.failures.slice(0, 5) : [],
        force_rejected: forceRejected,
      };
    }
    if (force) {
      next.forced_at = Date.now();
      next.forced_count_24h = this._cleanupForcedCount24h(prev) + 1;
    } else if (prev.forced_at) {
      next.forced_at = Number(prev.forced_at) || 0;
      next.forced_count_24h = this._cleanupForcedCount24h(prev);
    }
    data.mappings[key] = next;
    this._writeCleanupGuard(data);

    return {
      trip, reason, removed, expected, ratio, mean, cv,
      forced: reason !== "" && forceAccepted,
      force_rejected: forceRejected,
      failure_sample: Array.isArray(o.failures) ? o.failures.slice(0, 5) : [],
    };
  }

  // ── 一次性任务台 ──
  /** 对指定的 115 目录立即生成一批 STRM，不落配对配置（记录照写，mapping_id 用 once:<cid>）。 */
  async strmOnce(payload) {
    const data = payload || {};
    if (this.store.getConfig().enabled !== true) {
      return error("应用未启用：请先在设置 →「运行」里打开总开关，再生成 STRM");
    }
    try {
      const sourceCid = String(data.source_cid || "").trim();
      if (!sourceCid) return error("先选一个 115 目录");
      const [targetResolved, targetErr] = this._authorizedLocalPath(data.target_dir);
      if (targetResolved === null) return error(`STRM 输出目录不可用：${targetErr}`);
      const config = this.store.getConfig();
      const baseUrl = this._resolveStrmBaseUrl();
      if (!baseUrl) return error("无法确定 STRM 基础地址（请通过应用页面访问后再生成）");
      if (this._strmBusy) return error("已有 STRM 任务在执行中，请稍候");

      const label = String(data.source_name || "").trim() || sourceCid;
      const mapping = {
        id: `once:${sourceCid}`,
        name: `一次性生成 ${label}`,
        source_cid: sourceCid,
        source_name: String(data.source_name || "").trim(),
        target_dir: targetResolved,
        enabled: true,
      };
      this._strmBusy = true;
      console.log(`[STRM] 一次性生成：${sourceCid} -> ${targetResolved}`);
      const counts = await this._runStrmMapping(
        this._getClient(), mapping, sourceCid, targetResolved, baseUrl,
        true, extensionSet(config.upload_media_extensions)
      );
      const summary = `一次性 STRM：新增 ${counts.added}，更新 ${counts.updated}，删除 ${counts.removed}，跳过 ${counts.skipped}，错误 ${counts.errors}`;
      console.log(`[STRM] ${summary}`);
      this._appendHistory({
        ts: Date.now(), type: "strm", title: `STRM 一次性生成：${label}`,
        detail: summary, ok: counts.errors === 0,
      });
      // 有错误就不宣称成功：success 必须与「本轮零错误」一致（UI 与日志共用此口径）。
      const resp = ok(counts, summary);
      if (counts.errors > 0) resp.success = false;
      return resp;
    } catch (err) {
      if (err instanceof U115AccessLimitError) this._riskPause(err.message);
      console.error(`一次性 STRM 生成失败：${err.message}`);
      this._appendHistory({
        ts: Date.now(), type: "strm", title: "STRM 一次性生成",
        detail: err.message, ok: false,
      });
      return error(`一次性 STRM 生成失败：${err.message}`);
    } finally {
      this._strmBusy = false;
    }
  }

  /**
   * 把指定的本地目录传到指定的 115 目录一次，不落配对配置。
   * 走的是与配置配对完全相同的上传循环（_runUploadMapping），只是配对对象是临时拼的。
   * 入队执行：单个文件之间有风控冷却，同步等会把网关请求挂死。
   */
  uploadOnce(payload) {
    const data = payload || {};
    // A2：总开关关闭时手动入口也要拦住（否则界面说"已停用"，点一下却真上传）
    if (this.store.getConfig().enabled !== true) {
      return error("应用未启用：请先在设置 →「运行」里打开总开关，再手动上传");
    }
    try {
      const [source, sourceErr] = this._authorizedLocalPath(data.source);
      if (source === null) return error(`本地目录不可用：${sourceErr}`);
      const targetCid = String(data.target_cid || "").trim() || "0";
      const targetPath = Object.hasOwn(data, "target_path") ? normalizeUploadOnceTargetPath(data.target_path) : "";
      const mapping = {
        id: `once-upload:${hashString(`${source}|${targetCid}`)}`,
        name: `一次性上传 ${path.basename(source)}`,
        source,
        target_cid: targetCid,
        target_path: targetPath || "/",
        enabled: true,
      };
      this._uploadWorker.submit({ kind: "upload-once", mapping, targetPath });
      return ok(
        { queued: true, source, target_cid: targetCid },
        `已开始把 ${source} 上传到 ${targetPath || "115 根目录"}，完成后可在「历史」查看结果`
      );
    } catch (err) {
      console.error(`一次性上传启动失败：${err.message}`);
      return error(`一次性上传启动失败：${err.message}`);
    }
  }

  /** 后台队列的任务分发：字符串＝配置配对的 id；对象＝一次性任务。 */
  async _runWorkerJob(job) {
    const taskId = `upload-${Date.now()}-${hashString(typeof job === "string" ? job : JSON.stringify(job || {}))}`;
    this._currentTaskId = taskId;
    try {
      if (typeof job === "string") {
        // P1 方案 A：一次上传扫描共用一份访问上限状态，首个 429 即中止本批。
        const limitClient = this._getClient();
        return await limitClient.runWithAccessLimitState(
          limitClient.newAccessLimitState(),
          () => this._runUploadScanOnce(job)
        );
      }
      if (job && typeof job === "object" && job.kind === "upload-once") {
        const limitClient = this._getClient();
        return await limitClient.runWithAccessLimitState(
          limitClient.newAccessLimitState(),
          () => this._runUploadMapping(job.mapping, undefined, job.targetPath)
        );
      }
      return `未知任务: ${JSON.stringify(job)}`;
    } finally {
      this._currentTaskId = null;
    }
  }

  /** D7：上传后生成被跳过时，必须让人看见「为什么没生成」，同一原因每次启动只提示一次。 */
  _noteAutoStrmSkip(reason, hint) {
    try {
      if (!this._autoStrmSkipLogged) this._autoStrmSkipLogged = new Set();
      if (this._autoStrmSkipLogged.has(reason)) return;
      this._autoStrmSkipLogged.add(reason);
      this.recordLog(
        "上传后生成 STRM 已开启，但本次没有生成：" + hint + "（同一原因只提示一次）",
        "WARN", "STRM"
      );
    } catch (err) { /* 日志失败不影响上传 */ }
  }

  /** 单文件 STRM 生成（1.1.5）：媒体文件上传成功后立即生成对应 .strm，
   *  不打全量同步。匹配 STRM 配对：配对源网盘目录 == 上传目标网盘目录，
   *  输出到配对 target_dir（多配对=多目录）。秒传/上传均触发；非媒体扩展名、
   *  未开开关、无匹配配对、输出目录无效 → 静默跳过。 */
  _maybeAutoStrmForFile(uploadMapping, cloudRelPath, fileInfo, txId) {
    // outName 提到 try 外：catch 里写可见性日志要用它，块级 const 在 catch 中不可见。
    let outName = "";
    let tmpPath = "";   // 写盘失败时用于清理临时文件（见 catch）
    try {
      if (this.store.getConfig().upload_generate_strm !== true) return;
      const config = this.store.getConfig();
      const targetCid = String(uploadMapping.targetCid || uploadMapping.target_cid || "");
      if (!targetCid) { this._noteAutoStrmSkip("no_target_cid", "上传配对没有目标目录"); return; }
      const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
      const mapping = mappings.find(
        (m) => m.enabled !== false && String(m.sourceCid || m.source_cid || "") === targetCid
      );
      if (!mapping) {
        this._noteAutoStrmSkip(
          "no_mapping",
          "上传目标目录不是任何 STRM 配对的源目录（去设置 → STRM 配对，把源目录选成这个上传目标目录）"
        );
        return;
      }
      const targetDir = String(mapping.target_dir || mapping.targetDir || "").trim();
      if (!targetDir) { this._noteAutoStrmSkip("no_target_dir", "STRM 配对没有填输出目录"); return; }
      const [dirOK, dirErr] = this._authorizedLocalPath(targetDir);
      if (dirOK === null) {
        this._noteAutoStrmSkip("bad_target_dir", "STRM 配对的输出目录不可用：" + dirErr);
        console.warn(`上传后生成 STRM 失败：输出目录无效 ${targetDir}：${dirErr}`);
        return;
      }
      const name = String(fileInfo.name || "");
      const suffix = path.extname(name).toLowerCase();
      const mediaExts = extensionSet(config.upload_media_extensions);
      if (suffix === "" || !mediaExts.has(suffix)) return; // 只对媒体文件生成
      const baseUrl = this._resolveStrmBaseUrl();
      if (!baseUrl) {
        this._noteAutoStrmSkip("no_base_url", "没填播放地址，也自动检测不到（去设置 → STRM 生成 → 播放地址）");
        console.warn("上传后生成 STRM 失败：无法确定 STRM 基础地址");
        return;
      }
      const rel = sanitizeStrmRel(cloudRelPath); // TOP4：sanitize 防路径穿越
      if (!rel) return;
      outName = strmOutName(rel, false);
      const outPath = path.join(dirOK, outName);
      // 防路径穿越兜底：输出必须落在授权目录内
      const resolvedOut = path.resolve(outPath);
      if (resolvedOut !== path.resolve(dirOK) && !resolvedOut.startsWith(path.resolve(dirOK) + path.sep)) {
        console.warn(`上传后生成 STRM 失败：越界输出路径 ${outName}`);
        return;
      }
      // 删除意图保护（墓碑 + 台账）：用户删掉的 .strm 不因上传兜底再生成。
      if (this._projectionBlocked(outPath)) {
        this._noteProjectionBlocked(outPath, outName);
        return;
      }
      // 写入即记账：反向删除只认账本/内容坐标；秒传即时生成的 .strm 必须立刻有记录，
      // 否则目录监听拿不到网盘坐标，用户删了也不会反应。
      const cloudRel = String(cloudRelPath || "").replace(/\\/g, "/").replace(/^\/+/, "");
      const cloudRelDir = posixDirname(cloudRel);
      let sourceRaw = String(mapping.source_path || mapping.source_name || "").replace(/\\/g, "/");
      if (sourceRaw !== "/") sourceRaw = sourceRaw.replace(/\/+$/, "");
      let cloudDir = "";
      if (sourceRaw) {
        if (!cloudRelDir) cloudDir = sourceRaw;
        else if (sourceRaw === "/") cloudDir = `/${cloudRelDir}`;
        else cloudDir = `${sourceRaw}/${cloudRelDir}`;
      }
      const cloudPath = cloudDir && name
        ? (cloudDir === "/" ? `/${name}` : `${cloudDir}/${name}`)
        : "";
      const accountStrm = () => {
        try {
          const records = this._getStrmRecords();
          this._upsertStrmRecord(records, {
            mapping_id: String(mapping.id || targetCid || "default"),
            mapping_name: String(mapping.name || ""),
            rel: outName,
            path: outPath,
            name,
            // 重传后身份含 size：这里记真值，避免 size 指纹被写成 0
            size: parseInt(fileInfo.size, 10) || 0,
            mtime: parseInt(fileInfo.mtime, 10) || 0,
            pickcode: String(fileInfo.pickcode || ""),
            cloud_path: cloudPath,
            cloud_dir: cloudDir,
            source_cid: targetCid,
            source_path: String(mapping.source_path || mapping.source_name || ""),
            target_dir: String(targetDir),
            synced_at: Math.floor(Date.now() / 1000),
          });
          return this._saveStrmRecords(records);
        } catch (err) {
          console.warn(`[STRM] 上传后记账失败：${err.message}`);
          return false;
        }
      };
      const syncIdentity = () => {
        // 同一路径可能有多个配对各记一条：上传成功后统一刷成新身份，
        // 否则其它配对那条还停在旧 pickcode，反向删除依旧对不上。
        this._syncStrmIdentityForPath(outPath, {
          pickcode: String(fileInfo.pickcode || ""),
          name,
          size: parseInt(fileInfo.size, 10) || 0,
          mtime: parseInt(fileInfo.mtime, 10) || 0,
          cloud_dir: cloudDir,
          cloud_path: cloudPath,
          source_cid: String(targetCid || ""),
        });
      };
      const expires = this._redirectSignExpires(); // TTL（v2）
      const sign = this.buildRedirectSignature(String(fileInfo.pickcode || ""), expires);
      const qs = new URLSearchParams({ pickcode: fileInfo.pickcode, file_name: name, expires, sign });
      // STRM 内容完全对齐插件（strm.py build_strm_url）与全量同步 _runStrmMapping
      const content = `${baseUrl}/api/v1/plugin/P115LiteAssistant/redirect?${qs.toString()}\n`;
      // 已存在且 pickcode/基址一致、expires 仍 >3 天 → 不重写（与全量同步同一判据）。
      let current = "";
      try {
        const stat = fs.statSync(outPath);
        if (stat.isFile() && stat.size < 8192) current = fs.readFileSync(outPath, "utf8");
      } catch { /* 不存在 */ }
      const journalTx = Boolean(txId) && this._journalEnabled();
      // 重传换身份：这条路径的 STRM 马上会被改写，期间的短暂缺失不算用户删除
      if (journalTx) this._noteSelfDelete(outPath, "retransfer");
      if (journalTx) {
        // R2-1：先写台账。台账写失败就停在「已提交待确认」，绝不再改写 STRM。
        if (!accountStrm()) {
          this._stageRetransfer(txId, "committed_pending", { reason: "ledger_write_failed" });
          this.recordLog("重传：记录写入失败，事务停在提交未完成（committed_pending），未改写 STRM", "ERROR", "STRM");
          return;
        }
        this._stageRetransfer(txId, "committed", {});
        // B3/R6-2：身份已换新，重建保护失去意义
        try { this._clearRebuildGuard(outPath); } catch (err) {}
      }
      if (current === content ||
          this._strmContentFresh(current, String(fileInfo.pickcode || ""), baseUrl)) {
        if (!journalTx) accountStrm();
        if (journalTx) this._finishRetransfer(txId, { ok: true, strm: "unchanged" });
        return;
      }
      const outDir = path.dirname(outPath);
      if (!fs.existsSync(outDir)) fs.mkdirSync(outDir, { recursive: true });
      // TOP7：原子写（临时文件 + rename），避免半截 .strm 被播放器读到
      const tmp = `${outPath}.${process.pid}.tmp`;
      tmpPath = tmp;
      fs.writeFileSync(tmp, content);
      fs.renameSync(tmp, outPath);
      tmpPath = "";   // rename 成功：无需清理
      if (!journalTx) accountStrm();
      if (journalTx) this._finishRetransfer(txId, { ok: true, strm: "written" });
      console.debug(`[上传] ${outName} 已生成 STRM`);
    } catch (err) {
      // 失败时清掉写盘留下的临时文件：独立 try，清理失败不影响原始错误与日志行为
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      // B2：失败不能只留在控制台。此处原本只有 console.warn，但 Server 构造时已把
      // console.warn 挂到 recordLog（server.js:2432），二者并存会在界面重复记一条；
      // 因此改为单条显式 WARN，既保留文件名+原因，又不双写。
      this.recordLog(`上传后自动生成 STRM 失败：${outName}（${err.message}）`, "WARN", "STRM");
    }
  }

  // 整轮上传完成（上传队列自然清空）后，防抖触发一次全量 STRM 同步作为兜底。
  // 逐文件 _maybeAutoStrmForFile 只覆盖「本轮新增/变更」的媒体，无法补齐：
  //   - 账本已记为「未变更」而被上传扫描跳过（server.js 增量分支不生成 STRM）、
  //     但本地 .strm 缺失（历史上传、或曾被失效清理删除）的媒体；
  //   - 同名不同扩展冲突（a.mkv/a.mp4）、字幕侧车等逐文件路径不处理的情形。
  // 全量同步按网盘目录树重建，天然覆盖上述缺口并清理失效项——即「上传后生成 STRM」
  // 设计中原定接线的兜底通道（此前 UploadWorker onIdle 传 null 导致从未触发）。
  _scheduleUploadStrmSync() {
    try {
      const config = this.store.getConfig();
      if (config.upload_generate_strm !== true) return; // 尊重用户开关，关闭时不自动同步
      const mappings = config.strm_mappings;
      if (!Array.isArray(mappings) || !mappings.some((m) => m && m.enabled !== false)) {
        this._noteAutoStrmSkip("no_enabled_mapping", "没有任何启用的 STRM 配对，上传后不会生成 STRM");
        return;
      }
      // 防抖：一轮上传常提交多条配对，合并为一次全量同步，避免重复扫描网盘目录树。
      if (this._uploadStrmSyncTimer) clearTimeout(this._uploadStrmSyncTimer);
      this._uploadStrmSyncTimer = setTimeout(() => {
        this._uploadStrmSyncTimer = null;
        if (this._strmBusy) return;      // 已有同步在跑：其结果已覆盖本轮，不重复发起
        if (this._riskLimited()) {
          // P0-1：冷却期不能「静默蒸发」本轮兜底同步——记 WARN，并在冷却结束后延后补跑一次。
          // 每轮冷却最多补跑 1 次：已用过则只告警放弃，等下一个冷却周期或下一次正常触发。
          if (this._strmRiskRetryUsed) {
            this.recordLog(
              "风控冷却中：延后补跑已用尽（每轮冷却最多补跑一次），本次不再发起",
              "WARN", "STRM"
            );
            return;
          }
          this._strmRiskRetryUsed = true;
          const remaining = this._riskCooldownRemaining();
          const delayMs = Math.max(1, remaining);
          this.recordLog(
            `风控冷却中：本轮上传后自动 STRM 同步未发起，将在 ${Math.ceil(delayMs / 1000)} 秒后延后补跑一次`,
            "WARN", "STRM"
          );
          // 复用同一调度入口（防抖 / _strmBusy / 开关校验均不变）；若到点仍在冷却，
          // 上面的「已用尽」分支会兜住，不会再次延后，避免紧循环。
          if (this._uploadStrmRiskRetryTimer) clearTimeout(this._uploadStrmRiskRetryTimer);
          this._uploadStrmRiskRetryTimer = setTimeout(() => {
            this._uploadStrmRiskRetryTimer = null;
            this._scheduleUploadStrmSync();
          }, delayMs);
          if (typeof this._uploadStrmRiskRetryTimer.unref === "function") {
            this._uploadStrmRiskRetryTimer.unref();
          }
          return;
        }
        this.strmSync({}).catch((err) => console.warn(`上传后自动 STRM 同步失败：${err.message}`));
      }, 5000);
      if (this._uploadStrmSyncTimer && typeof this._uploadStrmSyncTimer.unref === "function") {
        this._uploadStrmSyncTimer.unref();
      }
    } catch (err) {
      console.warn(`调度上传后 STRM 同步失败：${err.message}`);
    }
  }


  // ── 302 取链 ──
  async link(payload) {
    const data = payload || {};
    const pickcode = String(data.pickcode || "").trim();
    if (!pickcode) return error("该文件缺少网盘标识，请重新扫描后再试");
    const userAgent = String(data.ua || data.user_agent || "").trim() || undefined;
    const mode = String(data.mode || "").trim() || undefined;
    try {
      const url = await this._getClient().getDownloadUrl(pickcode, userAgent, mode);
      if (!url) {
        this.recordLog("302 取链失败：115 未返回下载地址（文件编号=" + String(pickcode || "").slice(0, 4) + "***）", "WARN", "LINK");
        return error("取链失败，115 未返回下载地址");
      }
      const expires = this._redirectSignExpires(); // TTL（v2）
      const sign = this.buildRedirectSignature(pickcode, expires);
      const redirectUrl = `/app/${this._appName || "p115assistant"}/redirect?pickcode=${encodeURIComponent(pickcode)}&expires=${expires}&sign=${sign}`;
      return ok({ url, pickcode, redirect_url: redirectUrl });
    } catch (err) {
      console.error(`取链失败：${err.message}`);
      this.recordLog("302 取链失败：" + err.message, "WARN", "LINK");
      return error(`取链失败：${err.message}`);
    }
  }

  // ── 302 匿名跳转签名（对齐插件 strm.py 的 build_redirect_signature）──
  // v2（带 TTL）：payload = p115liteassistant:v2:{pickcode}:{expires}，过期即失效。
  // v1（无 TTL）仅用于兼容旧 STRM/旧链接，新增 STRM 一律 v2。
  buildRedirectSignature(pickcode, expires) {
    const secret = this.store.getRedirectSecret();
    // pickcode 归一（对齐插件 normalize_pickcode：小写化），防止大小写变异导致验签失败
    const normalized = String(pickcode || "").trim().toLowerCase();
    const payload = expires
      ? `p115liteassistant:v2:${normalized}:${String(expires)}`
      : `p115liteassistant:v1:${normalized}`;
    return crypto.createHmac("sha256", String(secret)).update(payload).digest("hex");
  }

  /** TTL 默认 7 天；expires 取「今天结束 + TTL」的粗粒度日界窗口：
   * 同一天内生成的签名保持一致（STRM 内容稳定，增量同步不会每天全量重写），
   * 且生成的签名至少有 ~6 天有效期。 */
  _redirectSignExpires() {
    const days = 7;
    const now = new Date();
    const endOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate(), 23, 59, 59);
    return Math.floor(endOfToday.getTime() / 1000) + days * 86400;
  }

  /**
   * 现有 .strm 是否仍可用（1.4.9 修复每日全量重写）：
   * 基址一致 + pickcode 一致 + expires 距今超过 3 天，视为内容未变化。
   * 每日同步的 expires 会随「今天结束 + 7 天」漂移，只比字符串会导致每天重写全部文件，
   * 既耗时又把用户删除的 .strm 复活；这里允许签名不同但仍在有效期内。
   */
  _strmContentFresh(current, pickcode, baseUrl) {
    const tPerf = PERF.on ? Date.now() : 0;
    try {
      return this._strmContentFreshInner(current, pickcode, baseUrl);
    } finally {
      if (tPerf) perfAdd("parseMs", "parseN", tPerf);
    }
  }

  _strmContentFreshInner(current, pickcode, baseUrl) {
    const text = String(current || "").trim();
    if (!text) return false;
    const marker = "/api/v1/plugin/P115LiteAssistant/redirect?";
    const idx = text.indexOf(marker);
    if (idx < 0) return false;
    if (text.slice(0, idx) !== String(baseUrl || "")) return false;
    let params;
    try {
      params = new URL(text).searchParams;
    } catch {
      return false;
    }
    if (String(params.get("pickcode") || "") !== String(pickcode || "")) return false;
    const expires = parseInt(params.get("expires"), 10);
    if (!Number.isFinite(expires)) return false;
    return expires > Math.floor(Date.now() / 1000) + STRM_FRESHNESS_MIN_SECONDS;
  }

  verifyRedirectSignature(pickcode, sign, expires) {
    const candidate = String(sign || "").trim().toLowerCase();
    const normalized = String(pickcode || "").trim().toLowerCase();
    if (!candidate || !pickcode) return false;
    const safeEq = (expected) => {
      if (candidate.length !== expected.length) return false;
      try {
        return crypto.timingSafeEqual(Buffer.from(candidate), Buffer.from(expected));
      } catch {
        return false;
      }
    };
    // v2：带 expires → 校验签名 + TTL（过期即拒，杜绝「播放签名永久有效」）
    if (expires !== undefined && expires !== null && expires !== "") {
      const exp = Number(String(expires).trim());
      if (!Number.isFinite(exp) || exp <= 0) return false;
      if (Date.now() / 1000 > exp) return false; // 已过期
      return safeEq(this.buildRedirectSignature(normalized, String(expires).trim()));
    }
    // v1（无 expires）= 永久有效，等于签名一旦泄露就永久可用。
    // 默认拒绝；只有显式打开 redirect_allow_v1（迁移期临时开关）才放行。
    // 旧的 v1 STRM 会在下一轮同步时被判为「不新鲜」并重写成 v2。
    let allowV1 = false;
    try {
      allowV1 = this.store.getConfig().redirect_allow_v1 === true;
    } catch (err) { allowV1 = false; }
    if (allowV1) return safeEq(this.buildRedirectSignature(normalized));
    if (!this._v1RejectLogged) {
      this._v1RejectLogged = true;
      this.recordLog(
        "已拒绝无过期时间的旧播放签名（v1）。旧 STRM 会在下一轮同步自动重写为带 TTL 的新签名。",
        "WARN", "LINK"
      );
    }
    return false;
  }

  // ── 匿名 302 目标：验签通过后按播放器 UA 取链 ──
  // 对齐插件 api.py redirect：URL 缓存（TTL=链接寿命-300s 安全窗口）、
  // singleflight 并发去重、取链失败重试 3 次（限流/认证错误不重试）。
  async redirectTarget(pickcode, sign, file_name, userAgent, expires) {
    const normalized = String(pickcode || "").trim();
    if (!normalized || !sign) return { code: 400, message: "缺少 pickcode 或签名" };
    if (!this.verifyRedirectSignature(normalized, sign, expires)) {
      return { code: 403, message: expires ? "播放签名已过期或无效" : "无效播放签名" };
    }
    const ua = String(userAgent || "").trim();
    const cacheKey = `${normalized}|${ua}`;
    // 1) 缓存命中
    const cached = this._redirectUrlCache && this._redirectUrlCache.get(cacheKey);
    if (cached && cached.expireAt > Date.now()) {
      return { code: 302, url: cached.url, file_name: String(file_name || "").trim() };
    }
    // 2) singleflight：同 pickcode 并发共享同一次取链
    if (this._redirectInflight && this._redirectInflight.has(cacheKey)) {
      try {
        const url = await this._redirectInflight.get(cacheKey);
        return { code: 302, url, file_name: String(file_name || "").trim() };
      } catch (err) {
        return { code: 502, message: `取链失败：${err.message}` };
      }
    }
    const inflightPromise = this._fetchRedirectUrlWithRetry(normalized, ua)
      .then((url) => {
        if (url && this._redirectUrlCache) {
          const ttlMs = this._redirectUrlTtlMs(url);
          this._redirectUrlCache.set(cacheKey, { url, expireAt: Date.now() + ttlMs });
          // 容量裁剪：清过期 + 超上限删最旧
          if (this._redirectUrlCache.size > (this._redirectCacheMax || 2048)) {
            const now = Date.now();
            for (const [k, v] of this._redirectUrlCache) {
              if (v.expireAt <= now) this._redirectUrlCache.delete(k);
            }
            while (this._redirectUrlCache.size > (this._redirectCacheMax || 2048)) {
              const oldestKey = this._redirectUrlCache.keys().next().value;
              this._redirectUrlCache.delete(oldestKey);
            }
          }
        }
        return url;
      })
      .finally(() => {
        if (this._redirectInflight) this._redirectInflight.delete(cacheKey);
      });
    if (this._redirectInflight) this._redirectInflight.set(cacheKey, inflightPromise);
    try {
      const url = await inflightPromise;
      if (!url) return { code: 502, message: "取链失败，115 未返回下载地址" };
      return { code: 302, url, file_name: String(file_name || "").trim() };
    } catch (err) {
      console.error(`匿名取链失败：${err.message}`);
      return { code: 502, message: `取链失败：${err.message}` };
    }
  }

  // 取链 + 重试 3 次（对齐插件 retry_call；限流/认证错误不重试）
  async _fetchRedirectUrlWithRetry(pickcode, ua) {
    let lastErr;
    for (let attempt = 1; attempt <= 3; attempt++) {
      try {
        return await this._getClient().getDownloadUrl(pickcode, ua || undefined);
      } catch (err) {
        lastErr = err;
        const msg = String((err && err.message) || "");
        // 限流/认证类错误不重试（重试也无意义且加剧限流）
        if (/限流|Access|认证|登录|Auth|Rate|frequency|频繁/i.test(msg)) {
          throw err;
        }
        if (attempt < 3) await new Promise((r) => setTimeout(r, attempt * 1000));
      }
    }
    throw lastErr || new Error("取链失败");
  }

  // 从 115 下载链接的 t 参数计算缓存 TTL：剩余寿命 - 300s 安全窗口；无 t 参数兜底 15 分钟
  _redirectUrlTtlMs(url) {
    try {
      const u = new URL(url);
      const t = u.searchParams.get("t");
      if (t) {
        const remaining = parseInt(t, 10) * 1000 - Date.now() - 300 * 1000;
        if (remaining > 0) return remaining;
      }
    } catch { /* 非 URL 或解析失败，走兜底 */ }
    return 15 * 60 * 1000;
  }

  // ── stream 本地流代理（1.4.1）──
  // 根治「飞牛影视首次播放 403」：115 直链的完整 GET（无 Range）同一 URL 只允许成功一次，
  // 二次完整 GET 必 403 invalid signature；Range/HEAD 可无限复用（206）。
  // 策略：完整 GET → 每次强制取新直链（绝不复用/共享）；Range/HEAD → 复用缓存直链（TTL 12s）。
  async streamProxy(pickcode, sign, file_name, userAgent, expires, rangeHeader, isHead) {
    const normalized = String(pickcode || "").trim();
    if (!normalized || !sign) return { code: 400, message: "缺少 pickcode 或签名" };
    if (!this.verifyRedirectSignature(normalized, sign, expires)) {
      return { code: 403, message: expires ? "播放签名已过期或无效" : "无效播放签名" };
    }
    const ua = String(userAgent || "").trim();
    const hasRange = Boolean(rangeHeader) || Boolean(isHead);
    let url = "";
    let linkErr = null;
    try {
      if (hasRange) {
        // Range/HEAD：缓存命中复用；未命中取链并缓存（TTL 12s）
        const cached = this._streamUrlCache && this._streamUrlCache.get(normalized);
        if (cached && cached.expireAt > Date.now()) {
          url = cached.url;
        } else {
          url = await this._fetchRedirectUrlWithRetry(normalized, ua);
          if (url && this._streamUrlCache) {
            this._streamUrlCache.set(normalized, { url, expireAt: Date.now() + 12000 });
            if (this._streamUrlCache.size > (this._streamCacheMax || 512)) {
              const now = Date.now();
              for (const [k, v] of this._streamUrlCache) {
                if (v.expireAt <= now) this._streamUrlCache.delete(k);
              }
              while (this._streamUrlCache.size > (this._streamCacheMax || 512)) {
                const oldestKey = this._streamUrlCache.keys().next().value;
                this._streamUrlCache.delete(oldestKey);
              }
            }
          }
        }
      } else {
        // 完整 GET：强制新直链（115 完整 GET 单次有效，缓存直链二次完整 GET 必 403）
        url = await this._fetchRedirectUrlWithRetry(normalized, ua);
      }
    } catch (err) {
      linkErr = err;
    }
    if (!url) return { code: 502, message: linkErr ? `取链失败：${linkErr.message}` : "取链失败，115 未返回下载地址" };
    try {
      const proxyRes = await this._proxyHttpRequest(url, rangeHeader, ua);
      const outHeaders = {};
      for (const k of ["content-type", "content-length", "content-range", "accept-ranges", "etag", "last-modified"]) {
        const v = proxyRes.headers[k];
        if (v !== undefined) outHeaders[k] = v;
      }
      return { code: 200, status: proxyRes.statusCode || 200, headers: outHeaders, body: proxyRes };
    } catch (err) {
      console.error(`stream 代理转发失败：${err.message}`);
      return { code: 502, message: `代理转发失败：${err.message}` };
    }
  }

  // stream 代理向 115 发起的 HTTP 请求（http/https 自适应，透传 Range/UA）
  _proxyHttpRequest(url, rangeHeader, ua) {
    return new Promise((resolve, reject) => {
      let parsed;
      try { parsed = new URL(url); } catch { reject(new Error("非法下载地址")); return; }
      const mod = parsed.protocol === "https:" ? https : http;
      const headers = {
        "User-Agent": ua || "curl/8.0",
        Connection: "close",
      };
      if (rangeHeader) headers.Range = rangeHeader;
      const req = mod.get(parsed, { headers }, (res) => resolve(res));
      req.setTimeout(20000, () => { req.destroy(new Error("115 响应超时")); });
      req.on("error", (err) => reject(err));
    });
  }

  // ── 执行历史 ──
  // 批 3 第 3 步：薄包装 → records({scope:"task"})；新表不存在时统一回落旧表。
  // 出参保持旧契约：{items:[{ok,detail,title,ts,type,...}]}（ts 为 epoch 毫秒）。
  history(payload) {
    try {
      const params = payload && typeof payload === "object" && !Array.isArray(payload) ? payload : {};
      let limit = parseInt(params.limit, 10);
      if (!Number.isFinite(limit) || limit <= 0) limit = 50;
      if (limit > 2000) limit = 2000;
      this._ensureRecordsMigrated();
      if (this._recordsTableActive()) {
        const res = this.records({ scope: "task", limit, type: params.type, source: params.source });
        if (!res.success) return error(res.message);
        // records 的 item 已含 legacy 对象；这里只取 toLegacy 字段，保持旧出参逐字段不变。
        return ok({ items: res.data.items.map((it) => it.legacy), source: "records" });
      }
      const items = this.store.getHistory();
      return ok({ items });
    } catch (err) {
      console.error(`读取执行历史失败：${err.message}`);
      return error(`读取执行历史失败：${err.message}`);
    }
  }

  /**
   * 批 3：惰性迁移（只跑一次，幂等）。
   * 开关关闭 → 不触达文件系统，返回 false（读路径继续走旧表）。
   * marker 存在 → 迁移器内部直接 skipped，读路径照样切新表；回滚 = 删 records.ndjson + marker。
   */
  _ensureRecordsMigrated() {
    if (this._recordsMigrateDone) return this._recordsFrozenFlag;
    this._recordsMigrateDone = true;
    if (!this._recordsSink) return false;
    try {
      // S1-①：旧历史文件名以 store 常量为准（store.js:86 HISTORY_KEY），不得硬编码。
      const historyPath = typeof this.store.historyFilePath === "function"
        ? this.store.historyFilePath()
        : path.join(this.store.dir, "p115assistant_history.json");
      const tMigrate = Date.now();
      const runMigrate = () => recordModel.migrateLegacy({
        dir: this.store.dir,
        historyPath,
        runLogPath: this._logFile,
        max: this._logMax,
      });
      // M1：非空判据改为「解析后判断」——旧文件可能是 `[ ]`/`[\n]` 这类字节非空但数组为空的形态，
      // 用 size>2 会让守卫每次启动都命中、永不冻结。解析失败（坏 JSON）按"非空"保守处理，不冻结。
      let legacyNonEmpty = false;
      try {
        const parsed = JSON.parse(fs.readFileSync(historyPath, "utf8"));
        legacyNonEmpty = Array.isArray(parsed) && parsed.length > 0;
      } catch {
        try {
          legacyNonEmpty = fs.existsSync(historyPath) && fs.statSync(historyPath).size > 2;
        } catch { this._skipTrace?.("SYSTEM","记录迁移","","S_RECORDS_MARKER","迁移标记读不到，按未知处理（保守不拦）"); /* 读不到按"未知"处理：保守不拦 */ }
      }

      let res = runMigrate();
      // 中毒 marker 自愈：marker 记着「迁出 0 条历史」但旧历史文件非空 → 上次是按错路径跑的，删 marker 重试一次。
      if (res.skipped && legacyNonEmpty) {
        let poisoned = false;
        try {
          const mk = JSON.parse(fs.readFileSync(this._recordsMarker, "utf8"));
          poisoned = Number((mk && mk.from_history) || 0) === 0;
        } catch { this._skipTrace?.("SYSTEM","记录迁移","","S_RECORDS_MARKER","迁移标记不可读，保持 skipped"); /* marker 读不了就保持 skipped */ }
        if (poisoned) {
          try { fs.unlinkSync(this._recordsMarker); } catch { /* 删不掉就保持 skipped */ }
          res = runMigrate();
        }
      }
      this._recordsMigrate = res;
      this._recordsFrozenFlag = res.ok !== false;
      // S1-①守卫：旧历史文件确实存在且非空，却一条都没迁过来 → 不切读路径（避免历史/日志面板白屏）。
      // 同时删掉本次写下的 marker，让下次启动用正确路径重试（否则第二次启动会因 skipped 直接白屏）。
      if (this._recordsFrozenFlag && !res.skipped && legacyNonEmpty &&
          Number(res.fromHistory || 0) === 0) {
        this._recordsFrozenFlag = false;
        this._recordsMigrate = Object.assign({}, res, { ok: false, reason: "history_not_found" });
        try { fs.unlinkSync(this._recordsMarker); } catch { /* 忽略 */ }
        console.warn(`记录迁移：旧历史文件非空但未迁出任何条目（${historyPath}），本次不切换读路径`);
      }
      this._recordsMigrateMs = Date.now() - tMigrate;
      // 建议 3：首次真实迁移后留一条可 grep 的耗时痕迹。
      // 直接写 stdout：绝不走 console（console 已被 hook 成 recordLog，会写进新表），
      // 也绝不写旧表/新表——迁移明细以 recordsMigrationStatus() 结构化暴露。
      if (!res.skipped && Number(res.fromHistory || 0) > 0) {
        try {
          process.stdout.write(
            `[records] 迁移完成：历史 ${Number(res.fromHistory || 0)} 条、日志 ${Number(res.fromLog || 0)} 条，` +
            `新表 ${Number(res.total || 0)} 条，冻结=${this._recordsFrozenFlag}，耗时 ${this._recordsMigrateMs} ms\n`
          );
        } catch { this._skipTrace?.("SYSTEM","记录迁移","","S_RECORDS_MIGRATE","迁移输出失败，保留原记录"); /* 输出失败不影响迁移结果 */ }
      }
    } catch (err) {
      this._recordsMigrate = { ok: false, reason: "exception", error: String((err && err.message) || err) };
      this._recordsSinkErr = true;
      this._recordsFrozenFlag = false;
    }
    return this._recordsFrozenFlag;
  }

  /** 任务/结果型记录，按时间降序（与旧 TaskHistory.unshift 的顺序一致）。 */
  _taskRecords() {
    return recordModel
      .readRecords({ dir: this.store.dir })
      .filter((rec) => recordModel.isTaskEvent(rec && rec.event))
      .sort((a, b) => (Date.parse(b && b.ts) || 0) - (Date.parse(a && a.ts) || 0));
  }

  /** 过程/诊断型记录（TASK_EVENTS 的互补集），按时间升序（与旧 _logTail 的追加顺序一致）。 */
  _logRecords() {
    let source = null;
    // 新表 active 时优先读 RecordsSink 内存环，避免每 4s 全表 readFileSync + JSON.parse。
    if (this._recordsSink && this._recordsTableActive()) {
      try {
        if (typeof this._recordsSink._ensureLoaded === "function") this._recordsSink._ensureLoaded();
        if (Array.isArray(this._recordsSink.ring) && this._recordsSink.ring.length) {
          source = this._recordsSink.ring;
        }
      } catch {
        /* 环读取失败回落文件 */
      }
    }
    if (!source) source = recordModel.readRecords({ dir: this.store.dir });
    return source
      .filter((rec) => !recordModel.isTaskEvent(rec && rec.event))
      .sort((a, b) => (Date.parse(a && a.ts) || 0) - (Date.parse(b && b.ts) || 0));
  }

  // ── 清空执行历史（保留今日签到成功记录，防止重启后签到窗口内重复签到）──
  // 批 3 第 3 步：薄包装 → recordsClear({scope:"task"})；新表不存在时走旧 store.clearHistory。
  clearHistory(payload) {
    try {
      this._ensureRecordsMigrated();
      if (this._recordsTableActive()) {
        const res = this.recordsClear({ scope: "task" });
        // 不再吞掉 _clearTaskRecords 的写盘失败：recordsClear 失败即 success:false。
        if (!res.success) return error(res.message);
        return ok({ removed: res.data.cleared, kept: res.data.kept, source: "records" });
      }
      const removed = this.store.clearHistory();
      return ok({ removed });
    } catch (err) {
      console.error(`清空执行历史失败：${err.message}`);
      return error(`清空执行历史失败：${err.message}`);
    }
  }

  /**
   * 批 3：清任务型记录但保住签到语义（设计 §6.3 硬约束）。
   * 判定从旧的 type/ok 换成新的 source/status，谓词等价：仅保留 source=CHECKIN && status=ok && 本地当天。
   * 日志型记录一条不动。写盘失败只记标记（不影响主流程）。
   */
  _clearTaskRecords() {
    try {
      const now = new Date();
      const dayKey = `${now.getFullYear()}-${now.getMonth() + 1}-${now.getDate()}`;
      const all = recordModel.readRecords({ dir: this.store.dir });
      const kept = [];
      let removed = 0;
      for (const rec of all) {
        if (!recordModel.isTaskEvent(rec && rec.event)) { kept.push(rec); continue; }
        const d = new Date(Date.parse(rec && rec.ts) || 0);
        const recDay = Number.isNaN(d.getTime())
          ? ""
          : `${d.getFullYear()}-${d.getMonth() + 1}-${d.getDate()}`;
        const keepCheckin = rec.source === "CHECKIN" && rec.status === "ok" && recDay === dayKey;
        if (keepCheckin) kept.push(rec);
        else removed += 1;
      }
      // 必须经 sink 原子重写并**同步内存环**：只直接写文件会让 sink.ring 仍持有已删记录，
      // 下次 record() 触发压实时把它们重新写回（删除被「复活」）。
      if (this._recordsSink && typeof this._recordsSink.replaceAll === "function") {
        const res = this._recordsSink.replaceAll(kept);
        if (res && res.written === false) {
          this._recordsSinkErr = true;
          // 旧实现这里只打日志并返回 removed，action 会误报 success:true；改为抛出由上层转 error。
          throw new Error(`清空记录（新表）写盘失败：${res.reason || "io_error"}`);
        }
      } else {
        const body = kept.map((rec) => JSON.stringify(rec)).join("\n");
        const file = path.join(this.store.dir, "records.ndjson");
        const tmp = file + ".tmp";
        try {
          fs.writeFileSync(tmp, body ? body + "\n" : "");
          fs.renameSync(tmp, file);
        } catch (writeErr) {
          try { fs.unlinkSync(tmp); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ }
          throw writeErr;
        }
      }
      return removed;
    } catch (err) {
      this._recordsSinkErr = true;
      console.warn(`清空记录（新表）失败：${err.message}`);
      throw err;
    }
  }

  /**
   * 批 3：旧表冻结后的历史写入通道。
   * 已迁移 → 只写新表（旧 p115assistant_history.json 不再增长）；未迁移 → 原样走 store.appendHistory。
   */
  /** 签到账本：独立文件，不参与 records.ndjson 的 2000 条环形压实。 */
  _checkinLedger() {
    if (!this._checkinLedgerInstance) {
      const dir = (this.store && (this.store.dir || this.store._dir)) || "";
      this._checkinLedgerInstance = new CheckinLedger({ dir });
    }
    return this._checkinLedgerInstance;
  }

  /** 把 records.ndjson 里既有的签到记录迁进账本；幂等（按 originId/id 去重）。 */
  _ensureCheckinLedgerMigrated() {
    if (this._checkinLedgerMigrated) return;
    this._checkinLedgerMigrated = true;
    try {
      const dir = (this.store && (this.store.dir || this.store._dir)) || "";
      const res = this._checkinLedger().migrateFromRecords(path.join(dir, "records.ndjson"));
      if (res && res.migrated > 0) console.log("签到记录迁移：" + res.migrated + " 条（原有 " + res.seen + " 条签到记录）");
    } catch (err) {
      console.warn("签到记录迁移失败（不影响签到）：" + ((err && err.message) || err));
    }
  }

  _appendHistory(item, taskId) {
    const tid = String(taskId || (item && item.taskId) || this._currentTaskId || "").trim() || null;
    const entry = tid ? Object.assign({}, item, { taskId: tid }) : item;
    // 签到单独记账：不受 records.ndjson 环形压实影响（按 originId 去重，重复执行不写重）
    if (entry && String(entry.type || "") === "checkin") {
      try {
        this._ensureCheckinLedgerMigrated();
        this._checkinLedger().append(recordModel.fromLegacyHistory(entry, { id: "" }));
      } catch (err) {
        console.warn("写签到记录失败（不影响签到）：" + ((err && err.message) || err));
      }
    }
    this._ensureRecordsMigrated();
    if (this._recordsFrozenFlag && this._recordsSink) {
      try {
        this._recordsSeq += 1;
        const rec = recordModel.fromLegacyHistory(entry, {
          id: `${this._recordsProcStart}-${this._recordsSeq}`,
        });
        rec.taskId = tid;
        const res = this._recordsSink.record(rec);
        // S1-②：record() 失败时返回 {written:false}（不抛错）；必须回退旧表，否则该条历史静默丢失。
        if (res && res.written === false) {
          this._recordsWriteFallback += 1;
          console.warn(`写记录（新表）未成功（${(res && res.reason) || "unknown"}），回退旧表：${entry && entry.title}`);
          return this.store.appendHistory(entry);
        }
        return;
      } catch (err) {
        this._recordsSinkErr = true;
        console.warn(`写记录（新表）失败，回退旧路径：${err.message}`);
      }
    }
    return this.store.appendHistory(entry);
  }

  /**
   * 双源统一选择器：新表「存在或已迁移」就一律读新表，否则一律读旧表。
   * 开关只决定是否写新表，不再让 history 与 records 各自选源。
   */
  _recordsTableActive() {
    if (!this._recordsSink) return false; // 开关关闭 = 完全旧行为；读写同源，避免「写旧读新」。
    if (this._recordsFrozenFlag) return true;
    try {
      return fs.existsSync(path.join(this.store.dir, "records.ndjson"));
    } catch {
      return false;
    }
  }

  /** 新表不存在时的旧源兜底：history/run-log → 统一记录对象（不写盘、不建新文件）。 */
  _legacyRecords(scope) {
    const out = [];
    if (scope === "task") {
      const items = this.store.getHistory();
      for (let i = 0; i < items.length; i += 1) {
        const rec = recordModel.fromLegacyHistory(items[i], { id: `legacy-h-${i}` });
        rec.taskId = (items[i] && items[i].taskId) ? String(items[i].taskId) : null;
        if (recordModel.isTaskEvent(rec.event)) out.push(rec);
      }
      return out;
    }
    const lines = this._logTail.slice();
    for (let i = 0; i < lines.length; i += 1) {
      out.push(recordModel.fromLegacyLog(lines[i], { id: `legacy-l-${i}`, date: new Date() }));
    }
    return out;
  }

  /**
   * 开关关闭/无新表时的清空兜底：task 清 history JSON（保留当日签到），log 清内存环与 run-log。
   * 与 recordsClear 一样返回 {cleared, kept, scope}，保证关闭态「读旧源也清旧源」。
   */
  _clearLegacyRecords(scope) {
    const range = this._recordsLocalDayRange(new Date());
    let cleared = 0;
    let kept = 0;
    if (scope === "task" || scope === "all") {
      const items = this.store.getHistory();
      for (const it of items) {
        if (!it || it.type !== "checkin" || it.ok !== true) continue;
        const ms = Number(it.ts) || 0;
        if (ms >= range.start && ms < range.end) kept += 1;
      }
      cleared += this.store.clearHistory();
    }
    if (scope === "log" || scope === "all") {
      cleared += this._logTail.length;
      this._logTail = [];
      this._compactLog();
    }
    return ok({ cleared, kept, scope });
  }

  /**
   * 批 3 主线第 1 步：统一记录读接口（GET /action/records）。
   * scope=task|log 为互补两集（isTaskEvent 划分，任何记录必落且只落一区）。
   * 参数：scope(必填) / limit / offset / cursor / event / level / source / taskId / since。
   * 响应：{ items, total?(仅 task), has_more, next_cursor }。
   * 每条 item 同时带新字段、toLegacy 平铺兼容字段与 legacy 对象（legacy.ts 与顶层 ISO ts 冲突，
   * 平铺兼容值另置 legacy_ts）。任何异常都收敛为 success:false，绝不抛到主流程。
   */
  records(payload) {
    try {
      const params = payload && typeof payload === "object" && !Array.isArray(payload) ? payload : {};
      // 兼容旧调用：不带 scope 时按运行日志处理（1.7 以前/第三方脚本都不传）
      const scopeRaw = String(params.scope || "").trim().toLowerCase();
      const scope = scopeRaw || "log";
      if (scope !== "task" && scope !== "log") {
        return error("记录范围不合法：只能是 log 或 task");
      }

      const defaultLimit = scope === "task" ? 50 : 300;
      let limit = parseInt(params.limit, 10);
      if (!Number.isFinite(limit) || limit <= 0) limit = defaultLimit;
      if (limit > 2000) limit = 2000;

      let offset = parseInt(params.offset, 10);
      if (!Number.isFinite(offset) || offset < 0) offset = 0;
      const cursor = params.cursor == null ? "" : String(params.cursor).trim();
      const before = params.before == null ? "" : String(params.before).trim();

      const sinceRaw = params.since == null ? "" : String(params.since).trim();
      let sinceMs = null;
      if (sinceRaw) {
        const ms = /^\d+$/.test(sinceRaw) ? Number(sinceRaw) : Date.parse(sinceRaw);
        if (!Number.isFinite(ms)) return error("时间范围不合法，请重新选择");
        sinceMs = ms;
      }

      // 与旧 action 共用同一条迁移/选源逻辑；新表不存在时统一回落旧数据源。
      this._ensureRecordsMigrated();
      // 签到走独立账本：高频表 2000 条环形压实会把签到挤掉，这里先按类型选源再截断。
      const wantCheckin = String(params.type || "").trim().toLowerCase() === "checkin"
        || String(params.source || "").trim().toUpperCase() === "CHECKIN";
      let list;
      if (wantCheckin) {
        this._ensureCheckinLedgerMigrated();
        list = this._checkinLedger().items();
      } else {
        list = this._recordsTableActive()
          ? (scope === "task" ? this._taskRecords() : this._logRecords())
          : this._legacyRecords(scope);
      }

      const event = params.event == null ? "" : String(params.event).trim().toUpperCase();
      const level = params.level == null ? "" : String(params.level).trim().toUpperCase();
      const source = params.source == null ? "" : String(params.source).trim().toUpperCase();
      const taskId = params.taskId == null ? "" : String(params.taskId).trim();
      const baseList = list;   // 过滤前的全集，供 taskId 回退用
      const keep = (rec) => {
        if (!rec || typeof rec !== "object") return false;
        if (event && String(rec.event || "").toUpperCase() !== event) return false;
        if (level && String(rec.level || "").toUpperCase() !== level) return false;
        if (source && String(rec.source || "").toUpperCase() !== source) return false;
        if (taskId && String(rec.taskId == null ? "" : rec.taskId) !== taskId) return false;
        if (sinceMs !== null && (Date.parse(rec.ts) || 0) < sinceMs) return false;
        return true;
      };
      let taskIdFallback = false;
      if (event || level || source || taskId || sinceMs !== null) {
        list = list.filter(keep);
        // 日志视图带着已过期的 taskId 会把整页筛空（看起来就像「没有日志」）→ 回退到全部
        if (scope === "log" && taskId && list.length === 0) {
          taskIdFallback = true;
          list = baseList.filter((rec) => {
            if (!rec || typeof rec !== "object") return false;
            if (event && String(rec.event || "").toUpperCase() !== event) return false;
            if (level && String(rec.level || "").toUpperCase() !== level) return false;
            if (source && String(rec.source || "").toUpperCase() !== source) return false;
            if (sinceMs !== null && (Date.parse(rec.ts) || 0) < sinceMs) return false;
            return true;
          });
        }
      }

      // cursor（向后）优先于 before（向前）：并存时忽略 before，不改变既有 cursor 契约。
      let beforeIdx = -1;
      if (!cursor && before) {
        if (scope !== "log") return error("该操作只适用于运行日志");
        beforeIdx = list.findIndex((rec) => String((rec && rec.id) || "") === before);
        if (beforeIdx < 0) {
          let beforeMs = null;
          if (/^\d+$/.test(before)) beforeMs = Number(before);
          else {
            const ms = Date.parse(before);
            if (Number.isFinite(ms)) beforeMs = ms;
          }
          if (beforeMs === null) return error("这条记录已过期，请点「刷新」重新加载");
          // 严格早于 before：找到第一条 ts >= beforeMs 的记录作为右边界。
          beforeIdx = list.findIndex((rec) => (Date.parse(rec && rec.ts) || 0) >= beforeMs);
          if (beforeIdx < 0) beforeIdx = list.length;
        }
      }

      // cursor 优先于 offset：cursor 为上页最后一条的 id（设计 §6.2），offset 为兼容别名。
      if (cursor) {
        const idx = list.findIndex((rec) => String((rec && rec.id) || "") === cursor);
        if (idx < 0) return error("分页位置已失效，请点「刷新」重新加载");
        offset = idx + 1;
      }

      let start;
      let end;
      if (beforeIdx >= 0) {
        end = beforeIdx;
        start = Math.max(0, end - limit);
      } else {
        start = offset;
        end = Math.min(list.length, start + limit);
      }
      const page = list.slice(start, end);
      // before 模式向更早翻页：has_more 表示「本页之前是否还有更早数据」；正向模式仍看右边界。
      const hasMore = beforeIdx >= 0 ? start > 0 : end < list.length;
      const nextCursor = hasMore && page.length ? String(page[page.length - 1].id || "") : null;
      const prevCursor = start > 0 && page.length ? String(page[0].id || "") : null;
      const items = page.map((rec) => {
        const legacy = recordModel.toLegacy(rec);
        // 顶层保留新字段（ts=ISO）；toLegacy 的 epoch ts 平铺为 legacy_ts，其余别名平铺 + 嵌套。
        return Object.assign({}, legacy, rec, { legacy_ts: legacy.ts, legacy });
      });
      const data = { items, has_more: hasMore, next_cursor: nextCursor };
      if (scope === "log") data.prev_cursor = prevCursor; // task 不支持 before，不返回不可用游标
      if (taskIdFallback) data.task_id_fallback = true;   // 过期 taskId 已回退为全部，界面可提示
      if (scope === "task") data.total = list.length;
      return ok(data);
    } catch (err) {
      return error(`读取记录失败：${(err && err.message) || err}`);
    }
  }

  /** 本地时区当日区间（与 store.clearHistory / _checkinDoneToday 同口径，不用 UTC 切日）。 */
  _recordsLocalDayRange(now) {
    const d = now instanceof Date ? now : new Date();
    const start = new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
    return { start, end: start + 24 * 60 * 60 * 1000 };
  }

  /** 当日签到成功记录：清空时唯一豁免项（source=CHECKIN && status=ok && 本地当天）。 */
  _isTodayCheckinRecord(rec, range) {
    if (!rec || rec.source !== "CHECKIN" || rec.status !== "ok") return false;
    const ms = Date.parse(rec.ts) || 0;
    return ms >= range.start && ms < range.end;
  }

  /**
   * 批 3 主线第 2 步：统一记录清空接口（POST /action/records_clear）。
   * scope=task|log|all；task/log 为 isTaskEvent 互补两集，all 为并集。
   * 三种 scope 都保留「本地当天 source=CHECKIN && status=ok」的记录（清空后重启不重复签到）。
   * 经 RecordsSink.replaceAll 原子重写并同步内存环；无 sink 时直接重写 records.ndjson。
   * 返回 {cleared, kept, scope}：cleared 为删除条数，kept 为从目标集里豁免的当日签到条数。
   */
  /** 记录条数（供「清空日志」弹窗显示影响面）：按日志/任务分开统计。 */
  recordsCount() {
    try {
      const all = recordModel.readRecords({ dir: this.store.dir });
      const list = Array.isArray(all) ? all : [];
      let log = 0;
      for (const rec of list) {
        if (!recordModel.isTaskEvent(rec && rec.event)) log += 1;
      }
      return ok({ log, task: list.length - log, total: list.length });
    } catch (err) {
      console.error(`统计记录条数失败：${err.message}`);
      return error("统计记录条数失败");
    }
  }

  /** 某个 STRM 配对名下已有多少条台账记录（移除配对前提示用）。 */
  strmMappingStats(payload) {
    try {
      const id = String((payload && payload.id) || "").trim();
      if (!id) return error("请先选择要查看的 STRM 配对");
      const records = this._getStrmRecords();
      let count = 0;
      for (const rec of Object.values(records)) {
        if (rec && typeof rec === "object" && String(rec.mapping_id || "") === id) count += 1;
      }
      return ok({ id, records: count });
    } catch (err) {
      console.error(`统计 STRM 配对记录失败：${err.message}`);
      return error("统计 STRM 配对记录失败");
    }
  }

  recordsClear(payload) {
    try {
      const params = payload && typeof payload === "object" && !Array.isArray(payload) ? payload : {};
      const scope = String(params.scope || "").trim().toLowerCase();
      if (scope !== "task" && scope !== "log" && scope !== "all") {
        return error("记录范围不合法，请刷新页面后重试");
      }

      this._ensureRecordsMigrated();
      // 与 records/history 同一源判定：关闭态或无新表时清旧源，绝不凭空改写 records.ndjson。
      if (!this._recordsTableActive()) return this._clearLegacyRecords(scope);
      const all = recordModel.readRecords({ dir: this.store.dir });
      const range = this._recordsLocalDayRange(new Date());
      const kept = [];
      let cleared = 0;
      let keptCheckin = 0;
      for (const rec of all) {
        const isTask = recordModel.isTaskEvent(rec && rec.event);
        const targeted = scope === "all" || (scope === "task" ? isTask : !isTask);
        const keepCheckin = this._isTodayCheckinRecord(rec, range);
        if (targeted && !keepCheckin) {
          cleared += 1;
          continue;
        }
        if (targeted && keepCheckin) keptCheckin += 1;
        kept.push(rec);
      }

      // 必须同步 sink 内存环：只写文件会让 ring 仍持有已删记录，下次压实时复活（S1 审查同类问题）。
      if (this._recordsSink && typeof this._recordsSink.replaceAll === "function") {
        const res = this._recordsSink.replaceAll(kept);
        if (res && res.written === false) {
          this._recordsSinkErr = true;
          return error("清空记录失败：文件写入出错，请稍后重试");
        }
      } else {
        const body = kept.map((rec) => JSON.stringify(rec)).join("\n");
        const file = path.join(this.store.dir, "records.ndjson");
        const tmp = file + ".tmp";
        try {
          fs.writeFileSync(tmp, body ? body + "\n" : "");
          fs.renameSync(tmp, file);
        } catch (writeErr) {
          try { fs.unlinkSync(tmp); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ }
          throw writeErr;
        }
      }
      return ok({ cleared, kept: keptCheckin, scope });
    } catch (err) {
      return error(`清空记录失败：${(err && err.message) || err}`);
    }
  }

  // ── 日志 ──
  // 结构化日志：每条 {t:时间, l:等级, y:类型, x:文本}。前端按等级/类型筛选着色。
  // 等级: INFO | WARN | ERROR；类型: UPLOAD | STRM | WATCH | CHECKIN | RISK | CONFIG | LINK | SYSTEM
  logTail(offset, limit) {
    limit = Math.min(parseInt(limit || 300, 10) || 300, 500);
    offset = parseInt(offset || 0, 10) || 0;
    try {
      // 批 3 第 3 步：薄包装 → records({scope:"log"})；新表不存在时统一回落内存环。
      this._ensureRecordsMigrated();
      let lines;
      if (this._recordsTableActive()) {
        // 取全量（上限 2000）后再按旧规则切片：offset 后取末尾 limit，保持旧 log_tail 的窗口语义。
        const res = this.records({ scope: "log", limit: 2000 });
        if (!res.success) return error(res.message);
        lines = res.data.items.map((it) => it.legacy);
        if (!lines.length) lines = this._logTail.slice();   // 统一日志后新表可能为空：回落内存环，保证可见
      } else {
        lines = this._logTail.slice();
      }
      if (offset) lines = lines.slice(offset);
      // records_sink 为附加只读状态（不含历史数据）：旧调用方只读 lines 即可，字段新增向后兼容。
      // M2：迁移状态放**顶层** records_migration（不塞进 records_sink，避免破坏既有 deep-equal 断言）。
      return ok({
        lines: lines.slice(-limit),
        records_sink: this.recordsSinkStatus(),
        records_migration: this.recordsMigrationStatus(),
      });
    } catch (err) {
      return error(`读取运行日志失败：${(err && err.message) || err}`);
    }
  }

  // 记录模型 sink 的可观测状态（只读）。sink 未启用时也返回零值，便于统一读取。
  recordsSinkStatus() {
    return {
      enabled: !!this._recordsSink,
      invalidCount: this._recordsSinkInvalid,
      lastInvalid: this._recordsSinkLastError,
      writeErrors: this._recordsSinkWriteErrors,
      persistErr: this._recordsSink ? !!this._recordsSink.persistErr : false,
      error: this._recordsSinkErr,
    };
  }

  /** 批 3：迁移结果与旧表冻结状态（独立方法，避免改变 recordsSinkStatus 的既有形状）。 */
  recordsMigrationStatus() {
    const m = this._recordsMigrate || {};
    return {
      frozen: !!this._recordsFrozenFlag,
      writeFallback: this._recordsWriteFallback,
      // M2：本次迁移迁入条数（历史 + 日志），无迁移时为 0。
      migratedCount: Number(m.fromHistory || 0) + Number(m.fromLog || 0),
      fromHistory: Number(m.fromHistory || 0),
      fromLog: Number(m.fromLog || 0),
      total: Number(m.total || 0),
      skipped: !!m.skipped,
      reason: String(m.reason || ""),
      ms: Number(this._recordsMigrateMs || 0),
      migration: m,
    };
  }

  // _inferType 已于批 2 停用（设计 §8）：仅保留定义待批 5 删除，任何新代码不得再调用。
  _inferType(text) {
    const s = String(text || "");
    if (/\[STRM\]|STRM/.test(s)) return "STRM";
    if (/FileWatcher|监听|watch_enabled/i.test(s)) return "WATCH";
    if (/签到|checkin/i.test(s)) return "CHECKIN";
    if (/风控|限流|冷却/i.test(s)) return "RISK";
    if (/上传|秒传|目录上传|upload/i.test(s)) return "UPLOAD";
    if (/配置|设置|已保存|config/i.test(s)) return "CONFIG";
    if (/取链|redirect|link/i.test(s)) return "LINK";
    return "SYSTEM";
  }

  // 签名（批 2 起）：recordLog(text, level, source, event)。
  //   source：新枚举（UPLOAD/SYNC/...）或旧 type 别名（STRM→SYNC）；显式传入时旧面板 y 按它配对。
  //   event ：仅传给新 sink；缺省时新记录为 SYSTEM_CONSOLE + legacy:true（设计 §2.3，不做关键词猜测）。
  // 旧 UI 字段 t/l/y/x 结构不变：l 仍为旧可识别级别；y 在缺省 source 时沿用 _inferType 兜底，
  // 保证旧日志页 8 个分类筛选不退化（设计 §8「旧 UI 不变」）。
  /** 日志页 v2：增量查询（Momo 模型）。since/limit/level/source/q。 */
  logsList(params) {
    const p = params && typeof params === "object" ? params : {};
    const mv = this._logV2Migrate || { ok: true };
    if (!this._logStore) {
      return ok({ items: [], latestId: 0, degraded: true, reason: String(mv.error || "日志记录未初始化") });
    }
    const items = this._logStore.list({
      since: p.since, limit: p.limit, level: p.level || "", source: p.source || "", q: p.q || "",
    });
    return ok({
      items,
      latestId: this._logStore.latestId(),
      // DEBUG 是调试日志，不纳入日志页「全部日志」总数；仍可通过 level=DEBUG 单独查看。
      total: this._logStore.entries.filter(function(e){ return String((e && e.level) || "").toUpperCase() !== "DEBUG"; }).length,
      degraded: mv.ok === false,
      ...(mv.ok === false ? { reason: String(mv.error || "") } : {}),
    });
  }

  /** 日志页 v2：清空（只清内存环与 logs/app.log；历史 .legacy 与 records 保持不动）。 */
  logsClear(payload) {
    if (!this._logStore) return error("日志记录未初始化");
    const p = payload && typeof payload === "object" ? payload : {};
    const from = String(p.from || p.source || "").trim() || "接口";
    const before = this._logStore.entries.length;
    this._logStore.clear();
    const after = this._logStore.entries.length;
    // 审计写进「清空后」的日志：谁清的、清了多少、什么时候，可追溯
    this.recordLog(
      `日志已清空：来源=${from}，清空前 ${before} 条，清空后 ${after} 条，时间=${new Date().toISOString()}`,
      "INFO", "SYSTEM"
    );
    return ok({ cleared: true, before, after, from });
  }

  recordLog(text, level = "INFO", source = "", event = "", taskId = null) {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const lvl = recordModel.LEVELS.includes(level) ? level : "INFO";
    const hasExplicitSource = String(source == null ? "" : source).trim() !== "";
    const src = this._resolveSource(source);
    // 显式 source 一律信任；缺省时仅在旧面板显示层用旧规则推断（新 sink 仍不猜关键词）。
    const y = hasExplicitSource
      ? (recordModel.SOURCE_TO_LEGACY_TYPE[src] || "SYSTEM")
      : this._inferType(text);
    const entry = {
      t: `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`,
      l: lvl,
      y,
      x: String(text),
    };
    this._logTail.push(entry);
    if (this._logTail.length > this._logMax) {
      this._logTail = this._logTail.slice(-this._logMax);
    }
    if (this._logStore) {
      try {
        // 界面日志来源：显式声明且在白名单内时保留原样（如 STRM/DUP），
        // 避免被 _resolveSource 归一成 SYNC 后与真实同步日志混在一起。
        // 非法/空来源仍回退归一结果或 SYSTEM。仅影响这一路，sink 侧不动。
        const rawSource = String(source == null ? "" : source).trim().toUpperCase();
        const srcName = hasExplicitSource && UI_LOG_SOURCES.has(rawSource)
          ? rawSource
          : String(src || "SYSTEM").toUpperCase();
        this._logStore.push(lvl, srcName, String(text), now.getTime());
      } catch { /* 日志写入异常不影响主流程 */ }
    }
    // 统一记录模型旁路：只在开关打开时写 records.ndjson，不影响上面旧路径的任何行为。
    // 设计 §2.1：DEBUG 默认不落盘（仅内存环保留），因此不进 sink；其余级别照常。
    if (this._recordsSink && lvl !== "DEBUG") this._recordSinkWrite(text, level, source, event, now, taskId);
  }

  // 旧 type / 新 source → 新 source；无法解析返回 null（旧面板落 SYSTEM，sink 侧归一为 SYSTEM 后写入）。
  _resolveSource(source) {
    const raw = String(source == null ? "" : source).trim();
    if (!raw) return null;
    if (recordModel.SOURCES.includes(raw)) return raw;
    return recordModel.legacySourceFromType(raw);
  }

  // 旁路写统一记录 sink：把 recordLog 的一次调用配对成结构化记录。
  // 非法 source/event 归一为 SYSTEM/SYSTEM_CONSOLE，原值进 error.message 后重写（不吞信息）；
  // 归一后仍非法（如 level）才拒写并计数（_recordsSinkInvalid/_recordsSinkLastError）。
  // 写盘异常计数（_recordsSinkWriteErrors）并置 _recordsSinkErr，均不影响主日志与服务。
  // 反馈通道：recordsSinkStatus()，并随 logTail 响应的 records_sink 字段暴露（批 2 待办）。
  _recordSinkWrite(text, level, source, event, now, taskId) {
    try {
      const rawLevel = String(level == null ? "" : level);
      const resolved = this._resolveSource(source);
      const rawSource = String(source == null ? "" : source).trim();
      const rawEvent = String(event == null ? "" : event).trim();
      const seq = ++this._recordsSeq;
      const rec = {
        id: this._recordsProcStart + "-" + seq,
        seq,
        ver: recordModel.SCHEMA_VERSION,
        ts: now.toISOString(),
        tz: recordModel.localTzOffset(now),
        level: rawLevel,
        // 无法解析的 source 先保留原文，交给 validateRecord 判 INVALID_SOURCE，再归一为 SYSTEM（原值进 error.message）。
        source: resolved || rawSource || "SYSTEM",
        event: rawEvent || "SYSTEM_CONSOLE",
        status: "unknown",
        taskId: String(taskId || this._currentTaskId || "").trim() || null,
        mappingId: null,
        counts: recordModel.zeroCounts(),
        durationMs: null,
        error: null,
        paths: [],
        // 设计 §3.2-7：message 去掉 ⚠/✗ 装饰前缀；带前缀的原文仍保留在旧面板的 x 字段。
        message: String(text).replace(/^[⚠✗]\s*/, ""),
        originId: null,
        legacy: !rawEvent,
      };
      let res = this._recordsSink.record(rec);
      // 审查建议「归一而非拒写」：非法 source/event 改写为 SYSTEM/SYSTEM_CONSOLE，
      // 原值放进 error.message 后重写一次，保证记录系统不吞信息；其它非法（如 level）仍拒写并计数。
      if (!res.written && res.reason === "invalid") {
        const badFields = new Set((res.errors || []).map((e) => e.field));
        if (badFields.has("source") || badFields.has("event")) {
          const parts = [];
          if (badFields.has("source")) {
            parts.push("source=" + rec.source);
            rec.source = "SYSTEM";
          }
          if (badFields.has("event")) {
            parts.push("event=" + rec.event);
            rec.event = "SYSTEM_CONSOLE";
            rec.legacy = true;
          }
          rec.error ={  name: "NORMALIZED", message: "非法字段已归一：" + parts.join("，") };
          res = this._recordsSink.record(rec);
        }
      }
      if (!res.written && res.reason === "invalid") {
        this._recordsSinkInvalid += 1;
        this._recordsSinkLastError = (res.errors && res.errors[0]) ||{  code: "INVALID_RECORD" };
      } else if (!res.written && res.reason === "io_error") {
        this._recordsSinkWriteErrors += 1;
        this._recordsSinkErr = true;
      }
      return res;
    } catch {
      this._recordsSinkWriteErrors += 1;
      this._recordsSinkErr = true;
      return{  written: false, reason: "error" };
    }
  }

  // ── 运行日志持久化（1.3.7）──────────────────────────────
  // 落盘：每条 recordLog 追加一行 NDJSON；累计到 _logMax 条压实一次（用内存环整体重写，界定文件大小）。
  // 读回：启动时解析 NDJSON，取末尾 _logMax 条载入 _logTail，坏行跳过。
  // 失败一律静默（绝不经 console 输出，否则递归回 recordLog）；持久化异常不影响内存日志与服务。
  _persistLog(entry) {
    if (!this._logFile) return;
    // 设计 §2.1：DEBUG 默认不落盘（内存环保留、文件不追加）。
    if (entry && entry.l === "DEBUG") return;
    // 批 3 旧表冻结：已迁移后 run-log.ndjson 不再追加（新表 records.ndjson 是唯一事实源）。
    if (this._recordsFrozenFlag) return;
    const tPerf = PERF.on ? Date.now() : 0;
    try {
      fs.appendFileSync(this._logFile, JSON.stringify(entry) + "\n");
      if (++this._logAppendCount >= this._logMax) this._compactLog();
    } catch {
      this._logPersistErr = true; // 仅记标记，静默降级为纯内存日志
    } finally {
      if (tPerf) perfAdd("logMs", "logN", tPerf);
    }
  }

  _compactLog() {
    if (!this._logFile) return;
    let tmpPath = "";   // 写盘失败时清理临时文件
    try {
      const body = this._logTail.filter((e) => e.l !== "DEBUG").map((e) => JSON.stringify(e)).join("\n");
      const tmp = this._logFile + ".tmp";
      fs.writeFileSync(tmp, body ? body + "\n" : "");
      fs.renameSync(tmp, this._logFile);
      tmpPath = "";
      this._logAppendCount = 0;
    } catch {
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      /* 压实失败下次达阈值再试，不影响运行 */
    }
  }

  _loadPersistedLog() {
    if (!this._logFile) return;
    try {
      if (!fs.existsSync(this._logFile)) return;
      const raw = fs.readFileSync(this._logFile, "utf8");
      const out = [];
      for (const ln of raw.split("\n")) {
        const s = ln.trim();
        if (!s) continue;
        try {
          const e = JSON.parse(s);
          if (e && typeof e === "object" && typeof e.x === "string") {
            out.push({
              t: String(e.t || ""),
              l: /^(DEBUG|INFO|WARN|ERROR)$/.test(e.l) ? e.l : "INFO",
              y: /^(UPLOAD|STRM|WATCH|CHECKIN|RISK|CONFIG|LINK|SYSTEM)$/.test(e.y) ? e.y : "SYSTEM",
              x: String(e.x),
            });
          }
        } catch {
          /* 跳过坏行 */
        }
      }
      this._logTail = out.slice(-this._logMax);
      // 读回后压实一次：清掉坏行与超限历史，界定文件大小
      if (this._logTail.length) this._compactLog();
    } catch {
      /* 读回失败按空日志启动，不影响服务 */
    }
  }

  // ── 通知测试 ──
  async testNotify() {
    try {
      const message = await this._notifier.test();
      return ok(undefined, message);
    } catch (err) {
      return error("测试通知发送失败：请检查机器人地址和网络后重试");
    }
  }

  // ── 定时调度（由 main.js 的周期定时器调用）──
  _checkinStatePath() {
    return path.join(this.store.dir, "checkin_state.json");
  }
  _localDateKey(date) {
    const d = date instanceof Date ? date : new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }
  _readCheckinState() {
    try {
      const raw = fs.readFileSync(this._checkinStatePath(), "utf8");
      const obj = JSON.parse(raw);
      return obj && typeof obj === "object" && !Array.isArray(obj) ? obj : null;
    } catch {
      return null;
    }
  }
  _writeCheckinState(state) {
    try {
      const file = this._checkinStatePath();
      let tmpPath = "";   // 写盘失败时清理临时文件
      const tmp = file + ".tmp";
      tmpPath = tmp;
      fs.writeFileSync(tmp, JSON.stringify(state) + "\n");
      fs.renameSync(tmp, file);
      tmpPath = "";
      return true;
    } catch (err) {
      if (tmpPath) { try { fs.unlinkSync(tmpPath); } catch { this._probe?.("tmp_cleanup"); /* 清理失败忽略 */ } }
      console.warn(`签到状态写入失败：${err.message}`);
      return false;
    }
  }
  _inferCheckinToday() {
    const now = new Date();
    const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const endOfDay = startOfDay + 24 * 60 * 60 * 1000;
    const history = this.store.getHistory();
    if (Array.isArray(history)) {
      const hit = history.find((it) => it && it.type === "checkin" && it.ok === true &&
        typeof it.ts === "number" && it.ts >= startOfDay && it.ts < endOfDay);
      if (hit) return { lastAt: new Date(hit.ts).toISOString(), source: "history" };
    }
    this._ensureRecordsMigrated();
    const rec = this._taskRecords().find((r) => r && r.source === "CHECKIN" && r.status === "ok" &&
      (Date.parse(r.ts) || 0) >= startOfDay && (Date.parse(r.ts) || 0) < endOfDay);
    if (rec) return { lastAt: rec.ts, source: "records" };
    return null;
  }
  // 今日是否已签到：以独立 checkin_state.json 为准；清空日志/记录不会影响判定。
  _checkinDoneToday() {
    const todayKey = this._localDateKey(new Date());
    const stateExists = fs.existsSync(this._checkinStatePath());
    const state = this._readCheckinState();
    if (state && state.lastDate === todayKey) return true;
    // 首次上线或状态文件缺失：一次性从旧 history / 记录表回填。
    if (!stateExists) {
      const inferred = this._inferCheckinToday();
      if (inferred) {
        this._writeCheckinState({ lastDate: todayKey, lastAt: inferred.lastAt, source: "backfill" });
        this.recordLog(`签到状态已回填：来源 ${inferred.source === "history" ? "旧历史" : "记录表"}`, "INFO", "CHECKIN");
        return true;
      }
      // 回填不到也落一次哨兵，避免每次调度都重扫旧数据。
      this._writeCheckinState({ lastDate: "", lastAt: null, source: "backfill" });
      return false;
    }
    // 状态文件存在但日期不是今天：仍给旧数据一次兜底（仅当能确定今天签过）。
    const inferred = this._inferCheckinToday();
    if (inferred) {
      this._writeCheckinState({ lastDate: todayKey, lastAt: inferred.lastAt, source: "backfill" });
      this.recordLog(`签到状态已回填：来源 ${inferred.source === "history" ? "旧历史" : "记录表"}`, "INFO", "CHECKIN");
      return true;
    }
    return false;
  }

  async schedulerTick() {
    const config = this.store.getConfig();
    if (!config.enabled || !config.checkin_enabled) {
      this._checkinToday = null;
      return;
    }
    const today = new Date();
    const dateKey = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
    if (this._checkinCheckedDate === dateKey && this._checkinToday !== null) {
      return;
    }
    if (!inCheckinWindow(String(config.checkin_time_range || "06:00-09:00"))) {
      return;
    }
    this._checkinCheckedDate = dateKey;
    // 持久化判据优先：history 已有今日成功记录则跳过（重启不重复签到）。
    if (this._checkinDoneToday()) {
      this._checkinToday = true;
      this.recordLog("每日签到：今日已签到，跳过", "INFO", "CHECKIN");
      return;
    }
    const result = await this.checkinNow("auto");
    this._checkinToday = Boolean(result.success);
    this.recordLog(`每日签到：${result.message || "完成"}`, "INFO", "CHECKIN");
  }
}

// ── 模块级辅助 ──
function cookieUserIdText(client) {
  if (!client.cookie) return "";
  for (const part of String(client.cookie).split(";")) {
    const idx = part.indexOf("=");
    const key = (idx >= 0 ? part.slice(0, idx) : part).trim().toUpperCase();
    const value = idx >= 0 ? part.slice(idx + 1) : "";
    if (key === "UID") {
      return value.split("_")[0];
    }
  }
  return "";
}

/** 取 115 列表条目的 pickcode（兼容字段差异）。 */
function itemPickcode(item) {
  if (!item || typeof item !== "object") return "";
  return String(item.pc || item.pickcode || item.pick_code || "").trim();
}

/** 把 cloud_dir 换算成相对配对源目录的段数组；不在源目录内返回 null。 */
function relativeCloudSegments(sourcePath, cloudDir) {
  const source = String(sourcePath || "/").replace(/\\/g, "/").replace(/\/+$/, "") || "/";
  const dir = String(cloudDir || "/").replace(/\\/g, "/").replace(/\/+$/, "") || "/";
  if (source === "/") return dir === "/" ? [] : dir.slice(1).split("/").filter(Boolean);
  if (dir === source) return [];
  const prefix = `${source}/`;
  if (!dir.startsWith(prefix)) return null;
  return dir.slice(prefix.length).split("/").filter(Boolean);
}

/** .strm 同目录附属：同名字幕/刮削，加固定刮削文件名（movie.nfo/poster.jpg 等）。 */
/**
 * 反向删除时「只属于这个媒体」的附属文件判定（网盘侧）。
 * 只认四类，全部与这个媒体绑定：
 *   ① 同名词幕：影片.srt/.ass/.ssa/.sup/.vtt
 *   ② 同名刮削：影片.nfo/.jpg/.png/.webp
 *   ③ 媒体全名前缀：影片.mkv.nfo / 影片.mp4-poster.jpg
 *   ④ 成人库后缀式：影片-poster.jpg / -fanart / -thumb / -cover / -banner …
 * 明确不删（目录级共用，删一集会毁掉整部剧的刮削）：
 *   movie.nfo / tvshow.nfo / poster.* / fanart.* / backdrop.* / folder.* / season*.nfo
 * 这些交给「整个目录已空」时的目录清理规则处理。
 */
/** 目录级共用刮削件：只在「该目录已无媒体」时整体清掉（单媒体删除时绝不碰）。 */
function isDirectoryLevelScrape(name) {
  const text = String(name || "");
  if (!text) return false;
  if (FIXED_SCRAPE_NAMES.some((re) => re.test(text))) return true;
  return /^season\d*\.nfo$/i.test(text);
}

function isStrmSidecar(name, mediaName) {
  const lower = String(name || "").toLowerCase();
  const mediaLower = String(mediaName || "").toLowerCase();
  if (!lower || !mediaLower || lower === mediaLower) return false;
  // 目录级共用名：一律不删
  if (FIXED_SCRAPE_NAMES.some((re) => re.test(name))) return false;
  if (/^season\d*\.nfo$/i.test(lower)) return false;

  const ext = path.extname(lower);
  const base = path.basename(lower, ext);
  const mediaExt = path.extname(mediaLower);
  const mediaBase = path.basename(mediaLower, mediaExt);
  if (!base || !mediaBase) return false;

  // ① 同名词幕
  if (SUBTITLE_EXT.has(ext) && base === mediaBase) return true;
  // ② 同名刮削
  const isScrapeExt = ext === ".nfo" || ext === ".jpg" || ext === ".png" || ext === ".webp";
  if (isScrapeExt && base === mediaBase) return true;
  // ③ 完整媒体名前缀：影片.mkv.nfo / 影片.mp4-poster.jpg
  if (base === mediaBase + mediaExt) return true;                       // 影片.mkv.nfo
  if (isScrapeExt || SUBTITLE_EXT.has(ext)) {
    const prefix = mediaBase + mediaExt + "-";                          // 影片.mp4-poster
    if (base.startsWith(prefix) && SCRAPE_SUFFIXES.includes(base.slice(prefix.length))) return true;
  }
  // ④ 成人库后缀式：影片-poster.jpg / 影片-fanart.png
  const prefix = mediaBase + "-";
  if (isScrapeExt && base.startsWith(prefix) && SCRAPE_SUFFIXES.includes(base.slice(prefix.length))) return true;
  return false;
}

/** target 是否位于 base 目录之内（不含 base 自身）；反向删除用于防记录篡改。 */
function pathWithinDirectory(base, target) {
  const baseText = String(base || "").trim();
  const targetText = String(target || "").trim();
  if (!baseText || !targetText) return false;
  const relative = path.relative(path.resolve(baseText), path.resolve(targetText));
  if (!relative) return false;
  return relative !== ".." && !relative.startsWith(`..${path.sep}`) && !path.isAbsolute(relative);
}

/** 版本号解析：清单优先，其次 VERSION，其次 bootstrap 环境文件，最后配置里的版本。 */
function resolveFunctionVersion(reads, configVersion) {
  const ok = (v) => /^\d+\.\d+\.\d+$/.test(String(v || "").trim());
  for (const key of ["manifest", "versionFile", "bootstrapEnv"]) {
    try {
      const v = reads && typeof reads[key] === "function" ? reads[key]() : "";
      if (ok(v)) return String(v).trim();
    } catch (err) { /* 读不到就试下一个来源 */ }
  }
  return ok(configVersion) ? String(configVersion).trim() : (configVersion || "");
}

function extensionSet(value) {
  if (typeof value === "string") {
    return new Set(
      value
        .split(",")
        .map((ext) => ext.trim().toLowerCase())
        .filter(Boolean)
    );
  }
  return new Set();
}

function normalizeUploadOnceTargetPath(value) {
  if (typeof value !== "string" || !value.trim().startsWith("/") ||
      /[\x00-\x1f\x7f\\]/.test(value) || value.trim().split("/").some(part => part === "." || part === "..")) {
    throw new Error("target_path 必须为 115 绝对目录，不得含控制字符、反斜线或 . / .. 段");
  }
  return U115Client._normalizeCloudPath(value.trim()).replace(/\/+$/, "") || "/";
}

function remapRelativePath(filePath, source, target) {
  const relative = path.relative(source, filePath);
  const parts = relative.split(path.sep);
  parts.pop(); // 去掉文件名
  const relParts = parts.filter((p) => p && p !== ".");
  const base = String((target && target.path) || "/");
  if (!relParts.length) return base || "/";
  return `${base.replace(/\/+$/, "")}/${relParts.join("/")}`;
}

/** 稳定字符串散列（替代 Python 内置 hash 的跨进程不确定性）。 */
function hashString(text) {
  let h = 5381;
  const s = String(text);
  for (let i = 0; i < s.length; i++) {
    h = ((h << 5) + h + s.charCodeAt(i)) >>> 0;
  }
  return h;
}

/** 检查当前时间是否在给定的 HH:MM-HH:MM 窗口内（支持跨天）。 */
function inCheckinWindow(text) {
  try {
    const [start, end] = String(text || "").trim().split("-", 2);
    const [startH, startM] = start.trim().split(":", 2).map(Number);
    const [endH, endM] = end.trim().split(":", 2).map(Number);
    const now = new Date();
    const current = now.getHours() * 60 + now.getMinutes();
    const begin = startH * 60 + startM;
    const finish = endH * 60 + endM;
    if (finish < begin) return current >= begin || current < finish;
    return begin <= current && current <= finish;
  } catch {
    return false;
  }
}

module.exports = {
  Server,
  StrmDeleteWatcher,
  UploadWorker,
  PUBLIC_CONFIG_FIELDS,
  EDITABLE_CONFIG_FIELDS,
  ok,
  error,
  gatewayError,
  mask,
  hashString,
  inCheckinWindow,
  sanitizeStrmRel,
  strmOutName,
  parseStrmCoordinates,
  resolveFunctionVersion,
};
