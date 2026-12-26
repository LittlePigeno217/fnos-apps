# 教材管理 JavDB 风控节流与降风险设计

- 日期：2026-12-23
- 适用范围：`apps/teaching`（教材管理 fnOS 应用）
- 目标：把当前散落在 CLI、网页、匿名刮削和前端自动请求里的 JavDB 出站流量，收敛到**一个站点级预算器**，做到可观测、可开关、可回退，并显著降低再次触发风控/封号的概率。
- 状态：**已落地（2026-12-26 核对）**。站点级预算器 `backend/core/site_budget.py` 已接入 CLI、网页、刮削、图片代理、订阅调度与匿名源等出站路径；设置页「JavDB 访问模式」可切换档位。下文保留原始设计与分阶段说明。

---

## 0. 事故背景与代码基线核对

### 0.1 事故事实

- 2026-12-23 22:54 账号被源站临时停用，原文：

  > 帳號已被臨時停用：系統檢測到該帳號的瀏覽速度遠超正常用戶，判定為異常採集行為。將於 2026-12-24 01:54（UTC+08:00）自動恢復。

- 当日持久化状态 `javdb_ban.json` 中 `site_day_count=114`。
- 关键含义：**单日总量 114 次并不算天文数字，触发点是短时间内的请求密度、突发和多通道叠加**，而不是单纯看日总量。因此只加“平均间隔”或只调高日上限都不够。

### 0.2 现有实现核对（按当前仓库与背景描述）

| 位置 | 当前机制 | 问题 |
|---|---|---|
| `apps/teaching/fnos/app/server/backend/clients/javdb.py:162-165` | `MIN_INTERVAL=2.2`、`BAN_COOLDOWN=1800`；`_JAVDB_LOCK` 串行 + `_LAST_CALL_AT` 间隔 | 仅覆盖 CLI 子进程；`_run` 在持锁时 sleep；与网页/匿名通道互不可见 |
| 同文件 `:202-230` | `_parse_ban_seconds()` 只认英文 `restored automatically at DD/MM/YYYY HH:MM` | 无法解析源站中文繁体封禁原文，解析失败会退回 30 分钟冷却，低估实际封禁时长 |
| 同文件 `:2720-2756` | `is_banned()` / `ban_seconds_left()` / `clear_ban()` | 只有封禁状态，没有统一的限流/配额/429 退避状态 |
| `backend/clients/javdb_web.py:81-84` | `WEB_MIN_INTERVAL=4.0`、`WEB_DAILY_BUDGET=500` | 独立 `_lock` / `_last_call` / `_day_count` 与 `javdb-web-state.json`，与 CLI 预算各算各的 |
| 同文件 `:102-209` | `_rl()` 独立限速，`_request()` `:333-417` 在 429/403 时直接抛 `WebError` | 429/403 没有回写全局风控状态；网页通道可与 CLI/匿名同时打源站 |
| 背景描述的 `backend/scrapers/_gate.py` | `DEFAULT_INTERVAL=2.5`、`MAX_PER_MIN=12`、`MAX_PER_HOUR=60`、`MAX_PER_DAY=240`，状态 `scrape_gate.json` | 与账号通道完全独立；匿名抓取再贡献一份 12 次/分，叠加可达 24 次/分 |
| `backend/clients/javdb.py`（背景描述的回退前版本） | `SITE_MAX_PER_MIN=12`、`SITE_MAX_PER_HOUR=120`、`SITE_MAX_PER_DAY=360`、`RATE_BASE_COOLDOWN=60`、`site_slot()` | 仍只有账号侧预算；同名 `site_slot()` 不约束 `_gate.py` 与网页独立计数；封禁解析只有英文 |
| `frontend/src/composables/useDetailPrefetch.js:22-24`（当前工作区） | `CONCURRENCY=2`、`DWELL_MS=700`、`SESSION_DAILY_CAP=30`；背景所述回退前版本为 `CONCURRENCY=1`、`MIN_GAP_MS=5000`、`SESSION_DAILY_CAP=12` | 进入视口 0.7 秒即可发起完整详情预热；没有全局最小间隔、切后台/冷却期检查；两版都偏激进 |
| `frontend/src/views/DiscoverView.vue:278-290, 731-739` | 滚动距底 `<240px` 自动 `loadMore()`；翻页请求直连源站 | 连续下滑会一页接一页自动打源站，用户未主动点击也算源站流量 |
| `frontend/src/composables/detailCache.js:25-55,125-146` | 内存详情缓存 30 分钟 / 60 条；`pending` 合并同番号在途请求 | 已有 single-flight，但无持久缓存；失败时不保留旧值；无点击冷却 |
| `backend/services/imgproxy.py:34,49-64,163-164` | 图床并发 8、令牌桶 20 次/秒、突发 120；白名单含 `tp.mllsh.com` 等 JavDB 图床、`*.jdbstatic.com` | 图床有独立限速但无按 URL single-flight / 负缓存；图片命中源站主域时不受站点预算约束 |
| `backend/services/pt_square.py:1472-1489` | `fill_cover_for()` 在无封面时会调用 `jc.detail(num, with_magnets=False)` | 订阅页/列表补封面等后台路径也会消耗详情配额 |
| `backend/scrapers/javdb.py:186-263` | `_fetch_html()` 支持 FlareSolverr/httpx 重试，当前未见统一站点预算调用 | 每次重试、回落都会再打源站；与 CLI/网页通道不共享封禁状态 |
| `backend/api/compat.py` | `/api/discover` `:416`、`/api/detail/quick` `:1332`、`/api/detail` `:1409`、`/api/search` `:1748`、`/api/check` `:4365`、`/api/img` `:4624`、`/api/scrape` `:3637` | `/api/check` 当前调用 `jc.auth_check()`；页面刷新状态不应顺带制造源站请求 |

> 核对备注：当前工作区对 `18828e8` 的部分源码比背景描述的版本更旧（例如工作区没有 `_gate.py` 源码、`javdb.py` 没有 `SITE_MAX_*` 常量，仅残留 `.pyc` 与 `docs/` 引用；`useDetailPrefetch.js` 是 2/700/30 而不是 1/5000/12）。本设计按背景中“回退前线上实现”的接口与残留 `.pyc` 中的 `site_slot()` / `_gate` 契约为迁移对象；实施前请以目标分支实际文件为准核对一遍常量，不要直接照搬本表行号。

---

## 1. 根源分析：为什么“平均间隔够用”仍会触发

源站原文说“瀏覽速度遠超正常用戶”“異常採集行為”，风控看的是**短时间内的请求形态**，不是单一平均间隔：

1. **突发密度（burst）**
   - `MIN_INTERVAL=2.2s` 只保证两次 CLI 调用之间隔 2.2 秒；多个线程排队时，会形成“每 2.2 秒一次、连续几十分钟不间断”的机械流。
   - `SITE_MAX_PER_MIN=12` / `_gate MAX_PER_MIN=12` 是分钟桶，允许在几秒内连续放行 12 次，命中“短时密度”判据。
   - 正常用户是“点一下→看几秒/几十秒→再点”，不会稳定地每隔几秒精确打一次。

2. **多通道叠加，计数互不可见**
   - CLI 通道（`clients/javdb.py`）与网页通道（`clients/javdb_web.py`）各自计数；
   - 匿名刮削（`scrapers/_gate.py` + `scrapers/javdb.py`）又是第三套 `MAX_PER_MIN=12`、`MAX_PER_HOUR=60`、`MAX_PER_DAY=240`；
   - 账号与匿名最终打的是同一站点、同一出口 IP；账号侧封禁状态也不约束匿名 `_gate`，结果账号侧 12 次/分 + 匿名侧 12 次/分，瞬时叠加可达 **24 次/分**。
   - FlareSolverr 失败后的 httpx 重试、CLI 失败后的网页兜底，都会让“一次用户操作”放大成 2～4 次出站请求，且每次尝试没有统一计数。

