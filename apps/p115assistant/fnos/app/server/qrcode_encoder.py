"""QR Code 编码器（由 qrcode-encoder.js 1:1 移植，纯标准库零依赖）。

只处理 byte 模式、ECC LEVEL M，版本自动选择（最小能装下数据的版本）。
输出：2D 矩阵（0=白, 1=黑, 其他=保留/格式位随 spec）。

参考 ISO/IEC 18004:2015。
"""

from __future__ import annotations

import math
from typing import Any

# ── GF(256) 基础 ──────────────────────────────────────────
gf256_exp = [0] * 512
gf256_log = [0] * 256
_v = 1
for _i in range(255):
    gf256_exp[_i] = _v
    gf256_log[_v] = _i
    _v = (_v << 1) ^ (0x11D if (_v & 0x80) else 0)
    _v &= 0xFF
gf256_exp[255] = gf256_exp[0]
for _i in range(256, 512):
    gf256_exp[_i] = gf256_exp[_i - 255]


def gf_mul(a: int, b: int) -> int:
    return 0 if a == 0 or b == 0 else gf256_exp[gf256_log[a] + gf256_log[b]]


def gf_poly_mul(p: list[int], q: list[int]) -> list[int]:
    r = [0] * (len(p) + len(q) - 1)
    for i in range(len(p)):
        for j in range(len(q)):
            r[i + j] ^= gf_mul(p[i], q[j])
    return r


def gf_poly_eval(p: list[int], x: int) -> int:
    y = 0
    for i in range(len(p)):
        y = gf_mul(y, x) ^ p[i]
    return y


# ── Reed-Solomon 生成多项式 ──────────────────────────────
# ECC codewords 对应各版本每块
ECC_PER_BLOCK_M = {1: [10, 16, 26, 18, 24, 16, 18, 16, 22, 22, 26, 30, 22, 22, 24, 24, 28, 28, 26, 26, 26, 26, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28, 28]}
BLOCK_COUNT_M = {1: [1, 1, 1, 2, 2, 4, 4, 4, 5, 5, 5, 6, 6, 7, 8, 8, 9, 9, 10, 12, 12, 12, 13, 14, 15, 16, 17, 18, 19, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31, 32, 33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47, 48, 49]}
DATA_COUNT_M = {1: [16, 28, 44, 64, 86, 108, 124, 154, 180, 198, 224, 250, 262, 306, 374, 438, 516, 588, 650, 708, 774, 876, 966, 1050, 1156, 1244, 1372, 1462, 1536, 1684, 1780, 1912, 2052, 2166, 2294, 2438, 2576, 2718, 2856, 2986, 3136, 3282, 3408, 3550, 3688, 3828, 3966, 4110, 4246, 4386, 4524, 4668, 4822, 4946, 5088, 5236, 5352, 5502, 5648, 5780]}


def rs_generator_poly(degree: int) -> list[int]:
    g = [1]
    for i in range(degree):
        g = gf_poly_mul(g, [1, gf256_exp[i]])
    return g


def rs_encode(data: list[int], eccCount: int) -> list[int]:
    gen = rs_generator_poly(eccCount)
    padded = list(data) + [0] * eccCount
    for i in range(len(data)):
        if padded[i] == 0:
            continue
        coef = padded[i]
        for j in range(len(gen)):
            padded[i + j] ^= gf_mul(gen[j], coef)
    return padded[len(data):]


# ── 版本表（字节模式, ECC M）────────────────────────────
# [version, data_bytes, ecc_per_block, num_blocks, matrix_size]
def buildVersionTable() -> list[dict]:
    t = []
    ecc_table = ECC_PER_BLOCK_M[1]
    blk_table = BLOCK_COUNT_M[1]
    dat_table = DATA_COUNT_M[1]
    for v in range(1, 41):
        i = v - 1
        t.append({
            "version": v,
            "dataBytes": dat_table[i],
            "eccCount": ecc_table[i],
            "blocks": blk_table[i],
            "size": v * 4 + 17,
        })
    return t


VERSION_TABLE = buildVersionTable()


def select_version(dataLen: int) -> dict | None:
    for v in VERSION_TABLE:
        if dataLen <= v["dataBytes"]:
            return v
    return None


