"""
刮削（scrape）核心：番号识别 → 多源取数 → NFO 生成 → 归档落盘。

⚠️ 2026-12-09 从 seaside111/jav-search 移植
------------------------------------------------------------
原项目 `library.py` 有 237KB，跟它的任务系统、Emby 同步、状态管理深度耦合。
这里只搬**真正需要的部分**，重新组织成 Teaching 的结构：

    scrapers/            多源取数（11 个源，原样移植）
    services/scrape.py   本文件 —— 编排 + NFO + 归档

有意简化掉的（原项目有，这里不做）：
    · inode 索引去重（改用「番号+大小」简单判重）
    · 分段视频修复（_heal_archived_parts）
    · 旧归档缺图补抓（_discover_legacy_archive_artwork）
    · Emby 演员头像同步
    · 硬链接（统一用「移动」，失败退化为复制）

保留的关键设计：
    · NFO 字段布局与 Emby/Kodi 兼容（照抄原项目 _build_nfo）
    · 归档布局 `归档目录/YYYYMM/番号/`
    · 图片统一命名 poster.jpg / fanart.jpg
    · 静置判定（文件一段时间没写入才算下载完成）
    · 失败时保留源文件，不删
"""

from __future__ import annotations
from ..core.site_budget import Priority, current_priority
from ..clients.javdb import _background_priority

import logging
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from xml.dom import minidom
import xml.etree.ElementTree as ET

logger = logging.getLogger(__name__)

#: 归档目录里图片的统一文件名（不带番号，Emby 认这个）
POSTER_NAME = "poster.jpg"
FANART_NAME = "fanart.jpg"

#: 视频扩展名
VIDEO_EXTS = {
    ".mp4", ".mkv", ".avi", ".wmv", ".mov", ".m4v", ".ts", ".rmvb", ".flv",
}


# ======================================================================
# 配置
# ======================================================================

def default_conf() -> Dict[str, Any]:
    """刮削配置默认值（前端设置页读这个渲染表单）。"""
    return {
        "enabled": False,
        "archive": False,
        # 归档落盘方式：hardlink / copy / move
        #
        # ⚠️ 2026-12-09 新增。默认 hardlink 的原因：
        #   qB 做种依赖「下载目录里那个文件还在」。用 move 把文件挪到归档目录后，
        #   种子会立刻报「文件丢失」，做种中断、分享率掉。
        #   硬链接能让同一份数据同时出现在下载目录和归档目录，
        #   删掉下载目录那个引用，归档里的还在（inode 引用计数），做种也不受影响。
        #
        #   hardlink 只在同一文件系统内有效；跨盘会自动降级成 copy（见 _place_file）。
        "archive_mode": "hardlink",
        # 默认指向本机真实路径（容器内），用户在设置页可改
        "download_dir": "/媒体库/小电影",
        "archive_dir": "/媒体库/小电影归档",
        # ⚠️ 2026-12-11 新增：刮削文件独立输出目录
        # ------------------------------------------------------------
        # 用途：配合 STRM 场景。飞牛影视/Emby 扫到新 .strm 时会立即入库并
        # 尝试生成封面缩略图；如果此时 poster.jpg 还没落盘，就标记「无封面」
        # 且不会自动回补（实测 19/20 条目踩过这个坑，只能删库重建）。
        #
        # 解决方式：让刮削产物（poster/fanart/nfo/actors）**额外**再写一份到
        # 这个目录，路径结构与 archive_dir 完全一致。STRM 生成器从这个目录
        # 复制侧车文件，或直接把它作为 STRM 的输出根 —— 因为刮削先于 STRM，
        # 侧车一定已经就位。
        #
        # 留空 = 关闭（只写 archive_dir，行为和以前完全一样）。
        "sidecar_dir": "",
        # ⚠️ 2026-12-10 改为「跟踪项目推送的下载任务」后的配置
        #   interval  轮询间隔（秒）。每轮先同步 qB 状态，再处理完成的台账任务。
        #
        # 不再需要 categories —— 数据源是 downloads 台账（项目推送过的任务），
        # 手动加进 qB 的种子天然不在表里，不会被刮。
        "interval": 60,
        # 归档命名：保留 5 个旧值（code / code_title / code_actor /
        # code_title_actor / actor）保证老配置归档目录名不变；
        # 新增 template = 自定义模板，用 naming_template 同时决定文件夹名与视频文件名。
        "folder_naming": "code_title",
        "naming_template": "{code} {title}",
        "folder_title_zh": True,
        "folder_actor_mode": "first",
        "translate": True,
        "sources": ["javbus", "javdb", "avsox", "avmoo"],
        "proxy": "",
        "javdb_fs_url": "",
        "fc2_fs_url": "",
        "fs_use_proxy": True,
        "missav_enabled": False,
        "missav_base": "",
        "keep_on_fail": True,
        # 演员头像外链前缀（可选）：留空时 NFO 写相对路径 actors/<演员名>.jpg；
        # 填了（如 http://NAS:端口/app/teaching）则写 <前缀>/api/actor-img?path=... URL。
        "actor_thumb_base": "",
    }


def get_conf() -> Dict[str, Any]:
    """读配置，缺失字段用默认值补齐。"""
    from ..runtime import db

    base = default_conf()
    try:
        saved = db.kv_get("scrape_conf", {}) or {}
    except Exception:
        saved = {}
    if isinstance(saved, dict):
        base.update({k: v for k, v in saved.items() if k in base})
    return base


#: 布尔字段：前端可能传 "true"/"false" 字符串、0/1、或 null。
#: ⚠️ 2026-12-10 必须归一化。踩过的坑：直接存字符串 "false" 后，
#: 前端 `!!"false"` 求值为 true，开关再也关不掉。
_BOOL_FIELDS = {
    "enabled", "archive", "folder_title_zh", "translate",
    "fs_use_proxy", "missav_enabled", "keep_on_fail",
}

#: 整数字段
_INT_FIELDS = {"interval"}

#: 归档命名模式（前 5 个为旧版固定方案，template 为新增自定义模板）
_FOLDER_NAMING_MODES = (
    "code", "code_title", "code_actor", "code_title_actor", "actor", "template",
)


def _to_bool(v: Any, default: bool = False) -> bool:
    """把各种「像布尔」的值归一成真正的 bool。"""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return v != 0
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on", "y"):
            return True
        if s in ("0", "false", "no", "off", "n", ""):
            return False
    return default


def _to_int(v: Any, default: int, lo: int = 0, hi: int = 86400) -> int:
    """把值归一成 int 并夹到区间内。"""
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def save_conf(conf: Dict[str, Any]) -> Dict[str, Any]:
    """
    保存配置（只认已知键，防止前端塞垃圾）。

    ⚠️ 2026-12-10 加类型归一化
    ------------------------------------------------------------
    之前直接 `clean[k] = conf[k]`，前端传什么就存什么。
    实测把 enabled 存成字符串 "true"/"false" 后，前端 `!!` 求值恒为 true，
    开关再也关不掉。现在布尔/整数都强制转成正确类型。
    """
    from ..runtime import db

    base = default_conf()
    clean: Dict[str, Any] = {}
    for k, dv in base.items():
        v = conf.get(k, dv)
        if k in _BOOL_FIELDS:
            clean[k] = _to_bool(v, bool(dv))
        elif k in _INT_FIELDS:
            clean[k] = _to_int(v, int(dv), lo=10, hi=86400)
        elif k == "archive_mode":
            # 只允许三个合法值，其余回落 hardlink（最安全的默认）
            s = str(v or "").strip().lower()
            clean[k] = s if s in ("hardlink", "copy", "move") else "hardlink"
        elif k == "folder_naming":
            # 旧版 5 个值原样保留；新值 template 才走自定义模板，其余回落默认
            s = str(v or "").strip()
            clean[k] = s if s in _FOLDER_NAMING_MODES else "code_title"
        elif k == "folder_actor_mode":
            s = str(v or "").strip().lower()
            clean[k] = "all" if s == "all" else "first"
        elif k == "naming_template":
            # 模板最长 200 字符，空串回落默认模板
            s = str(v or "").strip()
            clean[k] = (s[:200] or str(dv))
        elif k == "sources":
            # 必须是字符串列表，去空去重
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            if isinstance(v, (list, tuple)):
                seen, out = set(), []
                for x in v:
                    s = str(x).strip()
                    if s and s not in seen:
                        seen.add(s)
                        out.append(s)
                clean[k] = out or list(dv or [])
            else:
                clean[k] = list(dv or [])
        elif isinstance(dv, str):
            clean[k] = "" if v is None else str(v)
        else:
            clean[k] = v if v is not None else dv

    db.kv_set("scrape_conf", clean)
    return clean


