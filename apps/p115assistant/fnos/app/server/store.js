"use strict";

/**
 * 115网盘助手 FPK —— 本地 JSON 持久化存储（Node.js 版）。
 *
 * 把 MoviePilot 插件的 Store 重写为直接读写 TRIM_PKGVAR 下的 JSON 文件。
 * 加密边界保持一致：config 里的 cookie / tokens 用由 302 取链随机 secret
 * 派生的 Fernet 密钥加密落盘（AES-128-CBC + HMAC-SHA256，Python cryptography
 * Fernet 互操作格式），密钥只在后端内存中被缓存，绝不写入磁盘。
 * 其余状态（历史、记录等）为明文 JSON。
 */

const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const crypto = require("node:crypto");

const TRIM_PKGVAR = process.env.TRIM_PKGVAR || "/tmp/p115assistant_data";

// 与插件同源的默认配置骨架；更新时只接受 DEFAULT_CONFIG 里已存在的键。
const DEFAULT_CONFIG = {
  enabled: false,
  records_sink_enabled: false,
  dup_enabled: true,
  version: "2.0.7",
  rate_limit_profile: "balanced",
  cookie: "",
  tokens: {},
  login_client_type: "",
  fnos_username: "",
  fnos_password: "",
  upload_mappings: [],
  upload_include_sidecars: true,
  upload_generate_strm: false,
  upload_delete_source: false,
  upload_conflict_policy: "ask",
  upload_media_extensions:
    ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.m4a,.flv,.m2ts,.tp,.f4v",
  upload_sidecar_extensions: ".nfo,.jpg,.jpeg,.png,.webp,.srt,.ass,.ssa,.sup",
  strm_mappings: [],
  strm_incremental: true,
  strm_copy_sidecar: true,
  // 1.6.13：同步分段计时（纯观测，只写 run-log，不改任何行为）
  strm_timing: true,
  // 1.6.9：清理失效 .strm 时连带删除「只属于该媒体」的侧车（默认关，破坏性能力）
  strm_cleanup_sidecars: false,
  cleanup_after_hotfix: true,   // 热更后自动清理过期备份与遗留文件（只删备份，不碰数据）
  // 迁移期临时开关：旧 .strm 的 v1 播放签名没有 TTL（永久有效），默认拒绝；
  // 打开后会放行 v1，仅用于旧文件还没来得及被同步重写时救急。
  redirect_allow_v1: false,
  // STRM 反向删除（高风险，默认关闭）：本地 .strm 被删 → 网盘对应媒体/字幕/刮削进 115 回收站。
  // 仅认 strm_records 账本，与上传源目录无关；删除全部走 115 回收站可恢复。
  strm_reverse_delete: false,
  // 反向删除轮询间隔（秒，5-300）：默认 10 秒，不在前端设置中暴露。
  strm_delete_poll_seconds: 10,
  // P0-4 删除意图台账（1.6.1，默认开启，零网盘副作用）：
  // 不管 strm_reverse_delete 是开是关，用户删 .strm 都记一条意图，用于
  //   ① 一票否决「删了又被同步重建」；② 后续阶段接执行器时的删除依据。
  // 关闭本键只影响「是否记录」，不会让已记录的意图消失。
  // 关闭态意图扫描间隔（秒，10-300）：只做账本 existsSync 对比，不调 115。
  // 意图保留期：90 天或 500 条（先到者），只淘汰终态（deleted/absent/unresolved/failed）。
  strm_intent_retention_days: 90,
  // P0 影子账本（1.6.0）：只读观测，把 strm 账本/上传账本/墓碑/快照推导成统一条目视图。
  // 不改变任何现有判定与行为，只在 <data>/shadow_report.json、shadow_items.json 落盘报告。
  // 关闭后不执行任何逻辑、不写任何文件，运行时行为与 1.5.0 完全一致。
  strm_shadow_ledger: true,
  // 影子账本刷新间隔（秒，0=仅启动跑一次；最小 60，避免频繁读账本）
  strm_shadow_interval_seconds: 3600,
  // 单次观测的条目上限（超出只统计不落全量，防大库撑爆报告文件）
  strm_shadow_max_items: 20000,
  // B1：重传事务记录（默认关闭；关闭时不读写事务文件，行为与改造前一致）
  strm_retransfer_journal: true,   // 恒开：重传期状态要留痕，不再提供开关
  strm_projection_authoritative: false, // J2：切换后以新状态表为准；可回退
  // B4：自动删除（五条证据全中才动手）。默认关闭；关闭时一律转待确认。
  strm_auto_delete: false,
  // 一次性迁移标记：老配置里的「自动删除」升级后统一配对成「只提醒」
  strm_auto_delete_migrated: false,
  // 网盘深扫兜底周期（分钟）：目录 uet 未变也会在这个周期后强制下钻一次。默认 24 小时。
  strm_deep_scan_minutes: 1440,
  strm_base_url: "",
  // STRM 播放模式（1.4.2）：redirect=302 直链（115 CDN，默认，等价 1.4.0）；
  // stream=由应用本地流代理（3668 https）转发 115 流，消除「115 直链完整 GET 单次有效 → 首播 403」。
  // ⚠ 预留键，暂未生效：全仓无任何读取点（stream 代理路由 main.js:428 → server.js:streamProxy 只能靠手工 URL 访问），
  //   界面也没有对应选项；保留键与默认值仅为兼容既有配置文件，勿据此判断线上播放行为。
  strm_play_mode: "redirect",
  relay_port: 3667,
  checkin_enabled: false,
  checkin_time_range: "06:00-09:00",
  checkin_notify: false,
  feishu_webhook: "",
  emby_url: "http://127.0.0.1:8096",
  emby_poll_minutes: 20,
  emby_api_key: "",
  feishu_enabled: false,
  watch_enabled: false,
  upload_risk_profile: "conservative",
};