3. **单次操作内部扇出**
   - 详情请求可能包含 `search` + `detail`，带磁力时还会再取 `magnets`（`clients/javdb.py:2062-2290`）；
   - 列表/发现页一次请求拉 40 部，后端还可能为封面/头像调用 `pt_square.fill_cover_for()` → `jc.detail()`；
   - 刮削流水线 `scrape_monitor`、订阅自动任务、下载后补全也会在后台同时触发这些接口。

4. **自动预取与滚动自动加载**
   - `useDetailPrefetch.js` 在卡片进入视口并停留 700ms 就预热，页面里 20～40 张卡片只要快速划过就会排入多部详情请求；
   - `DiscoverView.vue` 距离底部 240px 就自动 `loadMore()`，连续滑动会把发现页、标签页一路翻到源站下一页；
   - 详情缓存未命中时，预热请求和用户点击请求即使被 `pending` 合并，也会在后台形成持续队列。

5. **缓存未命中风暴与冷启动**
   - 首次打开、清缓存、切换筛选/排序、重启容器后内存缓存为空；
   - 发现页/标签页、搜索、详情缓存同时穿透，所有请求落到同一个站点预算；
   - 当前 `detailCache` 只存内存（TTL 30 分钟 / 60 条），刷新页面或重启后完全丢失；后端 `_Cache` 也是进程内内存，重启即空；
   - 封面/头像在没有缓存时，一页几十个 `/api/img` 请求会同时触发，图床虽然走了独立 20 次/秒令牌桶，但若 URL 落到源站主域就会直接插进页面请求。

6. **并发进程/线程与锁外等待**
   - `javdb.py:_run` 在持有 `_JAVDB_LOCK` 时 `time.sleep(wait)`，后面的请求在锁上积压；释放后立刻又一个新的子进程，形成稳定连续流；
   - `javdb_web._request` 的 `_rl()` 在锁外 sleep，多个路由线程各自排队，预占时间片后仍会连续出站；
   - `api/compat.py` 的 `/detail` 用 `run_in_executor` 跑同步客户端，默认线程池可同时挂起多个请求；详情/搜索/榜单之间没有全局串行或优先级。

7. **失败重试与封禁期半开试探**
   - 429/403 只在单通道抛错，不写入全局冷却；其他通道仍继续发请求；
   - 封禁提示文案解析失败退回 30 分钟冷却，实际封禁 3 小时，冷却结束后立即恢复高频请求会再次撞线；
   - 源站已明确提示恢复时间时，没有“解封后慢启动”阶段，直接回到稳态速率。

结论：必须把**所有 JavDB 出站路径**统一到一个站点预算器，并同时做**突发限制、优先级、串行队列、解封后 warm-up、缓存优先和前端节流**。只在某一处再加 1 秒间隔解决不了叠加与突发问题。

---

## 2. 单点收敛：统一站点预算器

### 2.1 设计原则

- **唯一入口**：所有会触达 `javdb.com` 及其账号/匿名/网页/CLI/FlareSolverr 的请求，先经同一个 `site_budget.acquire()`，结束后 `report()`。
- **账号与匿名共用**：同一站点 `site="javdb"` 共用滑动窗口计数、串行闸门、封禁冷却、429/403 退避和 warm-up 状态。
- **图片图床分桶**：JavDB 的图片 CDN（`*.jdbstatic.com`、`tp.mllsh.com`、`tp.spfcas.com` 等）使用独立图片令牌桶，**不占用页面请求日配额**；只有 URL 真正指向 `javdb.com` 主域时才进入站点预算。
- **等待不在锁内 sleep**：预算器内部用条件变量/优先队列调度，等待时释放锁；同一站点同一时刻最多一个 in-flight 请求。
- **跨进程可持久**：单进程用线程锁；如果将来启用多 worker 或外部脚本并发，使用文件锁 + 原子 JSON 状态，避免每个进程各算一份额度。
- **可注入时钟**：测试环境可注入 `clock`/`sleep`，`JAVDB_RISK_TEST_MODE=1` 时跳过真实等待。

### 2.2 模块位置与接口

新增：

```
apps/teaching/fnos/app/server/backend/core/site_budget.py
```

保留兼容壳：

- `backend/clients/javdb.py` 中的 `site_slot()` 改为薄包装，内部调用 `site_budget.acquire("javdb", priority=...)`。
- `backend/scrapers/_gate.py` 对 `javdb.com` / `*.javdb.com` 的主机委托给 `site_budget`，其余站点继续使用它自己的每站计数与 `scrape_gate.json`。
- `backend/clients/javdb_web.py` 的 `_rl()` 改为调用 `site_budget.acquire`。

建议接口签名：

```python
from enum import IntEnum
from dataclasses import dataclass
from typing import Any, Dict, Optional

class Priority(IntEnum):
    USER = 0        # 用户主动点击/搜索/收藏/下载详情
    DISCOVER = 1    # 用户触发的发现页/标签页翻页
    PREFETCH = 2    # 详情预取、封面补全等低优先级读取
    SCRAPE = 3      # 后台刮削/自动监控
    BATCH = 4       # 订阅批量、批量补全、非紧急任务

@dataclass(frozen=True)
class BudgetTicket:
    site: str
    priority: int
    granted_at: float
    ticket_id: int
    count_quota: bool

class BudgetBlocked(Exception):
    reason: str          # banned | rate_limited | quota_min | quota_hour | quota_day | warmup | serial_busy(timeout)
    left_sec: int
    message: str
    source: str = ""
    def to_dict(self) -> Dict[str, Any]: ...

class SiteBudget:
    def acquire(
        self,
        site: str = "javdb",
        *,
        priority: int = Priority.USER,
        timeout: Optional[float] = None,
        count_quota: bool = True,
        allow_during_ban: bool = False,
    ) -> BudgetTicket:
        """阻塞直到拿到出站时间片；失败抛 BudgetBlocked。"""

    def report(
        self,
        ticket: Optional[BudgetTicket],
        *,
        site: str = "javdb",
        status: Optional[int] = None,
        text: str = "",
        error: str = "",
        count_quota: Optional[bool] = None,
    ) -> None:
        """记录一次请求结果：200 清失败、429/403 触发退避、封禁文本触发全局熔断。"""

    def snapshot(self, site: str = "javdb") -> Dict[str, Any]: ...
    def is_blocked(self, site: str = "javdb") -> bool: ...
    def cooldown_left(self, site: str = "javdb") -> int: ...
    def trigger_ban(self, site: str, text: str, *, source: str = "") -> None: ...
    def trigger_rate_limit(self, site: str, *, status: int = 429, source: str = "", text: str = "") -> None: ...
    def reset(self, site: str = "javdb", *, clear_warmup: bool = False) -> None: ...

# 全局单例与便捷函数
_budget = SiteBudget()

def get_budget() -> SiteBudget: ...
def acquire_javdb(priority: int = Priority.USER, **kw) -> BudgetTicket: ...
def report_javdb(ticket: Optional[BudgetTicket], **kw) -> None: ...
def javdb_budget_snapshot() -> Dict[str, Any]: ...
```

异步调用统一通过 `await asyncio.to_thread(...)` 进入同步 `acquire()`；`api/compat.py` 里现有的 `to_thread`/`run_in_executor` 线程池路径不需要改并发模型。

### 2.3 调度算法（令牌桶/滑动窗口 + 站点级串行 + 优先队列）

每个 `site` 维护：

- `in_flight: int`（JavDB 上限 1）
- `last_done_at: float` / `last_request_at: float`
- `times: list[float]`（滑动窗口时间戳，保留最近 24 小时；按需计算 60s / 3600s / 86400s 计数）
- `day: str`、`day_count: int`（跨重启持久）
- `waiters`: 优先队列，元素 `(priority, seq, deadline, event)`；`seq` 保证同级 FIFO
- `block_until: float`（封禁或限流冷却截止）
- `warmup_from: float`（解封后慢启动起点）
- `failures`、`last_status`、`rate_streak`、`last_rate_at`

`acquire()` 流程：

