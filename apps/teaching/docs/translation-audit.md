# 标题翻译全链路审查与节省额度方案

审查日期：2026-12-21
范围：`apps/teaching/fnos/app/server/backend/services/title_translate.py`、`api/compat.py`、`services/scrape.py`（翻译联动）、`frontend/src/composables/posterTitle.js`、`settings/TranslatePanel.vue`、`components/DetailSheet.vue`、`components/PosterCard.vue`、`views/SubsView.vue`、`views/DownloadsView.vue`、`views/ActorsView.vue`、`views/PtSquareView.vue`、`api.js`、`tests/python/test_title_translate_providers.py`、`tests/python/test_scrape_naming_translate.py`。

## 一、链路现状

### 1. 后端 → API → 前端的调用与额度流转

| 环节 | 位置 | 现状 |
|---|---|---|
| 配置 | `title_translate.py:70-81, 127-169` | `settings.translate`：`enabled/provider/mymemory_emails/mymemory_email/...`，邮箱归一化去重、最多 20 个、保持顺序 |
| 用量存储 | `title_translate.py:276-333` | `settings.translate_usage` = `{day, chars, buckets:{邮箱小写或 "": 已用字符数}}`，旧格式 `{day,chars}` 读时归到第一个邮箱 |
| 额度上限 | `title_translate.py:278-280, 336-339` | 匿名 5000；每个邮箱 50000；多邮箱总上限 `50000 * n` |
| 选邮箱 | `title_translate.py:364-373` | `_pick_email` 按填写顺序返回第一个 `buckets[email] < 50000` 的邮箱；没配邮箱返回 `""`（匿名）；全满返回 `None` |
| 记账 | `title_translate.py:376-388` | `_record_usage` 只在 `_mymemory_chunk` 拿到非空译文后调用，按 `len(chunk)` 加到实际邮箱桶（`title_translate.py:546`） |
| 标记满额 | `title_translate.py:391-400` | 站点报额度耗尽时把该邮箱桶直接写成 `50000`（匿名 `5000`）并落盘 |
| 翻译主入口 | `title_translate.py:661-696` | `translate_title`：非日文/中文直接返回、查缓存（`use_cache`）、`_dispatch`、成功写缓存 |
| 缓存 | `title_translate.py:228-267` | `translate` 表，`cache_key = sha1(PROMPT_VER|model|source)`；`model` 对 MyMemory 恒为 `mymemory` |
| MyMemory 请求 | `title_translate.py:512-575` | `_mymemory` 按 450 字 `_chunks` 切段；`_mymemory_chunk_any` 选邮箱并在额度错误时 `_mark_exhausted` 换下一个；`_mymemory_chunk` 发 GET `q/langpair=ja|zh-CN/de`，成功才记账 |
| API | `compat.py:3418-3437, 3440-3494` | `_translate_public` 返回配置 + `usage_info(cfg)`；`/translate/title` 用 `not no_cache` 控制是否绕过缓存 |
| 前端配置/额度 | `TranslatePanel.vue:45-55, 283-301` | 顶层显示 `今日已翻译 {{usage.chars}} 字 / 免费额度 {{usage.limit}} 字` + `usagePct`；下面每邮箱显示 `chars / limit` + `itemPct` |
| 海报列表翻译 | `posterTitle.js:14-52, 106-152` | `zhCache` 持久化 localStorage `teaching.posterZh.v1`（上限 4000 条）；`hasKana` 只认假名区间；`ensurePosterTitles` 2 路并发，`seen` 同步去重 |
| 海报调用点 | `PosterCard.vue:95, 109-115`；`PtSquareView.vue:519, 630`；`SubsView.vue:153`；`DownloadsView.vue:68`；`ActorsView.vue:90` | 卡片自身 watch 调一次，页面列表 watch 又整体调一次；`seen` 去重 |
| 详情翻译 | `DetailSheet.vue:171-182, 236-278, 1315-1330` | `sourceTitle` 优先带假名的候选；`canTranslate` 用 `[぀-ヿ一-鿿]`；自动翻译前检查 `cfg.enabled`；重译按钮传 `no_cache=true` |
| 刮削翻译 | `scrape.py:1089-1134, 1354-1365` | `ready_info().ready` 后翻译标题（剥番号）与 >10 字简介，走 `translate_title` 缓存 |

关键点：**额度计数只发生在 MyMemory 成功拿到译文之后**（`title_translate.py:546`）；缓存命中（`681-685`）、纯英文跳过（`678-679`）、失败都不计字。但“标记满额”会把计数直接写成上限（`397`），这是后续显示失真的根源。

## 二、额度显示准确性

