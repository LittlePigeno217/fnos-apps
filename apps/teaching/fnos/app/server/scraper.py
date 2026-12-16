"""番号识别、多源刮削（JavBus / JAV321 / JavDB）与归档落盘。

设计要点：
- 只用标准库（re / html.parser / shutil / os）+ 可注入 httpx 客户端；测试用 fake HTML，
  不发真实网络请求。
- fetch_metadata 保持 JavBus-only 行为不变；fetch_metadata_multi 按配置的来源顺序逐个
  尝试，第一个拿到标题的结果胜出，全部失败返回 errors 明细。
- 任何解析/网络失败都返回带 error 的 dict，不抛未处理异常；错误信息里不出现代理凭据。
- archive 只允许 source_path 落在 mediaRoot / downloadDir 之下，拒绝 ../ 越界；
  文件名清洗非法字符，NFO 为 Kodi/Emby 兼容 XML。
"""

from __future__ import annotations

import html as html_lib
import os
import re
import shutil
import tempfile
from datetime import datetime
from urllib.parse import quote
from xml.sax.saxutils import escape

import config_store

JAVBUS_BASE = "https://www.javbus.com"
JAV321_BASE = "https://www.jav321.com"
JAVDB_BASE = "https://javdb.com"
DEFAULT_TIMEOUT = 20.0

DEFAULT_SOURCES = ("javbus", "jav321", "javdb")
JAVDB_COOKIES = {"over18": "1", "locale": "zh"}

# 相机/手机/录屏前缀，不是番号
CAMERA_PREFIXES = frozenset(
    {
        "IMG", "VID", "VIDEO", "DSC", "DSCF", "DSCN", "MOV", "MVI", "PIC",
        "PHOTO", "GOPR", "GH", "GP", "DJI", "PXL", "SAM", "SCREEN", "SHOT",
        "REC", "CAP", "CLIP", "FILE", "OUTPUT", "EXPORT", "DOWNLOAD",
    }
)

_UNSAFE_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

_FC2_RE = re.compile(r"\bFC2[-_\s]*(?:PPV[-_\s]*)?(\d{5,8})\b", re.IGNORECASE)
_STANDARD_RE = re.compile(r"\b([A-Za-z]{2,6})[-_\s]?(\d{2,5})(?!\d)", re.IGNORECASE)


# ── 番号识别 ──────────────────────────────────────────────────────────────


def recognize_code(title: str) -> str:
    """从标题/文件名识别番号：FC2-123456 / ABC-123 / ABC123。识别不出回空串。"""
    if not title:
        return ""
    text = str(title)

    m = _FC2_RE.search(text)
    if m:
        return f"FC2-{m.group(1)}"

    for m in _STANDARD_RE.finditer(text):
        prefix, num = m.group(1).upper(), m.group(2)
        if prefix.isdigit() or prefix in CAMERA_PREFIXES:
            continue
        if len(num) < 2:
            continue
        return f"{prefix}-{num}"
    return ""


# ── 清洗 ──────────────────────────────────────────────────────────────────


def safe_name(name: str, fallback: str = "untitled", max_bytes: int = 180) -> str:
    """清洗成可作文件/目录名：去非法字符、去首尾点空格、按 UTF-8 字节截断。"""
    text = _UNSAFE_CHARS.sub("", str(name or "")).strip().strip(" .")
    if not text:
        text = fallback
    raw = text.encode("utf-8")
    if len(raw) > max_bytes:
        text = raw[:max_bytes].decode("utf-8", errors="ignore").rstrip(" .") or fallback
    return text


def _strip_code_prefix(title: str, code: str) -> str:
    if not title:
        return ""
    text = str(title).strip()
    if code:
        pat = re.compile(r"^\s*" + re.escape(code).replace(r"\-", r"[-_ ]?") + r"[\s:：\-_]*", re.IGNORECASE)
        text = pat.sub("", text)
    return text.strip()


# ── JavBus 解析 ───────────────────────────────────────────────────────────


def _text_of(fragment: str) -> str:
    """去标签 + 反转义 + 压缩空白。"""
    plain = re.sub(r"<[^>]+>", " ", fragment or "")
    return re.sub(r"\s+", " ", html_lib.unescape(plain)).strip()


