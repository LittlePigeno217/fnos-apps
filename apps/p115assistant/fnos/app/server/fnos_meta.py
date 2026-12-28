"""飞牛影视元数据/封面修复（只读飞牛 DB + 官方 authx 接口）。

背景：飞牛影视只在首次扫码（FirstScan）读取本地 NFO/封面；已存在条目重扫 /
刷新都不会替换封面或标题，导致「首次扫到时没有 poster/nfo」的旧条目永远缺
刮削资料。本模块用与官方前端相同的 authx 签名接口，把本地 NFO 的标题/简介
和本地海报写回飞牛影视已存在的条目（不删库、不改库配置、不碰观看记录）。

token 从飞牛影视自己的 user_token 表只读取得（需要 root；p115assistant 以
root 运行）。仅标准库实现。
"""
from __future__ import annotations

import glob
import hashlib
import json
import os
import random
import re
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

SALT = "NDzZTVxnRKP8Z0jXg1VAMonaG8akvh"
APIKEY = "16CCEB3D-AB42-077D-36A1-F355324E4237"
BASE = os.environ.get("FNOS_MEDIA_API") or "http://127.0.0.1:8005"
API = "/v/api/v1"
TIMEOUT = 12

DB_CANDIDATES = [
    "/usr/local/apps/@appdata/trim.media/database",
    "/vol1/@appdata/trim.media/database",
    "/vol2/@appdata/trim.media/database",
] + sorted(set(glob.glob("/vol*/@appdata/trim.media/database")) - {
    "/vol1/@appdata/trim.media/database",
    "/vol2/@appdata/trim.media/database",
})


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _pu(params: dict) -> str:
    parts = []
    for k in sorted(params or {}):
        v = params[k]
        if v is None:
            continue
        parts.append(urllib.parse.quote_plus(str(k)) + "=" +
                     urllib.parse.quote_plus(str(v)))
    return "&".join(parts).replace("+", "%20")


def _hu(a: str) -> str:
    t = re.sub(r"%(?![0-9A-Fa-f]{2})", "%25", a or "")
    try:
        return _md5(urllib.parse.unquote(t))
    except Exception:
        return _md5(a or "")


def _authx(path: str, params: dict, is_get: bool) -> str:
    a = _pu(params) if is_get else json.dumps(
        params or {}, separators=(",", ":"), ensure_ascii=False)
    o = _hu(a) if is_get else _md5(a)
    nonce = str(random.randint(100000, 999999))
    ts = str(int(time.time() * 1000))
    sig = _md5("_".join([SALT, path, nonce, ts, o, APIKEY]))
    return "nonce=%s&timestamp=%s&sign=%s" % (nonce, ts, sig)


def _request(method: str, path: str, token: str, body=None, query=None) -> dict:
    q = dict(query or {})
    if method == "GET":
        ax = _authx(path, q, True)
        data = None
    else:
        payload = body if body is not None else {}
        text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
        ax = _authx(path, payload, False)
        data = text.encode("utf-8")
    url = BASE + path + ("?" + urllib.parse.urlencode(q) if q else "")
    req = urllib.request.Request(
        url, data=data, method=method,
        headers={"User-Agent": "Mozilla/5.0",
                 "Content-Type": "application/json",
                 "authx": ax, "Authorization": token or ""})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except Exception as e:
        return {"code": -1, "msg": repr(e)[:160]}


