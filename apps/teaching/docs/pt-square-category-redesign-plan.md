# 广场页（PT 广场）分类体系重设计方案

> 范围：只出方案文档与交互预览，不改源码、测试、构建产物、版本号与发布说明。  
> 工作目录：`apps/teaching`；本文所有 `文件:行号` 均相对于该目录。  
> 基线版本：`VERSION` = `1.3.2`。  
> 状态：第 1–7 节已完成（方案文档与预览自检结果均已落盘）。

## 实施状态（2026-12-26 核对）

**已落地。** 广场页现行实现为三行筛选「站点 / 分区 / 分类」；题材按 `title_keyword` 标题关键词检索，支持规范键 `role:158`、旧别名 `c2:158` 与唯一裸 id `158`。下文为原始设计方案，保留作历史依据。当前页面口径见 `docs/javdb-cli-features.md` 与 `README.md`。

## 目录

1. 现状盘点与问题清单
2. 分类模型设计
3. 交互与布局设计
4. 后端接口与契约
5. 前端复用与改动清单
6. 分阶段实施计划与验收标准
7. 交互 HTML 预览与自检

---

## 1. 现状盘点与问题清单

### 1.1 结论摘要

1. **发现页是「三行分类卡片 + 分类浮层」**：浏览方式、影片分区、主分类三行常驻卡片框内；主分类按钮点击后弹出跟随按钮定位的子分类浮层，选中内容直接回显在按钮上。
2. **广场页是「两行共用一个骨架」**：站点行 + 类型行，7 个互斥 tab 把「有码/无码」这个分区维度与「中字/4K/免费/AI破解」四个资源属性混在同一行，导致同类维度无法组合（例如「有码 + 中字」）。
3. **广场的题材筛选当前完全失效**：前端传快照裸 id（如 `158`），后端先用 `cN:id` 正则校验（裸 id 被拒），再用 `cN:id` 去匹配快照里的裸 `id`（必然找不到），两条路径都报错。本方案必须在后端修掉稳定键与名称解析，否则任何「主分类 + 子分类」设计都落不了地。
4. **广场没有使用 FilterBar 的「更多筛选」抽屉**：`FilterBar` 已具备 `show-more` / `#more` / 右下悬浮球能力，但广场未传 `show-more`、未提供 `#more` 插槽，所有筛选硬塞在两行里。
5. **广场已有吸顶、触屏 44px 命中区、题材浮层返回键等基础体验**；但分类浮层本身不存在，题材云 `TagFilter` 与发现页分类浮层是两套不同形态，且发现页 `cat-pop` 也缺少 Esc / 焦点管理。

### 1.2 发现页分类结构（参照基准）

| 项目 | 现状 | 证据 |
|---|---|---|
| 分类卡片容器 | `FilterBar` 加 `class="card cat-card"`，三行独占 | `frontend/src/views/DiscoverView.vue:1029-1039`；`frontend/src/styles/app.css:1824-1842`、`2203-2220` |
| 行 1 浏览方式 | `period-row`：最新/日榜/周榜/月榜 | `DiscoverView.vue:1040-1052`；`PERIODS` 见 `DiscoverView.vue:456-463` |
| 行 2 影片分区 | `zone-row`：有码/无码/欧美/FC2/动漫，默认有码 | `DiscoverView.vue:115-122`、`1053-1065`；`setKind` 见 `711-723` |
| 行 3 主分类 | `tagGroups` 来自标签快照分组，跳过「月份」；按钮点击 `openTagGroup(name, $event)` | `DiscoverView.vue:177-193`、`1106-1127` |
| 主分类分组来源 | `/api/tags` 返回固定快照标签；快照 10 组共 346 条（基本 8 / 年份 26 / 主題 60 / 角色 53 / 服裝 39 / 體型 20 / 行爲 40 / 玩法 37 / 類別 59 / 時長 4） | `fnos/app/server/backend/core/catalog_seed.json`（`data.categories`）；`fnos/app/server/backend/api/compat.py:2252-2259`；`fnos/app/server/backend/core/catalog.py:92-114`、`137-151` |
| 子分类浮层 | 点主分类后 `Teleport to="body"` 的 `cat-pop-mask` + `cat-pop`；含标题、清除、收起、子分类 chips | `DiscoverView.vue:1150-1182` |
| 浮层定位 | `openTagGroup` 按按钮 `getBoundingClientRect()` 计算 left/top/width；宽度 `min(420, vw-24)`，高度上限 `min(vh*0.6, 360)`；下方放不下改到按钮上方；左右钳制在 8px 边距内 | `DiscoverView.vue:196-218` |
| 选中回显 | `groupSelectedLabel(group)`：年份显示年、基本显示所选中文拼接、其它组显示本组已选最多 2 个名称 + `等N个`；按钮文案为 `回显 || 分组名` | `DiscoverView.vue:222-236`、`1117` |
| 选择路由 | 基本组 → `main` 多选；年份 → `year` 单选可取消；内容组 → `tag` 多选 toggle；点选后关闭浮层 | `DiscoverView.vue:768-808`、`239-243`、`495-499` |
| 清除 | 浮层头部「清除」调用 `clearGroup(name)` 并收起 | `DiscoverView.vue:726-738`、`1157-1164` |
| 样式 | 浮层样式在 DiscoverView scoped（`1525-1589`）与全局 app.css（`2116-2153`）各有一份；≤480 有收紧规则 | `DiscoverView.vue:1525-1589`；`frontend/src/styles/app.css:2116-2153`、`2191-2201` |
| 登录门控 | 分区/标签有登录判定，但**不做置灰划线**，未登录点需登录项只弹提示 | `DiscoverView.vue:35-42`（`ANON_ZONES`、`lockedFilters`、`promptLogin`） |
| 访问节流 | 公告/标签走 `api.tags()` 一次性读取快照；标签分组在 `tagFilterRef.state.tags` 中维护 | `DiscoverView.vue:177-193`；`frontend/src/components/TagFilter.vue:37-62`、`139` |

### 1.3 广场页现状

| 项目 | 现状 | 证据 |
|---|---|---|
| 筛选骨架 | `FilterBar`，`tag-placement="bar"`、`type-row-full`，含刷新按钮 | `frontend/src/views/PtSquareView.vue:763-772` |
| 站点行 | `site-row`：`站点` 标签 + `全部` + 各站 chip；单选，点已选站点回到全部 | `PtSquareView.vue:632`、`677-682`、`773-795` |
| 类型行 | `type-row`：7 个互斥 tab（全部/有码/无码/中字/4K/免费/AI破解） | `PtSquareView.vue:205-213`、`797-810` |
| 类型 tab 逻辑 | `activeTab` 按 ai→cnsub→res4k→free→kind 优先级判断；切属性 tab 会把 `kind` 重置为 `all` 并清掉其它 flag | `PtSquareView.vue:216-222`、`446-462` |
| 题材入口 | `TagEntry` 在 FilterBar `#tag` 插槽；点击打开 `TagFilter` 题材云（全量标签弹窗） | `PtSquareView.vue:811-830`；`TagEntry.vue:1-43`；`TagFilter.vue:142-195` |
| 题材选择 | `@pick="(t) => switchTag(t.id)"` 传**裸 id**；选中后显示 `tag-head` 返回条，文案取 `tagFilterRef.state.tags` 对应名称 | `PtSquareView.vue:829`、`684-708`、`834-837` |
| 请求参数 | 两处（列表、静默状态刷新）都传 `tag: tagFilter.value` 裸 id；都固定传 `limit: PAGE_SIZE` | `PtSquareView.vue:282`、`288`、`362` |
| 缓存 | `CACHE_VER = 5`；`cacheKey()` 拼接 kind/keyword/ai/free/cnsub/4k/site/tag；缓存完整快照对象（含 items/page/hasMore/total/sites） | `PtSquareView.vue:44-50`、`189-203`、`314-324` |
| 吸顶 | 监听 `.app-main` 滚动，`resolveStuckState` 判定 `barStuck`；FilterBar 吸顶后压成单行横滑 | `PtSquareView.vue:82-159`；`FilterBar.vue:151-180`、`259-306` |
| 更多抽屉 | **未启用**：模板未传 `show-more` / `more-open` / `#more`；FilterBar 仅在 `showMore` 时渲染右下悬浮球与抽屉 | `PtSquareView.vue:763-819`；`FilterBar.vue:98-123` |
| 题材返回键 | `filterBack` 先清题材筛选、再关题材云；通过 `pushBackLayer/popBackLayer` 挂系统返回层 | `PtSquareView.vue:716-736` |
| 默认值 | `kind = 'all'`（发现页是 `censored`）；站点 `all` | `PtSquareView.vue:60`、`632`；`DiscoverView.vue:122` |
| 无登录门控 | 广场前端无 `promptLogin`，后端 `/api/pt-square` 无登录判定 | `PtSquareView.vue` 全文无相关调用；`compat.py:2360-2432` |

### 1.4 问题清单（按严重度）

1. **分类维度混杂、互斥逻辑破坏组合**（`PtSquareView.vue:205-222`、`446-462`）  
   7 个 tab 中，`all/censored/uncensored` 属于分区，`cnsub/res4k/free/ai` 属于资源属性。选「中字」时 `switchTab` 强制 `kind='all'`，无法筛「有码 + 中字」；反过来从「中字」切到「有码」会把中字清掉。且 `activeTab` 只能表达 7 选 1，无法表达多属性组合。
2. **题材筛选现状完全失效（前后端契约断裂）**  
   - 前端发出的值是快照裸 id（如 `158`、`p`）：`PtSquareView.vue:829` 传 `t.id`，`282/362` 以 `tag` 发给后端；快照 `tags[].id` 是裸 id（`catalog.py:108`），稳定键在 `key = category_id + ':' + id`（`catalog.py:109`）。
   - 后端格式校验要求 `([a-z]\d{1,2}):(\d{1,8})`（`javdb_web.py:1099-1102`），在 `compat.py:2398-2399` 直接返回 `题材标签格式不对（应形如 c2:158）`——`tag=158` 必败。
   - 传 `tag=c2:158` 时，`compat.py:2403-2410` 调用 `jc_t.tag_list()` 并拿 `x.get("id") == tag_id` 匹配 name。`JavDBClient.tag_list(refresh=False)` 默认返回 `catalog.account_catalog()`（`javdb.py:873-881`），快照里的 `id` 仍是裸数字 `158`（`catalog.py:108`），与 `c2:158` 永远不相等 → 返回 `题材标签不存在`（`compat.py:2412-2413`）。
   - 补充纠正：当前这行 `tag_list()` 走的是本地快照读取（`javdb.py:878-881`），并非每次都回源；但它在每个带 `tag` 的请求里重复解析快照，且一旦有人改成 `refresh=True` 就会打 CLI/网页（`javdb.py:883-922`），新方案必须改为本地缓存解析表，请求路径禁止调用 `tag_list(refresh)`。
   - 另外 `_parse_tag_id` 只接受数字 id（`javdb_web.py:1101`），快照里的時長 id 如 `lt-45`（`catalog_seed.json` duration 组）即使拼成 `c9:lt-45` 也过不了；新稳定键校验应允许字母、数字、下划线、连字符。
3. **没有「主分类 + 子分类」结构**  
   广场只有题材云的「全量标签弹窗」，没有发现页式的分组按钮/子分类浮层/选中回显；用户找「角色 → 女教师」需要在整个标签云里翻。
4. **缺少「更多筛选」归属**  
   低频率/多选资源属性没有合适位置；`FilterBar` 的 `show-more` 能力闲置。站点、分区、资源属性、题材全部挤在两行，移动端只能横向滚动找筛选。
5. **题材失效放大体验问题**  
   用户点题材后列表要么报错（`题材标签格式不对` / `题材标签不存在`），要么无法命中；空态仍写「暂无最新发布」，不能提示是筛选导致。
6. **缓存键缺少稳定题材键与 limit**  
   前端 `cacheKey()` 用裸 id 且依赖 `CACHE_VER=5`（`PtSquareView.vue:189-200`、`49`）；后端 `pt_square._cache_key` 只有 `page/kind/kw/flags/sites`（`pt_square.py:67-79`），当前靠「题材名拼进 `kw`」隐式进入缓存键（`compat.py:2414`），别名/同关键词无法区分；且前端固定传 `limit: PAGE_SIZE`（`PtSquareView.vue:288`），后端在 `_do_fetch` 里先按 limit 截断再 `_cache_set`（`pt_square.py:1323-1338`），但 limit 不在缓存键里，不同 limit 的调用会互相拿到截断后的缓存。后台刷新 kwargs 也漏传 `limit`（`pt_square.py:722-727`）。
7. **后端补页过滤有缺陷（实施时需一并修）**  
   `_backfill_filtered` 在筛选补页时只保留 `free` 组（`pt_square.py:1001-1003`），不适用于 `cnsub_only/res4k/ai_only` 组合；而 `backfill_pages=2` 对所有四个 flag 生效（`pt_square.py:730-738`）。资源多选上线后，中字/4K/AI 组合会出现「补页结果被 `free` 条件吃掉」的空结果。
8. **吸顶与返回键覆盖不全**  
   现有返回层只管题材云与题材筛选（`PtSquareView.vue:716-736`）；新增分类浮层、更多抽屉后若不同步挂层，系统返回会直接退出栏目。另发现页 `cat-pop` 目前只有遮罩点击关闭（`DiscoverView.vue:1152`），没有 Esc、焦点回收与焦点陷阱；共用组件时必须补齐。

### 1.5 第 1 节证据索引（供复核）

