"""checkin 凭据加密：兼容旧 Node 版的 AES-256-GCM 落盘格式。

格式：enc:v1:<iv_b64>:<tag_b64>:<ct_b64>（12 字节 IV，16 字节 GCM tag，无 AAD）。
密钥：与数据目录同级的 <数据目录名>-keys/credential.key（32 字节，权限 600）。
与旧版 secret.js / store-crypto.js 完全互通，保证 Python 改造后无需重新填写凭据。
"""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PREFIX = "enc:v1:"
CRED_KEY_RE = re.compile(r"(pass|pwd|cookie|token|secret|session)", re.I)


class CredentialDecryptError(Exception):
    """密文无法解密（密钥缺失/损坏/被篡改）。"""


def is_credential_key(key: object) -> bool:
    return isinstance(key, str) and CRED_KEY_RE.search(key) is not None


def key_path_for(data_dir: str | Path) -> Path:
    resolved = Path(data_dir).resolve()
    return resolved.parent / (resolved.name + "-keys") / "credential.key"


class SecretBox:
    def __init__(self, key_path: str | Path | None = None, data_dir: str | Path | None = None):
        if key_path is None:
            if data_dir is None:
                raise ValueError("key_path 与 data_dir 至少提供一个")
            key_path = key_path_for(data_dir)
        self.key_path = Path(key_path)
        self._key: bytes | None = None

    @staticmethod
    def is_encrypted(value: object) -> bool:
        return isinstance(value, str) and value.startswith(PREFIX)

    def _ensure_key(self) -> bytes:
        if self._key is not None:
            return self._key
        path = self.key_path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        try:
            os.chmod(path.parent, 0o700)
        except OSError:
            pass
        try:
            key = path.read_bytes()
            if len(key) != 32:
                raise ValueError(f"密钥文件长度异常（{len(key)} 字节）")
        except FileNotFoundError:
            key = os.urandom(32)
            tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key)
            os.replace(tmp, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        self._key = key
        return key

    def encrypt(self, plain: object) -> object:
        if not isinstance(plain, str) or plain == "" or self.is_encrypted(plain):
            return plain
        key = self._ensure_key()
        iv = os.urandom(12)
        ct = AESGCM(key).encrypt(iv, plain.encode("utf-8"), None)
        tag, body = ct[-16:], ct[:-16]
        return (
            PREFIX
            + base64.b64encode(iv).decode("ascii")
            + ":"
            + base64.b64encode(tag).decode("ascii")
            + ":"
            + base64.b64encode(body).decode("ascii")
        )

    def decrypt(self, value: object) -> object:
        if not self.is_encrypted(value):
            return value
        key = self._ensure_key()
        parts = str(value)[len(PREFIX):].split(":")
        if len(parts) != 3:
            raise CredentialDecryptError("密文格式不正确")
        try:
            iv = base64.b64decode(parts[0], validate=True)
            tag = base64.b64decode(parts[1], validate=True)
            body = base64.b64decode(parts[2], validate=True)
        except Exception as exc:
            raise CredentialDecryptError("密文 Base64 解码失败") from exc
        if len(iv) != 12 or len(tag) != 16:
            raise CredentialDecryptError("密文参数不完整")
        try:
            return AESGCM(key).decrypt(iv, body + tag, None).decode("utf-8")
        except (InvalidTag, ValueError, UnicodeDecodeError) as exc:
            raise CredentialDecryptError("凭据解密失败（密钥不匹配或密文被篡改）") from exc