### A1. “标记满额”把桶内 chars 直接写成 50000，导致“今日已翻译”虚高
- 位置：`title_translate.py:391-400`（`_mark_exhausted` 中 `state["buckets"][key] = max(..., limit)`），汇总见 `342-361`，前端显示 `TranslatePanel.vue:285, 293`；单测 `test_title_translate_providers.py:264-265` 断言 `chars == 50000`。
- 现象：站点提前报额度用完（例如共享出口 IP 已耗尽、站点判定异常）时，本地实际只提交过少量字符，但设置页显示该邮箱 `50000 / 50000`，顶层“今日已翻译 50000 字”也是虚高；多邮箱总百分比同步被抬高。
- 是否准确：**不准确**。把“剩余可用额度为零”的事实混进了“已翻译字数”字段。
- 改法：桶结构拆成 `{used: 实际提交字符数, exhausted: true/false}`（兼容旧 `int` 桶读取时视为 `used`）。`usage_info` 继续用 `used` 汇总 `chars`，另返回 `remaining`/`exhausted` 与 `exhausted_count`；前端“今日已翻译”只展示 `used`，满额邮箱在行内显示“今日额度已用尽”，进度条按“已用尽”标 100% 即可，不改写数字。`limit` 口径保持不变。

### A2. 单个邮箱 chars 可超过 limit，显示 `50009 / 50000`
- 位置：`title_translate.py:376-385` 无条件累加；`_pick_email` 只判断 `< 50000` 就继续发整段（`371`），不检查剩余量；测试 `test_title_translate_providers.py:231-238` 已实际产生 `50009`。
- 现象：剩余 1 字时仍提交一个完整分段，桶值越过上限；设置页显示 `50009 / 50000`，总 `chars` 也可能大于总 `limit`；百分比虽被 `Math.min(100, ...)` 夹住（`TranslatePanel.vue:48, 54`），数字本身矛盾。
- 是否准确：**不准确（轻微）**。
- 改法：`usage_info` 输出 `chars` 为实际提交量不动，前端行内展示 `min(chars, limit)` 或显示“已用尽”；更根治的是把“已满判定”改为 `>= limit` 后允许最后一次超额只记到上限（或者把记录封顶 `min(used + n, limit)` 并同时保存 `over` 可选）。若改为封顶，需同步改 `test_title_translate_providers.py:238` 断言。

### A3. 未配置/已移除/测试用邮箱的桶从显示中消失
- 位置：`usage_info` 只遍历当前配置的 `emails`（`title_translate.py:347-361`）；`test_config` 会把未保存的 override 邮箱当真实邮箱记账（`title_translate.py:749-758` + `546` `_record_usage`）；匿名桶 `""` 只在没配邮箱时展示（`354-355`）。
- 现象：
  1. 用户先匿名翻译，再填邮箱，同一天的匿名用量从设置页消失，总 `limit` 从 5000 变成 50000，看起来像“用量被清零”；
  2. 设置页“测试翻译”每次点击都会真实消耗约 30 多字额度，并且如果填的是尚未保存的新邮箱，用量记进一个当前配置里不存在的桶，界面完全看不到；保存该邮箱后才突然出现；
  3. 删除某个邮箱后，其当天已用额度也从显示中消失；重新加回同一邮箱又会出现。
- 是否准确：**不准确（口径缺失）**。
- 改法：`usage_info` 按 `buckets` 中所有非零桶返回 `items`，配置外的桶标 `unconfigured: true`；或明确前端提示“仅统计当前配置邮箱”。`test_config` 改为走普通 `_dispatch` 但带 `record_usage=False` 标记（或记入独立测试桶且不参与生产显示），避免测试点击污染额度统计。若希望保留真实扣减，至少在测试后返回真实 usage 并提示“测试会消耗额度”。

### A4. 匿名与邮箱混用的 limit 口径
- 位置：`title_translate.py:336-339, 347-360, 364-373`。
- 现象：有邮箱时 `limit` 只算 `EMAIL_DAILY_LIMIT * len(emails)`，匿名桶不参与显示也不参与 `_pick_email`；邮箱全部用尽时也不会落到匿名 5000 额度（`_mymemory_chunk_any:554-556` 直接 `_ALL_QUOTA_ERR`）。反过来若曾经匿名用过，匿名用量被忽略。
- 是否准确：**口径基本自洽但不完整**——不是数值算错，而是“匿名额度在有邮箱时不可见、不可用”，用户会误以为还有 5000 兜底。
- 改法：明确产品口径二选一：① 有邮箱时只展示邮箱额度，并在文案说明“匿名额度仅在未配置邮箱时使用”；② 把匿名桶作为最后一个兜底桶纳入 `items`，`_pick_email` 在邮箱全满后返回匿名可用标记，`limit` 加 5000。推荐 ①（避免多账号合规风险），但必须让文案与 `ready_info` 一致。

### A5. 跨天重置按服务器本地时区，和 MyMemory 重置时点可能错位
- 位置：`title_translate.py:285-286`（`time.strftime("%Y-%m-%d")` 本地时间），`302-303` 按 `day` 丢弃旧桶，`_mark_exhausted` 把满额状态也按本地 day 落盘。
- 现象：若 MyMemory 的日额度按 UTC 或其他时区重置，而 NAS 本地时区是 UTC+8，则：
  - 本地 00:00 已清零显示 0 字、重新放行请求，但服务端可能仍处于上一额度日，请求被拒并再次标满；
  - 更糟的是若服务端在新重置点已恢复，而本地昨天的“满额”记录在本地新一天之前（或跨时区换算后）仍可能挡住邮箱，出现“服务端有额度、本地显示已用完/不请求”。
  - 当前代码没有任何“按服务端恢复提示校准”的逻辑，只能等本地零点。