- 发现页：`frontend/src/views/DiscoverView.vue:115-122, 177-243, 456-463, 495-499, 726-738, 768-808, 1029-1128, 1150-1196, 1525-1589`；`frontend/src/styles/app.css:1823-1842, 2106-2171, 2191-2220`。
- 广场页：`frontend/src/views/PtSquareView.vue:49-60, 82-159, 189-222, 266-398, 446-462, 632-736, 763-837`。
- 共用组件：`frontend/src/components/FilterBar.vue:1-145, 184-306, 420-504, 608-644`；`TagEntry.vue:1-43`；`TagFilter.vue:37-138, 142-195`。
- 后端：`fnos/app/server/backend/api/compat.py:2252-2269, 2360-2432`；`fnos/app/server/backend/services/pt_square.py:67-79, 665-738, 832-906, 1001-1003, 1201-1230, 1323-1338`；`fnos/app/server/backend/clients/javdb.py:123-151, 873-881`；`javdb_web.py:1099-1102`；`core/catalog.py:92-151`；`core/filters.py:62-174`；`clients/browse.py:35-37, 61-101, 161-217, 267-370, 407-450`。

### 1.6 未决项

- 共享分类浮层是否在本轮顺手改造发现页：见第 5 节利弊评估与第 6 节分阶段建议（倾向分阶段，不阻塞广场）。
- `_backfill_filtered` 补页过滤缺陷建议与分类重做同轮修复；若产品要求最小改动，需接受「中字/4K/AI + 组合筛选时补页不足」的结果，需产品确认。
- 6 个题材关键词分组的真实命中率需在阶段一用现网抽测一次（例如女教師/人妻/制服/美少女已有旧注释佐证 `compat.py:2400-2402`，其余组仍需抽样）；零命中的组可隐藏按钮，不影响结构。

---

## 2. 分类模型设计

### 2.1 设计原则

1. **真实能力优先**：只把 PT 站真实可筛选的维度做成一级入口；PT 站没有的字段不伪装成「筛选」，不承诺源站能力。
2. **分区、资源、题材三层解耦**：分区只表达有码/无码；资源只表达四个可验证属性 flag；题材只表达标题关键词搜索（降级）。三者取交集，不再互斥。
3. **一一对照发现页**：三行结构为「站点（对应浏览方式）/ 分区 / 主分类」，低频属性收进「更多」抽屉的「资源」组，与发现页「资源」在 `#more` 中的位置一致。
4. **降级要说人话**：凡是靠标题关键词搜出来的分类，必须在浮层和已选筛选条上写清「按标题查找，结果可能不全」，不能写成「题材筛选」。
5. **兼容旧调用**：后端保留既有参数名与返回字段；`tag` 支持新稳定键与旧格式别名，错误文案明确可行动。

### 2.2 结构与发现页的逐行对照

| 发现页（`DiscoverView.vue`） | 广场新结构 | 落地方式 / 差异说明 | 证据 |
|---|---|---|---|
| 行 1 浏览方式（最新/日榜/周榜/月榜） | 行 1 站点（全部/馒头/Rousi…） | 广场没有榜单接口；站点是唯一的「浏览范围」维度。保持单选、点已选站点回全部，后端 `sites` 按站分页（不是本地筛） | `DiscoverView.vue:1040-1052`；`PtSquareView.vue:632, 677-682, 280` |
| 行 2 影片分区（有码/无码/欧美/FC2/动漫） | 行 2 分区（全部/有码/无码） | 只保留后端真实支持的三值。欧美/FC2/动漫不展示：后端 `kind` 仅接受 `all/censored/uncensored`；`_drop_western_gay` 无条件排除欧美/gay；Rousi 服务端无分区参数，本地补判 | `DiscoverView.vue:115-122, 1053-1065`；`pt_square.py:704-706, 832-834, 885-886, 1201-1206`；`browse.py:35-37, 190-193, 293-297, 448-449` |
| 行 3 主分类 10 组（基本/年份/主題/角色/服裝/體型/行爲/玩法/類別/時長） | 行 3 主分类 6 组（主題/角色/服裝/體型/行爲/玩法） | 仅展示可降级为标题关键词搜索的 6 个题材分组；基本组改造成「资源」进更多抽屉；年份/類別/時長不展示（见 2.4、2.5） | `DiscoverView.vue:178-193, 1106-1127`；见 2.4 逐组表 |
| 主分类浮层 `cat-pop`（跟随按钮、清除/收起、回显） | 同一交互（抽取为共享组件，见第 5 节） | 单选题材组；选中后按钮文案变为题材名 | `DiscoverView.vue:196-243, 1150-1182` |
| `#more` 抽屉（TOP250/我的片单/分类索引/排序/资源·有磁力/方向） | `#more` 抽屉（资源：中字/4K/免费/AI破解 + 清空筛选 + 说明） | 对应发现页把「资源」放更多抽屉的做法；广场无可用的排序/方向/榜单参数，不硬造 | `DiscoverView.vue:1066-1104`；`FilterBar.vue:98-123` |
| 标签云 `TagFilter`（按题材弹窗） | **移除** 广场的 `TagEntry + TagFilter` | 题材入口统一收敛到主分类 6 组，避免两套题材入口；发现页与搜索页继续使用 TagFilter | `PtSquareView.vue:811-830`；`TagFilter.vue:1-9` |

### 2.3 分区模型（真实落地）

| 新分区 chip | 参数 | 后端处理 | 数据口径 | 说明 |
|---|---|---|---|---|
| 全部（默认） | `kind=all` | M-Team 传全部分类；Rousi 不传 kind，本地不筛 | 各站成人区最新 | 保持广场当前默认 `all`（`PtSquareView.vue:60`），不改为发现页默认有码，避免改变既有进入体验 |
| 有码 | `kind=censored` | M-Team 传有码分类 `410/424/431/437`；Rousi 本地按 `parsed.is_uncensored` 排除无码 | 组内任一种子判为无码则整组排除；判不出的保留 | `browse.py:35-37, 190-193`；`pt_square.py:865-883`；`browse.py:384-404, 448-449` |
| 无码 | `kind=uncensored` | M-Team 传无码分类 `429/430/432/426`；Rousi 本地只留有码判定为无码的组 | 组内任一种子判为无码即保留整组 | 同上；判定与卡片「无码」标同源（`pt_square.py:852-874`） |

**不展示**：欧美 / FC2 / 动漫。原因：`pt_square.fetch` 将非法 kind 归到 `all`（`pt_square.py:704-706`），且欧美/gay 在所有筛选中被无条件剔除（`pt_square.py:885-886`、`1201-1206`）；展示「欧美」会得到永远为空或与语义相反的结果，属于虚假能力。用户提示：不出现这些按钮，无需说明；不在广场承诺此类分区。

### 2.4 主分类模型（逐组决定）

快照字段口径：`/api/tags` 每个标签有 `id`（裸 id）、`name`、`group`（中文组名）、`category_id`（快照分组 id）、`key`（`category_id:id`）、`param`、`value`、`need_login`（`catalog.py:107-110`）。发现页的 `c1…c9` 与 `category_id` 映射来自 `javdb.py:123-133` 与 `javdb_web.py:1105-1106`。

| 发现页分组 | category_id / cN | 条数 | 广场是否展示 | 位置 | 数据口径与交互 | 用户可见文案 |
|---|---|---|---|---|---|---|
| 基本 | `main`（无 cN） | 8 | **不原样展示**；重构为「资源」组 | 更多抽屉 → 资源 | 仅保留 4 个真实 flag，多选 AND；逐项映射见 2.5 | 抽屉标题 `更多筛选`；组名 `资源`；选项 `中字` `4K` `免费` `AI破解`；说明 `资源条件可以同时选择。` |
| 年份 | `year`（无 cN） | 26 | **不展示** | — | PT 浏览结果没有发行年份字段，只有上传时间 `created_date` 与标题；把 `2024` 当标题关键词搜出来的是标题含 `2024` 的资源，不是 2024 年作品，会误导 | 不在广场出现；搜索页/详情页按年份筛选不受影响 |
| 主題 | `subject` / `c1` | 60 | **展示** | 主分类按钮 → 子分类浮层 | 快照标签名 → 后端解析后拼入 `keyword`，走 PT 站标题搜索；单选，可清除 | 浮层标题 `主題 · 60 个题材`；说明 `PT 站没有题材分类，以下按标题关键词查找，结果可能不全，顺序也可能不是最新。`；已选筛选条 `题材：女教師` |
| 角色 | `role` / `c2` | 53 | **展示** | 同上 | 同上 | 同上，组名换为 `角色` |
| 服裝 | `cloth` / `c3` | 39 | **展示** | 同上 | 同上 | 同上，组名换为 `服裝` |
| 體型 | `body` / `c4` | 20 | **展示** | 同上 | 同上 | 同上，组名换为 `體型` |
| 行爲 | `behavior` / `c5` | 40 | **展示** | 同上 | 同上 | 同上，组名换为 `行爲` |
| 玩法 | `play_method` / `c6` | 37 | **展示** | 同上 | 同上 | 同上，组名换为 `玩法` |
| 類別 | `category` / `c7` | 59 | **不展示** | — | 多为站内功能/形态词（單體作品/VR/無碼流出/精選綜合…），标题关键词命中不稳定；其中可真实落地的两项已并入「资源」：`4K` → 资源-4K（`res4k`），`LTX破解` → 资源-AI破解（`ai_only`）。其余不承诺 | 不在广场作为分组出现；相关选项在更多抽屉的 `资源` 中 |
| 時長 | `duration` / `c9` | 4 | **不展示** | — | PT 浏览行没有时长字段，只有体积；`45-90分鍾` 这类区间词也不是标题关键词，搜出来基本为空；且快照 id 形如 `lt-45`，现有 `_parse_tag_id` 只认数字（`javdb_web.py:1101`） | 不在广场出现 |

**为什么题材只能降级为标题关键词**：PT 站（馒头/Rousi）没有题材字段；`compat.py:2400-2402` 的注释已写明用题材名去 PT 站搜标题；馒头把 `keyword` 放进请求体（`browse.py:97-100`），Rousi 把 `keyword` 放进查询参数（`browse.py:313-315`）。另外馒头在有关键词时会把排序自动切换为 `SEEDERS`（按做种数），不是「最新发布」（`browse.py:85-86`），所以浮层说明必须提示「顺序也可能不是最新」，避免用户误以为还是按时间倒序。

**多选/单选结论**：

- 资源组（更多抽屉内）：**多选**（中字、4K、免费、AI破解任意组合，后端 `filters.apply` 全部 AND，`core/filters.py:135-174`）。
- 题材组（子分类浮层内）：**单选**。全站同一时刻只保留 1 个题材标签。理由：PT 搜索只有一个 `keyword` 字符串；多个词拼进去会变成源站自己的分词/AND 语义，不可预测，且无法用一次请求表达 OR；同时避免为多标签发多次站请求触发限流。点击已选中的子分类 = 取消；点击同组另一个 = 替换；打开另一组并点选 = 全局替换（旧组按钮恢复组名）。UI 仍沿用发现页的「选中回显在按钮上」。
- 点击浮层「清除」：清空当前题材筛选、收起浮层、焦点回到主分类按钮。

### 2.5 「基本」8 个标签 → 资源 4 个 flag 映射

快照「基本」组 8 条标签（`catalog_seed.json` `main` 分类；`javdb.py:768` 也列出白名单 `p/z/k/m/c/s/i/v`）；现有可验证 flag 定义见 `core/filters.py:62-123`。

| 基本标签 id | 名称 | 广场处理 | 映射参数 | 用户可见文案 | 依据 |
|---|---|---|---|---|---|
| `p` | 可播放 | 不展示 | 无 | — | PT 返回的是种子资源；浏览行/筛选判定只有免费、字幕、4K、AI 破解，没有「可播放」字段（`filters.py:62-123`） |
| `z` | 中字可播放 | 并入「中字」 | `cnsub_only=1` | `中字` | 中字可真实判定（`filters.py:76-91`）；「可播放」在 PT 无意义 |
| `k` | LTX破解可播放 | 映射为「AI破解」 | `ai_only=1` | `AI破解` | AI 判定含 `ltx`/`ai破解`/`ai去码`（`filters.py:108-123`） |
| `m` | 可下載 | 不展示 | 无 | — | PT 浏览结果全是可下载种子，恒真，无筛选价值 |
| `c` | 含字幕 | 并入「中字」 | `cnsub_only=1` | `中字` | 同 `z`；与 `z` 合并成一个选项，避免两个同义按钮 |
| `s` | 單體影片 | 不展示 | 无 | — | PT 行无作品形态字段，`filters.py` 无此判定 |
| `i` | 含預覽圖 | 不展示 | 无 | — | PT 浏览输出不提供预览图标记 |
| `v` | 含預覽視頻 | 不展示 | 无 | — | 同上 |

资源组 4 个选项与旧 7 tab 的对应见 2.7；后端字段继续使用既有 `ai_only / free_only / cnsub_only / res4k`，不新增同义参数。

### 2.6 稳定键与标签解析口径（概要，接口细节见第 4 节）

- **稳定键统一用快照 `key` = `category_id:id`**（例如 `role:158`、`subject:23`），与 `/api/tags` 返回值一一对应；它来自 `catalog.py:109`，无需再额外维护映射表。
- **兼容 `cN:id`**（例如 `c2:158`）：通过 `category_id ↔ cN` 静态映射归一化为 `role:158`（`javdb.py:123-133`）：`subject↔c1`、`role↔c2`、`cloth↔c3`、`body↔c4`、`behavior↔c5`、`play_method↔c6`、`category↔c7`、`duration↔c9`。
- **兼容裸 id**（如 `158`）：仅在快照内唯一时解析为该标签；跨组重复或找不到给明确错误。用于过渡期旧前端与旧链接。
- **名称解析只用快照**：从 `catalog.account_catalog()` 构建一次 `key→{name,group,category_id,id}` 与 `id→[keys]` 查找表并缓存（快照文件 mtime/hash 变化才重建）；请求路径**不调用** `jc_t.tag_list()`，不回源、不打 CLI/网页。
- **词关键名**：后端把标签名拼进 `keyword`（`关键词 + 空格 + 标签名`，沿用 `compat.py:2414`）；响应返回 `tag`（规范键）、`tag_name`、`tag_mode: "title_keyword"`，供前端显示降级提示。
- **不支持的组**（`main`、`year`、`category`、`duration`）：若通过 `tag` 传入，返回 `该分类暂不支持广场筛选`。

