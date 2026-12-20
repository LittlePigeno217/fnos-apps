"""
番号（AV 编号）识别与解析。

支持主流格式：
- 标准：SSIS-001、IPZZ-236、ABW-123
- 无横杠：SSIS001、IPZZ236
- FC2：FC2-5012572、FC2PPV-5012572
- 日期型：112626-001（11/26/26 第 001 部）、110626-001
- 特殊：TOKYO-HOT（n1234）、HEYZO-1234

识别策略：从标题里提取，优先匹配最长的合法番号。
"""

import re
from typing import Optional, Tuple

# 标准番号：字母前缀(2-6) + 横杠/下划线/空格 + 数字(2-5)
# 标准番号：ABC-123
#
# ⚠️ 2026-12-07 放宽尾部边界。原来用 ``\b``，遇到 ``SSIS-334_CH.HD``
#    这种「番号后面直接跟下划线后缀」的命名就匹配失败 ——
#    而 _CH / -C / .HD / -4K 恰恰是 PT 站最常见的命名习惯。
#    现在只要求数字后面**不是更多数字**（避免 SSIS-3345 被截成 SSIS-334）。
_STANDARD = re.compile(
    r"\b([A-Za-z]{2,6})[-_\s]?(\d{2,5})(?!\d)",
    re.IGNORECASE,
)

# FC2：FC2-1234567 / FC2PPV-1234567 / FC2 PPV 1234567
_FC2 = re.compile(
    r"\b(FC2)[-_\s]*(?:PPV[-_\s]*)?(\d{5,8})\b",
    re.IGNORECASE,
)

# 日期型：112626-001 / 010126_001
_DATED = re.compile(
    r"\b(\d{6})[-_](\d{3})\b",
)

# HEYZO
_HEYZO = re.compile(r"\b(HEYZO)[-_\s]*(\d{3,5})\b", re.IGNORECASE)

# 东京热 n1234
_TOKYOHOT = re.compile(r"\b(n\d{3,5})\b", re.IGNORECASE)

# 需要跳过的伪番号（分辨率、编码、常见词）
_BLACKLIST = {
    "MP4", "MKV", "AVI", "WMV", "ISO", "TS", "M2TS",
    "H264", "H265", "X264", "X265", "HEVC", "AVC", "AV1",
    "AAC", "AC3", "DTS", "FLAC", "MP3", "OPUS",
    "WEB", "DL", "WEBRIP", "BLURAY", "BDRIP", "HDTV", "DVDRIP",
    "UHD", "FHD", "HD", "SD", "HDR", "SDR", "DV", "HDR10",
    "CD1", "CD2", "CD3", "PART1", "PART2", "DISC1", "DISC2",
    "EP01", "EP02", "VOL1", "VOL2",
    "AVC", "XVID", "DIVX", "10BIT", "8BIT", "60FPS", "30FPS",
}

# 常见 AV 厂牌前缀（提高识别优先级）
_KNOWN_PREFIX = {
    "SSIS", "SSNI", "SNIS", "SONE", "SIVR", "S1",
    "IPZZ", "IPX", "IPZ", "IPTD",
    "ABW", "ABP", "ABF", "ABS",
    "MIDE", "MIDV", "MIAE", "MIAA", "MIGD",
    "JUL", "JUQ", "JUR", "JUS",
    "STARS", "STAR", "START",
    # 合集系（S1 / Moodyz / IdeaPocket 的总集篇，标题里番号常在末尾括号）
    "OFJE", "OFSD", "SSIS", "MIRD", "MIMK", "MIZD",
    "IPX", "IPZZ", "IDBD", "IESP", "IPIT",
    "PRED", "PRESTIGE",
    "MEYD", "MEY",
    "HND", "HODV",
    "DVAJ", "DV",
    "MUKD", "MUKC",
    "MIZD", "MIZE",
    "KAVR", "KAM",
    "VRKM", "VR",
    "T28", "TMA",
    "NHDTA", "NHD",
    "CLOT", "CLO",
    "AOZ", "AOA",
    "BF", "BEB",
    "CAWD", "CA",
    "DASD", "DAS",
    "EBOD", "EB",
    "FSDSS", "FSDS",
    "GAN", "GANA",
    "HBAD", "HBA",
    "IDBD", "ID",
    "JBD", "JBS",
    "KBI", "KB",
    "LULU", "LU",
    "MADM", "MAD",
    "NACR", "NAC",
    "OAE", "OA",
    "PKPD", "PKP",
    "RBD", "RB",
    "SHKD", "SHK",
    "TKI", "TK",
    "URE", "UR",
    "VEC", "VE",
    "WAAA", "WA",
    "XVSR", "XVS",
    "YMDD", "YMD",
    "ZEX", "ZE",
}


def _normalize(text: str) -> str:
    """规范化：全角转半角，去多余空格。"""
    out = []
    for ch in text:
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E:
            out.append(chr(code - 0xFEE0))
        elif code == 0x3000:
            out.append(" ")
        else:
            out.append(ch)
    return "".join(out)