# ======================================================================
# NFO 生成（照抄 jav-search 的 _build_nfo，字段布局保持一致）
# ======================================================================

def _parse_rating(score: str) -> str:
    if not score:
        return ""
    nums = re.findall(r"\d+\.?\d*", str(score))
    return nums[0] if nums else ""


def _parse_runtime(duration: str) -> str:
    """
    从「117分鐘」这类文本里提取分钟数。

    ⚠️ 2026-12-09 javbus 返回的时长是「117分鐘」/「182分鐘」，
    直接塞进 NFO 会变成「<runtime>117分鐘</runtime>」—— Emby 解析失败。
    必须只取数字。
    """
    if not duration:
        return ""
    nums = re.findall(r"\d+", str(duration))
    return nums[0] if nums else ""


def build_nfo(
    movie: Dict[str, Any],
    title_zh: str = "",
    plot_zh: str = "",
    hard_subtitle: bool = False,
    local_actors: Optional[Set[str]] = None,
    actor_thumb_base: str = "",
    actor_rel_dir: str = "",
) -> str:
    """
    生成 Emby/Kodi 标准 movie.nfo。

    字段布局照抄 jav-search 的 `_build_nfo`（已验证 Emby 能正确识别）：
        title           中文标题（含番号前缀）
        originaltitle   日文原名
        sorttitle       番号（排序用）
        plot/outline    中文简介
        ratings/rating  评分（javdb 10 分制）
        year/premiered  发行日期
        runtime         时长（分钟）
        studio/label/director
        uniqueid        番号（type="num"，default）
        set             系列
        genre/tag       标签
        actor           演员（name/thumb/role/order）

    ⚠️ 2026-12-13 关于 <actor><thumb>（用户反馈「番号封面不是都在本地么，为啥还去找」）
    ----------------------------------------------------------------------------
    原来这里无条件把 `actor["avatar"]`（javbus 外链）写进 <thumb>。后果：

      1. Emby/Jellyfin **根本不看 <thumb>** —— 它按 <actor><name> 去
         影片目录/actors/<演员名>.jpg 找同名图片（见 _save_actor_images 注释）。
         所以这个 <thumb> 对 Emby 毫无作用。

      2. 但飞牛影视（fnOS trim.media）会拿 <thumb> 当下载源，逐条去拉。
         javbus 在本地网络不通 → 每个头像等超时 + 重试 3 次 →
         实测 12-13 当天 1224 条 javbus 请求全失败，把刮削/入库拖慢。

    所以改成：**只有头像确实下载到本地了才写 <thumb>，且写本地相对路径；
    没下到的干脆不写这个标签**（Emby 反正不看，飞牛也不会白跑一趟）。

    若用户在刮削设置里填了「演员头像外链前缀」，则改写成指向本应用
    /api/actor-img 的 http(s) 地址（给只认网址头像的媒体服务器用）。

    :param local_actors: 已成功落盘的演员名集合（_save_actor_images 的产物）。
                         为空/None 表示一个都没下到 → 不写任何 <thumb>。
    :param actor_thumb_base: 外链前缀（如 http://NAS:端口/app/teaching），空则写相对路径。
    :param actor_rel_dir: 影片目录相对归档根的路径，用于拼接外链 path 参数。
    """
    root = ET.Element("movie")

    def add(tag: str, text: str) -> None:
        if text:
            el = ET.SubElement(root, tag)
            el.text = str(text)

    code = str(movie.get("code") or "")
    add("title", title_zh or movie.get("title", ""))
    add("originaltitle", movie.get("title", ""))
    add("sorttitle", code)
    add("plot", plot_zh or movie.get("description", ""))
    add("outline", plot_zh or movie.get("description", ""))

    rating = _parse_rating(movie.get("score", ""))
    if rating:
        ratings = ET.SubElement(root, "ratings")
        r = ET.SubElement(ratings, "rating", name="javdb", max="10", default="true")
        ET.SubElement(r, "value").text = rating
        ET.SubElement(r, "votes").text = "0"
        add("rating", rating)

    release_date = str(movie.get("release_date") or "")
    if release_date:
        year = release_date[:4] if len(release_date) >= 4 else ""
        add("year", year)
        add("premiered", release_date)
        add("releasedate", release_date)

    add("runtime", _parse_runtime(movie.get("duration", "")))
    add("studio", movie.get("studio", ""))
    add("label", movie.get("label", ""))
    add("director", movie.get("director", ""))

    if code:
        uid = ET.SubElement(root, "uniqueid", type="num", default="true")
        uid.text = code

    series = str(movie.get("series") or "")
    if series:
        s = ET.SubElement(root, "set")
        ET.SubElement(s, "name").text = series
        ET.SubElement(s, "overview").text = ""

    for tag in (movie.get("tags") or [])[:12]:
        add("genre", tag)
        add("tag", tag)
    if hard_subtitle:
        add("tag", "硬字幕")

    thumb_base = str(actor_thumb_base or "").strip().rstrip("/")
    rel_dir = str(actor_rel_dir or "").strip().strip("/")
    for actor in movie.get("actors") or []:
        name = actor.get("name", "")
        if not name:
            continue
        a_el = ET.SubElement(root, "actor")
        ET.SubElement(a_el, "name").text = name
        # <thumb>：只在头像真落了盘时才写（见函数 docstring）
        if local_actors and name in local_actors:
            safe = _safe_filename(name)
            if thumb_base and rel_dir:
                from urllib.parse import quote

                rel_path = f"{rel_dir}/actors/{safe}.jpg"
                ET.SubElement(a_el, "thumb").text = (
                    f"{thumb_base}/api/actor-img?path={quote(rel_path, safe='/')}"
                )
            else:
                ET.SubElement(a_el, "thumb").text = f"actors/{safe}.jpg"
        ET.SubElement(a_el, "role").text = ""
        ET.SubElement(a_el, "order").text = "0"

    raw = ET.tostring(root, encoding="unicode")
    doc = minidom.parseString(raw.encode("utf-8"))
    pretty = doc.toprettyxml(indent="  ")
    lines = [ln for ln in pretty.splitlines() if ln.strip()]
    lines[0] = '<?xml version="1.0" encoding="utf-8" standalone="yes"?>'
    return "\n".join(lines)


# ======================================================================
# 番号识别
# ======================================================================

#: 相机 / 手机 / 录屏的默认文件名前缀，**不是番号**。
#:
#: ⚠️ 2026-12-10 为什么需要
#: 用户媒体库里有大量手机拍摄的自拍/国产内容，文件名形如 IMG_5771.MP4、
#: VID_20241123.mp4、DSC_0123.JPG。原正则把它们识别成番号 IMG-5771 / VID-2024，
#: 然后拿这个假番号去 javbus/javdb/avsox/avmoo 查 —— 4 个源各试一次，
#: 每个耗时 2~20 秒，全部失败。
#:
#: 实测：1544 个视频里 1191 个无法识别番号，其中大部分是这类。
#: 把它们当番号查，白白消耗几千次请求，把真正能刮的 AV 文件挤在后面。
CAMERA_PREFIXES = frozenset({
    "IMG", "VID", "VIDEO", "DSC", "DSCF", "DSCN", "MOV", "MVI", "PIC",
    "PHOTO", "GOPR", "GH", "GP", "DJI", "PXL", "SAM", "SCREEN", "SHOT",
    # 录屏 / 时间戳命名常见前缀
    "REC", "CAP", "CLIP", "FILE", "OUTPUT", "EXPORT", "DOWNLOAD",
})


def extract_code(name: str) -> str:
    """
    从文件名/目录名提取番号。

    照抄 jav-search 的思路：番号一定在文件名里（发布组不会改），
    所以直接正则匹配，不依赖下载器 API。

    ⚠️ 2026-12-10 加相机前缀排除：IMG_5771 不是番号。
    """
    if not name:
        return ""

    s = str(name).upper()

    # FC2-PPV-1234567 / FC2PPV1234567 / FC2-1234567
    m = re.search(r"FC2[-_\s]?(?:PPV)?[-_\s]?(\d{5,7})", s)
    if m:
        return f"FC2-PPV-{m.group(1)}"

    # 标准番号：先试带分隔符的（更精确），再试连写的
    m = re.search(r"\b([A-Z]{2,6})[-_](\d{2,5})\b", s)
    if m:
        # 排除相机/手机前缀
        if m.group(1) not in CAMERA_PREFIXES:
            return f"{m.group(1)}-{m.group(2)}"

    m = re.search(r"\b([A-Z]{2,6})(\d{2,5})\b", s)
    if m:
        if m.group(1) not in CAMERA_PREFIXES:
            return f"{m.group(1)}-{m.group(2)}"

    # 纯数字番号（AVSOX 的 061326_01 这类）
    m = re.search(r"\b(\d{6})[_\-](\d{2,3})\b", s)
    if m:
        return f"{m.group(1)}_{m.group(2)}"

    return ""


