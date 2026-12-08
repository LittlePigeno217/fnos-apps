"use strict";
/**
 * checkin — 凭据字段的加密/解密编排（与 Store 解耦，便于单测）。
 * 只处理"凭据类字段"：adapter 里 type=password 的字段，以及键名匹配 pass/pwd/cookie/token/secret/session 的字段。
 * session（对象）序列化成 JSON 后加密，读回时反序列化。
 */
const path = require("path");
const{  SecretBox } = require("./secret");

const CRED_KEY_RE = /(pass|pwd|cookie|token|secret|session)/i;

function isCredentialKey(key) {
  return typeof key === "string" && CRED_KEY_RE.test(key);
}

function credentialKeys(adapter) {
  const keys = [];
  const fields = Array.isArray(adapter && adapter.fields) ? adapter.fields : [];
  for (const f of fields) {
    if (!f || typeof f.key !== "string") continue;
    if (f.type === "password" || isCredentialKey(f.key)) {
      if (keys.indexOf(f.key) < 0) keys.push(f.key);
    }
  }
  if (keys.indexOf("session") < 0) keys.push("session");
  return keys;
}

/** 遍历所有站点账号的凭据字段：fn(account, key, slug, index) */
function walkCredentials(cfg, adapters, fn) {
  const sites = (cfg && cfg.sites) || {};
  for (const slug of Object.keys(sites)) {
    const site = sites[slug];
    if (!site || !Array.isArray(site.accounts)) continue;
    const keys = credentialKeys(adapters && adapters[slug]);
    for (let i = 0; i < site.accounts.length; i += 1) {
      const acc = site.accounts[i];
      if (!acc || typeof acc !== "object") continue;
      const all = keys.slice();
      for (const k of Object.keys(acc)) if (isCredentialKey(k) && all.indexOf(k) < 0) all.push(k);   // adapter 未声明但键名像凭据的字段同样加密
      for (const k of all) fn(acc, k, slug, i);
    }
  }
}

function keyPathFor(dataDir) {
  return path.join(path.dirname(path.resolve(dataDir)), path.basename(path.resolve(dataDir)) + "-keys", "credential.key");
}

function makeBox(dataDir) {
  return new SecretBox(keyPathFor(dataDir));
}

/** 就地解密；返回{ [site, account, field, reason}]。失败时**保留原值（密文）**不清空。 */
function decryptInPlace(cfg, adapters, box) {
  const errors = [];
  walkCredentials(cfg, adapters, (acc, key, slug, index) => {
    const value = acc[key];
    if (key === "session") {
      if (typeof value === "string" && box.isEncrypted(value)) {
        try {
          acc.session = JSON.parse(box.decrypt(value));
        } catch (err) {
          errors.push({ site: slug, account: index, field: "session", reason: (err && err.message) || String(err) });
        }
      }
      return;
    }
    if (typeof value !== "string" || !box.isEncrypted(value)) return;
    try {
      acc[key] = box.decrypt(value);
    } catch (err) {
      errors.push({ site: slug, account: index, field: key, reason: (err && err.message) || String(err) });
    }
  });
  return errors;
}

/** 生成"写盘用"的配置副本：凭据字段加密（已是密文的原样保留），内存里的明文不动。 */
function encryptForDisk(cfg, adapters, box) {
  const copy = JSON.parse(JSON.stringify(cfg));
  walkCredentials(copy, adapters, (acc, key, slug, index) => {
    const value = acc[key];
    if (key === "session") {
      if (value && typeof value === "object") acc.session = box.encrypt(JSON.stringify(value));
      else if (typeof value === "string" && value && !box.isEncrypted(value)) acc.session = box.encrypt(value);
      return;
    }
    if (typeof value === "string" && value !== "") acc[key] = box.encrypt(value);
  });
  return copy;
}

module.exports ={  CRED_KEY_RE, isCredentialKey, credentialKeys, walkCredentials, keyPathFor, makeBox, decryptInPlace, encryptForDisk };