def _fmt(prefix: str, num: str) -> str:
    """格式化番号：SSIS-001。"""
    prefix = prefix.upper()
    # 数字部分至少 3 位，不足补零
    if prefix == "FC2":
        return f"FC2-{num}"
    if len(num) < 3:
        num = num.zfill(3)
    return f"{prefix}-{num}"


#: 成对的包裹符号：发布组把真番号放这里
_BRACKET_PAIRS = [("[", "]"), ("【", "】"), ("〔", "〕"), ("(", ")"), ("（", "）")]


def _in_brackets(text: str, start: int, end: int) -> bool:
    """片段是否被括号包着（只看紧邻的左右，不递归嵌套）。

    ``[OFJE-506]`` → True；``Latest 12 Titles`` → False。
    """
    left = text[:start].rstrip()[-1:] if start else ""
    right = text[end:].lstrip()[:1] if end < len(text) else ""
    return any(left == op and right == cl for op, cl in _BRACKET_PAIRS)


def extract_number(title: str) -> Optional[str]:
    """
    从标题里提取番号。返回规范化番号（如 SSIS-001），识别不出返回 None。
    """
    if not title:
        return None

    text = _normalize(title)

    # 1) FC2 优先（数字长，容易误判）
    m = _FC2.search(text)
    if m:
        return _fmt("FC2", m.group(2))

    # 2) 日期型（112626-001）
    m = _DATED.search(text)
    if m:
        date_part, seq = m.group(1), m.group(2)
        # 合法性：月份 01-12，日期 01-31
        mm = int(date_part[0:2])
        dd = int(date_part[2:4])
        if 1 <= mm <= 12 and 1 <= dd <= 31:
            return f"{date_part}-{seq}"

    # 3) HEYZO
    m = _HEYZO.search(text)
    if m:
        return _fmt("HEYZO", m.group(2))

    # 4) 东京热
    m = _TOKYOHOT.search(text)
    if m:
        return m.group(1).upper()

    # 5) 标准番号：优先已知厂牌
    candidates = []
    for m in _STANDARD.finditer(text):
        prefix, num = m.group(1).upper(), m.group(2)
        if prefix in _BLACKLIST:
            continue
        # 纯数字前缀跳过
        if prefix.isdigit():
            continue
        # 数字过短容易误判
        if len(num) < 2:
            continue
        known = prefix in _KNOWN_PREFIX
        # 番号是否被方括号/书名号包着 —— 发布组放真番号的固定位置
        start, end = m.start(), m.end()
        bracketed = _in_brackets(text, start, end)
        candidates.append((known, len(prefix), prefix, num, start, bracketed))

    if not candidates:
        return None

    # 排序：括号内 > 已知厂牌 > 出现位置靠前 > 前缀更长
    #
    # ⚠️ 2026-12-07 补「括号内优先」。实测 OFJE-714 的 BT 种子标题：
    #    "Nagi Hikaru - Kcup Grade Up ... Latest 12 Titles 12 Hours BEST
    #     [OFJE-506] (S1 NO.1 STYLE) [cen] [2025 г., straight, big tits...]"
    #    → 旧逻辑先命中正文里的 "Latest 12"（LATEST-012，位置更靠前），
    #      [OFJE-506] 被漏掉。番号错 = 聚合错 = 详情错 = 下载错整条链。
    #
    #    AV 发布组的惯例是**真番号写在方括号里**（[SSIS-334] / 【OFJE-506】），
    #    正文里的英文+数字多半是标题描述（"12 Titles" / "45 Scenes"）。
    #
    # ⚠️ 2026-12-06 修正顺序。原先是「已知厂牌 > 前缀长 > 位置」，
    #    结果 `SMBD-05 S Model 05` 里后半段的 `Model 05` 因为前缀更长（5 > 4）
    #    压过开头的真番号 `SMBD-05`，识别成 `MODEL-005` —— 番号错了，
    #    聚合、封面、详情全都跟着错。
    #
    #    AV 标题的惯例是**番号在最前面**，后面才是标题正文/活动名/尺度描述，
    #    所以位置权重必须高于前缀长度。
    candidates.sort(key=lambda x: (not x[5], not x[0], x[4], -x[1]))
    _, _, prefix, num, _, _ = candidates[0]
    return _fmt(prefix, num)


