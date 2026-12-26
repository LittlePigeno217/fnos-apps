"""教材管理 凭据加密（AES-256-GCM，cryptography AESGCM）。

为什么必须加密：站点 apiKey / cookie 与下载器密码等同账号密码，配置文件被拷走
就等于账号失守。GCM 自带完整性校验，密文被篡改会解密失败而不是返回垃圾。

密钥来源（P2-2 已改造）
----------------------
密钥不再是「机器指纹 + 固定 salt 派生」——那种方式下同机任意进程读一下
/etc/machine-id 就能复现密钥，固定 fallback 更等于密钥完全可预测。
现在改为：数据目录下 keys/cred.key 的 32 字节随机文件（600 权限，首次调用
时生成），只在进程内缓存。密钥文件路径惰性读取环境变量，因为本模块被
config_store 在顶层 import，而 TEACHING_DATA_DIR 要到 create_app() 才设置。
目录被整体拷走仍含密钥——这是方案1接受的取舍（跟随备份、重装带上即可），
但密钥不可预测、不依赖任何公开的机器指纹。

写入失败要"拒写"而不是"明文降级"
--------------------------------
encrypt_value() 在密钥不可用 / 缺 cryptography / 加密异常时抛异常，
由上层拒绝本次写入，绝不返回明文。

存储格式：enc:v1:<iv_hex>:<ciphertext_and_tag_hex>（GCM tag 16 字节拼在密文尾部）。
解密失败（格式不认识 / 换密钥 / 被篡改）一律返回空串，不抛异常。
"""

from __future__ import annotations

import os
import secrets
import threading
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
KEY_BYTES = 32
IV_BYTES = 12

_key_lock = threading.Lock()
_key_cache: bytes | None = None


def _key_path() -> Path:
    """密钥文件路径。惰性读取环境变量（见模块文档），DATA_DIR 下 keys/cred.key。"""
    base = os.environ.get("TEACHING_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/data"
    return Path(base) / "keys" / "cred.key"


def derive_key() -> bytes:
    """加载（或首次生成）32 字节随机密钥，进程内缓存，不打印。"""
    global _key_cache
    if _key_cache is not None:
        return _key_cache
    with _key_lock:
        if _key_cache is None:
            path = _key_path()
            try:
                if path.is_file():
                    # 密钥是原始二进制随机字节（见下方 token_bytes），绝不能 .strip()：
                    # 首尾字节若为 ASCII 空白（约 4.7% 概率），strip 会把 32 字节剥成
                    # 31 字节，触发长度异常 → 所有已加密凭据无法解密。按原样读。
                    raw = path.read_bytes()
                    if len(raw) == KEY_BYTES:
                        _key_cache = raw
                        return raw
                    raise ValueError(f"密钥文件长度异常：{len(raw)} 字节（应为 {KEY_BYTES}）")
                path.parent.mkdir(parents=True, exist_ok=True)
                raw = secrets.token_bytes(KEY_BYTES)
                try:
                    fd = os.open(
                        path,
                        os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                        0o600,
                    )
                except FileExistsError:
                    raw = path.read_bytes()
                    if len(raw) != KEY_BYTES:
                        raise ValueError(
                            f"密钥文件长度异常：{len(raw)} 字节（应为 {KEY_BYTES}）"
                        )
                    _key_cache = raw
                    return raw
                try:
                    os.fchmod(fd, 0o600)
                    fh = os.fdopen(fd, "wb")
                    fd = -1
                    with fh:
                        fh.write(raw)
                        fh.flush()
                        os.fsync(fh.fileno())
                except Exception:
                    if fd >= 0:
                        try:
                            os.close(fd)
                        except OSError:
                            pass
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    raise
                _key_cache = raw
                return raw
            except Exception as exc:
                raise RuntimeError(f"凭据密钥不可读：{path}") from exc
    return _key_cache


def read_machine_id() -> bytes:
    """[已废弃 / P2-2] 保留符号兼容旧调用；密钥不再来自机器指纹，恒返回空。"""
    return b""


def reset_key_cache() -> None:
    """测试用：清空密钥缓存（下次调用从 cred.key 重新读取）。"""
    global _key_cache
    with _key_lock:
        _key_cache = None


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt_value(plain) -> str:
    """加密明文，返回 enc:v1:<iv>:<ct+tag>；空串原样返回。密钥异常时拒写。"""
    text = "" if plain is None else str(plain)
    if not text:
        return ""
    iv = os.urandom(IV_BYTES)
    body = AESGCM(derive_key()).encrypt(iv, text.encode("utf-8"), None)
    return PREFIX + iv.hex() + ":" + body.hex()


def decrypt_value(value) -> str:
    """解密；任何失败返回空串（读路径保持宽容，不抛异常）。"""
    if not isinstance(value, str) or not value:
        return ""
    if not is_encrypted(value):
        return ""
    try:
        iv_hex, body_hex = value[len(PREFIX):].split(":", 1)
        iv = bytes.fromhex(iv_hex)
        body = bytes.fromhex(body_hex)
        if len(iv) != IV_BYTES or len(body) < 16:
            return ""
        return AESGCM(derive_key()).decrypt(iv, body, None).decode("utf-8")
    except Exception:  # noqa: BLE001 - 解密失败一律空串（GCM 校验/格式/编码错误）
        return ""
