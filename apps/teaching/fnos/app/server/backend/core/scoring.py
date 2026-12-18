"""
种子评分与挑选。

规则来自 Teaching 的 global_rule（实测你的配置）：
    res=1080p, minSeeders=3, preferUncensored=true, preferAiUncensored=true,
    res="1080p", mustCnsub=false, prefSites=["馒头","Rousi"]

⚠️ 2026-12-08 优先级调整（用户明确要求）：
    **免费 > 做种人数 > 其它**
    原规则「免费 +30」比「1080p 匹配 +100」低太多，会出现
    「付费 1080p 赢过 免费 720p」的结果。用户要的是免费优先 ——
    免费种不消耗下载量，这是最实际的价值。

    新权重设计（分层，确保高优先级维度不可被低维度堆叠反超）：
        免费          +1000      ← 压倒性，任何组合都反超不了
        做种数        0~400      ← 权重加大（原 0~90）
        分辨率        0~100
        中字          +40
        无码          +25
        AI 破解       +15
        体积          0~25
        优先站        0~30

    为什么免费给 1000：
        其它所有维度加起来最多约 100+400+40+25+15+25+30 = 635。
        1000 > 635，保证「免费种永远排第一」。这是硬优先级，不是加权。

    为什么做种数放大到 400：
        做种多 = 能下完，这是仅次于免费的实际价值。
        原 90 分和「分辨率匹配 100」同量级，导致「做种 200 的 720p」
        会输给「做种 3 的 1080p」—— 下不动的高清没有意义。
"""

from typing import Any, Dict, List, Optional, Tuple

# 默认规则（与 Teaching 现有配置一致）
DEFAULT_RULE = {
    "res": "1080p",
    "mustCnsub": False,
    "preferUncensored": True,
    "preferAiUncensored": True,
    "minSeeders": 3,
    "prefSites": ["馒头", "Rousi"],
    "maxPerDay": 6,
    "minIntervalMin": 240,
    "savePath": "/媒体库/小电影/",
    "category": "小电影",
    "downloadTags": "",
    "downloader": "",
}

# 分辨率分值
RES_SCORE = {
    "1080p": 100,
    "4k": 80,      # 4K 体积大，略低于 1080p
    "720p": 45,
    "480p": 20,
    "": 5,         # 分辨率未知：低分，避免误排到前面
}


def is_free(row: Dict[str, Any]) -> bool:
    """
    判断一颗种子是不是免费种（下载不计流量）。

    ⚠️ 2026-12-08 提取成公共函数
    ------------------------------------------------------------
    原来这段判断写在 score_torrent 里，只有打分时用得上。
    现在硬过滤（rank_torrents 的 minSeeders 门槛）也要用它 ——
    用户要求「免费种无视做种门槛」，所以必须能在打分之前判断。
    抽出来一份，两处共用，避免两套判断逻辑走偏。

    站点返回格式不统一，三个来源都要认：
      · row["free"]                  —— 适配器归一化后的布尔（馒头用这个）
      · promotion.download_factor    —— 原始字段（Rousi/NexusPHP 用这个）
      · row["downloadvolumefactor"]  —— 平铺字段（部分适配器）
    以及 promotion.discount 含 "free" 的文本形式。
    """
    if bool(row.get("free")):
        return True

    promo = row.get("promotion")
    if isinstance(promo, dict):
        df = promo.get("download_factor")
        if df is not None:
            try:
                if float(df) == 0:
                    return True
            except (TypeError, ValueError):
                pass
        discount = promo.get("discount")
        if discount and "free" in str(discount).lower():
            return True

    df2 = row.get("downloadvolumefactor")
    if df2 is not None:
        try:
            if float(df2) == 0:
                return True
        except (TypeError, ValueError):
            pass

    return False


def _seeder_score(seeders: int) -> int:
    """
    做种数分档。

    ⚠️ 2026-12-08：整体放大到 0~400（原 0~90）。
    原因：做种多是「能不能下完」的决定因素，应该仅次于免费。
    原来 90 分和「分辨率匹配 100」同量级，导致「做种 200 的 720p」
    输给「做种 3 的 1080p」—— 下不动的高清毫无意义。

    分档仍按对数式递增，避免「做种 500 和 200 差距过大」导致
    只看做种数、完全忽略画质。
    """
    if seeders >= 500:
        return 400
    if seeders >= 200:
        return 340
    if seeders >= 100:
        return 280
    if seeders >= 50:
        return 210
    if seeders >= 20:
        return 150
    if seeders >= 10:
        return 90
    if seeders >= 5:
        return 50
    if seeders >= 3:
        return 25
    if seeders >= 1:
        return 8
    return 0