- 是否准确：**存在时区错位风险**，无法保证与站点每日边界一致。
- 改法：统一用 UTC 计算 `day`（与 MyMemory 接口常见口径一致，实施前用真机响应或文档核对一次）；或保存 `day_utc` + 本地展示时换算；同时在收到服务端“NEXT AVAILABLE IN …”类提示时记录恢复时间，到点前本地不再盲目重试，到点后自动解除 `exhausted`（而不是等本地零点）。

### A6. 设置页 usage 只在进入/保存/测试后刷新
- 位置：`TranslatePanel.vue:57, 88-110, 137, 227`。
- 现象：设置页打开期间在其它页面发生的翻译不会反映到已打开的设置页；`test()` 结束后会异步刷新一次（`227`），保存/加载时刷新。一般用户在设置页停留期间不会同时翻海报，影响小。
- 是否准确：**静态准确、实时性一般**。
- 改法：可接受；若要改善，可在面板重新激活（`onActivated`/`visibilitychange`）时刷新 `/translate`，或在设置页打开时轮询一次即可，不建议高频轮询。

## 三、额度判断准确性

### B1. `_pick_email` / 用量读改写无并发保护，可能少记额度
- 位置：`title_translate.py:293-333, 364-388, 550-564`；触发并发的前端路径：`posterTitle.js:151` 2 路 worker、多个页面 watch（`PtSquareView.vue:630` 等）、`DetailSheet.vue:249` 自动翻译、刮削线程 `scrape.py:1121`、多标签页/多设备共用同一后端。
- 现象：`_usage_state` 读库 → 加数 → `_save_usage` 写库，全程无锁/无事务；并行请求会互相覆盖桶值，导致本地已用字符被低估。低估后 `_pick_email` 以为还有额度继续发请求，直到服务端返回额度错误；同时后端没有任何限流，多个并发请求本身也可能触发 429。
- 是否准确：**不准确**（并发下漏记，且可能放大为误判满额，见 B2）。
- 改法：在 `title_translate` 模块级加 `threading.Lock` 包住“读状态 → 选邮箱/预扣 → 写状态”的完整流程；更简单是每次 `_record_usage` 用单条 SQL 原子更新 JSON 不易维护，模块锁在单进程 FastAPI 内足够（注意 asyncio.to_thread 多线程）。并加并发单测（`concurrent.futures.ThreadPoolExecutor` 并发 10 次记账，断言总字符数等于 10 次之和）。

### B2. `_mark_exhausted` 触发条件过宽且识别不全，可能误杀邮箱或错过切换
- 位置：`title_translate.py:521-524`（HTTP 429 直接映射 `_QUOTA_ERR`）、`536-542`（`responseDetails` 含 `quota`/`limit` 或译文含 `MYMEMORY WARNING` 即 `_QUOTA_ERR`）、`560-562`（标记并换邮箱）。
- 现象：
  1. **过宽**：任何 HTTP 429（多数是瞬时频率限制/代理限流）都被当成“今日额度用完”，`_mark_exhausted` 把邮箱直接标满，白白丢掉该邮箱当天剩余最多 5 万字；`responseDetails` 里出现 “rate limit” 也因含 `limit` 误判为额度耗尽；`MYMEMORY WARNING` 是前缀通配，Invalid email 等其它 warning 也会被当额度耗尽。
  2. **识别不全**：MyMemory 在 `responseStatus != 200` 时可能返回 `responseDetails: "MYMEMORY WARNING: YOU USED ALL AVAILABLE FREE TRANSLATIONS FOR TODAY..."`，文本里没有 `quota`/`limit` 字样，当前代码走到通用错误 `MyMemory 返回错误：...`，不会 `_mark_exhausted`、不会换下一个邮箱；后续同一批请求仍继续打同一个已满邮箱，反复失败。
  3. 只有 `responseStatus == "200"` 且警告放在 `translatedText` 的路径被单测覆盖（`test_title_translate_providers.py:147-156`）。
- 是否准确：**不准确**，两头都有问题。
- 改法：
  - 429 先区分：有 `Retry-After` 且响应体不含额度文案 → 返回瞬时错误（可重试一次/退避），不标满；只有响应体/头明确是每日额度才 `_mark_exhausted`。
  - 额度判定改成关键词组：`used all available free translations`、`quota`/`daily limit`/`next available in`，避免单个 `limit`；`MYMEMORY WARNING` 只作为辅助，需同时匹配额度类文案。
  - 对 `responseDetails` 同样做额度匹配，补单测覆盖“status != 200 + WARNING 文案”“429 瞬时限流不标满”。