const ENCRYPTION_SALT = "p115liteassistant_v1";
const ENCRYPTED_FIELDS = ["cookie", "tokens", "fnos_password", "feishu_webhook", "emby_api_key"];
const REDIRECT_SECRET_KEY = "p115liteassistant_redirect_secret";
const CONFIG_KEY = "p115assistant_config";
const HISTORY_KEY = "p115assistant_history";
const UPLOAD_CONFLICTS_KEY = "p115assistant_upload_conflicts";
const STRM_RECORDS_KEY = "p115assistant_strm_records";

// ───── Fernet（与 cryptography.Fernet 互操作）─────
// 格式：0x80 | 8 字节时间戳 | 16 字节 IV | AES-128-CBC 密文 | 32 字节 HMAC-SHA256
const FERNET_SIGN = Buffer.from([0x80]);
const FERNET_IV = Buffer.alloc(16);
const FERNET_KEY = Buffer.alloc(32);

function fernetEncrypt(plaintext, key) {
  if (plaintext === "") return "";
  const signing = hmacKey(key);
  const encKey = aesKey(key);
  const now = BigInt(Math.floor(Date.now() / 1000));
  const timestamp = Buffer.alloc(8);
  timestamp.writeBigUInt64BE(now);
  const iv = crypto.randomBytes(16);
  const cipher = crypto.createCipheriv("aes-128-cbc", encKey, iv);
  cipher.setAutoPadding(true);
  let ct = Buffer.concat([cipher.update(plaintext, "utf8"), cipher.final()]);
  const part = Buffer.concat([FERNET_SIGN, timestamp, iv, ct]);
  const hmac = crypto.createHmac("sha256", signing);
  hmac.update(part);
  const token = Buffer.concat([part, hmac.digest()]);
  return token.toString("base64url");
}

