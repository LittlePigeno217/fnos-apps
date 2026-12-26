> [旧版快照] 本文归档于 2026-12-26，记录当时状态，不代表当前应用口径；现行说明见 README.md 与 docs/ 下现行文档。

# 订阅链路审查与优化方案

审查范围：`apps/teaching` 后端订阅调度、搜索、下载台账/队列、刮削归档、入库判定与 API，以及订阅前端页面、既有测试和 3 份订阅/测试参考文档。以下行号均基于当前工作区代码。

## 一、链路现状（状态流转图/表）

```
创建订阅 POST /api/subs/add
  ├─ sub 行写入，auto_check 默认 1（db/conn.py:845-881）
  ├─ 前端新增后立刻调一次 checkSub（frontend/src/composables/useSubs.js:312-341）
  └─ 前端另有「立即检查 / 检查全部」（SubsView.vue:543-563，useSubs.js:376-431）

定时循环 sub_scheduler.py:753-768
  ├─ 启动等 60 秒；enabled=true 才执行 check_once
  └─ 每轮间隔 max(1800, conf.interval)，默认 21600 秒
        ↓
check_once（sub_scheduler.py:159-232）
  ├─ 读 list_auto_subs：仅 auto_check=1 且 keyword 非空，按 last_check 升序（db/conn.py:1282-1308）
  ├─ 取前 max_per_round 条（默认 5）（sub_scheduler.py:177-178）
  ├─ 每条按 rule.minIntervalMin 跳过未到间隔的订阅（sub_scheduler.py:195、235-255）
  ├─ _check_one 调 SearchService.search（sub_scheduler.py:278；services/search.py:73-267）
  ├─ 搜索失败：不更新 last_check / 快照（sub_scheduler.py:206-213）
  ├─ 成功：torrent_id 集合与 payload.ids 做差集得到 new_ids（sub_scheduler.py:306-324）
  ├─ touch_sub 写 last_check、check_count、new_count、快照 items 与 ids（sub_scheduler.py:336-342；db/conn.py:1199-1249）
  ├─ 首轮判断 is_first = not initialized and check_count==0 and not prev_ids（sub_scheduler.py:329-331）
  │    └─ 首轮 new 一律置空、new_count=0（刻意设计）
  └─ trigger=auto 时 _auto_download 从当前全部命中选最优种子
       ├─ 候选过滤：番号/sites/onlyFree/minSeeders/mustCnsub/分辨率/优先级请求头/btMode
       ├─ 去重：本订阅已自动入队 token（sub_scheduler.py:508、573-597）
       ├─ 去重：downloads 表存在任一 state 即跳过（sub_scheduler.py:523-530）
       └─ PushQueue.enqueue → 后台 push_now → qB（sub_scheduler.py:544-568；push_queue.py:154-292）

downloads 台账与 qB
  ├─ 推送中 queued/pushing/downloading/paused，轮询同步为 completed/deleted（download.py:804-1033）
  ├─ 完成后保留订阅，newly_completed 不再用于退订（download.py:1014-1023）
  └─ 删除任务置 deleted；clear_deleted 直接删台账行（download.py:673-780）

刮削归档
  ├─ scrape_monitor 扫描 downloads.state='completed'（scrape_monitor.py:294-331）
  ├─ scrape_one 归档到 archive_dir/YYYYMM/番号/（scrape.py:60-73、774、1546-1559）
  └─ 归档结果只写 scrape_state.json，不写 media_item（scrape_monitor.py:443-466）

入库状态
  ├─ 仅 GET /api/library/status 触发 library_link.get_status（api/compat.py:3819-3845）
  ├─ library_link 读 media_item 缓存；缺失或过期时查外部 emby / folder（含 archive_dir） / fnos，写回 media_item（services/library_link.py:1318-1416）
  └─ 订阅页面海报经 PosterStatus/ensureNumbers 间接调用该接口（useLibraryBadges.js:63-133）

停止条件
  ├─ 实际存在的停止方式只有用户关闭 auto_check 或删除订阅
  └─ downloads/completed、in_library=true 都不会停止定时检查、提示新命中或自动选种
```