class Client:
    def __init__(self, token: str):
        self.token = token

    def _ok(self, r: dict, what: str):
        if r.get("code") != 0:
            raise RuntimeError("%s: %s %s" % (what, r.get("code"), r.get("msg")))
        return r.get("data")

    def list(self):
        d = self._ok(_request("GET", API + "/mdb/list", self.token), "mdb/list")
        libs = d.get("list") if isinstance(d, dict) else d
        return list(libs or [])

    def scan(self, guid: str) -> None:
        self._ok(_request("POST", API + "/mdb/scan/" + guid, self.token, body={}), "mdb/scan")

    def get_edit_detail(self, item_guid: str) -> dict:
        d = self._ok(
            _request("POST", API + "/item/getEditDetail", self.token,
                     body={"item_guid": item_guid}),
            "getEditDetail",
        )
        return dict(d or {})

    def save_edit_detail(self, payload: dict) -> None:
        self._ok(_request("POST", API + "/item/saveEditDetail", self.token,
                          body=payload), "saveEditDetail")

    def upload_image(self, file_path: str, image_type: str = "poster") -> str:
        with open(file_path, "rb") as f:
            data = f.read()
        if not data:
            raise RuntimeError("upload: 图片为空")
        boundary = uuid.uuid4().hex
        body = ("--%s\r\nContent-Disposition: form-data; name=\"image_type\""
                "\r\n\r\n%s\r\n" % (boundary, image_type)).encode()
        fname = os.path.basename(str(file_path)) or "poster.jpg"
        body += ("--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                 "filename=\"%s\"\r\nContent-Type: application/octet-stream"
                 "\r\n\r\n" % (boundary, fname)).encode()
        body += data + b"\r\n"
        body += ("--%s--\r\n" % boundary).encode()
        path = API + "/image/temp/upload"
        nonce = str(random.randint(100000, 999999))
        ts = str(int(time.time() * 1000))
        bh = hashlib.md5(body).hexdigest()
        ax = "nonce=%s&timestamp=%s&sign=%s" % (
            nonce, ts, _md5("_".join([SALT, path, nonce, ts, bh, APIKEY])))
        req = urllib.request.Request(
            BASE + path, data=body, method="POST",
            headers={"User-Agent": "Mozilla/5.0",
                     "Content-Type": "multipart/form-data; boundary=" + boundary,
                     "authx": ax, "Authorization": self.token or ""})
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
        except Exception as e:
            raise RuntimeError("upload: %r" % (e,)) from e
        if d.get("code") != 0:
            raise RuntimeError("upload: %s %s" % (d.get("code"), d.get("msg")))
        hp = str((d.get("data") or {}).get("hash_path") or "")
        if not hp.startswith("/"):
            raise RuntimeError("upload: 未返回 hash_path: %s" % str(d)[:120])
        return hp


def db_dir() -> str:
    for d in DB_CANDIDATES:
        if os.path.exists(os.path.join(d, "trimactivity.db")) and \
           os.path.exists(os.path.join(d, "trimmedia.db")):
            return d
    return ""


def _db_path():
    d = db_dir()
    return os.path.join(d, "trimmedia.db") if d else ""


def _admin_tokens():
    d = db_dir()
    if not d:
        return []
    try:
        a = sqlite3.connect("file:" + os.path.join(d, "trimactivity.db") +
                            "?mode=ro", uri=True, timeout=2)
        m = sqlite3.connect("file:" + os.path.join(d, "trimmedia.db") +
                            "?mode=ro", uri=True, timeout=2)
        admins = {r[0] for r in m.execute(
            "select guid from user where is_admin=1 and status=1")}
        rows = a.execute(
            "select token,user_guid from user_token where status=1 "
            "order by update_time desc").fetchall()
        a.close()
        m.close()
    except Exception:
        return []
    out = []
    for t, ug in rows:
        if ug in admins and re.fullmatch(r"[0-9a-fA-F]{32}", t or ""):
            out.append(t)
    return out


def pick_client():
    for t in _admin_tokens():
        c = Client(t)
        try:
            c.list()
            return c
        except Exception:
            continue
    return None


def _tag(text: str, tag: str) -> str:
    m = re.search(r"<%s>(?:<!\[CDATA\[(.*?)\]\]>|(.*?))</%s>" % (tag, tag),
                  text, re.S)
    if not m:
        return ""
    from html import unescape
    return unescape((m.group(1) if m.group(1) is not None else m.group(2) or "")).strip()