function fernetDecrypt(tokenText, key) {
  if (!tokenText) return null;
  let token;
  try {
    token = Buffer.from(String(tokenText), "base64url");
  } catch {
    return null;
  }
  if (token.length < 1 + 8 + 16 + 32) return null;
  const signing = hmacKey(key);
  const encKey = aesKey(key);
  const part = token.subarray(0, token.length - 32);
  const hmac = crypto.createHmac("sha256", signing);
  hmac.update(part);
  const expected = hmac.digest();
  const received = token.subarray(token.length - 32);
  if (!crypto.timingSafeEqual(expected, received)) return null;
  const iv = token.subarray(1 + 8, 1 + 8 + 16);
  const ct = token.subarray(1 + 8 + 16, token.length - 32);
  try {
    const decipher = crypto.createDecipheriv("aes-128-cbc", encKey, iv);
    decipher.setAutoPadding(true);
    return Buffer.concat([decipher.update(ct), decipher.final()]).toString("utf8");
  } catch {
    return null;
  }
}

function hmacKey(key) {
  // Python cryptography.Fernet：key[:16] 是签名密钥（HMAC-SHA256）。
  if (Buffer.isBuffer(key) && key.length === 32) return key.subarray(0, 16);
  return crypto.pbkdf2Sync(String(key), ENCRYPTION_SALT, 100000, 32, "sha256").subarray(0, 16);
}

function aesKey(key) {
  // Python cryptography.Fernet：key[16:] 是加密密钥（AES-128-CBC）。
  if (Buffer.isBuffer(key) && key.length === 32) return key.subarray(16);
  return crypto.pbkdf2Sync(String(key), ENCRYPTION_SALT, 100000, 32, "sha256").subarray(16);
}

function encryptTokens(data, key) {
  if (!data || Object.keys(data).length === 0) return "";
  return fernetEncrypt(JSON.stringify(data), key);
}

function decryptTokens(ciphertext, key) {
  const plaintext = fernetDecrypt(ciphertext, key);
  if (plaintext === null) return null;
  try {
    const parsed = JSON.parse(plaintext);
    return parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : null;
  } catch {
    return null;
  }
}

class Store {
  constructor(dataDir) {
    this._dir = dataDir || TRIM_PKGVAR;
    fs.mkdirSync(this._dir, { recursive: true });
    this._encryptionKeyCache = null;
    this._strmCache = { key: "", data: null, hits: 0, misses: 0 };   // 5.9MB 账本按 mtime+size 缓存
    this._corrupt = new Map();   // name → { backup, error }：坏文件只备份一次，禁止整份回写
    this._logHandler = null;
  }

  /** 运行日志钩子：坏文件等事件要能进「日志」页，而不是只打 console。 */
  setLogHandler(fn) { this._logHandler = typeof fn === "function" ? fn : null; }

  _logCorrupt(msg, level) {
    try { if (this._logHandler) this._logHandler(String(msg), level || "ERROR"); } catch { /* 记录失败不影响读取 */ }
    try { console.warn("[STORE] " + msg); } catch { /* 忽略 */ }
  }

  /** 当前处于「坏文件、已阻止回写」状态的键（供状态接口展示）。 */
  corruptFiles() { return Array.from(this._corrupt.keys()); }

  /** 数据目录（应用持久目录）：供运行日志等落盘持久化定位路径。 */
  get dir() {
    return this._dir;
  }

  /** 旧 history JSON 的绝对路径：供批 3 迁移器只读旧表（旧表冻结后不再写入）。 */
  historyFilePath() {
    return path.join(this._dir, `${HISTORY_KEY}.json`);
  }