def _info_value(page: str, *labels: str) -> str:
    """从 `<span class="header">标签:</span> 值</p>` 里取值。"""
    for label in labels:
        pat = re.compile(
            r'<span class="header">\s*' + re.escape(label) + r"\s*[:：]?\s*</span>(.*?)</p>",
            re.IGNORECASE | re.DOTALL,
        )
        m = pat.search(page)
        if m:
            value = _text_of(m.group(1))
            if value:
                return value
    return ""


def parse_javbus_html(page: str, code: str = "") -> dict:
    """解析 JavBus 详情页 HTML，返回元数据 dict；失败字段为空。"""
    page = page or ""
    meta: dict = {
        "code": code,
        "title": "",
        "actress": [],
        "release_date": "",
        "cover": "",
        "studio": "",
        "label": "",
        "duration": "",
        "error": "",
    }

    # 标题：<h3>ABC-123 标题</h3>，兜底 <title> / og:title
    m = re.search(r"<h3>(.*?)</h3>", page, re.DOTALL | re.IGNORECASE)
    if m:
        meta["title"] = _text_of(m.group(1))
    if not meta["title"]:
        m = re.search(r'<meta\s+property="og:title"\s+content="([^"]*)"', page, re.IGNORECASE)
        if m:
            meta["title"] = html_lib.unescape(m.group(1)).strip()
    if not meta["title"]:
        m = re.search(r"<title>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
        if m:
            meta["title"] = _text_of(m.group(1))

    # 番号：标题开头；没有就用调用方传入的
    if not meta["code"]:
        meta["code"] = recognize_code(meta["title"])

    # 封面：bigImage 内的 img，兜底 og:image
    m = re.search(r'class="bigImage"[^>]*>.*?<img[^>]+src="([^"]+)"', page, re.DOTALL | re.IGNORECASE)
    if not m:
        m = re.search(r'<img[^>]+class="[^"]*bigImage[^"]*"[^>]+src="([^"]+)"', page, re.IGNORECASE)
    if not m:
        m = re.search(r'<meta\s+property="og:image"\s+content="([^"]*)"', page, re.IGNORECASE)
    if m:
        meta["cover"] = html_lib.unescape(m.group(1)).strip()

    # 出演者：info 块里的 star 链接
    actress_block = _info_value(page, "出演者", "演員", "演员")
    if actress_block:
        names = [n.strip() for n in re.split(r"[,，/、\s]+", actress_block) if n.strip()]
        meta["actress"] = names
    if not meta["actress"]:
        stars = re.findall(r'href="/star/[^"]*"[^>]*>(.*?)</a>', page, re.DOTALL | re.IGNORECASE)
        meta["actress"] = [_text_of(s) for s in stars if _text_of(s)]

    meta["release_date"] = _info_value(page, "發行日期", "发行日期", "配信開始日")
    meta["studio"] = _info_value(page, "製作商", "制作商", "片商")
    meta["label"] = _info_value(page, "發行商", "发行商")
    meta["duration"] = _info_value(page, "長度", "长度", "収録時間")

    return meta


def fetch_metadata(code: str, http_client=None) -> dict:
    """用 JavBus 详情页抓取最小元数据；失败返回带 error 的 dict，不抛异常。"""
    norm = str(code or "").strip().upper()
    if not norm:
        return {"code": "", "error": "番号为空"}

    own = http_client is None
    client = http_client
    try:
        if client is None:
            import httpx

            client = httpx.Client(
                timeout=DEFAULT_TIMEOUT,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 (teaching)"},
            )
        resp = client.get(f"{JAVBUS_BASE}/{norm}")
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400:
            return {"code": norm, "error": f"HTTP {status}"}
        page = resp.text or ""
    except Exception as exc:  # noqa: BLE001 - 网络异常转成 error 字段
        return {"code": norm, "error": f"请求异常：{type(exc).__name__}"}
    finally:
        if own and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    meta = parse_javbus_html(page, norm)
    if not meta.get("title"):
        return {"code": norm, "error": "页面解析失败：没有找到标题"}
    return meta


# ── 多源刮削 ──────────────────────────────────────────────────────────────

_UA_HEADERS = {"User-Agent": "Mozilla/5.0 (teaching)"}


def _empty_meta(code: str = "") -> dict:
    return {
        "code": code,
        "title": "",
        "actress": [],
        "release_date": "",
        "cover": "",
        "studio": "",
        "label": "",
        "duration": "",
        "error": "",
    }


def _names_from_links(page: str, href_fragment: str) -> list[str]:
    """提取 `href` 含指定片段的链接文本，去空去重。"""
    pattern = re.compile(
        r'<a[^>]+href="[^"]*' + re.escape(href_fragment) + r'[^"]*"[^>]*>(.*?)</a>',
        re.DOTALL | re.IGNORECASE,
    )
    out: list[str] = []
    for raw in pattern.findall(page or ""):
        name = _text_of(raw)
        if name and name not in out:
            out.append(name)
    return out


def parse_jav321_html(page: str, code: str = "") -> dict:
    """解析 JAV321 搜索结果页 HTML；失败字段为空。"""
    page = page or ""
    meta = _empty_meta(code)

    m = re.search(r"<h3[^>]*>(.*?)</h3>", page, re.DOTALL | re.IGNORECASE)
    if not m:
        m = re.search(r"<h1[^>]*>(.*?)</h1>", page, re.DOTALL | re.IGNORECASE)
    if m:
        meta["title"] = _text_of(m.group(1))
    if not meta["title"]:
        m = re.search(r"<title>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
        if m:
            meta["title"] = _text_of(m.group(1))

    # 番号：优先页面标注的「品番」，否则从标题识别
    m = re.search(r"(?:品番|番號|番号)\s*[:：]?\s*([A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)+)", page)
    if m:
        meta["code"] = m.group(1).upper().replace("_", "-")
    if not meta["code"]:
        meta["code"] = recognize_code(meta["title"])

    # 封面：col-md-3 列内的大图，兜底 og:image / img-responsive
    m = re.search(
        r'<div[^>]+class="[^"]*col-md-3[^"]*"[^>]*>.*?<img[^>]+src="([^"]+)"',
        page,
        re.DOTALL | re.IGNORECASE,
    )
    if not m:
        m = re.search(r'<meta\s+property="og:image"\s+content="([^"]*)"', page, re.IGNORECASE)
    if not m:
        m = re.search(
            r'<img[^>]+class="[^"]*img-responsive[^"]*"[^>]+src="([^"]+)"', page, re.IGNORECASE
        )
    if m:
        meta["cover"] = html_lib.unescape(m.group(1)).strip()

    m = re.search(
        r"(?:配信開始日|配信日|発売日|發行日期|发行日期)\s*[:：]?\s*(\d{4}[-/.]\d{1,2}[-/.]\d{1,2})",
        page,
    )
    if m:
        meta["release_date"] = m.group(1)

    meta["actress"] = _names_from_links(page, "/star/")
    if not meta["actress"]:
        meta["actress"] = _names_from_links(page, "/actor/")

    m = re.search(r"(?:メーカー|メーカ|製作商|制作商)\s*[:：]?\s*([^<\n]+)", page)
    if m:
        meta["studio"] = m.group(1).strip()

    return meta


def parse_javdb_detail_html(page: str, code: str = "") -> dict:
    """解析 JavDB 详情页 HTML；失败字段为空。"""
    page = page or ""
    meta = _empty_meta(code)

    m = re.search(r'<h2[^>]*class="[^"]*title[^"]*"[^>]*>(.*?)</h2>', page, re.DOTALL | re.IGNORECASE)
    if m:
        strong = re.search(r"<strong[^>]*>(.*?)</strong>", m.group(1), re.DOTALL | re.IGNORECASE)
        meta["title"] = _text_of(strong.group(1) if strong else m.group(1))
    if not meta["title"]:
        m = re.search(r"<title>(.*?)</title>", page, re.DOTALL | re.IGNORECASE)
        if m:
            meta["title"] = _text_of(m.group(1))

    if not meta["code"]:
        meta["code"] = recognize_code(meta["title"])

    m = re.search(r'<meta\s+property="og:image"\s+content="([^"]*)"', page, re.IGNORECASE)
    if not m:
        m = re.search(
            r'<img[^>]+class="[^"]*(?:video-cover|cover)[^"]*"[^>]+(?:data-src|src)="([^"]+)"',
            page,
            re.IGNORECASE,
        )
    if m:
        cover = html_lib.unescape(m.group(1)).strip()
        if cover.startswith("//"):
            cover = "https:" + cover
        meta["cover"] = cover

    m = re.search(
        r"(?:日期|發行日期|发行日期)\s*[:：]?\s*</strong>\s*<span[^>]*>(.*?)</span>",
        page,
        re.DOTALL | re.IGNORECASE,
    )
    if not m:
        m = re.search(
            r"(?:日期|發行日期|发行日期)\s*[:：]?\s*(\d{4}-\d{1,2}-\d{1,2})", page
        )
    if m:
        meta["release_date"] = _text_of(m.group(1))

    meta["actress"] = _names_from_links(page, "/actors/")

    for label, key in (("片商", "studio"), ("製作商", "studio"), ("制作商", "studio"), ("發行", "label"), ("发行", "label")):
        if meta[key]:
            continue
        m = re.search(
            r"<strong[^>]*>\s*" + re.escape(label) + r"\s*[:：]?\s*</strong>\s*<span[^>]*>(.*?)</span>",
            page,
            re.DOTALL | re.IGNORECASE,
        )
        if m:
            meta[key] = _text_of(m.group(1))

    return meta


def _javdb_detail_links(page: str) -> list[str]:
    """从 JavDB 搜索列表页提取 /v/ 详情链接（绝对地址，去重保序）。"""
    links: list[str] = []
    for href in re.findall(r'href="([^"]*/v/[^"]+)"', page or "", re.IGNORECASE):
        href = html_lib.unescape(href).strip()
        if href.startswith("//"):
            href = "https:" + href
        elif href.startswith("/"):
            href = JAVDB_BASE + href
        elif not href.startswith("http"):
            continue
        if href not in links:
            links.append(href)
    return links


def _status_of(resp) -> int:
    try:
        return int(getattr(resp, "status_code", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _request_failed(code: str, exc) -> dict:
    """网络异常转 error dict；只回异常类型名，避免带出代理凭据。"""
    meta = _empty_meta(code)
    meta["error"] = f"请求异常：{type(exc).__name__}"
    return meta


def _http_failed(code: str, status: int) -> dict:
    meta = _empty_meta(code)
    meta["error"] = f"HTTP {status}"
    return meta


def provider_javbus(code: str, http_client) -> dict:
    """JavBus 详情页；沿用 fetch_metadata 的实现。"""
    return fetch_metadata(code, http_client=http_client)


def provider_jav321(code: str, http_client) -> dict:
    """JAV321 搜索接口（POST /search，表单 sn=番号）。"""
    norm = str(code or "").strip().upper()
    try:
        resp = http_client.post(
            f"{JAV321_BASE}/search",
            data={"sn": norm},
            headers=_UA_HEADERS,
        )
        status = _status_of(resp)
        if status >= 400:
            return _http_failed(norm, status)
        meta = parse_jav321_html(resp.text or "", norm)
    except Exception as exc:  # noqa: BLE001 - 网络异常转成 error 字段
        return _request_failed(norm, exc)
    if not meta.get("title"):
        meta["error"] = "页面解析失败：没有找到标题"
    return meta


def provider_javdb(code: str, http_client) -> dict:
    """JavDB 搜索列表 → 首个 /v/ 详情页；带 over18 cookie。"""
    norm = str(code or "").strip().upper()
    try:
        resp = http_client.get(
            f"{JAVDB_BASE}/search?q={quote(norm)}&f=all",
            cookies=dict(JAVDB_COOKIES),
            headers=_UA_HEADERS,
        )
        status = _status_of(resp)
        if status >= 400:
            return _http_failed(norm, status)
        links = _javdb_detail_links(resp.text or "")
        if not links:
            meta = _empty_meta(norm)
            meta["error"] = "搜索结果为空"
            return meta
        detail = http_client.get(links[0], cookies=dict(JAVDB_COOKIES), headers=_UA_HEADERS)
        status = _status_of(detail)
        if status >= 400:
            return _http_failed(norm, status)
        meta = parse_javdb_detail_html(detail.text or "", norm)
    except Exception as exc:  # noqa: BLE001 - 网络异常转成 error 字段
        return _request_failed(norm, exc)
    if not meta.get("title"):
        meta["error"] = "页面解析失败：没有找到标题"
    return meta


PROVIDERS = {
    "javbus": provider_javbus,
    "jav321": provider_jav321,
    "javdb": provider_javdb,
}


def _source_order(config) -> list[str]:
    cfg = config if isinstance(config, dict) else {}
    scrape = cfg.get("scrape") if isinstance(cfg.get("scrape"), dict) else {}
    raw = scrape.get("sources")
    order = [s for s in raw if isinstance(s, str) and s in PROVIDERS] if isinstance(raw, list) else []
    return order or list(DEFAULT_SOURCES)


def fetch_metadata_multi(code: str, config=None, http_client=None) -> dict:
    """按来源顺序逐个刮削，第一个拿到标题的结果胜出；全失败返回 errors 明细。

    http_client 为空时自建 httpx.Client（带代理），用完关闭；外部传入则直接用，
    不创建也不关闭。
    """
    norm = str(code or "").strip().upper()
    if not norm:
        return {"code": "", "title": "", "error": "番号为空", "errors": []}

    proxy = config_store.scrape_proxy(config if isinstance(config, dict) else {})
    own = http_client is None
    client = http_client
    if own:
        try:
            import httpx

            client = httpx.Client(
                proxy=proxy or None,
                timeout=DEFAULT_TIMEOUT,
                follow_redirects=True,
                headers=_UA_HEADERS,
            )
        except Exception as exc:  # noqa: BLE001 - 建客户端失败也按来源全失败处理
            return {
                "code": norm,
                "title": "",
                "error": "所有来源均未找到",
                "errors": [{"source": name, "error": f"客户端初始化失败：{type(exc).__name__}"} for name in _source_order(config)],
            }

    errors: list[dict] = []
    try:
        for name in _source_order(config):
            provider = PROVIDERS[name]
            try:
                result = provider(norm, client)
            except Exception as exc:  # noqa: BLE001 - provider 自身兜底，绝不外抛
                result = _request_failed(norm, exc)
            if isinstance(result, dict) and result.get("title"):
                meta = dict(result)
                meta["code"] = meta.get("code") or norm
                meta["source"] = name
                meta["error"] = ""
                if errors:
                    meta["errors"] = errors
                return meta
            reason = result.get("error") if isinstance(result, dict) else ""
            errors.append({"source": name, "error": reason or "未找到标题"})
    finally:
        if own and client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    return {"code": norm, "title": "", "error": "所有来源均未找到", "errors": errors}


# ── 归档 ──────────────────────────────────────────────────────────────────


def build_nfo(meta: dict) -> str:
    """生成 Kodi/Emby 兼容的 movie.nfo。"""
    code = str(meta.get("code") or "")
    title = str(meta.get("title") or "")
    name = _strip_code_prefix(title, code) or title or code
    display_title = f"{code} {name}".strip() if code and name and name.upper() != code.upper() else (code or name)

    lines = ['<?xml version="1.0" encoding="utf-8" standalone="yes"?>', "<movie>"]
    if display_title:
        lines.append(f"  <title>{escape(display_title)}</title>")
    if title:
        lines.append(f"  <originaltitle>{escape(title)}</originaltitle>")
    if code:
        lines.append(f"  <sorttitle>{escape(code)}</sorttitle>")
        lines.append(f'  <uniqueid type="num" default="true">{escape(code)}</uniqueid>')

    release = str(meta.get("release_date") or "")
    if release:
        m = re.match(r"(\d{4})", release)
        if m:
            lines.append(f"  <year>{m.group(1)}</year>")
        lines.append(f"  <premiered>{escape(release)}</premiered>")

    duration = re.sub(r"[^\d]", "", str(meta.get("duration") or ""))
    if duration:
        lines.append(f"  <runtime>{duration}</runtime>")

    for tag, key in (("studio", "studio"), ("label", "label")):
        value = str(meta.get(key) or "")
        if value:
            lines.append(f"  <{tag}>{escape(value)}</{tag}>")

    cover = str(meta.get("cover") or "")
    if cover:
        lines.append(f"  <thumb>{escape(cover)}</thumb>")

    for name_ in meta.get("actress") or []:
        if not name_:
            continue
        lines.append("  <actor>")
        lines.append(f"    <name>{escape(str(name_))}</name>")
        lines.append("  </actor>")

    lines.append("</movie>")
    return "\n".join(lines) + "\n"


def _is_within(path: str, roots) -> bool:
    """path 是否在任一 root 之下（按真实路径比较）。"""
    real = os.path.realpath(path)
    for root in roots:
        if not root:
            continue
        root_real = os.path.realpath(root)
        if real == root_real or real.startswith(root_real + os.sep):
            return True
    return False


def _place(src: str, dst: str, mode: str) -> str:
    """把源文件放到目标；hardlink 失败退化 copy，move 直接移动。"""
    if os.path.exists(dst):
        os.unlink(dst)
    if mode == "move":
        try:
            os.rename(src, dst)
        except OSError:
            shutil.move(src, dst)
        return "move"
    if mode == "copy":
        shutil.copy2(src, dst)
        return "copy"
    try:
        os.link(src, dst)
        return "hardlink"
    except OSError:
        shutil.copy2(src, dst)
        return "copy"


def archive(config, code: str, meta: dict, source_path=None, mode: str = "hardlink") -> dict:
    """按 <YYYYMM>/<番号> - <标题> 建目录，写 movie.nfo，可选放入源文件。

    source_path 必须位于 config["mediaRoot"] 或 config["downloadDir"] 之下，
    否则拒绝（防 ../ 越界）。返回 {ok, output_path, files, error}。
    """
    cfg = config if isinstance(config, dict) else {}
    norm_code = safe_name(str(code or (meta or {}).get("code") or ""), fallback="unknown")
    if not norm_code or norm_code == "unknown":
        return {"ok": False, "error": "番号为空", "output_path": "", "files": []}

    meta = meta if isinstance(meta, dict) else {}
    title = str(meta.get("title") or "")
    name = _strip_code_prefix(title, norm_code) or title
    folder = safe_name(f"{norm_code} - {name}" if name else norm_code)

    # 源文件校验（越界拒绝）
    src = None
    if source_path:
        src = str(source_path)
        if "\x00" in src:
            return {"ok": False, "error": "源文件路径非法", "output_path": "", "files": []}
        if not os.path.isabs(src):
            return {"ok": False, "error": "源文件必须是绝对路径", "output_path": "", "files": []}
        roots = [cfg.get("mediaRoot") or "", cfg.get("downloadDir") or ""]
        if not any(roots):
            return {"ok": False, "error": "未配置媒体目录或下载目录，拒绝归档外部文件", "output_path": "", "files": []}
        if not _is_within(src, roots):
            return {"ok": False, "error": "源文件不在媒体目录或下载目录之下，拒绝越界归档", "output_path": "", "files": []}
        if not os.path.isfile(src):
            return {"ok": False, "error": "源文件不存在", "output_path": "", "files": []}
        mode = (mode or "hardlink").strip().lower()
        if mode not in ("hardlink", "copy", "move"):
            mode = "hardlink"

    # 年/月目录：优先发行日期，否则当前时间
    ym = datetime.now().strftime("%Y%m")
    release = str(meta.get("release_date") or "")
    m = re.match(r"(\d{4})[-/.](\d{1,2})", release)
    if m:
        ym = f"{m.group(1)}{int(m.group(2)):02d}"

    base = str(cfg.get("archiveDir") or "").strip()
    root = base if base else tempfile.mkdtemp(prefix="teaching-archive-")
    out_dir = os.path.join(root, ym, folder)
    os.makedirs(out_dir, exist_ok=True)

    written = []
    nfo_path = os.path.join(out_dir, "movie.nfo")
    with open(nfo_path, "w", encoding="utf-8") as fh:
        fh.write(build_nfo(meta))
    written.append(nfo_path)

    if src:
        dst = os.path.join(out_dir, safe_name(os.path.basename(src), fallback="video"))
        try:
            _place(src, dst, mode)
        except OSError as exc:
            return {
                "ok": False,
                "error": f"放入源文件失败：{type(exc).__name__}",
                "output_path": out_dir,
                "files": written,
            }
        written.append(dst)

    return {"ok": True, "output_path": out_dir, "files": written, "error": ""}