1. 读取并合并内存/磁盘状态；按本地日期重置 `day`（`day_count=0`）。
2. 检查全局熔断：封禁/限流冷却中直接抛 `BudgetBlocked(reason=..., left_sec=...)`；登录/验证码可传 `allow_during_ban=True` 但只豁免封禁阻断，仍遵守最小间隔与串行。
3. 检查 warm-up 阶段、站点级全局窗口（分钟/小时/天）、突发额度、当前优先级子配额。
4. 同一站点只有一个 in-flight；若队首因优先级/间隔暂不可执行，进入优先队列等待（`Condition.wait(timeout)` 释放锁，不 sleep 持锁）。
5. 授权时原子地：记录时间戳、递增对应窗口计数和 `day_count`，设置 `in_flight=1`，返回 `BudgetTicket`。
6. 调用方在锁外执行实际 CLI 子进程/HTTP 请求；完成后必须调用 `report(ticket, ...)`，由预算器更新 `last_done_at`、`in_flight`、成功/失败状态并唤醒队列。
7. 高优先级可插队等待中的低优先级；已经在 in-flight 的请求不抢占，只等其完成。等待超过 30 秒的请求自动提升一级优先级，防止后台任务饿死。

突发控制：

- 使用令牌桶控制“极短时间内连续 N 次”：桶容量 = 该级 `burst`，补充速率 = 该级 `per_min / 60`；同时 `min_interval` 与滑动窗口 `per_min` 继续作为硬约束。
- 实际等待时间另加 0～1.2 秒小抖动（`JAVDB_RISK_TEST_MODE=1` 时禁用），避免固定节奏被判定为机械脚本；抖动不得突破任何上限。

### 2.4 状态持久化与兼容迁移

JavDB 单站点状态继续写入现有文件，避免破坏 UI/备份/运维习惯：

```
DATA_DIR/javdb_ban.json
```

统一字段（`version: 2`）：

```json
{
  "version": 2,
  "site": "javdb",
  "until": 0.0,
  "unlock_at": 0.0,
  "rate_until": 0.0,
  "rate_streak": 0,
  "last_rate_at": 0.0,
  "reason": "",
  "source": "",
  "site_day": "2026-12-23",
  "site_day_count": 114,
  "times": [1798037600.0],
  "last_status": 0,
  "last_request_at": 0.0,
  "warmup_from": 0.0,
  "updated_at": 0.0
}
```

兼容与迁移规则：

- 启动时若只有旧版 `{"until": ...}`，按旧字段加载；若存在 `javdb-web-state.json` 且日期为今天，则取 `site_day_count = max(旧 javdb_ban.site_day_count, web count)`，把网页每日预算并入统一日计数（取最大值而非相加，避免重复计算同一请求）。
- `times` 只保留最近 24 小时且最多 500 个时间戳；加载时剔除过期项，并按 `times` 重新校验 `day_count`。
- `scrape_gate.json` 保留给非 JavDB 站点；其中 `javdb.com` 的旧 host 条目在迁移时读入一次并合并进统一状态，之后 `_gate.acquire()` 对 JavDB host 直接走统一预算器。
- 写入采用 `tmp + os.replace` 原子替换；写失败只记日志，不阻塞请求。
- 多 worker 场景：对 `DATA_DIR/site_budget.lock` 加 `fcntl.flock`（或直接把应用保持单 worker 并在文档/启动检查中声明）。单 worker 下仍建议保留锁文件以便外部脚本共用状态。

### 2.5 现有 `site_slot()` / `_gate.py` 的迁移关系

| 现有位置 | 迁移后 |
|---|---|
| `javdb.py:site_slot()`（背景版本 `SITE_MAX_PER_MIN/HOUR/DAY`、`RATE_BASE_COOLDOWN`） | 删除本地计数与常量，改为 `site_slot(...)` 包装 `get_budget().acquire("javdb", priority=...)`；保留旧函数名返回等待秒数给旧测试，但新代码直接使用 `BudgetTicket` |
| `javdb.py:_run()` 内的 `_JAVDB_LOCK` + `_LAST_CALL_AT` | 替换为 `ticket = acquire_javdb(priority=priority)`；删除持锁 `time.sleep`；`finally: report_javdb(ticket, ...)`；`_run` 增加 `priority` 关键字参数 |
| `javdb.py:_parse_ban_seconds()` / `is_banned()` / `ban_seconds_left()` / `ban_until_text()` / `clear_ban()` / `ban_reason_code()` | 改为读取/操作 `site_budget` 的统一状态（`trigger_ban` 解析中文/英文），旧函数保留为兼容代理；`clear_ban()` 同时设置 `warmup_from=now` |
| `javdb_web.py:_rl()`、`_last_call`、`_day`、`_day_count`、`_state_path()` | 删除独立计数；`_request()` 开头 `acquire_javdb(priority, count_quota=count_budget, allow_during_ban=not count_budget)`，请求成功/异常都 `report_javdb(ticket, status=..., text=..., error=...)` 后再抛错；登录/验证码豁免日配额与封禁阻断，但仍受串行/最小间隔约束 |
| `javdb_web.py:status()` | 继续返回 `web_fallback` 兼容字段，数值来自统一 `snapshot()`（`daily_budget`、`used_today`、`left_today`、`min_interval` 等） |
| `scrapers/_gate.py:acquire(url, interval)` | 若 `host_of(url)` 命中 `javdb.com` / `*.javdb.com`：调用统一预算器（需要把 `interval` 映射为优先级，默认 `Priority.SCRAPE`；若调用方显式传 `priority` 则透传），返回等待秒数或抛 `GateBlocked`；其他 host 保持原逻辑 |
| `_gate.py:report(host, status_code, text, error)` | 若 host 为 JavDB：委托 `report_javdb()`，封禁/429/403 进入全局冷却；其他 host 保持原逻辑 |
| `scrapers/javdb.py:_fetch_html()` / `_fetch_via_flaresolverr()` | 每次真实网络尝试（包括 FlareSolverr 首次、去 Cookie 重试、httpx 重试）前 `acquire`，拿到响应后 `report(status, text)`；不能只在最外层记一次 |
| `pt_square.py:fill_cover_for()` `:1472-1489` | 调用 `jc.detail(..., priority=Priority.PREFETCH)`；封禁/冷却中跳过并走本地失败负缓存 |
| `services/scrape.py` / `scrape_monitor.py` | 通过 `JavDBClient` 调用时显式传 `Priority.SCRAPE`；订阅批量任务传 `Priority.BATCH` |
| `imgproxy.py` | 维持独立图片令牌桶；若 URL host 为 `javdb.com` 主域，调用统一预算器（`Priority.PREFETCH`），图片 CDN 不占页面配额；补按 URL single-flight 与负缓存 |

统一走 `javdb.com` 判断函数：

```python
def is_javdb_host(host: str) -> bool:
    h = (host or "").lower().strip(".")
    return h == "javdb.com" or h.endswith(".javdb.com")
```

### 2.6 优先级透传

- `JavDBClient._run(args, timeout=0, *, priority=Priority.USER)`；`_run_locked` 同步改签名；所有会出站的公共方法增加可选 `priority`（默认 `USER`）：`rankings`、`category_latest`、`actors_rank`、`actors_library`、`actor`、`search`、`comments`、`detail`、`magnets`、`assets`、`image_search`、`lists*` 等。
- `javdb_web` 的每个读函数（`search`、`detail_by_id`、`detail_by_number`、`magnets`、`rankings`、`category_latest`、`tag_list`、`tag_search`、`actors_*`、`actor`）增加 `priority=Priority.USER` 并透传到 `_request()`。
- HTTP API 层透传：
  - `api/compat.py` 的 `api_detail` / `api_search` / `api_rankings` / `api_discover(page=1)` 默认 `Priority.USER`；
  - `api_discover` 在 `page > 1` 且来源是前端翻页时传 `Priority.DISCOVER`（建议新增可选查询参数 `priority=discover`，后端用白名单映射，非法值回落 `USER`）；
  - `/api/detail` 支持可选 `priority=prefetch`（前端预取专用，后端映射 `Priority.PREFETCH`；人工点击固定传 `user` 或省略）；
  - `api_detail` 的 `run_in_executor` 闭包要显式捕获 `priority` 变量，避免线程上下文丢失。
  - 对后台任务 `scrape_monitor`、订阅调度、封面补全直接调用客户端时显式传 `Priority.PREFETCH/SCRAPE/BATCH`，不通过 HTTP 参数。