### B3. 匿名额度耗尽永远不标记满额，导致反复请求
- 位置：`title_translate.py:550-564`，关键条件 `if err == _QUOTA_ERR and email:`（`560`）；匿名时 `_pick_email` 返回 `""`（`368`），条件为假，直接 `return "", err`；`_mark_exhausted` 里其实写了 `if key else ANON_DAILY_LIMIT`（`396`）但匿名分支不可达。
- 现象：不填邮箱时一旦服务端返回额度用完，本地桶不会记满（仍小于 5000），下一次 `_pick_email` 仍返回 `""` 继续发网络请求；`_ALL_QUOTA_ERR` 永远不会出现；设置页匿名条停在不足 100%，`ready_info` 仍显示就绪。
- 是否准确：**不准确**（完全不工作）。
- 改法：把判定条件改为不依赖真值，例如用 `email is not None` 区分“匿名邮箱 `""`”与“全满 `None`”，`if err == _QUOTA_ERR:` 时无论 `email` 是否为 `""` 都调用 `_mark_exhausted(cfg, email)` 并结束循环（匿名只有一个桶，不需要换下一个）；`_mymemory_chunk_any` 循环后返回 `_ALL_QUOTA_ERR` 或匿名专用错误文案。补匿名额度耗尽单测：首次报错后第二次调用不得再触发 `_open_url`，`usage_info` 显示 5000/5000。

### B4. 本地与服务端额度可能不一致（共享邮箱/多设备/状态丢失）
- 位置：`title_translate.py:293-333` 本地 settings 为唯一依据；`550-564` 只靠站点错误纠偏；`364-373` 本地满额后直接跳过，不再尝试。
- 现象：
  - 同一邮箱在其它设备/脚本用过，服务端实际已耗尽，本地显示还有大量剩余；若错误识别不全（B2），会持续打同一个邮箱。
  - 反之本地因误判（429、共享 IP 被站点提前判满、时区错位）标满后，即使服务端已恢复也不会再试，邮箱当天被“锁死”。
  - 匿名桶按 IP 计，同一出口 IP 的其他设备消耗本地完全不可见。
- 是否准确：**只能做到单向近似**（本地预判 + 服务端报错兜底），当前兜底还有缺陷。
- 改法：除修好 B2/B3 外，在桶里记录 `exhausted_at` + 服务端返回的 `next_available` 时间（若能解析），到点自动解除；为满额邮箱提供“立即重试/重置今日用量”入口（设置页按钮，属于用户显式操作）；每次额度错误只标当前邮箱，换下一个邮箱。

### B5. `ready_info` 把“已配置”当“今日可用”，与实际翻译不一致
- 位置：`title_translate.py:706-742`（mymemory `configured` 恒 True，完全没看 `_usage_state`）；消费方 `scrape.py:1107-1110`、`1357-1365`、`compat.py:3167`。
- 现象：所有邮箱都标满后 `ready_info` 仍返回 `ready=True, reason=""`，刮削设置页显示“已就绪”；刮削任务仍逐条调用 `translate_title`（每条内部虽然会被 `_pick_email` 挡住，但白跑函数、无法提前在结果里写 `translate_warning`）。同时 `scrape.py:1357-1364` 只在 `not ready` 时写 `translate_warning`，真正因额度失败时结果里没有任何提示，用户以为翻译从未触发。
- 是否准确：**不一致**：显示已就绪但翻译必失败；或反过来（有额度但配置缺失时已由 configured 正确拦住，这部分准确）。
- 改法：`ready_info` 在 mymemory 下计算“今日剩余”：`usage_info` 全部桶 `used >= limit`（且无匿名兜底）时返回 `ready=False`、`reason="今日免费额度已用完，明天自动恢复"`，并新增字段如 `available_today`/`remaining` 与 `ready` 区分；`scrape._translate` 返回失败原因或让调用方把 `translate_title` 的 `error` 写入 `translate_warning`（不要只依赖 `ready_info`）。注意单测 `ReadyInfoTests`（`test_scrape_naming_translate.py:499-536`）需同步更新。

### B6. `test_config` 绕过 enabled 与缓存、消耗真实额度
- 位置：`title_translate.py:745-772`；前端 `TranslatePanel.vue:205-229`。
- 现象：测试按钮直接 `_dispatch`，不走缓存、不检查 `enabled`，每次点击真实消耗约 30 多字符；使用未保存邮箱时把用量记到配置外桶（见 A3）；如果测试命中额度错误还可能对未保存邮箱执行 `_mark_exhausted`。虽然测试本身就是验证连通性，但“不缓存 + 可连点”会白耗额度。
- 是否准确：作为连通性测试可接受，但额度副作用处理不准确。
- 改法：测试固定样本文本可以写入短期缓存或在结果里提示“本次测试消耗约 N 字”；防连点（前端已有 `testing` 禁用）；测试期间的记账使用临时配置或明确不记入正式桶（或者记入但要在 usage 显示中可见）。不要对未保存的测试邮箱改正式“满额”状态。