| 阶段 | 触发 | 写入的状态 | 当前终止/跳过条件 | 缺口 |
|---|---|---|---|---|
| 订阅创建 | 用户添加 | sub.auto_check=1 | 无 | 已下载/已入库也立刻检查一次 |
| 定时调度 | 定时线程 | check_count、last_check、快照 | enabled=false、auto_check=0、间隔未到 | 不判断下载/入库终态 |
| 单订阅检查 | 手动或自动 | 同上 + new_count | 搜索失败、首轮不报新 | 差集不按终态过滤；提示不区分是否已下载/入库 |
| 自动选种 | trigger=auto | downloads、kv 计数、自动入队 token | 已入队 token、downloads 任意状态、规则过滤 | 不查入库；failed/error/cancelled 永久挡刀；删除后可能重下 |
| 下载 | push_queue / download.py | downloads.state | 完成后保留订阅 | 完成状态不参与调度 |
| 归档 | scrape_monitor | scrape_state.json、文件 | 重试上限、批次上限 | 不回写 library_link/media_item |
| 入库 | 前端请求 /library/status | media_item | TTL 30 分钟、manual=1 保护 | 调度器完全读不到 |
| 删除/退订 | 用户操作 | sub 行删除、auto_check=0 | 无其他 | 自动入队 token 未清理 |

## 二、核心问题：为什么已下载/已入库还会继续检查

### 1. 调度候选与单条检查没有任何终态门禁

- 位置：`apps/teaching/fnos/app/server/backend/db/conn.py:1282-1308`（`list_auto_subs` 只筛 `auto_check = 1 AND keyword != ''`），`apps/teaching/fnos/app/server/backend/services/sub_scheduler.py:159-232`（`check_once` 直接切片检查）、`:599-647`（`check_sub` 同路径）。
- 现象：订阅对应番号在 `downloads` 已经是 `completed`，调度器下一轮仍把它排进 `todo` 发起 PT 搜索；手动「检查全部」同样会搜。
- 触发条件：任意开启定时的订阅，只要没有关闭 `auto_check` 或删除。
- 为什么没停：`sub` 表本身没有 `downloaded`/`in_library` 字段（`db/conn.py:208-224`）。API 返回的 `downloaded` 是读取列表时临时计算的（`api/compat.py:2559-2566`，由 `pt_square._mark_downloaded` 查 `downloads` 得出，`:572-619`），只作用于前端分组，不回写数据库，也不被调度器读取。全仓库检索确认 `sub_scheduler.py`、`download.py`、`push_queue.py`、`search.py`、`scrape.py` 均未调用 `library_link` 或读取 `in_library`。

### 2. 新命中判定只做种子 ID 差集，提示路径不按下载状态过滤

- 位置：`sub_scheduler.py:306-324`（`cur_ids` 与 `prev_ids` 差集）、`:336-342`（`new_count` 写入）、`:354-362`（返回 `new`/`new_ids`）；前端 `frontend/src/composables/useSubs.js:50`（`isNew` 仅看 `new_count > 0`）。
- 现象：即使该番号已经下载完成，只要站点新出现一个不同 `torrent_id`（重发、换种、不同站点、不同规格），它就被算作 `new_ids`，`new_count` 大于 0，前端显示新资源并弹提示。
- 触发条件：`trigger=notify`（默认）时最明显；任何新种子 ID 出现都会触发。
- 为什么没停：`_check_one` 计算差集时完全不知道订阅是否已下载；`_auto_download` 里对 `downloads` 表的过滤只在 `trigger=auto` 分支执行（`sub_scheduler.py:347-349`），`notify` 分支从不经过任何下载状态过滤。另外 `new_count` 没有已读回写，命中后要等到下一轮成功检查才会被重写。

### 3. 入库状态不在订阅链路里，归档成功也不回写入库缓存