---

## 3. 分级限流与优先级

### 3.1 优先级定义

| 级别 | 名称 | 典型场景 | 说明 |
|---|---|---|---|
| P0 | `USER` | 用户点击详情、主动搜索、主动打开榜单、主动点下载/取磁力、登录/验证码 | 始终最高优先，可插队等待中的低优先级 |
| P1 | `DISCOVER` | 用户点击“加载更多”或用户主动触发的发现页/标签页翻页 | 低于 P0；不得抢占 in-flight 请求 |
| P2 | `PREFETCH` | 详情视口预热、封面/头像补全、已缓存页面的 stale-while-revalidate 刷新 | 仅在没有 P0/P1 排队且冷却/封禁为空时执行；后台不可挤占交互 |
| P3 | `SCRAPE` | `scrape_monitor` 刮削、下载完成后补全、后台元数据修复 | 低优先级，遇交互连续活跃自动让路 |
| P4 | `BATCH` | 订阅批量扫描、批量补影、手动批处理任务 | 最低优先级，建议只在夜间或空闲窗口运行 |

### 3.2 站点级配额（两档开关）

默认 **保守（conservative）**；用户可在设置页显式切到 **均衡（balanced）**。站点全局上限对所有优先级合并生效，优先级配额只是更严格的上限，不能突破全局。

| 配置项 | 保守（默认） | 均衡 |
|---|---:|---:|
| 同一时刻 in-flight | 1 | 1 |
| 全局最小间隔 `min_interval` | 4.0 s | 2.5 s |
| 全局每分钟上限 | 6 | 10 |
| 全局每小时上限 | 60 | 120 |
| 全局每日上限 | 100 | 200 |
| 全局突发 burst（令牌桶容量） | 2 | 3 |
| 网页通道独立日预算 `WEB_DAILY_BUDGET` | 废弃，并入全局日上限 | 同左 |
| 前端完整详情预取 | 默认关闭（仅 quick 只读缓存） | 开启但受 P2 配额与 `MIN_GAP_MS=5000` 限制 |

说明：保守日上限 100 低于本次事故日计数 114，配合告警阈值（80 预警、100 熔断）留出安全边际；均衡档 200 仍远低于历史 `SITE_MAX_PER_DAY=360` 和网页预算 500。

### 3.3 优先级子配额（保守档基线；均衡档按比例放宽）

| 优先级 | 最小间隔 | 每分钟 | 每小时 | 每日 | 突发 | 额外约束 |
|---|---:|---:|---:|---:|---:|---|
| P0 `USER` | 全局 min_interval | 4 | 40 | 70 | 2 | 可插队等待者；冷却/封禁时同样阻断（登录/验证码例外） |
| P1 `DISCOVER` | 6.0 s | 3 | 30 | 50 | 1 | 仅在页面可见且无 P0 排队时放行 |
| P2 `PREFETCH` | 10.0 s | 2 | 15 | 20 | 1 | 保守档整级禁用（上限 0）；均衡档需最近 15 s 无 P0/P1 请求、且无 P0/P1 排队；详情页可见时才能发起 |
| P3 `SCRAPE` | 20.0 s | 1 | 12 | 30 | 1 | 最近 15 s 无 P0/P1 请求；封禁/冷却/warm-up 期间暂停；刮削一次扫描最多处理 `BATCH_LIMIT=40` 不变 |
| P4 `BATCH` | 30.0 s | 1 | 6 | 15 | 1 | 仅手动触发或空闲窗口；保守档默认禁用自动批量 |

补充规则：

- 若队列中同时存在 P0/P1 与 P3/P4，调度始终先给高优先级；后台等待超过 30 秒才提升一级，防止永久饥饿。
- 全局窗口达到上限时，所有级别一起拒绝，返回明确原因 `quota_min` / `quota_hour` / `quota_day`。
- 同一时刻只允许一个 P0/P1 请求 in-flight；P2～P4 不计入“交互保护期”。
- “最近 15 s 无 P0/P1”是软约束：当用户刚操作过，后台刷新自动延后，不阻塞用户体验。

### 3.4 解封后慢启动（warm-up）曲线

封禁解除（`until` 到期）或用户手动 `clear_ban` 后，不能立即回到稳态速率；从 `warmup_from` 起启用阶梯：

| 解封后时间 | 每分钟上限 | 最小间隔 | 突发 | 允许优先级 |
|---|---:|---:|---:|---|
| 0–10 分钟 | 4 | 12 s | 1 | 仅 P0 + P1（P2～P4 暂停） |
| 10–30 分钟 | 5 | 10 s | 1 | P0 + P1；P2/后台仍暂停 |
| 30–60 分钟 | 6（保守档） | 8 s | 2 | P0～P2；P3/P4 仍延后 |
| ≥ 60 分钟 | 回到当前档位全局配额 | 回到全局 `min_interval` | 回到当前档突发 | 全部级别 |

- warm-up 期间每级子配额乘以“当前阶段每分钟上限 / 全局每分钟上限”，确保总和不超阶段上限。
- 429 冷却 `rate_until` 到期后也进入 10 分钟轻量降速（4 次/分、最小间隔 12 s、burst 1），持续无异常后恢复。
- warm-up 期间任何一次 403/429/封禁文本立即重新进入冷却并重置 warm-up。

---

## 4. 前端节流

目标：避免前端自动行为在后端预算之外继续制造“看起来像采集”的请求；所有节流状态以 `/api/check` 返回的统一预算为准。

### 4.1 详情预取（`frontend/src/composables/useDetailPrefetch.js`）

| 项 | 目标值 |
|---|---|
| `PREFETCH_FULL_ENABLED` | 保守档默认 `false`（只做 `prefetchDetailQuick`，0 源站请求）；均衡档由后端 `risk_mode` 决定 |
| `CONCURRENCY` | 1 |
| `MIN_GAP_MS` | 5000（全局两次完整预取最小间隔） |
| `DWELL_MS` | 1200（进入视口并停留更久才考虑预热） |
| `SESSION_DAILY_CAP` | 12（sessionStorage 按日重置） |
| 可见性 | `document.visibilityState === 'hidden'` 或 KeepAlive `onDeactivated` 时清空定时器、不发起新预取；恢复可见不补发 |
| 冷却判断 | 启动时从 `/api/bootstrap` 或 `/api/check` 读 `budget.blocked/left_sec`；冷却/封禁期间禁止 `full` 预取，quick 只读本地缓存仍可 |
| 去重 | 新增队列 `queued` Set，与 `warmed` 一起按 `num.toUpperCase()` 去重；`detailCache` 的 `pending` 已合并同番号在途，保留 |

### 4.2 滚动自动加载（`frontend/src/views/DiscoverView.vue`）

- 保守档：**删除/关闭滚动触底自动 `loadMore()`**，改为列表底部显示普通字号按钮“加载更多”；用户点击才请求下一页。翻页请求带 `priority=discover`。
- 均衡档：允许自动加载但收紧：
  - 滚动停止并停留在距底 240px 内至少 1200ms 才触发一次；
  - 两次自动翻页至少间隔 3000ms；
  - `loadingMore`、`hasMore=false`、页面不可见、后端预算 `blocked/left_sec>0` 时绝不触发；
  - 同一页请求 single-flight，重复滚动不重复请求。
- 标签页 `moreTag()` 同样遵循上述规则。

### 4.3 搜索、点击与重复操作

- `SearchView.vue` 目前是表单提交触发（`@submit.prevent`）；保留提交式搜索，增加：
  - 提交后在途 `searchToken` 已存在，重复提交同关键词/同筛选时直接复用或忽略；
  - 连续点击热门标签/筛选按钮 300ms 内去抖；
  - 收到 `risk_blocked` / `rate_limited` 后禁用搜索/翻页按钮并显示冷却提示，不再自动重试。
