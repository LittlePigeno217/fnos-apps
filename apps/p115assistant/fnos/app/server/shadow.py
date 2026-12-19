"""P0 影子账本（shadow ledger）—— 只读观测层（由 shadow.js 1:1 移植）。

目的：在不改变任何现有行为的前提下，把系统里分散的四套键空间
  1. strm_records（`mappingId:rel`）
  2. 上传账本（本地绝对路径）
  3. 反向删除墓碑（绝对 .strm 路径）
  4. 反向删除快照（绝对 .strm 路径）
推导成统一的「条目（item）」视图，并输出状态分布、弱锚占比、UNRESOLVED 分布。

硬约定（P0 阶段）：
  - 本模块只读：不写 config、不写任何既有账本、不调 115、不删任何文件。
  - 唯一写盘是 `<data>/shadow_items.json` 与 `<data>/shadow_report.json`（自有文件）。
  - 本模块不导入 server，`.strm` 坐标解析由调用方注入 parseCoords。
"""

from __future__ import annotations

import json
import math
import os
import re
import stat as stat_mod
import time
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

SHADOW_SCHEMA = 1
SHADOW_MAX_ITEMS_DEFAULT = 20000

# 与设计文档 §1.3 一致的状态常量（P0 只观测，不迁移）。
STATES = {
    "NEW": "NEW",
    "LOCAL_ONLY": "LOCAL_ONLY",
    "CLOUD_ONLY": "CLOUD_ONLY",
    "SYNCED": "SYNCED",
    "DELETE_INTENT": "DELETE_INTENT",
    "DELETING": "DELETING",
    "DELETED": "DELETED",
    "DELETE_FAILED": "DELETE_FAILED",
    "UNRESOLVED": "UNRESOLVED",
    "SHARED": "SHARED",
    "RESTORED": "RESTORED",
}

ANCHOR_KINDS = ["pickcode", "source", "local_rel"]

# UNRESOLVED 归因码
REASONS = {
    "NO_COORDS": "no_coords",
    "NO_PICKCODE": "no_pickcode",
    "SNAPSHOT_UNRESOLVED": "snapshot_unresolved",
    "TOMBSTONE_NO_COORDS": "tombstone_no_coords",
    "UPLOAD_NO_PICKCODE": "upload_no_pickcode",
    "EMPTY_IDENTITY": "empty_identity",
}


def _now_ms() -> int:
    return int(time.time() * 1000)


def _js_truthy(v: Any) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v == 0 or v != v:
            return False
    if isinstance(v, str):
        return v != ""
    return True


def _js_number(v: Any) -> float:
    if v is None:
        return math.nan  # undefined → NaN（对 null 单独处理见调用处）
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        try:
            return float(v)
        except Exception:
            return math.nan
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return 0.0
        try:
            return float(s)
        except ValueError:
            return math.nan
    return math.nan


def _parse_int_js(v: Any) -> int | None:
    """模拟 JS parseInt(v, 10)：失败返回 None（NaN）。"""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        return int(v)  # 截断 toward zero
    if isinstance(v, str):
        m = re.match(r"^\s*([+-]?\d+)", v)
        if not m:
            return None
        try:
            return int(m.group(1))
        except Exception:
            return None
    return None