  // ---- 通用 JSON 读写 ----
  _readJson(name) {
    const filePath = path.join(this._dir, `${name}.json`);
    let raw = null;
    try {
      raw = fs.readFileSync(filePath, "utf8");
    } catch {
      return null;   // 文件不存在：正常
    }
    try {
      return JSON.parse(raw);
    } catch (err) {
      // 解析失败 ≠ 文件不存在：先备份成 .corrupt-时间，记 ERROR，并禁止整份回写
      if (!this._corrupt.has(name)) {
        const stamp = new Date().toISOString().replace(/[:.]/g, "-");
        const backup = `${filePath}.corrupt-${stamp}`;
        try { fs.writeFileSync(backup, raw, { mode: 0o600 }); } catch { /* 备份失败也要继续记录 */ }
        this._corrupt.set(name, { backup, error: String(err.message || err) });
        this._logCorrupt(`配置文件解析失败：${name}.json（${String(err.message || err)}）；已备份为 ${path.basename(backup)}，本次不回写`, "ERROR");
      }
      return null;
    }
  }

  _writeJson(name, value) {
    const corrupt = this._corrupt.get(name);
    if (corrupt) {
      // 坏文件存在时禁止整份回写，否则一份解析失败就会把用户数据洗成默认值
      this._logCorrupt(`已阻止回写 ${name}.json：文件损坏（备份 ${path.basename(corrupt.backup)}），请先人工处理`, "ERROR");
      return false;
    }
    const filePath = path.join(this._dir, `${name}.json`);
    const tmp = path.join(this._dir, `${name}.json.tmp`);
    const fd = fs.openSync(tmp, "w");
    try {
      fs.writeSync(fd, JSON.stringify(value));
      fs.fsyncSync(fd);
    } finally {
      fs.closeSync(fd);
    }
    fs.renameSync(tmp, filePath);
    if (name === STRM_RECORDS_KEY) {
      try {
        const st = fs.statSync(filePath);
        this._strmCache.key = `${st.mtimeMs}:${st.size}`;
        this._strmCache.data = value;
      } catch { /* 写穿失败下次读盘 */ }
    }
    return true;
  }

  // ---- 302 取链 secret 与加密密钥 ----
  /** 302 取链 secret 落盘加密的「稳定密钥」：仅由「数据目录路径+应用名」+ 常量盐派生，
   * 永远稳定（不依赖任何运行时环境变量），是本机唯一权威的落盘密钥。
   * 攻击者只拿到数据目录 JSON 无法解密（需知道派生盐与算法），同时不做明文落盘。 */
  _redirectFileKey() {
    if (this._redirectFileKeyCache) return this._redirectFileKeyCache;
    const basis = `p115assistant|${this._dir}`;
    const key = crypto.pbkdf2Sync(basis, ENCRYPTION_SALT + ":redirect:v1", 100000, 32, "sha256");
    this._redirectFileKeyCache = key;
    return key;
  }

  /** 历史「环境密钥」：由运行环境 TRIM_API_TOKEN 派生（缺失时退化为稳定基础）。
   * 仅用于兼容 1.2.3 及更早版本落盘的密文——TRIM_API_TOKEN 会随 app-center 重启漂移，
   * 导致该密钥不稳定，因此只作为解密候选，命中后立即迁移为稳定密钥重加密。 */
  _redirectEnvKey() {
    const envSecret = String(process.env.TRIM_API_TOKEN || "").trim();
    if (!envSecret) return null; // 缺 env 时基础与稳定密钥相同，无需重复候选
    return crypto.pbkdf2Sync(envSecret, ENCRYPTION_SALT + ":redirect:v1", 100000, 32, "sha256");
  }

  /** 解密候选密钥集合：稳定密钥优先，其后为历史环境密钥（去重、去空）。 */
  _redirectKeyCandidates() {
    const stable = this._redirectFileKey();
    const candidates = [{ key: stable, stable: true }];
    const envKey = this._redirectEnvKey();
    if (envKey && !envKey.equals(stable)) candidates.push({ key: envKey, stable: false });
    return candidates;
  }