### 2.7 原 7 个 tab → 新分类位迁移映射

| 原 tab | 原实现 | 新位置 | 新参数 | 组合行为 |
|---|---|---|---|---|
| 全部 | `kind=all`（`PtSquareView.vue:206`） | 分区 → 全部 | `kind=all` | 默认；可与资源/题材/站点叠加 |
| 有码 | `kind=censored`（`207`） | 分区 → 有码 | `kind=censored` | 可与资源/题材/站点叠加 |
| 无码 | `kind=uncensored`（`208`） | 分区 → 无码 | `kind=uncensored` | 可与资源/题材/站点叠加 |
| 中字 | `cnsub_only=1` 且 `kind=all`（`209`、`446-460`） | 更多抽屉 → 资源 → 中字 | `cnsub_only=1` | 与分区、其它资源、题材、站点 AND 叠加 |
| 4K | `res4k=1` 且 `kind=all`（`210`） | 更多抽屉 → 资源 → 4K | `res4k=1` | 同上 |
| 免费 | `free_only=1` 且 `kind=all`（`211`） | 更多抽屉 → 资源 → 免费 | `free_only=1` | 同上 |
| AI破解 | `ai_only=1` 且 `kind=all`（`212`） | 更多抽屉 → 资源 → AI破解 | `ai_only=1` | 同上 |
| —（新增） | — | 主分类 6 组（主題/角色/服裝/體型/行爲/玩法） | `tag=category_id:id` | 单选；与分区、资源、站点 AND 叠加；关键词降级 |
| —（新增） | — | 已选筛选摘要条（替代原 `tag-head`） | 无（展示状态） | 每个已选条件可单独移除，或一键清空全部 |

**不再承诺的能力（明确写死）**：

- 不提供欧美/FC2/动漫分区（后端强制排除欧美/gay，kind 无这些值）。
- 不提供年份/时长/作品形态（單體）/预览图/预览视频/可下载筛选。
- 不提供按题材元数据的精确筛选；题材组全部是「标题关键词查找」，结果可能不全、顺序可能按做种数。
- 不提供多个题材标签 OR 组合；同时只生效一个题材关键词。
- 不提供排序/方向切换（PT 浏览固定 `CREATED_DATE`，关键词搜索馒头会切 `SEEDERS`，后端无 sort 参数暴露）。
- 不提供数量保证（分页按源站每页 100 条 + 聚合 + 本地过滤 + 最多补 2 页，见第 4 节）。

### 2.8 第 2 节未决项

- 6 个题材分组是否全部上线需以阶段一真实站点抽测命中为准；推荐先全量按快照展示，若个别组抽样长期零命中，可只隐藏该按钮（不改变数据结构）。
- 若后续确需多题材组合，需要产品接受多请求并发与更高限流风险，另立方案；本方案不做。

---

## 3. 交互与布局设计

### 3.1 页面结构总览

广场页自上而下分五层，全部沿用现有 `FilterBar` 骨架与全站视觉令牌（`frontend/src/styles/app.css:1-40`、`1824-1842`）：

1. **筛选卡片（三行，对应发现页三行）**  
   - 行 1 `站点`：`全部` + 各可用站点（馒头、Rousi…）。单选；点已选站点回到 `全部`（保留 `PtSquareView.vue:677-682` 行为）。  
   - 行 2 `分区`：`全部`、`有码`、`无码`。单选且始终有一项选中；`全部` 即 `kind=all`。  
   - 行 3 `分类`：`主題`、`角色`、`服裝`、`體型`、`行爲`、`玩法` 六个主分类按钮。按钮右侧/文案区显示当前选中题材（未选显示组名）；点击打开子分类浮层。
2. **已选筛选摘要条（仅在有非默认条件时出现）**  
   替代原 `tag-head`（`PtSquareView.vue:834-837`），展示所有生效条件的可移除标签：`站点：馒头`、`分区：有码`、`资源：中字`、`资源：4K`、`题材：女教師（按标题查找）`，末尾 `清空全部`。每个标签带独立 `×`，移动端整条横向滚动。摘要条紧贴筛选卡片下方，随页面滚动，不吸顶。
3. **结果计数行**  
   左：`本页 N 条资源`（N 取实际渲染组数 `items.length`，不展示会被截断/非全局的 `total` 造「共」的假象）；筛选变化后通过 `role="status" aria-live="polite"` 播报。题材生效时其后追加普通字号提示按钮/文字：`题材按标题查找`（与浮层说明一致，不用小字脚注）。
4. **海报网格**  
   沿用 `.archive-grid`（`app.css:540-576`）；空态、加载态、错误态分情况展示（见 3.4）。
5. **更多筛选悬浮按钮 + 抽屉**  
   开启 `FilterBar` 的 `show-more`，使用其内置 `.more-fab` / `.more-fab-panel`（`FilterBar.vue:98-123`、`421-473`）。右下角固定，位于底部页签之上；有资源条件生效时高亮，并在角标显示已选资源数。抽屉内只放「资源」组（中字/4K/免费/AI破解，多选）与「清空全部」。站点、分区、主分类不在抽屉里重复出现。

**吸顶**：卡片沿用 `.filters` 吸顶与 `stuck` 单行横滑（`FilterBar.vue:151-180`、`259-306`；`PtSquareView.vue:82-159`）。吸顶后站点/分区/六个分类按钮压成单行横向滚动，刷新按钮保留在右侧固定位；已选摘要条与结果计数不吸顶。分类浮层在吸顶状态打开时仍以按钮**实时 `getBoundingClientRect()`** 锚定，层级高于吸顶卡片。

**底部页签与安全距**：全端固定底部 8 页签（`App.vue:414-425`；`app.css:1666-1691`）；移动端（≤767）图标在上、文字在下、8 项等分铺满（`app.css:2236-2274`）。主内容底部留白沿用 `app.css:1738-1740`（移动 `tabbar-h + safe-b + 8px`）、`1765-1768`（≥768 `+12px`）、`1781-1788`（≥1024 `+16px`）；更多抽屉面板底部 `calc(18px + safe-b)`（`FilterBar.vue:461-473`）；浮层底部上限预留 `tabbar-h + safe-b + 8px`。

### 3.2 主分类按钮与子分类浮层

**按钮**（六个主分类）：

- 结构：`<button type="button" class="chip cat-btn" aria-haspopup="dialog" aria-expanded="…" aria-controls="pt-cat-pop" aria-pressed="…">`。视觉 34px 高（沿用移动端 chip 规范 `FilterBar.vue:233-258`），指针粗粒度下用 `::after` 扩到 44px 命中区（`FilterBar.vue:562-579`）。
- 未选：文案为组名（如 `角色`）。已选：文案换成题材名（如 `女教師`），加 `title`/`aria-label` 完整说明 `角色：女教師（按标题查找）`，样式与发现页 `cat-btn on` 一致（`app.css` 的 `verd` 边框 + 高亮文字）。
- 展开态：有 `.open` 状态（与发现页 `openTagGroup === g` 同款判断，`DiscoverView.vue:1115-1120`），`aria-expanded="true"`。

**打开与切换**：

- 点击主分类按钮：若浮层已开且是同一组 → 收起；若未开或点的是另一组 → 打开/切换到该组，重新按当前按钮 rect 定位。打开不改变已选题材。
- 分类数据：页面挂载后懒加载一次 `api.tags()`（或首次打开时加载），结果缓存在 `PtSquareView`（或公共 composable）内；每组子分类来自快照 `group` 字段，按快照顺序渲染，不在每次打开时重新请求。加载中浮层内显示 `加载中…`；失败显示 `分类加载失败` + `重试` 按钮，不关闭浮层。
- 定位算法（在 `openTagGroup` 基础上增强）：
  1. `vw = window.innerWidth`、`vh = window.innerHeight`；`gutter = vw <= 480 ? 8 : 12`；`w = min(420, vw - 2 * gutter)`。
  2. `rect = btn.getBoundingClientRect()`；`left = clamp(rect.left, gutter, vw - w - gutter)`（窄屏不越出视口）。
  3. `bottomLimit = vh - (tabbarH + safeB + 8)`（所有宽度页签均固定底部，`app.css:1666-1673`）；`spaceBelow = bottomLimit - (rect.bottom + 6)`；`spaceAbove = rect.top - 6 - safeTopGutter`。
  4. 首选下方：`top = rect.bottom + 6`，`maxH = min(vh * 0.6, 360, max(200, spaceBelow))`；若 `spaceBelow < 220` 且 `spaceAbove > spaceBelow`，改为上方：`maxH = min(vh * 0.6, 360, max(200, spaceAbove))`，渲染后按实际高度 `top = max(topInset, rect.top - 6 - pop.offsetHeight)`。仍不够高时内部滚动，不盖住底部页签。
  5. 浮层通过 `Teleport to="body"` 挂载（避免被卡片/吸顶层叠上下文裁剪），遮罩透明全屏（`position: fixed; inset: 0`），点击遮罩空白处关闭。
- 滚动/窗口变化：页面滚动、`resize`、`orientationchange`、`visualViewport` resize 时收起浮层（避免锚点漂移）；横滑吸顶卡片同样触发关闭。stuck 状态下点开后的浮层不受卡片 `overflow-x: auto` 裁剪（Teleport 保证）。

**浮层内容与选择**：

- 头部：左 `角色 · 53 个题材`（组名 + 该组快照条数）；右 `清除`（本组有选中时可用；无选中隐藏或禁用）+ `收起`（关闭但不清除）。
- 说明行（正常字号 14px，非灰色脚注）：`PT 站没有题材分类，以下按标题关键词查找，结果可能不全，顺序也可能不是最新。`
- 子分类 chips：flex 换行，间距 6px；高 28px（≤480 视口）或 30px；`role` 不用 menu，采用普通按钮 + `aria-pressed="true"` 表示当前选中；粗指针设备用 `::after` 扩到 44px 命中。
- 点击未选子项：设为当前题材（保存规范键+名称+组名），立即关闭浮层，焦点回到触发按钮，按钮文案变题材名，列表回第 1 页、滚动到顶部、发起带 `tag` 的请求（`fresh=0`）。
- 点击已选子项：取消该题材（等同清除），关闭浮层，焦点回按钮。
- 点击 `清除`：清空题材，关闭浮层，焦点回按钮。
- 一组一个选中；打开另一组并点选时直接替换旧题材；旧组按钮恢复组名。
- 浮层内 `清除` 只清题材，不清站点/分区/资源；全局清空在摘要条与更多抽屉里。

**键盘、焦点、无障碍**：

- 打开：焦点移入浮层——优先已选子项，否则第一个子项；`Tab`/`Shift+Tab` 在浮层内循环（首尾哨兵，参考 `FilterBar.vue:32-62` 的 `focusableIn/first` 做法）；`Esc` 关闭浮层并把焦点还给触发按钮；`Enter/Space` 选中；可选 `←/→/↑/↓` 在同组 chips 间移动焦点，`Home/End` 首尾（没有实现时 Tab 也可达，不阻塞上线）。
- 关闭后焦点必须回到触发按钮（选择、清除、`Esc`、遮罩点击均如此）；`aria-expanded` 同步变 `false`。
- 焦点环用全局 `:focus-visible`（2px `verd`、offset 2px，`app.css:2156-2159`），不额外去掉 outline。
- 浮层 `role="dialog"`、`aria-modal="false"`、`aria-labelledby` 指向标题；说明行 `id` 供 `aria-describedby`。
- 动效：默认不加复杂动画；若保留 ≤120ms 透明度过渡，`prefers-reduced-motion: reduce` 下关闭（全局已有兜底 `app.css:2162-2171`，浮层自写样式也要遵守）。
- 播报：选择/清除后由筛选状态 `aria-live="polite"` 区域播报（如 `已选题材：女教師，按标题关键词查找`）。

**与站点/分区/资源的组合**：

- 状态唯一来源：`siteFilter`（单值）、`kind`（all/censored/uncensored）、四个布尔 flag、`activeTag`（规范键 + 名称 + 组名）。任何变更都会重置 `page=1`、清空当前列表与 `hasMore`，按新 `cacheKey()` 取缓存或请求。
- 站点为单选、分区为单选、题材为单选；资源为多选；四者取交集（后端 + 前端共同保证）。
- 站点选择切换时保留分区/资源/题材；题材选择时保留站点/分区/资源。
- 站点列表保持全量：后端按 `sites` 只返回匹配站点（`pt_square.py:1330`），前端沿用「选单站时不用响应覆盖站点列表」逻辑（`PtSquareView.vue:301-304`）；新实现里明确保存初始全量站点列表，避免后续站点行变空。
- 请求去抖：资源多选连续点击时 180ms 去抖合并（只发最后一次状态）；题材选择与分区/站点切换立即请求。切换筛选时的旧请求响应通过 `seq` 令牌丢弃（沿用 `PtSquareView.vue:264-290`）。

### 3.3 更多筛选抽屉（资源组）

- 入口：`<FilterBar show-more :more-open="moreOpen" @update:more-open="…">`；悬浮按钮沿用 FilterBar 的 `more-fab`（移动底部 `calc(tabbar-h + safe-b + 14px)`，桌面 48px、右 20px，`FilterBar.vue:421-441`、`608-633`）。存在资源筛选时按钮高亮并显示角标数字；`aria-label` 为 `更多筛选，已选 N 项` 或 `更多筛选`。
- 面板：沿用 FilterBar 的 `.more-fab-mask` + `.more-fab-panel`（移动底部面板，最大宽 640、最大高 72vh、底部安全距；桌面按现有断点变圆角/上移，`FilterBar.vue:452-473`、`505-524`、`608-633`）。头部 `更多筛选` + `完成`。
- 内容：
  1. 小标题 `资源`（普通字号加粗）。
  2. 四个多选 chip：`中字`（`cnsub_only`）、`4K`（`res4k`）、`免费`（`free_only`）、`AI破解`（`ai_only`），`aria-pressed`；触屏 44px 命中。
  3. 说明：`资源条件可以同时选择，并与站点、分区、题材一起生效。`
  4. 底部动作：`清空全部筛选`（无任何非默认条件时禁用）与 `完成`。