def _jget(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _to_fixed_number(value: float, digits: int = 4) -> float:
    try:
        q = Decimal(1).scaleb(-digits)
        return float(Decimal(repr(value)).quantize(q, rounding=ROUND_HALF_UP))
    except Exception:
        return round(value, digits)


def _offset_iso(now_ms: Any) -> str:
    try:
        ts = float(now_ms) / 1000.0
    except Exception:
        ts = time.time()
    dt = datetime.fromtimestamp(ts, tz=timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def normalizeCloudPath(value: Any) -> str:
    """网盘路径规范化：反斜杠转正斜杠、折叠重复斜杠、去尾斜杠（根保持 "/"）。"""
    text = "" if value is None else str(value)
    text = re.sub(r"\\", "/", text).strip()
    if not text:
        return ""
    text = re.sub(r"/{2,}", "/", text)
    if len(text) > 1:
        text = re.sub(r"/+$", "", text)
    return text


normalize_cloud_path = normalizeCloudPath


def deriveItemId(input: Any) -> dict | None:
    """三级锚推导。先到先得，一旦确定不降级；返回 None 表示无兜底锚。"""
    src = input if isinstance(input, dict) else {}
    mapping_id = str(src.get("mapping_id") or "").strip() or "-"

    pickcode = str(src.get("pickcode") or "").strip()
    if pickcode:
        return {
            "item_id": f"{mapping_id}:pickcode:{pickcode}",
            "anchor_kind": "pickcode",
            "anchor_value": pickcode,
        }

    cloud_path = normalizeCloudPath(src.get("cloud_path"))
    if cloud_path:
        return {
            "item_id": f"{mapping_id}:source:{cloud_path}",
            "anchor_kind": "source",
            "anchor_value": cloud_path,
        }

    rel = str(src.get("rel") or "").replace("\\", "/")
    rel = re.sub(r"^/+", "", rel)
    if rel:
        return {
            "item_id": f"{mapping_id}:local_rel:{rel}",
            "anchor_kind": "local_rel",
            "anchor_value": rel,
        }
    local_path = normalizeCloudPath(src.get("local_path"))
    if local_path:
        return {
            "item_id": f"{mapping_id}:local_rel:{local_path}",
            "anchor_kind": "local_rel",
            "anchor_value": local_path,
        }
    return None


derive_item_id = deriveItemId


def classifyProjection(input: Any) -> dict:
    """单条投影的状态判定（P0 观测口径，不做任何迁移）。"""
    src = input if isinstance(input, dict) else {}
    pickcode = str(src.get("pickcode") or "").strip()
    cloud_path = normalizeCloudPath(src.get("cloud_path"))
    local_present = src.get("local_present") is True
    tomb_raw = src.get("tombstone")
    tombstone = tomb_raw if (_js_truthy(tomb_raw) and isinstance(tomb_raw, (dict, list))) else None

    if not pickcode and not cloud_path:
        return {"state": STATES["UNRESOLVED"], "reason": REASONS["NO_COORDS"], "degraded": True}
    if local_present:
        return {"state": STATES["SYNCED"], "reason": "", "degraded": not pickcode}
    if tombstone:
        if str(_jget(tombstone, "state", "") or "") == "failed":
            return {"state": STATES["DELETE_FAILED"], "reason": "", "degraded": not pickcode}
        return {"state": STATES["DELETE_INTENT"], "reason": "", "degraded": not pickcode}
    return {"state": STATES["CLOUD_ONLY"], "reason": "", "degraded": not pickcode}


classify_projection = classifyProjection


RECOVER_MAX_BYTES = 8192


def probeRecoverable(filePath: Any, parseCoords: Any) -> dict | None:
    """坐标救援探测（只读）：账本没有坐标、但本地 .strm 内容里可能有。"""
    if not callable(parseCoords) or not filePath:
        return None
    try:
        st = os.stat(filePath)
        if not stat_mod.S_ISREG(st.st_mode) or st.st_size > RECOVER_MAX_BYTES:
            return None
        with open(filePath, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        coords = parseCoords(text)
        if not _js_truthy(coords):
            return None
        pickcode = str(_jget(coords, "pickcode", "") or "").strip()
        name = str(_jget(coords, "name", "") or "").strip()
        if not pickcode and not name:
            return None
        return {"pickcode": pickcode, "name": name}
    except Exception:
        return None


probe_recoverable = probeRecoverable


def classifyUploadRecord(input: Any) -> dict:
    """上传账本条目：它不是投影，只说明「网盘有这个媒体」。"""
    src = input if isinstance(input, dict) else {}
    pickcode = str(src.get("pickcode") or "").strip()
    if not pickcode:
        return {"state": STATES["UNRESOLVED"], "reason": REASONS["UPLOAD_NO_PICKCODE"]}
    return {"state": STATES["CLOUD_ONLY"], "reason": ""}


classify_upload_record = classifyUploadRecord

DEFAULT_MEDIA_EXTS = [
    ".mp4", ".mkv", ".ts", ".iso", ".rmvb", ".avi", ".mov", ".mpeg", ".mpg", ".wmv",
    ".3gp", ".asf", ".m4v", ".m4a", ".flv", ".m2ts", ".tp", ".f4v",
]


def mediaExtSet(list_value: Any = None) -> set:
    arr = list_value if isinstance(list_value, (list, tuple)) else str(list_value or "").split(",")
    result = set()
    for e in arr:
        v = str(e or "").strip().lower()
        if not v:
            continue
        result.add(v if v.startswith(".") else "." + v)
    return result if result else set(DEFAULT_MEDIA_EXTS)


media_ext_set = mediaExtSet


def indexStrmBasenames(roots: Any) -> set:
    index: set = set()

    def walk(directory: str, depth: int) -> None:
        if depth > 8:
            return
        try:
            entries = list(os.scandir(directory))
        except Exception:
            return
        for ent in entries:
            p = os.path.join(directory, ent.name)
            try:
                is_dir = ent.is_dir(follow_symlinks=False)
            except Exception:
                is_dir = False
            if is_dir:
                walk(p, depth + 1)
            elif re.search(r"\.strm$", ent.name, re.IGNORECASE):
                index.add(ent.name.lower())

    if roots is None:
        return index
    try:
        iterator = roots
        for r in iterator:
            if r:
                walk(str(r), 0)
    except TypeError:
        return index
    return index


index_strm_basenames = indexStrmBasenames


def safeReadJson(filePath: str) -> dict:
    try:
        with open(filePath, "r", encoding="utf-8", errors="replace") as fh:
            parsed = json.load(fh)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


safe_read_json = safeReadJson


def atomicWriteJson(filePath: str, value: Any) -> None:
    tmp = f"{filePath}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    os.replace(tmp, filePath)


atomic_write_json = atomicWriteJson


def emptyStateCounts() -> dict:
    return {name: 0 for name in STATES.values()}


empty_state_counts = emptyStateCounts


def _basename_without_ext(name: str, ext: str) -> str:
    base = os.path.basename(name)
    if ext and base.endswith(ext):
        return base[: -len(ext)]
    return base


def deriveShadowItems(input: Any) -> dict:
    """核心派生：纯函数（除注入的 exists 外无 I/O）。"""
    src = input if isinstance(input, dict) else {}
    strmRecords = src.get("strmRecords") if isinstance(src.get("strmRecords"), dict) else {}
    uploadRecords = src.get("uploadRecords") if isinstance(src.get("uploadRecords"), dict) else {}
    tombstones = src.get("tombstones") if isinstance(src.get("tombstones"), dict) else {}
    snapshot = src.get("snapshot") if isinstance(src.get("snapshot"), dict) else {}
    exists = src.get("exists") if callable(src.get("exists")) else os.path.exists
    parsed_max = _parse_int_js(src.get("maxItems"))
    maxItems = max(1, parsed_max if parsed_max not in (None, 0) else SHADOW_MAX_ITEMS_DEFAULT)
    mediaExts = mediaExtSet(src.get("mediaExtensions"))
    cloud = src.get("cloudIndex") if (
        _js_truthy(src.get("cloudIndex")) and _jget(src.get("cloudIndex"), "ready", None) is True
    ) else None
    cloudIndexObj = src.get("cloudIndex")
    picks_raw = _jget(cloudIndexObj, "picks", None) if cloud is not None else None
    paths_raw = _jget(cloudIndexObj, "paths", None) if cloud is not None else None
    cloudPicks = picks_raw if isinstance(picks_raw, set) else set()
    cloudPaths = paths_raw if isinstance(paths_raw, set) else set()

    def cloudExists(item: dict) -> bool:
        if cloud is None:
            return True
        pc = str(item.get("pickcode") or "").lower()
        if pc and pc in cloudPicks:
            return True
        cp = str(item.get("cloud_path") or "").lower()
        if cp and cp in cloudPaths:
            return True
        return False

    strmRoots_raw = src.get("strmRoots")
    strmRoots = [r for r in strmRoots_raw if _js_truthy(r)] if isinstance(strmRoots_raw, list) else []
    strmIndex_raw = src.get("strmIndex")
    strmIndex = strmIndex_raw if isinstance(strmIndex_raw, set) else (
        indexStrmBasenames(strmRoots) if strmRoots else set()
    )

    def sameNameStrm(name: Any) -> bool:
        base = re.sub(r"\.[^.]+$", ".strm", os.path.basename(str(name or ""))).lower()
        return base in strmIndex

    # 以 strm_records 里记录的绝对路径为准，建立「本地确实存在的 .strm 基名」集合
    existingStrmBases: set = set()
    for record in strmRecords.values():
        if not isinstance(record, dict):
            continue
        p = str(record.get("path") or "")
        if not p or not re.search(r"\.strm$", p, re.IGNORECASE):
            continue
        ok = False
        try:
            ok = exists(p) is True
        except Exception:
            ok = False
        if ok:
            existingStrmBases.add(os.path.splitext(os.path.basename(p))[0].lower())

    items: dict = {}
    stats = {
        "strm_records": 0,
        "upload_records": 0,
        "tombstones": 0,
        "snapshot_entries": 0,
        "duplicate_pickcodes": 0,
        "recoverable_from_content": 0,
        "tombstone_without_projection": 0,
        "projection_without_upload": 0,
        "skipped_by_limit": 0,
        "sidecars_skipped": 0,
        "stale_excluded": 0,
        "cloud_scanned_files": 0,
        "cloud_only_from_scan": 0,
    }

    def now_value() -> Any:
        return src.get("now") or _now_ms()

    def upsert(anchor: dict | None, patch: dict) -> dict | None:
        if not anchor:
            return None
        item = items.get(anchor["item_id"])
        if item is None:
            if len(items) >= maxItems:
                stats["skipped_by_limit"] += 1
                return None
            ts = now_value()
            item = {
                "item_id": anchor["item_id"],
                "anchor_kind": anchor["anchor_kind"],
                "anchor_value": anchor["anchor_value"],
                "mapping_id": str(patch.get("mapping_id") or ""),
                "name": "",
                "pickcode": "",
                "cloud_path": "",
                "cloud_dir": "",
                "source_cid": "",
                "state": STATES["UNRESOLVED"],
                "reason": "",
                "degraded": False,
                "_verdict_set": False,
                "projections": 0,
                "local_present": False,
                "tombstone_state": "",
                "sources": [],
                "first_seen": ts,
                "last_seen": ts,
            }
            items[anchor["item_id"]] = item
        if patch.get("name") and not item["name"]:
            item["name"] = str(patch.get("name"))
        if patch.get("pickcode"):
            item["pickcode"] = str(patch.get("pickcode"))
        if patch.get("cloud_path") and not item["cloud_path"]:
            item["cloud_path"] = normalizeCloudPath(patch.get("cloud_path"))
        if patch.get("cloud_dir") and not item["cloud_dir"]:
            item["cloud_dir"] = normalizeCloudPath(patch.get("cloud_dir"))
        if patch.get("source_cid") and not item["source_cid"]:
            item["source_cid"] = str(patch.get("source_cid"))
        if patch.get("tombstone_state"):
            item["tombstone_state"] = str(patch.get("tombstone_state"))
        if patch.get("local_present") is True:
            item["local_present"] = True
        if isinstance(patch.get("sources"), list):
            for s in patch["sources"]:
                if s and s not in item["sources"]:
                    item["sources"].append(s)
        return item

    # 1) STRM 账本 → 主投影
    for key, record in strmRecords.items():
        if not isinstance(record, dict):
            continue
        stats["strm_records"] += 1
        key_str = str(key)
        localPath = str(record.get("path") or "")
        key_parts = key_str.split(":")
        rel = str(record.get("rel") or ":".join(key_parts[1:]))
        mappingId = str(record.get("mapping_id") or (key_parts[0] if key_parts else "") or "")
        anchor = deriveItemId({
            "mapping_id": mappingId,
            "pickcode": record.get("pickcode"),
            "cloud_path": record.get("cloud_path"),
            "rel": rel,
            "local_path": localPath,
        })
        if not anchor:
            fallback = f"-:local_rel:{key_str}"
            item = upsert(
                {"item_id": fallback, "anchor_kind": "local_rel", "anchor_value": key_str},
                {"mapping_id": mappingId, "name": record.get("name"), "sources": ["strm_records"]},
            )
            if item is not None:
                item["state"] = STATES["UNRESOLVED"]
                item["reason"] = REASONS["EMPTY_IDENTITY"]
                item["degraded"] = True
            continue
        localPresent = False
        if localPath:
            try:
                localPresent = exists(localPath) is True
            except Exception:
                localPresent = False
        if not localPresent and sameNameStrm(record.get("name") or localPath):
            localPresent = True
        tombstone = None
        if localPath:
            tombstone = tombstones.get(os.path.abspath(localPath))
            if not _js_truthy(tombstone):
                tombstone = None
        verdict = classifyProjection({
            "pickcode": record.get("pickcode"),
            "cloud_path": record.get("cloud_path"),
            "local_present": localPresent,
            "tombstone": tombstone,
        })
        item = upsert(anchor, {
            "mapping_id": mappingId,
            "name": record.get("name"),
            "pickcode": record.get("pickcode"),
            "cloud_path": record.get("cloud_path"),
            "cloud_dir": record.get("cloud_dir"),
            "source_cid": record.get("source_cid"),
            "local_present": localPresent,
            "tombstone_state": str(_jget(tombstone, "state", "") or "pending") if tombstone else "",
            "sources": ["strm_records"],
        })
        if item is None:
            continue
        item["projections"] += 1
        rank = {"UNRESOLVED": 4, "DELETE_FAILED": 3, "DELETE_INTENT": 3, "CLOUD_ONLY": 2, "SYNCED": 1}
        if (not item["_verdict_set"]) or rank.get(verdict["state"], 0) >= rank.get(item["state"], 0):
            item["state"] = verdict["state"]
            item["reason"] = verdict["reason"] or item["reason"]
            item["_verdict_set"] = True
        if verdict["degraded"]:
            item["degraded"] = True
        if verdict["state"] == STATES["UNRESOLVED"] and verdict["reason"] == REASONS["NO_COORDS"] and localPresent:
            recovered = probeRecoverable(localPath, src.get("parseCoords"))
            if recovered:
                item["recoverable_from_content"] = True
                item["recovery_hint"] = recovered
                stats["recoverable_from_content"] += 1

    # 2) 上传账本 → 无投影的网盘媒体
    for filePath, record in uploadRecords.items():
        if not isinstance(record, dict):
            continue
        fp_str = str(filePath or "")
        upName = str(record.get("name") or os.path.basename(fp_str))
        upExt = os.path.splitext(upName)[1].lower()
        if upExt not in mediaExts:
            stats["sidecars_skipped"] += 1
            continue
        stats["upload_records"] += 1
        uploadPickcode = str(record.get("pickcode") or "").strip()
        if uploadPickcode:
            existing = None
            for it in items.values():
                if it["pickcode"] == uploadPickcode:
                    existing = it
                    break
            if existing is not None:
                if "upload_records" not in existing["sources"]:
                    existing["sources"].append("upload_records")
                if not existing.get("upload_path"):
                    existing["upload_path"] = str(filePath)
                continue
        anchor = deriveItemId({
            "mapping_id": record.get("mapping_id") or "",
            "pickcode": record.get("pickcode"),
            "local_path": filePath,
        })
        upBase = _basename_without_ext(upName, upExt).lower()
        if upBase in existingStrmBases or sameNameStrm(upName):
            verdict = {
                "state": STATES["SYNCED"],
                "reason": "",
                "degraded": not _js_truthy(record.get("pickcode")),
            }
        else:
            verdict = classifyUploadRecord({"pickcode": record.get("pickcode")})
        item = upsert(anchor, {
            "mapping_id": record.get("mapping_id") or "",
            "name": record.get("name") or os.path.basename(fp_str),
            "pickcode": record.get("pickcode"),
            "local_present": False,
            "sources": ["upload_records"],
        })
        if item is None:
            continue
        if item["projections"] > 0:
            continue
        item["state"] = verdict["state"]
        item["reason"] = verdict.get("reason") or ""
        item["_verdict_set"] = True
        if verdict["state"] == STATES["UNRESOLVED"]:
            item["degraded"] = True

    # 3) 墓碑 → 有意图但没有账本记录的条目
    for filePath, tombstone in tombstones.items():
        if not isinstance(tombstone, dict):
            continue
        stats["tombstones"] += 1
        resolvedPath = os.path.abspath(str(filePath))
        anchor = deriveItemId({
            "mapping_id": tombstone.get("mapping_id") or "",
            "pickcode": tombstone.get("pickcode"),
            "cloud_path": tombstone.get("cloud_path"),
            "local_path": resolvedPath,
        })
        tomb_pick = str(tombstone.get("pickcode") or "")
        alreadyCovered = any(
            ("strm_records" in it["sources"])
            and (it["local_present"] is False)
            and (it["pickcode"] == tomb_pick)
            for it in items.values()
        )
        item = upsert(anchor, {
            "mapping_id": tombstone.get("mapping_id") or "",
            "name": tombstone.get("name"),
            "pickcode": tombstone.get("pickcode"),
            "cloud_path": tombstone.get("cloud_path"),
            "cloud_dir": tombstone.get("cloud_dir"),
            "source_cid": tombstone.get("source_cid"),
            "tombstone_state": str(tombstone.get("state") or "pending"),
            "sources": ["tombstones"],
        })
        if item is None:
            continue
        if not alreadyCovered:
            stats["tombstone_without_projection"] += 1
        if item["state"] == STATES["UNRESOLVED"]:
            if not item["pickcode"] and not item["cloud_path"]:
                item["reason"] = REASONS["TOMBSTONE_NO_COORDS"]
            else:
                item["state"] = (
                    STATES["DELETE_FAILED"]
                    if item["tombstone_state"] == "failed"
                    else STATES["DELETE_INTENT"]
                )
                item["reason"] = ""

    # 4) 快照里 unresolved 的投影
    for filePath, entry in snapshot.items():
        if not isinstance(entry, dict):
            continue
        stats["snapshot_entries"] += 1
        if entry.get("unresolved") is not True:
            continue
        anchor = deriveItemId({
            "mapping_id": entry.get("mapping_id") or "",
            "pickcode": entry.get("pickcode"),
            "cloud_path": entry.get("cloud_path"),
            "local_path": os.path.abspath(str(filePath)),
        })
        item = upsert(anchor, {
            "mapping_id": entry.get("mapping_id") or "",
            "name": entry.get("name"),
            "sources": ["snapshot"],
        })
        if item is None:
            continue
        if item["projections"] == 0:
            item["state"] = STATES["UNRESOLVED"]
            item["reason"] = REASONS["SNAPSHOT_UNRESOLVED"]
            item["degraded"] = True

    # 5) 同 pickcode 被多条投影引用 → 标 SHARED
    byPickcode: dict = {}
    for item in items.values():
        if not item["pickcode"]:
            continue
        byPickcode.setdefault(item["pickcode"], []).append(item)
    for group in byPickcode.values():
        if len(group) < 2:
            continue
        stats["duplicate_pickcodes"] += 1
        for item in group:
            item["shared_pickcode"] = True

    # 6) 投影有、上传账本没有
    uploadPickcodes: set = set()
    for record in uploadRecords.values():
        if isinstance(record, dict) and _js_truthy(record.get("pickcode")):
            uploadPickcodes.add(str(record.get("pickcode")))
    for item in items.values():
        if item["projections"] > 0 and item["pickcode"] and item["pickcode"] not in uploadPickcodes:
            stats["projection_without_upload"] += 1

    # 7) 网盘实况口径：台账里有、网盘却查不到 → 陈旧记录，直接排除。
    if cloud is not None:
        stale = 0
        for item in items.values():
            if item.get("local_present") is True:
                continue
            if cloudExists(item):
                continue
            item["stale"] = True
            stale += 1
        stats["stale_excluded"] = stale

        # 8) 网盘有、台账完全没有的媒体 → 补成 CLOUD_ONLY
        covered: set = set()
        for item in items.values():
            pc = str(item.get("pickcode") or "").lower()
            if pc:
                covered.add(pc)
            cp = str(item.get("cloud_path") or "").lower()
            if cp:
                covered.add("path:" + cp)
        seenPc: set = set()
        cloud_files = _jget(cloud, "files", None)
        if cloud_files is None:
            cloud_files = []
        for f in cloud_files:
            pc = str(_jget(f, "pickcode", "") or "").lower()
            cp = str(_jget(f, "path", "") or "").lower()
            if pc and pc in covered:
                continue
            if not pc and cp and ("path:" + cp) in covered:
                continue
            if pc and pc in seenPc:
                continue
            if pc:
                seenPc.add(pc)
            f_name = str(_jget(f, "name", "") or "")
            m_ext = re.search(r"\.[^.]+$", f_name)
            ext = m_ext.group(0).lower() if m_ext else ""
            if ext not in mediaExts:
                continue
            ts = now_value()
            f_path = str(_jget(f, "path", "") or "")
            item = {
                "item_id": "cloud:" + (pc or cp),
                "anchor_kind": "pickcode",
                "anchor_value": pc or cp,
                "mapping_id": "",
                "name": f_name,
                "pickcode": str(_jget(f, "pickcode", "") or ""),
                "cloud_path": f_path,
                "cloud_dir": os.path.dirname(f_path),
                "source_cid": "",
                "state": STATES["CLOUD_ONLY"],
                "reason": "",
                "degraded": not pc,
                "projections": 0,
                "local_present": False,
                "tombstone_state": "",
                "sources": ["cloud_scan"],
                "first_seen": ts,
                "last_seen": ts,
            }
            items[item["item_id"]] = item
            stats["cloud_only_from_scan"] += 1
        stats["cloud_scanned_files"] = len(cloud_files)

    out = []
    for item in items.values():
        if item.get("stale") is True:
            continue
        clean = dict(item)
        clean.pop("_verdict_set", None)
        out.append(clean)
    return {"items": out, "stats": stats}


derive_shadow_items = deriveShadowItems


def aggregate(items: list, stats: dict, meta: Any = None) -> dict:
    """汇总成报告（只含统计与少量样本，避免大账本文件膨胀）。"""
    byState = emptyStateCounts()
    byAnchor = {"pickcode": 0, "source": 0, "local_rel": 0}
    unresolvedReasons: dict = {}
    samples = {"UNRESOLVED": [], "DELETE_INTENT": [], "DELETE_FAILED": [], "shared": []}
    weak = 0
    degraded = 0
    sharedItems = 0

    for item in items:
        state = item.get("state")
        byState[state] = (byState.get(state) or 0) + 1
        anchor_kind = item.get("anchor_kind")
        if anchor_kind not in byAnchor:
            byAnchor[anchor_kind] = 0
        byAnchor[anchor_kind] += 1
        if anchor_kind != "pickcode":
            weak += 1
        if item.get("degraded"):
            degraded += 1
        if item.get("shared_pickcode"):
            sharedItems += 1
            if len(samples["shared"]) < 10:
                samples["shared"].append({
                    "item_id": item.get("item_id"),
                    "pickcode": item.get("pickcode"),
                    "name": item.get("name"),
                })
        if state == STATES["UNRESOLVED"]:
            reason = item.get("reason") or REASONS["NO_COORDS"]
            unresolvedReasons[reason] = (unresolvedReasons.get(reason) or 0) + 1
            if len(samples["UNRESOLVED"]) < 10:
                samples["UNRESOLVED"].append({
                    "item_id": item.get("item_id"),
                    "name": item.get("name"),
                    "reason": reason,
                })
        if state == STATES["DELETE_INTENT"] and len(samples["DELETE_INTENT"]) < 10:
            samples["DELETE_INTENT"].append({
                "item_id": item.get("item_id"),
                "name": item.get("name"),
                "pickcode": item.get("pickcode"),
            })
        if state == STATES["DELETE_FAILED"] and len(samples["DELETE_FAILED"]) < 10:
            samples["DELETE_FAILED"].append({
                "item_id": item.get("item_id"),
                "name": item.get("name"),
                "pickcode": item.get("pickcode"),
            })

    total = len(items)
    meta_now = _jget(meta, "now", None) if _js_truthy(meta) else None
    gen_ts = meta_now if _js_truthy(meta_now) else _now_ms()
    ratio = _to_fixed_number(weak / total, 4) if total else 0
    return {
        "schema": SHADOW_SCHEMA,
        "generated_at": _offset_iso(gen_ts),
        "mode": "shadow_readonly",
        "note": "本报告只读派生，不改变任何行为；状态为观测口径，未执行任何迁移或网盘操作。",
        "source_counts": {
            "strm_records": stats.get("strm_records", 0),
            "upload_records": stats.get("upload_records", 0),
            "tombstones": stats.get("tombstones", 0),
            "snapshot_entries": stats.get("snapshot_entries", 0),
            "skipped_by_limit": stats.get("skipped_by_limit", 0),
            "sidecars_skipped": stats.get("sidecars_skipped", 0) or 0,
            "stale_excluded": stats.get("stale_excluded", 0) or 0,
            "cloud_scanned_files": stats.get("cloud_scanned_files", 0) or 0,
            "cloud_only_from_scan": stats.get("cloud_only_from_scan", 0) or 0,
        },
        "items_total": total,
        "by_state": byState,
        "by_anchor": byAnchor,
        "weak_anchor": {
            "count": weak,
            "ratio": ratio,
            "note": "anchor_kind != pickcode 的条目占比；比例越高，P1 的删除判定越依赖非 pickcode 证据。",
        },
        "degraded_items": degraded,
        "shared": {
            "pickcode_groups": stats.get("duplicate_pickcodes", 0),
            "items": sharedItems,
            "samples": samples["shared"],
        },
        "unresolved": {
            "count": byState.get(STATES["UNRESOLVED"]) or 0,
            "by_reason": unresolvedReasons,
            "recoverable_from_content": stats.get("recoverable_from_content", 0) or 0,
            "samples": samples["UNRESOLVED"],
        },
        "consistency": {
            "projection_without_upload": stats.get("projection_without_upload", 0),
            "tombstone_without_projection": stats.get("tombstone_without_projection", 0),
            "duplicate_pickcodes": stats.get("duplicate_pickcodes", 0),
        },
        "samples": {
            "DELETE_INTENT": samples["DELETE_INTENT"],
            "DELETE_FAILED": samples["DELETE_FAILED"],
        },
    }


def _js_str(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _js_num_for_cmp(v: Any) -> float:
    if v is None:
        return 0.0
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    if isinstance(v, (int, float)):
        try:
            return float(v)
        except Exception:
            return math.nan
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return 0.0
        try:
            return float(s)
        except ValueError:
            return math.nan
    return math.nan


def formatReportLine(report: Any) -> str:
    if not report:
        return "文件同步检查完成：暂无报告"
    s = _jget(report, "by_state", None) or {}
    weak_anchor = _jget(report, "weak_anchor", None)
    weak_raw = _js_num_for_cmp(_jget(weak_anchor, "count", None)) if _js_truthy(weak_anchor) else math.nan
    weak_val = weak_raw if (not math.isnan(weak_raw) and weak_raw != 0) else 0
    weak = int(weak_val) if isinstance(weak_val, float) and weak_val.is_integer() else weak_val
    extra = []
    if _js_num_for_cmp(_jget(s, "DELETE_INTENT")) > 0:
        extra.append(f"删除待处理 {_js_str(_jget(s, 'DELETE_INTENT'))} 个")
    if _js_num_for_cmp(_jget(s, "DELETE_FAILED")) > 0:
        extra.append(f"删除失败 {_js_str(_jget(s, 'DELETE_FAILED'))} 个")
    if _js_num_for_cmp(_jget(s, "UNRESOLVED")) > 0:
        extra.append(f"未能判断 {_js_str(_jget(s, 'UNRESOLVED'))} 个")
    pending_note = (
        "（网盘清单正在核对中，仅供参考，完成后自动更正）"
        if _jget(report, "cloud_ready", None) is False
        else ""
    )
    synced = _jget(s, "SYNCED") or 0
    cloud_only = _jget(s, "CLOUD_ONLY") or 0
    total = _jget(report, "items_total")
    text = (
        f"文件同步检查完成（本地记录）：共 {_js_str(total)} 个文件，"
        f"网盘和本地都有 {_js_str(synced)} 个，网盘有但本地缺 {_js_str(cloud_only)} 个"
        + pending_note
        + (("；" + "，".join(extra)) if extra else "")
    )
    if weak > 0:
        text += f"；其中 {_js_str(weak)} 个文件没能准确对上"
    return text


format_report_line = formatReportLine


def runShadow(options: Any) -> dict:
    """执行一次影子观测（只读 + 写自有报告文件）。"""
    opts = options if isinstance(options, dict) else {}
    store = opts.get("store")
    if store is None or isinstance(store, (str, bytes, int, float, bool, list, tuple, set)):
        raise ValueError("runShadow 需要 store")
    startedAt = _now_ms()
    now_num = _js_number(opts.get("now"))
    if math.isnan(now_num) or now_num == 0:
        now = _now_ms()
    else:
        now = int(now_num) if now_num.is_integer() else now_num
    dataDir = _jget(store, "dir", None) or _jget(store, "_dir", None) or ""
    config_raw = opts.get("config")
    config = config_raw if _js_truthy(config_raw) and not isinstance(config_raw, (str, bytes, int, float, bool, list)) else {}
    parsed_max = _parse_int_js(_jget(config, "strm_shadow_max_items", None))
    maxItems = parsed_max if parsed_max not in (None, 0) else SHADOW_MAX_ITEMS_DEFAULT

    get_strm = _jget(store, "getStrmRecords", None)
    if not callable(get_strm):
        get_strm = _jget(store, "get_strm_records", None)
    strmRecords = get_strm() if callable(get_strm) else {}
    get_upload = _jget(store, "getUploadRecords", None)
    if not callable(get_upload):
        get_upload = _jget(store, "get_upload_records", None)
    uploadStore = get_upload() if callable(get_upload) else None
    to_dict = _jget(uploadStore, "toDict", None) if uploadStore is not None else None
    if not callable(to_dict):
        to_dict = _jget(uploadStore, "to_dict", None) if uploadStore is not None else None
    uploadRecords = to_dict() if callable(to_dict) else {}

    tombstones = safeReadJson(os.path.join(str(dataDir), "strm_delete_tombstones.json")) if dataDir else {}
    snapshot = safeReadJson(os.path.join(str(dataDir), "strm_watch_snapshot.json")) if dataDir else {}

    derived = deriveShadowItems({
        "strmRecords": strmRecords,
        "uploadRecords": uploadRecords,
        "tombstones": tombstones,
        "snapshot": snapshot,
        "exists": opts.get("exists"),
        "maxItems": maxItems,
        "now": now,
        "parseCoords": opts.get("parseCoords"),
        "mediaExtensions": opts.get("mediaExtensions"),
        "strmRoots": opts.get("strmRoots"),
        "cloudIndex": opts.get("cloudIndex"),
    })

    report = aggregate(derived["items"], derived["stats"], {"now": now})
    report["duration_ms"] = _now_ms() - startedAt
    report["data_dir_ok"] = bool(dataDir)
    cloud_index = opts.get("cloudIndex")
    report["cloud_ready"] = bool(
        _js_truthy(cloud_index) and _jget(cloud_index, "ready", None) is True
    )

    if opts.get("write") is not False and dataDir:
        try:
            atomicWriteJson(os.path.join(str(dataDir), "shadow_items.json"), {
                "schema": SHADOW_SCHEMA,
                "generated_at": report["generated_at"],
                "items": derived["items"],
            })
            atomicWriteJson(os.path.join(str(dataDir), "shadow_report.json"), report)
            report["written"] = True
        except Exception as err:
            report["written"] = False
            report["write_error"] = str(err)[:300]

    return report


run_shadow = runShadow

__all__ = [
    "SHADOW_SCHEMA",
    "SHADOW_MAX_ITEMS_DEFAULT",
    "STATES",
    "ANCHOR_KINDS",
    "REASONS",
    "normalizeCloudPath",
    "normalize_cloud_path",
    "deriveItemId",
    "derive_item_id",
    "classifyProjection",
    "classify_projection",
    "classifyUploadRecord",
    "classify_upload_record",
    "probeRecoverable",
    "probe_recoverable",
    "mediaExtSet",
    "media_ext_set",
    "indexStrmBasenames",
    "index_strm_basenames",
    "safeReadJson",
    "safe_read_json",
    "atomicWriteJson",
    "atomic_write_json",
    "emptyStateCounts",
    "empty_state_counts",
    "deriveShadowItems",
    "derive_shadow_items",
    "aggregate",
    "formatReportLine",
    "format_report_line",
    "runShadow",
    "run_shadow",
]
