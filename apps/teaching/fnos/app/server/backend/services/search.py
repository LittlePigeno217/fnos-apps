"""
搜索服务：跨站搜索 → 番号识别 → 评分排序 → 去重。

站点分工：
- M-Team / Rousi：本服务直接调 API（原生适配器）
- 其他站点：无可用的原生适配器，**不参与搜索**

⚠️ 2026-12-12：外部配置桥接已彻底移除。
   原来「其他站点走外部转发」的兜底路径已删除 ——
   本项目完全独立，配置与搜索全部自持。
"""

import logging
from typing import Any, Dict, List, Optional, Tuple

from ..clients import sites as site_client
from ..core import recognize, scoring
from ..core import rule_defaults, rule_engine

logger = logging.getLogger(__name__)

#: 搜索提示语成功/失败判别：成功提示统一带「命中/未命中」，其余带错误特征。
_OK_MSG_HINTS = ("命中", "未命中")
_ERR_MSG_HINTS = (
    "失败", "异常", "错误", "未配置", "无法", "不支持", "缺少",
    "超时", "timeout", "无响应", "HTTP 4", "HTTP 5", "拒绝", "解析失败",
)


def _msg_is_error(msg: str) -> bool:
    """判断站点/源的搜索提示是不是失败信息。"""
    text = str(msg or "").strip()
    if not text:
        return False
    if any(k in text for k in _OK_MSG_HINTS):
        return False
    low = text.lower()
    return any(k.lower() in low for k in _ERR_MSG_HINTS)