- 行为：切换资源 chip 立即生效（更新摘要条、计数与列表），面板保持打开，方便连续多选；`完成`、遮罩点击、`Esc`、系统返回都只关闭面板。抽屉内不放置排序/方向/分区/题材。
- 返回与 Esc 优先级（统一由 `PtSquareView` 管理）：  
  1. 子分类浮层打开 → `Esc`/系统返回关闭浮层并还原焦点；  
  2. 更多抽屉打开 → `Esc`/系统返回关闭抽屉（FilterBar 自身监听 `Esc`，`FilterBar.vue:41-46`；父组件通过 `moreOpen` watcher 维护返回层，避免两处同时处理）；  
  3. 有已选题材且无浮层/抽屉 → 系统返回清题材（延续 `PtSquareView.vue:716-736` 的 `filterBack`）；  
  4. 其余情况不拦截路由返回。  
  返回层只保留一个 `pushBackLayer` 句柄，任一覆盖层存在即压入，全部关闭后 `popBackLayer`；避免多个句柄叠加导致返回一次只关一层却需要多次返回。

### 3.4 列表状态、空态与错误态

| 状态 | 展示 | 文案（用户视角） |
|---|---|---|
| 首次加载 | 骨架/加载条（沿用现有 loading 区） | `正在加载…` |
| 加载更多 | 列表底部按钮禁用 + 文案 | `加载中…` |
| 空结果（无筛选） | 空态插画/文字 | `还没有可显示的资源` + `稍后重试` |
| 空结果（仅题材生效） | 空态 + 清除按钮 | 标题 `没有找到“女教師”相关资源`；正文 `PT 站按标题关键词查找，结果可能不全，可以换个题材或清除筛选再看看。`；按钮 `清除题材筛选` |
| 空结果（资源/分区组合） | 空态 + 清除按钮 | `当前筛选组合下本页没有资源`；正文 `可以去掉一个资源条件，或切换站点后再试。`；按钮 `清空筛选` |
| 请求失败（无旧数据） | 错误面板 + 重试 | 显示后端/网络错误文案 + `重试` |
| 请求失败（切换筛选后） | **不保留旧筛选的列表冒充新结果**：清空列表并显示错误 + `重试`；保留用户当前筛选状态 | `加载失败：…` + `重试` |
| 后端返回 `messages`（单站失败等） | 沿用现有提示条 | 原样展示 `messages` |
| 标签快照不可用 | 分类行显示一行说明 + 重试；站点/分区/资源仍可用 | `分类数据暂不可用，请稍后重试` + `重试` |

加载更多与翻页沿用现有逻辑（`pt_square.py` 分页字段 + 前端 `mergeSquareItems`）；筛选变化时滚动回列表顶部（保留现有行为）。刷新按钮（`reload`）只对当前完整筛选状态发 `fresh=1`，不改筛选、不清题材。

### 3.5 移动端与桌面端文字结构

**桌面端（≥1024，内容区居中，底部页签居中）**

```
┌ 筛选卡片 ────────────────────────────────────────────────┐
│ 站点   [全部] [馒头] [Rousi]                              │
│ 分区   [全部] [有码] [无码]                               │
│ 分类   [主題] [角色] [服裝] [體型] [行爲] [玩法]           │
└───────────────────────────────────────────────────────────┘
  [分区：有码 ×] [资源：中字 ×] [题材：女教師 ×]   清空全部
  本页 24 条资源 · 题材按标题查找
┌────────┐┌────────┐┌────────┐┌────────┐┌────────┐┌────────┐
│ 海报   ││ 海报   ││ 海报   ││ 海报   ││ 海报   ││ 海报   │
└────────┘└────────┘└────────┘└────────┘└────────┘└────────┘
                                               [更多筛选 ①]
└──────────────── 底部固定 8 页签（居中） ────────────────┘
```

**移动端（360–767，底部页签 8 项等分、图标上文字下）**

```
┌ 筛选卡片（贴边 12px，可吸顶） ───────────────┐
│ 站点  [全部] [馒头] [Rousi]  → 横滑           │
│ 分区  [全部] [有码] [无码]                    │
│ 分类  [主題] [角色] [服裝]                    │
│       [體型] [行爲] [玩法]                    │
└───────────────────────────────────────────────┘
  [分区：有码 ×] [题材：女教師 ×]   → 横滑
  本页 12 条资源 · 题材按标题查找
┌────────┐┌────────┐
│ 海报   ││ 海报   │
└────────┘└────────┘
                             [更多筛选 ①]
┌──────────────────────────────────────────────┐
│ 图标  图标  图标  图标  图标  图标  图标      │
│ 发现  广场  订阅  下载  片单  演员  设置      │
└──────────────────────────────────────────────┘
```

### 3.6 断点表现（360 / 480 / 640 / 768 / 1024 / 1280 / 1440 / 1920）

| 宽度 | 筛选卡片与行 | 分类浮层 | 海报网格 | 更多抽屉 / 页签 / 安全距 |
|---|---|---|---|---|
| 360（≤360） | 左右视口内边距 16px；卡片 padding 14px 12px（`app.css:2191-2201`）；站点/分区单行横滑；6 个分类两行换行（3+3）；摘要条单行横滑 | `gutter=8`，宽 `calc(100vw - 16px)` 且 ≤420；左右 8px；`maxH=min(60dvh, 360, 可用高度)`；内容区内部滚动；上下都不足时贴顶并限制高度 | `auto-fill minmax(104px,1fr)`、gap 14px 10px（`app.css:540-576`）→ 2 列 | 悬浮球 52px、右 12px、底 `tabbar-h+safe-b+14px`；底部面板 `padding-bottom: calc(18px + safe-b)`；底部 8 页签等分，每项约 51px，图标 22px（`app.css:2236-2274`）；主内容底距 `tabbar-h+safe-b+8px` |
| 480 | 同上；卡片内边距仍 14px 12px（≤480）；站点/分区可一行放下 | 宽 `min(420, 100vw-16)`；其余同 360 | 3 列（`auto-fill minmax(126px,1fr)`） | 同 360；页签 8 项等分 |
| 640 | 卡片 padding 18px 20px（`app.css:1824-1842`）；站点/分区单行；6 个分类一行放下或换 2 行 | 宽 420；`gutter=12`；上下翻转规则同 360 | 4 列 | 悬浮球 52px；仍为移动端页签布局（≤767 图标上文字下） |
| 768 | 断点：FilterBar 行内可换行；吸顶单行横滑；卡片 padding 18px 20px | 宽 420；`gutter=12`；`maxH=min(60dvh,360)`；下方空间够优先下方 | 固定 4 列（`repeat(4,minmax(0,1fr))`，`app.css:540-576`） | 悬浮球 48px、右 20px（`FilterBar.vue:608-633`）；页签切为 38px 高、水平居中排列（`app.css:1765-1779`）；主内容底距 `+12px` |
| 1024 | 主内容 `max-width: 1440px` 居中；卡片 6 个分类一行；三行均不换行 | 锚定在卡片内按钮下方，宽 420，左右钳制在 12px 视口边距 | `auto-fill minmax(146px,1fr)`、gap 14px 10px → 约 6 列 | 页签居中；主内容底距 `+16px`、顶距 `22px`（`app.css:1781-1788`）；悬浮球 48px |
| 1280 | 卡片占满内容宽；三行单行 | 同 1024；候选按钮位于左侧，浮层不与右侧悬浮球重叠优先 | 固定 6 列（`repeat(6,minmax(146px,1fr))`，`app.css:540-576`） | 同 1024 |
| 1440 | 内容宽最多 1440（含左右留白）；卡片 padding 18px 20px | 同 1280 | 6 列 | 同 1024 |
| 1920 | 主内容仍限宽 1440 居中，不随视口拉宽（`app.css:1781-1788`） | 同 1440，锚定按钮 | 6 列 | 底部页签只占居中区域（`app.css:1695-1728` 的 auto margin 居中）；悬浮球固定在视口右下 20px（按视口定位，不随主内容居中） |

### 3.7 第 3 节未决项

- 子分类浮层是否保留 `role="menu"` 语义：本方案定为 `role="dialog"` + `aria-pressed` 按钮（单选/多选都兼容、读屏更稳）；若统一组件要兼容发现页多选，建议两页都采用 dialog 语义（阶段二统一）。
- `←/→/↑/↓` 网格键导航为增强项，可与公共浮层组件一起做；Tab 顺序已满足无障碍基线。
- `_backfill_filtered` 修复影响「空结果」出现频率，需与阶段一后端修复同批上线，否则部分资源组合空态文案会过于频繁出现。

---

## 4. 后端接口与契约

### 4.1 现状接口

`GET /api/pt-square`（`fnos/app/server/backend/api/compat.py:2360-2432`）：

- 参数：`page`（int，默认 1）、`kind`（`all/censored/uncensored`）、`keyword`、`sites`（逗号分隔）、`fresh`（0/1）、`ai_only`、`free_only`、`cnsub_only`、`res4k`、`limit`（0=不截断）、`tag`。
- 现有 `tag` 缺陷：校验格式与名称匹配口径不一致（见 1.4 第 2 条），`tag` 未传入 `pt_square.fetch`，只把名称拼进 `keyword`（`compat.py:2414-2428`）。
- 响应字段：`items / sites / total / shown / page / has_more / messages / keyword`（`pt_square.py:1328-1337`），带 `tag` 时追加 `tag`（回显原输入）与 `tag_name`（`compat.py:2429-2431`）。

### 4.2 参数契约（保持旧参数向后兼容）

**请求参数**（参数名与类型不变，只修正 `tag` 语义、补齐响应字段）：

| 参数 | 取值 | 默认 | 语义 / 契约 |
|---|---|---|---|
| `page` | int ≥ 1 | 1 | 源站页序号，按页聚合 |
| `kind` | `all` / `censored` / `uncensored` | `all` | 分区；其他值仍归一化为 `all`（`pt_square.py:704-706`），不新增枚举 |
| `keyword` | string | `""` | 基础标题关键词；广场页面不使用，保留给旧调用方/搜索场景 |
| `sites` | 逗号分隔站点名 | `""` | 空=全部可用站 |
| `fresh` | 0/1 | 0 | 1 跳过缓存强制回源；只由刷新按钮显式触发 |
| `ai_only` `free_only` `cnsub_only` `res4k` | 0/1 | 0 | 资源四 flag，全部 AND（`filters.apply`，`core/filters.py:135-174`） |
| `limit` | int ≥ 0 | 0 | 截断前 `total` 为聚合组数；0 不截断 |
| `tag` | string | `""` | **新**：规范稳定键 `category_id:id`（如 `role:158`）；兼容旧 `cN:id`（如 `c2:158`）与快照内唯一的裸 id（如 `158`）。仅接受 6 个题材组：`subject/role/cloth/body/behavior/play_method` |

**响应字段**（旧字段全保留，新增 3 个）：

| 字段 | 变化 | 说明 |
|---|---|---|
| `items/sites/total/shown/page/has_more/messages/keyword` | 不变 | `keyword` 为实际生效关键词（基础关键词 + 题材名，空格连接）；`total` 为截断前聚合组数（非全站总数） |
| `tag` | 语义明确 | 返回**规范键**（如 `role:158`）；未传 `tag` 时不存在该字段（保持旧行为，不返回空值也可） |
| `tag_name` | 保留 | 快照标签名（如 `女教師`） |
| `tag_group` | 新增 | 中文组名（如 `角色`），用于摘要条/浮层回显 |
| `tag_mode` | 新增 | 固定 `"title_keyword"`，前端据此展示降级提示，不靠前端硬编码 |

### 4.3 标签稳定键与名称解析（规范化 + 错误文案）

**实现位置建议**：在 `fnos/app/server/backend/core/catalog.py` 增加只读解析函数（快照所属模块），`compat.api_pt_square` 调用；不改 `javdb_web._parse_tag_id` 的既有语义（它还有别的调用方），新逻辑独立：

```
TagLookup = {
  by_key: { "role:158": {key, id:"158", name:"女教師", group:"角色", category_id:"role"} },
  by_legacy: { "c2:158": "role:158", ... },       # cN -> category_id 静态映射
  by_raw_id: { "158": ["role:158", ...] },
}
```

- 数据来源：`catalog.account_catalog()`（`catalog.py:137-151`）；构建查找表并缓存（进程内 dict + 快照 mtime/size 校验，变化才重建）。**不调用 `jc_t.tag_list()`、不访问 CLI/网页**。
- 映射表：`c1↔subject`、`c2↔role`、`c3↔cloth`、`c4↔body`、`c5↔behavior`、`c6↔play_method`、`c7↔category`、`c9↔duration`（`javdb.py:123-133`、`javdb_web.py:1105-1106`）。`main/year` 无 cN 前缀，只支持规范键与裸 id。
- 规范键格式：`^[a-z_]{1,24}:[A-Za-z0-9_-]{1,24}$`（能覆盖 `lt-45` 这类带连字符的 id，修正旧 `_parse_tag_id` 只认数字的问题）。
- 解析顺序与错误：