### B7. `translate_title` 的“是否日文”判定过宽，中文也会送翻
- 位置：`title_translate.py:677-679`——只要含假名**或**任何 CJK（`\u4e00-\u9fff`）就放行；`DetailSheet.vue:182` 的 `canTranslate` 同样含 CJK，`sourceTitle`（`171-178`）在没有假名候选时会回退到任意非空候选（可能是中文标题/中文描述）；`scrape.py:1120-1129` 对标题和 >10 字简介没有任何假名判断。
- 现象：已经是中文的标题/简介会被送进 `langpair=ja|zh-CN`，消耗额度并可能被改成不通顺的结果；刮削源的简介常见已经是中文，每条都要付费。这与前端海报的 `hasKana` 规则（`posterTitle.js:48-52`）不一致。
- 是否准确：**不准确**（误翻，浪费额度）。
- 改法：在 `title_translate` 增加统一判定函数（仅假名或明确日文特征才送翻；纯 CJK 无假名视为中文直接返回原文并可选缓存“无需翻译”）；`DetailSheet.canTranslate` 改用同一假名判定，`sourceTitle` 只取含假名的候选；`scrape._translate` 在调用前判断 `raw_title`/`raw_desc` 含假名（且简介不是中文段落）才翻。保留用户手动点“译成中文”时的强制翻译开关，避免纯汉字日文标题被一刀切。

## 四、全链路节省额度方案

按“缓存层 / 判定层 / 调用层 / 请求层”分组，优先级在第五节。

### 1. 缓存层

**C1-1 统一原文归一化，让海报/详情/刮削共享同一缓存键**
- 改哪里：新增 `normalize_translate_source(text)`（放 `title_translate.py`，前端 `posterTitle.js` 同步同样规则或用后端返回规范化原文）；`translate_title` 查缓存/写缓存前调用。
- 改什么：去掉开头番号前缀（复用 `scrape._strip_code_prefix` 或等价逻辑）、去除 `【…】` 括号标记、压缩连续空白。当前 `posterTitleBase`（`posterTitle.js:106-119`）会剥番号和方括号、`DetailSheet.sourceTitle`（`DetailSheet.vue:171-178`）用原始标题、`scrape._translate`（`scrape.py:1112-1119`）只剥番号不剥括号，同一部片在三处得到三个不同 `source`，各自缓存键不同导致重复调 MyMemory。
- 预计省多少：每部看过详情或刮削过的片至少省一次标题翻译（约 20–40 字/次）；列表和详情都用的高频片更高，粗估可降标题类请求 20%–40%。
- 风险：归一化只动前缀/括注/空白，不动正文，碰撞风险低；但需确认剥番号逻辑不会把以字母数字开头的真正标题内容剥掉（沿用现有 `stripNumber` 的条件）。

**C1-2 详情页接入前端 zhCache，并写回**
- 改哪里：`DetailSheet.vue` 的 `sourceTitle`/`doTranslate`/`maybeAutoTranslate`，`posterTitle.js` 导出读写方法。
- 改什么：详情翻译前先用与列表相同的 `zhCache` 键查本地缓存；成功拿到译文后写回 `zhCache` 并 `persistZh()`，这样列表已翻过的片打开详情零请求（当前只靠后端缓存，但详情源文本不同，见 C1-1，两者叠加才彻底生效）；同时避免详情翻译结果不能复用到列表。
- 预计省多少：中等；配合 C1-1 后可以把同一片的重复 HTTP 和重复额度降为零。
- 风险：`zhCache` 目前限 4000 条、按插入顺序淘汰（`posterTitle.js:39-40`），更新已有键不会刷新顺序，建议改成按最近访问更新顺序避免误淘汰热条目；注意详情页有演员名保留格式逻辑（`formatTranslatedTitle`），缓存存纯译文（`zhText`）保持兼容。

**C1-3 分块翻译失败时复用已成功分段（分块级缓存）**
- 改哪里：`title_translate.py:567-575`（`_mymemory`）、`_mymemory_chunk`。
- 改什么：长简介被切成多段（`_chunks(text, 450)`，`570`），当前一段成功已经记账并消耗站点额度，但后续段失败时 `translate_title` 不写整条缓存，下次重试整段重新翻译、重复扣费。改为对每个 chunk 用 `cache_key(source=chunk, model)` 单独查/写缓存，或整条失败时保存已翻分段；下次优先拼装。
- 预计省多少：长描述/失败重试场景可观（一次 1000 字简介失败重试可省前面已翻的 2 段约 900 字）；短标题无影响。
- 风险：缓存表行数增加（每个长简介多几行），可接受；注意 `source` 与整条缓存键区分（可用前缀标记 chunk）。

**C1-4 失败短负缓存**
- 改哪里：`title_translate.py` 增加内存或 settings 级的短期失败表（按 source+model，TTL 如 5–10 分钟）。
- 改什么：网络异常/超时/临时限流失败后，短时间内同一原文不再重复打上游；额度耗尽由 `_mark_exhausted` 处理，不进入普通负缓存。
- 预计省多少：反复打开页面或列表重试时避免重复请求（尤其断网/代理故障时）。
- 风险：短暂故障恢复后最多延迟一个 TTL 才恢复翻译；TTL 不宜过长，且只在进程内存即可。

