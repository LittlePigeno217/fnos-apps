"""115网盘助手 FPK —— 本地 JSON 持久化存储（Python 版）。

与 store.js 完全兼容：Fernet 密文、配置键、文件名、原子写与损坏保护一致。
"""

from __future__ import annotations

import base64
import copy
import hashlib
import hmac
import json
import os
import secrets
import time
from pathlib import Path

from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

TRIM_PKGVAR = os.environ.get("TRIM_PKGVAR") or "/tmp/p115assistant_data"

DEFAULT_CONFIG = {
    "enabled": False,
    "records_sink_enabled": False,
    "dup_enabled": True,
    "version": "2.1.0",
    "rate_limit_profile": "balanced",
    "cookie": "",
    "tokens": {},
    "login_client_type": "",
    "fnos_username": "",
    "fnos_password": "",
    "upload_mappings": [],
    "upload_include_sidecars": True,
    "upload_generate_strm": False,
    "upload_delete_source": False,
    "upload_conflict_policy": "ask",
    "upload_deep_scan_minutes": 360,
    "upload_media_extensions":
        ".mp4,.mkv,.ts,.iso,.rmvb,.avi,.mov,.mpeg,.mpg,.wmv,.3gp,.asf,.m4v,.m4a,.flv,.m2ts,.tp,.f4v",
    "upload_sidecar_extensions": ".nfo,.jpg,.jpeg,.png,.webp,.srt,.ass,.ssa,.sup",
    "strm_mappings": [],
    "strm_incremental": True,
    "strm_copy_sidecar": True,
    "strm_timing": True,
    "strm_cleanup_sidecars": False,
    "cleanup_after_hotfix": True,
    "redirect_allow_v1": False,
    "strm_reverse_delete": False,
    "strm_delete_poll_seconds": 60,
    "strm_intent_retention_days": 90,
    "strm_shadow_ledger": True,
    "strm_shadow_interval_seconds": 3600,
    "strm_shadow_max_items": 20000,
    "strm_projection_authoritative": False,
    "strm_auto_delete": False,
    "strm_auto_delete_migrated": False,
    "strm_deep_scan_minutes": 1440,
    "strm_base_url": "",
    "strm_play_mode": "redirect",
    "relay_port": 3667,
    "checkin_enabled": False,
    "checkin_time_range": "06:00-09:00",
    "checkin_notify": False,
    "feishu_webhook": "",
    "feishu_enabled": False,
    "watch_enabled": False,
    "upload_risk_profile": "conservative",
}

ENCRYPTION_SALT = "p115liteassistant_v1"
ENCRYPTED_FIELDS = ["cookie", "tokens", "fnos_password", "feishu_webhook"]
REDIRECT_SECRET_KEY = "p115liteassistant_redirect_secret"
CONFIG_KEY = "p115assistant_config"
HISTORY_KEY = "p115assistant_history"
UPLOAD_CONFLICTS_KEY = "p115assistant_upload_conflicts"
STRM_RECORDS_KEY = "p115assistant_strm_records"

FERNET_SIGN = b"\x80"


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _b64url_decode(text: str) -> bytes:
    raw = str(text)
    pad = (-len(raw)) % 4
    return base64.urlsafe_b64decode(raw + "=" * pad)


def _derive_key(key, salt: bytes | str) -> bytes:
    if isinstance(key, (bytes, bytearray)) and len(key) == 32:
        return bytes(key)
    password = str(key).encode("utf-8")
    salt_b = salt.encode("utf-8") if isinstance(salt, str) else salt
    return hashlib.pbkdf2_hmac("sha256", password, salt_b, 100000, 32)


def _fernet_parts(key) -> tuple[bytes, bytes]:
    derived = _derive_key(key, ENCRYPTION_SALT)
    return derived[:16], derived[16:]