def _size_score(size: int, resolution: str) -> int:
    """体积合理性打分（GB）。"""
    gb = size / 1024 / 1024 / 1024
    if gb <= 0:
        return 0

    if resolution == "4k":
        lo, hi, best = 8, 40, 15
    elif resolution == "1080p":
        lo, hi, best = 3, 12, 6
    elif resolution == "720p":
        lo, hi, best = 1, 6, 3
    else:
        lo, hi, best = 0.5, 20, 5

    if gb < lo * 0.5:
        return 0        # 太小，可能是分段
    if gb < lo:
        return 8
    if lo <= gb <= hi:
        # 越接近 best 分越高
        diff = abs(gb - best) / max(best, 1)
        return max(5, int(25 * (1 - diff)))
    if gb <= hi * 2:
        return 5
    return 0            # 过大


def score_torrent(
    row: Dict[str, Any],
    parsed: Dict[str, Any],
    rule: Optional[Dict[str, Any]] = None,
) -> Tuple[int, List[str]]:
    """
    给单个种子打分。

    :return: (总分, 理由列表)
    """
    r = {**DEFAULT_RULE, **(rule or {})}
    score = 0
    reasons: List[str] = []

    res = parsed.get("resolution") or ""
    seeders = int(row.get("seeders") or 0)
    size = int(row.get("size") or 0)
    promo = row.get("promotion") or {}
    site_name = str(row.get("site_name") or "")

    # --- 分辨率 ---
    want = str(r.get("res") or "1080p").lower()
    if res == want:
        score += 100
        reasons.append(f"{res} 匹配首选")
    elif res == "4k" and str(r.get("res") or "").lower() == "only4k":
        score -= 100
        reasons.append("4K 未允许")
    else:
        s = RES_SCORE.get(res, 5)
        score += s
        if res:
            reasons.append(f"{res} (+{s})")
        else:
            reasons.append(f"分辨率未知 (+{s})")

    # --- 做种 ---
    ss = _seeder_score(seeders)
    score += ss
    if seeders < int(r.get("minSeeders") or 0):
        score -= 200
        reasons.append(f"做种 {seeders} < 门槛 {r.get('minSeeders')}")
    else:
        reasons.append(f"做种 {seeders} (+{ss})")

    # --- 中字 ---
    if parsed.get("has_sub"):
        score += 40
        reasons.append("有中字 (+40)")
    elif r.get("mustCnsub"):
        score -= 300
        reasons.append("无中字（必须中字，排除）")

    # --- 无码 ---
    if parsed.get("is_uncensored"):
        if r.get("preferUncensored"):
            score += 25
            reasons.append("无码 (+25)")

    # --- AI 破解 ---
    if parsed.get("is_ai"):
        if r.get("preferAiUncensored"):
            score += 15
            reasons.append("AI 破解 (+15)")

    # --- 体积 ---
    sz = _size_score(size, res)
    score += sz
    if sz > 0:
        reasons.append(f"体积 {size/1024/1024/1024:.1f}GB (+{sz})")

    # --- 促销 ---
    #
    # ⚠️ 2026-12-08 优先级调整（用户要求：免费 > 做种数 > 其它）
    # ------------------------------------------------------------
    # 原来是「免费 +30」，比「分辨率匹配 +100」还低，导致
    # 付费 1080p 会赢过免费 720p。用户明确要免费优先。
    #
    # 现在免费给 +1000 —— 硬优先级，不是加权：
    # 其它所有维度理论最高约 635（分辨率 100 + 做种 400 + 中字 40
    # + 无码 25 + AI 15 + 体积 25 + 优先站 30），1000 > 635，
    # 保证免费种永远排第一。
    #
    # 免费判断统一走 is_free()（公共函数，硬过滤也用同一份逻辑）。
    free_flag = is_free(row)
    discount = promo.get("discount") if isinstance(promo, dict) else None
    if free_flag:
        score += 1000
        reasons.append("免费种 (+1000，最高优先)")
    elif discount:
        score += 12
        reasons.append(f"折扣 {discount} (+12)")

    # --- 优先站 ---
    pref = r.get("prefSites") or []
    if pref and site_name in pref:
        # 越靠前加分越多
        idx = pref.index(site_name)
        bonus = max(5, 30 - idx * 10)
        score += bonus
        reasons.append(f"优先站 {site_name} (+{bonus})")

    return score, reasons