# ── 格式信息（ECC M + 各掩码的 15bit BCH 值）─────────
FORMAT_M = [0x5C37, 0x5C12, 0x5C6B, 0x5C1E, 0x5D3F, 0x5D5A, 0x5D23, 0x5D56]


def precompute_format(mask: int) -> int:
    return FORMAT_M[mask]


def _utf16_code_units(text: str) -> list[int]:
    try:
        raw = text.encode("utf-16-le", errors="surrogatepass")
    except Exception:
        raw = str(text).encode("utf-16-le", errors="replace")
    return [raw[i] | (raw[i + 1] << 8) for i in range(0, len(raw), 2)]


# ── 数据编码（字节模式）────────────────────────────────
def encode_bytes(data: Any, version: dict) -> list[int]:
    text = str(data)
    units = _utf16_code_units(text)
    mode = 0x4  # byte mode indicator: 0100
    charCount = len(units)
    # JS 原实现写的是 `version <= 9 ? 8 : 16`，而 version 是表对象，
    # 对象与数字比较恒为 false，因此实际始终使用 16 位字符计数。1:1 保持该行为。
    charCountBits = 16
    bitBuf: list[int] = []
    # mode
    for b in range(3, -1, -1):
        bitBuf.append((mode >> b) & 1)
    # char count
    for b in range(charCountBits - 1, -1, -1):
        bitBuf.append((charCount >> b) & 1)
    # data bytes（与 JS charCodeAt & 位操作一致：取 UTF-16 码元低 8 位）
    for cu in units:
        for b in range(7, -1, -1):
            bitBuf.append((cu >> b) & 1)
    # terminator
    i = 0
    while i < 4 and len(bitBuf) < version["dataBytes"] * 8:
        bitBuf.append(0)
        i += 1
    # padding to byte boundary
    while len(bitBuf) % 8 != 0:
        bitBuf.append(0)
    # padding bytes (EC-11 的 11101100 00010001 交替)
    padBytes = [0xEC, 0x11]
    pi = 0
    while len(bitBuf) < version["dataBytes"] * 8:
        pb = padBytes[pi % 2]
        pi += 1
        for b in range(7, -1, -1):
            bitBuf.append((pb >> b) & 1)
    # 转 byte array
    bytes_count = version["dataBytes"]
    out = [0] * bytes_count
    for i in range(bytes_count):
        v = 0
        base = i * 8
        for j in range(8):
            v = (v << 1) | (bitBuf[base + j] if base + j < len(bitBuf) else 0)
        out[i] = v & 0xFF
    return out


# ── 模块放置 ──────────────────────────────────────────
# 版本信息查找表（18bit BCH 值，用于版本 >= 7）
VERSION_INFO: dict[int, int] = {}
for _ver in range(7, 41):
    _d = _ver << 12
    _g = (1 << 12) | (0x0F69 << 1)
    while _g:
        if _d & (1 << 17):
            _d ^= _g
        _d <<= 1
        _g >>= 1
    VERSION_INFO[_ver] = (_ver << 12) | ((_d >> 1) & 0xFFF)


# 取模坐标序列（数据区域放置路径）
def get_data_sequence(version: dict) -> tuple[list[tuple[int, int]], list[int]]:
    size = version["size"]
    seq: list[tuple[int, int]] = []
    visited = [0] * (size * size)
    row = size - 1
    col = size - 1
    direction = -1  # -1=向上, 1=向下
    while col >= 0:
        if col == 6:
            col = 5
            continue
        for step in range(2):
            c = col - step
            if c < 0:
                break
            if not visited[row * size + c]:
                seq.append((row, c))
                visited[row * size + c] = 1
        row += direction
        if row < 0 or row >= size:
            direction = -direction
            row += direction
            col -= 2
    return seq, visited


# 检查该坐标是否属于功能图形
def is_functional(r: int, c: int, size: int, version: int) -> bool:
    # 定位图案（左上、右上、左下）
    if r < 9 and c < 9:
        return True
    if r < 9 and c >= size - 8:
        return True
    if r >= size - 8 and c < 9:
        return True
    # 时序图案
    if r == 6 or c == 6:
        return True
    # 格式信息区域
    if r < 9 and (c == 8 or c == size - 9):
        return True
    if c < 9 and (r == 8 or r == size - 9):
        return True
    # 版本信息（版本 >= 7）
    if version >= 7:
        if size - 11 <= r <= size - 9 and c <= 5:
            return True
        if r <= 5 and size - 11 <= c <= size - 9:
            return True
    return False


