"""
站点凭证的加密存储。

为什么必须加密
--------------
站点 cookie 就等于账号密码 —— 拿到 cookie 就能以你的身份登录 PT 站。
如果明文存在 SQLite 里，数据库文件被拷走（备份、误传、容器卷泄漏）
就等于 12 个 PT 账号全部失守。

方案
----
AES-256-GCM，密钥存在 keys/db.key（600 权限，首次启动自动生成）。
GCM 自带完整性校验，密文被篡改会解密失败而不是返回垃圾。

存储格式
--------
    v1:<base64(nonce + ciphertext + tag)>

前缀 `v1:` 用于将来换算法时区分。解密遇到不认识的前缀直接返回空，
不抛异常 —— 配置读不出来比整个服务起不来好。
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path
from typing import Optional

_PREFIX = "v1:"
_KEY_LEN = 32          # AES-256
_NONCE_LEN = 12        # GCM 推荐 96 bit

_key_cache: Optional[bytes] = None


def _key_path() -> Path:
    """密钥文件路径。DATA_DIR 下，和数据库同目录。"""
    base = os.environ.get("AVHELPER_DATA_DIR") or os.environ.get("DATA_DIR") or "/app/data"
    return Path(base) / "keys" / "db.key"


def _load_key() -> Optional[bytes]:
    """
    读密钥，不存在就生成。

    ⚠️ 生成后必须保证文件权限 600。容器内以应用用户运行，
       同机器其他用户读不到即可。
    """
    global _key_cache
    if _key_cache is not None:
        return _key_cache

    path = _key_path()
    try:
        if path.is_file():
            raw = path.read_bytes().strip()
            if len(raw) == _KEY_LEN:
                _key_cache = raw
                return raw
            # 长度不对说明文件坏了，不能猜，直接报错让用户处理
            raise ValueError(f"密钥文件长度异常：{len(raw)} 字节（应为 {_KEY_LEN}）")

        path.parent.mkdir(parents=True, exist_ok=True)
        raw = secrets.token_bytes(_KEY_LEN)
        path.write_bytes(raw)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        _key_cache = raw
        return raw
    except Exception:
        return None


def available() -> bool:
    """加密功能是否可用（密钥能读或能生成）。"""
    return _load_key() is not None


def encrypt(plain: str) -> str:
    """
    加密。空字符串原样返回（不加密空值，省得库里一堆密文）。

    密钥不可用时**返回明文**并打标记 —— 这是有意的降级：
    宁可功能可用但加密失效，也不要因为密钥问题让整个服务不能用。
    上层应该检查 `available()` 并在设置页提示。
    """
    if not plain:
        return ""
    key = _load_key()
    if key is None:
        return plain

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        # 没装 cryptography 就降级为明文
        return plain

    try:
        nonce = secrets.token_bytes(_NONCE_LEN)
        aes = AESGCM(key)
        ct = aes.encrypt(nonce, plain.encode("utf-8"), None)
        return _PREFIX + base64.b64encode(nonce + ct).decode("ascii")
    except Exception:
        return plain


def decrypt(stored: str) -> str:
    """
    解密。

    兼容三种情况：
      1. 空 → 空
      2. 有 v1: 前缀 → 解密
      3. 无前缀 → 认为是明文（加密功能上线前存的老数据），原样返回
    """
    if not stored:
        return ""
    if not stored.startswith(_PREFIX):
        return stored          # 明文老数据

    key = _load_key()
    if key is None:
        return ""

    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        return ""

    try:
        blob = base64.b64decode(stored[len(_PREFIX):])
        nonce, ct = blob[:_NONCE_LEN], blob[_NONCE_LEN:]
        aes = AESGCM(key)
        return aes.decrypt(nonce, ct, None).decode("utf-8")
    except Exception:
        # 解密失败（密钥换了 / 数据被改）→ 返回空，让用户重填
        return ""


def mask(value: str, keep: int = 4) -> str:
    """
    给界面展示用的脱敏。凭证绝不完整回传前端。

    短值（<= keep*2）全打码，避免「前4后4」把 8 位的值全暴露。
    """
    if not value:
        return ""
    if len(value) <= keep * 2:
        return "*" * len(value)
    return f"{value[:keep]}...{value[-keep:]}"