| 输入 | 解析 | 结果 |
|---|---|---|
| 空/空格 | 不启用题材 | 正常请求 |
| `role:158` | 规范键在快照中 | 命中 → keyword 追加 `女教師`，响应 `tag="role:158"`, `tag_group="角色"`, `tag_mode="title_keyword"` |
| `c2:158` | cN 映射 + 在快照中 | 同上，规范键归一化为 `role:158` |
| `158` | 裸 id 仅在快照中唯一 | 同上；若命中多个组（重名 id）→ 错误 `题材标签不唯一，请使用带分组的键（如 role:158）` |
| 含非法字符或空组名（如 `c2:`、中文、空格） | 格式校验失败 | `题材标签格式不对（应形如 role:158）` |
| `role:999999` | 格式合法但快照无此键 | `题材标签不存在` |
| `year:2024` / `main:p` / `category:4k` / `duration:lt-45` | 命中快照但分组非 6 个题材组之一 | `该分类暂不支持广场筛选`（返回数据不含 items） |
| 快照缺失/损坏（`account_catalog` 返回 unavailable） | 无法构建查找表 | `题材分类暂不可用，请稍后重试` |

- 错误返回沿用 `fail(msg, data)` 包装，`data` 至少带 `items: []`、`tag`（原输入）——前端据此展示错误且不渲染旧数据。
- 关键词拼接：保留 `compat.py:2414` 的 `f"{base_keyword} {tag_name}".strip()`；不把规范键或 id 送进标题关键词。
- 登录门控不变：广场与题材解析都不要求登录（与当前 `/api/pt-square` 一致，`compat.py:2360-2432`）。

### 4.4 缓存键与前后端同步

**后端 `pt_square`**：

- `fetch(...)` 新增关键字参数 `tag_key: str = ""`（规范键，未选为空串），一路传给 `_cache_key`、`_refresh_async` kwargs、`_do_fetch`；`_do_fetch` 不需要关心 `tag_key` 本身，只把它放进缓存键/响应。
- `_cache_key(page, kind, kw, ai_only, free_only, cnsub_only, res4k, sites, tag_key="", limit=0)` 返回新版本命名空间键：  
  `pt2:{page}:{kind}:{kw}:{flags}:{','.join(sorted(sites or []))}:{tag_key or '-'}:{int(limit or 0)}`
  - 增加 `tag_key`：同名的不同组/别名不串缓存，显式表达题材维度，不依赖 `kw` 字符串偶然包含名称；
  - 增加 `limit`：修复当前「先截断再写缓存、不同 limit 共用键」的问题（`pt_square.py:1323-1338`）；
  - 前缀 `pt2:`：与旧缓存命名空间隔离，上线即冷启动一次（键结构已变，避免新旧格式碰撞）；旧条目随 TTL 自然过期。
- `_refresh_async` 的后台刷新 kwargs（`pt_square.py:722-727`）必须包含 `tag_key` 与 `limit`，否则后台刷新会用默认值把结果写回另一个键或写少/写多。
- 保持 `TTL = 180`、`STALE_TTL = 900`（`pt_square.py:51-56`）不变。
- 补页：`backfill_pages=2 if 任一资源 flag`（`pt_square.py:737`）保留；修复 `_backfill_filtered`：补页分组按与主页相同的完整条件链过滤（`_filter_groups` + kind + 去欧美/gay），删除只保留 `free` 的 `continue`（`pt_square.py:1001-1003`），否则 `cnsub_only/res4k/ai_only` 组合补页永远为空。

**前端 `PtSquareView.vue`**：

- `CACHE_VER` 从 `5` 升为 `6`（`PtSquareView.vue:49`），`cacheKey()`（`189-200`）中题材位由裸 id 改为规范键 `t:${activeTag.key}`（如 `t:role:158`）；其余位保持 `kind/keyword/ai/free/cnsub/4k/s:站点`。升级后旧 localStorage 缓存键失效，首次进页重新请求。
- 缓存快照增加 `tag: { key, name, group }`，读取缓存时校验 `cached.tag.key === 当前 activeTag.key`，不一致丢弃重取（防旧版本缓存串台）。
- `api.ptSquare`（`frontend/src/api.js:578-592`）传 `tag: activeTag?.key || ''`，参数名不变；响应读取新字段 `tag/tag_name/tag_group/tag_mode`，但前端展示名称以快照（或 `tag_name`）兜底，不依赖英文/繁体转换。
- 请求带 `limit: PAGE_SIZE` 保持不变；`viewKey` 继续用 `cacheKey()` 触发入场过渡。

**同步清单**：后端 `_cache_key`（`pt_square.py:67-79`）、`fetch` 签名（`665-688`）、`_refresh_async`（`121-138`、`722-727`）、`compat` 新参数解析（`2392-2431`）；前端 `CACHE_VER`、`cacheKey()`、`fetchPage` 两处请求（`275-289`、`357-377`）、`switchTag`/清除逻辑。任一处漏改都会导致筛选串数据或题材不生效，需在同一阶段落地。

### 4.5 分页、聚合、筛选口径

- 分页：按 `page` 请求各站源站列表，源站每页 100 条（`BROWSE_PAGE_SIZE`，`browse.py:34-40`）；跨站聚合后按番号合并组；`total` 是当前页截断前聚合组数，`shown` 是 `limit` 截断后组数，`has_more` 由源站是否还有下一页或截断产生（`pt_square.py:1323-1337`）。
- 素材口径：`_drop_western_gay` 对所有结果无条件生效（`pt_square.py:832-834, 885-886`）；`kind` 过滤与四个资源 flag 全部 AND（`core/filters.py:135-174`）；Rousi 分区由本地补判（`pt_square.py:1201-1206`），M-Team 走源站分类/标签（`browse.py:190-217`）。
- 题材：服务端标题关键词（`keyword` 进入各站查询），不是元数据过滤；有 `keyword` 时 M-Team 排序切到 `SEEDERS`（`browse.py:85-86`），所以条目顺序与无题材时不同。前端/接口文档都不得宣称「全部结果」或「按最新」。
- 空页：筛选后当前页可能为空但源站还有下一页；现有逻辑最多补 2 页（`pt_square.py:737`、`1246-1256`），修复后按真实 flag 条件补。补完仍空则正常返回空 `items` 与 `has_more`。
- 结果计数：前端展示 `items.length`（本页实际显示），不使用被 `limit` 截断前的 `total` 冒充全站总数；`has_more` 决定是否显示「加载更多」。

### 4.6 失败降级与错误处理

| 场景 | 后端行为 | 前端行为 |
|---|---|---|
| `tag` 非法/不存在/不支持 | 返回 `fail` 文案，不向源站发起请求（校验必须在 `pt_square.fetch` 之前，沿用 `compat.py:2392-2414` 顺序） | 显示错误面板 + `重试`；筛选状态回滚/不变更，不渲染旧筛选数据 |
| 快照不可用 | `fail("题材分类暂不可用，请稍后重试")` | 分类行显示不可用说明 + 重试；其它筛选正常 |
| 某站点失败/全站失败 | 沿用 `messages` 与 stale 回退（`pt_square.py:1134-1154`） | 展示 `messages` 提示条；有旧数据则展示 + 过期标记（沿用现有 stale 逻辑） |
| 请求异常/网络失败 | — | 切换筛选导致的无数据错误 → 清空列表显示错误 + 重试；加载更多失败 → toast 并回退 `page`（沿用 `PtSquareView.vue:326-337` 思路） |
| 来源关键词零命中 | 返回空 items + messages（若有） | 题材空态专属文案 + `清除题材筛选` 按钮（见 3.4） |

### 4.7 限流与性能

- **零额外源站请求**：解析 `tag` 只读本地快照缓存，禁止请求路径调 `tag_list()`/CLI/网页；打开浮层/渲染六个主分类只用已加载的 `/api/tags` 结果（页面级缓存），不在每次打开时重新拉取。
- **每类筛选只打一轮源站**：站点/分区/资源/题材都合并进同一次 `pt_square.fetch`；题材通过 `keyword` 参数，不会为标签多发一次搜索。
- **补页上限**：保持 `backfill_pages=2`（仅资源 flag 触发），不因题材增加补页；补页也受 `limit` 截断与缓存约束。
- **缓存命中**：所有筛选组合都走 `_cache_key`；重复切换同一筛选直接命中缓存；过期返回 stale 并后台单飞刷新（`_refreshing` 去重，`pt_square.py:63-64, 121-138`）；`fresh=1` 只由手动刷新触发。
- **前端去抖与取消**：资源连续多选 180ms 去抖；旧请求响应按 `seq` 丢弃（`PtSquareView.vue:264-290`），避免快速切换时旧结果覆盖新状态。
- **标签名不做二次翻译/请求**：`tag_name` 来自快照繁体原文，与发现页一致，不额外调用翻译服务。

### 4.8 向后兼容确认

- 旧调用方仅前端 `PtSquareView.vue`（`api.ptSquare` 两处，`275`、`357`）与搜索页对 `pt_square.fetch` 的直接使用；搜索侧 `limit=40`、不传 `tag`，新 `fetch` 参数带默认值 `tag_key=""`，行为不变；新增 `pt2` 缓存命名空间与 `limit` 进键对搜索侧也是正确性修复（避免 40 截断污染无 limit 调用）。
- `tag=c2:158` 旧链接/旧前端调用在修复后**首次真正可用**；`tag=158` 裸 id 作为过渡期兼容保留（唯一时解析，重复时报错）。旧错误文案 `题材标签格式不对（应形如 c2:158）` 改为 `题材标签格式不对（应形如 role:158）`，当前无测试直接断言 `/api/pt-square` 该文案（见第 5 节测试清单）。
- 响应字段只增不改：`items/sites/total/shown/page/has_more/messages/keyword` 结构不变；`tag` 从「回显输入」改为「规范化规范键」，前端因缓存版本升级同步读取；旧前端若仍读 `tag` 做展示不会崩溃（字符串仍在）。

### 4.9 第 4 节未决项

- 新解析函数放 `core/catalog.py` 或独立模块需在实施时按现有模块依赖确认（`compat.py` 已 import `catalog` 相关模块，优先 `catalog.py` 避免循环依赖）。
- 是否顺带在 `/api/tags` 增加 `pt_square: true/false` 标记由前端决定展示哪些组：本方案建议广场前端用固定白名单（6 个 `category_id`），接口不为广场单独改返回结构；如需服务端驱动，可后续在标签快照增加标记（非本期必需）。

---

## 5. 前端复用与改动清单

### 5.1 各文件复用与改动级别

| 文件 | 级别 | 具体改动 | 证据 |
|---|---|---|---|
| `frontend/src/components/FilterBar.vue` | 小改（向后兼容） | ① 广场开启 `show-more`、`more-open`、`more-active`、`@toggle-more`，使用已有 `#more` 插槽与 `.more-fab`/`.more-fab-panel`，不改移动端 34px chip、粗指针 44px 命中、桌面 48px 悬浮球等既有样式；② 新增可选 prop `moreCount`（默认 0），>0 时在悬浮球角标显示数字并把 `aria-label` 改为 `更多筛选，已选 N 项`，视觉用 `--verd` 底/描边；③ 确认所有关闭路径（`完成`、遮罩点击、`Esc`，`FilterBar.vue:41-46, 98-123`）都 emit `toggle-more` 使父组件同步 `moreOpen` 与返回层；关闭后焦点回到 `.more-fab`（当前只在打开时聚焦面板内首项，`32-39`、`47-62`，补一个关闭后 `nextTick` 聚焦）；④ 不改吸顶/横滑规则（`151-180`、`259-306`），不动 `type-row-full`（广场继续传，保持吸顶单行横滑） | `FilterBar.vue:9-23, 32-62, 96-123, 151-180, 259-306, 421-473, 562-605, 608-633`；Discover 用法见 `DiscoverView.vue:1029-1039` |
| `frontend/src/components/CatPopover.vue`（新增） | 新公共组件 | 承载「主分类子分类浮层」：`Teleport to="body"` + 透明遮罩 + 跟随锚点定位 + 焦点陷阱/还原 + `Esc`/遮罩关闭 + `prefers-reduced-motion` + 44px 触屏命中 + `role="dialog"`/`aria-labelledby`/`aria-describedby`。Props：`open`、`anchor`（触发按钮元素引用）、`title`、`count`、`notice`（说明行文案，可缺省）、`options`（`{key,name}` 数组）、`selectedKeys`（数组）、`single`（单选/多选）、`clearable`、`dialogId`；Emits：`close(reason: 'esc'\|'mask'\|'collapse'\|'pick')`、`pick(option)`、`clear`。定位逻辑抽成纯函数 `computePopoverPosition({rect, vw, vh, tabbarH, safeB, maxWidth: 420, maxHeight: 360, gutter})` 导出，便于单测；CSS 变量全部用全站令牌，样式 scoped 自包含，不依赖 DiscoverView 私有样式 | 发现页现有实现基准 `DiscoverView.vue:196-243, 1150-1182, 1525-1589`；全局浮层样式 `app.css:2116-2153, 2191-2201`；焦点/减弱动效规范 `app.css:2156-2171` |
| `frontend/src/composables/useTagCatalog.js`（新增，可选拆分） | 新 composable | 封装 `api.tags()` 懒加载与缓存：`state { loading, error, tags, categories }`、`load(force=false)`；从扁平 `tags` 用 `group`/`category_id` 聚合出「6 个白名单分组 + 组内标签（保留 `key` 规范键）」；提供 `findTag(key)` 与 `groupOf(categoryId)`。`api.tags()` 本身已存在，不新增接口；只在页面首次需要时请求一次，失败可重试，不每次开浮层重拉 | `compat.py:2252-2259`；`catalog.py:92-114, 137-151`；标签字段见 `catalog.py:107-110` |
| `frontend/src/components/TagEntry.vue` | 不改 | 广场移除引用后，搜索页仍用（`SearchView.vue:15, 429-448`），组件与其样式保留；`test_optimizations.py:501-503` 对其文本断言继续成立 | `SearchView.vue:429-448`；`test_optimizations.py:501-503` |
| `frontend/src/components/TagFilter.vue` | 不改 | 广场移除引用后，`SearchView.vue:16, 449-460` 与 `DiscoverView.vue:21, 1185-1196` 继续使用；不删其按题材云逻辑，也不改其 Esc/焦点行为 | `SearchView.vue:449-460`；`DiscoverView.vue:1185-1196` |
| `frontend/src/views/DiscoverView.vue` | 本期不改（统一改造放阶段三） | 保持现有 `openTagGroup/groupSelectedLabel/onCatPick/cat-pop` 不动，避免引入发现页回归。评估见 5.2；阶段三迁移时再复用 `CatPopover.vue` 并清理重复样式 | `DiscoverView.vue:196-243, 1150-1182, 1525-1589`；`app.css:2116-2153` |
| `frontend/src/views/PtSquareView.vue` | 主要改动 | 见 5.3 明细：三行结构、资源进更多抽屉、单选题材、摘要条、缓存键升级、返回/Esc、空态错误态与文案 | `PtSquareView.vue:25-26, 44-60, 189-222, 275-289, 314-324, 357-377, 446-462, 632-736, 763-840, 854-861, 923-948` |
| `frontend/src/api.js` | 基本不改 | `ptSquare()` 已透传 `tag` 与全部 flag（`578-592`）；保持参数名与序列化方式不变，避免影响搜索页等调用方；只更新注释/返回类型说明（新增 `tag_group/tag_mode`）。若需前端主动拒绝裸 id，由视图层保证只传规范键即可 | `frontend/src/api.js:578-592` |
| `frontend/src/styles/app.css` | 小改 | 复用现有 `.archive-grid`、`.cat-card`/`.filters-row`、焦点环、reduced-motion、移动端页签与安全距令牌；新增广场专用类（摘要条、题材降级说明、资源组小标题、更多角标）放在视图 scoped 或公共块；**保留** `2116-2153` 的 `cat-pop` 全局规则到阶段三（Discover 仍依赖），阶段三再迁入 `CatPopover.vue` 后删除；不改版式断点与底部页签规则 | `app.css:540-576, 1738-1740, 1750-1814, 1824-1842, 2116-2171, 2191-2220, 2236-2274` |