### 2. 判定层

**C2-1 后端统一“是否需要翻译”判定，堵住中文/纯汉字重复翻译**
- 改哪里：`title_translate.py:661-679`、`DetailSheet.vue:171-182`、`scrape.py:1120-1129`、`posterTitle.js:48-52`。
- 改什么：后端只要“不含假名”就不送 MyMemory（或至少不把纯 CJK 无假名当需要翻译，直接返回原文），除非显式 `force=True`（手动翻译按钮/详情点的按钮传 force）；`DetailSheet.canTranslate` 与 `sourceTitle` 对齐 `hasKana`；`scrape._translate` 标题和简介都先判断含假名，简介已经是中文（含 CJK 无假名）直接跳过。
- 预计省多少：所有中文源标题/中文简介/中文简介比例高的刮削源从“每条都扣费”降为 0；对以日文为主的库也能省掉误翻项，预计整体请求降 10%–30%，中文刮削源更高。
- 风险：极少数纯汉字日文标题不会自动翻（可保留手动“译成中文”按钮强制翻译）；简介中日混杂时只要有假名仍会翻，可接受。

**C2-2 已存在中文标题时不自动翻译**
- 改哪里：`DetailSheet.vue:236-253`（`maybeAutoTranslate`）、`posterTitleBase`（`posterTitle.js:106-119`）、`scrape.py:1089-1134`。
- 改什么：详情页的 `title` 计算（`155-163`）已经优先 `title_zh`，但 `maybeAutoTranslate` 只检查 `zhText`，只要 `sourceTitle` 含假名仍会自动请求，等于给已经有中文标题的片再花额度翻一次。自动翻译前检查 `detail.title_zh || seed.title_zh`（或计算后的 `title` 已含中文且非日文原文）则跳过；海报侧 `posterTitleBase` 先检查 `title_zh` 是否已是可用中文，避免有中文标题时还走描述/原文触发翻译。`scrape._translate` 优先用 movie 自带的 `title_zh`，没有才翻 `title`。
- 预计省多少：有 `title_zh` 的条目（媒体库/订阅/部分源）完全 0 请求；详情页是高频入口，收益明显。
- 风险：`title_zh` 可能为空/质量差（源数据偶发是日文），可加“已含假名则不视为中文”保护。

**C2-3 详情重译按钮避免误传 no_cache、增加冷却**
- 改哪里：`DetailSheet.vue:255-264, 1315-1324`、`api.js:430-431`。
- 改什么：`doTranslate(false)` 里 `noCache || !!zhText.value` 会在任何 `zhText` 已存在时强制绕过缓存；目前只在用户点重译按钮时发生，但应改成由按钮显式传 `true`（`no_cache` 仅由重译按钮决定），自动流程永不带 `no_cache`；并给重译按钮加短冷却（如 5–10 秒内忽略重复点击）或二次确认，防止连点反复扣额度。
- 预计省多少：小到中（按误触/连点频率），消除一个明确的无谓扣费路径。
- 风险：重译按钮语义不变（用户主动重译仍可绕过缓存），冷却可能让用户疑惑，可用 loading 态 + 文案提示。

**C2-4 `ready_info` 结合额度，避免全满后仍逐条尝试**
- 改哪里：`title_translate.py:706-742`；`scrape.py:1107-1110, 1357-1365`。
- 改什么：mymemory 当天所有邮箱（含匿名）都满时返回 `ready=False` + 原因；刮削翻译前直接跳过并写入 `translate_warning`；前端设置/刮削面板可见“今日额度已用完”。同时修 B3 匿名满额标记。
- 预计省多少：满额后不再对每条标题/简介执行无意义的内部调用与日志，刮削批量任务可省大量失败开销（不直接省额度，但避免 B2/B4 那种错误状态下的反复请求）。
- 风险：与 `ReadyInfoTests` 现有断言兼容（测试里没有用量时仍 ready）；需要明确 `enabled/configured/ready` 语义。

### 3. 调用层

**C3-1 海报列表按视口懒翻译，不整页预翻**
- 改哪里：`posterTitle.js:128-152`、`PosterCard.vue:109-115` 以及四个页面 watch（`PtSquareView.vue:630`、`SubsView.vue:153`、`DownloadsView.vue:68`、`ActorsView.vue:90`）。
- 改什么：当前列表加载后立即把整页 40–60 条日文标题全部入队翻译（2 路并发），用户可能只扫一眼或点开其中一条。复用 `PosterCard` 已有的 `useDetailPrefetch/prefetchEl`（`PosterCard.vue:86-89`）视口观察机制，只在卡片进入视口附近时才触发 `ensurePosterTitles`；页面级 watch 保留去重但不主动整批发请求；切页/切筛选取消未发请求的队列。
- 预计省多少：列表页首次打开通常只真正看 8–12 张卡，可省约 60%–80% 的海报标题翻译请求；是省额度最大的一项之一。
- 风险：滚动时逐步翻译，快速滑动时稍微看到原文；需要与 `zhCache` 持久化配合，滚动过的卡片已缓存；注意卡片复用/销毁时取消观察，避免泄漏。