def parse_title(title: str) -> dict:
    """
    解析标题，提取结构化信息。

    返回：
        number      番号
        resolution  分辨率（1080p/720p/4K）
        has_sub     是否有中文字幕
        is_uncensored  是否无码
        is_ai       AI 破解
        raw         原始标题
    """
    t = _normalize(title or "")
    low = t.lower()

    resolution = ""
    if re.search(r"\b(4k|2160p|uhd)\b", low):
        resolution = "4k"
    elif re.search(r"\b1080p?\b", low):
        resolution = "1080p"
    elif re.search(r"\b720p?\b", low):
        resolution = "720p"
    elif re.search(r"\b480p?\b", low):
        resolution = "480p"

    has_sub = bool(
        re.search(r"中字|中文字幕|字幕|chinese.?sub|\bcsub\b|\bchs\b|\bcht\b|色花堂|字幕組|字幕组", low)
    )

    is_uncensored = bool(
        re.search(r"无码|無碼|uncensored|\bumr\b|破解|leak|流出|fc2|無修正", low)
    )

    is_ai = bool(re.search(r"ai.?破解|ai.?去码|ai.?無碼|ai enhanced|topaz", low))

    return {
        "number": extract_number(t),
        "resolution": resolution,
        "has_sub": has_sub,
        "is_uncensored": is_uncensored,
        "is_ai": is_ai,
        "raw": title,
    }


# M-Team standard 字段映射（实测）
MTEAM_STANDARD = {"1": "1080p", "3": "720p", "6": "4k"}
# M-Team videoCodec 映射
MTEAM_VIDEO_CODEC = {"1": "H264", "16": "H265"}


def enrich_from_site_row(row: dict) -> dict:
    """
    用站点返回的原始字段补全标题里没有的信息。

    M-Team 的 standard/videoCodec 是数字枚举，标题里通常不写分辨率。
    Rousi 没有这些字段，靠标题。

    注意：M-Team 的 standard 可能为 0（未标注），此时必须回退到标题解析，
    否则会把 4K/1080p 的种子误判成「分辨率未知」而排到后面。
    """
    raw = row.get("raw") or {}
    parsed = parse_title(row.get("title") or "")

    # 描述/副标题兜底：Rousi 把中字、破解、无码等写在 subtitle（映射进 description），
    # 标题里往往只有日文原名；M-Team 的 smallDescr 同理。
    desc = str(row.get("description") or raw.get("smallDescr") or raw.get("subtitle") or "")
    if desc:
        desc_parsed = parse_title(desc)
        for flag in ("has_sub", "is_uncensored", "is_ai"):
            if desc_parsed.get(flag):
                parsed[flag] = True
        if not parsed["resolution"] and desc_parsed.get("resolution"):
            parsed["resolution"] = desc_parsed["resolution"]

    title_res = parsed["resolution"]      # 标题解析出来的

    # 分辨率：站点字段优先，但字段无效时用标题的
    std = raw.get("standard")
    site_res = ""
    if std is not None:
        site_res = MTEAM_STANDARD.get(str(std), "")

    # 取更可信的那个：站点有效值 > 标题解析 > 体积推断
    if site_res:
        parsed["resolution"] = site_res
    elif title_res:
        parsed["resolution"] = title_res       # 关键修复：回退标题
    else:
        # 体积推断兜底：AV 单部时长通常 2-3 小时
        gb = (row.get("size") or 0) / 1024 / 1024 / 1024
        if gb >= 12:
            parsed["resolution"] = "4k"
        elif gb >= 4:
            parsed["resolution"] = "1080p"
        elif gb >= 1.5:
            parsed["resolution"] = "720p"
        else:
            parsed["resolution"] = ""
        if parsed["resolution"]:
            parsed["res_inferred"] = True

    # 编码
    codec = raw.get("videoCodec")
    parsed["video_codec"] = MTEAM_VIDEO_CODEC.get(str(codec), "") if codec is not None else ""

    # 中字：M-Team 有 hasChineseSubtitle 和 labelsNew
    if not parsed["has_sub"]:
        if raw.get("hasChineseSubtitle"):
            parsed["has_sub"] = True
        else:
            labels = raw.get("labelsNew") or []
            if isinstance(labels, list) and any("中字" in str(x) or "字幕" in str(x) for x in labels):
                parsed["has_sub"] = True

    # 文件数
    parsed["num_files"] = int(raw.get("numfiles") or 0)

    # 演员（M-Team dmmInfo.actressList）
    dmm = raw.get("dmmInfo") or {}
    if isinstance(dmm, dict):
        actresses = dmm.get("actressList") or []
        parsed["actresses"] = [str(a).strip() for a in actresses if str(a).strip()]
        parsed["director"] = str(dmm.get("director") or "")
    else:
        parsed["actresses"] = []
        parsed["director"] = ""

    # 封面
    images = raw.get("imageList") or []
    parsed["cover"] = str(images[0]) if isinstance(images, list) and images else ""

    return parsed


def normalize_key(number: str) -> str:
    """把番号规范化成统一的 key（用于去重比对）。"""
    if not number:
        return ""
    return re.sub(r"[^A-Z0-9]", "", number.upper())


def same_number(a: str, b: str) -> bool:
    """判断两个番号是否同一部。"""
    ka, kb = normalize_key(a), normalize_key(b)
    return bool(ka) and ka == kb
