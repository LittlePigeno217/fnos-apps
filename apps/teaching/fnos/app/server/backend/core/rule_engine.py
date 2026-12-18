"""AV 订阅优先级规则引擎。

只做「手写 tokenizer + 白名单校验 + 首条命中」，**绝不 eval/exec**。
规则是可信度较低的用户文本：任何非法 token 都拒绝，不猜测、不执行。

语法（一行一条规则，数组顺序 = 优先级）：
    FREE & CNSUB     两个条件同时满足
    !AI              排除
    ANY              兜底（只能单独一行）

token 白名单：FREE / CNSUB / UNCENSORED / AI / PT / BT / 1080P / 4K / ANY
"""

from typing import Any, Dict, List, Optional, Tuple

TOKEN_WHITELIST = ("FREE", "CNSUB", "UNCENSORED", "AI", "PT", "1080P", "4K", "SEED", "ANY")

# 中文别名 -> 规范 token（大小写不敏感）
ALIASES = {
    "免费": "FREE",
    "中字": "CNSUB",
    "无码": "UNCENSORED",
    "原生无码": "UNCENSORED",
    "ai": "AI",
    "ai破解": "AI",
    "ai 破解": "AI",
    "pt": "PT",
    "1080p": "1080P",
    "4k": "4K",
    "2160p": "4K",
    "seed": "SEED",
    "做种多": "SEED",
    "做种数多": "SEED",
    "做种数量多": "SEED",
    "any": "ANY",
    "任意": "ANY",
    "兜底": "ANY",
}

# 同类型正向 token 互斥：同一行不能同时出现
EXCLUSIVE_TYPES = (
    ("1080P", "4K"),
)

MAX_RULES = 30
MAX_TERMS = 12
MAX_LINE_CHARS = 200


class RuleValidationError(ValueError):
    """规则校验失败，带逐条 errors 供接口/前端定位。"""

    def __init__(self, errors: List[Dict[str, Any]]):
        self.errors = errors
        super().__init__("；".join(e.get("message", "规则错误") for e in errors))


def _norm_token(raw: str) -> Optional[str]:
    s = str(raw or "").strip()
    if not s:
        return None
    up = s.upper()
    if up in TOKEN_WHITELIST:
        return up
    low = s.lower()
    return ALIASES.get(low)


def _validate_line(line: Any, idx: int) -> Tuple[str, List[Tuple[bool, str]], List[Dict[str, Any]]]:
    """校验单行，返回 (规范文本, [(neg, token)...], errors)。"""
    errors: List[Dict[str, Any]] = []

    def err(msg: str):
        errors.append({"field": f"priority.rules[{idx}]", "message": f"第 {idx + 1} 行：{msg}"})

    if not isinstance(line, str):
        err("规则必须是文字")
        return "", [], errors
    text = line.strip()
    if not text:
        err("是空的，删掉或写一条规则")
        return "", [], errors
    if len(text) > MAX_LINE_CHARS:
        err(f"太长了（最多 {MAX_LINE_CHARS} 字）")
        return "", [], errors

    parts = [p.strip() for p in text.split("&")]
    if len(parts) > MAX_TERMS:
        err(f"一行最多 {MAX_TERMS} 个条件")
        return "", [], errors

    terms: List[Tuple[bool, str]] = []
    for part in parts:
        if not part:
            err("& 前后不能有空条件")
            continue
        neg = part.startswith("!")
        raw = part[1:].strip() if neg else part
        tok = _norm_token(raw)
        if tok is None:
            err(f"不认识「{raw}」，可用：{' / '.join(TOKEN_WHITELIST)}")
            continue
        terms.append((neg, tok))

    if errors:
        return "", [], errors

    positive_list = [t for neg, t in terms if not neg]
    negative = {t for neg, t in terms if neg}
    positive = set(positive_list)

    if any(neg and t == "ANY" for neg, t in terms):
        err("!ANY 不允许")
    if len(terms) > 1 and "ANY" in positive:
        err("ANY 只能单独写一行，表示兜底")
    if len(positive_list) != len(positive):
        err("同一行重复写了条件")
    conflict = positive & negative
    if conflict:
        err(f"同一行里既有 {sorted(conflict)[0]} 又有 !{sorted(conflict)[0]}，无法同时满足")
    for a, b in EXCLUSIVE_TYPES:
        if a in positive and b in positive:
            err(f"{a} 和 {b} 不能同时选")

    if errors:
        return "", [], errors

    normalized = " & ".join(("!" if neg else "") + tok for neg, tok in terms)
    return normalized, terms, []


def validate_rules(rules: Any) -> List[str]:
    """归一化并校验规则数组；非法抛 RuleValidationError(errors)。"""
    if not isinstance(rules, list):
        raise RuleValidationError([{"field": "priority.rules", "message": "规则必须是数组"}])
    if len(rules) > MAX_RULES:
        raise RuleValidationError([{"field": "priority.rules", "message": f"规则最多 {MAX_RULES} 行"}])

    out: List[str] = []
    errors: List[Dict[str, Any]] = []
    for idx, line in enumerate(rules):
        normalized, _, line_errors = _validate_line(line, idx)
        errors.extend(line_errors)
        if normalized:
            out.append(normalized)
    if errors:
        raise RuleValidationError(errors)
    return out


def is_bt_row(row: Dict[str, Any]) -> bool:
    """判断候选行是否来自 BT 源（而非 PT 站）。"""
    if bool(row.get("is_bt")):
        return True
    source = str(row.get("source") or "").strip().lower()
    if source == "bt":
        return True
    tid = str(row.get("torrent_id") or row.get("id") or "").lower()
    if tid.startswith("bt:"):
        return True
    title = str(row.get("title") or "")
    return title.startswith("BT·") or title.startswith("BT ")


class RuleEngine:
    """预编译规则；对单行种子求首条命中。"""

    def __init__(self, rules: List[str]):
        self.texts = validate_rules(rules)
        self.terms: List[List[Tuple[bool, str]]] = []
        for text in self.texts:
            _, parsed, _ = _validate_line(text, 0)
            self.terms.append(parsed)

    def first_match(self, attrs: Dict[str, bool]) -> Optional[Tuple[int, str]]:
        """attrs: token -> 是否命中。返回 (优先级序号, 规则文本)；全不命中返回 None。"""
        for idx, terms in enumerate(self.terms):
            ok = True
            for neg, tok in terms:
                val = True if tok == "ANY" else bool(attrs.get(tok, False))
                # neg=True 表示 !TOKEN：val 必须为 False 才通过
                if val == neg:
                    ok = False
                    break
            if ok:
                return idx, self.texts[idx]
        return None

    def attributes(self, row: Dict[str, Any], parsed: Dict[str, Any]) -> Dict[str, bool]:
        """从种子行与识别结果推导 token 布尔值。"""
        # is_free 延迟导入，避免与 scoring 循环依赖
        from ..core import scoring  # type: ignore

        bt = is_bt_row(row)
        res = str(parsed.get("resolution") or "").strip().lower()
        return {
            "FREE": bool(scoring.is_free(row)),
            "CNSUB": bool(parsed.get("has_sub")),
            "UNCENSORED": bool(parsed.get("is_uncensored")),
            "AI": bool(parsed.get("is_ai")),
            "PT": not bt,
            "1080P": res == "1080p",
            "4K": res in ("4k", "2160p", "uhd"),
            "SEED": int(row.get("seeders") or 0) >= 10,
            "ANY": True,
        }