- 位置：`services/library_link.py:1318-1416`（`get_status` 仅在 API 请求时被调用）、`api/compat.py:3819-3845`（`/library/status` 是唯一入口）、`services/scrape_monitor.py:443-466`（归档成功只写 `scrape_state.json`）、`services/scrape.py:1546-1559`（返回归档路径，不写 `media_item`）。
- 现象：媒体已归档到 `archive_dir/YYYYMM/番号/`，`media_item.in_library` 可能仍为 0（直到用户打开页面触发 `/library/status` 且缓存刷新）；即便 `in_library=1`，订阅调度仍继续搜、继续提示、继续自动选种，因为调度器从不读取该状态。
- 触发条件：任意归档完成但未打开订阅/海报页，或归档后缓存未到期/后台未刷新；长期不开前端时入库状态完全不更新。
- 为什么没停：整个链路缺少「已入库」这一终止条件。`scrape_monitor` 归档后没有调用 `library_link`，`library_link` 的 folder provider 虽然把 `archive_dir` 纳入扫描（`library_link.py:696-723`），但只由前端请求驱动，且 `media_item` 有 TTL 缓存（默认 30 分钟）与 `manual=1` 保护（`_persist`，`:1104-1154`），调度与归档均不消费。

### 4. 下载/登记状态回退后与入库状态脱节，自动选种还会被旧状态卡死或重下

- 位置：`pt_square.py:593-619`（只按 `downloads` 聚合，`completed` 优先于 `paused`/`downloading`，`downloaded = st == "completed"`）；`download.py:673-780`（删除任务置 `deleted`，`clear_deleted` 删台账行）；`sub_scheduler.py:508、523-530、544-568`（自动选种按任意 state 跳过、成功才记 token）。
- 现象一：下载完成后用户删掉任务（`state=deleted`，行还在）或执行清理删除台账行，`downloaded` 变 false，订阅立刻恢复「未下载」；若文件已归档入库，调度器没有 `in_library` 概念，仍按未完成继续检查，甚至可能再次自动下载已入库影片（台账行被清后，下载表检查与 token 都不存在时）。
- 现象二：`_auto_download` 对 `downloads` 表查询命中「任意 state 即跳过」（`:523-530`），因此历史 `failed`、`error`、`cancelled` 行会永久阻止该番号再自动入队；而 `PushQueue.enqueue` 实际上允许 `deleted/error/cancelled` 重置为 `queued`（`push_queue.py:154-292`），两处状态语义相互矛盾。
- 现象三：自动入队 token 只增不减，删除订阅也不清理（`sub_scheduler.py:573-597`、`api/compat.py:2770-2783`），后续即使台账清空也无法再自动入队。
- 为什么没停：终态来源分散在 `downloads`、`media_item`、`scrape_state.json` 三处，没有任何一处把「已完成/已入库」汇总成订阅检查可读的稳定状态，且 `deleted`、`failed` 等非完成状态与已入库事实之间没有联合判断。

### 5. 前端入口默认触发检查，且不区分终态

- 位置：`frontend/src/composables/useSubs.js:312-341`（新增订阅后立即 `enqueueAutoCheck`）、`:376-431`（`checkOne`/`checkAll`）；`frontend/src/components/subs/SubsSchedSheet.vue:147-153`（检查全部只判断 `autoCount > 0`）；`frontend/src/views/SubsView.vue:9、398-425`（状态只看是否下载完成）。
- 现象：添加一个已经下载完或已经入库的番号订阅，前端仍立刻自动检查一次；点击「检查全部」会以 `force=True` 调用 `/subs/check`，跳过间隔限制搜索所有 `auto_check=1` 的订阅，包含已完成订阅。
- 为什么没停：前端全部以「下载状态」做展示分组，没有等待后端返回可跳过原因；后端 `/subs/check` 也没有终态判断（`api/compat.py:2803-2842`），返回结构只有 `id/total/new/first`，无 skipped/reason。

## 三、全链路其它问题