def fernet_encrypt(plaintext: str, key) -> str:
    if plaintext == "":
        return ""
    signing_key, enc_key = _fernet_parts(key)
    timestamp = int(time.time())
    iv = os.urandom(16)
    padder = sym_padding.PKCS7(128).padder()
    data = padded = padder.update(plaintext.encode("utf-8")) + padder.finalize()
    cipher = Cipher(algorithms.AES(enc_key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    ct = encryptor.update(data) + encryptor.finalize()
    part = FERNET_SIGN + timestamp.to_bytes(8, "big") + iv + ct
    mac = hmac.new(signing_key, part, hashlib.sha256).digest()
    return _b64url_encode(part + mac)


def fernet_decrypt(token_text, key) -> str | None:
    if not token_text:
        return None
    try:
        token = _b64url_decode(str(token_text))
    except Exception:
        return None
    if len(token) < 1 + 8 + 16 + 32:
        return None
    signing_key, enc_key = _fernet_parts(key)
    part = token[:-32]
    expected = hmac.new(signing_key, part, hashlib.sha256).digest()
    received = token[-32:]
    if not hmac.compare_digest(expected, received):
        return None
    iv = token[1 + 8:1 + 8 + 16]
    ct = token[1 + 8 + 16:-32]
    try:
        cipher = Cipher(algorithms.AES(enc_key), modes.CBC(iv))
        decryptor = cipher.decryptor()
        padded = decryptor.update(ct) + decryptor.finalize()
        unpadder = sym_padding.PKCS7(128).unpadder()
        plain = unpadder.update(padded) + unpadder.finalize()
        return plain.decode("utf-8")
    except Exception:
        return None


def encrypt_tokens(data, key) -> str:
    if not data or len(data) == 0:
        return ""
    return fernet_encrypt(json.dumps(data, ensure_ascii=False, separators=(",", ":")), key)


def decrypt_tokens(ciphertext, key):
    plaintext = fernet_decrypt(ciphertext, key)
    if plaintext is None:
        return None
    try:
        parsed = json.loads(plaintext)
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def _iso_stamp() -> str:
    # Node: new Date().toISOString().replace(/[:.]/g, "-")
    now = time.gmtime()
    ms = int((time.time() % 1) * 1000)
    return time.strftime("%Y-%m-%dT%H-%M-%S", now) + f"-{ms:03d}Z"


class Store:
    def __init__(self, data_dir: str | None = None):
        self._dir = str(data_dir or TRIM_PKGVAR)
        os.makedirs(self._dir, exist_ok=True)
        self._encryptionKeyCache: bytes | None = None
        self._strmCache = {"key": "", "data": None, "hits": 0, "misses": 0}
        self._corrupt: dict[str, dict] = {}
        self._logHandler = None
        self._undecryptable: dict[str, str] = {}
        self._redirectFileKeyCache: bytes | None = None
        self._redirectSecretCache = {"key": "", "value": ""}
        self._redirectSecretProbe = {"at": 0, "value": ""}

    def set_log_handler(self, fn) -> None:
        self._logHandler = fn if callable(fn) else None

    setLogHandler = set_log_handler

    def _log_corrupt(self, msg: str, level: str = "ERROR") -> None:
        try:
            if self._logHandler:
                self._logHandler(str(msg), level or "ERROR")
        except Exception:
            pass
        try:
            print("[STORE] " + msg, flush=True)
        except Exception:
            pass

    def corrupt_files(self) -> list[str]:
        return list(self._corrupt.keys())

    corruptFiles = corrupt_files

    @property
    def dir(self) -> str:
        return self._dir

    def history_file_path(self) -> str:
        return os.path.join(self._dir, f"{HISTORY_KEY}.json")

    historyFilePath = history_file_path

    # ---- 通用 JSON 读写 ----
    def _read_json(self, name: str):
        file_path = os.path.join(self._dir, f"{name}.json")
        try:
            with open(file_path, "r", encoding="utf-8") as fh:
                raw = fh.read()
        except OSError:
            return None
        try:
            return json.loads(raw)
        except Exception as err:
            if name not in self._corrupt:
                backup = f"{file_path}.corrupt-{_iso_stamp()}"
                try:
                    with open(backup, "w", encoding="utf-8") as fh:
                        fh.write(raw)
                    os.chmod(backup, 0o600)
                except OSError:
                    pass
                self._corrupt[name] = {"backup": backup, "error": str(err)}
                self._log_corrupt(
                    f"配置文件解析失败：{name}.json（{err}）；已备份为 {os.path.basename(backup)}，本次不回写",
                    "ERROR",
                )
            return None

    def _write_json(self, name: str, value) -> bool:
        corrupt = self._corrupt.get(name)
        if corrupt:
            self._log_corrupt(
                f"已阻止回写 {name}.json：文件损坏（备份 {os.path.basename(corrupt['backup'])}），请先人工处理",
                "ERROR",
            )
            return False
        file_path = os.path.join(self._dir, f"{name}.json")
        tmp = os.path.join(self._dir, f"{name}.json.tmp")
        try:
            data = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, file_path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        if name == STRM_RECORDS_KEY:
            try:
                st = os.stat(file_path)
                self._strmCache["key"] = f"{st.st_mtime_ns}:{st.st_size}"
                self._strmCache["data"] = value
            except OSError:
                pass
        return True

    # ---- 302 取链 secret 与加密密钥 ----
    def _redirect_file_key(self) -> bytes:
        if self._redirectFileKeyCache is None:
            basis = f"p115assistant|{self._dir}"
            self._redirectFileKeyCache = hashlib.pbkdf2_hmac(
                "sha256", basis.encode("utf-8"), (ENCRYPTION_SALT + ":redirect:v1").encode("utf-8"), 100000, 32
            )
        return self._redirectFileKeyCache

    def _redirect_env_key(self) -> bytes | None:
        env_secret = str(os.environ.get("TRIM_API_TOKEN") or "").strip()
        if not env_secret:
            return None
        return hashlib.pbkdf2_hmac(
            "sha256", env_secret.encode("utf-8"), (ENCRYPTION_SALT + ":redirect:v1").encode("utf-8"), 100000, 32
        )

    def _redirect_key_candidates(self):
        stable = self._redirect_file_key()
        candidates = [{"key": stable, "stable": True}]
        env_key = self._redirect_env_key()
        if env_key and env_key != stable:
            candidates.append({"key": env_key, "stable": False})
        return candidates

    def get_redirect_secret(self) -> str:
        now = int(time.time() * 1000)
        if self._redirectSecretProbe["at"] and now - self._redirectSecretProbe["at"] < 500:
            return self._redirectSecretProbe["value"]
        key = ""
        try:
            fp = os.path.join(self._dir, f"{REDIRECT_SECRET_KEY}.json")
            st = os.stat(fp)
            key = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            key = ""
        if key and self._redirectSecretCache["key"] == key:
            self._redirectSecretProbe = {"at": now, "value": self._redirectSecretCache["value"]}
            return self._redirectSecretCache["value"]
        value = self._get_redirect_secret_uncached()
        if key:
            self._redirectSecretCache = {"key": key, "value": value}
        self._redirectSecretProbe = {"at": now, "value": value}
        return value

    getRedirectSecret = get_redirect_secret

    def _get_redirect_secret_uncached(self) -> str:
        stored = self._read_json(REDIRECT_SECRET_KEY)
        if isinstance(stored, str):
            for cand in self._redirect_key_candidates():
                plain = fernet_decrypt(stored, cand["key"])
                if plain is not None and len(plain) >= 16:
                    if not cand["stable"]:
                        self._write_json(REDIRECT_SECRET_KEY, fernet_encrypt(plain, self._redirect_file_key()))
                    return plain
            if len(stored) >= 32:
                self._write_json(REDIRECT_SECRET_KEY, fernet_encrypt(stored, self._redirect_file_key()))
                return stored
        generated = secrets.token_hex(32)
        self._write_json(REDIRECT_SECRET_KEY, fernet_encrypt(generated, self._redirect_file_key()))
        return generated

    def _encryption_key(self) -> bytes:
        if self._encryptionKeyCache is None:
            secret = self.get_redirect_secret()
            self._encryptionKeyCache = hashlib.pbkdf2_hmac(
                "sha256", secret.encode("utf-8"), ENCRYPTION_SALT.encode("utf-8"), 100000, 32
            )
        return self._encryptionKeyCache

    # ---- config ----
    def get_config(self) -> dict:
        config = copy.deepcopy(DEFAULT_CONFIG)
        saved = self._read_json(CONFIG_KEY)
        if isinstance(saved, dict):
            for key, value in saved.items():
                if key in DEFAULT_CONFIG and key != "version":
                    config[key] = copy.deepcopy(value)
            if "strm_copy_sidecar" not in saved and "strm_add_subtitles" in saved:
                config["strm_copy_sidecar"] = saved["strm_add_subtitles"] is not False
        return self._decrypt_config(config)

    getConfig = get_config

    def save_config(self, config: dict, preserve_unknown: bool = True,
                    drop_unknown_keys=None):
        encrypted = self._encrypt_config(config)
        if preserve_unknown:
            raw = self._read_json(CONFIG_KEY)
            drop = set(drop_unknown_keys or ())
            if isinstance(raw, dict):
                for key, value in raw.items():
                    if (
                        key in DEFAULT_CONFIG
                        or key in encrypted
                        or key in drop
                    ):
                        continue
                    # 旧版/未知键原样保留（不解密、不通过 get_config 暴露），
                    # 避免迁移或更新时把监听相关配置静默丢掉。
                    encrypted[key] = copy.deepcopy(value)
        return self._write_json(CONFIG_KEY, encrypted) is not False

    saveConfig = save_config

    def update_config(self, updates: dict | None):
        if CONFIG_KEY in self._corrupt:
            self._log_corrupt("已阻止保存配置：config.json 损坏，先处理备份文件后再改", "ERROR")
            return False
        config = self.get_config()
        for key, value in (updates or {}).items():
            if key in DEFAULT_CONFIG:
                config[key] = copy.deepcopy(value)
        self.save_config(config)
        return config

    updateConfig = update_config

    def drop_config_keys(self, keys) -> bool:
        raw = self._read_json(CONFIG_KEY)
        if not isinstance(raw, dict):
            return False
        stale = [key for key in (keys or []) if key in raw]
        if not stale:
            return False
        # 显式丢弃指定旧键，不能走「保留未知键」的默认合并路径
        self.save_config(self.get_config(), preserve_unknown=True,
                         drop_unknown_keys=stale)
        return True

    dropConfigKeys = drop_config_keys

    def _encrypt_config(self, config: dict) -> dict:
        key = self._encryption_key()
        result = dict(config)
        stuck = self._undecryptable if isinstance(self._undecryptable, dict) else {}
        frozen = []
        for field in ENCRYPTED_FIELDS:
            value = result.get(field)
            if field == "tokens":
                kept = stuck.get(field)
                is_empty = (not value) or (isinstance(value, dict) and len(value) == 0)
                if kept and is_empty:
                    result[field] = kept
                    frozen.append(field)
                    continue
                if isinstance(value, str):
                    if value.startswith("gAAAAA"):
                        result[field] = value
                        frozen.append(field)
                    continue
                if isinstance(value, dict):
                    result[field] = encrypt_tokens(value, key)
            elif isinstance(value, str) and value:
                if field in stuck and value.startswith("gAAAAA"):
                    frozen.append(field)
                    continue
                result[field] = fernet_encrypt(value, key)
        if frozen:
            print(
                f"[config] 写回时保留原密文（不再加密）：{', '.join(frozen)}；这些字段当前不可用，请重新登录/重新填写",
                flush=True,
            )
        return result

    def _decrypt_config(self, config: dict) -> dict:
        key = self._encryption_key()
        result = dict(config)
        undecryptable = {}
        for field in ENCRYPTED_FIELDS:
            value = result.get(field)
            if not isinstance(value, str) or not value:
                continue
            if field == "tokens":
                parsed = decrypt_tokens(value, key)
                if parsed is not None:
                    result[field] = parsed
                else:
                    undecryptable[field] = value
                    result[field] = {}
            else:
                plaintext = fernet_decrypt(value, key)
                if plaintext is not None:
                    result[field] = plaintext
                else:
                    undecryptable[field] = value
        self._undecryptable = undecryptable
        if undecryptable:
            print(
                f"[config] 以下字段无法解密（密钥可能已漂移）：{', '.join(undecryptable.keys())}；"
                "已保留原密文，本次不会二次加密。请重新登录/重新填写这些项。",
                flush=True,
            )
        return result

    # ---- 上传增量记录 ----
    def get_upload_records(self):
        from records import IncrementalRecordStore
        records = self._read_json("p115assistant_upload_records")
        return IncrementalRecordStore(records if isinstance(records, dict) else {})

    getUploadRecords = get_upload_records

    def save_upload_records(self, records) -> bool:
        return self._write_json("p115assistant_upload_records", records.to_dict())

    saveUploadRecords = save_upload_records

    # ---- 上传身份冲突 ----
    def get_upload_conflicts(self) -> dict:
        conflicts = self._read_json(UPLOAD_CONFLICTS_KEY)
        return conflicts if isinstance(conflicts, dict) else {}

    getUploadConflicts = get_upload_conflicts

    def save_upload_conflicts(self, conflicts) -> None:
        self._write_json(UPLOAD_CONFLICTS_KEY, conflicts)

    saveUploadConflicts = save_upload_conflicts

    # ---- 上传失败清单 ----
    def get_upload_failures(self) -> dict:
        failures = self._read_json("p115assistant_upload_failures")
        return failures if isinstance(failures, dict) else {}

    getUploadFailures = get_upload_failures

    def save_upload_failures(self, failures) -> None:
        self._write_json("p115assistant_upload_failures", failures or {})

    saveUploadFailures = save_upload_failures

    # ---- STRM 记录 ----
    def get_strm_records(self) -> dict:
        file_path = os.path.join(self._dir, f"{STRM_RECORDS_KEY}.json")
        try:
            st = os.stat(file_path)
            key = f"{st.st_mtime_ns}:{st.st_size}"
        except OSError:
            key = ""
        cache = self._strmCache
        if key and cache["data"] is not None and cache["key"] == key:
            cache["hits"] += 1
            return cache["data"]
        records = self._read_json(STRM_RECORDS_KEY)
        data = records if isinstance(records, dict) else {}
        if key:
            cache["key"] = key
            cache["data"] = data
            cache["misses"] += 1
        return data

    getStrmRecords = get_strm_records

    def strm_cache_stats(self) -> dict:
        return {
            "hits": self._strmCache["hits"],
            "misses": self._strmCache["misses"],
            "size": len(self._strmCache["data"]) if isinstance(self._strmCache["data"], dict) else 0,
        }

    strmCacheStats = strm_cache_stats

    def strm_records_file_path(self) -> str:
        return os.path.join(self._dir, f"{STRM_RECORDS_KEY}.json")

    strmRecordsFilePath = strm_records_file_path

    def save_strm_records(self, records) -> None:
        self._write_json(STRM_RECORDS_KEY, records if isinstance(records, dict) else {})

    saveStrmRecords = save_strm_records

    # ---- 历史 ----
    def get_history(self) -> list:
        items = self._read_json(HISTORY_KEY)
        return items if isinstance(items, list) else []

    getHistory = get_history

    def clear_history(self) -> int:
        items = self.get_history()
        now = time.localtime()
        start_dt = time.mktime((now.tm_year, now.tm_mon, now.tm_mday, 0, 0, 0, 0, 0, -1))
        start_of_day = int(start_dt * 1000)
        end_of_day = start_of_day + 24 * 60 * 60 * 1000
        kept = [
            it for it in items
            if isinstance(it, dict)
            and it.get("type") == "checkin"
            and it.get("ok") is True
            and isinstance(it.get("ts"), (int, float)) and not isinstance(it.get("ts"), bool)
            and start_of_day <= it.get("ts") < end_of_day
        ]
        self._write_json(HISTORY_KEY, kept)
        return len(items) - len(kept)

    clearHistory = clear_history

    def append_history(self, item: dict) -> None:
        from records import TaskHistory
        history = TaskHistory(self.get_history())
        history.add(item)
        self._write_json(HISTORY_KEY, history.items)

    appendHistory = append_history


# 兼容蛇形命名导出
fernetEncrypt = fernet_encrypt
fernetDecrypt = fernet_decrypt
encryptTokens = encrypt_tokens
decryptTokens = decrypt_tokens
