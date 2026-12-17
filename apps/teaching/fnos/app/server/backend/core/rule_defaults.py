"""
下载规则默认值。

⚠️ 逐字段照抄原插件 `/app/app/plugins/avhelper/tasks.py` 的 `DEFAULT_RULE`
（2026-12-04 核对）。改任何值前先回原文件确认，别凭感觉调。

前端设置页会把这些字段全渲染出来，缺一个就显示空白或 NaN。
"""

from typing import Any, Dict, List

#: 字段顺序与前端订阅规则面板的展示顺序一致
DEFAULT_RULE: Dict[str, Any] = {
    # 分辨率策略：`1080p` | `2160p`（4K 优先）| `only4k`（仅 4K）
    "res": "1080p",
    # 中字默认只加分不淘汰：AV 站中字是少数（实测馒头成人区 240 条仅 39 条带中字），
    # 默认「必须中字」会让绝大多数番号直接变成「没有合格候选」
    "mustCnsub": False,
    # 只要免费种子：订阅检查/一键下载只认免费种，非免费直接跳过
    "onlyFree": False,
    # 破解 / 无码版优先
    "preferUncensored": True,
    # AI 破解（-LTX / -LXT）优先：与原选项互斥取一（见 core/scoring.py）
    "preferAiUncensored": True,
    # 允许 4K 择优
    # 做种数下限
    "minSeeders": 3,
    # 搜索范围站点；空数组 = 全部已配置站点
    "sites": [],
    # 优先站点：先搜这些站，命中即停（顺序有意义）
    "prefSites": ["馒头", "Rousi"],
    # BT 兜底方式：off = 完全不搜 BT；fallback = 仅 PT 无合格候选时兜底；always = 与 PT 同搜
    # （原 btFallback 布尔已废弃，语义并入 btMode='off'）
    "btMode": "fallback",
    # 同为合格候选时 PT 排在 BT 之前
    "preferPtOverBt": True,
    # 触发方式：notify = 候选待确认；auto = 自动下单
    "trigger": "notify",
    # 每日检查上限
    "maxPerDay": 6,
    # 两次检查的最小间隔（分钟）
    "minIntervalMin": 240,
    # 保存目录；留空 = 跟随下载器或分类默认目录
    "savePath": "",
    # 下载分类；留空 = 不设置分类
    "category": "小电影",
    # 下载器；留空 = 用默认下载器
    "downloader": "",
    # 缓存上限（GB）。图片与元数据缓存总量超过就按最旧淘汰。
    # ⚠️ 2026-12-09 新增，对齐原插件 cache_max_gb（默认 1.0）。
    # 归一化在 services/cache.py::limit_gb（<0.1 按 0.1、非法值按 1.0）。
    "cache_max_gb": 1.0,
    # 图片缓存根目录；留空 = 部署默认（CACHE_ROOT 或 /cache）。
    # ⚠️ 2026-12-16 新增，设置页可改；只影响 images 子目录，不动数据库/元数据。
    "cache_root": "",
}

#: 列表型字段（前端需要知道哪些是数组，提交时要做成逗号分隔或多选）
LIST_FIELDS: List[str] = ["sites", "prefSites"]

#: 布尔型字段
BOOL_FIELDS: List[str] = [
    "mustCnsub",
    "onlyFree",
    "preferUncensored",
    "preferAiUncensored",
    # allow4k 已废弃：和 res='only4k' 语义重复，是否允许 4K 由 res 决定

    "preferPtOverBt",
]

#: 数值型字段
INT_FIELDS: List[str] = ["minSeeders", "maxPerDay", "minIntervalMin"]


def normalize_rule(raw: Any) -> Dict[str, Any]:
    """
    把任意来源的规则归一成完整字段集。

    处理三类脏数据：
      - 缺键（老数据 / 首次运行）→ 默认值
      - 类型错（"3" vs 3、None）→ 强制转换
      - 非法枚举（res 写了 1080P 大写）→ 落回默认
    """
    src = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULT_RULE)

    for k, default in DEFAULT_RULE.items():
        if k not in src:
            continue
        v = src[k]

        if k in LIST_FIELDS:
            if isinstance(v, list):
                out[k] = [str(x).strip() for x in v if str(x).strip()]
            elif isinstance(v, str):
                out[k] = [x.strip() for x in v.split(",") if x.strip()]
            # 其它类型保持默认

        elif k in BOOL_FIELDS:
            if isinstance(v, bool):
                out[k] = v
            elif isinstance(v, str):
                out[k] = v.strip().lower() in ("1", "true", "yes", "on")
            elif isinstance(v, (int, float)):
                out[k] = bool(v)

        elif k in INT_FIELDS:
            try:
                out[k] = int(v)
            except (TypeError, ValueError):
                pass

        elif k == "res":
            s = str(v or "").strip()
            # 大小写不敏感，非法值落回默认
            low = s.lower()
            if low in ("1080p", "2160p", "only4k", "4k"):
                out[k] = "only4k" if low == "4k" else low

        elif k == "btMode":
            s = str(v or "").strip().lower()
            out[k] = s if s in ("off", "fallback", "always") else default

        elif k == "trigger":
            s = str(v or "").strip().lower()
            out[k] = s if s in ("notify", "auto") else default

        elif k == "cache_root":
            # 路径允许为空（恢复默认），但不允许把空白当有效路径。
            out[k] = str(v or "").strip()

        else:
            out[k] = v if v is not None else default

    return out