1. **整轮全局锁阻塞手动检查**：`check_once` 持有 `self._lock` 覆盖全部网络搜索（`sub_scheduler.py:159-232`），`check_sub` 使用同一把锁（`:599-647`）。定时轮次进行中，手动「立即检查」请求会一直等待；单条订阅搜索慢会拖住整轮和其他订阅的检查，前端 HTTP 请求也无超时反馈。
2. **失败订阅拖饿后续订阅**：搜索失败不调用 `touch_sub`（`sub_scheduler.py:206-213`），`last_check` 保持不变；`list_auto_subs` 按 `last_check` 升序（`conn.py:1302-1306`），失败订阅始终排最前，每轮都占 `max_per_round` 配额反复请求，站点异常时后面正常订阅可能长期轮不到。
3. **间隔跳过也占每轮名额**：先 `todo = subs[:limit]` 再逐条判断 `minIntervalMin`（`sub_scheduler.py:177-195`），被间隔跳过的订阅消耗本轮上限。手动检查调用 `check_sub` 不检查间隔但会更新 `last_check`，导致后续定时轮次按 `last_check` 判断时该订阅被跳过，手动行为改变自动计划。
4. **`touch_sub` 静默吞异常**：`db/conn.py:1248-1249` 整个 `try/except: pass`。快照或 ids 写入失败时接口仍返回成功与 `new_ids`，但基线没更新，下一轮同一批种子会再次被当作新命中反复提示；前端看不到失败。
5. **`initialized` 字段是死代码**：`sub_scheduler.py:329-331` 读取 `payload.get("initialized")`，但全链路没有任何地方写入，`is_first` 实际只靠 `check_count==0` 和 `prev_ids`。首轮搜索为空时 `touch_sub` 仍会累加 `check_count`（取决于 `touch_sub` 实现），导致「首轮空结果、次轮有结果」时会报新；语义虽可能合理，但死字段让首轮规则难以维护。
6. **ID 差集不含站点**：`cur_ids` 只取 `torrent_id`（`sub_scheduler.py:306-310`），而自动选种 token 用 `site_id:torrent_id`（`:518`）。不同站点出现相同 `torrent_id` 时会互相覆盖/误判为旧种；与 token 口径不一致，日后按站点去重或迁移容易出错。
7. **快照有上限但 ids 没有上限**：`MAX_SNAPSHOT=50`（`sub_scheduler.py:62-64`）限制 items，但 `payload.ids` 保存全部当前 `cur_ids` 并随订阅长期增长；`list_auto_subs` 用 `SELECT *` 读取全部订阅含大 JSON，订阅多或年份长后每轮调度和 `/subs` 响应都会变慢。
8. **`/subs` 列表 N+1 查询**：`api/compat.py:2559` 先对 items 调一次 `_mark_downloaded`，随后 `2560-2566` 为每个订阅构造 `probe` 再调一次 `_mark_downloaded`；`_mark_downloaded` 每次都全表查询 `downloads` 的 `number,state`（`pt_square.py:585-587`）。订阅越多，`/subs` 越慢，且入库状态又不在返回中。
9. **单条检查响应信息不足**：`api/compat.py:2803-2842` 单 id 路径只返回 `id/total/new/first`，不返回 `auto_queued`、失败信息或跳过原因；`/subs/status` 虽有 `last_result`（含 `auto_queued`、`single`、`at`、`error`），但前端手动检查结果要等轮询，用户看不到「为什么没下载/为什么跳过」。
10. **自动选种去重与手动下载记录耦合**：自动选种只用 `normalize_key(number)` 查 `downloads.key`（`sub_scheduler.py:523-530`），番号后缀/不同站点映射依赖归一化规则；没有 `sub_id` 关联，用户手动下过同番号其他版本后，自动订阅不会再选更高优先级版本（当前被任意 state 跳过）。
11. **下载中/失败状态没有参与订阅提示**：`trigger=notify` 时，番号正在下载（`downloading`/`paused`）也不会抑制新种子提示与 `new_count`；用户会被反复提醒同一部正在下载的影片。
12. **设计文档与实现滞后**：两份订阅规则设计文档仍写 `trigger`/`maxPerDay`/`minIntervalMin` 不消费、不做本地存在检查等（`~/WorkSpace/teaching-subrules-moviepilot-design-20261218.md:243、570、575`；`~/WorkSpace/teaching-subrules-av-only-design-20261218.md:393-398`），而代码实际已消费 `trigger`、`minIntervalMin`、`maxPerDay`（`sub_scheduler.py:195、235-255、347-352`）。后续接入终态跳过时需同步更新文档，避免再次按旧设计误判。

