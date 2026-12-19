"""server.js 第 8865-10420 行的 Python 移植：查重（DUP）相关方法聚合为 DupMixin。

包含查重扫描 / 处理 / 回收区抑制清单 / 队列 / 审计、台账读写与写入状态、
重传事务记录（恒关）、跳过原因留痕与 _probe 计数等。
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import os
import re
import stat as stat_mod
import unicodedata

from server_common import *

from client import U115Client
import record_model  # noqa: F401  （依赖声明，保持与其它模块一致的导入面）
from intent_ledger import DeleteIntentLedger  # noqa: F401
from retransfer_journal import RetransferJournal  # noqa: F401
from rebuild_pending import RebuildPending  # noqa: F401
from strm_dir_state import StrmDirState  # noqa: F401


# ── JS 语义辅助 ──────────────────────────────────────────────────────────────

_UNDEFINED = object()

_PUNCT_ORDER = " _-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$"
_PUNCT_INDEX = {ch: i for i, ch in enumerate(_PUNCT_ORDER)}

_DUP_TEST_RE = re.compile(
    r"(_selftest|/test-|test-movie|b0测试片|片C|VERIFY-E2E|p115-verify|p115-sidecar-TEST|_b0src|_fix3src|_verify_e2e|/_t3|/_b4)",
    re.IGNORECASE,
)

_DUP_ID_STOPWORD_RE = re.compile(DUP_ID_STOPWORD_RE.pattern, re.ASCII)

_DUP_HTTP_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_DUP_NEWLINE_RE = re.compile(r"[\r\n]+")


def _truthy(v) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return not (v == 0 or v != v)
    if isinstance(v, str):
        return len(v) > 0
    return True


def _js_str(v) -> str:
    """近似 JS String(v)。"""
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if v != v:
            return "NaN"
        if v == float("inf"):
            return "Infinity"
        if v == float("-inf"):
            return "-Infinity"
        if v.is_integer() and abs(v) < 1e21:
            return str(int(v))
        return repr(v)
    if isinstance(v, str):
        return v
    if isinstance(v, (list, tuple)):
        return ",".join("" if x is None else _js_str(x) for x in v)
    if isinstance(v, dict):
        return "[object Object]"
    return str(v)


def _s(v) -> str:
    """JS: String(value || "")。"""
    return _js_str(v) if _truthy(v) else ""


def _nullish_str(v) -> str:
    """JS: String(value ?? "")。"""
    return "" if v is None else _js_str(v)


def _first_truthy(*values):
    for v in values:
        if _truthy(v):
            return v
    return None


def _mget(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    if obj is None:
        return default
    return getattr(obj, key, default)


def _js_len(text) -> int:
    s = _js_str(text)
    try:
        return len(s.encode("utf-16-le", "surrogatepass")) // 2
    except Exception:
        return len(s)


def _js_sort_key(text) -> bytes:
    s = _js_str(text)
    try:
        return s.encode("utf-16-be", "surrogatepass")
    except Exception:
        return s.encode("utf-8", "replace")


def _json_prep(value):
    if value is _UNDEFINED:
        return None
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        if value.is_integer() and abs(value) < 1e21:
            return int(value)
        return value
    if isinstance(value, str):
        return value
    if isinstance(value, (list, tuple)):
        return [None if x is _UNDEFINED else _json_prep(x) for x in value]
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if v is _UNDEFINED:
                continue
            ks = k if isinstance(k, str) else _js_str(k)
            out[ks] = _json_prep(v)
        return out
    return _js_str(value)


def _js_json(value) -> str:
    return json.dumps(_json_prep(value), ensure_ascii=False, separators=(",", ":"))


def _js_json_pretty(value) -> str:
    return json.dumps(_json_prep(value), ensure_ascii=False, indent=2)


def _err_code(err):
    code = getattr(err, "code", None)
    if isinstance(code, str):
        return code
    if isinstance(err, OSError) and err.errno is not None:
        try:
            import errno as _errno
            return _errno.errorcode.get(err.errno)
        except Exception:
            return None
    return None


def _is_enoent(err) -> bool:
    return _err_code(err) == "ENOENT"


def _err_text(err, fallback=None) -> str:
    if _truthy(err):
        msg = err.get("message") if isinstance(err, dict) else getattr(err, "message", None)
        if _truthy(msg):
            return _js_str(msg)
        return _js_str(err)
    if fallback is not None:
        return _js_str(fallback)
    return "null"


def _stat_attr(st, *names, default=0):
    for name in names:
        if hasattr(st, name):
            return getattr(st, name)
    return default


def _st_mtime_ms(st):
    ns = getattr(st, "st_mtime_ns", None)
    if ns is not None:
        return ns / 1_000_000.0
    if hasattr(st, "mtimeMs"):
        return st.mtimeMs
    if hasattr(st, "st_mtime"):
        return st.st_mtime * 1000.0
    return 0


def _st_ctime_ms(st):
    ns = getattr(st, "st_ctime_ns", None)
    if ns is not None:
        return ns / 1_000_000.0
    if hasattr(st, "ctimeMs"):
        return st.ctimeMs
    if hasattr(st, "st_ctime"):
        return st.st_ctime * 1000.0
    return 0


def _stat_is_file(st) -> bool:
    is_file = getattr(st, "isFile", None)
    if callable(is_file):
        return bool(is_file())
    mode = _stat_attr(st, "st_mode", "mode", default=0)
    try:
        return stat_mod.S_ISREG(mode)
    except Exception:
        return False


def _normalize_path_js(p) -> str:
    s = _js_str(p) if p is not None else ""
    n = os.path.normpath(s)
    if n != "." and n != "/" and s.endswith("/") and not n.endswith("/"):
        n += "/"
    return n


def _posix_basename(p) -> str:
    s = _js_str(p)
    if len(s) == 0:
        return ""
    end = len(s)
    while end > 0 and s[end - 1] == "/":
        end -= 1
    if end == 0:
        return ""
    start = s.rfind("/", 0, end)
    return s[start + 1:end]


def _posix_dirname(p) -> str:
    s = _js_str(p)
    if len(s) == 0:
        return "."
    has_root = s[0] == "/"
    end = -1
    matched_slash = True
    for i in range(len(s) - 1, 0, -1):
        if s[i] == "/":
            if not matched_slash:
                end = i
                break
        else:
            matched_slash = False
    if end == -1:
        return "/" if has_root else "."
    if has_root and end == 1:
        return "//"
    return s[:end]


def _posix_extname(p) -> str:
    base = _posix_basename(p)
    return os.path.splitext(base)[1]


def _path_parse_root(p) -> str:
    s = _js_str(p)
    return "/" if s.startswith("/") else ""


def _collation_key(text):
    """近似 Node 默认 localeCompare（ICU root collation）的排序键。"""
    s = _js_str(text)
    primary = []
    secondary = []
    tertiary = []
    for ch in s:
        if ch.isspace():
            primary.append((0, 0))
            secondary.append(0)
            tertiary.append(0)
            continue
        decomp = unicodedata.normalize("NFD", ch)
        base = decomp[0] if decomp else ch
        marks = decomp[1:]
        if len(decomp) == 1 and base in _PUNCT_INDEX:
            primary.append((0, 2 + _PUNCT_INDEX[base] * 2))
            secondary.append(0)
            tertiary.append(0)
            continue
        nfkc = unicodedata.normalize("NFKC", ch)
        if len(nfkc) == 1 and nfkc != ch and nfkc in _PUNCT_INDEX:
            primary.append((0, 2 + _PUNCT_INDEX[nfkc] * 2 + 1))
            secondary.append(0)
            tertiary.append(0)
            continue
        if unicodedata.category(ch).startswith("M"):
            if secondary:
                secondary[-1] = secondary[-1] * 4096 + ord(ch) + 1
            continue
        if "0" <= ch <= "9":
            primary.append((1, ord(ch)))
            secondary.append(0)
            tertiary.append(0)
            continue
        base_low = base.lower()
        if len(base_low) == 1 and "a" <= base_low <= "z":
            primary.append((2, ord(base_low)))
            sec = 0
            for m in marks:
                sec = sec * 4096 + ord(m) + 1
            secondary.append(sec)
            tertiary.append(1 if ch.isupper() else 0)
            continue
        if unicodedata.category(ch).startswith("L"):
            primary.append((3, ord(base_low) if len(base_low) == 1 else ord(ch)))
            secondary.append(0)
            tertiary.append(1 if ch.isupper() else 0)
            continue
        primary.append((0, 1000 + ord(ch)))
        secondary.append(0)
        tertiary.append(0)
    return (tuple(primary), tuple(secondary), tuple(tertiary))


def _locale_compare(a, b) -> int:
    ka = _collation_key(a)
    kb = _collation_key(b)
    if ka < kb:
        return -1
    if ka > kb:
        return 1
    return 0


_LOCALE_SORT_KEY = functools.cmp_to_key(_locale_compare)


def _js_date_parse(value):
    """近似 JS Date.parse；无法解析返回 None（视为 NaN）。"""
    if not isinstance(value, str):
        return None
    s = value.strip()
    if not s:
        return None
    try:
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        d = dt.datetime.fromisoformat(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return int(d.timestamp() * 1000)
    except Exception:
        return None


def _store_dir(store) -> str:
    if isinstance(store, dict):
        d = store.get("dir") or store.get("_dir") or ""
    elif store is None:
        d = ""
    else:
        d = getattr(store, "dir", "") or getattr(store, "_dir", "") or ""
    return _js_str(d) if _truthy(d) else ""


def _get_cfg(store) -> dict:
    cfg = store.getConfig()
    return cfg if isinstance(cfg, dict) else {}


def _maybe_call(obj, name, *args):
    fn = getattr(obj, name, None)
    if callable(fn):
        return fn(*args)
    return None


def _read_text_replace(path) -> str:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.read()


def _entry_resolved(entry) -> str:
    if isinstance(entry, dict):
        return os.path.abspath(_js_str(entry.get("path")))
    return os.path.abspath("")


def _entry_at(entry) -> str:
    if isinstance(entry, dict):
        return _s(entry.get("at"))
    return ""


def _payload_has_keys(payload) -> bool:
    if isinstance(payload, (dict, list)):
        return len(payload) > 0
    return False


def _has_pending_coords(entry) -> bool:
    if not isinstance(entry, dict):
        return False
    if _s(entry.get("cloudDelete")) != "pending":
        return False
    coords = entry.get("coords")
    if not isinstance(coords, dict):
        return False
    return _truthy(coords.get("pickcode")) and _truthy(coords.get("source_cid"))


def _valid_cloud_status_path(p) -> bool:
    if not isinstance(p, str):
        return False
    if not os.path.isabs(p):
        return False
    try:
        if os.path.abspath(p) != p:
            return False
    except Exception:
        return False
    if _js_len(p) > 4096:
        return False
    if "\0" in p:
        return False
    return re.search(r"\.strm\Z", p, re.IGNORECASE) is not None


def _lookup_map(container, key):
    if isinstance(container, dict):
        return container.get(key)
    return None


def _clean_url_text(value) -> str:
    text = _s(value)
    text = _DUP_HTTP_RE.sub("[链接]", text)
    text = _DUP_NEWLINE_RE.sub(" ", text)
    return text[:240]


class DupMixin:
    # ── 路径 / STRM / 番号归一化 ────────────────────────────────────────────

    def _dupNormalizePath(self, p):
        n = _normalize_path_js(_s(p)).replace("\\", "/").lower()
        # 只剥 .mkv-1.strm 这类重复下载后缀
        return re.sub(r"\.([a-z0-9]{1,5})-([0-9]+)\.strm\Z", r".\1.strm", n)

    def _dupNormalizeStrm(self, text):
        out = _s(text).replace("\r\n", "\n")
        out = re.sub(
            r"""([?&])(sign|signature|expires|expire|expire_at|time|t|auth|token|uid|userid)=([^&\s"'<>]+)""",
            lambda m: m.group(1) + m.group(2) + "=*",
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(
            r'"(sign|signature|expires|expire|expire_at|time|t|auth|token|uid|userid)"\s*:\s*"[^"]*"',
            lambda m: '"' + m.group(1) + '":"*"',
            out,
            flags=re.IGNORECASE,
        )
        out = re.sub(
            r"\?([^#\s]+)",
            lambda m: "?" + "&".join(sorted(m.group(1).split("&"), key=_js_sort_key)),
            out,
        )
        return out.strip()

    def _dupNameNorm(self, s):
        text = unicodedata.normalize("NFKC", _s(s)).upper()
        text = re.sub(r"[\u2010\u2011\u2012\u2013\u2014\u2015\u2212]", "-", text)
        text = re.sub(r"\s+", " ", text)
        return text.strip()

    def _dupBaseName(self, p):
        raw = _s(p)
        base = _posix_basename(raw)
        ext = _posix_extname(base)
        if ext and len(ext) <= 6:
            return base[:-len(ext)]
        return base

    def _dupIdCandidates(self, entry):
        out = []

        def add(v):
            s = _s(v).strip()
            if s:
                out.append(s)

        add(_mget(entry, "name"))
        if _truthy(_mget(entry, "cloudPath")):
            add(self._dupBaseName(_mget(entry, "cloudPath")))
        add(self._dupBaseName(_mget(entry, "path")))
        dir_path = _posix_dirname(_mget(entry, "path"))
        root = _mget(entry, "root")
        # 输出根及其祖先不是媒体名，不把挂载点或临时目录编号当作番号。
        i = 0
        while i < 3 and _truthy(root) and dir_path != root and pathWithinDirectory(root, dir_path):
            add(_posix_basename(dir_path))
            dir_path = _posix_dirname(dir_path)
            i += 1
        add(_posix_basename(_s(_mget(entry, "rel"))))
        return out

    def _dupIdSuffixType(self, suffix):
        s = _s(suffix).upper()
        if not s:
            return ""
        if s in ("C", "CH", "UC"):
            return "tag"
        if re.fullmatch(r"[0-9]{1,3}", s):
            return "ep"
        return "body"

    def _dupEpSuffix(self, rest):
        t = self._dupNameNorm(rest)
        m = re.search(r"\bS([0-9]{1,2})[ ._-]?E([0-9]{1,3})\b", t, re.ASCII)
        if m:
            return "S" + str(int(m.group(1))).zfill(2) + "E" + str(int(m.group(2))).zfill(2)
        m = re.search(r"第\s*([0-9]{1,4})\s*[集话話期]", t)
        if m:
            return "E" + str(int(m.group(1)))
        m = re.search(r"\b(?:CD|DISC|DISK)[-_. ]?([0-9]{1,2})\b", t, re.ASCII)
        if m:
            return "D" + str(int(m.group(1)))
        m = re.search(r"[-_. ]([0-9]{1,3})\s*\Z", t)
        if m:
            return "E" + str(int(m.group(1)))
        m = re.search(r"[-_. ]([A-D])\s*\Z", t)
        if m:
            return "P" + m.group(1)
        return ""

    def _dupParseId(self, text):
        s = self._dupNameNorm(text)
        if not s:
            return None
        # 先用停用词剔除编码/季集/分段标记，再跑番号正则（M1）。
        id_text = _DUP_ID_STOPWORD_RE.sub(" ", s)
        id_text = re.sub(r"\s+", " ", id_text).strip()
        if not id_text:
            return None
        body = ""
        ep_suffix = ""
        m = None
        m = re.search(r"\bFC2[-_ ]?PPV[-_ ]?([0-9]{5,7})\b", id_text, re.ASCII)
        if m:
            body = "FC2-PPV-" + m.group(1)
        else:
            m = re.search(r"\bHEYZO[-_ ]?([0-9]{3,4})\b", id_text, re.ASCII)
            if m:
                body = "HEYZO-" + m.group(1)
            else:
                m = re.search(
                    r"\b([A-Z]{2,6})-?([0-9]{2,5})(?:[-_ ]?([A-Z]{1,3}|[0-9]{1,2}))?\b",
                    id_text,
                    re.ASCII,
                )
                if m:
                    body = m.group(1) + "-" + m.group(2)
                    suffix = _s(m.group(3) if m.group(3) is not None else "").upper()
                    st = self._dupIdSuffixType(suffix)
                    if st == "ep":
                        ep_suffix = "E" + str(int(suffix))
                    elif st == "body":
                        body += "-" + suffix
        if not body:
            tv = self._dupParseTvId(s)
            if tv:
                return tv
            return None
        matched = m.group(0) if m else ""
        # 集数后缀仍从原文（未剔除停用词）计算，保留 CD1 / DISC1 等既有语义。
        at = s.find(matched) if matched else -1
        rest = (s[:at] + " " + s[at + len(matched):]) if at >= 0 else s
        if not ep_suffix:
            ep_suffix = self._dupEpSuffix(rest)
        return {"idBody": body, "epSuffix": ep_suffix}

    def _dupParseTvId(self, text):
        """剧集分支：剧名 + SxxExx / 第N集；不把分辨率、容器、发布组带进 key。"""
        s = unicodedata.normalize("NFKC", _s(text)).upper()
        if not s:
            return None
        if re.search(r"(TRAILER|TEASER|PREVIEW|SAMPLE|FEATURETTE|NCOP|NCED|BEHIND[ ._-]?THE[ ._-]?SCENES)", s):
            return None
        if re.search(r"(预告|預告|花絮|样片|樣片|特典|特别篇|特別篇|幕后|幕後|访谈|訪談)", s):
            return None
        if re.search(r"\b(SP|OVA)\b", s, re.ASCII):
            return None
        season = ""
        ep = None
        m = re.search(r"S([0-9]{1,2})[ ._-]?E([0-9]{1,3})(?:[ ._-]?E([0-9]{1,3}))?", s)
        if m:
            season = "S" + str(int(m.group(1))).zfill(2)
            ep = "E" + str(int(m.group(2))).zfill(2)
        else:
            m = re.search(r"第\s*([0-9]{1,4})\s*[集话話期]", s)
            if m:
                ep = "E" + str(int(m.group(1))).zfill(2)
        if not ep:
            return None
        name = s
        if m:
            name = name[:m.start()] + " " + name[m.start() + len(m.group(0)):]
        name = re.sub(r"[(（\[【][^)）\]】]*[)）\]】]", " ", name)
        # 注：不移除年份——「盲侠大律师2020」这类年份属于剧名，移除会导致不同剧被合并
        name = re.sub(
            r"\b(2160P|1080P|720P|480P|4K|8K|HDR|SDR|HEVC|X265|X264|AVC|AAC|DDP|AC3|DTS|ATMOS|WEB-DL|WEBRIP|BLURAY|REMUX|HDTV)\b",
            " ",
            name,
            flags=re.ASCII,
        )
        name = re.sub(r"第\s*[0-9]+\s*[集话話期]", " ", name)
        name = re.sub(
            r"\b(MKV|MP4|AVI|TS|RMVB|MOV|FLV|WMV|M2TS)\b",
            " ",
            name,
            flags=re.ASCII,
        )
        name = re.sub(r"[-_.]+", " ", name)
        name = re.sub(r"\s+", " ", name).strip()
        if not name or _js_len(name) < 1:
            return None
        return {"idBody": "剧:" + name, "epSuffix": season + ep}

    def _dupVariantLabel(self, filePath):
        """组内版本标签（只做展示，不参与分组）：例如 1080p/mkv、2160p/mp4。"""
        base = _s(_posix_basename(_s(filePath)))
        no_strm = re.sub(r"\.strm\Z", "", base, flags=re.IGNORECASE)
        mi = re.search(r"(2160P|1080P|720P|480P|4K|8K)", no_strm, re.IGNORECASE)
        ext = os.path.splitext(no_strm)[1].replace(".", "", 1).lower()
        res = mi.group(1).lower() if mi else ""
        if not res and not ext:
            return ""
        return "/".join(x for x in (res, ext) if x)

    def _dupIdInfo(self, entry):
        for text in self._dupIdCandidates(entry):
            parsed = self._dupParseId(text)
            if parsed:
                return parsed
        return None

    def _dupGroupId(self, files):
        paths = sorted((_mget(f, "path") for f in files), key=_js_sort_key)
        payload = json.dumps([_js_str(p) for p in paths], ensure_ascii=False, separators=(",", ":"))
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()

    # ── 查重报告 / 账本 ────────────────────────────────────────────────────

    def _dupReportPath(self):
        return os.path.join(_store_dir(self.store), "dup_report.json")

    def _dupReadReport(self):
        try:
            with open(self._dupReportPath(), "r", encoding="utf-8", errors="replace") as fh:
                report = json.loads(fh.read())
            if (
                isinstance(report, dict)
                and report.get("schemaVersion") == DUP_SCHEMA_VERSION
                and isinstance(report.get("groups"), list)
            ):
                return report
            return None
        except Exception:
            return None

    def _dupApplyResultToReport(self, results=None):
        """B1：删除成功后把结果增量应用到报告快照并写回，避免重进页面时已删项复活。"""
        paths = set()
        for r in results or []:
            if isinstance(r, dict) and r.get("ok") is True and r.get("local") == "deleted":
                p = _s(r.get("path"))
                if p:
                    paths.add(p)
        if not paths:
            return False
        try:
            rep = self._dupReadReport()
            if not rep:
                return False
            changed = False
            new_groups = []
            for g in rep.get("groups", []):
                if not isinstance(g, dict) or not isinstance(g.get("files"), list):
                    new_groups.append(g)
                    continue
                before = len(g["files"])
                new_files = []
                for f in g["files"]:
                    fpath = _s(f.get("path")) if isinstance(f, dict) else ""
                    if fpath not in paths:
                        new_files.append(f)
                if len(new_files) != before:
                    changed = True
                    total = 0
                    for f in new_files:
                        if isinstance(f, dict):
                            total += js_number(f.get("size"), 0)
                    g["files"] = new_files
                    g["totalBytes"] = total
                else:
                    g["files"] = new_files
                if len(new_files) > 0:
                    new_groups.append(g)
            if not changed:
                return False
            rep["groups"] = new_groups
            atomic_write_text(self._dupReportPath(), _js_json(rep) + "\n")
            return True
        except Exception:
            return False

    def _dupDiskId(self, stat):
        if not stat:
            return ""
        dev = _stat_attr(stat, "st_dev", "dev", default=0)
        ino = _stat_attr(stat, "st_ino", "ino", default=0)
        mode = _stat_attr(stat, "st_mode", "mode", default=0)
        nlink = _stat_attr(stat, "st_nlink", "nlink", default=0)
        size = _stat_attr(stat, "st_size", "size", default=0)
        return ":".join(
            _js_str(x)
            for x in (dev, ino, mode, nlink, size, _st_mtime_ms(stat), _st_ctime_ms(stat))
        )

    def _dupLedgerPath(self):
        return self.store.strmRecordsFilePath()

    def _dupLedgerMtime(self):
        try:
            return _st_mtime_ms(os.stat(self._dupLedgerPath()))
        except Exception as err:
            if _is_enoent(err):
                return 0
            raise

    def _dupReadLedger(self, requirePresent=False):
        # Store 的通用读取吞解析错误；处理入口必须区分空账本与读取失败。
        try:
            with open(self._dupLedgerPath(), "r", encoding="utf-8", errors="replace") as fh:
                raw = json.loads(fh.read())
            if not isinstance(raw, dict):
                raise RuntimeError("记录格式无效")
            return raw
        except Exception as err:
            if not requirePresent and _is_enoent(err):
                return {}
            raise

    def _dupRoots(self, config):
        raw_mappings = config.get("strm_mappings") if isinstance(config, dict) else None
        mappings = raw_mappings if isinstance(raw_mappings, list) else []
        roots = []
        for m in mappings:
            if not isinstance(m, dict):
                continue
            if m.get("enabled") is False:
                continue
            target_dir = m.get("target_dir")
            if not _truthy(target_dir):
                continue
            root = os.path.abspath(_js_str(target_dir))
            if root == _path_parse_root(root):
                continue
            if self._authorizedLocalPath(root)[0] is None:
                continue
            roots.append(root)
        return roots

    def _dupTrackedFile(self, file, roots):
        if not any(pathWithinDirectory(root, file) for root in roots):
            return False
        trash = os.path.join(_store_dir(self.store), "trash")
        if pathWithinDirectory(trash, file):
            return False
        return re.search(r"\.strm\Z", file, re.IGNORECASE) is not None

    def _dupCoords(self, record, config, file):
        rec = record
        pickcode = _s(_first_truthy(_mget(rec, "pickcode"), _mget(rec, "pick_code"))).strip()
        source_cid = _nullish_str(_mget(rec, "source_cid")).strip()
        mapping_id = _s(_mget(rec, "mapping_id"))
        cloud_dir = _s(_mget(rec, "cloud_dir")).strip()
        target_dir = _s(_mget(rec, "target_dir"))
        # 目录 ID 不能唯一确定媒体；只有完整可信账本坐标才交给监听器。
        if (
            not re.fullmatch(r"[A-Za-z0-9]+", pickcode)
            or not re.fullmatch(r"[0-9]+", source_cid)
            or not cloud_dir
            or not mapping_id
        ):
            return None
        raw_mappings = config.get("strm_mappings") if isinstance(config, dict) else None
        mappings = raw_mappings if isinstance(raw_mappings, list) else []
        mapping = None
        for m in mappings:
            if not isinstance(m, dict):
                continue
            if m.get("enabled") is False:
                continue
            if _s(m.get("id")) != mapping_id:
                continue
            if not _truthy(m.get("target_dir")):
                continue
            if not pathWithinDirectory(m.get("target_dir"), file):
                continue
            mapping = m
            break
        if not mapping:
            return None
        source = _first_truthy(mapping.get("source_path"), mapping.get("source_name"))
        if source is None:
            source = "/"
        if relativeCloudSegments(source, cloud_dir) is None:
            return None
        if _nullish_str(mapping.get("source_cid")) != source_cid:
            return None
        return {
            "pickcode": pickcode,
            "source_cid": source_cid,
            "mapping_id": mapping_id,
            "cloud_dir": cloud_dir,
            "target_dir": target_dir,
            "name": "",
            "dup_exact": True,
        }

    async def _dupScanCurrent(self, config=_UNDEFINED):
        if config is _UNDEFINED:
            config = self.store.getConfig()
        ledger_mtime = self._dupLedgerMtime()
        raw = self._dupReadLedger()
        roots = self._dupRoots(config)
        entries = {}
        orphan_ledger = {"count": 0, "samples": []}
        orphan_other = {
            "count": 0,
            "nonRegular": 0,
            "hardLink": 0,
            "realpathMismatch": 0,
            "lstatError": 0,
            "realpathError": 0,
        }

        def skip_other(reason):
            orphan_other["count"] += 1
            orphan_other[reason] = orphan_other.get(reason, 0) + 1

        index = 0
        for record in raw.values():
            if not isinstance(record, dict):
                continue
            rec_path = record.get("path")
            if not isinstance(rec_path, str) or not os.path.isabs(rec_path):
                continue
            file = os.path.abspath(rec_path)
            if rec_path != file or not self._dupTrackedFile(file, roots):
                continue
            e = entries.get(file)
            if e:
                e["records"].append(record)
                continue
            try:
                stat = await asyncio.to_thread(os.lstat, file)
            except Exception as err:
                if _is_enoent(err):
                    orphan_ledger["count"] += 1
                    if len(orphan_ledger["samples"]) < 3:
                        orphan_ledger["samples"].append(file)
                else:
                    skip_other("lstatError")
                continue
            if not _stat_is_file(stat):
                skip_other("nonRegular")
                continue
            if _stat_attr(stat, "st_nlink", "nlink", default=0) != 1:
                skip_other("hardLink")
                continue
            try:
                real = os.path.realpath(file, strict=True)
            except Exception:
                skip_other("realpathError")
                continue
            if real != file:
                skip_other("realpathMismatch")
                continue
            e = {
                "path": file,
                "size": _stat_attr(stat, "st_size", "size", default=0),
                "mtime": _st_mtime_ms(stat),
                "diskId": self._dupDiskId(stat),
                "records": [record],
            }
            entries[file] = e
            index += 1
            if index % 200 == 0:
                await asyncio.sleep(0)

        # 各种判据只是内部分桶，同一文件出现在多个桶时合并，外部不暴露类型码。
        parent = {}
        flags = {}
        buckets = {}

        def find(key):
            p = key
            while parent.get(p) != p:
                p = parent.get(p)
            while parent.get(key) != key:
                nxt = parent.get(key)
                parent[key] = p
                key = nxt
            return p

        def bucket(type_, key, file):
            if not _truthy(key):
                return
            tag = _js_json([type_, key])
            if tag not in buckets:
                buckets[tag] = {"type": type_, "paths": {}}
            buckets[tag]["paths"][file] = True

        index = 0
        for e in entries.values():
            epath = e["path"]
            parent[epath] = epath
            pickcodes = set()
            for r in e["records"]:
                pc = _s(_first_truthy(_mget(r, "pickcode"), _mget(r, "pick_code")))
                if pc:
                    pickcodes.add(pc)
            e["pickcode"] = next(iter(pickcodes)) if len(pickcodes) == 1 else ""
            if len(e["records"]) > 1:
                flags[epath] = {"path"}
            bucket("path", self._dupNormalizePath(epath), epath)
            bucket("source", e["pickcode"], epath)
            record = e["records"][0]
            cands = [r for r in roots if pathWithinDirectory(r, epath)]
            cands.sort(key=lambda r: _js_len(r), reverse=True)
            root = cands[0] if cands else None
            id_info = self._dupIdInfo({
                "path": epath,
                "root": root,
                "name": _mget(record, "name"),
                "cloudPath": _mget(record, "cloud_path"),
                "rel": _mget(record, "rel"),
            })
            if id_info:
                bucket("number", _js_json([id_info.get("idBody"), id_info.get("epSuffix")]), epath)
            try:
                text = await asyncio.to_thread(_read_text_replace, epath)
                fingerprint = hashlib.sha1(self._dupNormalizeStrm(text).encode("utf-8")).hexdigest()
                bucket("content", fingerprint, epath)
            except Exception:
                # 不可读正文不参与指纹分桶
                pass
            index += 1
            if index % 200 == 0:
                await asyncio.sleep(0)

        def connect(paths, type_):
            if len(paths) < 2:
                return
            first = find(paths[0])
            for file in paths:
                parent[find(file)] = first
                if file not in flags:
                    flags[file] = set()
                flags[file].add(type_)

        for b in list(buckets.values()):
            type_ = b["type"]
            paths = list(b["paths"].keys())
            if type_ != "content":
                connect(paths, type_)
                continue
            # 归一化正文相同但已知 pickcode 不同，不按内容合并。
            known = set()
            for f in paths:
                pc = entries.get(f, {}).get("pickcode")
                if _truthy(pc):
                    known.add(pc)
            if len(known) <= 1:
                connect(paths, type_)
            else:
                by_pickcode = {}
                for f in paths:
                    pc = entries.get(f, {}).get("pickcode")
                    by_pickcode.setdefault(pc, []).append(f)
                for files in by_pickcode.values():
                    connect(files, type_)

        components = {}
        for e in entries.values():
            if e["path"] not in flags:
                continue
            root = find(e["path"])
            components.setdefault(root, []).append(e)
        groups = []
        for component in components.values():
            component.sort(key=functools.cmp_to_key(lambda a, b: _locale_compare(a["path"], b["path"])))
            files = []
            for e in component:
                files.append({
                    "path": e["path"],
                    "size": e["size"],
                    "mtime": e["mtime"],
                    "hasCoords": bool(self._dupUnambiguousCoords(e["records"], config, e["path"])),
                    "variant": self._dupVariantLabel(e["path"]),
                })
            evidence = set()
            for e in component:
                evidence.update(flags.get(e["path"], set()))
            n = len(files)
            if n == 1:
                note = "同一个本地路径重复入库"
            elif len(evidence) != 1:
                note = f"{n} 个文件可能重复"
            elif "number" in evidence:
                note = f"{n} 个文件指向同一部片"
            elif "source" in evidence:
                note = f"{n} 个文件指向同一个网盘文件"
            elif "content" in evidence:
                note = f"{n} 个文件内容相同"
            else:
                note = f"{n} 个文件的路径相同"
            total_bytes = 0
            for f in files:
                total_bytes += f["size"]
            groups.append({
                "groupKey": self._dupGroupId(files),
                "note": note,
                "files": files,
                "totalBytes": total_bytes,
            })
        groups.sort(key=functools.cmp_to_key(lambda a, b: _locale_compare(a["groupKey"], b["groupKey"])))
        if ledger_mtime != self._dupLedgerMtime() or _js_json(raw) != _js_json(self._dupReadLedger()):
            raise RuntimeError("扫描期间记录变化，请重试")
        report = {
            "schemaVersion": DUP_SCHEMA_VERSION,
            "scannedAt": iso_now(),
            "ledgerMtime": ledger_mtime,
            "scannedFiles": len(entries),
            "orphanLedger": orphan_ledger,
            "orphanOther": orphan_other,
            "groups": groups,
        }
        return {"report": report, "entries": entries, "raw": raw}

    def _dupUnambiguousCoords(self, records, config, file):
        all_coords = [self._dupCoords(r, config, file) for r in records]
        if not all_coords or not all_coords[0]:
            return None
        first_json = _js_json(all_coords[0])
        for c in all_coords:
            if not c or _js_json(c) != first_json:
                return None
        return all_coords[0]

    async def dupScan(self):
        if getattr(self, "_dupBusy", False):
            return error("查重任务正在执行，请稍候")
        config = _get_cfg(self.store)
        if config.get("enabled") is not True:
            return error("应用未启用：请先在设置 →「运行」里打开总开关，再扫描查重")
        if config.get("dup_enabled") is False:
            return error("查重功能未启用")
        self._dupBusy = True
        try:
            scan = await self._dupScanCurrent(config)
            report = scan["report"]
            atomic_write_text(self._dupReportPath(), _js_json(report) + "\n")
            self.recordLog(
                f"查重扫描完成：检查 {_js_str(report.get('scannedFiles'))} 个本地文件，发现 {len(report.get('groups') or [])} 组",
                "INFO", "SYSTEM",
            )
            return ok(report)
        except Exception as err:
            return error("查重扫描失败：" + _err_text(err))
        finally:
            self._dupBusy = False

    async def dupExecute(self, payload=None):
        if getattr(self, "_dupBusy", False):
            return error("查重任务正在执行，请稍候")
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        # B3/R4-1：有文件正在重传时不动查重（删本地源会让事务中途失败）
        if self._journalEnabled() and len(self._retransferBusyPaths()) > 0:
            return error("有文件正在重传，请等重传完成后再执行查重删除")
        # 严格拒绝旧请求契约，旧页面的预览请求绝不能变成实际移动。
        payload_obj = payload if isinstance(payload, dict) else None
        payload_keys = list(payload_obj.keys()) if payload_obj is not None else []
        unknown_key = any(k != "items" and k != "scope" for k in payload_keys)
        if (
            payload_obj is None
            or unknown_key
            or not isinstance(payload_obj.get("items"), list)
            or len(payload_obj.get("items")) == 0
        ):
            return error("页面版本过旧，请刷新后再试")
        items = payload_obj["items"]
        if len(items) > 50:
            return error("单次最多 50 个，请分批处理")
        self._dupBusy = True
        try:
            scan = await self._dupScanCurrent()
            report = scan["report"]
            entries = scan["entries"]
            raw = scan["raw"]
            limit = max(1, min(50, int(len(raw) * 0.02)))
            if len(items) > limit:
                return error(f"单次最多 {limit} 个，请分批处理")
            # 2026-12-08：批量必须由用户当面选择作用范围，缺省/非法一律拒绝（不允许默认继承全局反向删除开关）
            raw_scope = payload_obj.get("scope", _UNDEFINED)
            if len(items) > 1 and raw_scope != "local" and raw_scope != "cloud":
                return error("请先选择删除范围：仅本地，或本地+网盘")
            if raw_scope is not _UNDEFINED and raw_scope != "local" and raw_scope != "cloud":
                return error("删除范围取值非法，请选择「仅本地」或「本地+网盘」")
            if raw_scope == "cloud" and _get_cfg(self.store).get("strm_reverse_delete") is not True:
                return error("当前未开启联动删网盘，无法连带删除网盘；请改为仅删本地")
            scope_local_only = raw_scope == "local"
            self._dupQueueBegin(items)
            groups = {}
            for g in report.get("groups", []):
                if not isinstance(g, dict):
                    continue
                gfiles = g.get("files") if isinstance(g.get("files"), list) else []
                groups[g.get("groupKey")] = {_mget(f, "path") for f in gfiles}
            prev_report = self._dupReadReport()
            prev_groups = (prev_report.get("groups") if prev_report else None) or []
            previous = {}
            for g in prev_groups:
                if isinstance(g, dict) and isinstance(g.get("files"), list):
                    previous[g.get("groupKey")] = {_mget(f, "path") for f in g["files"]}

            def current_group(key, file):
                if key in groups and file in groups[key]:
                    return True
                old = previous.get(key)
                if not old or file not in old:
                    return False
                for gset in groups.values():
                    if file in gset and all(p in old for p in gset):
                        return True
                return False

            seen = set()
            results = []

            def code_of(r):
                if "仅支持绝对路径" in r:
                    return "invalid_path"
                if "任务在运行" in r:
                    return "busy"
                if "历史删除记录" in r:
                    return "blocked_history"
                if "不在启用的 STRM 输出目录" in r:
                    return "not_tracked"
                return "rejected"

            def make_reject(input_path):
                def reject(reason):
                    rs = _js_str(reason)
                    results.append({
                        "path": input_path,
                        "ok": False,
                        "local": "failed",
                        "cloud": "n/a",
                        "reason": reason,
                        "code": code_of(rs),
                    })
                    self._dupQueueSettle(results[-1])
                    # 拦截（条件不满足放弃删除）不得静默：交给聚合器，同类原因一轮只落一条
                    skip_code = "S_DUP_" + (_js_str(code_of(rs)) or "rejected").upper()
                    _maybe_call(self, "_skipTrace", "DUP", "查重删除", input_path, skip_code, rs)
                return reject

            for item in items:
                input_path = item.get("path") if isinstance(item, dict) and isinstance(item.get("path"), str) else ""
                group_key = item.get("groupKey") if isinstance(item, dict) and isinstance(item.get("groupKey"), str) else ""
                reject = make_reject(input_path)
                if (
                    not os.path.isabs(input_path)
                    or os.path.abspath(input_path) != input_path
                    or re.search(r"\.strm\Z", input_path, re.IGNORECASE) is None
                ):
                    reject("仅支持绝对路径的 .strm 文件")
                    continue
                if input_path in seen:
                    reject("同一路径重复提交")
                    continue
                seen.add(input_path)
                try:
                    stat = os.lstat(input_path)
                    if (
                        not _stat_is_file(stat)
                        or _stat_attr(stat, "st_nlink", "nlink", default=0) != 1
                        or os.path.realpath(input_path, strict=True) != input_path
                    ):
                        reject("不是可移除的普通文件（符号链接或硬链接）")
                        continue
                    config = _get_cfg(self.store)
                    if config.get("dup_enabled") is False or not self._dupTrackedFile(input_path, self._dupRoots(config)):
                        reject("不在启用的 STRM 输出目录")
                        continue
                    if getattr(self, "_strmBusy", False):
                        reject("当前有同步任务在运行，等它结束后再试")
                        continue
                    worker = getattr(self, "_uploadWorker", None)
                    if worker is not None and worker.active():
                        reject("当前有上传任务在运行，等它结束后再试")
                        continue
                    if self._projectionBlocked(input_path):
                        reject("该文件有历史删除记录，先到查重页「排除清单」里移除对应记录再试")
                        continue
                    if not current_group(group_key, input_path):
                        reject("分组已变化，请重新扫描")
                        continue
                    entry = entries.get(input_path)
                    if self._dupDiskId(stat) != entry.get("diskId"):
                        reject("文件状态已变化，请重新扫描")
                        continue
                    ledger = self._dupLedgerSnapshot(input_path)
                    ledger_records = [pair[1] for pair in ledger]
                    if _js_json(ledger_records) != _js_json(entry.get("records")):
                        reject("记录条目变化，请重新扫描")
                        continue
                    coords = self._dupUnambiguousCoords(ledger_records, config, input_path)
                    # 安全默认：只有明确选「本地+网盘」才把网盘交给反向删除；
                    # 单条提交没带范围时一律按「仅本地」处理（否则会把查重的「只清本地」变成删网盘）
                    no_cloud = raw_scope != "cloud" or (
                        isinstance(item, dict) and item.get("noCloud") is True
                    )
                    self._dupQueueMark(input_path, "deleting_local")
                    applied = self._dupExecuteApply({
                        "path": input_path,
                        "groupKey": group_key,
                        "coords": coords,
                        "diskId": entry.get("diskId"),
                        "reverse": config.get("strm_reverse_delete") is True,
                        "noCloud": no_cloud,
                    })
                    results.append(applied)
                    self._dupQueueSettle(applied)
                except Exception as err:
                    if _is_enoent(err):
                        reject("文件不存在")
                    else:
                        msg = _err_text(err)
                        reject(msg if msg else "无法读取文件状态")
            summary = {
                "localDeleted": sum(1 for r in results if r.get("local") == "deleted"),
                "cloudQueued": sum(1 for r in results if r.get("cloud") == "pending"),
                "failed": sum(1 for r in results if r.get("ok") is False),
            }
            _maybe_call(self, "_flushSkipTrace", "查重")
            # B1：报告快照回写已删项（与账本同一步成功后落盘）；B4：有云端删除排队时清确认队列的网盘实况缓存
            self._dupApplyResultToReport(results)
            if any(r.get("cloud") == "pending" for r in results):
                cache = getattr(self, "_confirmCloudCache", None)
                if cache is not None:
                    cache.clear()
            return ok({
                "results": results,
                "scope": "local" if scope_local_only else ("cloud" if raw_scope == "cloud" else "default"),
                "summary": summary,
            })
        except Exception as err:
            return error("查重处理失败：" + _err_text(err))
        finally:
            self._dupQueueEnd()
            self._dupBusy = False

    async def dupPruneOrphans(self):
        """移除失效记录：账本里本地文件已不存在（ENOENT）的条目删掉。"""
        file = self._dupLedgerPath()
        try:
            raw = self._dupReadLedger(True)
        except Exception as err:
            if _is_enoent(err):
                return ok({"removed": 0, "remaining": 0})
            return error("读取记录失败：" + _err_text(err))
        config = _get_cfg(self.store)
        roots = self._dupRoots(config)
        removed = []
        for key in list(raw.keys()):
            rec = raw.get(key)
            p = _s(rec.get("path")) if isinstance(rec, dict) else ""
            if not p or not os.path.isabs(p):
                continue
            full = os.path.abspath(p)
            if not self._dupTrackedFile(full, roots):
                continue
            try:
                await asyncio.to_thread(os.lstat, full)
            except Exception as err:
                if _is_enoent(err):
                    raw.pop(key, None)
                    removed.append(full)
        if not removed:
            self._dupResetOrphanReport()
            return ok({"removed": 0, "remaining": len(raw)})
        tmp = file + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(_js_json_pretty(raw))
            os.replace(tmp, file)
        except Exception as err:
            try:
                os.unlink(tmp)
            except Exception:
                # 忽略
                pass
            return error("清理失效记录失败：" + _err_text(err))
        try:
            self._dupAuditAppend({"at": iso_now(), "action": "orphan_prune", "count": len(removed)})
        except Exception:
            # 审计失败不影响清理
            pass
        self._dupResetOrphanReport()
        return ok({"removed": len(removed), "remaining": len(raw)})

    def _dupResetOrphanReport(self):
        """清理后把缓存报告里的失效计数归零，刷新即可看到「另有 0 条」"""
        try:
            rep = self._dupReadReport()
            if not rep:
                return
            rep["orphanLedger"] = {"count": 0, "samples": []}
            atomic_write_text(self._dupReportPath(), _js_json(rep) + "\n")
        except Exception:
            # 忽略：报告更新失败不影响清理结果
            pass

    async def dupReport(self):
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        report = self._dupReadReport()
        if report:
            return ok(report)
        if not os.path.exists(self._dupReportPath()):
            return error("尚未查重，请先扫描")
        return await self.dupScan()

    # ── STRM 记录读写状态 ──────────────────────────────────────────────────

    def _getStrmRecords(self):
        t_perf = now_ms() if PERF.get("on") else 0
        try:
            # 顶层 + 每条记录各拷贝一层：调用方会改记录字段，不能直接改缓存对象。
            src = self.store.getStrmRecords()
            out = {}
            for key in list(src.keys()):
                rec = src[key]
                out[key] = dict(rec) if isinstance(rec, dict) else rec
            return out
        except Exception as err:
            print(f"[STRM] 读取记录失败：{_err_text(err)}", flush=True)
            return {}
        finally:
            if t_perf:
                perfAdd("recordsReadMs", "recordsReadN", t_perf)

    def _saveStrmRecords(self, records):
        """台账写盘。返回 boolean：调用方可据此决定要不要继续下一步（B1 起失败必须可见）。"""
        t_perf = now_ms() if PERF.get("on") else 0
        try:
            self.store.saveStrmRecords(records)
            return True
        except Exception as err:
            self._noteLedgerWriteFailure(err)
            return False
        finally:
            if t_perf:
                perfAdd("recordsWriteMs", "recordsWriteN", t_perf)

    def _noteLedgerWriteFailure(self, err):
        """台账写失败：计数 + 一条 ERROR 日志，界面状态行会显示，绝不静默。"""
        message = _err_text(err, "未知错误")
        failures = (getattr(self, "_ledgerWriteFailures", 0) or 0) + 1
        self._ledgerWriteFailures = failures
        self._ledgerWriteLastError = message
        self._ledgerWriteLastAt = now_ms()
        print(f"[STRM] 保存记录失败（第 {failures} 次）：{message}", flush=True)
        try:
            self.recordLog(
                "记录写入失败（第 " + str(failures) + " 次）：" + message + "；本次改动没落盘，下次同步会重试",
                "ERROR", "STRM",
            )
        except Exception:
            # 日志再失败也不放大
            pass

    def _ledgerWriteStatus(self):
        """台账写入状态（界面/接口读取）。"""
        failures = getattr(self, "_ledgerWriteFailures", 0)
        last_error = getattr(self, "_ledgerWriteLastError", "")
        last_at = getattr(self, "_ledgerWriteLastAt", 0)
        if _truthy(last_at):
            last_at_text = iso_from_ms(int(js_number(last_at, 0)))
        else:
            last_at_text = ""
        return {
            "failures": failures,
            "last_error": last_error,
            "last_at": last_at_text,
        }

    # ── B1 事务记录：开关关闭时全部退化为 no-op ─────────────────────────────

    def _journalEnabled(self):
        return False  # 重传记录功能已移除，操作记录恒关

    def _journalBegin(self, id, payload=None):
        if not self._journalEnabled():
            return {"ok": True, "disabled": True, "gen": 0, "id": _s(id)}
        try:
            return self._retransferJournal.begin(id, payload)
        except Exception as err:
            txt = _err_text(err)
            self.recordLog("操作记录写入失败：" + txt + "（本次重传按原流程继续）", "ERROR", "STRM")
            return {"ok": False, "error": txt}

    def _journalUpdate(self, id, state, patch=None):
        if not self._journalEnabled():
            return {"ok": True, "disabled": True}
        try:
            return self._retransferJournal.update(id, state, patch)
        except Exception as err:
            txt = _err_text(err)
            self.recordLog("操作记录更新失败：" + txt, "ERROR", "STRM")
            return {"ok": False, "error": txt}

    def _journalStage(self, id, patch=None):
        if not self._journalEnabled():
            return {"ok": True, "disabled": True}
        try:
            return self._retransferJournal.stage(id, patch)
        except Exception as err:
            txt = _err_text(err)
            self.recordLog("操作记录暂存失败：" + txt, "ERROR", "STRM")
            return {"ok": False, "error": txt}

    def _beginRetransfer(self, filePath, meta=None):
        """B2：开启一条重传事务（落盘成功才允许后续动网盘）。"""
        alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
        suffix = "".join(alphabet[b % 36] for b in os.urandom(6))
        id = "rt-" + str(now_ms()) + "-" + suffix
        payload = {"file": _s(filePath), "started_at": now_ms()}
        if isinstance(meta, dict):
            payload.update(meta)
        res = self._journalBegin(id, payload)
        if _truthy(res) and isinstance(res, dict) and res.get("ok") is not False:
            res["id"] = id
        return res

    def _stageRetransfer(self, id, state, patch=None):
        if not id:
            return {"ok": True, "skipped": True}
        payload = {"state": _s(state)}
        if isinstance(patch, dict):
            payload.update(patch)
        return self._journalStage(id, payload)

    def _finishRetransfer(self, id, patch=None):
        if not id or not self._journalEnabled():
            return {"ok": True, "disabled": True}
        try:
            return self._retransferJournal.finish(id, patch if _truthy(patch) else {})
        except Exception as err:
            self.recordLog("操作记录收尾失败：" + _err_text(err), "ERROR", "STRM")
            return {"ok": False}

    def _failRetransfer(self, id, reason=None):
        if not id or not self._journalEnabled():
            return {"ok": True, "disabled": True}
        try:
            return self._retransferJournal.fail(id, reason)
        except Exception as err:
            self.recordLog("操作记录置失败状态出错：" + _err_text(err), "ERROR", "STRM")
            return {"ok": False}

    def _reconcileRetransfers(self):
        """启动对账：把上次没走完的事务标出来（只记录，不动网盘、不动台账）。"""
        if not self._journalEnabled():
            return {"checked": 0, "disabled": True}
        open_entries = []
        # K3：对账不只逐条标 interrupted，最后给一条汇总，让人知道要不要人工看一眼
        try:
            open_entries = self._retransferJournal.list({"open": True})
        except Exception as err:
            txt = _err_text(err)
            self.recordLog("重启对账读取事务失败：" + txt, "ERROR", "STRM")
            return {"checked": 0, "error": txt}
        for entry in open_entries:
            try:
                self._retransferJournal.update(
                    _mget(entry, "id"),
                    _mget(entry, "state"),
                    {"recovered_at": now_ms(), "interrupted": True},
                )
            except Exception:
                # 单条标记失败不影响其它
                pass
            try:
                self.recordLog(
                    "重启发现未完成的重传：" + _s(_first_truthy(_mget(entry, "file"), _mget(entry, "id")))
                    + "，停在 " + _s(_mget(entry, "state"))
                    + " 阶段（未做任何网盘操作，请人工确认）",
                    "WARN", "STRM",
                )
            except Exception:
                print(
                    "[STRM] 重启发现未完成重传：" + _s(_mget(entry, "id"))
                    + " @ " + _s(_mget(entry, "state")),
                    flush=True,
                )
        if open_entries:
            self.recordLog(
                f"启动对账：发现 {len(open_entries)} 条未完成的重传，已标为中断（不会自动重传，需要时请手动重跑）",
                "WARN", "STRM",
            )
        return {"checked": len(open_entries)}

    def _retransferBusyPaths(self):
        """B3：当前未完成重传涉及的本地路径（开关关闭时恒为空集）。"""
        out = set()
        try:
            current = now_ms()
            in_flight = getattr(self, "_retransferInFlight", None) or {}
            for p, until in list(in_flight.items()):
                key = _s(p)
                if not key:
                    continue
                if js_number(until, 0) > current:
                    out.add(key)
                else:
                    in_flight.pop(key, None)
        except Exception:
            # 内存集合异常也继续看操作记录
            pass
        if self._journalEnabled():
            try:
                for e in self._retransferJournal.list({"open": True}):
                    p = _s(_mget(e, "file"))
                    if p:
                        out.add(p)
            except Exception:
                # 读不到就当没有：不因为事务文件坏了把同步整个卡死
                pass
        return out

    def _markRetransferBusy(self, filePath):
        """标记「这条正在重传」：重传窗口前后各调一次（与事务记录开关无关）。"""
        key = _s(filePath)
        if not key:
            return
        in_flight = getattr(self, "_retransferInFlight", None)
        if in_flight is None:
            in_flight = {}
            self._retransferInFlight = in_flight
        in_flight[key] = now_ms() + 10 * 60 * 1000

    def _clearRetransferBusy(self, filePath):
        key = _s(filePath)
        if not key:
            return
        in_flight = getattr(self, "_retransferInFlight", None)
        if isinstance(in_flight, dict):
            in_flight.pop(key, None)

    def _setRebuildGuard(self, paths, hours=None):
        """B3/R6：给路径打 24 小时「待重建保护」（期间不自动删网盘）。"""
        path_list = paths if isinstance(paths, list) else [paths]
        h = js_number(hours, 0)
        span = (h if h > 0 else 24) * 60 * 60 * 1000
        until = now_ms() + span
        try:
            records = self._getStrmRecords()
            changed = 0
            for raw in path_list:
                target = _s(raw)
                try:
                    target = os.path.abspath(target)
                except Exception:
                    pass
                for key in list(records.keys()):
                    rec = records[key]
                    if not _truthy(rec):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    rec_path = _s(rec.get("path"))
                    resolved = rec_path
                    try:
                        resolved = os.path.abspath(resolved)
                    except Exception:
                        pass
                    if resolved != target:
                        continue
                    rec["rebuild_guard_until"] = until
                    changed += 1
            if changed:
                self._saveStrmRecords(records)
            return changed
        except Exception:
            return 0

    def _clearRebuildGuard(self, paths):
        """B3/R6-2：重传提交后清掉该路径的重建保护（身份已换新，保护失去意义）。"""
        path_list = paths if isinstance(paths, list) else [paths]
        try:
            records = self._getStrmRecords()
            changed = 0
            for raw in path_list:
                target = _s(raw)
                try:
                    target = os.path.abspath(target)
                except Exception:
                    pass
                for key in list(records.keys()):
                    rec = records[key]
                    if not _truthy(rec):
                        continue
                    if not isinstance(rec, dict):
                        continue
                    if not _truthy(rec.get("rebuild_guard_until")):
                        continue
                    resolved = _s(rec.get("path"))
                    try:
                        resolved = os.path.abspath(resolved)
                    except Exception:
                        pass
                    if resolved != target:
                        continue
                    rec.pop("rebuild_guard_until", None)
                    changed += 1
            if changed:
                self._saveStrmRecords(records)
            return changed
        except Exception:
            return 0

    def _journalStatsSafe(self):
        try:
            return self._retransferJournal.stats()
        except Exception as err:
            return {"total": 0, "open": 0, "byState": {}, "load_error": _err_text(err)}

    def _journalTransient(self, id):
        if not self._journalEnabled():
            return False
        try:
            return self._retransferJournal.transient(id)
        except Exception:
            return False

    def retransferJournal(self, payload=None):
        """事务记录只读接口（界面/排障用）。"""
        data = payload if _truthy(payload) else {}
        enabled = self._journalEnabled()
        stats = {"total": 0, "open": 0, "byState": {}, "load_error": ""}
        entries = []
        if enabled:
            try:
                stats = self._retransferJournal.stats()
                open_flag = isinstance(data, dict) and data.get("open") is True
                entries = self._retransferJournal.list({"open": open_flag, "limit": 500})
            except Exception as err:
                if isinstance(stats, dict):
                    stats["load_error"] = _err_text(err)
        return ok({
            "enabled": enabled,
            "stats": stats,
            "entries": entries,
            "ledger_write": self._ledgerWriteStatus(),
        })

    # ── 查重第 3 批：抑制清单、回收区、还原、审计 ─────────────────────────

    def _dupSuppressFile(self):
        d = _store_dir(self.store)
        return os.path.join(d, "strm_projection_suppress.json") if d else ""

    def _dupSuppressRead(self):
        file = self._dupSuppressFile()
        if not file:
            return {"entries": []}
        try:
            stat = os.stat(file)
        except Exception:
            return {"entries": []}
        mtime_ms = _st_mtime_ms(stat)
        size = _stat_attr(stat, "st_size", "size", default=0)
        cache = getattr(self, "_dupSuppressCache", None)
        if (
            isinstance(cache, dict)
            and cache.get("file") == file
            and cache.get("mtimeMs") == mtime_ms
            and cache.get("size") == size
        ):
            return cache.get("data")
        data = {"entries": []}
        try:
            with open(file, "r", encoding="utf-8", errors="replace") as fh:
                parsed = json.loads(fh.read())
            if isinstance(parsed, dict) and isinstance(parsed.get("entries"), list):
                data = {
                    "entries": [
                        e for e in parsed["entries"]
                        if isinstance(e, dict) and isinstance(e.get("path"), str)
                    ]
                }
        except Exception:
            _maybe_call(self, "_probe", "suppress_read")
            # 坏文件按空处理
        self._dupSuppressCache = {"file": file, "mtimeMs": mtime_ms, "size": size, "data": data}
        return data

    def _dupSuppressWrite(self, data):
        file = self._dupSuppressFile()
        if not file:
            return False
        payload = {}
        if isinstance(data, dict) and "entries" in data:
            payload["entries"] = data["entries"]
        payload["updatedAt"] = iso_now()
        tmp = file + ".tmp-" + str(os.getpid())
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(_js_json_pretty(payload) + "\n")
            os.replace(tmp, file)
        except Exception:
            try:
                os.unlink(tmp)
            except Exception:
                _maybe_call(self, "_probe", "tmp_cleanup")
                # 清理失败忽略
            raise
        self._dupSuppressCache = None
        return True

    def _dupSuppressAdd(self, filePath, groupKey, handoff=None):
        """第 1 步：写抑制清单（投影侧据此不再重建）。"""
        key = os.path.abspath(_js_str(filePath))
        data = self._dupSuppressRead()
        entries = [e for e in data.get("entries", []) if _entry_resolved(e) != key]
        entry = {
            "path": key,
            "reason": "dup_execute_trash",
            "at": iso_now(),
            "groupKey": _s(groupKey),
        }
        if isinstance(handoff, dict):
            entry.update(handoff)
        entries.append(entry)
        if not self._dupSuppressWrite({"entries": entries}):
            raise RuntimeError("排除清单不可写")
        self._dualWriteProjection(key, "held", {"reason": "查重产物，先留着"})

    def _dupSuppressRemove(self, filePath):
        key = os.path.abspath(_js_str(filePath))
        data = self._dupSuppressRead()
        entries = [e for e in data.get("entries", []) if _entry_resolved(e) != key]
        if len(entries) == len(data.get("entries", [])):
            return False
        self._dupSuppressWrite({"entries": entries})
        self._dualWriteProjection(key, "live", {"reason": "抑制解除"})
        return True

    def _dupSuppressMarkCloud(self, filePath, state):
        """网盘删除拿到确定结果后回写抑制清单：pending → deleted/absent/unresolved。"""
        key = os.path.abspath(_js_str(filePath))
        data = self._dupSuppressRead()
        entry = None
        for e in data.get("entries", []):
            if _entry_resolved(e) == key:
                entry = e
                break
        if entry is None:
            return False
        entry["cloudDelete"] = _s(state)
        entry["cloud_checked_at"] = iso_now()
        self._dupSuppressWrite({"entries": data.get("entries", [])})
        return True

    def _dupSuppressPruneTest(self):
        """只清理明确是测试残留的抑制项；真实媒体一律不动。"""
        data = self._dupSuppressRead()
        kept = []
        removed = []
        for e in data.get("entries", []):
            p = _s(_mget(e, "path"))
            if _DUP_TEST_RE.search(p):
                removed.append(p)
            else:
                kept.append(e)
        if removed and not self._dupSuppressWrite({"entries": kept}):
            return {"ok": False, "removed": 0, "kept": len(kept), "removedPaths": []}
        return {
            "ok": True,
            "removed": len(removed),
            "kept": len(kept),
            "removedPaths": removed,
        }

    def _dupSuppressedEntry(self, filePath):
        key = os.path.abspath(_js_str(filePath))
        for e in self._dupSuppressRead().get("entries", []):
            if _entry_resolved(e) == key:
                return e
        return None

    def _dupSuppressCheck(self, filePath):
        key = os.path.abspath(_js_str(filePath))
        for e in self._dupSuppressRead().get("entries", []):
            if _entry_resolved(e) == key:
                return True
        return False

    def _dupLedgerSnapshot(self, filePath):
        records = self._getStrmRecords() or {}
        pairs = []
        for key in list(records.keys()):
            record = records[key]
            if isinstance(record, dict) and _s(record.get("path")) == filePath:
                pairs.append([key, json.loads(_js_json(record))])
        return pairs

    def dupClearPreview(self):
        """清理查重历史前的预览：要清多少、关键文件各多少条。"""
        try:
            report = self._dupReadReport()
            groups = report.get("groups") if isinstance(report, dict) and isinstance(report.get("groups"), list) else []
            total_files = 0
            for g in groups:
                if isinstance(g, dict) and isinstance(g.get("files"), list):
                    total_files += len(g["files"])
            audit = self._dupAuditCount()
            guard = self._dupClearGuardStats()
            return ok({
                "groups": len(groups),
                "files": total_files,
                "audit": audit,
                "suppress": guard["抑制清单"]["entries"],
                "guard": guard,
            })
        except Exception as err:
            return error("读取查重历史失败：" + _err_text(err))

    def _dupClearGuardFiles(self):
        d = _store_dir(self.store)
        return [
            ["抑制清单", self._dupSuppressFile()],
            ["上传台账", os.path.join(d, "p115assistant_upload_records.json")],
            ["意图台账", os.path.join(d, "strm_delete_intents.json")],
            ["墓碑", os.path.join(d, "strm_delete_tombstones.json")],
            ["重传记录", os.path.join(d, "retransfer_journal.json")],
        ]

    def _dupClearGuardStats(self):
        out = {}
        for name, file in self._dupClearGuardFiles():
            hash_val = ""
            entries = 0
            try:
                with open(file, "rb") as fh:
                    buf = fh.read()
                hash_val = hashlib.sha256(buf).hexdigest()
                try:
                    text = buf.decode("utf-8", errors="replace")
                    parsed = json.loads(text)
                    if isinstance(parsed, (dict, list)):
                        if isinstance(parsed, list):
                            entries = len(parsed)
                        else:
                            ent = parsed.get("entries")
                            if _truthy(ent) and isinstance(ent, (dict, list)):
                                entries = len(ent)
                            else:
                                entries = len(parsed.keys())
                except Exception:
                    text = buf.decode("utf-8", errors="replace")
                    entries = sum(1 for line in text.split("\n") if line)
            except Exception:
                hash_val = ""
            out[name] = {"file": file, "hash": hash_val, "entries": entries}
        return out

    def dupClearHistory(self):
        """清理查重历史：清 dup_report.json + dup_audit.ndjson；5 类关键文件有任何变化就回滚报错。"""
        report_file = self._dupReportPath()
        audit_file = self._dupAuditFile()
        if not report_file or not audit_file:
            return error("数据目录不可用，无法清理")
        before = self._dupClearGuardStats()
        groups = 0
        files = 0
        try:
            r = self._dupReadReport()
            if isinstance(r, dict) and isinstance(r.get("groups"), list):
                groups = len(r["groups"])
                for g in r["groups"]:
                    if isinstance(g, dict) and isinstance(g.get("files"), list):
                        files += len(g["files"])
        except Exception:
            _maybe_call(
                self, "_skipTrace", "DUP", "清理查重历史", "", "S_DUP_CLEAR_READ",
                "读取查重结果失败，按 0 条处理",
            )
            # 读失败按 0 处理
        audit_n = self._dupAuditCount()
        backup = {}
        for f in (report_file, audit_file):
            try:
                with open(f, "rb") as fh:
                    backup[f] = fh.read()
            except Exception:
                backup[f] = None

        def write_atomic(target, text):
            tmp = target + "." + str(os.getpid()) + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, target)

        try:
            write_atomic(report_file, _js_json_pretty({
                "schemaVersion": DUP_SCHEMA_VERSION,
                "scannedAt": None,
                "ledgerMtime": 0,
                "scannedFiles": 0,
                "orphanLedger": 0,
                "orphanOther": 0,
                "groups": [],
            }))
            write_atomic(audit_file, "")
        except Exception as err:
            for f, buf in backup.items():
                try:
                    if buf is not None:
                        with open(f, "wb") as fh:
                            fh.write(buf)
                except Exception:
                    # 尽力恢复
                    pass
            return error("清理失败（已尝试恢复）：" + _err_text(err))
        after = self._dupClearGuardStats()
        changed = [
            k for k in before.keys()
            if before[k].get("hash") != after.get(k, {}).get("hash")
        ]
        if changed:
            for f, buf in backup.items():
                try:
                    if buf is not None:
                        with open(f, "wb") as fh:
                            fh.write(buf)
                except Exception:
                    # 尽力恢复
                    pass
            return error("清理被回滚：关键文件发生变化（" + "、".join(changed) + "），已恢复查重历史")
        self.recordLog(
            f"清理查重历史：清空 {groups} 组结果、{audit_n} 条审计；排除清单与记录未变",
            "WARN", "DUP",
        )
        return ok(
            {"groups": groups, "files": files, "audit": audit_n},
            f"已清空查重历史（{groups} 组、{files} 个文件、{audit_n} 条审计）",
        )

    def _dupAuditCount(self):
        file = self._dupAuditFile()
        if not file:
            return 0
        try:
            with open(file, "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
            return sum(1 for line in text.split("\n") if line.strip())
        except Exception:
            return 0

    # ── 跳过原因留痕 + _probe 计数 ────────────────────────────────────────

    def _probe(self, name):
        pc = getattr(self, "_probeCounts", None)
        if pc is None:
            pc = {}
            self._probeCounts = pc
        k = _s(name) or "unknown"
        pc[k] = (pc.get(k, 0) or 0) + 1

    def probeStats(self):
        pc = getattr(self, "_probeCounts", None) or {}
        if isinstance(pc, dict):
            items = list(pc.items())
        else:
            try:
                items = list(pc.items())
            except Exception:
                items = []
        items.sort(key=lambda kv: -js_number(kv[1], 0))
        return {_js_str(k): v for k, v in items}

    def _skipTrace(self, category, action, target, code, reason):
        agg = getattr(self, "_skipAgg", None)
        if agg is None:
            agg = {}
            self._skipAgg = agg
        key = f"{_js_str(category)}|{_js_str(action)}|{_js_str(code)}"
        rec = agg.get(key)
        if rec is None:
            rec = {
                "category": category,
                "action": action,
                "code": code,
                "reason": _s(reason),
                "count": 0,
                "samples": [],
            }
            agg[key] = rec
        rec["count"] += 1
        name = _s(target).split("/")[-1]
        if name and len(rec["samples"]) < 3 and name not in rec["samples"]:
            rec["samples"].append(name)

    def _flushSkipTrace(self, roundLabel=None):
        agg = getattr(self, "_skipAgg", None)
        self._skipAgg = {}
        if not agg:
            return 0
        items = list(agg.values())
        items.sort(key=lambda it: -js_number(it.get("count"), 0))
        MAX_LINES = 50
        lines = 0
        overflow = 0
        for it in items:
            if lines >= MAX_LINES:
                overflow += js_number(it.get("count"), 0)
                continue
            samples = it.get("samples") or []
            message = (
                f"[跳过] {_js_str(it.get('category'))} · {_js_str(it.get('action'))} "
                f"{_js_str(it.get('count'))} 个（result=skipped reason_code={_js_str(it.get('code'))}）："
                f"{_js_str(it.get('reason'))}"
            )
            if samples:
                message += "；样本 " + "、".join(_js_str(s) for s in samples)
            self.recordLog(message, "WARN", "SYSTEM")
            lines += 1
        if overflow:
            self.recordLog(
                f"[跳过] 另有 {_js_str(overflow)} 个同类未列出（超过单轮 {MAX_LINES} 条上限）",
                "WARN", "SYSTEM",
            )
        if _truthy(roundLabel):
            total_count = sum(js_number(it.get("count"), 0) for it in items)
            print(
                f"[跳过] {_js_str(roundLabel)}：{lines} 类 / {_js_str(total_count)} 个",
                flush=True,
            )
        return lines

    def _dupAuditFile(self):
        d = _store_dir(self.store)
        return os.path.join(d, "dup_audit.ndjson") if d else ""

    def _dupAuditAppend(self, entry):
        file = self._dupAuditFile()
        if not file:
            return
        try:
            with open(file, "a", encoding="utf-8") as fh:
                fh.write(_js_json(entry) + "\n")
        except Exception as err:
            print(f"[DUP] 审计写入失败：{_err_text(err)}", flush=True)

    def _dupAuditEntries(self, limit=None):
        file = self._dupAuditFile()
        if not file or not os.path.exists(file):
            return []
        with open(file, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        lines = [line for line in text.split("\n") if line.strip()]
        lim_val = limit if _truthy(limit) else 50
        n = max(1, int(js_number(lim_val, 50)))
        items = []
        for line in lines[-n:]:
            try:
                items.append(json.loads(line))
            except Exception:
                # 坏行跳过
                pass
        return items

    # ── 查重处理队列（实时视图） ──────────────────────────────────────────

    def _dupIntentSnapshot(self):
        """只读快照：与 dupCloudStatus 同款，不触发 _intents().get() 的坏文件改名副作用。"""
        d = _store_dir(self.store)

        def read(name):
            try:
                with open(os.path.join(d, name), "r", encoding="utf-8", errors="replace") as fh:
                    raw = json.loads(fh.read())
                return raw if isinstance(raw, dict) else {}
            except Exception:
                return {}

        intents_doc = read("strm_delete_intents.json")
        intents = intents_doc.get("entries")
        if not _truthy(intents):
            intents = {}
        return {
            "intents": intents,
            "tombstones": read("strm_delete_tombstones.json"),
        }

    def _dupQueueBegin(self, items):
        self._dupQueueSeq = (getattr(self, "_dupQueueSeq", 0) or 0) + 1
        seq = self._dupQueueSeq
        job = {
            "id": f"dq-{now_ms()}-{_js_str(seq)}",
            "started_at": now_ms(),
            "finished_at": 0,
            "total": len(items) if isinstance(items, list) else 0,
            "done": 0,
            "items": {},
        }
        item_list = items if isinstance(items, list) else []
        for item in item_list:
            p = item.get("path") if isinstance(item, dict) and isinstance(item.get("path"), str) else ""
            if not p:
                continue
            gk = item.get("groupKey") if isinstance(item, dict) and isinstance(item.get("groupKey"), str) else ""
            job["items"][p] = {
                "path": p,
                "groupKey": gk,
                "phase": "queued",
                "reason": "",
                "at": now_ms(),
            }
        # 同一路径重复提交会被 Map 去重，总数按去重后的条目数计
        job["total"] = len(job["items"])
        self._dupQueueJob = job

    def _dupQueueMark(self, filePath, phase):
        job = getattr(self, "_dupQueueJob", None)
        item = None
        if isinstance(job, dict) and isinstance(job.get("items"), dict):
            item = job["items"].get(filePath)
        if item is None:
            return
        item["phase"] = phase
        item["at"] = now_ms()

    def _dupQueueSettle(self, result):
        job = getattr(self, "_dupQueueJob", None)
        item = None
        if isinstance(job, dict) and isinstance(job.get("items"), dict) and _truthy(result):
            if isinstance(result, dict):
                item = job["items"].get(result.get("path"))
        if item is None:
            return
        # 同一路径可能被重复提交/重复结算：已是终态则保留首次结果，done 不重复累加
        if item.get("phase") in ("done_local", "waiting_cloud", "failed"):
            return
        if _truthy(result.get("ok")):
            item["phase"] = "waiting_cloud" if result.get("cloud") == "pending" else "done_local"
        else:
            item["phase"] = "failed"
        item["cloud"] = _s(result.get("cloud"))
        item["reason"] = _s(result.get("reason"))
        item["at"] = now_ms()
        job["done"] = (job.get("done", 0) or 0) + 1

    def _dupQueueEnd(self):
        job = getattr(self, "_dupQueueJob", None)
        if not job:
            return
        for item in job.get("items", {}).values():
            if item.get("phase") == "queued":
                item["phase"] = "failed"
                item["reason"] = "任务中断"
        job["finished_at"] = now_ms()

    def _dupQueueText(self, state, reason=None):
        detail = _s(reason)
        if state == "queued":
            return "排队中"
        if state == "deleting_local":
            return "正在删除本地"
        if state == "waiting_cloud":
            return "等待网盘删除…"
        if state == "done_both":
            return f"完成（本地+网盘已删）· {detail}" if detail else "完成（本地+网盘已删）"
        if state == "done_local":
            return f"完成（仅删本地）· {detail}" if detail else "完成（仅删本地）"
        if state == "failed":
            return f"失败：{detail}" if detail else "失败"
        return f"状态未知（{detail}）" if detail else "状态未知"

    def _dupQueueState(self, filePath, snapshot, auditEntry=None):
        """单条状态推导：台账 > 墓碑 > 审计快照。返回 {state, reason}。"""
        key = os.path.abspath(_js_str(filePath))
        intents = snapshot.get("intents") if isinstance(snapshot, dict) else None
        tombstones = snapshot.get("tombstones") if isinstance(snapshot, dict) else None
        intent = _lookup_map(intents, key)
        tombstone = _lookup_map(tombstones, key)
        state = intent.get("state") if isinstance(intent, dict) else None
        if state == "deleted":
            return {"state": "done_both", "reason": ""}
        if state == "absent":
            return {"state": "done_both", "reason": "网盘文件已不存在"}
        if state == "failed" or state == "unresolved":
            fallback = "网盘坐标无法解析，未执行删除" if state == "unresolved" else "联动删网盘未完成"
            reason = _clean_url_text(_mget(intent, "last_error")) or fallback
            return {"state": "failed", "reason": reason}
        if state == "pending":
            if isinstance(tombstone, dict) and tombstone.get("state") in ("pending", "pending_confirm"):
                err_text = _first_truthy(
                    _mget(tombstone, "last_error"),
                    _mget(intent, "last_error"),
                )
                return {"state": "waiting_cloud", "reason": _clean_url_text(err_text)}
            reverse = False
            try:
                reverse = _get_cfg(self.store).get("strm_reverse_delete") is True
            except Exception:
                reverse = False
            return {
                "state": "unknown",
                "reason": "已排队但未建立网盘任务" if reverse else "联动删网盘已关闭，网盘状态未确认",
            }
        # 台账没有该路径：只能退回审计快照（写时状态），并对 pending 降级，避免永久“处理中”。
        cloud = _s(_mget(auditEntry, "cloud"))
        if cloud == "pending":
            return {"state": "unknown", "reason": "未找到删除意图，网盘状态未确认"}
        if isinstance(auditEntry, dict) and auditEntry.get("ok") is False:
            return {"state": "failed", "reason": _clean_url_text(auditEntry.get("error")) or "处理失败"}
        if isinstance(auditEntry, dict) and auditEntry.get("deleted") == "unlinked":
            return {"state": "done_local", "reason": _clean_url_text(auditEntry.get("reason"))}
        return {"state": "unknown", "reason": ""}

    async def dupQueue(self):
        try:
            if _get_cfg(self.store).get("dup_enabled") is False:
                return error("查重功能未启用")
            snapshot = self._dupIntentSnapshot()
            latest = {}
            for entry in self._dupAuditEntries(50):
                if not isinstance(entry, dict):
                    continue
                p = entry.get("path") if isinstance(entry.get("path"), str) else ""
                if not p:
                    continue
                latest[p] = entry  # 同一路径多次执行：后写覆盖 = 最新
            job = getattr(self, "_dupQueueJob", None)
            job_items = job.get("items") if isinstance(job, dict) and isinstance(job.get("items"), dict) else {}
            paths = {}
            for k in latest.keys():
                paths[k] = True
            for k in job_items.keys():
                paths[k] = True
            active = []
            history = []
            for p in paths.keys():
                live = job_items.get(p) or None
                audit_entry = latest.get(p)
                state = None
                reason = ""
                at = 0
                group_key = ""
                if live and live.get("phase") in ("queued", "deleting_local"):
                    state = live.get("phase")
                    at = live.get("at") or 0
                    group_key = live.get("groupKey") or ""
                elif not audit_entry and live and live.get("phase") == "failed":
                    state = "failed"
                    reason = live.get("reason") or ""
                    at = live.get("at") or 0
                    group_key = live.get("groupKey") or ""
                else:
                    mapped = self._dupQueueState(p, snapshot, audit_entry)
                    state = mapped.get("state")
                    reason = mapped.get("reason") or ""
                    parsed_at = _js_date_parse(audit_entry.get("at")) if isinstance(audit_entry, dict) else None
                    if _truthy(parsed_at):
                        at = parsed_at
                    else:
                        live_at = live.get("at") if isinstance(live, dict) else None
                        at = live_at if _truthy(live_at) else 0
                    agg = None
                    if isinstance(audit_entry, dict) and _truthy(audit_entry.get("groupKey")):
                        agg = audit_entry.get("groupKey")
                    elif isinstance(live, dict) and _truthy(live.get("groupKey")):
                        agg = live.get("groupKey")
                    group_key = _js_str(agg) if _truthy(agg) else ""
                text = self._dupQueueText(state, reason)
                row = {
                    "path": p,
                    "groupKey": group_key,
                    "state": state,
                    "text": text,
                    "reason": reason,
                    "at": at,
                    "ok": state == "done_both" or state == "done_local",
                }
                if state in ("queued", "deleting_local", "waiting_cloud"):
                    active.append(row)
                else:
                    history.append(row)
            active.sort(key=lambda r: js_number(r.get("at"), 0))
            history.sort(key=lambda r: -js_number(r.get("at"), 0))
            job_out = None
            if job is not None:
                job_out = {
                    "id": job.get("id"),
                    "started_at": job.get("started_at"),
                    "finished_at": job.get("finished_at"),
                    "total": job.get("total"),
                    "done": job.get("done"),
                    "running": not _truthy(job.get("finished_at")),
                }
            return ok({
                "active": bool(job is not None and not _truthy(job.get("finished_at"))) or len(active) > 0,
                "job": job_out,
                "items": active,
                "history": history[:20],
                "poll_after_ms": 2000,
            })
        except Exception as err:
            return error("读取处理队列失败：" + _err_text(err))

    def _dupCloudFromLedger(self, filePath, intents, tombstones, fallbackCloud=None):
        """单路径「台账 + 墓碑 → cloud/reason」。dupCloudStatus 专用。"""
        file = _s(filePath)
        key = file
        try:
            key = os.path.abspath(file)
        except Exception:
            # 非法路径按原样查
            pass
        intent = _lookup_map(intents, key)
        tombstone = _lookup_map(tombstones, key)
        state = intent.get("state") if isinstance(intent, dict) else None
        raw_reason = _first_truthy(
            _mget(tombstone, "last_error"),
            _mget(intent, "last_error"),
        )
        reason = _clean_url_text(raw_reason or "")
        if state == "deleted":
            return {"path": file, "cloud": "done"}
        if state == "absent":
            return {"path": file, "cloud": "done", "reason": "网盘文件已不存在"}
        tomb_state = tombstone.get("state") if isinstance(tombstone, dict) else None
        if state in ("failed", "unresolved") or (isinstance(tombstone, dict) and tomb_state == "failed"):
            return {"path": file, "cloud": "failed", "reason": reason or "联动删网盘未完成"}
        if state == "pending":
            if isinstance(tombstone, dict) and tomb_state in ("pending", "pending_confirm"):
                out = {"path": file, "cloud": "pending"}
                if reason:
                    out["reason"] = reason
                return out
            reverse = False
            try:
                reverse = _get_cfg(self.store).get("strm_reverse_delete") is True
            except Exception:
                reverse = False
            return {
                "path": file,
                "cloud": "unknown",
                "reason": "已排队但没有网盘删除任务，网盘状态未确认" if reverse else "联动删网盘已关闭，网盘状态未确认",
            }
        # 只有墓碑、没有台账：墓碑本身就是队列，仍按 pending 显示。
        if isinstance(tombstone, dict) and tomb_state in ("pending", "pending_confirm"):
            out = {"path": file, "cloud": "pending"}
            if reason:
                out["reason"] = reason
            return out
        if not state and _truthy(fallbackCloud):
            if fallbackCloud == "pending":
                return {"path": file, "cloud": "unknown", "reason": "未找到删除意图，网盘状态未确认"}
            out = {"path": file, "cloud": _js_str(fallbackCloud)}
            if reason:
                out["reason"] = reason
            return out
        out = {"path": file, "cloud": "unknown"}
        if reason:
            out["reason"] = reason
        return out

    def dupCloudStatus(self, payload=None):
        paths = payload.get("paths") if isinstance(payload, dict) else _UNDEFINED
        if (
            not isinstance(paths, list)
            or len(paths) < 1
            or len(paths) > 50
            or any(not _valid_cloud_status_path(p) for p in paths)
        ):
            return error("一次最多处理 50 个本地 STRM")
        # 只读落盘快照：正常台账加载遇到损坏文件会重命名，这里不能产生该副作用。
        snapshot = self._dupIntentSnapshot()
        seen = set()
        items = []
        for file in paths:
            if file in seen:
                continue
            seen.add(file)
            items.append(
                self._dupCloudFromLedger(file, snapshot.get("intents"), snapshot.get("tombstones"))
            )
        return ok({"items": items})

    # ── 逐条执行 ──────────────────────────────────────────────────────────

    def _dupExecuteApply(self, item):
        """逐条执行：先抑制，确认本地文件删除成功后再清账本并回读。"""
        p = _mget(item, "path")
        group_key = _mget(item, "groupKey", _UNDEFINED)
        coords = _mget(item, "coords")
        disk_id = _mget(item, "diskId")
        reverse = _mget(item, "reverse")
        no_cloud = _mget(item, "noCloud", _UNDEFINED)
        gk = None if group_key is _UNDEFINED else group_key
        watcher = self._strmDeleteWatcher
        handoff = _truthy(reverse) and _truthy(coords) and no_cloud is not True
        is_self = not handoff
        suppressed = False
        try:
            if is_self:
                self._noteSelfDelete(p, "dup")
            # ① 抑制项同时带「查重自己删的」标记：反向删除看到就跳过，绝不判成用户删除
            self._dupSuppressAdd(p, gk, {
                "cloudDelete": "staged" if handoff else "skipped",
                "coords": None,
                "origin": "dup",
                "selfDeleted": is_self,
            })
            suppressed = True
            # 在不可逆操作前紧邻复核文件身份，不跟随符号链接或删除新替换的文件。
            if os.path.realpath(p, strict=True) != p or self._dupDiskId(os.lstat(p)) != disk_id:
                raise RuntimeError("文件状态已变化，请重新扫描")
            os.unlink(p)  # ② 仅删除已复核的本地 .strm
        except Exception as err:
            reason = _err_text(err)
            if suppressed:
                try:
                    self._dupSuppressRemove(p)
                except Exception:
                    _maybe_call(
                        self, "_skipTrace", "DUP", "查重删除", "", "S_DUP_SUPPRESS",
                        "排除项回滚失败，保留主错误",
                    )
                    # 保留主错误
            if is_self:
                watcher.clearSelfUnlink(p)
            self._dupAuditAppend({
                "at": iso_now(),
                "action": "execute",
                "path": p,
                "groupKey": group_key,
                "ok": False,
                "error": reason,
                "cloud": "n/a",
                "cloudDelete": "skipped",
            })
            return {
                "path": p,
                "ok": False,
                "local": "failed",
                "cloud": "n/a",
                "reason": "处理失败：" + _js_str(reason),
            }
        # ③ 文件已经删掉：沿用既有的账本写入，严格读回（整个账本不见也不算成功）。
        ledger_failure = None
        try:
            watcher._removeRecordByPath(p)
            records = self._dupReadLedger(True)
            if any(isinstance(r, dict) and r.get("path") == p for r in records.values()):
                ledger_failure = "文件已删，记录未删：对应条目仍在 strm_records"
        except Exception as err:
            ledger_failure = "文件已删，但未能确认记录已删：" + _err_text(err)
        if ledger_failure:
            # 保留投影抑制，不重建本地文件；staged/skipped 抑制项不允许 watcher 猜测网盘删除。
            reason = ledger_failure + "；已保留投影抑制，未触发网盘删除"
            self._dupAuditAppend({
                "at": iso_now(),
                "action": "execute",
                "path": p,
                "groupKey": group_key,
                "ok": False,
                "error": reason,
                "deleted": "unlinked",
                "ledger": "failed",
                "cloud": "skipped",
                "cloudDelete": "skipped",
            })
            return {
                "path": p,
                "ok": False,
                "local": "deleted",
                "ledger": "failed",
                "cloud": "skipped",
                "reason": reason,
            }
        # 只交给监听器已确定的本地消失事件；它负责落意图并异步排队。
        cloud = "n/a" if (_truthy(coords) and not _truthy(reverse)) else "skipped"
        reason = None
        if handoff:
            try:
                self._dupSuppressAdd(p, gk, {"cloudDelete": "pending", "coords": coords})
                if watcher._handleSettledPath(p):
                    cloud = "pending"
            except Exception:
                _maybe_call(
                    self, "_skipTrace", "DUP", "查重删除", "", "S_DUP_HANDOFF",
                    "交接联动删网盘失败，本地已删除但网盘未排队",
                )
                # 本地已完成，不能误报网盘已排队
            if cloud != "pending":
                try:
                    self._dupSuppressAdd(p, gk, {"cloudDelete": "skipped", "coords": None})
                except Exception:
                    _maybe_call(
                        self, "_skipTrace", "DUP", "查重删除", "", "S_DUP_SUPPRESS",
                        "排除项写入失败，保持现有排除状态",
                    )
                    # 保持现有抑制
                reason = "本地已删除，未确认联动删网盘已排队"
        elif not _truthy(coords):
            reason = "缺少唯一的网盘坐标，仅移除本地文件"
        elif no_cloud is True:
            # 用户显式要求"仅删本地"：网盘保留，但要留痕（审计 + 运行日志），便于事后解释
            reason = "按用户要求仅删本地，网盘文件保留"
            try:
                self.recordLog(
                    f"查重删除（仅本地）：{_posix_basename(p)}，按用户要求未删除网盘",
                    "INFO", "DUP",
                )
            except Exception:
                # 日志失败不影响结果
                pass
        self._dupAuditAppend({
            "at": iso_now(),
            "action": "execute",
            "path": p,
            "groupKey": group_key,
            "ok": True,
            "error": "",
            "deleted": "unlinked",
            "cloud": cloud,
            "cloudDelete": "pending" if cloud == "pending" else "skipped",
        })
        result = {
            "path": p,
            "ok": True,
            "local": "deleted",
            "cloud": cloud,
        }
        if _truthy(reason):
            result["reason"] = reason
        return result

    # 兼容旧客户端入口；不触碰历史回收文件，历史记录见 dup_audit.ndjson 与处理队列。
    def dupRestore(self):
        return error("已删除的本地文件无法还原")

    def dupPurge(self):
        return error("历史删除记录不受影响")

    # ── 抑制清单只读列表 + 移除单条 ───────────────────────────────────────

    def dupSuppress(self):
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        try:
            raw_entries = self._dupSuppressRead().get("entries", [])
            entries = list(raw_entries)
            entries.sort(
                key=functools.cmp_to_key(
                    lambda a, b: _locale_compare(_entry_at(b), _entry_at(a))
                )
            )
            by_state = {"pending": 0, "staged": 0, "skipped": 0, "other": 0}
            for entry in entries:
                state = _s(_mget(entry, "cloudDelete"))
                if state in by_state:
                    by_state[state] += 1
                else:
                    by_state["other"] += 1
            return ok({"total": len(entries), "byState": by_state, "items": entries})
        except Exception as err:
            return error("读取排除清单失败：" + _err_text(err))

    def _scheduleSuppressReconcileOnce(self):
        """G5：抑制清单里的 pending 长期不收敛，启动后延迟跑一次有界对账。"""
        if getattr(self, "_suppressReconcileTimer", None):
            return

        async def _run():
            self._suppressReconcileTimer = None
            try:
                cfg = _get_cfg(self.store)
                if cfg.get("enabled") is not True or cfg.get("dup_enabled") is False:
                    return
                data = self._dupSuppressRead()
                pending = sum(1 for e in data.get("entries", []) if _has_pending_coords(e))
                if not pending:
                    return
                r = await self.dupSuppressReconcile({"limit": 100})
                if isinstance(r, dict) and _truthy(r.get("success")):
                    d = r.get("data") or {}
                    if js_number(d.get("checked"), 0) > 0:
                        absent = js_number(d.get("absent"), 0)
                        present = js_number(d.get("present"), 0)
                        failed = js_number(d.get("failed"), 0)
                        self.recordLog(
                            f"启动后自动核对排除清单 {_js_str(d.get('checked'))} 条："
                            f"网盘已无 {absent}、仍在 {present}、失败 {failed}",
                            "INFO", "SYSTEM",
                        )
            except Exception:
                # 对账失败不重试、不影响启动
                pass

        timer = setTimeout(_run, 60 * 1000)
        self._suppressReconcileTimer = timer
        unref = getattr(timer, "unref", None)
        if callable(unref):
            unref()

    def dupSuppressPruneTest(self, payload=None):
        """清理抑制清单里的测试残留（只匹配明确测试路径；真实记录不动）。"""
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        if _payload_has_keys(payload):
            return error("该操作不需要任何参数")
        try:
            r = self._dupSuppressPruneTest()
            if not r.get("ok"):
                return error("排除清单不可写，未做任何修改")
            try:
                self.recordLog(
                    "清理测试排除记录 " + _js_str(r.get("removed"))
                    + " 条，保留 " + _js_str(r.get("kept")) + " 条",
                    "INFO", "SYSTEM",
                )
            except Exception:
                # 日志失败不影响结果
                pass
            return ok(r, "已清理 " + _js_str(r.get("removed")) + " 条测试排除记录")
        except Exception as err:
            return error("清理测试排除记录失败：" + _err_text(err))

    async def dupSuppressReconcile(self, payload=None):
        """对账：把 pending 的抑制项按网盘实际状态改成 absent/present。"""
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        if isinstance(payload, dict):
            for k in payload.keys():
                if k != "limit":
                    return error("只接受 limit 参数")
            body = payload
        elif isinstance(payload, list):
            if len(payload) > 0:
                return error("只接受 limit 参数")
            body = {}
        else:
            body = {}
        parsed_limit = js_int(body.get("limit"), 0) if isinstance(body, dict) else 0
        limit = min(100, max(1, parsed_limit or 40))
        data = self._dupSuppressRead()
        all_entries = [e for e in data.get("entries", []) if _has_pending_coords(e)]
        targets = all_entries[:limit]
        if not targets:
            return ok({"checked": 0, "absent": 0, "present": 0, "failed": 0}, "没有待核对的记录")
        config = _get_cfg(self.store)
        raw_mappings = config.get("strm_mappings")
        mappings = raw_mappings if isinstance(raw_mappings, list) else []
        client = self._getClient()
        absent = 0
        present = 0
        failed = 0
        for e in targets:
            coords = e.get("coords") if isinstance(e, dict) else None
            if not isinstance(coords, dict):
                coords = {}
            try:
                target_mid = _s(coords.get("mapping_id"))
                mapping = None
                for m in mappings:
                    if not _truthy(m):
                        continue
                    if _s(_mget(m, "id")) == target_mid:
                        mapping = m
                        break
                raw_src = None
                if _truthy(mapping):
                    raw_src = _first_truthy(
                        _mget(mapping, "source_name"),
                        _mget(mapping, "source_path"),
                    )
                src_path = re.sub(r"/+$", "", _s(raw_src))
                dir_path = re.sub(r"/+$", "", _s(coords.get("cloud_dir")))
                if not dir_path:
                    failed += 1
                    continue
                if src_path and (dir_path == src_path or dir_path.startswith(src_path + "/")):
                    dir_path = dir_path[len(src_path):]
                segs = [seg for seg in dir_path.split("/") if seg]
                cid = _s(coords.get("source_cid"))
                missing = False
                for name in segs:
                    items = await client.getDirList(cid)
                    arr = items if isinstance(items, list) else []
                    found = None
                    for raw in arr:
                        if (
                            isinstance(raw, dict)
                            and U115Client._isDirectory(raw)
                            and U115Client._itemName(raw) == name
                        ):
                            found = raw
                            break
                    if found is None or not _truthy(U115Client._itemId(found)):
                        missing = True
                        break
                    cid = _js_str(U115Client._itemId(found))
                if not missing:
                    items = await client.getDirList(cid)
                    arr = items if isinstance(items, list) else []
                    pickcode_text = _js_str(coords.get("pickcode"))
                    hit = None
                    for raw in arr:
                        if (
                            isinstance(raw, dict)
                            and not U115Client._isDirectory(raw)
                            and itemPickcode(raw) == pickcode_text
                        ):
                            hit = raw
                            break
                    if hit is not None:
                        present += 1
                    else:
                        absent += 1
                    e["cloudDelete"] = "present" if hit is not None else "absent"
                else:
                    absent += 1
                    e["cloudDelete"] = "absent"
                e["cloud_checked_at"] = iso_now()
            except Exception:
                failed += 1
            done_total = absent + present + failed
            if done_total >= 10 and done_total % 10 == 0:
                try:
                    self._dupSuppressWrite({"entries": data.get("entries", [])})
                except Exception:
                    # 分批写失败留给末尾统一报错
                    pass
        try:
            self._dupSuppressWrite({"entries": data.get("entries", [])})
            self.recordLog(
                "排除清单核对完成：网盘已无 " + _js_str(absent)
                + " 条，仍在网盘 " + _js_str(present)
                + " 条，失败 " + _js_str(failed) + " 条",
                "INFO", "SYSTEM",
            )
        except Exception as err:
            return error("核对结果写回失败：" + _err_text(err))
        remaining = max(0, len(all_entries) - len(targets))
        return ok(
            {
                "checked": len(targets),
                "absent": absent,
                "present": present,
                "failed": failed,
                "remaining": remaining,
            },
            "核对完成：" + _js_str(absent) + " 条网盘已无，"
            + _js_str(present) + " 条仍在网盘，剩余 " + _js_str(remaining) + " 条",
        )

    def dupSuppressClear(self, payload=None):
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        if _payload_has_keys(payload):
            return error("该操作不需要任何参数，请刷新页面后重试")
        try:
            cleared = len(self._dupSuppressRead().get("entries", []))
            if not self._dupSuppressWrite({"entries": []}):
                return error("排除清单不可写，未做任何修改")
            try:
                self.recordLog(f"清空了 {_js_str(cleared)} 条排除记录", "INFO", "SYSTEM")
            except Exception:
                # 日志失败不影响结果
                pass
            try:
                self._dupAuditAppend({
                    "at": iso_now(),
                    "action": "suppress_clear",
                    "path": "",
                    "groupKey": "",
                    "cloudDelete": "",
                    "ok": True,
                    "error": "",
                    "cloud": "n/a",
                })
            except Exception:
                # 审计失败不影响结果
                pass
            return ok({"cleared": cleared})
        except Exception as err:
            return error("清空排除记录失败：" + _err_text(err))

    def dupSuppressRemove(self, payload=None):
        """移除单条抑制记录：按规范化绝对路径精确匹配。"""
        if _get_cfg(self.store).get("dup_enabled") is False:
            return error("查重功能未启用")
        raw = payload.get("path", "") if isinstance(payload, dict) else None
        if (
            not isinstance(raw, str)
            or not raw
            or _js_len(raw) > 4096
            or "\0" in raw
            or not os.path.isabs(raw)
        ):
            return error("要移除的排除条目无效（需要完整的绝对路径）")
        try:
            key = os.path.abspath(raw)
        except Exception:
            return error("要移除的排除条目无效（路径无法解析）")
        # 未规范化的路径（含 .. 段）一律拒绝：唯一键必须是规范化后的绝对路径。
        if key != raw:
            return error("要移除的排除条目无效（路径必须已规范化）")
        try:
            before = self._dupSuppressRead().get("entries", [])
            removed_entry = None
            for entry in before:
                if _entry_resolved(entry) == key:
                    removed_entry = entry
                    break
            if removed_entry is None:
                return error("未找到该排除条目（可能已被移除）")
            entries = [entry for entry in before if _entry_resolved(entry) != key]
            if not self._dupSuppressWrite({"entries": entries}):
                return error("排除清单不可写，未做任何修改")
            try:
                self._dupAuditAppend({
                    "at": iso_now(),
                    "action": "suppress_remove",
                    "path": key,
                    "groupKey": _s(_mget(removed_entry, "groupKey")),
                    "cloudDelete": _s(_mget(removed_entry, "cloudDelete")),
                    "ok": True,
                    "error": "",
                    "cloud": "n/a",
                })
            except Exception:
                # 审计写失败不影响移除结果
                pass
            return ok({
                "removed": 1,
                "remaining": len(entries),
                "entry": removed_entry,
                "hint": "该操作不删除网盘文件；移除后对应文件可能被下次同步重新生成，下次查重会再次出现",
            })
        except Exception as err:
            return error("移除排除条目失败：" + _err_text(err))


__all__ = ["DupMixin"]