- `PosterCard.vue` / `DetailSheet.vue`：
  - 同一番号点击冷却 1000ms；在途请求通过 `pending` 复用，不重复 `/api/detail`；
  - 卡片下载取磁力与打开详情共用同一请求键；`with_magnets` 变更按新键处理但仍受点击冷却限制；
  - 后端返回 `stale=true` 时先展示缓存，禁止立即自动重试。
- `api.js`：统一捕获 `risk_blocked` / `rate_limited` / `banned` 错误码或 429 响应，写入全局 `riskState`（`blocked`、`left_sec`、`until_text`、`queue_len`），供顶栏横幅与按钮禁用态使用；网络错误不自动重试。

### 4.4 页面隐藏/切后台暂停

- 新增 `frontend/src/composables/usePageVisibility.js` 或统一在 `main.js` 监听 `visibilitychange`：
  - 隐藏时：暂停详情预取定时器、取消自动翻页定时器、清空滚动尾随 `scrollTrailTimer`；不向正在进行的请求补发新请求；
  - 可见时：只恢复用户手动操作，不自动补跑后台预热/翻页队列；
  - KeepAlive 视图的 `onDeactivated`/`onActivated` 继续保留，隐藏状态与组件失活取并集。

### 4.5 本地缓存与最小点击间隔

- `detailCache.js` 保持内存 30 分钟 / 60 条的上限与 `pending` 合并；新增：
  - 模块级单飞键统一覆盖 `detail` 与 `detail/quick`，避免二者重复；
  - 点击冷却与请求包装函数 `requestDetailGuarded(number, mid, {priority})`：检查点击冷却/在途/全局 `riskState.blocked`，命中缓存直接返回；
  - 失败时保留旧缓存（不删除已有成功条目）；成功后按现有 `rank/stamp` 防乱序覆盖规则写入。
- 可选持久层（第 3 阶段）：IndexedDB/localStorage 存最近 200 条详情与最近 20 页列表快照，仅用于首屏 stale 显示，过期后仍需后台预算允许才刷新；无痕模式降级为内存。

### 4.6 用户可见的冷却/排队提示

- 提示必须使用正常字号正文（不小于 14px、非浅灰小字），不使用脚注或角落灰字。
- 顶栏/内容区状态条文案示例：
  - 冷却中：`JavDB 冷却中，预计 01:59 恢复（还需 18 分钟）。期间优先展示本地缓存。`
  - 限流退避：`JavDB 暂时限制访问，已暂停自动请求，预计 3 分钟后重试。`
  - 排队中：`请求已加入队列，前面还有 N 个请求，预计等待约 X 秒。`
  - 配额用尽：`今日 JavDB 请求额度已用完，明天自动恢复；当前可查看本地缓存。`
- 冷却/排队时对应按钮显示禁用态并保留可读原因；不允许只靠灰色小字解释。

---

## 5. 缓存与离线优先

### 5.1 分层缓存

| 层 | 位置 | 内容 | 现状/建议 |
|---|---|---|---|
| 前端内存 | `detailCache.js` | 详情（TTL 30m / 60 条）+ 在途合并 | 保留；增加失败保留旧值、点击冷却 |
| 前端持久（可选） | IndexedDB/localStorage key `teaching.cache.v2` | 详情摘要、发现页/标签页最近页、搜索最近结果 | 新增；TTL 过期只展示 stale，不回源；最多 200 条/20 页 |
| 后端内存 | `JavDBClient.cache`（`_Cache`） | 榜单、详情、搜索、标签、演员等按类型 TTL | 保留；统一增加 `get_stale` 与 `set_negative` |
| 后端磁盘 | 统一缓存根 `services/cache.configured_root()` 下 `javdb/`、`detailcache/`、`images/` | 详情、分类/搜索快照、详情补充数据、图片 | 扩展现有 `_detailcache.py` 与 `imgproxy` 磁盘缓存，统一落盘、原子写 |
| 静态快照 | `docs/cli-tag-taxonomy.json` 或运行时快照文件 `DATA_DIR/javdb_tags_snapshot.json` | 标签/分类清单 | 遵循 `discover-dual-catalog-design.md` 的双轨快照：读取快照不消耗配额，不调用源站；当前工作区未落地时按该文档补齐 |

### 5.2 TTL 与负缓存策略

| 数据类型 | fresh TTL | stale 可用期 | 负缓存 | 说明 |
|---|---:|---:|---:|---|
| 发现页/标签分类列表（默认无筛选） | 30 分钟 | 7 天（`stale=true` 可展示） | 空结果 30 分钟；HTTP 404 6 小时 | 筛选搜索/翻页按 key 缓存；带筛选结果 TTL 10 分钟 |
| 榜单 rankings | 10 分钟 | 24 小时 | 同左 | 保留现有 `TTL_RANK=600`，增加磁盘 stale |
| 详情（含/不含磁力分键） | 1 小时（现有 `TTL_DETAIL=3600`） | 7 天（与 `_detailcache` 一致） | 明确 404/无此条目 6 小时 | 网络错误/429/403 不写负缓存；失败保留旧条目 |
| 搜索 | 5 分钟（`TTL_SEARCH=300`） | 24 小时 | 空结果 30 分钟 | 同关键词 + 筛选 + 页码为 key |
| 演员/实体/个人片单 | 10～30 分钟（沿用现有常量） | 24 小时 | 404 6 小时 | 个人片单可缩短 fresh 到 5 分钟 |
| 图片 `/api/img` | 24 小时（现有 `Cache-Control: max-age=86400` / `TTL=86400`） | 7 天本地文件 | 404/403 图片 24 小时 | 增加按 URL single-flight；图床不占 JavDB 页面配额 |
| 标签清单快照 | 静态/手动刷新 | 永久可用（除非用户手动刷新） | 不适用 | **永不自动回源**；只在用户明确点“刷新标签”时按 P1/P2 走预算器 |

负缓存键格式示例：`neg:detail:<number>`、`neg:search:<hash>`、`neg:img:<sha256(url)>`；值含时间戳与原因（`not_found` / `empty` / `http_404`）。负缓存命中不计源站请求。

### 5.3 stale-while-revalidate 规则

1. 读请求先查 fresh；命中直接返回，不触发源站请求。
2. fresh 过期但 stale 未过期：**立即返回旧数据**并带 `stale=true`、`stale_since`；同时尝试以 `Priority.PREFETCH`（页面列表）/`Priority.SCRAPE`（后台）**非阻塞**入队刷新，但必须满足：
   - 预算器未处于封禁/限流冷却/warm-up 禁止阶段；
   - 当前没有更高优先级队列；同一 key 没有刷新 in-flight（single-flight）；
   - 每日/每小时/每分钟预算均未触顶。
   任意条件不满足就跳过刷新，返回 `refresh_deferred=true`，**绝不绕过冷却**。
3. stale 也过期且预算不可用：返回明确错误或空态，不返回无限期陈旧数据；详情可在用户手动点击时显示“数据较旧”并允许等待刷新。
4. 后台刷新失败：不覆盖旧缓存、不提升错误状态；网络错误不写负缓存；只在明确 404/空结果时写负缓存。

### 5.4 永不回源的数据

以下情况不发起任何 JavDB 网络请求：

- 标签/分类清单静态快照（除非用户在设置页手动刷新）；
- 前端内存/持久缓存未过期条目；
- 后端 fresh 缓存命中、磁盘 detailcache 命中；
- `/api/img` 已缓存图片与图片负缓存命中（非强制刷新参数）；
- 本地已下载/已刮削的 NFO、侧车文件、下载台账与媒体库状态；
- 封禁/限流冷却期间的详情、搜索、发现、预取、刮削、订阅批量等所有非登录请求（仅登录/获取验证码允许在冷却期按最小间隔放行）；
- 用户未点击“刷新/重试”时，任何前端自动行为（预取、滚动加载、stale 刷新均受预算门控）。

---

## 6. 熔断与退避

### 6.1 封禁识别与解析

