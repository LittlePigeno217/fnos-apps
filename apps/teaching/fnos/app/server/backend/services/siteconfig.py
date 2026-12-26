"""
站点与下载器配置的统一入口。

历史
----
改造前，站点配置散落在 7 处外部调用里。
后来配置迁到本地 SQLite，这个门面统一收敛了所有调用点。

⚠️ 2026-12-12：外部配置桥接已彻底移除。
   本项目完全独立，站点/下载器/qB 配置的唯一来源就是本地库。

   原来是「本地库为空 → 回退外部桥接」，现在改成：
   本地库为空 → 返回空列表 + 明确错误信息，前端提示去设置页添加。

   为什么去掉兜底：外部桥接已不存在，兜底等于「注定失败还要等超时」，
   把真实原因（本地没配站点）掩盖成了网络错误。
"""

from __future__ import annotations

import logging
import re
import traceback
from urllib.parse import urlsplit
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)


def redact_proxy_url(value: Any) -> str:
    """展示专用；运行时仍使用原始地址，账号和密码均不出后端。"""
    value = str(value or "")
    if "@" not in value:
        return value
    try:
        parts = urlsplit(value)
        if not parts.scheme or "@" not in parts.netloc or not parts.hostname:
            return "代理地址无效"
        parts.port  # 同时校验畸形端口，不返回其中的敏感文本。
        host = parts.netloc.rsplit("@", 1)[1]
        return parts._replace(netloc="***:***@" + host).geturl()
    except ValueError:
        return "代理地址无效"


def public_proxy(cfg: Dict[str, Any]) -> Dict[str, Any]:
    return {**cfg, "url": redact_proxy_url(cfg.get("url"))}


def resolve_proxy_url(value: Any, previous: str) -> str:
    """脱敏值只能回填原地址，避免把旧凭据发送到新主机。空串仍为清空。"""
    value = str(value or "").strip()
    if "***:***@" in value:
        if previous and value == redact_proxy_url(previous):
            return previous
        raise ValueError("代理地址已脱敏；修改地址时请重新填写账号密码")
    return value


_URL_USERINFO = re.compile(r'([a-zA-Z][a-zA-Z0-9+.-]*://)[^\s/?#]*@')


def redact_proxy_text(value: Any) -> str:
    return _URL_USERINFO.sub(r'\1***:***@', str(value))