  getRedirectSecret() {
    // 每文件签名都会调到这里；stat 在 FUSE 上约 2–3ms，3067 次≈8s。
    // 因此 stat 结果也做短窗口缓存（500ms），窗口内直接复用上次 key。
    const now = Date.now();
    if (this._redirectSecretProbe && now - this._redirectSecretProbe.at < 500) {
      return this._redirectSecretProbe.value;
    }
    let key = "";
    try {
      const fp = path.join(this._dir, `${REDIRECT_SECRET_KEY}.json`);
      const st = fs.statSync(fp);
      key = `${st.mtimeMs}:${st.size}`;
    } catch { key = ""; }
    if (key && this._redirectSecretCache && this._redirectSecretCache.key === key) {
      this._redirectSecretProbe = { at: now, value: this._redirectSecretCache.value };
      return this._redirectSecretCache.value;
    }
    const value = this._getRedirectSecretUncached();
    if (key) this._redirectSecretCache = { key, value };
    this._redirectSecretProbe = { at: now, value };
    return value;
  }

  _getRedirectSecretUncached() {
    const stored = this._readJson(REDIRECT_SECRET_KEY);
    if (stored && typeof stored === "string") {
      // 新格式：Fernet 密文（base64url）。依次尝试候选密钥，任一解出（len>=16）即成功。
      for (const { key, stable } of this._redirectKeyCandidates()) {
        const plain = fernetDecrypt(stored, key);
        if (plain !== null && plain.length >= 16) {
          // 若命中的是历史环境密钥 → 用同一 secret 值以稳定密钥重加密落盘，
          // 之后永远稳定可解（同值 → 已生成的 STRM 302 签名继续有效）。
          if (!stable) {
            this._writeJson(REDIRECT_SECRET_KEY, fernetEncrypt(plain, this._redirectFileKey()));
          }
          return plain;
        }
      }
      // 旧格式迁移：明文 secret → 立即以稳定密钥加密落盘（不留明文）
      if (stored.length >= 32) {
        this._writeJson(REDIRECT_SECRET_KEY, fernetEncrypt(stored, this._redirectFileKey()));
        return stored;
      }
      // 未知内容 / 全部候选失败视为损坏，重新生成
    }
    const generated = crypto.randomBytes(32).toString("hex");
    this._writeJson(REDIRECT_SECRET_KEY, fernetEncrypt(generated, this._redirectFileKey()));
    return generated;
  }

  _encryptionKey() {
    if (this._encryptionKeyCache === null) {
      const secret = this.getRedirectSecret();
      this._encryptionKeyCache = crypto.pbkdf2Sync(
        secret,
        ENCRYPTION_SALT,
        100000,
        32,
        "sha256"
      );
    }
    return this._encryptionKeyCache;
  }

  // ---- config（加密敏感字段）----
  getConfig() {
    const config = JSON.parse(JSON.stringify(DEFAULT_CONFIG));
    const saved = this._readJson(CONFIG_KEY);
    if (saved && typeof saved === "object" && !Array.isArray(saved)) {
      for (const [key, value] of Object.entries(saved)) {
        // version 不参与持久化合并：版本始终反映当前代码常量（DEFAULT_CONFIG.version），
        // 避免升级后 config.json 中旧版本号覆盖实际运行版本（2026-09-17 修复）
        if (key in DEFAULT_CONFIG && key !== "version") config[key] = value;
      }
      // 兼容迁移（1.3.8）：strm_copy_sidecar 取代 strm_add_subtitles。
      // 旧配置只有 strm_add_subtitles 时，用其值初始化新键（true/缺省=开，false=关），
      // 避免 DEFAULT 默认 true 覆盖「用户已关闭」的旧设置。仅读兼容，不强制回写迁移。
      if (!("strm_copy_sidecar" in saved) && "strm_add_subtitles" in saved) {
        config.strm_copy_sidecar = saved.strm_add_subtitles !== false;
      }
    }
    return this._decryptConfig(config);
  }

  saveConfig(config) {
    return this._writeJson(CONFIG_KEY, this._encryptConfig(config)) !== false;
  }