统一由 `site_budget.trigger_ban(text, source)` 处理，需要同时识别中英文与繁简体：

封禁关键词（任一命中且位于错误/响应文本中）：

- 中文繁体/简体：`帳號已被臨時停用`、`账号已被临时停用`、`臨時停用`、`临时停用`、`異常採集行為`、`异常采集行为`、`瀏覽速度遠超正常用戶`、`浏览速度远超正常用户`
- 英文：`BannedUser`、`temporarily suspended`、`browsing far faster than a normal user`、`abnormal data scraping`

解封时间解析优先级：

1. 中文日期格式：`將於\s*(\d{4})-(\d{2})-(\d{2})\s+(\d{2}):(\d{2})`（同时兼容 `将于`、全角 `：`、`年/月/日`）；
2. 英文旧格式：`restored automatically at (\d{2})/(\d{2})/(\d{4}) (\d{2}):(\d{2})`；
3. 文本中携带时区 `UTC[+-]\d{2}:\d{2}` 时按该时区解析；未携带时沿用源站默认 `UTC+08:00`；
4. 解析失败回退 `BAN_COOLDOWN=1800` 秒。

冷却设置：

- `unlock_at` = 解析出的恢复时间戳；
- `until = unlock_at + 300`（增加 5 分钟余量，避免边界时刻立刻又撞线）；
- 保存 `reason`、`source`（`cli` / `web` / `scraper` / `login`）、`raw_reason` 摘要（截断，禁止写入 Cookie/密码）；
- 立即清空当前站点队列中所有等待者（继续等待的调用方收到 `BudgetBlocked(reason="banned", left_sec=...)`）；
- 全局对所有通道生效：CLI（`javdb.py`）、网页（`javdb_web.py`）、匿名刮削（`scrapers/_gate.py` 对 javdb host 的委托、`scrapers/javdb.py`）。登录/验证码 `count_quota=False, allow_during_ban=True` 可放行，但仍受串行与最小间隔限制，且若登录响应本身返回封禁文案同样触发全局封禁。

本次事故文本应解析出 `unlock_at = 2026-12-24 01:54 +08:00`，`until = 01:59 +08:00`，`source="cli"` 或 `"web"` 视触发通道；`javdb_ban.json` 记录 `site_day_count=114` 并在 `/api/check` 显示剩余时间与预警。

### 6.2 429 / 403 自适应退避

- 触发条件：
  - HTTP 429；
  - 响应/CLI 输出文本命中 `429 Too Many Requests`、`too many requests`、`http 429`（用词边界/独立规则避免正文数字误报）；
  - HTTP 403 且响应含 Cloudflare/反爬特征（`Just a moment`、`cf-mitigated`、`checking your browser`、`Attention Required`），或连续两次读请求 403；
  - CLI 退出信息明确包含限流/403 特征（但普通权限 401/登录失败 403 不触发全局退避，避免用户输错密码被误伤）。
- 退避阶梯（连续触发递增，按本次发生时间判断）：
  - 第 1 次：60 秒
  - 第 2 次：180 秒
  - 第 3 次：540 秒
  - 第 4 次及以后：1800 秒（封顶）
- 连续计数窗口：距上次 429/403 超过 1 小时则重置 `rate_streak=0`；一次正常响应（200 且无风控特征）也会重置连续失败与 `last_status`。
- 持久化字段：`rate_until`、`rate_streak`、`last_rate_at`、`last_status`；重启后恢复，冷却期内直接拒绝所有通道出站，返回 `BudgetBlocked(reason="rate_limited", left_sec=...)`。
- 429 冷却到期后进入 10 分钟轻量降速（4 次/分、最小间隔 12 秒）再恢复当前档位。

### 6.3 全局熔断与失败保护

- `BudgetBlocked` 在 API 层统一映射为 `fail(message, {"reason": ..., "left_sec": ..., "until": ..., "until_text": ...})`，并把 `message` 用用户可读文案包装：
  - `banned`：`JavDB 账号封禁冷却中，还需 N 分钟；网页、命令行与匿名读取均已暂停，避免延长封禁`
  - `rate_limited`：`JavDB 触发访问限流，已暂停请求，预计 N 分钟后重试`
  - `quota_*`：`今日/本小时/本分钟 JavDB 请求额度已用完，稍后再试`
- 失败时保留旧缓存：详情/搜索/分类缓存读取 `get_stale()` 返回旧数据并标记 `stale=true`；不删除旧条目；不写网络错误负缓存。
- 熔断门控覆盖所有实际网络尝试，包括：
  - CLI 子进程；
  - 网页 `_request()`（含登录/验证码以外的读取）；
  - FlareSolverr `_fs_request` / httpx 重试；
  - 匿名刮削调用；
  - 图片代理中指向 `javdb.com` 主域的 URL（图床子域按图片桶）。
- 手动恢复入口 `/api/javdb/clear-ban` 重置 `until/rate_until/rate_streak`，但设置 `warmup_from=now` 并进入 warm-up；不应直接恢复满速。清缓存操作不重置封禁与冷却。

---

## 7. 可观测性与开关

### 7.1 `/api/check` 返回扩展

保留现有字段（`javdb.available/auth/banned/ban_left_sec/ban_left_min/ban_text/ban_until/web_fallback`），新增统一预算快照；**`/api/check` 本身只读本地状态，不发起任何 JavDB 网络请求**（需要重新检测登录态时增加显式 `?refresh=1`，且该刷新走 `USER` 优先级或本地 `javdb auth check`）。

```json
{
  "javdb": {
    "banned": true,
    "ban_left_sec": 10800,
    "ban_until": "12-24 01:59",
    "budget": {
      "site": "javdb",
      "mode": "conservative",
      "blocked": true,
      "reason": "banned",
      "reason_text": "JavDB 账号封禁冷却中，预计 12-24 01:59 恢复",
      "left_sec": 10800,
      "left_text": "3 小时",
      "in_flight": 0,
      "queue_len": 0,
      "warmup": {"active": false, "stage": 0, "left_sec": 0},
      "quota": {
        "min": {"used": 0, "max": 6},
        "hour": {"used": 0, "max": 60},
        "day": {"used": 114, "max": 100}
      },
      "last_status": 0,
      "last_request_at": 1798037600.0,
      "alerts": []
    }
  }
}
```

`snapshot()` 的 `usage` 必须从同一个持久状态读取，避免 CLI/网页各报一份数字；前端设置页 `GeneralPanel.vue` 的状态卡片改为展示统一原因、剩余时间、三档配额与队列长度。

### 7.2 `/api/scrape` 返回扩展

在现有 `conf/status/recent/translate` 基础上增加：

```json
{
  "budget": {"javdb": { "...同 snapshot..." }},
  "gate": {"hosts": {"www.javbus.com": {"cooldown_left_sec": 0, "failures": 0}}},
  "risk_events": [
    {"ts": 1798037600, "event": "ban_detected", "source": "cli", "reason": "browsing_fast"}
  ]
}
```

`gate` 来自 `_gate.status()`（非 JavDB 站点仍保留每站状态）；`risk_events` 只保留最近 50 条内存事件，不把凭据写进日志。

### 7.3 日志埋点

在 `site_budget.py` 中统一使用 logger `backend.core.site_budget`，固定前缀 `[site_budget]`，结构化字段（不含 Cookie、账号密码、验证码、URL 查询串中的敏感参数）：

- `event=acquire_ok`：`site, priority, wait_ms, used_min, used_hour, used_day, mode`
- `event=queued` / `event=preempted`：`priority, queue_len, waited_ms`
- `event=blocked`：`reason, left_sec, priority, source`
- `event=ban_detected`：`source, unlock_at, until, day_count, streak`
- `event=rate_limited`：`status, source, streak, rate_until`
- `event=quota_hit`：`window, used, max`
- `event=warmup`：`stage, max_per_min, min_interval`
- `event=alert`：`kind, value, threshold`
- `event=stale_served` / `event=refresh_deferred`：`key_type, reason`