**C3-2 `ensurePosterTitles` 先检查翻译开关与就绪状态，失败不永久标记 seen**
- 改哪里：`posterTitle.js:128-152`、`api.js`。
- 改什么：
  - 目前 `ensurePosterTitles` 不检查设置 `enabled`；关闭翻译时仍会为每个标题发一次后端请求，后端返回“翻译功能未开启”错误，而 `seen.add(base)` 已执行（`133`），本会话内之后开启翻译也不会再翻（只能刷新页面）。改为先读取/缓存 `/translate` 配置（类似 `DetailSheet.ensureTranslateCfg`），disabled 或额度全满时不入队。
  - 请求失败（网络异常/临时错误/额度错误）时把 `base` 从 `seen` 移除，或记录失败次数/时间做有限重试，不要永久卡死；同时可对失败结果做短暂（如 30 秒）退避。
  - 对同一 `base` 的并发调用用 in-flight Promise map 合并，避免 `seen` 之外的多组件同时触发。
- 预计省多少：关闭功能时从“每个标题一次 HTTP”降为 0；错误修复后不会因 seen 失效而重试风暴；中等收益。
- 风险：开关变化后需刷新配置（可在配置保存后重置缓存或监听设置事件）；失败重试要有次数上限防止持续打后端。

**C3-3 后端子进程内并发去重与限流**
- 改哪里：`title_translate.py:661-696`，可在 `translate_title` 入口增加按 `(normalized_source, model, use_cache)` 的 in-flight 字典（`threading.Lock` + `Event`/Future）。
- 改什么：同一原文同时被海报 2 路 worker、详情自动翻译、刮削任务请求时，只发一次上游请求，其余等待结果；配合 B1 的用量锁；串行/小并发节流 MyMemory 请求（例如同时最多 1–2 个在途），避免 429 触发误标满额（B2）。
- 预计省多少：并发重复请求直接归零；降低 429 误判导致的整邮箱额度损失。
- 风险：等待同一原文的请求需处理上游失败/超时返回同一错误；内存字典要在 finally 清理；不同进程（多实例）无法覆盖，单应用实例足够。

**C3-4 订阅/下载页已有媒体库中文标题时跳过翻译**
- 改哪里：`PosterCard.vue:95-115`、`SubsView.vue:153`、`DownloadsView.vue:68`。
- 改什么：`SubsView`/`DownloadsView` 给卡片传 `use-library-title=true`（`SubsView.vue:506`、`DownloadsView.vue:518`），但 `PosterCard` 的 `watch(() => props.movie)` 仍无差别调用 `ensurePosterTitles([m])`，并且 `ensurePosterTitles` 不感知 `useLibraryTitle`；即使卡片显示中文媒体库标题，也可能为它背后的日文原字段发翻译请求。改为在 `PosterCard` 拿到有效 `libraryTitleFor(number)` 时不入队，或让 `ensurePosterTitles` 接收已展示中文的标记跳过。
- 预计省多少：订阅/下载页大部分已入库条目省掉翻译请求，收益明显。
- 风险：媒体库中文标题为空时仍正常走翻译；无。

**C3-5 刮削简介翻译按需/限长**
- 改哪里：`scrape.py:1125-1129`、`title_translate.py` 调用处。
- 改什么：当前任何 `len(raw_desc) > 10` 的简介都整段送翻（可能几百上千字，0.5–2 万元/条额度消耗）；若模板/配置不需要简介译文或用户不关心长简介，可提供配置项“翻译简介”和长度上限（如只翻前 300–500 字）；至少先判断简介是否已含中文/假名（C2-1）再决定。批量刮削前可预估额度并在不足时降级为只翻标题。
- 预计省多少：简介翻译在刮削中通常占字数大头，截断/关闭可省 50% 以上字数；按需开启风险是 NFO plot 被截断。
- 风险：截断简介影响 NFO 完整度，默认值应保守或让用户选择。

### 4. 请求层

**C4-1 分块策略与请求参数**
- 改哪里：`title_translate.py:435-453, 512-516, 567-575`。
- 现状核对：MyMemory 单段 450 字、按标点优先断句（`_chunks`），短标题直接一段不切分，没有“短文本也切段”的浪费；GET 参数 `q`、`langpair=ja|zh-CN`、`de=email` 均正确（单测 `test_title_translate_providers.py:133-145` 验证），百度 `from=jp&to=zh` 与签名正确。**参数无需修改**。
- 可改点：
  1. 发送前对原文做轻量清洗（去首尾空白、连续空白折叠为单空格、去掉控制字符），减少按字符计费的冗余空白；清洗结果同时用于缓存键，和提高 C1-1 复用一起做。
  2. `_chunks` 只在句末标点且已积累至少 `limit // 2` 时切，若原文没有标点会硬切在 450 字处；这不会多扣总字符，但可能把一个词切开导致上下文变差；可优先在空格/标点处找最近断点（不增加字符数，只提升译文质量，避免翻错后用户重译再耗额度）。
  3. 长文本 GET 的 URL 较长（450 日文字符编码后可达数 KB），容易受代理/网关 URL 长度限制失败，改为 POST 表单提交更稳（MyMemory 支持 POST，需真机验证）；失败重试会重复消耗前序分段额度，与 C1-3 配合。