class SearchService:
    """搜索服务。"""

    def __init__(self):
        pass

    # ------------------------------------------------------------------

    def _native_sites(self) -> List[Dict[str, Any]]:
        """
        取出有原生适配器的站点（M-Team / Rousi）。

        没有原生适配器的站点（adapter=mp）直接跳过 ——
        它们没有原生适配器，不参与搜索。
        """
        from . import siteconfig

        all_sites, err = siteconfig.sites()
        if err:
            logger.warning(f"读站点配置失败：{err}")
            return []

        native = []
        for s in all_sites:
            # NULL 视为启用（导入脚本没写这个字段）
            if s.get("is_active") is False:
                continue
            adapter = site_client.detect_adapter(s)
            if site_client.is_supported(s):
                native.append(s)
        return native

    def search(
        self,
        keyword: str,
        site_ids: Optional[List[int]] = None,
        include_mp_sites: bool = False,
        rule: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """
        跨站搜索。

        :param keyword: 番号或关键词
        :param site_ids: 限定站点（None=全部可用站点）
        :param include_mp_sites: 已废弃，保留参数兼容老调用方（不再生效）
        :param rule: 评分规则
        :return: {number, items, messages, ...}
        """
        keyword = (keyword or "").strip()
        if not keyword:
            return {"ok": False, "error": "关键词不能为空", "items": []}

        # 识别番号
        number = recognize.extract_number(keyword)

        native_sites = self._native_sites()
        if site_ids:
            native_sites = [s for s in native_sites if s.get("id") in site_ids]

        if not native_sites:
            return {
                "ok": False,
                "error": "没有可用的直连站点（需要 M-Team 或 Rousi）",
                "items": [],
            }

        rows: List[Dict[str, Any]] = []
        messages: List[str] = []
        errors: List[str] = []
        ok_sources = 0

        # 1) 直连站点
        for site in native_sites:
            try:
                site_rows, msg = site_client.search_site(
                    site, keyword, proxy=str(site.get("proxy_url") or "")
                )
                messages.append(msg)
                if _msg_is_error(msg):
                    errors.append(str(msg))
                else:
                    ok_sources += 1
                    rows.extend(site_rows)
            except Exception as e:
                logger.exception(f"搜索 {site.get('name')} 异常")
                err_msg = f"{site.get('name')} 搜索异常：{e}"
                messages.append(err_msg)
                errors.append(err_msg)

        # 2) 外部 BT / 资源库源（照原插件 btsources + btMode 三档）
        #
        #    off      = 完全不搜 BT
        #    fallback = 仅当 PT 一个合格候选都没有时才兜底
        #    always   = 与 PT 同搜
        #
        # 提示词统一带「BT·源名」，前端据此区分来源。
        bt_rows: List[Dict[str, Any]] = []
        rule_map = rule or {}
        bt_mode = str(rule_map.get("btMode") or "fallback").lower()
        if bt_mode in ("fallback", "always"):
            try:
                bt_rows, bt_msgs = self._search_bt_sources(
                    keyword, number or keyword, prefer_pt=bool(rule_map.get("preferPtOverBt", True))
                )
                messages.extend(bt_msgs)
                for m in bt_msgs:
                    if _msg_is_error(m):
                        errors.append(str(m))
                    else:
                        ok_sources += 1
            except Exception as e:
                logger.exception("外部 BT 源搜索异常")
                err_msg = f"外部 BT 源异常：{e}"
                messages.append(err_msg)
                errors.append(err_msg)

        # fallback 档：PT 已经有结果就不要 BT 了
        if bt_rows and bt_mode == "fallback" and rows:
            messages.append(f"PT 已有 {len(rows)} 条，BT 兜底候选 {len(bt_rows)} 条未采用")
            bt_rows = []

        # preferPtOverBt：同为候选时 PT 排前面 —— 先放 PT，再放 BT
        rows.extend(bt_rows)

        # 所有参与搜索的站点/源都报错：不能当成「成功但 0 条」，否则订阅检查
        # 会把空快照写回台账、清掉去重基线。
        if ok_sources == 0 and not rows:
            detail = "；".join(errors) or "所有站点均搜索失败"
            return {
                "ok": False,
                "degraded": True,
                "error": f"搜索失败：{detail}"[:500],
                "errors": errors,
                "number": number,
                "keyword": keyword,
                "total": 0,
                "items": [],
                "messages": messages,
            }

        degraded = bool(errors)

        if not rows:
            return {
                "ok": True,
                "degraded": degraded,
                "errors": errors,
                "number": number,
                "keyword": keyword,
                "total": 0,
                "items": [],
                "messages": messages,
            }

        # 4) 解析 + 5) 去重
        before = len(rows)
        rows = scoring.dedupe_rows(rows)
        dedup_removed = before - len(rows)

        # 6) 规则 → 打分 → 排序
        # schema=2 用有序优先级规则；老配置 normalize_rule 现场派生等价规则。
        # 逐行解析 scored，parsed_map 只用单行自身的 parsed —— 不同站点的
        # torrent_id 可能撞键（比如都从 1 开始编号），共用一张 parsed_map
        # 会让后一站点的解析结果覆盖前一个站点的。
        normalized = rule_defaults.normalize_rule(rule)
        engine = rule_engine.RuleEngine(normalized["priority"]["rules"])
        # schema=2 时过滤/字幕硬约束由规则表达，打分不再重复扣 mustCnsub 的 300 分
        score_rule = dict(normalized)
        if normalized.get("rule_schema") == 2:
            score_rule["onlyFree"] = False
            score_rule["mustCnsub"] = False
        min_seeders = int(normalized.get("minSeeders") or 0)

        ranked: List[Dict[str, Any]] = []
        # 订阅规则只作用于 PT 站；BT 源不参与规则筛选，排在 PT 候选之后
        all_rules = normalized["priority"]["rules"]
        for r in rows:
            tid = str(r.get("torrent_id") or "")
            parsed = recognize.enrich_from_site_row(r)
            seeders = int(r.get("seeders") or 0)

            if rule_engine.is_bt_row(r):
                score, reasons = scoring.score_torrent(r, parsed, score_rule)
                ranked.append({
                    **r,
                    "parsed": parsed,
                    "priority_rank": len(all_rules),
                    "priority_rule": "BT 源（不参与订阅规则）",
                    "score": score,
                    "reasons": ["BT 源不参与订阅规则"] + reasons,
                })
                continue

            # 硬阈值：做种数（免费种豁免，沿用现语义）
            if not scoring.is_free(r) and seeders < min_seeders:
                continue

            # 优先级规则：首条命中定档；全不命中过滤
            hit = engine.first_match(engine.attributes(r, parsed))
            if hit is None:
                continue
            rank, rule_text = hit

            score, reasons = scoring.score_torrent(r, parsed, score_rule)
            reasons = [f"命中规则：{rule_text}"] + reasons
            ranked.append({
                **r,
                "parsed": parsed,
                "priority_rank": rank,
                "priority_rule": rule_text,
                "score": score,
                "reasons": reasons,
            })
        ranked.sort(key=lambda x: scoring.sort_key(x, normalized))

        return {
            "ok": True,
            "degraded": degraded,
            "errors": errors,
            "number": number,
            "keyword": keyword,
            "total": len(ranked),
            "total_raw": before,
            "dedup_removed": dedup_removed,
            "items": ranked,
            "messages": messages,
        }

    # ------------------------------------------------------------------

    def _search_bt_sources(
        self, keyword: str, number: str, prefer_pt: bool = True
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """
        搜所有启用的外部 BT / 资源库源。

        回的行结构与 PT 站点行兼容（site_id/site_name/torrent_id/title/size/...），
        这样后面 recognize / scoring / dedupe 全都不用改。

        站点标识用 ``bt:<源id>`` 前缀，跟 PT 数字 id 永不撞车 ——
        下载分发靠它路由回对应源。
        """
        from ..runtime import db
        from . import btsources

        sources = btsources.load_sources(db)
        enabled = btsources.enabled_sources(sources)
        if not enabled:
            return [], []

        # 代理：跟站点一样取全局代理，凭据不落日志
        from . import siteconfig

        proxy = ""
        try:
            proxy = str(siteconfig.global_proxy().get("url") or "")
        except Exception:
            pass

        rows: List[Dict[str, Any]] = []
        messages: List[str] = []

        for src in enabled:
            name = str(src.get("name") or "")
            try:
                # verify_number：BT 源是模糊搜索，必须按番号卡死
                res = btsources.search_source(src, keyword, proxy=proxy, verify_number=True)
            except Exception as e:
                logger.exception(f"外部 BT 源 {name} 异常")
                messages.append(f"BT·{name} 异常：{e}")
                continue

            items = res.get("items") or []
            if not res.get("ok"):
                messages.append(f"BT·{name}：{res.get('message') or '失败'}")
                continue

            messages.append(f"BT·{name} 命中 {len(items)} 条")
            for item in items:
                digest = str(item.get("hash") or "")
                enclosure = str(item.get("_enclosure") or "")
                if not digest and not enclosure:
                    continue
                rows.append(
                    {
                        # ``bt:<源id>`` 前缀：与 PT 站点的数字 id 天然区分
                        "site_id": f"bt:{src.get('id') or name}",
                        "site_name": f"BT·{name}",
                        "adapter": "bt",
                        "torrent_id": digest or enclosure,
                        "title": str(item.get("title") or ""),
                        "description": "",
                        "size": int(item.get("size") or 0),
                        "seeders": int(item.get("seeders") or 0),
                        "leechers": 0,
                        "category": "",
                        "created_at": str(item.get("pubdate") or ""),
                        "promotion": {},
                        # 外部源没有站点 tID，下载靠 hash/enclosure 直推
                        "download_url": enclosure,
                        "page_url": str(item.get("page_url") or ""),
                        "magnet": enclosure if enclosure.startswith("magnet:") else "",
                        "raw": item,
                    }
                )

        return rows, messages

    def search_by_number(
        self, number: str, rule: Optional[Dict[str, Any]] = None
    ) -> Optional[Dict[str, Any]]:
        """按番号搜最优种子。"""
        res = self.search(number, rule=rule)
        if not res.get("ok") or not res.get("items"):
            return None
        return res["items"][0]

    def probe_sites(self) -> List[Dict[str, Any]]:
        """探测各站点可用性（用于设置页）。"""
        from . import siteconfig

        all_sites, err = siteconfig.sites()
        if err:
            return []

        out = []
        for s in all_sites:
            adapter = site_client.detect_adapter(s)
            supported = site_client.is_supported(s)
            out.append(
                {
                    "id": s.get("id"),
                    "name": s.get("name"),
                    "adapter": adapter,
                    "supported": supported,
                    "active": bool(s.get("is_active", True)),
                    "has_apikey": bool(s.get("apikey")),
                    "has_cookie": bool(s.get("cookie")),
                    "domain": s.get("domain") or s.get("url") or "",
                }
            )
        return out