日志级别：`acquire_ok` 用 DEBUG/INFO 降噪；`blocked/ban_detected/rate_limited/quota_hit/alert` 用 WARNING/ERROR；生产默认 INFO 只输出关键事件与状态变化。

### 7.4 配置开关（默认保守）

配置存放于现有 `db.get_setting("javdb")`（与 `proxy` 同对象），并支持环境变量覆盖：

```json
{
  "proxy": false,
  "risk_mode": "conservative",
  "risk_alerts": {
    "day_warn": 80,
    "day_block": 100,
    "five_min_warn": 20,
    "consecutive_403": 2
  }
}
```

- 环境变量 `TEACHING_RISK_MODE=conservative|balanced` 优先级高于数据库；默认 `conservative`。
- `/api/javdb/settings` GET/POST 增加 `risk_mode`、`risk_alerts` 字段（保留旧 `proxy` 行为）；修改后立即生效，无需重启，但不清空已用计数与封禁状态。
- 测试注入：沿用 `JAVDB_RISK_TEST_MODE=1`（见残留 `test_javdb_risk_control.pyc` 契约），跳过真实 sleep/抖动并使用可注入时钟；生产禁止设置。
- 旧环境变量 `JAVDB_MIN_INTERVAL` 仅作兼容读取，最终间隔取 `max(环境值, 当前档 min_interval)`，避免误设过小值绕过风控。

### 7.5 告警阈值

| 条件 | 级别 | 动作 |
|---|---|---|
| 单日请求数 ≥ 80 | WARN | 日志 + `/api/check.budget.alerts`；前端显示提示 |
| 单日请求数 ≥ 100（保守档上限） | ERROR/阻断 | 停止当日新请求并返回 `quota_day` |
| 任意 5 分钟窗口请求数 ≥ 20 | WARN/ERROR | 记录告警；若在保守档说明有异常循环，立即暂停 P2～P4 并提示 |
| 连续 403 ≥ 2 | ERROR | 触发 60 秒起自适应退避 |
| 任意 429 | ERROR | 触发 60 秒起自适应退避 |
| 检测到封禁文本 | ERROR | 全局熔断 + 解析解封时间 + 启动 warm-up |
| 连续失败/异常 | WARN | 记录 `last_status`，保留旧缓存，不写负缓存 |

告警事件持久化最近 50 条到内存状态（重启丢失可接受），同时写日志；页面展示在设置页状态卡片，不依赖外部通知。

---

## 8. 实施路线与验收

### 阶段 0：基线确认与开关脚手架

- 先按第 0.2 节核对目标分支的真实文件名/常量；把本方案需要保留的旧接口列出（`site_slot`、`_gate.acquire/report/status`、`javdb.is_banned/ban_seconds_left/clear_ban`）。
- 在 `db.get_setting("javdb")` 增加 `risk_mode`（默认 `conservative`），补 `/api/javdb/settings` 读写字段。
- 新增测试辅助时钟/状态隔离（`JAVDB_RISK_TEST_MODE=1`）。
- 需改文件：`backend/api/compat.py`、`frontend/src/settings/GeneralPanel.vue`（可放到阶段 4 一并做 UI）。

### 阶段 1：后端单点预算器（最高优先）

修改/新增文件：

- 新增 `apps/teaching/fnos/app/server/backend/core/site_budget.py`（核心调度、持久化、ban/429 解析、snapshot）
- 修改 `backend/clients/javdb.py`：
  - `_run`/`_run_locked` 改为调用 `acquire_javdb`/`report_javdb`，增加 `priority` 参数；
  - `_parse_ban_seconds` 及封禁状态函数代理到统一状态；
  - 删除持锁 sleep 与本地 `SITE_MAX_*` 计数（或保留兼容 `site_slot` 包装）。
- 修改 `backend/clients/javdb_web.py`：
  - `_rl` 改为预算器调用；`_request` 在成功与异常都 `report`；删除独立 `_day_count/_last_call`；`status()` 读取统一快照。
- 修改 `backend/scrapers/_gate.py`：
  - JavDB host 委托统一预算器；其他 host 不动；`status()` 保留。
- 修改 `backend/scrapers/javdb.py`：
  - `_fetch_html` 每个网络尝试前 `acquire`、响应后 `report`；FlareSolverr/httpx 重试都计数。
- 修改 `backend/services/pt_square.py`、`services/scrape.py`、`services/scrape_monitor.py`：
  - 明确 `priority=PREFETCH/SCRAPE/BATCH`。
- 修改 `backend/api/compat.py`：
  - 详情/搜索/发现/榜单路由透传优先级；`/api/detail` 支持 `priority=prefetch` 白名单映射；错误信封带 `reason/left_sec/until_text`。

需新增/改写的单测（`apps/teaching/tests/python/`）：

- 新增 `test_site_budget.py`：
  1. 单位置预算器串行 + 最小间隔 + 分钟/小时/日滑动窗口；
  2. CLI 与网页共用计数，合计不超全局上限；
  3. 优先级队列 P0 插队 P2；同级 FIFO；超时返回 `BudgetBlocked`；
  4. 账号封禁后 CLI、网页、匿名 `_gate.acquire("https://javdb.com/...")` 全部被阻断；
  5. 中文繁体/简体封禁原文、英文旧格式、无时区/带 `UTC+08:00`、解析失败回退；断言 `until = unlock_at + 300`；
  6. 429 退避阶梯 60→180→540→1800 及 1 小时后重置；正文数字/普通登录 403 不误报；
  7. 解封后 warm-up 四阶段与 rate_until 到期轻量降速；
  8. 状态持久化恢复（模拟重启）、旧 `javdb-web-state.json` 日计数合并取 max；
  9. `JAVDB_RISK_TEST_MODE=1` 不真实等待。
- 更新已有测试（目标分支若存在）：`test_javdb_risk_control.py`、`test_scrape_gate.py`，断言迁到统一预算器和优先队列；`test_javdb_cli_fallback.py` 等涉及 `_run` 的测试补 `priority` 默认值兼容。
- 增加 `/api/check`、`/api/scrape` 字段断言（只验证本地快照，不发网络）。

验证：

```bash
cd /home/LittlePigeno/WorkSpace/Projects/fnos-apps
python3 -m pytest apps/teaching/tests/python/test_site_budget.py -q
python3 -m pytest apps/teaching/tests/python/test_javdb_risk_control.py apps/teaching/tests/python/test_scrape_gate.py -q
./scripts/update.sh teaching          # 构建验证
python3 scripts/gen_runtime_manifest.py --app teaching --check
```

验收标准：代码中不存在第二套 javdb 计数；在并发测试中无论 CLI/网页/匿名，任意 60 秒出站总数 ≤ 配置上限；封禁状态切换后所有通道立即拒绝。

### 阶段 2：前端节流与提示

修改文件：

- `frontend/src/composables/useDetailPrefetch.js`：按第 4.1 节收紧（保守档禁 full 预取、CONCURRENCY=1、MIN_GAP_MS=5000、DWELL_MS=1200、DAILY_CAP=12、可见性/冷却检查、队列去重）。
- `frontend/src/composables/detailCache.js`：保留 single-flight；增加失败保留旧值、点击冷却、`requestDetailGuarded`；持久缓存按阶段 3 决定是否开启。
- `frontend/src/views/DiscoverView.vue`：保守档关闭滚动自动加载，显式“加载更多”按钮；均衡档加入停留/间隔/可见性/预算门控；翻页带 `priority=discover`。
- `frontend/src/views/SearchView.vue`：重复提交合并、300ms 去抖、冷却时按钮禁用并提示、取消过期响应。
- `frontend/src/components/PosterCard.vue`、`DetailSheet.vue`：点击冷却 1000ms、预取调用带 `priority=prefetch`、stale 优先展示不自动重试。
- `frontend/src/api.js`：统一处理 `risk_blocked` / `rate_limited` 错误与健康状态查询；新增/复用全局 `riskState`。
- 新增 `frontend/src/composables/usePageVisibility.js`（或 `main.js` 内集中监听）实现隐藏暂停。
- `GeneralPanel.vue` 或 `App.vue` 增加普通字号冷却/排队状态条与按钮禁用说明。

