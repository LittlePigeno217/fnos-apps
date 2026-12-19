"""115 轻量助手加密算法（p115cipher / p115pickcode 移植）。

与 crypto.js 逐字节一致：RSA 公钥模幂 + XOR 混淆、pickcode → id。
"""

from __future__ import annotations

import base64

RSA_N = int(
    "0x8686980c0f5a24c4b9d43020cd2c22703ff3f450756529058b1cf88f09b8602136477198a6e2683149659bd122c33592fdb5ad47944ad1ea4d36c6b172aad6338c3bb6ac6227502d010993ac967d1aef00f0c8e038de2e4d3bc2ec368af2e9f10a6f1eda4f7262f136420c07c331b871bf139f74f3010e3c4fe57df3afb71683",
    16,
)
RSA_E = 0x10001

RSA_KEY = bytes([0x8D, 0xA5, 0xA5, 0x8D])
RSA_RAND_KEY = bytes(16)

G_key_l = bytes([0x78, 0x06, 0xAD, 0x4C, 0x33, 0x86, 0x5D, 0x18, 0x4C, 0x01, 0x3F, 0x46])

G_kts = bytes([
    0xF0, 0xE5, 0x69, 0xAE, 0xBF, 0xDC, 0xBF, 0x8A, 0x1A, 0x45, 0xE8, 0xBE, 0x7D, 0xA6, 0x73, 0xB8,
    0xDE, 0x8F, 0xE7, 0xC4, 0x45, 0xDA, 0x86, 0xC4, 0x9B, 0x64, 0x8B, 0x14, 0x6A, 0xB4, 0xF1, 0xAA,
    0x38, 0x01, 0x35, 0x9E, 0x26, 0x69, 0x2C, 0x86, 0x00, 0x6B, 0x4F, 0xA5, 0x36, 0x34, 0x62, 0xA6,
    0x2A, 0x96, 0x68, 0x18, 0xF2, 0x4A, 0xFD, 0xBD, 0x6B, 0x97, 0x8F, 0x4D, 0x8F, 0x89, 0x13, 0xB7,
    0x6C, 0x8E, 0x93, 0xED, 0x0E, 0x0D, 0x48, 0x3E, 0xD7, 0x2F, 0x88, 0xD8, 0xFE, 0xFE, 0x7E, 0x86,
    0x50, 0x95, 0x4F, 0xD1, 0xEB, 0x83, 0x26, 0x34, 0xDB, 0x66, 0x7B, 0x9C, 0x7E, 0x9D, 0x7A, 0x81,
    0x32, 0xEA, 0xB6, 0x33, 0xDE, 0x3A, 0xA9, 0x59, 0x34, 0x66, 0x3B, 0xAA, 0xBA, 0x81, 0x60, 0x48,
    0xB9, 0xD5, 0x81, 0x9C, 0xF8, 0x6C, 0x84, 0x77, 0xFF, 0x54, 0x78, 0x26, 0x5F, 0xBE, 0xE8, 0x1E,
    0x36, 0x9F, 0x34, 0x80, 0x5C, 0x45, 0x2C, 0x9B, 0x76, 0xD5, 0x1B, 0x8F, 0xCC, 0xC3, 0xB8, 0xF5,
])


def _xor(src: bytes, key: bytes) -> bytes:
    s = bytes(src)
    k = bytes(key)
    secret = bytearray(len(s))
    i = 0
    head = len(s) & 0b11
    if head:
        for j in range(head):
            secret[j] = s[j] ^ k[j]
        i = head
    key_len = len(k)
    while i < len(s):
        take = min(key_len, len(s) - i)
        for j in range(take):
            secret[i + j] = s[i + j] ^ k[j]
        i += key_len
    return bytes(secret)


def rsa_gen_key(rand_key: bytes, sk_len: int = 4) -> bytes:
    rand_key = bytes(rand_key)
    xor_key = bytearray(sk_len)
    length = sk_len * (sk_len - 1)
    index = 0

    def g(pos: int) -> int:
        # 对齐 JS Buffer 越界读取 undefined → 位运算视作 0
        return G_kts[pos] if 0 <= pos < len(G_kts) else 0

    for i in range(sk_len):
        rv = rand_key[i] if i < len(rand_key) else 0
        x = (rv + g(index)) & 0xFF
        xor_key[i] = g(length) ^ x
        length -= sk_len
        index += sk_len
    return bytes(xor_key)


def _bigint_to_bytes(value: int, pad_len: int | None = None) -> bytes:
    if value == 0:
        out = b"\x00"
    else:
        hex_text = format(value, "x")
        if len(hex_text) % 2:
            hex_text = "0" + hex_text
        out = bytes.fromhex(hex_text)
    if pad_len is not None and len(out) < pad_len:
        out = b"\x00" * (pad_len - len(out)) + out
    return out