### 5.2 评估：`cat-pop` 浮层抽公共组件 vs 局部复用

| 方案 | 做法 | 利 | 弊 | 结论 |
|---|---|---|---|---|
| A. 抽公共组件 `CatPopover.vue`，广场先用，发现页阶段三再迁 | 新建组件容纳定位/焦点/Esc/无障碍/样式；用 `single` + `selectedKeys` 同时支持广场单选与发现页多选（基本组/内容组） | 位置计算、焦点管理、触屏命中、减弱动效只维护一份；广场立刻得到发现页缺失的 Esc/焦点陷阱/返回键；阶段三迁移成本低；后续新页面可复用 | 需要设计好单选/多选/清除/标题回显接口；发现页三组语义（年份单选、基本多选、内容多选）要在 props 层表达清楚 | **推荐**。广场按单选接入，发现页暂保持原实现，等组件在真实断点验证后再迁，风险隔离 |
| B. 广场单独复制一份局部组件 | 在 `PtSquareView.vue` 内复制 Discover 的 `openTagGroup` 与 `.cat-pop` 样式并补 Esc/焦点 | 改动最少、最快、零影响发现页 | 两套定位/焦点代码日后必然漂移；发现页仍缺 Esc/焦点/44px 命中；样式在组件/app.css 两处重复 | 不推荐（除非工期极紧且接受后续返工） |
| C. 直接改 Discover 现有 `cat-pop` 为通用组件并当轮迁移两页 | 一次改两页 | 一步到位、代码最干净 | 发现页交互与测试多（基本/年份/内容三套选择语义、`tagGroups`、`:group="tagGroup"`、对应源码断言），回归面大；与本任务「只改广场」边界冲突 | 不推荐本期做，放阶段三 |

**迁移发现页时要保留的兼容点**：`tagGroups` 分组逻辑、年份/基本/内容组的路由顺序（`onTagPick` 先判断年份/基本再 `toggleMultiFilter('tag', id)`，`DiscoverView.vue:787-808`）、多选切换语义、`MAIN_PICK_IDS`、已选回显 `groupSelectedLabel`；对应源码断言在 `tests/python/test_optimizations.py:928-981`，迁移时需同步更新断言（见 5.4）。

### 5.3 `PtSquareView.vue` 改动明细

**状态与计算属性**：

- 删除：`TABS`、`activeTab`（`205-222`）、`switchTab`（`446-462`）、`tagFilter`、`tagFilterRef`、`tagBrowserOpen`、`tagFilterName`（`684-688`）、`#tag` 插槽与 `TagEntry`/`TagFilter` 模板（`811-830`）、`tag-head`（`834-837`）及相关 import（`25-26`）。
- 保留：`siteFilter`、`kind`（取值仍为 `all/censored/uncensored`）、`aiOnly/freeOnly/cnsubOnly/res4k`、`keyword`（广场视图层不再有输入，保留 `''`）、`page`、`items`、`sites`、`messages`、`hasMore`、`loading`、`loadingMore`、`error`、`isStale`、`refreshing`、`barStuck`、`doRefresh`、`loadMore`、`fetchPage` 骨架、`queueMissing`、`openTorrent/download` 等。
- 新增：
  - `activeTag = ref(null)`，结构 `{ key, name, group }`（`key` 为规范键如 `role:158`）。
  - `catOpenGroup = ref('')`、`catAnchor = ref(null)`；`catPopOpen = computed(() => !!catOpenGroup)`。
  - `moreOpen = ref(false)`；`moreCount = computed(() => [aiOnly, freeOnly, cnsubOnly, res4k].filter(Boolean).length)`；`moreActive = computed(() => moreCount.value > 0)`。
  - `activeChips = computed(...)` 生成摘要条（站点非默认 / 分区非 `all` / 每个资源 flag / 题材），每项含 `{ id, label, remove() }`；`anyFilter = computed(() => activeChips.value.length > 0)`。
  - `filterKey` 改为新的 `cacheKey()`；`viewKey = computed(() => cacheKey())` 保留入场动画（`203`）。
- `switchSite(name)`：保持原逻辑（点已选且非 `all` 回 `all`）；切换后调 `applyFilterChange()`。
- `setKind(k)`：`kind.value = k`，调 `applyFilterChange()`；不改变站点/资源/题材。
- `toggleRes(key)`：翻转对应 flag，重置 `page=1`，经 180ms 去抖调用 `applyFilterChange()`；抽屉保持打开。
- 新增 `applyFilterChange()`：`page = 1`、清空 `items/hasMore/messages`、`error=''`、回到列表顶部（保留 `restoreScroll` 逻辑）、`fetchPage(1, false, false)`；并发用 `seq` 丢弃旧响应（沿用 `264-290`）。
- `pickTag(option)` / `clearTag()`：设置或清空 `activeTag`，关浮层，焦点回触发按钮，调用 `applyFilterChange()`。
- `clearAllFilters()`：重置 `siteFilter='all'`、`kind='all'`、四 flag=false、`activeTag=null`，关闭浮层/抽屉可选（摘要条清空时浮动面板若开着不强制关闭），`applyFilterChange()`。
- 返回/Esc 统一：用一个返回层句柄覆盖「子分类浮层 / 更多抽屉 / 已选题材」；`watch([catPopOpen, moreOpen, activeTag])` 维护 `pushBackLayer/popBackLayer`；`filterBack` 按 3.3 的优先级关闭最上层，只有题材清理时返回 `true` 消费返回；浮层 `Esc` 由 `CatPopover` 处理并 emit `close`，抽屉 `Esc` 由 FilterBar 处理并 emit `toggle-more`，父组件避免重复监听同一个 Esc。打开浮层时若抽屉开着先关抽屉，反之亦然（互斥）。

**模板结构**：

- `FilterBar` 属性：保留 `:stuck="barStuck"`、`type-row-full`、刷新相关 props；移除 `tag-placement="bar"`；新增 `show-more`、`:more-open="moreOpen"`、`:more-active="moreActive"`、`:more-count="moreCount"`、`@toggle-more="moreOpen = !moreOpen"`。
- 行 1（`site-row`）：保留现有 `站点` 标签与 `全部` + 站点 chips（`773-795`），模板基本不变。
- 行 2（`zone-row`）：`<span class="dim-tag">分区</span>` + 全部/有码/无码三个 `chip`，`role="group" aria-label="影片分区"`，`aria-pressed` 单选中；不再使用 `TABS`。
- 行 3（`cat-row`）：`<span class="dim-tag">分类</span>` + 6 个主分类按钮（顺序：主題、角色、服裝、體型、行爲、玩法），文案为 `activeTag && activeTag.group === g.name ? activeTag.name : g.name`；绑定 `@click="openCatGroup(g, $event)"`、`:aria-expanded`、`:aria-pressed`；快照不可用时显示说明 + `重试`。
- `#more` 插槽：资源组（`资源` 小标题 + 中字/4K/免费/AI破解多选 chips + 说明）与 `清空全部筛选`、`完成` 由 FilterBar 面板头部/底部已有结构承载（完成按钮在 FilterBar `more-fab-head`，`116-119`），`#more` 内只放内容行。
- `CatPopover`：传 `:open="catPopOpen"`、`:anchor="catAnchor"`、`:title="activeGroupTitle"`、`:options="activeGroupOptions"`、`:selected-keys="activeTag ? [activeTag.key] : []"`、`single`、`clearable`、`:notice="CAT_NOTICE"`，监听 `@pick`、`@clear`、`@close`；关闭时 `catOpenGroup=''` 并还原焦点。
- 摘要条：`<div v-if="anyFilter" class="filter-summary" role="region" aria-label="已选筛选">` 内循环 `activeChips`：`<button class="chip active summary-chip" @click="chip.remove()">{{ chip.label }}<span aria-hidden="true">×</span></button>`；末尾 `<button class="btn btn-sm btn-ghost" @click="clearAllFilters">清空全部</button>`。
- 计数行：`<h2 v-if="!loading && !error && filteredItems.length" class="sec-title square-count" role="status" aria-live="polite">本页 {{ filteredItems.length }} 条资源<span v-if="activeTag" class="tag-mode-note"> · 题材按标题查找</span></h2>`。不使用后端 `total` 展示「共」。
- 空态：按 3.4 分支改写（`v-else-if="isEmpty"` 区域，现 `854-861`），题材生效时显示题材名与 `清除题材筛选`；其它筛选显示 `清空筛选`；无筛选显示原「暂无最新发布」风格的普通空态。
- 海报网格与加载更多、`TorrentDetail`、`PickDialog` 不改（`864-919`）。

**样式（scoped）**：

- `.filter-summary`：flex 换行、gap 6px、`margin: 10px 0 8px`；≤767 改为单行横滑（`overflow-x: auto; flex-wrap: nowrap; scrollbar-width: none`），左右不留负边距；摘要 chip 用 `.chip.active` 现有视觉并加 `×` 间距；按钮最小高度 34px、粗指针 `::after` 扩 44px。
- `.tag-mode-note`：正常字号（`var(--fs-caption1)`，不小于 14px 视觉等效 token，若现有 caption 偏小则用正文小号 token 且颜色 `--tx-3`，禁止浅灰小字）。
- `.cat-row`：继承 `.filters-row` 的换行/间距；≤480 时 `padding` 由 `.cat-card` 收紧规则处理；六按钮在 360 下自然两行。
- `.empty-tag-actions`、`.cat-status`：普通正文色、正常字号；错误态 `.errbar` 复用现有。
- 删除 `.tag-head` 样式（`928-940`）。

**请求与缓存**：

- `fetchPage`：`tag: activeTag.value?.key || ''`；两处请求（`275-289`、`357-377`）都改；其余参数不变（`limit: PAGE_SIZE` 保留）。
- `CACHE_VER = 6`；`cacheKey()` 中 `tagFilter.value` 改为 `activeTag.value?.key ? 't:' + activeTag.value.key : ''`；缓存对象新增 `tag: activeTag.value`，命中缓存时校验 `cached.tag?.key === activeTag.value?.key`（防御性）。
- 切换筛选清空当前列表后请求失败：不写缓存，显示错误 + 重试，保留筛选状态。

### 5.4 需要同步的用户可见文案

| 位置 | 旧文案 | 新文案 |
|---|---|---|
| 行 2 标签 | `类型`（`PtSquareView.vue:798`） | `分区` |
| 行 2 选项 | 7 个 tab 混排（`TABS`，`205-213`） | `全部` `有码` `无码` |
| 行 3 | 无（题材入口为 `TagEntry`） | 标签 `分类`；按钮 `主題` `角色` `服裝` `體型` `行爲` `玩法` |
| 浮层标题/说明 | 无 | `角色 · 53 个题材`；`PT 站没有题材分类，以下按标题关键词查找，结果可能不全，顺序也可能不是最新。` |
| 浮层动作 | 无 | `清除` `收起` |
| 已选题材 | `返回` + `题材：女教師`（`834-837`） | 摘要条 `题材：女教師（按标题查找） ×`；`清空全部` |
| 更多抽屉 | 未启用 | 按钮 `更多筛选`（有资源时带数字角标）；面板标题 `更多筛选`、`完成`；组名 `资源`；选项沿用 `中字` `4K` `免费` `AI破解`；说明 `资源条件可以同时选择，并与站点、分区、题材一起生效。`；动作 `清空全部筛选` |
| 计数 | `共 {{ filteredItems.length }} 条资源`（`840`） | `本页 {{ filteredItems.length }} 条资源`；题材生效追加 ` · 题材按标题查找` |
| 加载 | `正在浏览各站最新发布…`（`845`） | 保留无筛选时的加载文案；带筛选时可统一为 `正在加载…`（可选） |
| 空态（无筛选） | 标题 `暂无最新发布`，正文 `各站暂时没有新发布，点右上角刷新按钮再试。`（`856-858`） | 保留（无筛选时仍准确） |
| 空态（题材） | 旧空态不区分原因 | `没有找到“女教師”相关资源`；`PT 站按标题关键词查找，结果可能不全，可以换个题材或清除筛选再看看。`；按钮 `清除题材筛选` |
| 空态（其它筛选） | 旧空态不区分原因 | `当前筛选组合下本页没有资源`；`可以去掉一个资源条件，或切换站点后再试。`；按钮 `清空筛选` |
| 分类快照失败 | 无 | `分类数据暂不可用，请稍后重试` + `重试` |
| 后端 tag 错误 | `题材标签格式不对（应形如 c2:158）` / `题材标签不存在`（`compat.py:2399, 2413`） | `题材标签格式不对（应形如 role:158）` / `题材标签不存在` / `该分类暂不支持广场筛选` / `题材标签不唯一，请使用带分组的键（如 role:158）` / `题材分类暂不可用，请稍后重试` |

