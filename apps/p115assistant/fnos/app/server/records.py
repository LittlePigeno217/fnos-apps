"""上传增量记录与任务历史（records.js 移植）。"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path


class IncrementalRecordStore:
    def __init__(self, records=None):
        self._records = records if isinstance(records, dict) else {}

    @staticmethod
    def fingerprint(p):
        st = os.stat(p)
        return {"size": int(st.st_size), "mtime_ns": str(st.st_mtime_ns)}

    @staticmethod
    def path_key(p):
        raw = str(p)
        try:
            home = os.path.expanduser("~")
            raw = raw.replace("\\", "/")
            if not os.path.isabs(raw):
                raw = os.path.join(home, raw)
            raw = os.path.normpath(raw)
        except Exception:
            pass
        return raw.replace("\\", "/").lower()

    pathKey = path_key

    def _stored_key(self, p):
        raw = str(p)
        if raw in self._records:
            return raw
        wanted = IncrementalRecordStore.path_key(raw)
        for key in list(self._records.keys()):
            if IncrementalRecordStore.path_key(key) == wanted:
                return key
        return None

    _storedKey = _stored_key

    def has_changed(self, p, target=None, metadata=None) -> bool:
        current = IncrementalRecordStore.fingerprint(p)
        previous = self._records.get(self._stored_key(p) or "")
        if not previous:
            return True
        for key, value in current.items():
            if str(previous.get(key)) != str(value):
                return True
        if target is not None and previous.get("target") != target:
            return True
        if metadata:
            for key, value in metadata.items():
                if previous.get(key) != value:
                    return True
        return False

    hasChanged = has_changed

    def some_for(self, target) -> bool:
        for key in list(self._records.keys()):
            r = self._records[key]
            if isinstance(r, dict) and str(r.get("target") or "") == str(target or ""):
                return True
        return False

    someFor = some_for

    def mark_uploaded(self, p, target, uploaded_at=None, metadata=None):
        now = time.localtime()
        iso = time.strftime("%Y-%m-%dT%H:%M:%S", now)
        fp = IncrementalRecordStore.fingerprint(p)
        record = {
            "size": fp["size"],
            "mtime_ns": fp["mtime_ns"],
            "target": target,
            "uploaded_at": uploaded_at or iso,
        }
        if metadata:
            record.update(metadata)
        self._records[str(p)] = record

    markUploaded = mark_uploaded

    def update_metadata(self, p, metadata):
        key = self._stored_key(p)
        record = self._records.get(key or "")
        if not record:
            raise RuntimeError(f"上传记录不存在: {p}")
        record.update(metadata or {})

    updateMetadata = update_metadata

    def get_by_key(self, key):
        record = self._records.get(self._stored_key(key) or "")
        return dict(record) if record else {}

    getByKey = get_by_key

    def upsert_by_key(self, key, record):
        stored = self._stored_key(key)
        if stored is not None and stored != str(key):
            del self._records[stored]
        self._records[str(key)] = dict(record or {})

    upsertByKey = upsert_by_key

    def delete_by_key(self, key):
        stored = self._stored_key(key)
        if stored is not None:
            del self._records[stored]

    deleteByKey = delete_by_key

    def get(self, p):
        record = self._records.get(self._stored_key(p) or "")
        return dict(record) if record else {}

    def remove(self, p):
        key = self._stored_key(p)
        if key is not None:
            del self._records[key]

    def to_dict(self):
        return json.loads(json.dumps(self._records))

    toDict = to_dict

    def recent_media(self, media_extensions, limit=12):
        limit = limit or 12
        items = []
        for p, record in self._records.items():
            ext = os.path.splitext(p)[1].lower()
            if ext not in media_extensions:
                continue
            uploaded_at = str((record or {}).get("uploaded_at") or "")
            if not uploaded_at:
                continue
            items.append({
                "name": os.path.basename(p),
                "path": p,
                "target": str((record or {}).get("target") or ""),
                "uploaded_at": uploaded_at,
                "method": str((record or {}).get("method") or "upload"),
            })
        items.sort(key=lambda x: x["uploaded_at"], reverse=True)
        return items[:limit]

    recentMedia = recent_media


class TaskHistory:
    def __init__(self, items=None, limit=50):
        self.limit = limit or 50
        self.items = list(items or [])[: self.limit]

    def add(self, item):
        self.items.insert(0, item)
        self.items = self.items[: self.limit]