def place_modules(matrix: list[list[int]], dataCodewords: list[int], eccCodewords: list[int], version: dict) -> None:
    size = len(matrix)
    seq, _visited = get_data_sequence(version)
    bits: list[int] = []
    total = list(dataCodewords) + list(eccCodewords)
    for byte in total:
        for b in range(7, -1, -1):
            bits.append((byte >> b) & 1)
    bi = 0
    for r, c in seq:
        if bi >= len(bits):
            break
        if not is_functional(r, c, size, version["version"]):
            matrix[r][c] = bits[bi]
            bi += 1


def apply_mask(matrix: list[list[int]], mask: int) -> None:
    size = len(matrix)
    for r in range(size):
        for c in range(size):
            if is_functional(r, c, size, 1):
                continue
            if matrix[r][c] != 0 and matrix[r][c] != 1:
                continue
            cond = False
            rc = r * c
            if mask == 0:
                cond = (r + c) % 2 == 0
            elif mask == 1:
                cond = r % 2 == 0
            elif mask == 2:
                cond = c % 3 == 0
            elif mask == 3:
                cond = (r + c) % 3 == 0
            elif mask == 4:
                cond = math.floor(r / 2 + c / 3) % 2 == 0
            elif mask == 5:
                cond = (rc % 2) + (rc % 3) == 0
            elif mask == 6:
                cond = ((rc % 2) + (rc % 3)) % 2 == 0
            elif mask == 7:
                cond = ((rc % 3) + (r + c) % 2) % 2 == 0
            if cond:
                matrix[r][c] ^= 1


def place_functional(matrix: list[list[int]], version: dict) -> None:
    size = len(matrix)
    for r in range(size):
        for c in range(size):
            matrix[r][c] = 0

    # 左上 finder
    for r in range(7):
        for c in range(7):
            isRing = r == 0 or r == 6 or c == 0 or c == 6
            isCore = 2 <= r <= 4 and 2 <= c <= 4
            matrix[r][c] = 1 if (isRing or isCore) else 0
    # 右上 finder
    for r in range(7):
        for c in range(7):
            cc = size - 8 + c
            isRing = r == 0 or r == 6 or c == 0 or c == 6
            isCore = 2 <= r <= 4 and 2 <= c <= 4
            matrix[r][cc] = 1 if (isRing or isCore) else 0
    # 左下 finder
    for r in range(7):
        for c in range(7):
            rr = size - 8 + r
            isRing = r == 0 or r == 6 or c == 0 or c == 6
            isCore = 2 <= r <= 4 and 2 <= c <= 4
            matrix[rr][c] = 1 if (isRing or isCore) else 0

    # 分隔符：白色（0）
    for i in range(8):
        if i + 7 < size:
            matrix[i][7] = 0
        if i + 7 < size:
            matrix[7][i] = 0
        # 右上
        if i + size - 8 < size:
            matrix[i][size - 8] = 0
        if i + 7 < size:
            matrix[7][size - 1 - i] = 0
        # 左下
        if i + 7 < size:
            matrix[size - 8][i] = 0
        if i + 7 < size:
            matrix[size - 1 - i][7] = 0

    # 时序图案
    for i in range(size):
        if i > 7 and i < size - 8:
            matrix[6][i] = 1 if i % 2 == 0 else 0
            matrix[i][6] = 1 if i % 2 == 0 else 0

    # 暗模块
    matrix[size - 8][8] = 1

    # 版本信息区域
    if version["version"] >= 7:
        vi = VERSION_INFO.get(version["version"])
        if vi is not None:
            for i in range(18):
                b = (vi >> (17 - i)) & 1
                r1 = i // 3
                c1 = i % 3 + size - 11
                r2 = i % 3
                c2 = i // 3 + size - 11
                if r1 < size and c1 < size:
                    matrix[r1][c1] = b
                if r2 < size and c2 < size:
                    matrix[r2][c2] = b