def install_proxy_log_redaction() -> None:
    """在日志格式化前统一清理消息、参数和异常链，覆盖子日志器。"""
    previous = logging.getLogRecordFactory()
    if getattr(previous, '_teaching_proxy_redaction', False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        record.msg = redact_proxy_text(record.getMessage())
        record.args = ()
        if record.exc_info:
            record.exc_text = redact_proxy_text(''.join(traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        if record.stack_info:
            record.stack_info = redact_proxy_text(record.stack_info)
        return record

    factory._teaching_proxy_redaction = True
    logging.setLogRecordFactory(factory)


def _db():
    """延迟导入，避免循环依赖。"""
    from ..runtime import db

    return db


def local_site_count() -> int:
    try:
        return len(_db().list_sites(active_only=True))
    except Exception:
        return 0


def sites(force: bool = False) -> Tuple[List[Dict[str, Any]], str]:
    """
    站点列表（只返回本地库中启用的站点）。

    :return: (站点列表, 错误信息)
    """
    db = _db()
    try:
        rows = db.list_sites(active_only=True)
    except Exception as e:
        logger.warning(f"读本地站点失败：{e}")
        return [], f"读站点配置失败：{e}"

    if not rows:
        return [], "还没有启用的站点，请到「设置 → 数据源 → PT 站点」添加"

    return [_to_legacy(r) for r in rows], ""


def _to_legacy(r: Dict[str, Any]) -> Dict[str, Any]:
    """
    本地行 → 上层期望的字段形状。

    上层（sites.py / browse.py / pt_square.py）用的是这套字段名，
    这里做一次映射，避免去改十几处调用点。
    """
    return {
        "id": r.get("id"),
        "name": r.get("name") or "",
        "domain": r.get("domain") or "",
        "url": r.get("domain") or "",
        # ⚠️ 导入脚本写库时没带 is_active，值为 NULL。
        #    bool(None) = False 会把站点全过滤掉，表现为「配了 Key 却没内容」。
        #    约定：NULL 视为启用，只有显式 0 才停用。
        "active": r.get("is_active") is None or bool(r.get("is_active")),
        "is_active": r.get("is_active") is None or bool(r.get("is_active")),
        "apikey": r.get("apikey") or "",
        "token": r.get("token") or "",
        "cookie": r.get("cookie") or "",
        "ua": r.get("ua") or "",
        "proxy": bool(r.get("proxy")),
        "proxy_url": _proxy_url_for(r),
        "timeout": int(r.get("timeout") or 15),
        "pri": int(r.get("pri") or 0),
        "adapter": r.get("adapter") or "",
        # 规则型站点的配置 JSON（配置驱动，新增站点无需改代码）
        "rule_json": r.get("rule_json") or "",
        "mp_id": r.get("mp_id"),
        "_source": "local",
    }


def _proxy_url_for(row: Dict[str, Any]) -> str:
    """
    解析该站点该用哪个代理 URL。

    ⚠️ 关键设计：**由站点自己决定走不走代理**，不是全局一刀切。

    全局只提供「代理地址」这个资源，不强制所有站点使用 ——
    否则内网能直连的站点也被塞进代理，又慢又可能被代理拦。

    优先级：
      1. 站点 proxy=False          → 直连（不管全局开没开）
      2. 站点自己的 proxy_url      → 用它（个别站走另一条线）
      3. 站点 proxy=True + 全局地址 → 用全局地址
      4. 其它                       → 直连
    """
    if not row.get("proxy"):
        return ""

    own = str(row.get("proxy_url") or "").strip()
    if own:
        return own

    gurl = str(global_proxy().get("url") or "").strip()
    return gurl


def global_proxy() -> Dict[str, Any]:
    """
    全局代理配置。

    存在 settings 表（key='proxy'），结构：
        { "url": "http://192.168.1.100:7890", "no_proxy": "localhost,127.0.0.1" }
    （没有 enabled 字段：全局只提供地址，走不走由各站点自己的 proxy 开关决定）
    """
    try:
        v = _db().get_setting("proxy") or {}
    except Exception:
        return {"url": "", "no_proxy": ""}

    if isinstance(v, str):
        try:
            import json

            v = json.loads(v)
        except Exception:
            v = {}
    if not isinstance(v, dict):
        v = {}

    return {
        "url": str(v.get("url") or ""),
        "no_proxy": str(v.get("no_proxy") or ""),
    }


def save_global_proxy(cfg: Dict[str, Any]) -> Dict[str, Any]:
    payload = {
        "url": resolve_proxy_url(cfg.get("url"), global_proxy().get("url", "")),
        "no_proxy": str(cfg.get("no_proxy") or "").strip(),
    }
    _db().set_setting("proxy", payload)
    return payload


def site_by_id(site_id: Any) -> Optional[Dict[str, Any]]:
    for s in sites()[0]:
        if str(s.get("id")) == str(site_id):
            return s
    return None


def downloaders() -> Tuple[List[Dict[str, Any]], str]:
    """下载器列表（本地库唯一来源）。"""
    db = _db()
    try:
        rows = db.list_downloaders()
    except Exception as e:
        logger.warning(f"读本地下载器失败：{e}")
        return [], f"读下载器配置失败：{e}"

    if not rows:
        return [], "还没有配置下载器，请到「设置 → 下载器」添加"

    return rows, ""


def qb_config() -> Tuple[Optional[Dict[str, Any]], str]:
    """qB 连接配置：本地取默认且启用的 qbittorrent。"""
    db = _db()
    try:
        for d in db.list_downloaders(enabled_only=True):
            if (d.get("type") or "") == "qbittorrent":
                if d.get("host"):
                    return d, ""
    except Exception as e:
        logger.warning(f"读本地 qB 配置失败：{e}")
        return None, f"读 qB 配置失败：{e}"

    return None, "没有启用的 qBittorrent 下载器，请到「设置 → 下载器」配置"


def source_info() -> Dict[str, Any]:
    """给健康检查用：配置来自哪（现在恒为 local）。"""
    n = local_site_count()
    try:
        dls = len(_db().list_downloaders())
    except Exception:
        dls = 0
    return {
        "source": "local",
        "local_sites": n,
        "local_downloaders": dls,
    }