  updateConfig(updates) {
    if (this._corrupt.has(CONFIG_KEY)) {
      this._logCorrupt("已阻止保存配置：config.json 损坏，先处理备份文件后再改", "ERROR");
      return false;
    }
    const config = this.getConfig();
    for (const [key, value] of Object.entries(updates || {})) {
      if (key in DEFAULT_CONFIG) config[key] = value;
    }
    this.saveConfig(config);
    return config;
  }

  /** 删掉已下线的配置键（迁移用）：只从持久化文件里移除，不改值语义。 */
  dropConfigKeys(keys) {
    // 只看「持久化文件里还有没有这些键」：getConfig 已经把下线的键过滤掉了，
    // 所以必须回读原始文件判断，再整份重写（沿用 updateConfig 的安全往返）。
    const raw = this._readJson(CONFIG_KEY);
    if (!raw || typeof raw !== "object" || Array.isArray(raw)) return false;
    const stale = (keys || []).filter((key) => Object.prototype.hasOwnProperty.call(raw, key));
    if (!stale.length) return false;
    this.saveConfig(this.getConfig());
    return true;
  }

  _encryptConfig(config) {
    const key = this._encryptionKey();
    const result = Object.assign({}, config);
    const stuck = this._undecryptable instanceof Map ? this._undecryptable : new Map();
    const frozen = [];
    for (const field of ENCRYPTED_FIELDS) {
      const value = result[field];
      if (field === "tokens") {
        const kept = stuck.get(field);
        const isEmpty = !value || (typeof value === "object" && !Array.isArray(value) && Object.keys(value).length === 0);
        // 解不开 + 本次没换成新的 token 对象 → 原样写回原密文（绝不二次加密）
        if (kept && isEmpty) {
          result[field] = kept;
          frozen.push(field);
          continue;
        }
        // 已经是密文字符串（例如外部写入）→ 绝不加密
        if (typeof value === "string") {
          if (/^gAAAAA/.test(value)) { result[field] = value; frozen.push(field); }
          continue;
        }
        if (value && typeof value === "object" && !Array.isArray(value)) {
          result[field] = encryptTokens(value, key);
        }
      } else if (typeof value === "string" && value) {
        // 解不开的同名字段：内存里就是原密文 → 原样写回
        if (stuck.has(field) && /^gAAAAA/.test(value)) {
          frozen.push(field);
          continue;
        }
        result[field] = fernetEncrypt(value, key);
      }
    }
    if (frozen.length) {
      console.warn(
        `[config] 写回时保留原密文（不再加密）：${frozen.join(", ")}；` +
        "这些字段当前不可用，请重新登录/重新填写"
      );
    }
    return result;
  }

  _decryptConfig(config) {
    const key = this._encryptionKey();
    const result = Object.assign({}, config);
    // 1.6.11（#16）：解密失败的字段**保留原密文**，绝不清成空值。
    // 记进 _undecryptable（field → 原密文），供 _encryptConfig 判断"这是解不开的密文，别再包一层"。
    // 语义变化：从"数据不可逆损坏"降级为"需要重新登录 + 一条明确告警"。
    const undecryptable = new Map();
    for (const field of ENCRYPTED_FIELDS) {
      const value = result[field];
      if (typeof value !== "string" || !value) continue;
      if (field === "tokens") {
        const parsed = decryptTokens(value, key);
        if (parsed !== null) {
          result[field] = parsed;
        } else {
          undecryptable.set(field, value);
          result[field] = {};   // 形状保持对象；真值留在 _undecryptable 里，写回时原样还原
        }
      } else {
        const plaintext = fernetDecrypt(value, key);
        if (plaintext !== null) result[field] = plaintext;
        else undecryptable.set(field, value);
      }
    }
    this._undecryptable = undecryptable;
    if (undecryptable.size) {
      console.warn(
        `[config] 以下字段无法解密（密钥可能已漂移）：${Array.from(undecryptable.keys()).join(", ")}；` +
        "已保留原密文，本次不会二次加密。请重新登录/重新填写这些项。"
      );
    }
    return result;
  }