## 四、优化方案

### 必须修（核心 bug）

1. **新增统一的订阅终态判定，并在搜索前拦截**
   - 涉及文件：`services/sub_scheduler.py`、`services/library_link.py`、`db/conn.py`、`api/compat.py`。
   - 改法：
     - 在 `sub_scheduler.py` 增加 `_terminal_numbers()`：一次批量读取 `downloads`（归一化 key）与 `media_item` 缓存中的入库记录，返回分流结果：`done`（`downloads.state='completed'` 或 `media_item.in_library=1`）与 `active`（`queued/pushing/downloading/paused`）；`failed/error/cancelled/deleted` 不算终态。
     - `check_once` 在切片 `todo = subs[:limit]` **之前**过滤终态订阅，或把终态跳过计入 `last_check`/`skipped_done` 并移到队尾，避免占名额；`check_sub` 单条检查同样先判终态并返回 `{skipped: true, reason: 'downloaded'|'in_library'|'active'}`，不发起搜索。
     - `library_link.py` 增加只读缓存口（如 `get_cached_status(numbers)` / `cache_only=True`），只查 `media_item` 和已启用的本地 provider 缓存，不在调度线程同步扫描全归档目录或请求 emby；需要外部查询时由后台刷新（沿用 `_schedule_bg_refresh`）或独立任务处理。
     - 提供 `force=true` 参数供用户显式重新检查终态订阅（默认所有自动与手动检查都跳过，`force` 仅单条接口开放），返回结构补 `skipped/reason/auto_queued`。
   - 预期效果：已完成下载或已入库的订阅不再出现在定时搜索候选，单条与「检查全部」也不会发出站点请求；订阅记录和 `downloaded=true` 状态保留。
   - 风险：`media_item` 缓存可能因长时间无前端访问而过期（见下条），需要归档回写与失效策略兜底；单条手动检查改变返回结构，前端需同步适配。

2. **把「新命中/提示」按终态过滤，保留下载中不重复提示**
   - 涉及文件：`services/sub_scheduler.py:306-362`、`api/compat.py:2803-2842`。
   - 改法：`_check_one` 在得到 `new_ids` 后，按快照行里的 `number` 映射，剔除终态（`completed`/`in_library`）以及 `active` 状态的种子；被剔除的种子仍写入快照与 ids，保证不会在下一轮再次被判新；`new_count` 只统计过滤后的数量；`trigger=auto` 同样使用同一终态集合。`first=True` 时维持返回空 `new` 的既有设计。
   - 预期效果：已下载/已入库番号出现新种子不再弹新资源提示；首轮不报新规则不变；下载中的影片也不会被反复提示。
   - 风险：需确认同一订阅下多个番号与 `torrent_id` 的对应关系；只影响展示与统计，不改动既有 `payload.ids` 格式。