### 5.5 受影响的测试与断言（只列清单，不改测试）

| 测试文件/断言 | 影响判断 | 处理建议 |
|---|---|---|
| `tests/python/test_optimizations.py:476-507` `test_sticky_filter_scrolls_as_one_row` | 继续成立：只检查 FilterBar 吸顶样式、TagEntry 组件文本、两个视图含 `<FilterBar` 且不含 `.filters.stuck {`。广场去掉 `TagEntry` 引用不影响该断言 | 无需改动；若给 FilterBar 加样式，注意不要破坏 `.filters.stuck {` 精确子串与 `@media (max-width: 767px)` 后 900/1400 字符内断言 |
| `tests/python/test_optimizations.py:928-945` `test_discover_uses_cli_tag_group_navigation` | 本期不改发现页则不受影响；阶段三若迁移发现页，`function openTagGroup(name, ev)`、`const tagGroups = computed`、`:group="tagGroup"` 等源码断言可能失败 | 阶段三迁移时保留同名函数/模板绑定或同步更新断言；本期不动 |
| `tests/python/test_optimizations.py:946-981` `test_discover_tag_group_routes_to_cli_filter_params` | 本期不改发现页则不受影响；阶段三若改 `onTagPick`/`MAIN_PICK_IDS`/`@pick` 模板会受影响 | 阶段三迁移时同步更新；本期不动 |
| `tests/python/test_optimizations.py:1236-1246` `test_archive_grid_and_sticky_bar_share_breakpoints` | 不受影响：不改 `.archive-grid`、`.sticky-bar`、`--view-pad` | 无需改动 |
| `tests/python/test_tag_list_cli.py`、`test_tag_search.py`、`test_discover_cli_filters.py` | 不涉及广场 `api_pt_square`/`pt_square.fetch` 新参数；快照解析新函数若复用 `catalog` 不改变旧返回结构 | 无需改动；阶段一建议新增独立测试文件覆盖新契约 |
| `tests/python/` 下 `api_pt_square` 直接测试 | 当前未发现直接断言旧错误文案或 `tag` 回显的用例（已检索 `题材标签`、`pt-square`、`pt_square`、`api_pt_square`） | 阶段一新增 `tests/python/test_pt_square_tag.py`（解析、别名、错误文案、缓存键含 tag/limit、补页过滤） |
| `frontend/tests/poster-title-once.test.mjs:173, 314` | 与筛选无关（`best.description`/标题） | 无需改动 |
| `frontend/tests/discover-catalog.test.mjs` | 发现页夹具与过滤路由测试；本期不改发现页 | 无需改动 |
| `frontend/package.json` 的 `test`（`node --test tests/*.test.mjs`） | 阶段二若新增 `CatPopover` 定位纯函数，建议新增 `frontend/tests/cat-popover.test.mjs`（不依赖 DOM 的 `computePopoverPosition` 边界用例：360 左右钳制、下方不足上翻、底部页签预留） | 新增测试，不改旧测试 |
| `tests/python/test_subscription_cover_cache.py` | 仅调用 `pt_square.fill_cover_for`，与分类/缓存键无关 | 无需改动 |

**搜索页调用方注意**：`pt_square.fetch` 的 `limit` 进入缓存键后，搜索页传 `limit=40` 与其它调用传 `limit=0` 不再共享缓存条目，属于修复而非破坏；若搜索页测试对缓存键字符串有快照断言（当前检索未见），需同步更新。

### 5.6 第 5 节未决项

- `CatPopover.vue` 是否承载发现页的「多选 + 立即关闭」混合语义需在阶段三开始前用 1 个原型确认；广场单选版不影响。
- `useTagCatalog` 是否合并进公共 `TagFilter` 的标签状态尚未定：广场独立加载可避免 `TagFilter` 弹窗耦合，阶段三再评估统一；两种做法对 `/api/tags` 的请求次数都为 1 次。
- FilterBar 角标样式是否复用现有 `.chip` 或新增小圆点需按现有设计令牌复核（避免出现小于 14px 的解释性小字；角标数字属状态标记，可用 12px 加粗数字，不承载说明文案）。



## 6. 分阶段实施计划与验收标准

### 6.1 阶段划分（每阶段可独立交付、独立回退）

| 阶段 | 范围 | 可独立验收的交付物 | 自动验证 | 人工验证 | 回退方案 |
|---|---|---|---|---|---|
| P1 后端契约修复 | `compat.api_pt_square` 题材稳定键/别名解析/错误文案；`pt_square.py` 缓存键、刷新参数、补页 flags 过滤、`tag` 透传与 `tag_mode/tag_group` 回显；快照查询封装（不改快照内容与 `/api/tags` 返回结构） | 后端代码 + 新测试 `tests/python/test_pt_square_tag.py`；接口仍兼容旧参数（无 `tag` 时行为不变，旧 `tag=158` 唯一命中时仍生效） | 新测试覆盖：`role:158`/`c2:158`/`158` 同规范键与同缓存键、`subject:p` 落 `main`、未知分类/未知标签/非法格式/歧义裸 id 四类错误文案、快照查询不调用 `javdb_web.tag_list`（mock 断言 0 次）、`_cache_key` 区分 `tag` 与 `limit`、任一 flag 才触发补页且补页结果受全套 flag 过滤、`limit=0` 与 `limit=N` 不同键；既有 `api_tags`/`catalog` 测试回归 | 只读调用 `POST /api/pt_square`（不打印凭据）：无 `tag` 结果与上线前抽样一致；`tag=role:158`、`tag=c2:158`、`tag=158` 三种写法同样命中，回显 `tag_name`；非法值返回新文案且 HTTP 状态与旧版一致；连续两次相同请求第二次 `stale=0` 且不触发源站刷新 | 代码单提交回退即可；缓存命名空间用 `pt2:`，回退后 `pt:` 旧条目仍在；若补页过滤修复（`_backfill_filtered`）出现意外结果差异，可先回退该单点改动，其余题材修复保留 |
| P2 广场前端与新公共组件 | 新增 `CatPopover.vue`、`composables/useTagCatalog.js`；`FilterBar.vue` 小改（`moreCount`、关闭同步与焦点归还）；`PtSquareView.vue` 三行筛选/资源抽屉/单选题材/摘要条/空态/返回层/`CACHE_VER=6`；`styles/app.css` 少量新类；`api.js` 注释与返回字段 | 前端代码 + 新测试 `frontend/tests/cat-popover.test.mjs`（定位纯函数）、`frontend/tests/pt-square-categories.test.mjs`（缓存键/参数构造/摘要条纯逻辑源码断言，可选） | `node --test tests/*.test.mjs` 全部通过；`tests/python/test_optimizations.py` 中 476-507、928-981、1236-1246 原样通过（不改发现页）；`pylint`/构建仅由实施者按仓库常规执行 | 按 6.2 的 360/390/480/640/768/1024/1280/1440/1920 断点走查：无横向溢出（仅允许吸顶行与摘要条内部横滑）；浮层跟随/不越界/上翻；键盘 Esc/返回/Tab 焦点环/关闭后焦点归还；触屏 44px 命中；刷新不丢筛选；空态与错误态；发现页与搜索页无变化 | 纯前端改动可整体 revert；后端 P1 仍兼容旧版前端（旧版发送裸 `tag=158` 在唯一命中时可用）；若 `CatPopover` 出现阻断问题，可临时以发现页同款局部 `cat-pop` 模板替换（保留状态与请求逻辑），不阻塞发布 |
| P3 发现页统一（可延后、非本期） | `DiscoverView.vue` 迁移到 `CatPopover.vue`（保留三套选择语义：年份单选、基本多选、内容多选），删除 `app.css:2116-2153` 重复 `cat-pop` 规则；补 Esc/焦点陷阱/返回还原 | 发现页迁移代码 + 同步更新 `test_optimizations.py:928-981` 中因模板/函数名变化受影响的断言 | 更新后的 `test_optimizations.py` 通过；`frontend` 测试通过 | 发现页逐项对比基线截图与操作：基本/年份/内容组打开、回显、多选切换、清除、浮层定位/上翻、窄屏不越界、Esc/遮罩/收起、登录门控提示、滚动后浮层跟随仍基于按钮位置重算 | 仅 revert 发现页提交即可回到旧实现；`CatPopover.vue` 与广场不受影响 |
| P4 整体验收与发布（按仓库流程另行执行） | 全量回归、文案核对、热更版本递增、release-notes | 验收记录 + 待发布版本（当前保持 1.3.2，不在本次方案内改版本） | 仓库既有测试与构建由实施者执行 | 见 6.2 全量清单；在真实 8 页签底部栏设备（含 iOS 安全区）核对底部安全距、吸顶态、更多抽屉不遮挡页签与悬浮球位置 | 发布前任一步失败按阶段回退；热更后异常可回退到上一版本资源（不涉及数据库结构变更） |

### 6.2 验收标准（可执行、可观察）

**A. 结构对照（人工）**

1. 桌面宽度（≥768）：广场顶部为一张分类卡片框，内部三行——站点（全部+各站）、分区（全部/有码/无码）、分类（主題/角色/服裝/體型/行爲/玩法），与发现页三行结构同构（发现页行为 `period-row`/`zone-row`/`type-row`，见 `DiscoverView.vue:1029-1128`）。
2. 移动宽度（≤767）：三行在吸顶卡片内各自单行横滑，不折成多行；`滤镜` 卡片滚动后吸顶单行，右侧固定显示「更多」与「刷新」（`FilterBar.vue:151-180, 259-306`）；「更多」带已选资源数角标，点击后右侧滑出面板（`FilterBar.vue:421-473`），面板底部不压住底部 8 页签（`padding-bottom: calc(18px + var(--safe-b))`，`FilterBar.vue:461-473`）。
3. 原 7 个类型 tab 在界面中不再出现；对应能力去向可见：中字/4K/免费/AI破解 在「更多筛选 → 资源」；有码/无码 在「分区」；全部为两个分别项。

**B. 子分类浮层（人工 + 自动化）**

4. 点击任一主分类按钮：只有该按钮高亮并 `aria-expanded="true"`，浮层出现在按钮下方 6px；下方空间不足时翻到按钮上方；左右钳制边距 8px，宽度不超过 `min(420px, 100vw - 24px)`（对应 `computePopoverPosition`，参考 `DiscoverView.vue:196-218`、`app.css:2116-2153`）。
5. 再次点击同组按钮、点「收起」、点遮罩、按 `Esc` 均关闭浮层且焦点回到触发按钮；打开另一组时浮层位置随新按钮重算；打开浮层时「更多」抽屉自动关闭，反之亦然。
6. 单选语义：点子分类项后浮层关闭、摘要条出现该题材、对应主分类按钮文字变为已选题材名（如「角色」→「女教師」）；再次打开同组时该项高亮并有 `aria-pressed="true"`；点「清除」或摘要条上的 `×` 清除。多选仅存在于「更多 → 资源」，可同时勾选 4 项，计数角标随之变化。
7. 键盘：Tab 在浮层内循环，Shift+Tab 反向循环；`Esc` 关闭；焦点环为 2px `--verd` 偏移 2px（`app.css:2156-2159`）；`prefers-reduced-motion` 下浮层无动画（`app.css:2162-2171`）。
8. 返回层优先级：抽屉/浮层打开时按浏览器/手势返回只关闭最上层筛选界面，不离开广场页；再按返回且已主题材时先清题材；再按才由应用正常返回。来源：`PtSquareView.vue` 新增返回层句柄，遵循 `Hasura/壳层` 既有 `pushBackLayer/popBackLayer` 约定。

**C. 组合与数据（自动化 + 人工）**

9. 站点、分区、资源、题材四类条件可任意组合；切换任一条件只发一次首屏请求（`page=1`，清空旧列表，旧响应按 `seq` 丢弃），并保留站点行滚动位置；刷新按钮维持现有语义（带 `fresh=0` 刷新当前组合）。
10. 题材请求使用规范键 `category:label`（如 `role:158`），后端同一请求只做快照查询，不因题材再请求源站 `tag_list`；PT 站无题材字段，题材仅通过标题关键词匹配，界面在浮层说明与空态中明确提示「按标题查找，结果可能不全」。
11. 资源条件与后端 flags 一一对应：中字→`cnsub_only=1`、4K→`res4k=1`、免费→`free_only=1`、AI破解→`ai_only=1`；后端返回结果全部满足条件；任一 flag 存在时触发至多 2 页补页（`pt_square.py:737`）且补页结果经过全套 flag 过滤（修复 `1001-1003` 只留 `free` 的缺陷）。
12. 分页：`has_more` 正确驱动「加载更多」；加载更多沿用同一筛选条件；`total` 不再作为页面「共 N 条」主展示（后端可继续返回）。
13. 缓存：前端 `CACHE_VER=6`；`cacheKey()` 含 `k/s/r/t`（分区/站点/资源位掩码/题材规范键）与刷新变量；后端 `pt2:` 命名空间缓存键区分 `kind/keyword/sites/flags/tag/limit/page`；相同筛选在 TTL 内回源前先命中缓存；`stale` 时返回旧数据并后台刷新，刷新失败不覆盖已有数据不弹错。
14. 站点切换期间某站失败：保留其它站数据并显示现有 `messages` 提示，不把整页变错误态；首次加载全部失败才显示错误 + 「重试」按钮；空结果按 3.4 文案分支。
15. 分类快照不可用：主分类行显示「分类数据暂不可用，请稍后重试」+「重试」，不阻塞站点/分区/资源筛选与列表加载。

