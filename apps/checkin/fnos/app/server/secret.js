"use strict";
/**
 * checkin — 凭据加密（AES-256-GCM，密钥文件在数据目录之外，权限 600）。
 *
 * 设计要点：
 * - 密钥为 32 字节随机数，首次使用时生成；文件放在数据目录的**同级**目录（checkin-keys/credential.key），
 *   与 checkin_config.json 不同目录，导出/误传配置文件不会带出密钥；
 * - 落盘格式 enc:v1:iv_b64:tag_b64:ct_b64，GCM 认证标签能检出任何篡改；
 * - 只加密凭据类字段；非凭据字段保持明文便于排查；
 * - 解密失败**不清空**原值（保留密文，save 时原样写回），由上层提示用户重填。
 */
const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const PREFIX = "enc:v1:";
const ALGO = "aes-256-gcm";

class SecretBox {
  constructor(keyPath) {
    this._keyPath = keyPath;
    this._key = null;
    this._lastError = null;
  }

  get keyPath() {
    return this._keyPath;
  }

  lastError() {
    return this._lastError;
  }

  isEncrypted(value) {
    return typeof value === "string" && value.indexOf(PREFIX) === 0;
  }

  _ensureKey() {
    if (this._key) return this._key;
    const dir = path.dirname(this._keyPath);
    try {
      fs.mkdirSync(dir,{  recursive: true, mode: 0o700 });
    } catch (err) {
      if (!err || err.code !== "EEXIST") throw err;
    }
    let key = null;
    try {
      key = fs.readFileSync(this._keyPath);
      if (key.length !== 32) throw new Error("密钥文件长度异常（" + key.length + " 字节）");
    } catch (err) {
      if (!err || err.code !== "ENOENT") throw err;
      key = crypto.randomBytes(32);
      const tmp = this._keyPath + "." + process.pid + ".tmp";
      fs.writeFileSync(tmp, key,{  mode: 0o600 });
      try {
        fs.chmodSync(tmp, 0o600);
      } catch (e) {
        /* 权限设置失败不阻塞创建，下面会再试一次 */
      }
      fs.renameSync(tmp, this._keyPath);
    }
    try {
      fs.chmodSync(this._keyPath, 0o600);
    } catch (e) {
      /* 已是 600 或平台不支持 chmod：忽略 */
    }
    this._key = key;
    return key;
  }

  encrypt(plain) {
    if (typeof plain !== "string" || plain === "") return plain;
    if (this.isEncrypted(plain)) return plain;
    const key = this._ensureKey();
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv(ALGO, key, iv);
    const ct = Buffer.concat([cipher.update(plain, "utf8"), cipher.final()]);
    const tag = cipher.getAuthTag();
    return PREFIX + iv.toString("base64") + ":" + tag.toString("base64") + ":" + ct.toString("base64");
  }

  decrypt(value) {
    if (!this.isEncrypted(value)) return value;
    const key = this._ensureKey();
    const parts = String(value).slice(PREFIX.length).split(":");
    if (parts.length !== 3) throw new Error("密文格式不正确");
    const iv = Buffer.from(parts[0], "base64");
    const tag = Buffer.from(parts[1], "base64");
    const ct = Buffer.from(parts[2], "base64");
    if (iv.length !== 12 || tag.length !== 16) throw new Error("密文参数不完整");
    const decipher = crypto.createDecipheriv(ALGO, key, iv);
    decipher.setAuthTag(tag);
    return Buffer.concat([decipher.update(ct), decipher.final()]).toString("utf8");
  }
}

module.exports ={  SecretBox, PREFIX };