def read_nfo(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            s = f.read()
    except Exception:
        return {}
    out = {
        "title": _tag(s, "title"),
        "originaltitle": _tag(s, "originaltitle"),
        "plot": _tag(s, "plot") or _tag(s, "originalplot"),
        "outline": _tag(s, "outline"),
    }
    if out["title"]:
        return out
    try:
        root = ET.fromstring(s)
        t = root.findtext("title") or ""
        out["title"] = (t or "").strip()
        out["plot"] = (root.findtext("plot") or "").strip()
    except Exception:
        pass
    return out


def _poster_for(dirpath: str, stem: str):
    for nm in (stem + "-poster.jpg", stem + "-poster.png",
               "poster.jpg", "poster.png", "folder.jpg"):
        p = os.path.join(dirpath, nm)
        if os.path.isfile(p):
            return p
    return ""


def _fanart_for(dirpath: str, stem: str):
    for nm in (stem + "-fanart.jpg", stem + "-fanart.png",
               "fanart.jpg", "fanart.png", "backdrop.jpg"):
        p = os.path.join(dirpath, nm)
        if os.path.isfile(p):
            return p
    return ""


_DB_DEBUG = {}


def _db_items(root: str) -> list:
    db = _db_path()
    if not db:
        _DB_DEBUG["err"] = "db not found"
        return []
    try:
        con = sqlite3.connect("file:" + db + "?mode=ro", uri=True, timeout=3)
        con.row_factory = sqlite3.Row
        rows = con.execute(
            "SELECT im.path AS path, i.guid AS item_guid, i.title AS title, "
            "i.overview AS overview, i.posters AS posters "
            "FROM item_media im JOIN item i ON i.guid = im.item_guid "
            "WHERE im.path LIKE ?", (os.path.abspath(root).rstrip("/") + "/%",)
        ).fetchall()
        con.close()
    except Exception as e:
        _DB_DEBUG["err"] = repr(e)[:200]
        return []
    _DB_DEBUG.clear()
    return [dict(r) for r in rows]


def db_debug_sample() -> dict:
    db = _db_path()
    out = {"db": db}
    if not db:
        return out
    try:
        con = sqlite3.connect("file:" + db + "?mode=ro", uri=True, timeout=3)
        out["tables"] = [r[0] for r in con.execute(
            "select name from sqlite_master where type='table'").fetchall()]
        try:
            out["item_count"] = con.execute("select count(*) from item").fetchone()[0]
            out["media_count"] = con.execute("select count(*) from item_media").fetchone()[0]
            out["sample_paths"] = [r[0] for r in con.execute(
                "select path from item_media limit 5").fetchall()]
            out["strm_paths"] = [r[0] for r in con.execute(
                "select path from item_media where path like '%.strm' limit 3").fetchall()]
            out["strm_total"] = con.execute(
                "select count(*) from item_media where path like '%.strm'").fetchone()[0]
            out["strm_adult"] = con.execute(
                "select count(*) from item_media where path like '%/Strm/成人库/%'").fetchone()[0]
            out["mdb_cols"] = [r[1] for r in con.execute("pragma table_info(mediadb_config)").fetchall()]
            out["mdb_rows"] = [dict(zip(out["mdb_cols"], row)) for row in con.execute(
                "select * from mediadb_config").fetchall()][:10]
        except Exception as e:
            out["query_err"] = repr(e)[:200]
        con.close()
    except Exception as e:
        out["err"] = repr(e)[:200]
    return out


def inspect(root: str, limit: int = 9999) -> dict:
    """只读检查：飞牛影视里 root 下条目的标题/封面状态 + 本地 nfo/poster 情况。"""
    root = os.path.abspath(root)
    rows = _db_items(root)
    by_path = {}
    for r in rows:
        by_path[str(r.get("path") or "")] = r
    local = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != "#recycle"]
        for fn in sorted(fns):
            if not fn.lower().endswith(".strm"):
                continue
            vp = os.path.join(dp, fn)
            stem = os.path.splitext(fn)[0]
            nfo = ""
            for cand in (stem + ".nfo", "movie.nfo"):
                p = os.path.join(dp, cand)
                if os.path.isfile(p):
                    nfo = p
                    break
            local.append({
                "path": vp,
                "stem": stem,
                "nfo": nfo,
                "poster": _poster_for(dp, stem),
                "fanart": _fanart_for(dp, stem),
                "item_guid": (by_path.get(vp) or {}).get("item_guid") or "",
                "fnos_title": (by_path.get(vp) or {}).get("title") or "",
                "fnos_overview": (by_path.get(vp) or {}).get("overview") or "",
                "fnos_posters": (by_path.get(vp) or {}).get("posters") or "",
            })
    total = len(local)
    with_item = sum(1 for x in local if x["item_guid"])
    no_poster = sum(1 for x in local if x["item_guid"] and not x["fnos_posters"])
    same_title = 0
    for x in local:
        if not x["item_guid"] or not x["nfo"]:
            continue
        t = read_nfo(x["nfo"]).get("title") or ""
        if t and t == x["fnos_title"]:
            same_title += 1
    return {
        "success": True,
        "data": {
            "root": root,
            "db_dir": db_dir(),
            "db_debug": db_debug_sample(),
            "db_err": _DB_DEBUG.get("err") or "",
            "db_rows_in_root": len(rows),
            "local_strm": total,
            "with_item": with_item,
            "no_poster": no_poster,
            "title_matches_nfo": same_title,
            "items": local[:limit],
            "db_only": [p for p in by_path if p not in {x["path"] for x in local}][:20],
        },
    }