- 预计省多少：清洗空白省字取决于源数据（通常个位数百分比）；断词改善减少重译；POST 提升成功率减少失败重试。

**C4-2 不把“已经命中缓存的原文”计入任何前端请求预算**
- 改哪里：`posterTitle.js:128-135`。
- 改什么：`ensurePosterTitles` 已经用 `zhCache`/`seen` 跳过本地已有译文，但可进一步在入队前收到后端返回的已翻译集合（或批量接口返回 cached 标记），避免翻页回来重复发 `/translate/title` 请求；后端缓存命中虽不耗额度，但多请求增加延迟和日志。
- 预计省多少：不省额度，省请求数和延迟；低优先级。

## 五、优先级与验证

### P0（先修准确性与误判，直接防止额度被错误锁死或显示误导）
1. A1 + A3：桶结构拆 `used/exhausted`，`_mark_exhausted` 不再伪造 `chars=limit`；`usage_info` 统计口径修正并兼容旧数据。
2. B2 + B3：修匿名满额不可达、429 误标每日额度、`responseDetails` 额度文案识别遗漏。
3. B1：加用量读改写锁 + 并发单测。
4. B5/C2-4：`ready_info` 反映今日额度可用性，刮削失败写入原因。
5. A5：确认并统一每日重置时区，记录/解析服务端 next available。

### P1（省额度主战场）
1. C1-1 统一原文归一化（海报/详情/刮削共享缓存）。
2. C2-1 + C2-2：统一假名判定，跳过中文/已有 `title_zh` 的自动翻译。
3. C3-1 海报视口懒翻译。
4. C3-2 翻译关闭/未就绪不排队、失败不永久 `seen`、并发合并。
5. B7/C2-3：详情 `no_cache` 与重译冷却。

### P2（锦上添花）
1. C1-3 分块级缓存与失败复用、C1-4 负缓存。
2. C3-3 后端并发去重/节流；C3-4 订阅下载库标题跳过；C3-5 简介限长配置。
3. C4-1 空白清洗与分块断点优化、POST 化验证。
4. A6 设置页额度刷新时机。

### 验证方式（单测要点）
- **额度显示**：新增/修改 `tests/python/test_title_translate_providers.py`：
  - `_mark_exhausted` 后 `usage_info().items[0]["chars"]` 仍为实际提交字数，`exhausted=True`、`remaining=0`；同步替换原 `:238`、`:264-265` 的旧断言。
  - 匿名额度错误后 `usage_info` 无邮箱项显示 `chars/limit=5000`，再次调用不触发 `_open_url`。
  - 429 响应（无额度文案）不标满、不换邮箱；`responseStatus != 200` + `USED ALL AVAILABLE FREE TRANSLATIONS` 文案能标满并换下一个邮箱。
  - 并发 10 线程 `_record_usage` 总字符数等于求和（验证锁）。
  - 时区单测：mock `time`/UTC 日期与跨日重置逻辑。
- **缓存与判定**：验证同片三种输入（带番号详情标题、去番号海报标题、去番号去【】刮削标题）归一化后 `cache_key` 相同，只产生一次上游调用；纯中文/含中文无假名文本不触发 `_open_url`；有 `title_zh` 的详情不自动翻译；关闭 `enabled` 时 `ensurePosterTitles`/详情不请求。
- **分块与失败**：长文本第 2 段失败后重试，第 1 段命中 chunk 缓存不再请求；`test_scrape_naming_translate.py` 的 `ScrapeTranslateTests`/`ReadyInfoTests` 同步覆盖“额度全满 ready=False + reason”“中文简介跳过”。
- **真机核对**：
  1. 在设置页记录 `usage.chars`，执行一次已知长度的翻译，重新拉 `/api/translate`，对比 `usage.chars` 增量是否等于提交字符数（不再出现 `50000` 假值）；
  2. 多邮箱场景手动让第一个邮箱服务端报额度错误，确认设置页第一个邮箱显示“已用尽/实际已用”、第二个邮箱自动接手且未丢额度；
  3. 匿名模式耗尽后确认页面/接口显示 5000/5000 且不再发出上游请求；
  4. 关闭翻译开关后刷新列表页，确认无 `/api/translate/title` 请求；打开后翻页/刷新仅对未见过的日文标题请求，且视口外卡片不批量请求；
  5. 跨天（或修改本地时间模拟）核对设置页额度清零与站点恢复行为是否一致。