def code_from_path(path: Path, watch_root: str = "") -> str:
    """
    从「文件名 + 各级父目录名」找番号。

    ⚠️ 为什么要看父目录：qB 下载的多是 `番号/番号.mp4` 结构，
    但有些发布组用 `番号-标题/xxx.mp4`，只看文件名会漏。
    """
    code = extract_code(path.stem)
    if code:
        return code

    root = Path(watch_root).resolve() if watch_root else None
    cur = path.parent
    for _ in range(3):
        try:
            if root and cur.resolve() == root:
                break
        except Exception:
            pass
        code = extract_code(cur.name)
        if code:
            return code
        if cur.parent == cur:
            break
        cur = cur.parent

    return ""


# ======================================================================
# 归档目录命名
# ======================================================================

_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def safe_name(name: str) -> str:
    """清洗成可作文件/目录名的安全字符串。"""
    s = _UNSAFE_CHARS.sub("", str(name or "")).strip().strip(".")
    return s or "untitled"


def _truncate_utf8(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节数截断，不切断多字节字符。"""
    if max_bytes <= 0:
        return ""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .")


def _clip_overlong_desc(text: str, limit: int) -> str:
    """超长简介按标点截到 limit 字左右：优先在句末标点断，找不到就硬截。

    只用于明显过长的简介（调用方判定 >1500 字），常规简介保持完整。
    """
    s = str(text or "")
    if len(s) <= limit:
        return s
    head = s[:limit]
    # 在最后 40% 区间找句末标点/换行断点，尽量不切断句子
    floor = int(limit * 0.6)
    for i in range(len(head) - 1, floor, -1):
        if head[i] in "。！？!?；;…\n":
            return head[: i + 1].strip()
    return head.rstrip()


def _strip_code_prefix(title: str, code: str) -> str:
    """
    从标题里去掉开头的番号，留下真正的片名部分。

    ⚠️ 2026-12-09 为什么需要
    ------------------------------------------------------------
    javbus 返回的 title 自带番号前缀：「JUR-958 もうこれ以上イケなくて…」。
    如果直接拿去拼目录名，会变成「JUR-958 JUR-958 もうこれ以上…」——
    番号重复了两次，很难看。

    照抄 jav-search 的 `_strip_code_prefix`：把开头的番号（带或不带分隔符）削掉。
    """
    if not title:
        return ""
    t = str(title).strip()
    if code:
        # 番号里的 - 可能写成空格/下划线/没有，都要能匹配
        pat = re.compile(
            r"^\s*" + re.escape(code).replace(r"\-", r"[-_ ]?") + r"[\s:：\-_]*",
            re.IGNORECASE,
        )
        t = pat.sub("", t)
    return t.strip()


def _compose_title(code: str, name_zh: str, name_orig: str = "") -> str:
    """
    NFO 的 <title>：番号不翻译，作为前缀；后接中文片名（有则用，无则用原名）。

    照抄 jav-search 的 `_compose_title`。
    """
    name = (name_zh or name_orig or "").strip()
    name = _strip_code_prefix(name, code)
    if code and name and name.upper() != code.upper():
        return f"{code} {name}"
    return code


def _clean_name_text(text: str) -> str:
    """模板 / 命名用的清洗：删非法字符、合并空白、去掉首尾空格和点。"""
    s = _UNSAFE_CHARS.sub("", str(text or ""))
    s = re.sub(r"\s+", " ", s).strip().strip(".")
    return s


def _select_actors(movie: Dict[str, Any], conf: Dict[str, Any]) -> List[str]:
    """按「多名演员时」设置取演员名（去重；first 只取 1 个，all 最多 7 个）。"""
    names: List[str] = []
    for a in (movie.get("actors") or []):
        raw = a.get("name") if isinstance(a, dict) else a
        nm = str(raw or "").strip()
        if nm:
            names.append(nm)
    names = list(dict.fromkeys(names))
    if conf.get("folder_actor_mode", "first") != "all":
        return names[:1]
    return names[:7]


_TEMPLATE_TOKEN_RE = re.compile(r"\{([a-zA-Z_]+)\}")
_TEMPLATE_CODE_RE = re.compile(r"\{\s*code\s*\}", re.IGNORECASE)


def _naming_title(movie: Dict[str, Any], conf: Dict[str, Any], title_zh: str = "") -> str:
    """命名用片名：folder_title_zh 为真且已有中文译名时用译名，否则用原名。"""
    use_zh = conf.get("folder_title_zh", True)
    if use_zh and title_zh:
        return str(title_zh)
    return str(movie.get("title") or "")


def _render_naming_parts(template: str, code: str, movie: Dict[str, Any],
                         conf: Dict[str, Any], title_zh: str = "") -> List[str]:
    """
    按模板生成归档相对路径的各段目录名（最后一段同时是视频文件名主体）。

    模板里的 / 表示多级目录；每段独立清洗、截断到 200 字节，空段与 . / ..
    直接丢弃，确保结果永远落在归档根内。
    """
    safe_code = safe_name(code) if code else "unknown"
    LIMIT = 200
    tpl = str(template or "").strip() or "{code} {title}"

    raw_segments: List[str] = []
    for raw in tpl.split("/"):
        raw = raw.strip()
        if not raw or raw in (".", ".."):
            continue
        raw_segments.append(raw)
    if not raw_segments:
        raw_segments = ["{code}"]

    # 番号必须出现在最后一段开头：模板没放对位置时按单层同一规则补上并去重
    last = raw_segments[-1]
    if not _TEMPLATE_CODE_RE.match(last):
        rest = _TEMPLATE_CODE_RE.sub(" ", last).strip()
        last = f"{{code}} {rest}" if rest else "{code}"
    raw_segments[-1] = last

    raw_title = _naming_title(movie, conf, title_zh)
    title = _strip_code_prefix(raw_title, code)
    if title.upper() == safe_code.upper():
        title = ""
    actors = " ".join(_select_actors(movie, conf))

    year = ""
    for cand in (movie.get("release_date"), movie.get("year")):
        m = re.search(r"(19|20)\d{2}", str(cand or ""))
        if m:
            year = m.group(0)
            break

    tags: List[str] = []
    for t in (movie.get("tags") or []):
        raw_tag = t.get("name") if isinstance(t, dict) else t
        s = _clean_name_text(str(raw_tag or ""))
        if s:
            tags.append(s)
        if len(tags) >= 3:
            break

    tokens = {
        "code": safe_code,
        "title": _clean_name_text(title),
        "actor": _clean_name_text(actors),
        "year": year,
        "tags": _clean_name_text(" ".join(tags)),
    }

    segments: List[str] = []
    for raw in raw_segments:
        # 反斜杠保持旧行为：当空白处理，不作为目录分隔符
        seg_tpl = raw.replace("\\", " ")
        rendered = _TEMPLATE_TOKEN_RE.sub(
            lambda m: tokens.get(m.group(1).lower(), ""), seg_tpl
        )
        rendered = _clean_name_text(rendered)
        if not rendered or rendered in (".", ".."):
            continue
        rendered = _truncate_utf8(rendered, LIMIT).rstrip(" .")
        if not rendered or rendered in (".", ".."):
            continue
        segments.append(rendered)

    if len(safe_code.encode("utf-8")) >= LIMIT:
        code_only = _truncate_utf8(safe_code, LIMIT).rstrip(" .") or "unknown"
        if segments:
            segments[-1] = code_only
            return segments
        return [code_only]
    if not segments:
        return [safe_code]
    if not segments[-1].upper().startswith(safe_code.upper()):
        fixed = _clean_name_text(f"{safe_code} {segments[-1]}")
        fixed = _truncate_utf8(fixed, LIMIT).rstrip(" .")
        segments[-1] = fixed or safe_code
    return segments


def render_naming_template(template: str, code: str, movie: Dict[str, Any],
                           conf: Dict[str, Any], title_zh: str = "") -> str:
    """
    按模板生成统一的归档相对目录（多级目录用 / 连接，不含扩展名）。

    占位符：
        {code}   番号（永远保持原样、永不翻译）
        {title}  片名（folder_title_zh 控制中文译名优先，翻不到自动回退原名）
        {actor}  演员（遵循「多名演员时」设置）
        {year}   发行年份
        {tags}   前 3 个标签

    规则：
      · / 表示多级目录，例如 {actor}/{code} {title} → 演员名/番号 片名；
        不含 / 时行为与旧版单层完全一致；
      · 最后一段目录名就是视频文件名主体，番号永远在最后一段开头（模板没写
        {code} 或没放在开头时自动前置），保证 Emby/Jellyfin 靠番号前缀匹配，
        且截断从末尾进行不会切掉番号；
      · 每段分别过滤非法字符、合并空白，UTF-8 截断到 200 字节；空段、. 和 ..
        全部丢弃，结果不会逃出归档根目录。
    """
    return "/".join(_render_naming_parts(template, code, movie, conf, title_zh))


def video_stem(code: str, movie: Dict[str, Any], conf: Dict[str, Any],
               title_zh: str = "") -> str:
    """
    视频文件名主体（不含扩展名）。

    template 模式下取模板渲染路径的最后一段（多级模板时最后一段目录名即视频名）；
    旧版固定模式保持「仅番号」，不改动老用户的归档文件布局。
    """
    if str(conf.get("folder_naming") or "code_title") == "template":
        parts = _render_naming_parts(
            conf.get("naming_template", "{code} {title}"),
            code, movie, conf, title_zh,
        )
        return parts[-1]
    return safe_name(code) if code else "unknown"


def folder_name(code: str, movie: Dict[str, Any], conf: Dict[str, Any],
                title_zh: str = "") -> str:
    """
    构造归档文件夹名。

    旧版 5 种固定模式（行为保持不变，避免老用户重刮时目录名变化产生重复归档）：
        code                SSIS-334
        code_title          SSIS-334 中文片名
        code_actor          SSIS-334 演员名
        code_title_actor    SSIS-334 中文片名 演员名
        actor               演员名（按演员分组）

    新增 template 模式：按 naming_template 渲染（见 render_naming_template）。
    """
    safe_code = safe_name(code) if code else "unknown"
    mode = conf.get("folder_naming", "code_title")
    if mode == "template":
        return render_naming_template(
            conf.get("naming_template", "{code} {title}"),
            code, movie, conf, title_zh,
        )

    names = _select_actors(movie, conf)
    actor_suffix = " ".join(names)

    title = ""
    if mode in ("code_title", "code_title_actor"):
        use_zh = conf.get("folder_title_zh", True)
        title = title_zh if use_zh and title_zh else str(movie.get("title") or "")

    LIMIT = 200  # 多数文件系统 255 字节，留余量

    if mode == "actor":
        return _truncate_utf8(safe_name(actor_suffix) or safe_code, LIMIT).rstrip(" .")

    base = safe_code
    if len(base.encode("utf-8")) >= LIMIT:
        return _truncate_utf8(base, LIMIT).rstrip(" .") or "unknown"

    if mode == "code":
        return base
    if mode == "code_actor":
        suffix = safe_name(actor_suffix)
    elif mode == "code_title":
        # ⚠️ 2026-12-10 修 bug：这里原来直接 suffix = safe_name(title)，
        # 没有按总长预算截断。日文片名动辄 100+ 字符（UTF-8 三字节/字），
        # 拼上番号后超过文件系统 255 字节上限 → mkdir 报
        # "File name too long"（实测 SNOS-461、SDMM-231 撞到）。
        # 必须像 code_title_actor 一样先算固定部分占多少字节，再截断片名。
        fixed = len(f"{base} ".encode("utf-8"))
        budget = max(0, LIMIT - fixed)
        suffix = _truncate_utf8(safe_name(title), budget)
    else:  # code_title_actor
        fixed = len(f"{base}  {actor_suffix}".encode("utf-8"))
        budget = max(0, LIMIT - fixed)
        short_title = _truncate_utf8(safe_name(title), budget)
        suffix = " ".join(p for p in (short_title, actor_suffix) if p)

    if not suffix:
        return base
    return f"{base} {suffix}".strip()


def _find_existing_archive_dir(archive_root: Path, code: str) -> Optional[Path]:
    """在归档根及其各级子目录里找同番号的已有目录（防重复归档）。"""
    try:
        if not archive_root.is_dir():
            return None
        for root, dirs, _files in os.walk(archive_root):
            for dn in sorted(dirs):
                # 目录名以「番号」或「番号 」开头即认为是同一部片
                if dn == code or dn.startswith(f"{code} ") or dn.startswith(f"{code}_"):
                    return Path(root) / dn
    except OSError:
        pass
    return None


def _resolve_archive_paths(conf: Dict[str, Any], folder: str, code: str
                           ) -> Tuple[Path, Optional[Path]]:
    """
    根据模板渲染出的相对目录（可含 /）确定归档目录与 sidecar 镜像目录。

    同一部片重刮 / 换模板后，已存在的同番号目录（含嵌套在里层的）优先复用；
    镜像目录沿用 work_dir 相对归档根的实际路径，保证多级目录一一对应。
    """
    archive_root = Path(conf["archive_dir"])
    work_dir = archive_root / folder
    if not work_dir.exists():
        reused = _find_existing_archive_dir(archive_root, code)
        if reused is not None:
            try:
                shown = reused.relative_to(archive_root)
            except ValueError:
                shown = reused.name
            logger.info(
                f"[刮削] {code} 已有归档目录「{shown}」，复用它（避免重复）"
            )
            work_dir = reused

    sidecar_root = str(conf.get("sidecar_dir") or "").strip()
    sidecar_dir = None
    if sidecar_root:
        try:
            rel = work_dir.relative_to(archive_root)
            sidecar_dir = Path(sidecar_root) / rel
        except ValueError:
            # work_dir 不在 archive_dir 下（理论不会发生），退化用 folder
            sidecar_dir = Path(sidecar_root) / folder
    return work_dir, sidecar_dir


# ======================================================================
# 工具
# ======================================================================

def _safe_filename(name: str) -> str:
    """
    把演员名清洗成合法文件名。

    ⚠️ 2026-12-10 新增（演员头像落盘用）
    ------------------------------------------------------------
    演员名可能含文件系统非法字符：`/`（欧美名常见 A/B）、`:`、`*`、`?`、
    引号、竖线，以及 Windows 保留名。直接当文件名会写失败。

    清洗策略：只替换真正非法的字符，保留日文/中文原样 —— 因为 Emby 是拿
    NFO 里的 <name> 去匹配文件名的，改动太大会对不上。

    Emby 自己也做同样的清洗（把非法字符替换掉），所以这里替换成下划线
    与它的行为一致。
    """
    if not name:
        return "unknown"

    # Windows/POSIX 双边的非法字符 + 控制字符
    safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name))
    # 首尾的点和空格在 Windows 上非法
    safe = safe.strip(". ")
    # 防止超长（多数文件系统 255 字节，中文按 3 字节算，留余量）
    if len(safe.encode("utf-8")) > 200:
        while len(safe.encode("utf-8")) > 200:
            safe = safe[:-1]

    return safe or "unknown"


def _fix_owner(path: Path) -> None:
    """
    把刮削产物改成 PUID/PGID 指定的属主。

    ⚠️ 2026-12-09 为什么需要
    ------------------------------------------------------------
    容器以 root 运行，刮削写出的 NFO/图片/目录属主都是 root:root。
    而你的媒体服务器（Emby/Jellyfin）通常以普通用户跑，读不到 root 的文件，
    结果就是「NFO 明明生成了，媒体库里却识别不出元数据」。

    用环境变量 PUID/PGID 指定目标属主（默认 1000:1001）。
    改不了也不报错 —— 属主问题不该让刮削失败。
    """
    import os

    try:
        uid = int(os.getenv("PUID", "1000"))
        gid = int(os.getenv("PGID", "1001"))
        os.chown(path, uid, gid)
        # ⚠️ 2026-12-10 权限位也要修
        # 容器里 mkdir 出来的是 0700（root 专属），只 chown 不改权限的话，
        # 换成普通用户的 Emby 仍然进不去目录 —— 表现为「文件明明在，媒体库看不到」。
        # 目录给 0755、文件给 0644，和媒体库里其它文件一致。
        if path.is_dir():
            os.chmod(path, 0o755)
        else:
            os.chmod(path, 0o644)
    except Exception:
        pass


def _now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _same_fs(a: Path, b: Path) -> bool:
    """两个路径是否在同一文件系统（硬链接的前提）。"""
    try:
        return a.stat().st_dev == b.stat().st_dev
    except Exception:
        return False


def _place_file(src: Path, dst: Path, mode: str = "hardlink") -> Tuple[str, str]:
    """
    把 src 放到 dst，按 mode 选择落盘方式。返回 (实际用的方式, 说明)。

    ⚠️ 2026-12-09 为什么要三种方式
    ------------------------------------------------------------
    qB 做种依赖「下载目录里那个文件还在」。归档时如果直接 move，
    种子立刻报「文件丢失」→ 做种中断 → 分享率掉 → 可能被 PT 站警告。

        hardlink  同一份数据、两个路径、零额外空间，做种完全不受影响（最优）
                  ⚠️ 只在同一文件系统内有效
        copy      真的复制一份，源文件保留，做种不受影响，但占 2 份空间
                  跨盘时自动用这个（硬链接做不了）
        move      移动，源文件消失，做种会中断
                  只在明确知道不需要做种时用

    回落链：hardlink 失败 → copy → 仍失败则抛异常（不静默降级成 move，
    因为 move 会悄悄破坏做种，属于「用户没同意就改变语义」）。
    """
    src = Path(src)
    dst = Path(dst)
    mode = (mode or "hardlink").strip().lower()

    if src.resolve() == dst.resolve():
        return "same", "源和目标是同一个文件，跳过"

    dst.parent.mkdir(parents=True, exist_ok=True)

    # 目标已存在（重复刮削）——先删掉，否则 link 会 EEXIST
    if dst.exists():
        try:
            dst.unlink()
        except Exception as e:
            raise OSError(f"目标已存在且删不掉：{dst}（{e}）")

    if mode == "move":
        try:
            src.rename(dst)
        except OSError:
            shutil.move(str(src), str(dst))
        return "move", "已移动（源文件不再存在，做种会中断）"

    if mode == "copy":
        shutil.copy2(src, dst)
        return "copy", "已复制（源文件保留，占 2 份空间）"

    # 默认 hardlink
    try:
        os.link(src, dst)
        return "hardlink", "已硬链接（源文件保留，零额外空间）"
    except OSError as e:
        # 跨盘 / 文件系统不支持 / 权限 —— 都退化成复制，不碰源文件
        logger.info(
            f"[刮削] 硬链接失败（{e}），退化为复制。"
            f"源={src} 目标={dst}"
        )
        try:
            shutil.copy2(src, dst)
            return "copy", f"硬链接不可用（{type(e).__name__}），已改为复制"
        except Exception as e2:
            raise OSError(f"硬链接和复制都失败：{e2}")


def month_folder(date_str: str = "") -> str:
    """归档的年月子目录：YYYYMM（优先用发行日期）。"""
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            d = datetime.strptime(str(date_str).strip()[:10], fmt)
            return d.strftime("%Y%m")
        except Exception:
            continue
    return datetime.now().strftime("%Y%m")


def is_video(path: Path) -> bool:
    return path.suffix.lower() in VIDEO_EXTS


def has_qb_incomplete_marker(path: Path) -> bool:
    """
    qB 未下完的分片标记。

    ⚠️ qB 下载中的文件同目录会有 `.!qB` 后缀的临时文件，
    看到就说明还没下完，不能刮。
    """
    try:
        for sibling in path.parent.iterdir():
            if sibling.name.endswith(".!qB"):
                return True
    except Exception:
        pass
    return False


def _referer_for(url: str) -> str:
    """按图床域名给正确的 Referer（图床都校验这个）。"""
    u = (url or "").lower()
    if "javbus" in u:
        return "https://www.javbus.com/"
    if "javdb" in u or "m-team" in u:
        return "https://javdb.com/"
    if "avsox" in u:
        return "https://avsox.click/"
    if "avmoo" in u:
        return "https://avmoo.cyou/"
    if "dmm" in u:
        return "https://www.dmm.co.jp/"
    if "projectjav" in u:
        return "https://projectjav.com/"
    return ""


# ======================================================================
# 刮削执行器
# ======================================================================

class Scraper:
    """
    单部影片的刮削流程：
        1. 番号 → 多源搜索 → 拿到详情
        2. 翻译标题/简介
        3. 下载封面/背景图
        4. 生成 NFO
        5. 归档（可选）
    """

    def __init__(self, db=None):
        self.db = db
        # 最近一次 _translate 的失败原因，供 scrape_one 写入 translate_warning
        self._last_translate_error = ""

    # ---------------------------------------------------------------- 取数

    def _proxy(self, conf: Dict[str, Any]) -> Optional[str]:
        """取代理：刮削配置优先，其次全局代理。"""
        p = str(conf.get("proxy") or "").strip()
        if p:
            return p
        try:
            from . import siteconfig

            g = siteconfig.global_proxy() or {}
            if g.get("url"):
                return str(g["url"]).strip()
        except Exception:
            pass
        return None

    async def _search(self, code: str, conf: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """
        多源搜索，返回第一个命中的详情 dict。

        ⚠️ 为什么逐个源试而不是并发：
        刮削是一次性任务（不是用户等待的交互），
        逐个试能保证「优先级高的源优先」，且不会同时触发多站限流。
        """
        from .. import scrapers

        proxy = self._proxy(conf)
        sources = conf.get("sources") or ["javbus", "javdb", "avsox", "avmoo"]
        want = re.sub(r"[^A-Z0-9]", "", code.upper())

        for src in sources:
            mod = scrapers.SOURCE_MODULES.get(src)
            if not mod:
                logger.warning(f"未知刮削源：{src}")
                continue

            try:
                logger.info(f"[刮削] {code} 尝试 {src}")
                rows, status = await scrapers.search_source_status(
                    code, scrapers.SEARCH_MODE_CODE, src, proxy, max_results=5
                )
                if not rows:
                    logger.info(f"[刮削] {code} {src} 无结果（{status}）")
                    continue

                target = None
                for r in rows:
                    got = re.sub(r"[^A-Z0-9]", "", str(r.get("code") or "").upper())
                    if got == want:
                        target = r
                        break
                if not target:
                    logger.info(f"[刮削] {code} {src} 有结果但番号不匹配")
                    continue

                url = target.get("url") or ""
                if url:
                    detail = await scrapers.enrich([target], proxy=proxy)
                    if detail and detail[0]:
                        target = detail[0]

                # 简介兜底：命中源没有简介（JavBus 详情页长期无简介栏）时，
                # 从 javdb 补一次详情拿 description/summary——简介是 nfo plot
                # 的唯一源头，JavDB 上多数片子有中文简介。失败静默不影响主链路。
                if not str(target.get("description") or "").strip():
                    try:
                        from .. import scrapers as _sc
                        rows_j, _st = await _sc.javdb.search_list_status(
                            code, "code", proxy, max_results=5
                        )
                        jurl = ""
                        for rj in rows_j or []:
                            if re.sub(r"[^A-Z0-9]", "", str(rj.get("code") or "").upper()) == re.sub(r"[^A-Z0-9]", "", want):
                                jurl = str(rj.get("url") or "")
                                break
                        if jurl:
                            jd = await _sc.javdb.fetch_detail(jurl, proxy=proxy)
                            if jd:
                                jd_desc = str(jd.get("description") or "").strip()
                                if jd_desc and not str(target.get("description") or "").strip():
                                    target["description"] = jd_desc
                                # javdb 的演员/标签/导演等更全时补齐空字段
                                for k in ("actors", "tags", "director", "studio", "series", "label"):
                                    if not target.get(k) and jd.get(k):
                                        target[k] = jd.get(k)
                                logger.info(f"[刮削] {code} 简介从 javdb 兜底（{len(jd_desc)} 字）" if jd_desc else f"[刮削] {code} javdb 也无简介")
                    except Exception as e:
                        logger.warning(f"[刮削] {code} javdb 简介兜底失败（忽略）：{type(e).__name__}: {e}")

                target.setdefault("code", code)
                target["_source_used"] = src
                logger.info(f"[刮削] {code} 命中 {src}")
                return target

            except Exception as e:
                logger.warning(f"[刮削] {code} {src} 异常：{type(e).__name__}: {e}")
                continue

        return None

    # ---------------------------------------------------------------- 翻译

    def _read_existing_nfo_zh(self, path: Optional[Path], code: str = ""
                              ) -> Tuple[str, str]:
        """从已有 NFO 复用中文标题与简介，避免重刮时重复调用翻译接口花额度。

        只取确定是中文（无假名）且非占位/拒答文本的内容；标题会剥掉番号前缀，
        避免 _compose_title 再拼一次造成重复。
        """
        if not path or not path.is_file():
            return "", ""
        try:
            import xml.etree.ElementTree as ET
            root = ET.parse(path).getroot()
        except Exception:
            return "", ""
        from . import title_translate

        def _usable(text: str, is_title: bool) -> str:
            text = str(text or "").strip()
            if not text or title_translate.has_kana(text):
                return ""
            if any(flag in text for flag in ("请填写", "待填写", "未翻译", "TODO", "TBD")):
                return ""
            if is_title and code:
                text = _strip_code_prefix(text, code).strip()
                if not text or text.upper() == safe_name(code).upper():
                    return ""
            # 拒答/占位文本绝不复用
            try:
                if title_translate._refusal_reason("", text):
                    return ""
            except Exception:
                pass
            if not any("\u4e00" <= ch <= "\u9fff" for ch in text):
                return ""
            return text

        title = _usable(root.findtext("title") or "", True)
        plot = _usable(root.findtext("plot") or "", False)
        return title, plot


    def _translate(self, movie: Dict[str, Any], conf: Dict[str, Any],
                       code: str = "", existing_nfo: Optional[Path] = None) -> Tuple[str, str]:
        """
        翻译标题和简介。返回 (title_zh, plot_zh)。

        复用优先级：已有 NFO 中文产物 → 源站自带中文 → title_translate 缓存
        → 翻译接口；番号本身绝不送翻：传了 code 时先把标题里的番号前缀剥掉。
        """
        if not conf.get("translate", True):
            return "", ""

        self._last_translate_error = ""
        title_zh = ""
        plot_zh = ""

        try:
            from . import title_translate

            # 同一部片重刮时先复用已生成 NFO 的中文标题/简介，彻底免翻译额度
            nfo_title, nfo_plot = self._read_existing_nfo_zh(existing_nfo, code)
            if nfo_title or nfo_plot:
                title_zh, plot_zh = nfo_title, nfo_plot
                logger.info(
                    f"[刮削] {code} 复用已有 NFO 中文"
                    f"{'标题' if title_zh else ''}{'、' if title_zh and plot_zh else ''}"
                    f"{'简介' if plot_zh else ''}（免翻译额度）"
                )

            # 源数据自带可用中文标题（不含假名）直接采用，不再花额度自动翻译
            movie_title_zh = str(movie.get("title_zh") or "").strip()
            if movie_title_zh and title_translate.has_kana(movie_title_zh):
                movie_title_zh = ""

            info = title_translate.ready_info()
            cache_only = not info.get("ready")
            if cache_only:
                self._last_translate_error = str(info.get("reason") or "标题翻译不可用")
                logger.info(f"[刮削] 仅复用已有译文：{info.get('reason') or '标题翻译不可用'}")

            if title_zh:
                pass
            elif movie_title_zh:
                title_zh = movie_title_zh
            else:
                raw_title = str(movie.get("title") or "").strip()
                if raw_title and code:
                    stripped = _strip_code_prefix(raw_title, code)
                    # 标题只有番号时不翻译（番号永远保持原样）
                    if not stripped or stripped.upper() == safe_name(code).upper():
                        raw_title = ""
                    else:
                        raw_title = stripped
                raw_title = title_translate.clean_source_for_translate(raw_title)
                # 无假名的标题（纯中文/英文）直接跳过，不送上游
                if raw_title and title_translate.has_kana(raw_title):
                    r = title_translate.translate_title(
                        raw_title, number=code, field="title", cache_only=cache_only
                    )
                    if r.get("ok") and r.get("zh"):
                        # 拒答二次校验：旧版本写进缓存的拒答文本行在同版本主键
                        # 命中时不经 _refusal_reason 过滤，绝不能流进 nfo
                        if not title_translate._refusal_reason(raw_title, r["zh"]):
                            title_zh = str(r["zh"]).strip()
                        else:
                            logger.warning(f"[刮削] {code} 标题译文命中拒答文本，丢弃不写入")
                    elif r.get("error") and not self._last_translate_error:
                        self._last_translate_error = str(r["error"])

            raw_desc = str(movie.get("description") or "")
            # 简介已经是中文（无假名）不翻；中日混杂含假名仍翻。
            # 超长简介（>1500 字）按标点截到 ~1000 字再翻：常规简介保持完整（NFO 完整度优先），
            # 只防极端长文本一次吃掉太多免费额度。
            if not plot_zh and raw_desc and len(raw_desc) > 10:
                if len(raw_desc) > 1500:
                    raw_desc = _clip_overlong_desc(raw_desc, 1000)
                clean_desc = title_translate.clean_source_for_translate(raw_desc)
                # 简介按 plot 字段单独缓存，与片名（title）互不串
                if clean_desc and title_translate.has_kana(clean_desc):
                    r = title_translate.translate_title(
                        clean_desc, number=code, field="plot", cache_only=cache_only
                    )
                    if r.get("ok") and r.get("zh"):
                        if not title_translate._refusal_reason(clean_desc, r["zh"]):
                            plot_zh = str(r["zh"]).strip()
                        else:
                            logger.warning(f"[刮削] {code} 简介译文命中拒答文本，丢弃不写入")
                    elif r.get("error") and not self._last_translate_error:
                        self._last_translate_error = str(r["error"])

        except Exception as e:
            self._last_translate_error = f"翻译失败：{e}"
            logger.warning(f"[刮削] 翻译失败：{e}")

        return title_zh, plot_zh

    # ---------------------------------------------------------------- 图片

    async def _download_image(self, url: str, dest: Path,
                              proxy: Optional[str],
                              number: str = "", slot: str = "") -> bool:
        """
        下载一张图片到 dest。返回是否成功。

        ⚠️ 2026-12-15 新增 number / slot：先查图片缓存
        ------------------------------------------------------------
        用户要求「下次打开同一个番号不用再去获取，刮削时能在这里拿文件」。
        imgproxy 按番号把图存在 <cache>/images/SSIS-001/poster.jpg，
        这里先查一次，命中就直接 copy 到目标，不再回源。

        好处：
          · 网页上已经看过的封面，刮削时不用再去图床拉一遍
          · 图床挂了也能刮（缓存还在）
          · 省掉一次几百 KB 的外网请求
        """
        if not url:
            return False
        # ---- 目标文件已存在且有效：直接复用，免回源下载海报/剧照/头像 ----
        try:
            if dest.exists() and dest.stat().st_size >= 1024:
                if number or slot:
                    try:
                        from . import imgproxy

                        imgproxy.store(url, dest.read_bytes(), number=number, slot=slot)
                    except Exception:
                        logger.debug("[刮削] 复用本地图回写缓存失败", exc_info=True)
                logger.info(f"[刮削] 图片复用本地文件 {dest.name}（{dest.stat().st_size // 1024}KB，免回源）")
                return True
        except Exception:
            logger.debug("[刮削] 本地图片复用检查失败，回源", exc_info=True)
        try:
            from . import imgproxy
        except Exception:
            logger.warning("[刮削] 图片白名单模块不可用，拒绝下载")
            return False
        if not imgproxy.is_allowed(url):
            logger.warning(f"[刮削] 图片 URL 不在白名单，拒绝：{url[:80]}")
            return False

        # ---- 缓存命中就直接用（不碰网络）----
        if number or slot:
            try:
                hit = imgproxy.lookup_cached(url, number=number, slot=slot)
                if hit:
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dest.with_suffix(dest.suffix + ".tmp")
                    tmp.write_bytes(hit)
                    tmp.replace(dest)
                    _fix_owner(dest)
                    logger.info(
                        f"[刮削] 图片取自缓存 {dest.name}（{len(hit) // 1024}KB，免回源）"
                    )
                    return True
            except Exception:
                logger.debug("[刮削] 查图片缓存失败，回源", exc_info=True)

        try:
            import httpx

            headers = {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) "
                              "Chrome/120.0.0.0 Safari/537.36",
                "Referer": _referer_for(url),
            }
            timeout = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
            async with httpx.AsyncClient(
                headers=headers, proxy=proxy or None,
                timeout=timeout, follow_redirects=True,
            ) as client:
                async with client.stream("GET", url) as resp:
                    if resp.status_code != 200:
                        logger.warning(f"[刮削] 图片 HTTP {resp.status_code}：{url[:80]}")
                        return False
                    final_url = str(resp.url)
                    if not imgproxy.is_allowed(final_url):
                        logger.warning(
                            f"[刮削] 图片最终 URL 不在白名单（疑似重定向绕过）：{final_url[:80]}"
                        )
                        return False
                    max_bytes = int(imgproxy.MAX_BYTES)
                    try:
                        content_length = int(resp.headers.get("content-length") or "0")
                    except (TypeError, ValueError):
                        content_length = 0
                    if content_length > max_bytes:
                        logger.warning(
                            f"[刮削] 图片声明过大（{content_length}B > {max_bytes}B）：{url[:80]}"
                        )
                        return False
                    buf = bytearray()
                    async for chunk in resp.aiter_bytes():
                        if not chunk:
                            continue
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            logger.warning(
                                f"[刮削] 图片超出大小上限（>{max_bytes}B），已丢弃：{url[:80]}"
                            )
                            return False
                    data = bytes(buf)
                if len(data) < 1024:
                    logger.warning(f"[刮削] 图片太小（{len(data)}B）：{url[:80]}")
                    return False

            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(dest)
            _fix_owner(dest)
            logger.info(f"[刮削] 图片已存 {dest.name}（{len(data) // 1024}KB）")

            # ⚠️ 2026-12-15：下载成功的图**回写图片缓存**
            #    这样下次浏览器打开详情页直接命中，不用再回源一次。
            #    之前只做「读缓存」没做「写缓存」—— 刮削白下载一遍，
            #    网页还得再拉一遍，等于每张图两次外网请求。
            if number or slot:
                try:
                    from . import imgproxy

                    imgproxy.store(url, data, number=number, slot=slot)
                except Exception:
                    logger.debug("[刮削] 回写图片缓存失败", exc_info=True)

            return True

        except Exception as e:
            logger.warning(f"[刮削] 图片下载失败 {url[:80]}：{type(e).__name__}: {e}")
            return False

    # ---------------------------------------------------------------- 演员头像

    async def _save_actor_images(self, movie: Dict[str, Any], work_dir: Path,
                                  proxy: Optional[str]) -> Tuple[int, int, Set[str]]:
        """
        下载演员头像到 `work_dir/actors/<演员名>.jpg`。

        ⚠️ 2026-12-10 新增
        ------------------------------------------------------------
        NFO 里的 `<actor><thumb>URL</thumb>` 只是远程链接，Emby 不会主动下载。
        必须把图片落到磁盘，Emby 才会在演员页显示头像。

        Emby 的匹配规则：拿 NFO 里 `<actor><name>` 的文本，去 `actors/` 目录
        找同名图片（扩展名 jpg/png 都认）。所以文件名必须和 NFO 里的 name
        完全一致 —— 这里用同一个 name 变量，保证对得上。

        文件名清洗：演员名可能含 `/` `:` 等非法字符（如「楓カレン」没问题，
        但欧美名可能有 `·`）。统一替换成下划线，和 NFO 里的 name 仍保持一致
        因为 Emby 也是按 name 去匹配的（它会做同样的清洗）。

        :return: (成功数, 有头像URL的演员总数, 成功落盘的演员名集合)
                 第三个返回值给 build_nfo 用：只有真落盘的才写 <thumb>，
                 避免飞牛影视拿 javbus 外链白跑（2026-12-13 修）。
        """
        actors = movie.get("actors") or []
        if not actors:
            return 0, 0, set()

        actor_dir = work_dir / "actors"
        saved = 0
        total = 0
        saved_names: Set[str] = set()

        for actor in actors:
            if not isinstance(actor, dict):
                continue
            name = str(actor.get("name") or "").strip()
            url = str(actor.get("avatar") or "").strip()
            if not name or not url.startswith("http"):
                continue

            total += 1
            safe = _safe_filename(name)
            dest = actor_dir / f"{safe}.jpg"

            # 同一演员多部片会重复下载，本地已有就跳过（省流量）
            if dest.exists() and dest.stat().st_size > 1024:
                saved += 1
                saved_names.add(name)
                continue

            # ⚠️ 2026-12-15：演员头像按「演员名」进缓存
            #    （actor:名字 → <cache>/images/actors/<名字>/avatar.jpg）
            #    同一个演员几十部片只用一份头像，不用每部片存一遍。
            if await self._download_image(
                url, dest, proxy,
                number="actor:" + name, slot="avatar",
            ):
                saved += 1
                saved_names.add(name)
            else:
                # javbus 有些演员头像已 404（实测 MLA-184 的 12nr_a.jpg）。
                # 不影响归档 —— 只是 NFO 里不写 <thumb> 而已。
                logger.info(f"[刮削] 演员头像不可用（{name}）：{url[-40:]}")

        # ⚠️ 2026-12-10 目录属主也要修
        # _download_image 只修了文件本身的属主，它 mkdir 出来的 actors/ 目录
        # 仍是 root:root + 0700 —— Emby 以普通用户跑会直接读不进去（目录都进不去，
        # 更别说里面的图）。这里补一刀。
        if saved and actor_dir.exists():
            _fix_owner(actor_dir)

        if saved:
            logger.info(f"[刮削] 演员头像已存 {saved}/{total} → {actor_dir.name}/")

        return saved, total, saved_names

    # ---------------------------------------------------------------- 主流程

    @_background_priority(Priority.SCRAPE)
    async def scrape_one(self, video: Path, conf: Optional[Dict[str, Any]] = None,
                         code_hint: str = "") -> Dict[str, Any]:
        """
        刮削一个视频文件。返回结果 dict。

        ⚠️ 关键设计：**先在目标目录生成全部产物，全部成功才移动视频**。
        这样中途失败不会留下「视频已移走、NFO 没生成」的残局。
        """
        conf = conf or get_conf()
        video = Path(video)

        result: Dict[str, Any] = {
            "ok": False,
            "partial": False,
            "code": "",
            "title": "",
            "source": "",
            "nfo": "",
            "archived_to": "",
            "archive_mode": "",
            "error": "",
            "video": str(video),
        }

        if not video.exists():
            result["error"] = "文件不存在"
            return result

        # 1) 番号
        # ⚠️ 2026-12-10 code_hint 也要清洗
        # 调用方可能传「RKI-607-UC」这种带版本后缀的番号（来自下载台账），
        # 刮削源不认。extract_code 会剥成 RKI-607。
        # 清洗后为空才回落到路径推断。
        code = extract_code(code_hint) if code_hint else ""
        if not code:
            code = code_from_path(video, conf.get("download_dir", ""))
        if not code:
            result["error"] = "无法识别番号"
            return result
        result["code"] = code
        logger.info(f"[刮削] 开始 {video.name} → {code}")

        # 2) 取数
        movie = await self._search(code, conf)
        if not movie:
            result["error"] = "所有刮削源都没找到"
            return result
        result["source"] = movie.get("_source_used", "")
        result["title"] = str(movie.get("title") or "")

        # 3) 翻译（番号不送翻；优先复用已有 NFO 的中文产物省翻译额度）
        existing_nfo = None
        try:
            candidate = video.parent / f"{code}.nfo"
            if candidate.is_file():
                existing_nfo = candidate
            elif conf.get("archive"):
                archive_root = Path(conf["archive_dir"])
                reused_dir = _find_existing_archive_dir(archive_root, code)
                if reused_dir is not None:
                    nfo_cand = reused_dir / f"{code}.nfo"
                    if nfo_cand.is_file():
                        existing_nfo = nfo_cand
                    sidecar_root = str(conf.get("sidecar_dir") or "").strip()
                    if sidecar_root and existing_nfo is None:
                        try:
                            mirror = Path(sidecar_root) / reused_dir.relative_to(archive_root) / f"{code}.nfo"
                            if mirror.is_file():
                                existing_nfo = mirror
                        except ValueError:
                            pass
        except Exception:
            existing_nfo = None
        title_zh, plot_zh = self._translate(movie, conf, code=code, existing_nfo=existing_nfo)
        if conf.get("translate", True):
            try:
                from . import title_translate
                ti = title_translate.ready_info()
                if not ti.get("ready"):
                    result["translate_warning"] = str(
                        ti.get("reason") or "标题翻译不可用"
                    )
                elif self._last_translate_error:
                    result["translate_warning"] = self._last_translate_error
            except Exception:
                pass

        # 4) 组装最终标题（番号 + 片名，削掉标题里重复的番号前缀）
        final_title = _compose_title(code, title_zh, str(movie.get("title") or ""))
        # 目录名也要用削过前缀的标题，否则会「JUR-958 JUR-958 ...」重复
        title_for_folder = _strip_code_prefix(
            title_zh or str(movie.get("title") or ""), code
        )
        naming_mode = str(conf.get("folder_naming") or "code_title")
        # 视频文件名主体：template 模式与文件夹同名，旧模式仍只用番号
        stem = video_stem(code, movie, conf, title_for_folder)

        # 5) 决定落盘位置
        work_dir = video.parent
        # ⚠️ 2026-12-11 新增：刮削文件镜像目录（配合 STRM）
        # 与 work_dir 相对 archive_dir 的路径完全一致，只是根换成 sidecar_dir。
        # 留空则不镜像，行为与改造前完全一样。
        sidecar_dir = None
        if conf.get("archive"):
            folder = folder_name(code, movie, conf, title_for_folder)
            # 归档根/folder；template 模式下 folder 可含多级目录（用 / 分隔）。
            # 防重复归档：改配置后重刮时复用已有同番号目录（含嵌套），
            # 镜像目录也沿用 work_dir 相对归档根的实际路径。
            work_dir, sidecar_dir = _resolve_archive_paths(conf, folder, code)

        try:
            work_dir.mkdir(parents=True, exist_ok=True)
            _fix_owner(work_dir)
            if sidecar_dir is not None:
                sidecar_dir.mkdir(parents=True, exist_ok=True)
                _fix_owner(sidecar_dir)
        except Exception as e:
            result["error"] = f"建目录失败：{e}"
            return result

        # 6) 图片（封面 → poster，样品图第一张 → fanart）
        proxy = self._proxy(conf)
        poster_ok = await self._download_image(
            movie.get("cover", ""), work_dir / POSTER_NAME, proxy,
            number=code, slot="poster",
        )
        fanart_url = ""
        samples = movie.get("samples") or []
        if samples:
            fanart_url = samples[0] if isinstance(samples[0], str) else ""
        if not fanart_url:
            fanart_url = movie.get("cover", "")
        fanart_ok = await self._download_image(
            fanart_url, work_dir / FANART_NAME, proxy,
            number=code, slot="fanart",
        ) if fanart_url else False

        # 6.1) ⚠️ 2026-12-11 新增：刮削文件镜像到 sidecar_dir（配合 STRM）
        # 只复制刮削产物，不复制视频。视频在 8) 才归档。
        if sidecar_dir is not None:
            for fname in (POSTER_NAME, FANART_NAME):
                src_img = work_dir / fname
                if src_img.exists():
                    try:
                        shutil.copy2(src_img, sidecar_dir / fname)
                        _fix_owner(sidecar_dir / fname)
                    except Exception as e:
                        logger.warning(
                            f"[刮削] {code} 镜像 {fname} 到 sidecar_dir 失败：{e}"
                        )

        # 6.5) 演员头像
        #
        # ⚠️ 2026-12-10 新增（用户反馈「没有把演员头像刮下来」）
        # ------------------------------------------------------------
        # 之前只把 avatar URL 写进 NFO 的 <actor><thumb>，但那只是**远程链接**。
        # Emby/Jellyfin 不会主动去下载 NFO 里的 thumb —— 它认的是磁盘上的
        # 演员图片文件。所以海报墙里演员头像一直是空的。
        #
        # Emby 认的两种布局（都对，我们用第二种）：
        #   1. 影片目录/actor.jpg —— 只有单演员时能用
        #   2. 影片目录/actors/<演员名>.jpg —— 多演员通用，Emby 按 NFO 里的
        #      <name> 去匹配文件名
        #
        # javbus 的头像 URL 实测可下载（约 6.5KB/张，image/jpeg），
        # 走同一个代理和 Referer。
        # ------------------------------------------------------------
        actor_saved, actor_total, actor_local_names = await self._save_actor_images(
            movie, work_dir, proxy
        )
        if actor_total:
            result["actors"] = f"{actor_saved}/{actor_total}"
            # 头像缺失不影响归档（NFO 里的 thumb URL 还在，Emby 自己也能联网取），
            # 所以只记 info 不记 warning，避免刷屏。
            if actor_saved < actor_total:
                logger.info(
                    f"[刮削] {code} 演员头像 {actor_saved}/{actor_total}"
                    f"（缺失的源站已无图）"
                )

        # 7) NFO
        actor_rel_dir = ""
        if conf.get("archive"):
            try:
                actor_rel_dir = str(
                    work_dir.relative_to(Path(conf["archive_dir"]))
                ).replace("\\", "/")
            except ValueError:
                actor_rel_dir = ""
        nfo_text = build_nfo(
            movie, title_zh=final_title, plot_zh=plot_zh,
            local_actors=actor_local_names,
            actor_thumb_base=str(conf.get("actor_thumb_base") or "").strip(),
            actor_rel_dir=actor_rel_dir,
        )
        nfo_path = work_dir / f"{code}.nfo"
        try:
            nfo_path.write_text(nfo_text, encoding="utf-8")
            _fix_owner(nfo_path)
            result["nfo"] = str(nfo_path)
            logger.info(f"[刮削] NFO 已写 {nfo_path}")
        except Exception as e:
            result["error"] = f"写 NFO 失败：{e}"
            return result

        # 7.05) template 模式下额外写一份与视频同名的 NFO，
        # 因为此时视频文件名是「番号 + 片名」；Emby/Jellyfin 两种命名都能认。
        nfo_alias_path = None
        if naming_mode == "template":
            safe_code = safe_name(code) if code else "unknown"
            if stem and stem != safe_code:
                try:
                    nfo_alias_path = work_dir / f"{stem}.nfo"
                    shutil.copy2(nfo_path, nfo_alias_path)
                    _fix_owner(nfo_alias_path)
                except Exception as e:
                    logger.warning(f"[刮削] {code} 写同名 NFO 失败：{e}")
                    nfo_alias_path = None

        # 7.1) ⚠️ 2026-12-11 新增：NFO + actors 镜像到 sidecar_dir（配合 STRM）
        if sidecar_dir is not None:
            try:
                for src_nfo in (nfo_path, nfo_alias_path):
                    if src_nfo is not None and src_nfo.exists():
                        shutil.copy2(src_nfo, sidecar_dir / src_nfo.name)
                        _fix_owner(sidecar_dir / src_nfo.name)
            except Exception as e:
                logger.warning(f"[刮削] {code} 镜像 NFO 到 sidecar_dir 失败：{e}")
            # 演员头像目录
            src_actors = work_dir / "actors"
            if src_actors.is_dir():
                try:
                    dst_actors = sidecar_dir / "actors"
                    dst_actors.mkdir(parents=True, exist_ok=True)
                    for f in src_actors.iterdir():
                        if f.is_file():
                            shutil.copy2(f, dst_actors / f.name)
                            _fix_owner(dst_actors / f.name)
                    _fix_owner(dst_actors)
                except Exception as e:
                    logger.warning(f"[刮削] {code} 镜像 actors 到 sidecar_dir 失败：{e}")
            result["sidecar_dir"] = str(sidecar_dir)

        # 8) 归档
        if conf.get("archive"):
            if not (poster_ok and fanart_ok) and conf.get("keep_on_fail", True):
                logger.warning(
                    f"[刮削] {code} 图片不全（poster={poster_ok} fanart={fanart_ok}），"
                    f"保留源文件不归档"
                )
                # NFO 已生成但归档未完成：标记 partial 且 ok=False，
                # 让监控按失败退避重试，而不是记成已完成永不重试。
                result["error"] = "图片不全，未归档（保留源文件）"
                result["partial"] = True
                result["ok"] = False
                return result

            target_video = work_dir / f"{stem}{video.suffix}"
            result["video_name"] = target_video.name
            try:
                mode = str(conf.get("archive_mode") or "hardlink")
                used, note = _place_file(video, target_video, mode)
                result["archive_mode"] = used
                logger.info(f"[刮削] 归档 {video.name} → {target_video}｜{note}")
                # 目录和视频也要改属主，否则媒体服务器读不到
                _fix_owner(target_video)
                _fix_owner(work_dir)
                result["archived_to"] = str(work_dir)
            except Exception as e:
                result["error"] = f"归档失败：{e}"
                return result
        else:
            target_video = video.parent / f"{stem}{video.suffix}"
            result["video_name"] = target_video.name
            try:
                if video.resolve() != target_video.resolve():
                    video.rename(target_video)
                result["archived_to"] = str(video.parent)
            except Exception as e:
                logger.warning(f"[刮削] 改名失败（不影响 NFO）：{e}")
                result["archived_to"] = str(video.parent)

        result["ok"] = True
        return result