def repair(root: str, write: bool = False, limit: int = 0,
           only_missing: bool = True) -> dict:
    """把本地 NFO(标题/简介) 与本地海报写回飞牛影视已存在条目。"""
    root = os.path.abspath(root)
    c = pick_client()
    if c is None:
        return {"success": False, "message": "取不到飞牛影视管理员令牌（需要 root 或 DB 不可读）"}
    rows = _db_items(root)
    by_path = {str(r.get("path") or ""): r for r in rows}
    if not rows:
        return {"success": False, "message": "飞牛影视库里未找到该目录的条目",
                "data": {"root": root, "db_rows": 0}}

    targets = []
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != "#recycle"]
        for fn in sorted(fns):
            if not fn.lower().endswith(".strm"):
                continue
            vp = os.path.join(dp, fn)
            info = by_path.get(vp)
            if not info:
                continue
            stem = os.path.splitext(fn)[0]
            nfo_path = ""
            for cand in (stem + ".nfo", "movie.nfo"):
                p = os.path.join(dp, cand)
                if os.path.isfile(p):
                    nfo_path = p
                    break
            nfo = read_nfo(nfo_path) if nfo_path else {}
            poster = _poster_for(dp, stem)
            need = (not str(info.get("posters") or "")) or \
                   (nfo.get("title") and nfo["title"] != str(info.get("title") or ""))
            if only_missing and not need:
                continue
            targets.append((vp, str(info["item_guid"]), nfo, poster))
    if limit:
        targets = targets[:limit]

    results = []
    backups = []
    ok = changed = failed = 0
    for vp, guid, nfo, poster in targets:
        rec = {"path": vp, "item_guid": guid, "actions": []}
        try:
            d = c.get_edit_detail(guid)
            old_title = str(d.get("title") or "")
            old_overview = str(d.get("overview") or "")
            old_posters = str(d.get("posters") or "")
            want_title = str(nfo.get("title") or "").strip()
            want_plot = str(nfo.get("plot") or nfo.get("outline") or "").strip()
            if not write:
                acts = []
                if want_title and want_title != old_title:
                    acts.append("title")
                if want_plot and want_plot != old_overview:
                    acts.append("overview")
                if poster and not old_posters:
                    acts.append("poster")
                rec["actions"] = acts or ["same"]
                results.append(rec)
                ok += 1
                continue
            new_poster = ""
            if poster:
                new_poster = c.upload_image(poster, "poster")
            changed_any = False
            for attempt in (1, 2):
                d = c.get_edit_detail(guid)
                d["item_guid"] = guid
                if want_title:
                    d["title"] = want_title
                    d["title_locked"] = True
                if want_plot:
                    d["overview"] = want_plot
                    d["overview_locked"] = True
                if new_poster:
                    d["posters"] = new_poster
                c.save_edit_detail(d)
                time.sleep(1.0)
                chk = c.get_edit_detail(guid)
                t_ok = (not want_title) or str(chk.get("title") or "") == want_title
                o_ok = (not want_plot) or str(chk.get("overview") or "") == want_plot
                p_ok = (not new_poster) or str(chk.get("posters") or "") == new_poster
                if t_ok and o_ok and p_ok:
                    changed_any = True
                    break
            if changed_any:
                backups.append({"item_guid": guid, "path": vp,
                                "old_title": old_title, "old_overview": old_overview,
                                "old_posters": old_posters,
                                "new_title": want_title, "new_overview": want_plot,
                                "new_posters": new_poster})
                rec["actions"] = [x for x, y in (("title", want_title),
                                                 ("overview", want_plot),
                                                 ("poster", new_poster)) if y]
                changed += 1
                ok += 1
            else:
                rec["actions"] = ["failed_verify"]
                failed += 1
        except Exception as e:
            rec["actions"] = ["error:" + str(e)[:80]]
            failed += 1
        results.append(rec)

    backup_file = ""
    if backups:
        try:
            bd = "/vol1/@appdata/p115assistant/fnos_meta_backups"
            os.makedirs(bd, exist_ok=True)
            backup_file = os.path.join(bd, time.strftime("%Y%m%d-%H%M%S") + ".json")
            with open(backup_file, "w", encoding="utf-8") as f:
                json.dump({"root": root, "items": backups}, f,
                          ensure_ascii=False, indent=2)
        except Exception:
            backup_file = ""
    return {
        "success": True,
        "message": ("写入完成：更新 %d / 失败 %d" % (changed, failed)) if write
                   else ("预览：待修复 %d 条" % ok),
        "data": {"root": root, "write": bool(write), "targets": len(targets),
                 "changed": changed, "failed": failed, "backup": backup_file,
                 "results": results},
    }