**D. 兼容与回归**

16. 旧调用 `api_pt_square` 不传 `tag`：参数与返回结构向后兼容（新增字段只增不改名）；搜索页不受影响（不涉及广场视图改动）。
17. 发现页与搜索页的筛选/标签功能与样式无视觉和交互变化（本期不改此二页，除共享 `FilterBar` 可选属性保持默认不启用）。
18. 版本文件、`runtime-manifest.json`、构建产物、测试文件（除新增测试外）未被本方案改动。

**E. 断点验收矩阵**

| 宽度 | 重点检查 |
|---|---|
| 360 / 390 | 页面无横向溢出（除吸顶行、摘要条内部横滑）；卡片内边距收紧；浮层 `x` 钳制在 8..vw-w-8；底部 8 页签图标等分且 `padding-bottom` 含安全区；更多抽屉占满宽度不压页签；触控目标 ≥44px |
| 480 | 三行仍单行横滑；摘要条可换行或横滑不撑破布局；主分类 6 项自然换行 |
| 640 | `FilterBar` 桌面规则起始（≥768 前仍用移动吸顶），检查抽屉宽度与右缘留白 |
| 768 | 页面左右留白与底部 `app-main` 留白切换到桌面档；更多抽屉居中/最大宽 640px、底部安全距生效；海报 4 列 |
| 1024 | 主内容 `max-width: 1440px` 生效；主分类按钮可全部一行展示；海报 4–6 列按现有网格规则 |
| 1280 | 海报 6 列；浮层最大宽 420px 不遮挡触发按钮所在行；吸顶栏与内容对齐 |
| 1440 | 主内容居中不拉伸；卡片内三行间距与发现页一致 |
| 1920 | 内容区最大宽约束、页签居中规则、抽屉不贴屏幕右缘（`right: 20px` 桌面规则） |

### 6.3 风险与回退

| 风险 | 影响 | 预防/缓解 | 触发条件与回退 |
|---|---|---|---|
| 题材键解析与快照 `category_id` 口径不一致（源码枚举 `c1..c9`，快照用 `subject/role/...`） | 稳定键映射错误导致题材筛不到或报「不存在」 | 以 `key=category_id:id` 为规范键；`cN:id` 由显式映射表换算；裸 id 仅在唯一命中时解析，否则返回「不唯一」错误；测试覆盖三类输入与全部 9 组映射 | 出现误匹配立即回退 P1 的映射表或整体 P1；缓存 `pt2:` 与旧前端兼容 |
| 补页结果原先只过滤 `free`，修复后结果数量变化 | 用户感知结果变少/变多，或引发额外页请求 | 补页上限维持 2 页且仅在 flag 存在时触发；先用固定站点/关键词对照修复前后条数并确认全部满足条件 | 若异常可单独回退 `_backfill_filtered` 修复（保留题材/缓存修复），页面仍可用 |
| 多 flag + 拖底翻页导致源站请求增多/限流 | 部分站点限流或超时，结果不完整 | 保持 `_do_fetch` 现有并发与限流/冷却机制（`filters.py` 与 `pt_square.py` 现有刷新/合流逻辑不变），缓存键区分组合避免互相覆盖；前端 180ms 去抖合并快速勾选；首屏失败保留已有数据与 `messages` | 若限流报错增多，可回退前端：资源条件仅在「更多」面板点「完成」后才应用（改为显式提交），不改接口 |
| `CatPopover` 定位在吸顶/横滑/移动端地址栏变化时偏离 | 浮层遮挡或出屏 | 定位纯函数 + 视口尺寸/滚动/横滑容器重算 + 可测试边界（下翻、左右钳制、页签安全距）；打开期间监听 `resize` 与 `scroll`（passive，rAF 节流） | 关闭重算监听或临时回退到发现页固定定位逻辑；再不行 P2 前端回退 |
| 移动端 8 页签 + 底部安全区与浮层/抽屉遮挡 | 末行海报或抽屉底部按钮被页签压住 | 浮层高度按 `max-height` 计算时避开 `tabbar-h + safe-b`；抽屉沿用 `FilterBar` 已计算的底部安全距；`app-main` 根 padding-bottom 保留 | 出现遮挡时调整 `computePopoverPosition` 的 `bottomReserve` 并热修前端 |
| 发现页统一改造回归（P3） | 发现页筛选语义损坏或测试大面积失败 | P3 独立成提交，保留旧行为基线；只有 P2 稳定后才启动；对应参数集中在 1 个函数便于对照 | 发现页单独回退到迁移前提交 |
| 缓存版本切换造成短时首屏多一次请求 | 首次进入稍慢 | 前端 `CACHE_VER=6` 仅本地缓存键变化，属一次性成本；后端 `pt2:` 新命名空间旧条目自然过期为无害 | 无需专门回退；如异常回退前端版本号即可 |
| 文案与行为不一致 | 用户误解能力（例如把题材当精准分类） | 所有降级能力在浮层说明、摘要条、空态三处一致写出「按标题查找，结果可能不全」；验收第 10 条逐条核对 | 文案修正热修，不涉及数据 |

### 6.4 第 6 节未决项

- P1 中 `api_pt_square` 对非法 `category` 的错误文案需与后端统一错误码约定复核（当前设计为纯文本 `fail()` 风格，与现有实现一致，`compat.py:2399, 2413`）。
- P2 是否在第一版就接入「返回层」需确认壳层/WebView 的返回事件接口在广场页是否已可用；若不可用，阶段二只做 `Esc`/关闭按钮，返回层作为阶段二补丁，不阻塞三行筛选与题材修复。
- 后端结果排序在题材命中时仍按 `has_number + created`（`pt_square.py:1317-1321`）；是否改为「标题命中优先」列入后续体验优化，本方案不承诺。



## 7. 交互 HTML 预览与自检

### 7.1 预览文件与访问方式

- 文件：`docs/preview/pt-square-category.html`（自包含单文件，无外部资源、无构建步骤、无后端请求）。
- 展示地址：主线程静态服务 `http://10.10.10.2:18765/pt-square-category.html`（实测返回 200，响应体大小为预览文件本体的字节数）。
- 视觉基线：复用 `docs/preview/index.html:8-22` 的真实深/浅色令牌（默认 `data-theme="dark"`，可一键切浅色）、字体栈、卡片/圆角/边框/阴影与海报网格样式；视觉与 `docs/preview/index.html:126-135` 的子分类浮层一致。
- 版本标识：`v1.3.2`（与 `VERSION` 一致，`docs/preview/index.html` 顶栏同源展示）。全文件不出现小于 14px 的说明性小字，不加 `X-Frame-Options` / `frame-ancestors` 等拒帧声明。

### 7.2 预览覆盖的结构与交互

| 模块 | 预览实现 |
|---|---|
| 顶部工具条 | 宽度切换（1280 桌面 / 768 平板 / 390 手机 / 360 窄屏）、深色/浅色切换、版本徽标；工具条不属于真实应用页面，仅用于验收断点 |
| 广场筛选卡片（三行） | 第一行「站点」：全部站点 / 馒头 / Rousi；第二行「分区」：全部 / 有码 / 无码（单选）；第三行「分类」：主題 / 角色 / 服裝 / 體型 / 行爲 / 玩法 6 组主分类按钮（不再出现发现页的年份/類別/時長，也不再保留旧的 7 个互斥类型 tab） |
| 子分类浮层 | 点击任一主分类按钮打开，跟随按钮位置定位并限制在预览容器内（窄屏左右钳制到 8px，下方不够时上翻或钳制，底部避开页签安全距）；`role="dialog"`、`aria-modal="true"`；标题含组名与题材数；顶部含说明、清除与收起按钮；打开时焦点移入选中项或首项，Esc/遮罩/收起/再次点同一按钮均可关闭并把焦点还原到触发按钮；Tab 在浮层内循环；浮层打开时可直接点击另一主分类按钮切换组（标题与选项即时更新，无需先关闭） |
| 题材选择与回显 | 单选（再次点击已选项即取消）；选中后关闭浮层，主分类按钮文案改为选中题材名并保持高亮；摘要条同步出现「题材：xxx（按标题查找）×」；摘要条每项可单独清除，末尾有「清空全部」；摘要条数量与单选约束由状态机保证 |
| 资源属性「更多」抽屉 | 右下角悬浮按钮 `.more-fab`（带已选数量角标）打开底部面板，容纳原 7 tab 中的 4 个资源属性：中字 / 4K / 免费 / AI 破解（多选、可任意组合）；面板避开底部 8 页签；「完成」与遮罩关闭并把焦点还原到悬浮按钮；摘要条同步显示每个已选属性并可逐项清除 |
| 结果反馈 | 计数行 `本页 N 条资源 · 题材按标题查找`；题材无命中时展示空态标题「没有找到“xxx”相关资源」、说明「PT 站按标题关键词查找，结果可能不全，可以换个题材或清除筛选再看看。」与「清除题材筛选」按钮；空态出现时海报网格隐藏 |
| 海报网格 | 模拟条目卡片（封面、角标、标题、编号、大小/做种等规格）；筛选条件变化时即时过滤 mock 列表，用于观察回显与空态 |
| 底部 8 页签 | 发现 / 广场 / 搜索 / 订阅 / 下载 / 片单 / 演员 / 设置；移动宽度下 8 项等分铺满、图标在上文字在下，命中 `广场` 高亮；安全区与主体底部留白同步 |
| 定位纯函数 | 暴露 `window.__computePopoverPosition({rect, vw, vh, maxWidth, maxHeight, gutter, gap, bottomReserve})` 供自检直接调用，验证左右钳制、下方不足时上翻与最小边距 |

### 7.3 只读自检方法与结果

自检脚本位于会话临时目录（`/tmp/check-preview.mjs`，自检完成后已清理），以无头 Chrome（`/usr/bin/google-chrome`，DevTools Protocol）打开 `file://.../docs/preview/pt-square-category.html`，开启 `Runtime.exceptionThrown`、`Runtime.consoleAPICalled(error)`、`Log.entryAdded(error)` 监听；按 360 / 390 / 768 / 1280 四个视口宽度分别设置设备指标，检查文档水平溢出与越界元素；再在 1280 视口下执行 DOM 结构与交互断言。自检在最后一次「浮层打开时直接切换主分类组」改动之后完整重跑。

**断点与溢出（360 / 390 / 768 / 1280）**

| 视口宽 | `innerWidth` | `documentElement.scrollWidth` | `body.scrollWidth` | 越界节点数 |
|---|---|---|---|---|
| 360 | 360 | 360 | 360 | 0 |
| 390 | 390 | 390 | 390 | 0 |
| 768 | 768 | 768 | 768 | 0 |
| 1280 | 1280 | 1280 | 1280 | 0 |

**DOM 结构（1280 视口初始态）**

- 标题 `教材管理 · 广场分类改版预览`；初始主题 `dark`；容器桌面模式。
- 筛选卡片行数 `3`；站点 chip `3`；分区 chip `3`；主分类按钮 `6`；摘要条 chip `3`（初始为有码 / 中字 / 题材：女教師）；海报 `2` 条（初始条件为有码 + 中字 + 题材女教師）。
- 底部页签 `7` 个，高亮项为 `广场`；全页不含 `X-Frame-Options` / `frame-ancestors` 文本。
- 计数行显示 `本页 2 条资源 · 题材按标题查找`。

**交互断言**

| 检查项 | 结果 |
|---|---|
| 打开「角色」浮层 | 标题 `角色 · 53 个题材`；选项 53；当前选中 `女教師`；`role=dialog`、`aria-modal=true`；浮层在预览容器内（`withinFrame=true`）且位于触发按钮下方（`belowOrAbove=true`） |
| 选择「護士」 | 浮层关闭；主分类按钮回显 `護士`；摘要条变为 有码 / 中字 / 题材：護士（按标题查找）；计数变为 `本页 2 条资源 · 题材按标题查找`；网格为「秘密房間的護士」「海邊的護士」；焦点回到「角色」按钮 |
| 浮层打开时直接切换组 | 「角色」→「主題」不关闭浮层，标题由 `角色 · 5…` 变为 `主題 · 5…`；Esc 后关闭，焦点回到「主題」按钮 |
| Esc 关闭与焦点还原 | 打开浮层按 Esc 后 `hidden=true`，焦点回到触发主分类按钮 |
| 空态与清除 | 选「溫泉」无命中：网格隐藏、空态显示标题「没有找到“溫泉”相关资源」与说明文案、「清除题材筛选」按钮可点击；点击后清除题材，计数恢复为 `本页 8 条资源`，主分类按钮回显回组名 |
| 更多抽屉 | 打开后选项为 中字 / 4K / 免费 / AI破解；点击 4K 后 `aria-pressed` 为 中字、4K，角标 `2`，摘要条含 4K×；面板在预览容器内且位于底部页签上方；点「完成」关闭后焦点回到悬浮按钮 |
| 移动端宽度切换（390） | 预览切换为移动布局；7 个页签实测宽度均为 55px（等分），`flex-direction` 为 column；无文档级横向溢出；分类行可横向滑动 |
| 主题切换 | `dark → light → dark` 往返正常 |
| 定位纯函数边界 | 右侧越界时 `left` 钳制到 8、宽度 344；下方空间不足时上翻；均满足最小边距 |
| JS 运行事件 | 异常 0 条、console error 0 条、Log error 0 条 |

**限制说明**

- 预览使用内置 mock 分类、标签与条目，只验证信息架构、交互状态机与响应式布局，不连接后端、不验证 `api_pt_square` 的真实返回与分页；真实接口契约见第 4 节。
- 预览中的「按标题查找」语义通过说明文字表达，实际过滤由 mock 列表模拟，不能用来验证 PT 站返回质量。
- 自检是只读 DOM/交互检查，未执行仓库测试、构建或任何部署动作。