  // ---- 上传增量记录 ----
  getUploadRecords() {
    const records = this._readJson("p115assistant_upload_records");
    const IncrementalRecordStore = require("./records").IncrementalRecordStore;
    return new IncrementalRecordStore(
      records && typeof records === "object" && !Array.isArray(records) ? records : {}
    );
  }

  saveUploadRecords(records) {
    this._writeJson("p115assistant_upload_records", records.toDict());
  }

  // ---- 上传身份冲突 ----
  getUploadConflicts() {
    const conflicts = this._readJson(UPLOAD_CONFLICTS_KEY);
    return conflicts && typeof conflicts === "object" && !Array.isArray(conflicts)
      ? conflicts
      : {};
  }

  saveUploadConflicts(conflicts) {
    this._writeJson(UPLOAD_CONFLICTS_KEY, conflicts);
  }

  // ---- 上传失败清单（1.2.1：失败文件可单条重试）----
  getUploadFailures() {
    const failures = this._readJson("p115assistant_upload_failures");
    return failures && typeof failures === "object" && !Array.isArray(failures) ? failures : {};
  }

  saveUploadFailures(failures) {
    this._writeJson("p115assistant_upload_failures", failures || {});
  }

  // ---- STRM 记录 ----
  // 每生成一个 .strm 就记一条：网盘媒体大小/pickcode/云目录/本地输出路径，外加一次
  // 网盘核对的结果（verify_state）。媒体账本与失效清理都以它为准，两者都不打 115 请求。
  getStrmRecords() {
    const filePath = path.join(this._dir, `${STRM_RECORDS_KEY}.json`);
    let st = null;
    try { st = fs.statSync(filePath); } catch { st = null; }
    const key = st ? `${st.mtimeMs}:${st.size}` : "";
    const cache = this._strmCache;
    if (key && cache.data && cache.key === key) {
      cache.hits += 1;
      return cache.data;
    }
    const records = this._readJson(STRM_RECORDS_KEY);
    const data = records && typeof records === "object" && !Array.isArray(records) ? records : {};
    if (key) { cache.key = key; cache.data = data; cache.misses += 1; }
    return data;
  }

  /** 账本缓存命中统计（只读，供诊断）。 */
  strmCacheStats() {
    return { hits: this._strmCache.hits, misses: this._strmCache.misses, size: this._strmCache.data ? Object.keys(this._strmCache.data).length : 0 };
  }

  strmRecordsFilePath() {
    return path.join(this._dir, `${STRM_RECORDS_KEY}.json`);
  }

  saveStrmRecords(records) {
    this._writeJson(STRM_RECORDS_KEY, records && typeof records === "object" ? records : {});
  }

  // ---- 历史 ----
  getHistory() {
    const items = this._readJson(HISTORY_KEY);
    return Array.isArray(items) ? items : [];
  }

  // 清空执行历史：保留今日签到成功记录（scheduler 以 history 为「今日已签到」持久化判据，
  // 全清会导致清空后重启在签到窗口内重复签到）。返回删除条数。
  clearHistory() {
    const items = this.getHistory();
    const now = new Date();
    const startOfDay = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    const endOfDay = startOfDay + 24 * 60 * 60 * 1000;
    const kept = items.filter(
      (it) =>
        it &&
        it.type === "checkin" &&
        it.ok === true &&
        typeof it.ts === "number" &&
        it.ts >= startOfDay &&
        it.ts < endOfDay
    );
    this._writeJson(HISTORY_KEY, kept);
    return items.length - kept.length;
  }

  appendHistory(item) {
    const TaskHistory = require("./records").TaskHistory;
    const history = new TaskHistory(this.getHistory());
    history.add(item);
    this._writeJson(HISTORY_KEY, history.items);
  }
}

module.exports = {
  Store,
  DEFAULT_CONFIG,
  fernetEncrypt,
  fernetDecrypt,
  encryptTokens,
  decryptTokens,
};