3. **归档成功后回写入库状态，并处理文件移除**
   - 涉及文件：`services/scrape_monitor.py:443-466`、`services/scrape.py:1546-1559`、`services/library_link.py`、`db/conn.py`。
   - 改法：`scrape_one` 成功返回 `archived_to` 后，由 `scrape_monitor` 调用新接口 `library_link.mark_archived(number, path)`，以 `manual=0`、`in_library=1`、`provider='folder'`、`path=archived_to` 写入/更新 `media_item`（不覆盖 `manual=1`）；同时在 `scrape_state` 记录失败/未归档状态，归档失败不标入库。对已归档文件被用户手工删除的情况，在调度轮次或定期任务中结合本地路径存在性校验，或保留现有 TTL 刷新路径，避免 `in_library` 永久为真导致一直跳过；用户手动 `unlink` 时沿用 `manual=1` 覆盖逻辑。
   - 预期效果：媒体归档后无需打开前端页面，下一轮订阅检查即可识别已入库并停止搜索/提示/自动选种；前端海报也能更快显示「已入库」。
   - 风险：`media_item` 首次写入与 provider 缓存格式需与 `library_link` 现有 `_persist` 字段完全一致；删除归档文件后的状态回收存在时序窗口，需要明确以「本地文件存在」还是「缓存标记」为准。

4. **修正自动选种的状态判断，避免重复下载与永久卡死**
   - 涉及文件：`services/sub_scheduler.py:508、523-530、544-568、573-597`、`api/compat.py:2770-2783`。
   - 改法：
     - 自动选种前同样调用终态判定：`in_library=1` 或 `downloads.state='completed'` 的番号直接跳过；`queued/pushing/downloading/paused` 视为已处理；`failed/error/cancelled` 允许按规则重试（不再用「任意 state 存在」一刀切），但受 `maxPerDay` 和冷却时间限制。
     - 自动入队 token 增加清理：删除订阅/批量删除时清掉对应 sid 的 token；对已不存在或已终态的历史 token 定期修剪并加上上限（例如每订阅保留最近 200 条），防止 JSON 无限增长与清台账后仍无法重下。
     - 订阅删除/退订时一并清理 `sub_auto_queued` 与相关订阅级临时状态。
   - 预期效果：已入库影片不会被重复自动下载；临时失败可以恢复重试；删除订阅后不残留无用 token；用户清空台账后自动选种状态与真实台账一致。
   - 风险：改变「任意 downloads 记录都跳过」的既有行为，需要回归既有 `test_sub_auto_download.py` 中的 `already_*` 用例并补充 failed/deleted 场景；重试必须严格受 `maxPerDay` 约束，避免失败循环刷下载队列。

5. **前端入口与返回信息对齐终态**
   - 涉及文件：`frontend/src/composables/useSubs.js`、`views/SubsView.vue`、`components/subs/SubsManageSheet.vue`、`api.js`、`api/compat.py:2533-2571、2803-2842`。
   - 改法：`/subs` 批量计算一次下载状态与已入库状态（修复 N+1，见下），返回每个订阅的 `downloaded`、`in_library`、`dl_state`；新增订阅后先不无条件自动检查，或检查返回 `skipped` 时提示「已下载/已入库，无需检查」而不是弹新资源；`checkAll` 展示跳过数量；订阅卡片/管理面板增加「已入库」状态与分组（可只展示，不改变 `downloaded=true` 保留订阅的策略）。
   - 预期效果：用户添加已下载或已入库番号时不会再无谓触发搜索，界面能明确解释为什么停止检查。
   - 风险：前端改动涉及订阅页分组与文案（需按仓库规则同步更新文案及断言文案的测试）；接口字段为新增，旧前端需兼容缺省值。

### 建议修（体验/健壮性）