def rsa_encrypt_with_pubkey(data: bytes) -> bytes:
    view = bytes(data)
    out = []
    for i in range(0, len(view), 117):
        chunk = view[i:i + 117]
        pad_len = 126 - len(chunk)
        padded = b"\x00" + b"\x02" * pad_len + b"\x00" + chunk
        m = int.from_bytes(padded, "big")
        c = pow(m, RSA_E, RSA_N)
        out.append(_bigint_to_bytes(c, 128))
    return b"".join(out)


def rsa_decrypt_with_pubkey(cipher_data: bytes) -> bytes:
    view = bytes(cipher_data)
    out = []
    for i in range(0, len(view), 128):
        chunk = view[i:i + 128]
        c = int.from_bytes(chunk, "big")
        m = pow(c, RSA_E, RSA_N)
        b = _bigint_to_bytes(m)
        try:
            first_zero = b.index(0)
        except ValueError:
            first_zero = -1
        out.append(b[first_zero + 1:])
    return b"".join(out)


def rsa_encrypt(data: bytes, rand_key: bytes | None = None) -> str:
    if rand_key is None or rand_key == RSA_RAND_KEY:
        key = RSA_KEY
        rand_key = RSA_RAND_KEY
    else:
        key = rsa_gen_key(rand_key)
    tmp = _xor(bytes(data), key)[::-1]
    xor_data = bytes(rand_key) + _xor(tmp, G_key_l)
    return base64.b64encode(rsa_encrypt_with_pubkey(xor_data)).decode("ascii")


def rsa_decrypt(cipher_data: str | bytes, rand_key: bytes | None = None) -> bytes:
    if rand_key is None or rand_key == RSA_RAND_KEY:
        key = RSA_KEY
    else:
        key = rsa_gen_key(rand_key)
    raw = base64.b64decode(cipher_data)
    data = rsa_decrypt_with_pubkey(raw)
    randkey = data[:16]
    key_l = rsa_gen_key(randkey, 12)
    tmp = _xor(data[16:], key_l)[::-1]
    return _xor(tmp, key)


ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyz"


def _rev(cipher_chars: str) -> dict[str, str]:
    return {ch: ALPHABET[i] for i, ch in enumerate(cipher_chars)}


PREFIX_TO_REV = {
    "a": _rev("fuln1ytpj3smg8d5a094qh7cxkbi62zvewro"),
    "b": _rev("sk721n9a0emlfpcrzbqdw3gjh6ty5xui48vo"),
    "c": _rev("ywcz3hite6f1j0guoakvdb2ns7p8qr9ml5x4"),
    "d": _rev("rq2vl5o7wsken9u8tp4jg3zbyc6xmhifd01a"),
    "e": _rev("ljm9eqbcfhw7ktv3x1dgp5ua8y6s4znr2io0"),
    "fa": _rev("fumk0ytpj3sng8d5a194qh7cxlbi62zvewro"),
    "fb": _rev("sk732o9a1enmfpcrzbqdw4gjh6ty5xui08vl"),
    "fc": _rev("ywcz6hite9f4j3gup2kvdb5osal0qr1nm8x7"),
    "fd": _rev("on6vl0r2wpkeq9u3ts8jg7zbyc1xmhifd45a"),
    "fe": _rev("ljm0es2cfhwakqv6x4dgp8r1by9u7znt5io3"),
}


def _b36decode(text: str) -> int:
    n = 0
    for ch in str(text):
        n = n * 36 + ALPHABET.find(ch)
    return n


def pickcode_to_id(pickcode) -> int:
    s = str(pickcode or "")
    if not s:
        return 0
    if s.startswith("f"):
        prefix = s[:2]
        cipher = s[2:-4]
    else:
        prefix = s[:1]
        cipher = s[1:-4]
    table = PREFIX_TO_REV.get(prefix)
    if table is None:
        raise RuntimeError(f"未知的 pickcode 前缀: {prefix}")
    plain = "".join(table.get(ch, ch) for ch in cipher)
    return _b36decode(plain)


def to_id(pickcode) -> int:
    if isinstance(pickcode, bool):
        return int(pickcode)
    if isinstance(pickcode, (int, float)):
        return int(pickcode)
    s = str(pickcode or "")
    if not s:
        return 0
    if s[0] in "abcdef" and s[0].isalpha():
        # JS /^[a-f]/ 只匹配前六个小写字母
        return pickcode_to_id(s)
    try:
        n = float(s)
    except ValueError:
        raise RuntimeError(f"无效的 115 id: {s}")
    if n != n or n in (float("inf"), float("-inf")):
        raise RuntimeError(f"无效的 115 id: {s}")
    return int(n) if n.is_integer() else n


# 兼容 JS 命名
rsa_encrypt_alias = rsa_encrypt
rsa_decrypt_alias = rsa_decrypt