验证：

- 前端构建：`cd apps/teaching/frontend && npm run build`（或 `./scripts/update.sh teaching`）。
- 手工/逻辑验收：无痕模式清缓存后打开发现页，快速滚动不再自动翻页；卡片进入视口不触发 full 预热（保守档）；隐藏标签页后无新请求；冷却中按钮禁用并显示正常字号提示。
- 为纯函数节流逻辑补 Node 单测（`frontend/tests/`，`node --test`），覆盖预算门控、队列去重、隐藏暂停、点击冷却。

### 阶段 3：缓存与离线优先

修改文件：

- `backend/clients/javdb.py` 的 `_Cache`：增加 `get_stale`（已有）、`set_negative`/`get_negative`、按 key 的单飞刷新标记。
- `backend/scrapers/_detailcache.py` / `backend/services/cache.py`：统一缓存根下的 `javdb/` 快照落盘、原子写、TTL 配置；`_detailcache` 允许在封禁/stale 时继续读取。
- `backend/api/compat.py`：详情/搜索/发现/榜单读取先 local/fresh → stale → 预算允许的后台刷新；stale 响应带 `stale/refresh_deferred` 字段；`/api/check` 不触发网络。
- `backend/services/imgproxy.py`：按 URL single-flight、图片负缓存、对 `javdb.com` 主域走预算器；图片 CDN 保持独立令牌桶。
- 标签/分类清单快照按 `discover-dual-catalog-design.md` 落地（快照读取零配额；不手工编造标签数据）。
- 前端持久缓存（可选但建议）：IndexedDB/localStorage 保存最近详情/列表 stale 数据，按 TTL 与容量淘汰。

测试：

- 新增 `test_javdb_cache_offline.py`：fresh 命中零出站；stale 返回旧值且刷新受预算控制；封禁期间返回 stale 且不触发网络；404 负缓存 6h；网络错误不覆盖旧值；分类快照读取不消耗配额。
- 图片单飞/负缓存测试（可复用 `test_imgproxy_*` 风格）。

### 阶段 4：可观测性、开关与真机验收

修改文件：

- `backend/api/compat.py`：`/api/check` 扩展 `budget`（含 alerts、warmup、queue、 quotas），移除其默认引发的 `auth_check` 源站/子进程动作（或改为本地缓存状态 + 显式刷新）；`/api/scrape` 增加 `budget/gate/risk_events`。
- `backend/core/site_budget.py`：日志埋点与 `alerts` 计算、`risk_mode` 读取/热更新。
- `frontend/src/settings/GeneralPanel.vue` / `ScrapePanel.vue`：展示统一预算、封禁原因、剩余时间、配额、队列、两档模式切换与告警；普通字号，不用小字脚注。
- `frontend/src/api.js`：对接新字段。

真机验收步骤（仅设计，不在本次执行）：

1. 解禁前（当前封禁期内）：打开设置页确认 `/api/check` 显示封禁原因、剩余时间（至 `2026-12-24 01:59` 含余量）、`site_day_count=114` 与阻断状态；此时点击发现/搜索只出现冷却提示且日志无出站请求；`/api/check` 不发源站请求。
2. 解禁后低速试探流程：
   - 等到 `2026-12-24 01:59` 之后（`unlock_at + 5 分钟`），确认 `/api/check` 自动进入 warm-up 第一阶段（4 次/分，最小间隔 12 秒，仅 P0/P1），查看 `javdb_ban.json` 的 `unlock_at/until/warmup_from`。
   - 先手动做一次搜索（P0），记录 `/api/check` 计数与日志；至少间隔 12 秒再做一次详情；持续观察 10 分钟内不超过 4 次/分。
   - 10～30 分钟阶段手动混合搜索/详情，确认不超过 5 次/分；30～60 分钟不超过 6 次/分；期间禁止开启自动预取、滚动自动加载、订阅批量、后台刮削。
   - 任何 403/429/封禁文案立即停止探测，检查 `/api/check` 的 `rate_limited/banned` 状态与冷却时间。
   - 满 60 分钟且无异常后，再切回保守稳态（6 次/分、最小间隔 4 秒）；切换均衡档需用户显式确认。
3. 前端验收：滚动发现页不自动翻页；保守档无 full 预取；切后台无新请求；冷却期显示普通字号提示；重复点击同一卡片只出现一个在途请求；图片命中磁盘/浏览器缓存不重复回源。
4. 构建/发布边界：按仓库规则不自动升版本、不自动 commit/push；实施阶段需要发布时再按 `AGENTS.md` 的功能热更流程生成清单并 `--check`。

### 实施优先级总结

1. **P0（必须先做）**：阶段 1 统一预算器 + 封禁解析 + 429 退避 + 全局门控（涉及 `site_budget.py`、`javdb.py`、`javdb_web.py`、`_gate.py`、`scrapers/javdb.py`）。
2. **P1（紧接着）**：阶段 2 前端禁自动预取/自动加载与冷却提示。
3. **P2**：阶段 3 缓存/离线优先，降低冷启动穿透。
4. **P3**：阶段 4 监控/开关/真机 warm-up 验收与告警完善。

---

## 附录 A：所有 JavDB 出站触发点清单（实施时逐项打钩）

- [ ] `backend/clients/javdb.py` CLI 子进程（`_run` → `_run_locked`），含失败后 Web 兜底 `_web_detail`、`_run_fallback`、`_cli_failed_use_web`
- [ ] `backend/clients/javdb_web.py` 所有读取（搜索、详情、榜单、分类、标签、演员、个人片单、收藏/清单、资源）
- [ ] `javdb_web` 登录/验证码（豁免日配额与封禁阻断，但计入串行/最小间隔与请求日志）
- [ ] `backend/scrapers/_gate.py` 的 javdb host（匿名刮削委托统一预算器）
- [ ] `backend/scrapers/javdb.py` FlareSolverr 首次/去 Cookie 重试、httpx 重试、`search/list/detail` 每次尝试
- [ ] `backend/services/pt_square.py:fill_cover_for` 与其它后台补全
- [ ] `backend/services/scrape.py` / `scrape_monitor.py` 刮削轮询与下载完成补全
- [ ] 订阅调度器 `services/sub_scheduler.py` 的批量自动任务（P4）
- [ ] `backend/api/compat.py` 中 `/api/discover`、`/api/search`、`/api/detail`、`/api/rankings`、`/api/tags*`、`/api/javdb/*`、`/api/actors*`、`/api/imgs` 等所有调用客户端的路由
- [ ] `backend/services/imgproxy.py` 中指向 `javdb.com` 主域的图片 URL（图床 CDN 走独立图片桶）
- [ ] 前端 `useDetailPrefetch.js`、`detailCache.js`、`DiscoverView.vue`、`SearchView.vue`、`PosterCard.vue`、`DetailSheet.vue`、`api.js`
- [ ] `/api/check`、`/api/scrape`、设置页展示与 `javdb_ban.json`/`scrape_gate.json` 迁移状态

## 附录 B：错误码与用户文案对照

| reason | 触发 | 前端/API 文案示例 |
|---|---|---|
| `banned` | 账号封禁熔断 | `JavDB 账号封禁冷却中，还需 N 分钟；网页、命令行与匿名读取均已暂停，避免延长封禁` |
| `rate_limited` | 429/403 自适应退避 | `JavDB 触发访问限流，已暂停请求，预计 N 分钟后重试` |
| `quota_min` | 每分钟配额耗尽 | `请求过于频繁，请稍后再试` |
| `quota_hour` | 每小时配额耗尽 | `本小时 JavDB 请求额度已用完，请稍后再试` |
| `quota_day` | 每日配额耗尽 | `今日 JavDB 请求额度已用完，明天自动恢复` |
| `warmup` | 解封慢启动阶段拦截低优先级 | `账号刚恢复，正在低速访问中，请稍后再试` |
| `stale` / `refresh_deferred`（非错误） | 返回旧缓存且暂不刷新 | `当前显示本地缓存数据，稍后会自动更新` |