6. **拆细锁粒度，消除手动与定时互斥**：`sub_scheduler.py:159-232、599-647` 把全局锁缩到状态读写区，网络搜索放在锁外；增加按订阅 ID 的 singleflight 锁，防止同一订阅手动与定时并发重复搜索，不同订阅可并行或分批执行；`maxPerDay` 计数更新仍需短锁/原子操作。风险是 SQLite 连接与 `PushQueue` 的并发语义需确认，建议先加单测覆盖双线程场景。
7. **失败重试退避与调度公平**：为失败订阅记录 `last_attempt`/`last_error`（可放 `payload_json` 或新增列），失败后按指数退避（如 10 分钟起，上限 6 小时）更新排序；`touch_sub` 不吞异常，失败要返回错误并让本轮计入 `errors`；间隔跳过与终态跳过在切片前处理，避免占满 `max_per_round`。预期站点挂掉时不再连打同一批订阅，其他订阅能获得检查机会。
8. **统一种子标识与快照清理**：`payload.ids` 改为 `site_id:torrent_id`（或新增 `seen` 集合），读取旧裸 ID 时做一次兼容迁移；对 `payload.ids` 增加上限或改为独立去重表，限制 `payload_json` 体积；`MAX_SNAPSHOT=50` 与 ids 分开管理。风险是历史数据迁移需要幂等处理，避免升级后第一轮把所有旧种当新命中。
9. **补齐检查接口返回字段与失败可视化**：`/subs/check` 返回 `skipped`（含 reason）、`auto_queued`、`error`；`/subs/status` 继续保留 `last_result`，前端检查条展示本轮命中/新资源/跳过/自动入队数量，而不是只显示「新资源」toast。
10. **校准 `initialized` 与首轮语义**：移除死字段或明确写入时机，用显式 `first_check_done` 区分「从未检查」「首轮为空」「首轮有结果但不报新」；补充 `check_count=0`、空结果首轮、`touch_sub` 写入失败等测试，避免未来调整首轮逻辑时回归。
11. **新增订阅避免多余检查请求**：`useSubs.js:312-341` 在添加成功后读取 `/subs/add` 返回的 `downloaded`/`in_library` 状态，已终态则不入 `enqueueAutoCheck`，仅提示状态；后端 `/subs/add` 也可返回终态摘要，减少一次无效搜索。
12. **清理自动入队 token 与订阅删除联动**：`api/compat.py:2770-2783` 的 `/subs/del` 与批量删除同步删除 `sub_auto_queued[sid]`；`/subs/auto` 关闭自动检查时是否保留 token 需明确（建议保留，重新开启可续用；删除时必清）。

### 可选（清理/长期优化）

13. **入库状态事件化**：`library_link` 的目录扫描目前由前端请求触发，可在归档完成后增量更新 folder 索引，或增加低频后台刷新（例如每天一次）处理文件被移走、归档目录变化，降低调度器对缓存的依赖。
14. **qB 孤立种子识别**：`downloaded` 只看 `downloads` 台账，用户在 qB 手动添加的种子不会进入订阅判定；可作为后续增强，通过 qB hash/名称与番号归一化匹配，或明确不处理并在文档说明。
15. **下载记录关联订阅**：`downloads` 表可增加 `sub_id`（source='sub' 时写入），替代按番号全表匹配，解决同番号多版本、后缀和跨站点去重边界；短期可先用归一化 key 兜底。
16. **订阅页新命中已读回写**：`new_count` 目前只在下一轮检查时重置，用户查看后仍显示新标记；可在前端打开卡片后调用轻量接口清零，或由后端在列表返回时标记最近查看时间（需评估是否改变现有 `new_count` 语义）。
17. **文档同步**：更新两份订阅规则设计文档与技能参考中的实现状态（`trigger`/`minIntervalMin`/`maxPerDay` 已消费，新增终态跳过说明），避免后续维护继续沿用「不做本地存在检查」的旧结论。

## 五、验证方案

### 单元测试要点

- 在 `tests/python/test_sub_auto_download.py` 现有用例基础上新增：
  - `downloads` 中对应番号为 `completed`：`check_once` 不调用搜索（断言搜索次数为 0），该订阅不占 `max_per_round`，`sub` 记录保留，`auto_check` 不变。
  - `media_item` 中 `in_library=1` 但无 `downloads` 记录：`check_sub` 返回 `skipped/reason='in_library'`，不调用搜索；`in_library=0` 时正常检查。
  - `downloads.state` 为 `downloading/paused/queued/pushing`：不搜、不自动入队、不报新；`failed/error/cancelled/deleted` 且未入库：允许重新检查与自动选种（按方案 4 的策略断言）。
  - 已下载/已入库订阅出现新 `torrent_id`：`new=[]`、`new_count=0`，快照/ids 仍记录该 ID，下一轮不会重复判新；`first=True` 首轮仍返回空 `new`。
  - 归档回写：模拟 `scrape_monitor` 成功调用 `mark_archived` 后 `media_item.in_library=1`、不覆盖 `manual=1`；文件删除/手动 `unlink` 后状态按约定回收。
  - 自动选种：已入库不 enqueue；`failed` 且冷却/额度允许时可重试；删除订阅后 `sub_auto_queued` 不再保留该 sid；`maxPerDay` 仍生效。