def sort_key(item: Dict[str, Any], rule: Optional[Dict[str, Any]] = None) -> tuple:
    """统一排序键：优先级档位 → 分数 → 做种数 → PT/BT 偏好。

    优先级档位由 rule_engine 写入 priority_rank；旧路径没有该字段时视为 0，
    因此旧排序行为不变。
    """
    r = {**DEFAULT_RULE, **(rule or {})}
    prefer_pt = bool(r.get("preferPtOverBt", True))
    is_bt = bool(item.get("is_bt")) or str(item.get("source") or "").strip().lower() == "bt"
    return (
        int(item.get("priority_rank") or 0),
        -int(item.get("score") or 0),
        -int(item.get("seeders") or 0),
        1 if (prefer_pt and is_bt) else 0,
    )


def rank_torrents(
    rows: List[Dict[str, Any]],
    parsed_map: Dict[str, Dict[str, Any]],
    rule: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """
    批量评分并排序。

    :param rows: 站点返回的种子列表
    :param parsed_map: {torrent_id: parsed}，由 recognize.enrich_from_site_row 生成
    :return: 排序后的列表，每条多了 score/reasons
    """
    r = {**DEFAULT_RULE, **(rule or {})}
    out = []

    for row in rows:
        tid = str(row.get("torrent_id") or "")
        parsed = parsed_map.get(tid) or {}

        # ---------------------------------------------------------------
        # 硬性过滤
        # ---------------------------------------------------------------
        # ⚠️ 2026-12-08 免费种豁免做种门槛（用户明确要求）
        #
        # 原来：做种 < minSeeders 一律过滤，免费种也不例外。
        # 结果：做种 1 的免费种被丢掉，用户只能看到付费种，
        #       而「免费」正是他最看重的维度。
        #
        # 现在：免费种不受 minSeeders 限制。
        # 理由：
        #   · 免费种下载不计流量，即使慢一点也是净赚
        #   · 做种 1 不代表下不动（有长效种子/做种者在线即可）
        #   · 用户诉求就是「免费优先」，门槛不该把它拦在门外
        #
        # 注意：这只是放宽门槛，不是取消 —— 付费种仍按 minSeeders 过滤。
        # 排序上免费种本来就靠 +1000 排前面，做种少的免费种会排在
        # 做种多的免费种之后（做种分档仍在起作用），这是合理的。
        # ---------------------------------------------------------------
        seeders = int(row.get("seeders") or 0)
        min_seeders = int(r.get("minSeeders") or 0)
        row_is_free = is_free(row)

        if r.get("onlyFree") and not row_is_free:
            continue
        if not row_is_free and seeders < min_seeders:
            continue

        res = parsed.get("resolution") or ""
        # 4K 是否排除只看 res：'only4k' 时其余分辨率由打分阶段降权，
        # 这里不再有 allow4k 布尔（已废弃，与 res 重复）。
        if r.get("mustCnsub") and not parsed.get("has_sub"):
            continue

        score, reasons = score_torrent(row, parsed, r)
        # 免费种但做种不足门槛 —— 在理由里标注，让用户知道选了颗冷门免费种
        if row_is_free and seeders < min_seeders:
            reasons.insert(0, f"免费种豁免做种门槛（做种 {seeders} < {min_seeders}）")

        item = {**row, "score": score, "reasons": reasons, "parsed": parsed}
        out.append(item)

    out.sort(key=lambda x: sort_key(x, r))
    return out


def pick_best(
    rows: List[Dict[str, Any]],
    parsed_map: Dict[str, Dict[str, Any]],
    rule: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """挑出最优种子。"""
    ranked = rank_torrents(rows, parsed_map, rule)
    return ranked[0] if ranked else None


def dedupe_rows(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    跨站去重：同一种子（同 infoHash 或同标题+大小）只留做种最多的。
    """
    seen: Dict[str, Dict[str, Any]] = {}
    for row in rows:
        raw = row.get("raw") or {}
        infohash = str(raw.get("infoHash") or "").strip().lower()
        if infohash:
            key = f"h:{infohash}"
        else:
            key = f"t:{row.get('title', '')}|{row.get('size', 0)}"

        cur = seen.get(key)
        if cur is None or int(row.get("seeders") or 0) > int(cur.get("seeders") or 0):
            seen[key] = row

    return list(seen.values())