def scan_dirs(paths, log=None) -> dict:
    """触发飞牛影视仅扫描给定本地目录所属的媒体库（不扫全库）。

    飞牛影视不会实时感知 Strm 目录里新增的文件；在 .strm 与 sidecar 落盘后
    主动调用官方 /v/api/v1/mdb/scan/{guid} 精确扫描受影响的子目录，让新片
    立即入库。重复扫描（-14 Task duplicate）视为已有任务在跑，直接跳过。
    """
    c = pick_client()
    if c is None:
        return {"success": False, "message": "取不到飞牛影视管理员令牌"}
    try:
        dl = _request("GET", API + "/mdb/list", c.token)
    except Exception as e:
        return {"success": False, "message": "读媒体库列表失败：%s" % e}
    if dl.get("code") != 0:
        return {"success": False, "message": "读媒体库列表失败：%s" % dl.get("msg")}
    libs = []
    for m in (dl.get("data") or []):
        if not isinstance(m, dict):
            continue
        guid = str(m.get("guid") or "")
        dirs = m.get("dir_list") or []
        if isinstance(dirs, str):
            dirs = [dirs]
        for d in dirs:
            if guid and d:
                libs.append((guid, str(d).rstrip("/") + "/"))
    grouped = {}
    for p in paths or []:
        raw = str(p or "").strip()
        if not raw:
            continue
        try:
            rp = os.path.realpath(raw)
        except Exception:
            rp = os.path.normpath(raw)
        best = None
        for guid, prefix in libs:
            if rp == prefix.rstrip("/") or rp.startswith(prefix):
                if best is None or len(prefix) > len(best[1]):
                    best = (guid, prefix)
        if best:
            grouped.setdefault(best[0], set()).add(
                (rp if rp.endswith("/") else rp + "/")
            )
    results = []
    for guid, dirs in grouped.items():
        path = API + "/mdb/scan/" + guid
        try:
            d = _request("POST", path, c.token, body={"dir_list": sorted(dirs)})
        except Exception as e:
            results.append({"guid": guid, "code": -1, "msg": repr(e)[:120]})
            continue
        code = d.get("code")
        if code == -14:  # 已有扫描任务在跑
            continue
        results.append({"guid": guid, "code": code, "msg": d.get("msg")})
        if log:
            log("飞牛影视媒体库扫描 %s：%s" % (
                guid[:8], "完成" if code == 0 else str(d.get("msg") or code)
            ))
    return {"success": True, "data": results}


def auto_sync_bg(roots, log=None, delay: int = 15,
                 retries: int = 2, retry_delay: int = 60,
                 scan_wait: int = 5) -> None:
    """STRM 新增/更新后，延迟在后台把本地 NFO/海报兜底写进飞牛影视。

    飞牛影视新扫到 .strm 后首次入库一般会自己读本地 NFO/封面；若首扫时机不巧
    没读到，之后重扫不会补 —— 这里延迟兜底，只处理 posters 为空或标题与
    NFO 不一致的条目（已一致的不动，幂等）。仅处理传入 root，不删库不改配置。

    飞牛影视扫描新 .strm 有延迟：若兜底跑得太早、库里还没这个条目，按
    retry_delay 延后重试（默认两次），避免条目刚入库就定格在旧资料上。
    """
    uniq = []
    for r in roots or []:
        r = str(r or "").strip()
        if r and r not in uniq:
            uniq.append(r)
    if not uniq:
        return

    def _run():
        try:
            if delay:
                time.sleep(delay)
            for root in uniq:
                for attempt in range(max(1, retries + 1)):
                    try:
                        # 飞牛影视不会实时感知新增 .strm：先按受影响目录精确
                        # 触发一次媒体库扫描，落库后再兜底写回 nfo/海报
                        try:
                            scan_dirs([root], log=log)
                        except Exception as e:
                            if log:
                                log("飞牛影视媒体库扫描失败 %s：%s" % (root, str(e)[:120]))
                        if scan_wait:
                            time.sleep(scan_wait)
                        res = repair(root, write=True, limit=0, only_missing=True)
                        msg = str(res.get("message") or "")
                        if log:
                            log("飞牛影视元数据兜底同步 %s：%s" % (
                                os.path.basename(root.rstrip("/")) or root,
                                msg or res.get("success"),
                            ))
                        # 飞牛还没扫到该目录的条目时等下一轮，其余结果（成功/
                        # 无需修改/其它错误）直接收尾，避免无谓重试
                        if res.get("success") is False and "未找到该目录的条目" in msg:
                            if attempt < retries:
                                time.sleep(retry_delay)
                                continue
                        break
                    except Exception as e:
                        if log:
                            log("飞牛影视元数据兜底同步失败 %s：%s" % (root, str(e)[:120]))
                        break
        except Exception:
            pass

    try:
        threading.Thread(target=_run, daemon=True, name="fnos-meta-sync").start()
    except Exception:
        pass