- 在 `tests/python/test_library_link.py` 增加 `get_cached_status`/`mark_archived` 读写与 `manual=1` 保护测试；在 `tests/python/test_api_integrations.py`、`test_integrations.py` 增加 `/subs` 返回 `in_library`、`/subs/check` 返回 `skipped`/`auto_queued`、`/subs/del` 清理 token 的断言。
- 并发与故障测试：用阻塞的 FakeSearcher 验证定时 `check_once` 进行中手动 `check_sub` 不被长阻塞（按方案 6 实施后）；同一订阅并发手动/定时只产生一次搜索与一次入队；搜索抛异常后失败退避排序不占满后续名额；`touch_sub` 抛异常时不丢失错误记录并避免下一轮重复提示（方案 7）。
- 前端行为测试（如现有前端测试体系可用）：新增订阅已终态时不触发 `checkSub`；已完成/已入库分组与文案；检查结果 toast 区分新资源与跳过。

### 真机端到端步骤（复用 subscription-chain-test.md）

1. 按 `~/Magpie/config/magpie/library/skills/teaching-release/references/subscription-chain-test.md` 准备一台可观测 PT 搜索请求日志的真机环境，确认规则 schema 2、订阅调度 `enabled=true`、`interval` 调短用于验证。
2. **已下载场景**：订阅一个番号 → 首次检查确认 `first=true`、`new_count=0` 且 `downloaded=true` 后订阅仍保留 → 待 `downloads.state='completed'`（或手动触发完成同步）→ 调 `/api/subs/status` 确认 `last_result`，再触发一次定时/手动检查，确认搜索日志不再请求；检查全部接口返回跳过数与原因，订阅未被删除。
3. **已入库场景**：完成下载并等待 `scrape_monitor` 归档成功 → 确认 `scrape_state.json` 为 done、归档目录存在文件、`media_item` 已写入 `in_library=1` → 在不开前端页面的前提下等待下一轮调度，确认不搜、不报新、不自动入队；打开订阅页确认卡片显示已入库。
4. **新种子不重复提示**：对已下载/已入库订阅人为制造新种子（换站点或新 torrent_id，可用测试站/桩数据）→ 触发检查确认 `new_count=0`、不弹提示、不自动入队；查看 `payload_json` 确认新 ID 已写入基线，下一轮仍为 0。
5. **删除与恢复边界**：删除下载任务（`deleted`）但保留归档文件 → 确认订阅仍因 `in_library=true` 跳过；删除归档文件并触发入库刷新 → 确认 `in_library=false` 后订阅恢复检查；清理 `downloads` 行后确认自动选种不再对已入库番号重复入队。再测试 `failed` 任务在冷却后可重试、且 `maxPerDay` 不被突破。
6. **并发与站点异常**：长时间定时检查进行中点击单个订阅「立即检查」，确认接口及时返回不等待整轮锁；断开 PT 站点后连续两轮检查，确认失败订阅退避、后续订阅仍按轮次获得检查机会、日志中有明确错误且不吞异常。
7. **回归既有链路**：按 subscription-chain-test.md 复跑首轮不报新、trigger=notify 改 auto 后的回填选种、自动入队去重（`already_auto_queued`/`already_completed`）、`maxPerDay` 限额，确保优化未破坏原设计行为。

### 交付核验

- 改完代码后执行 `python3 scripts/gen_runtime_manifest.py --app teaching --check` 与相关 Python 测试；前端改动执行构建检查（本次审查阶段未执行任何命令、未改动源码，仅生成本文档）。