def place_format(matrix: list[list[int]], formatBits: int) -> None:
    size = len(matrix)
    positions = [
        [0, 8], [1, 8], [2, 8], [3, 8], [4, 8], [5, 8], [7, 8],
        [8, 8], [8, 7], [8, 5], [8, 4], [8, 3], [8, 2], [8, 1], [8, 0],
        # 左下
        [8, size - 1 - 7], [8, size - 1 - 6], [8, size - 1 - 5], [8, size - 1 - 4],
        [8, size - 1 - 3], [8, size - 1 - 2], [8, size - 1 - 1],
        [8, size - 8], [7, size - 8], [5, size - 8], [4, size - 8],
        [3, size - 8], [2, size - 8], [1, size - 8], [0, size - 8],
    ]
    for i in range(15):
        b = (formatBits >> (14 - i)) & 1
        if i < len(positions):
            r, c = positions[i]
            if r < size and c < size:
                matrix[r][c] = b
    extra = [
        [size - 1, 8], [size - 2, 8], [size - 3, 8], [size - 4, 8],
        [size - 5, 8], [size - 6, 8], [size - 7, 8],
        [size - 8, 8], [12, 11], [12, 12], [12, 13], [12, 14], [12, 15],
    ]
    i = 14
    while i >= 0 and (15 - i - 1) < len(extra):
        b = (formatBits >> i) & 1
        r, c = extra[14 - i]
        if r < size and c < size:
            matrix[r][c] = b
        i -= 1


# ── 惩罚评分 ──────────────────────────────────────────
def penalty_score(matrix: list[list[int]]) -> float:
    size = len(matrix)
    score = 0
    # N1: 连续相同模块 ≥5
    for r in range(size):
        run = 1
        for c in range(1, size):
            if matrix[r][c] == matrix[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(size):
        run = 1
        for r in range(1, size):
            if matrix[r][c] == matrix[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    # N2: 2x2 色块
    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] and v == matrix[r + 1][c] and v == matrix[r + 1][c + 1]:
                score += 3
    # N3: 1011101 或 0100010 图案
    for r in range(size):
        for c in range(size - 6):
            pat = (
                (matrix[r][c] << 6)
                | (matrix[r][c + 1] << 5)
                | (matrix[r][c + 2] << 4)
                | (matrix[r][c + 3] << 3)
                | (matrix[r][c + 4] << 2)
                | (matrix[r][c + 5] << 1)
                | matrix[r][c + 6]
            )
            if pat == 0b1011101 or pat == 0b0100010:
                score += 40
    for c in range(size):
        for r in range(size - 6):
            pat = (
                (matrix[r][c] << 6)
                | (matrix[r + 1][c] << 5)
                | (matrix[r + 2][c] << 4)
                | (matrix[r + 3][c] << 3)
                | (matrix[r + 4][c] << 2)
                | (matrix[r + 5][c] << 1)
                | matrix[r + 6][c]
            )
            if pat == 0b1011101 or pat == 0b0100010:
                score += 40
    # N4: 黑白比例
    black = 0
    for r in range(size):
        for c in range(size):
            if matrix[r][c]:
                black += 1
    pct = math.floor(100 * black / (size * size) + 0.5)  # JS Math.round
    n4 = (pct // 5) * 5
    score += abs(n4 - 50) // 5 * 10
    return score


# ── 主入口 ──────────────────────────────────────────
def encode(text: Any) -> dict:
    # 1. 选版本
    text = "" if text is None else str(text)
    data = text.encode("utf-8")
    version = select_version(len(data))
    if not version:
        raise ValueError(f"数据过长（{len(data)} 字节），超过 QR 最大容量")

    # 2. 编码数据
    dataCodewords = encode_bytes(text, version)

    # 3. RS 纠错编码
    eccCodewords = rs_encode(dataCodewords, version["eccCount"])

    # 4. 尝试 8 种掩码选最优
    bestMatrix = None
    bestScore = float("inf")
    for mask in range(8):
        size = version["size"]
        matrix = [[0] * size for _ in range(size)]
        place_functional(matrix, version)
        place_modules(matrix, dataCodewords, eccCodewords, version)
        apply_mask(matrix, mask)
        place_format(matrix, FORMAT_M[mask])
        score = penalty_score(matrix)
        if score < bestScore:
            bestScore = score
            bestMatrix = [row[:] for row in matrix]

    return {
        "version": version["version"],
        "size": version["size"],
        "matrix": bestMatrix,
        "score": bestScore,
        "dataBytes": len(dataCodewords),
    }


__all__ = ["encode", "VERSION_TABLE", "FORMAT_M"]
