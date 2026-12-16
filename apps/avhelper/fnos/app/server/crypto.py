"""媒体管理器（9KG） 凭据加密（AES-256-GCM，cryptography AESGCM）。

为什么必须加密：站点 apiKey / cookie 与下载器密码等同账号密码，配置文件被拷走
就等于账号失守。GCM 自带完整性校验，密文被篡改会解密失败而不是返回垃圾。

密钥派生：scrypt(机器指纹 + b'avhelper', salt=b'avhelper-credential-v1',
n=2**14, r=8, p=1)，机器指纹读 /etc/machine-id，读不到用固定 fallback。
密钥只在内存缓存，绝不写入配置或日志。

存储格式：enc:v1:<iv_hex>:<ciphertext_and_tag_hex>（GCM tag 16 字节拼在密文尾部）。
解密失败（格式不认识 / 换机器 / 被篡改）一律返回空串，不抛异常。
"""

from __future__ import annotations

import hashlib
import os
import threading

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
FALLBACK_MACHINE_ID = b"avhelper-no-machine-id"
KEY_CONTEXT = b"avhelper"
KEY_SALT = b"avhelper-credential-v1"
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
KEY_BYTES = 32
IV_BYTES = 12

_key_lock = threading.Lock()
_key_cache: bytes | None = None


def read_machine_id() -> bytes:
    """读取机器指纹；失败回落固定字符串（只影响跨机器可解密性，不影响本机）。"""
    try:
        with open("/etc/machine-id", "r", encoding="utf-8") as fh:
            text = fh.read().strip()
        if text:
            return text.encode("utf-8")
    except OSError:
        pass
    return FALLBACK_MACHINE_ID


def derive_key() -> bytes:
    """派生 32 字节 AES 密钥（进程内缓存，不落盘、不打印）。"""
    global _key_cache
    if _key_cache is not None:
        return _key_cache
    with _key_lock:
        if _key_cache is None:
            _key_cache = hashlib.scrypt(
                read_machine_id() + KEY_CONTEXT,
                salt=KEY_SALT,
                n=SCRYPT_N,
                r=SCRYPT_R,
                p=SCRYPT_P,
                dklen=KEY_BYTES,
            )
    return _key_cache


def reset_key_cache() -> None:
    """测试用：清空密钥缓存（换了 machine-id 源后重新派生）。"""
    global _key_cache
    with _key_lock:
        _key_cache = None


def is_encrypted(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


def encrypt_value(plain) -> str:
    """加密明文，返回 enc:v1:<iv>:<ct+tag>；空串原样返回。"""
    text = "" if plain is None else str(plain)
    if not text:
        return ""
    iv = os.urandom(IV_BYTES)
    body = AESGCM(derive_key()).encrypt(iv, text.encode("utf-8"), None)
    return PREFIX + iv.hex() + ":" + body.hex()


def decrypt_value(value) -> str:
    """解密；任何失败返回空串。"""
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
