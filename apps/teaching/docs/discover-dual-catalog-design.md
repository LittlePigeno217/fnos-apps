# 教材管理 · 发现页「两套分类」设计方案

- 日期：2026-12-23
- 状态：**部分落地（2026-12-26 核对）**。双轨分类与 `/api/discover-anon`、本地快照读取（`backend/core/catalog.py`）已在运行代码中；发现页筛选栏已按现行三行「浏览 / 分区 / 分类」调整。运行时账号轨道快照需用户登录 CLI 后刷新生成；下文保留原始设计稿。
- 适用范围：`apps/teaching`（fnOS 应用「教材管理」）
- 关联文档：`docs/cli-tag-taxonomy.md`、`docs/cli-tag-taxonomy.json`、`docs/classification-module-design.md`、`docs/javdb-cli-features.md`

## 0. 结论摘要

发现页按 `anonMode` 分成两条互不混用的分类轨道：

1. **匿名轨道（`anonMode = true`）**：完全沿用当前实测白名单。目录来自 `anon_source.discover_catalog()` 的本地常量，列表来自 `/api/discover-anon`（NAS 代理 + 匿名网页闸门），不请求账号、不调 CLI、不读 `/tags`。
2. **账号轨道（`anonMode = false`，默认）**：使用 JavDB CLI 的分类体系，但**固化为本地静态快照文件** `DATA_DIR/javdb_tags_snapshot.json`。发现页加载分类、切换分类、翻页都不触发 CLI `tags` 或网页 `/tags`；只有用户手动点「刷新分类」时才发起一次 CLI `tags --zone censored --json`。

当前前提：NAS 上 CLI 登录态已失效（`Your sign-in is no longer valid. Run 'javdb auth login' to sign in again`），**运行时快照尚不存在**。本设计不包含任何真实标签表，所有示例中的 id/name 均为占位符；快照必须由用户本人重新登录 CLI 后通过应用内手动刷新或离线导出导入生成。未生成快照时，账号轨道明确降级：分类目录显示降级态并提供「改用匿名分类浏览」，列表接口不发起任何出站请求。

## 1. 现状核对（代码事实）

| 位置 | 事实 |
|---|---|
| `backend/services/anon_source.py:33-76` | `_DISCOVER_ZONES`（`censored` 有码、`western` 欧美）、`_DISCOVER_GROUPS`（view / filter / sort，items 带 `kind:"censored"`）、`_DISCOVER_PRESETS` 精确 query 白名单 |
| `backend/services/anon_source.py:90-102` | `discover_catalog()` 只读本地常量，返回 `{zones, groups, options, presets, source:"javdb-anonymous", anonymous:True}` |
| `backend/services/anon_source.py:105-180` | `discover_url()` 白名单校验；`discover_page()` 经 `scrapers.javdb._gate.acquire/report` 与 `_fetch_html(anonymous=True, retries=0)`，`_DISCOVER_LOCK` 串行 |
| `backend/api/compat.py:536-555` | `GET /api/discover` 仅接受匿名白名单参数（带 `year`/`month`/`has_magnets`/`main`/`order`/`tag` 返回 400「登录专属筛选已移除」）；`GET /api/tags-anon` 直接返回 `discover_catalog()` |
| `backend/api/compat.py:558-630` | `_ANON_PAGE_CACHE`（TTL 1800s，上限 120）与 `GET /api/discover-anon`（仅 `kind`/`page`/`filter`/`per_source`，失败回 stale 或 `movies` 空） |
| `backend/api/compat.py:2528-2559` | `GET /api/tags` 调用 `jc.tag_list()`（在发现页之外，但同样走 CLI→网页→内置回源链路） |
| `backend/api/compat.py:2600-2679` | `GET /api/pt-square` 的 `tag` 解析也调用 `jc.tag_list()`（`:2635-2639`） |
| `backend/clients/javdb.py:1228-1314` | `tag_list()` 链路：缓存 → `_try_web()` 网页 `/tags` → CLI `tags --zone censored --json` → CLI 失败回退网页 → 内置 `javdb_web._HOT_TAGS`；缓存键 `"tag_list"`，TTL 1800s |
| `backend/clients/javdb.py:719-792` | `_flat_tags_to_categories()`、`_adapt_cli_tags()`（跳过 `month` 脏组，`key=f"{category_id}:{id}"`） |
| `backend/clients/javdb.py:1386-1520` | `category_latest()` 已支持 CLI `browse` 的 `--year/--has-magnets/--sort/--main/--order/--tag`，筛选经 `_norm_discover_filters()` 归一；**目前没有 HTTP 路由挂载它** |
| `backend/clients/javdb.py:442-479` | `site_slot()`：CLI 与账号网页共用配额（分钟/小时/天滑动窗口 + 最小间隔） |
| `backend/clients/javdb_web.py:1186-1194` | `_HOT_TAGS` 仅 7 条旧网页 id 热门标签 |
| `frontend/src/views/DiscoverView.vue:87-120` | 当前只调 `api.tagsAnon()` 与 `api.discoverAnon()`，不感知 `anonMode` |
| `frontend/src/composables/anonMode.js:21` | `anonMode` 为 `true` 时海报与详情走匿名通道，`false` 走账号通道（默认） |
| `tests/python/test_discover_anon_filters.py:201-211` | 现断言 `DiscoverView` 不含 `anonMode.value` 与 `TagFilter`，实现双轨时必须同步改写 |

历史抓取文件 `docs/cli-tag-taxonomy.json`（2026-12-22T18:37:03+08:00，来自当时 NAS 上 `javdb tags --json`，11 个一级分类、358 标签、去重 346 个唯一 id，其中 `month` 组 12 条与内容 id 碰撞）只作为**格式参照**。运行时快照不得自动由该历史文件播种，除非用户明确确认。

## 2. 设计目标与非目标

目标：

- 发现页两套分类各自完整、各自明确，前端按 `anonMode` 单选其一，后端两条通道互不回落。
- 登录后的分类体系来自 CLI，但只读本地快照；发现页任何常规请求（打开、切分类、翻页、刷新页面）不触发 CLI 或网页标签拉取。
- 无快照、快照损坏、快照过期都有可预期的降级表现，且降级路径不回源。
- 不增加匿名/账号双通道的并发叠加：一次页面操作只走一条通道的配额。

非目标：

- 不在本次改动中恢复或改写 CLI 登录流程；不修改 `javdb auth login`。
- 不把历史抓取文件当快照自动部署；不编造标签数据。
- 不改匿名白名单分类本身，不新增匿名筛选参数。
- 不改搜索页、详情页、PT 广场的既有行为（只调整 `/api/tags` 与题材名解析的取数来源）。

## 3. 双轨分类数据契约

### 3.1 匿名轨道：`GET /api/tags-anon`（保持不变）

响应形状不变：

```json
{
  "success": true,
  "data": {
    "zones": [{"id": "censored", "name": "有码"}, {"id": "western", "name": "欧美"}],
    "groups": [
      {"id": "view", "name": "视图", "items": [{"id": "cover_large", "name": "大封面", "kind": "censored"}]},
      {"id": "filter", "name": "筛选", "items": []},
      {"id": "sort", "name": "排序", "items": []}
    ],
    "options": [],
    "presets": {"censored": "sort_type=0"},
    "source": "javdb-anonymous",
    "anonymous": true
  }
}
```

约定：

- 不新增会破坏现有断言的字段；`tests/python/test_discover_anon_filters.py:27-55` 断言 `"year"` 不出现在整个 JSON 文本中，因此任何新增字段名或值都不得含该子串（含大小写变体）。
- 每次调用返回独立副本（现有测试已断言），不读快照、不读账号、不读 CLI。
- 发现页匿名列表请求仍为 `GET /api/discover-anon?kind=&page=&filter=`，参数白名单与 400 行为不变。

### 3.2 账号轨道：`GET /api/tags-cli`（快照投影）

可用时响应：

```json
{
  "success": true,
  "data": {
    "available": true,
    "reason": "",
    "mode": "account",
    "anonymous": false,
    "source": "cli-snapshot",
    "catalog_version": "cli-snapshot-v1",
    "snapshot": {
      "schema_version": 1,
      "generated_at": "2026-12-23T12:00:00+08:00",
      "generated_by": "manual-refresh",
      "zone": "censored",
      "stale": false,
      "age_seconds": 120,
      "data_sha256": "<64 位十六进制>",
      "counts": {"categories": 0, "tags": 0}
    },
    "zones": [],
    "groups": [],
    "options": [],
    "tags": [],
    "categories": []
  }
}
```

不可用（快照缺失/损坏/版本不支持/超限）时仍返回 HTTP 200 与 `success: true`，`data` 为：

```json
{
  "success": true,
  "data": {
    "available": false,
    "reason": "missing",
    "mode": "account",
    "anonymous": false,
    "source": "none",
    "catalog_version": "cli-snapshot-v1",
    "snapshot": null,
    "zones": [],
    "groups": [],
    "options": [],
    "tags": [],
    "categories": []
  }
}
```

字段说明：

- `available`：快照通过全部校验时为 `true`；`stale` 不影响 `available`。
- `reason`：`""`、`"missing"`、`"corrupt"`、`"unsupported_schema"`、`"too_large"`。
- `zones`：账号通道允许的区（用于发现页顶部分类页签），来自代码常量映射，不来自快照：
  - `censored` 有码、`uncensored` 无码、`western` 欧美、`fc2` FC2；顺序固定。首次快照只导出 `censored` 标签，其余区的标签可用性由上游 `tags --zone` 是否导出决定，方案允许后续以 `zone` 字段扩展。
- `categories`：直接取自快照 `data.categories`，即 `_flat_tags_to_categories()` 的结构：

  ```json
  {
    "id": "<稳定分类 id>",
    "name_en": "<英文组名>",
    "name_zh": "<中文组名>",
    "tags": [
      {
        "id": "<标签 id>",
        "name_en": "<英文名>",
        "name_zh": "<中文名>",
        "name": "<展示名，name_zh 优先>",
        "key": "<category_id:tag_id>",
        "category_id": "<稳定分类 id>"
      }
    ]
  }
  ```

- `tags`：扁平列表，直接取自快照 `data.tags`，字段 `{id, key, category_id, name, group, hot}`，与现有 `_enrich_flat_tag()` 产物一致。
- `groups` 与 `options`：由快照标签在读取时**本地投影**出的发现页菜单，不落盘、不查库、不发请求：

  | 组 id | 组名 | item 来源 | item 字段 |
  |---|---|---|---|
  | `main` | 主分类 | `main` 分类下的标签（值域 `BROWSE_MAINS`：`p`/`m`/`c`/`s`/`i`/`v`） | `{id:"main:<tag-id>", name, param:"main", value:"<标签 id>"}` |
  | `year` | 年份 | `year` 分类下的标签（值需匹配 `BROWSE_YEAR_RE`） | `{id:"year:<tag-id>", name, param:"year", value:"<标签 id>"}` |
  | `tag` | 题材标签 | 其余内容分类（`subject`/`role`/`cloth`/`body`/`behavior`/`play_method`/`category`/`duration` 及归一化后的 `web`） | `{id:"<key>", name, param:"tag", value:"<key>"}` |
  | `sort` | 排序 | 代码常量 `BROWSE_SORTS`，配合 `order` 常量 `BROWSE_ORDERS`（仅 `sort=release` 时生效） | `{id:"sort:<sort>", name, param:"sort", value:"<sort>"}` |

  菜单项的 `param`/`value` 是前端拼 `/api/discover-cli` 查询参数的唯一依据，前端不硬编码 CLI 参数名。
- 文本一律用正常字号；不在接口里塞提示小字，提示交给前端按整行文本渲染。

### 3.3 双轨字段与来源映射

| 前端概念 | 匿名轨道 | 账号轨道 | 后端来源 |
|---|---|---|---|
| 顶部页签 `zones` | `censored` / `western` | `censored` / `uncensored` / `western` / `fc2` | 匿名：`_DISCOVER_ZONES`；账号：静态映射 + 快照 `zone` |
| 菜单分组 `groups` | view / filter / sort（预设组合） | main / year / tag / sort（CLI 参数） | 匿名：`_DISCOVER_GROUPS`；账号：快照投影 |
| 菜单项选中值 | `filter` 字符串（预设 id） | `{param, value}` 对象 | 匿名：`_DISCOVER_PRESETS`；账号：快照标签的 `key` / `id` |
| 列表请求 | `GET /api/discover-anon?kind&page&filter` | `GET /api/discover-cli?kind&page&main&tag&year&sort&order&has_magnets` | 匿名：`anon_source.discover_page()`；账号：`JavDBClient.category_latest()` |
| 列表响应 | `{movies, kind, filter, page, has_more, total_pages, anonymous:true}` | `{movies, kind, params, page, has_more, total_pages, anonymous:false}` | 两者 `movies` 统一走 `_proxy_images`、`_mark_downloaded`，单条字段沿用 `_to_discover_contract()` 的 `number/code/title/origin_title/cover_url/thumb_url/release_date/duration/actors/magnets_count/source/source_url/anonymous` |
| 目录缓存 | 后端无（内存常量）；前端 `pageCache` | 后端按文件 stat 缓存快照；前端 `pageCache` | — |

### 3.4 账号轨道列表请求契约：`GET /api/discover-cli`

- 查询参数：`kind`（默认 `censored`，必须属于 `SEARCH_ZONES` 内的可浏览区）、`page`（正整数）、`main`（可多值或逗号分隔，经 `_norm_discover_filters()` 归一，`m` 归到 `p`）、`tag`（可多值，每个经 `normalize_cli_tag()` 校验）、`year`（4 位数字）、`sort`（`BROWSE_SORTS`）、`order`（`asc`/`desc`，仅 `sort=release` 有意义）、`has_magnets`（`0`/`1`）。不接收 `month`（上游脏组，分类设计已明确隐藏）。
- 参数校验策略与客户端静默丢弃不同：路由层对**显式传入但非法**的值返回 400（提示具体参数名），避免用户以为筛选已生效。空值视为未传。
- 参数归一后参数全部为空时走 `category_latest()` 的无筛选分支（沿用其网页优先/CLI 兜底的既有逻辑）；带任一筛选时只走 CLI `browse`（`javdb.py:1431` 起既有行为）。
- 成功响应：`ok({movies, kind, params, page, has_more, total_pages, anonymous: false, cached})`。`params` 回显归一后的参数，前端用于校验与缓存键。
- 失败响应：`fail(可读错误, {movies: [], kind, page, anonymous: false})`。不回落匿名接口、不回落内置标签、不自动重试。
- 单次请求的出站次数受 `category_latest()` 既有缓存键 `catlatest:...` 约束；本方案不额外加长其 TTL，也不绕过 `site_slot()`。
- `kind` 与快照 `zone` 的关系：列表区由前端 `zones` 选择；即使快照只导出了 `censored` 标签，选择 `uncensored`/`western`/`fc2` 且不带标签筛选时仍由 `category_latest()` 正常拉取该区列表，只是题材标签菜单仅展示快照内已有标签。后续如需多区标签快照，可在 `data.categories` 外增加按区存储（见 §4.2 的扩展位），本次不做。

### 3.5 前端按 `anonMode` 切换

`anonMode` 语义沿用 `frontend/src/composables/anonMode.js:21`：`true` = 匿名通道，`false` = 账号通道（默认）。

**`DiscoverView.vue` 调整**

1. 引入 `anonMode` 与 `onAnonModeChanged`；派生 `track = anonMode.value ? 'anon' : 'account'`。
2. `loadCatalog()` 分支：
   - 匿名：`catalog.value = await api.tagsAnon()`，`catalogMode = 'anon'`。
   - 账号：`catalog.value = await api.catalogCli()`；若 `available === false`，进入降级态（见下）。
3. `fetchPage()` 分支：
   - 匿名：`api.discoverAnon(kind.value, targetPage, filter.value)`（与现状一致）。
   - 账号：根据当前选中项（`{param, value}`）拼参数对象调用 `api.discoverCli(params)`；`kind` 取所选 zone，`page` 取目标页。
4. 状态与缓存隔离：
   - `pageCache` 的 key 改为 `${track}|${kind}|${filterKey}|${page}`，切换模式时清空。
   - `STATE_KEY` 保存为按模式分桶：`{anon: {kind, filter, page}, account: {kind, param, value, page}}`；`restoreSelection()` 只对当前模式目录校验，非法值回退到默认（`censored` + 第一项）。
   - 切换 `anonMode` 时递增请求序号（防旧响应落盘），重新加载目录、恢复该模式状态、请求第一页。
5. 账号轨道降级态（`available:false`）：
   - 不请求 `/api/discover-cli`，不请求任何匿名接口，不自动改 `anonMode`。
   - 页面显示：一句说明（例如「账号分类目录还没生成」）、一个「改用匿名分类浏览」按钮（调用 `setAnonMode(true)` 后走匿名轨道加载）、一个「重试」按钮（重新请求 `/api/tags-cli`）。
6. 快照过期（`stale:true`，仍 `available:true`）：
   - 正常展示分类与列表；页面上方显示一行正常字号提示「分类目录已较久未更新」+「刷新分类」按钮（调用 `api.refreshTagsCli()`，仅用户点击时触发；需要账号登录态，调用前明确告知会发起一次 JavDB 请求）。
   - 不使用灰色小字、脚注或警告条。
7. 匿名分支保持现状：`tagIntent` 外部标签仍被拒绝并提示「发现页只支持当前分类」，不因双轨改动而放开。

**`api.js` 新增**

```js
catalogCli: () => req('/tags-cli'),
discoverCli: (params) => req('/discover-cli', { params }),
refreshTagsCli: () => req('/tags-cli/refresh', { method: 'POST' }),
```

已有 `tagsAnon()`、`discoverAnon()`、`tags()` 不改签名；`tags()` 的语义变化见 §5.2。

**`TagFilter.vue` 与 `PtSquareView.vue`**

- `TagFilter` 已有 `catalog` prop 与 `applyAnonymousCatalog()`：改为只要父页传了 `catalog`，就直接用父级目录、不发请求（匿名目录与账号快照目录都走这条），`anonymous` prop 保留兼容。
- `DiscoverView` 在两套轨道都把 `catalog` 传给 `TagFilter`（若后续在该页启用标签筛选）；`PtSquareView` 不传 `catalog`，仍调用 `api.tags()`，其数据来源变为「快照或内置热门」，不再回源。

## 4. 快照文件规范

### 4.1 落盘位置与读写模块

- 路径：`config.DATA_DIR / "javdb_tags_snapshot.json"`，fnOS 上即 `/vol1/@appdata/teaching/javdb_tags_snapshot.json`，与 `scrape_gate.json` 同目录。
- 说明：`scrapers/_gate.py:45-46` 用 `os.environ.get("DATA_DIR", "/app/data")` 拼路径，而 `config.py:11-16` 的 `DATA_DIR` 优先 `TEACHING_DATA_DIR`（fnOS 主入口 `main.py:317-324` 只设 `TEACHING_DATA_DIR`）。新模块**必须用 `config.DATA_DIR`**，不要照抄 `_gate._state_path()` 的回退逻辑；`_gate` 与 `config` 的口径差不在本次修改范围。
- 新增模块：`apps/teaching/fnos/app/server/backend/services/tag_snapshot.py`，只负责快照的构建、校验、原子读写、内存缓存与题材名解析，不导入任何会发网络/子进程请求的代码（仅可引用纯常量与纯函数：`_adapt_cli_tags`、`_canonical_tag_category`、`_flat_tags_to_categories`、`_enrich_flat_tags`、`javdb_web._HOT_TAGS`）。
- 权限 0644，文件只含公开的分类/标签名与校验信息，不含 token、Cookie、代理地址等敏感值。

### 4.2 文件 JSON Schema（`schema_version = 1`）

```json
{
  "schema_version": 1,
  "kind": "javdb_tags_snapshot",
  "generated_at": "2026-12-23T12:00:00+08:00",
  "generated_by": "manual-refresh",
  "source": "javdb-cli",
  "zone": "censored",
  "cli": {
    "version": "<可选：javdb version 原文>",
    "command": "javdb tags --zone censored --json"
  },
  "counts": {
    "raw_categories": 0,
    "raw_tags": 0,
    "categories": 0,
    "tags": 0
  },
  "integrity": {
    "algorithm": "sha256",
    "data_sha256": "<64 位十六进制小写>"
  },
  "data": {
    "categories": [
      {
        "id": "<稳定分类 id>",
        "name_en": "<英文组名>",
        "name_zh": "<中文组名>",
        "tags": [
          {
            "id": "<标签 id>",
            "key": "<category_id:tag_id>",
            "category_id": "<稳定分类 id>",
            "name_en": "<英文名>",
            "name_zh": "<中文名>",
            "name": "<name_zh 优先>"
          }
        ]
      }
    ],
    "tags": [
      {
        "id": "<标签 id>",
        "key": "<category_id:tag_id>",
        "category_id": "<稳定分类 id>",
        "name": "<name_zh 优先>",
        "group": "<分类中文组名>",
        "hot": false
      }
    ]
  }
}
```

字段规则：

- `schema_version`：固定整数 `1`；读到其他整数返回 `unsupported_schema`，不猜结构。
- `kind`：固定 `"javdb_tags_snapshot"`，用于与 `scrape_gate.json` 等文件区分。
- `generated_at`：带时区的 ISO-8601（`datetime.fromisoformat` 可解析）；缺时区或不可解析视为 `corrupt`。
- `generated_by`：`"manual-refresh"`（应用内刷新）或 `"manual-import"`（离线导入）。
- `source`：固定 `"javdb-cli"`；不接受网页 `/tags` 产物（网页标签 id 是 `cN:数字` 体系，与 CLI 稳定 key 不同，混用会导致 `--tag` 错配）。
- `zone`：本次导出的区，首版固定 `"censored"`；预留扩展：若未来按区存储，新增 `zones` 映射，旧版读取器仍只认 `zone`。
- `data.categories` / `data.tags` 由 `_adapt_cli_tags()` 与 `_flat_tags_to_categories()` 的同一套规则生成：
  - 分类 id 为 `CLI_TAG_CATEGORY_IDS` 中的稳定 id（`main`/`year`/`subject`/`role`/`cloth`/`body`/`behavior`/`play_method`/`category`/`duration`），未知组经 `_canonical_tag_category()` 归一（`theme`→`subject`，其余→`web`）。`month` 组必须被跳过，出现即视为损坏。
  - 每条标签 `key = f"{category_id}:{id}"`；`name = name_zh or name_en or id`。
  - `data.tags` 必须恰为 `data.categories` 中所有标签的扁平并集（按 `(category_id, id)` 比较），不允许两边不一致。
- `counts`：`raw_categories`/`raw_tags` 为 CLI 原始 JSON 的统计（仅记录，用于排查上游变化）；`categories`/`tags` 必须等于 `data.categories`/`data.tags` 长度。
- `integrity.data_sha256`：对 `data` 的规范 JSON 计算——`json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")` 的 SHA-256 十六进制小写。读取时重算并用 `hmac.compare_digest` 比较，避免只改 `data` 未改摘要的情况。
- 体积与门槛常量（模块内定义，便于单测覆盖）：
  - `SCHEMA_VERSION = 1`
  - `MAX_BYTES = 2 * 1024 * 1024`（超限 `too_large`）
  - `MIN_TAGS = 100`（`data.tags` 少于该数视为 `corrupt`；参照 2026-12-22 真实抓取去重后 346 个唯一 id，留出余量同时能挡住被截断的响应）
  - `STALE_DAYS = 30`（`generated_at` 距今超过 30 天标记 `stale: true`，不自动刷新）

### 4.3 读写方式与原子写入

- 单写锁：模块级 `threading.Lock`；刷新/导入用 `acquire(blocking=False)`，拿不到锁返回可读提示「正在生成分类快照，请稍后」，不排队堆积。
- 写入步骤：
  1. 组装并**完整校验**快照对象（包括重算 SHA-256 回读比对）。
  2. 确保 `DATA_DIR` 存在。
  3. 写同目录临时文件 `javdb_tags_snapshot.json.tmp`（同目录保证 `os.replace` 原子）：`json.dumps(doc, ensure_ascii=False, indent=2)`，写入后 `flush()` + `os.fsync(fd)`，`os.chmod(0o644)`。
  4. `os.replace(tmp, final)`；再对目录 `os.fsync`（失败可忽略）。
  5. 任何异常：删除临时文件，旧快照保持原样，接口返回失败原因。
- 读取校验顺序：`missing`（文件不存在）→ `too_large`（`st_size > MAX_BYTES`）→ 解析 JSON（失败 `corrupt`）→ 顶层字段与 `schema_version`（不支持 `unsupported_schema`）→ `generated_at` 可解析 → `month` 分类不存在 → 每个分类/标签字段完整、`key` 自洽、无重复 `(category_id, id)` → `counts` 与内容一致 → `data.tags` 与 `data.categories` 一致 → `MIN_TAGS` 门槛 → `data_sha256` 一致。任一步失败返回对应 `reason`，**不修改、不删除**原文件，只记录一次告警日志。
- 读取缓存：以 `os.stat()` 的 `(st_dev, st_ino, st_mtime_ns, st_size)` 为键缓存解析与校验结果；文件被替换后下一次读取自动重载，无 TTL 轮询，也不监听文件变更。
- 不提供半成品读写：接口只返回校验通过、元信息齐全的快照，或 `available:false`。

### 4.4 更新策略

- 快照只有两种显式更新入口：
  1. `POST /api/tags-cli/refresh`（应用内「刷新分类」按钮），内部执行一次 CLI `tags --zone censored --json`。
  2. `POST /api/tags-cli/import`（离线导出后导入原始 CLI JSON，可选实现，见 §6.3）。
- 以下路径**绝不**触发快照更新或上游标签查询：`GET /api/tags-cli`、`GET /api/tags`、`GET /api/tags-anon`、`GET /api/discover-cli`、`GET /api/discover-anon`、`GET /api/discover`、发现页任意翻页/切分类/刷新浏览器。
- 不设自动过期重建：过期只标记 `stale`，旧快照持续可用；刷新成功才覆盖，刷新失败保留旧文件。
- 不使用 `javdb_web.tag_list()` 兜底快照：网页标签体系与 CLI 不同；`/api/tags` 无快照时仅回内置 `_HOT_TAGS`（见 §5.2）。

## 5. 后端接口规划

### 5.1 路由总表

| 路由 | 方法 | 状态 | 数据来源 | 是否触发出站 |
|---|---|---|---|---|
| `/api/tags-anon` | GET | 保持 | `anon_source.discover_catalog()` | 否 |
| `/api/tags-cli` | GET | 新增 | `tag_snapshot.load_snapshot()` 投影 | 否 |
| `/api/tags` | GET | 行为变更 | 快照；无快照 → 内置 `_HOT_TAGS` | 否（永不再调 `jc.tag_list()`） |
| `/api/tags-cli/refresh` | POST | 新增 | `JavDBClient.cli_tags_raw()` 一次 CLI 调用 → 原子写快照 | 是（仅手动） |
| `/api/tags-cli/import` | POST | 新增（可选） | 请求体原始 CLI JSON → 校验 → 原子写快照 | 否 |
| `/api/discover-anon` | GET | 保持 | `anon_source.discover_page()` + `_ANON_PAGE_CACHE` | 是（匿名通道，经匿名闸门） |
| `/api/discover` | GET | 保持 | 匿名别名，登录参数 400 | 同上 |
| `/api/discover-cli` | GET | 新增 | `JavDBClient.category_latest()` | 是（账号通道，经 `site_slot()`） |
| `/api/pt-square` | GET | 行为变更（内部） | `tag` 名称解析改读快照/内置；PT 站请求逻辑不变 | 否（解析阶段） |
| `/api/tag-search` | GET | 保持 | `JavDBClient.tag_search()` | 保持原状（不属发现页加载） |

### 5.2 行为变更细节

**`GET /api/tags`（`compat.py:2528-2559`）**

- 改为只读快照：
  - 快照可用：`tags` 与 `categories` 取自快照（`_enrich_flat_tags()` 补齐 `key`/`category_id` 的既有口径已由快照生成期保证；接口层仍会过滤 `month`），`source: "cli-snapshot"`，附加 `snapshot: {schema_version, generated_at, stale, age_seconds, data_sha256, counts}`。
  - 快照不可用：返回 `_enrich_flat_tags([dict(t) for t in javdb_web._HOT_TAGS])` 与 `_flat_tags_to_categories()` 的产物，`source: "builtin"`，`snapshot: null`。
- 返回键 `tags`/`categories`/`source` 保持兼容；不再出现 `"cli"`、`"web"` 两种 source，也不再调用 `javdb.get_client()`。
- 同步更新文案/注释：`GET /api/tags` 的注释与前端引用处不要写「实时拉取」「自动更新」之类描述。

**`GET /api/pt-square`（`compat.py:2629-2661`）**

- `tag` 解析改为调用 `tag_snapshot.resolve_tag_name(tag_id)`：先在快照 `tags` 里按 `key` → `id` → `normalize_cli_tag(token)` 匹配 `name`；无快照时在 `_HOT_TAGS` 里按同样顺序匹配。带冒号（稳定 key 或旧网页 id）却查不到时仍返回 `fail("题材标签不存在")`，裸中文名仍可直接当关键词。解析阶段不发请求。

**`JavDBClient.tag_list()`（`javdb.py:1228-1314`）**

- 本次不改其内部实现（保留给不经过发现页路径的旧调用点与客户端契约测试 `tests/python/test_tag_list_cli.py`），但在文档注释标注「不再被 `/api/tags`、`/api/pt-square` 或发现页调用」。
- 新增公开方法 `JavDBClient.cli_tags_raw() -> Optional[Dict]`：只执行 `self._run(["tags", "--zone", "censored", "--json"], timeout=40)` 并解析 JSON 返回原始 CLI 结构；不写缓存、不回退网页、不回退内置。`_run()` 自带 `_JAVDB_LOCK` 串行、`site_slot()` 配额与 `_inspect_risk_text` 风控识别，失败写入 `_last_error`。
- 刷新路由先检查：`cli_available()`（二进制存在）→ `_ban_blocked()`（封禁/限流直接返回，不下发 CLI）→ `cli_logged_in()`（60 秒缓存；未登录返回可读错误「命令行未登录，请先完成登录」）。`cli_logged_in()` 首次会执行 `auth check`，同样经 `_run_subprocess()` 消耗一次站点配额，属于手动刷新的合理成本。
- 刷新成功后：`tag_snapshot.build_from_cli_payload(raw, generated_by="manual-refresh")` → `write_snapshot()`；响应返回 `ok({snapshot: {...}, counts})`。刷新失败：不写文件、保留旧快照，返回 `fail(可读原因)`，`reason` 优先用 `jc.last_error` 的安全截断文本（如登录失效原文），不原样暴露代理/路径细节。

**`GET /api/discover-cli`**

- 处理流程：解析并严格校验参数 → `norm = _norm_discover_filters(...)`（`month` 恒 0）→ `await asyncio.to_thread(jc.category_latest, kind=..., page=..., year=..., month=0, has_magnets=..., sort=..., main=..., order=..., tags=...)`。
- 未挂载其他调用者：这是 `category_latest()` 的第一个 HTTP 入口；其现有单测 `test_discover_cli_filters.py`、`test_discover_filters.py` 继续针对客户端方法。
- 返回的 `movies` 与匿名轨道共用同一套图片代理与下载标记处理（`_proxy_images`、`_mark_downloaded`），不因为两条轨道复制两套卡片字段。

### 5.3 如何彻底避免 `tag_list()` 在发现页路径回源

- 发现页与标签相关的新路径只依赖 `tag_snapshot`（纯本地读）与 `anon_source`（纯本地常量），`GET /api/tags-cli`、`GET /api/tags`、`GET /api/tags-anon`、`GET /api/discover-anon` 不导入、不调用任何客户端方法。
- `GET /api/discover-cli` 只在需要列表时调用 `category_latest()`，该方法的无筛选分支可能走账号网页、有筛选分支只走 CLI，都经账号客户端自身的缓存与 `site_slot()`，与标签拉取无关。
- 用测试固化：在新增单测里把 `JavDBClient.tag_list` monkeypatch 为抛异常的假实现，逐一调用上述 GET 路由与 `tag_snapshot` 读写函数，断言全部不触发；同时断言 `api/tags` 在快照缺失时返回 `source == "builtin"` 且不调用 `javdb.get_client()`。
- 代码走查约束：`compat.py` 中 `tag_list` 的调用点只剩 `tag_search` 相关以外的旧路径需清理完毕（本次清理 `/api/tags` 与 `/api/pt-square` 两处）。

### 5.4 测试同步清单

需新增：

- `tests/python/test_tag_snapshot.py`：
  - `build_from_cli_payload()` 对合法假 CLI 数据生成快照，`month` 组被排除；`data.tags` 与 `data.categories` 一致；`data_sha256` 可复算；标签不足 `MIN_TAGS`、缺字段、重复 `(category_id, id)` 均被拒绝。
  - `write_snapshot()` 原子替换：替换前旧文件保留；写入失败（模拟 `os.replace` 异常）后旧文件内容不变、临时文件被清理。
  - `load_snapshot()`：`missing`、`too_large`（构造超限文件）、`corrupt`（坏 JSON、摘要不符、`month` 出现、字段缺失）、`unsupported_schema`（`schema_version=2`）、`stale`（伪造 31 天前的 `generated_at`）。
  - 读取缓存：替换文件后按 stat 重载。
  - 快照构建与读取全程不调用 `tag_list`、不发网络请求。
- `tests/python/test_tags_cli_routes.py`（或并入 `test_p0_alignment.py`）：
  - `GET /api/tags-cli`：有快照返回完整投影（含 `groups` 中 main/year/tag/sort 的 `param`/`value`）；缺失/损坏返回 200 + `available:false` 且不调用 `javdb.get_client()`。
  - `GET /api/tags`：有快照 `source=="cli-snapshot"`；无快照 `source=="builtin"` 且只含 `_HOT_TAGS` 7 条；两种情况下 `jc.tag_list` 均为抛异常桩。
  - `POST /api/tags-cli/refresh`：未登录、封禁、CLI 超时三类失败均保留旧快照并返回失败；成功时假 `cli_tags_raw()` 产出快照并原子落盘；并发第二请求得到「正在生成」提示。
  - `POST /api/tags-cli/import`（若实现）：接受 CLI 原始 JSON、拒绝网页结构/非法 JSON/超限请求体。
  - `GET /api/discover-cli`：非法参数（坏 `year`、坏 `tag`、`month`、未知 `kind`）400；合法参数调用假 `category_latest()` 并透传归一结果；失败响应 `movies` 为空且 `anonymous:false`，不调用匿名 provider。
  - `GET /api/pt-square` 题材名解析走快照（假快照含 `subject:51` 名）与无快照内置码两种情形，均不调用 `tag_list`。

需更新：

- `tests/python/test_discover_anon_filters.py`：
  - `:201-211 test_discovery_has_no_login_filter_entry_or_request`：改写断言以适配双轨——匿名分支仍只出现 `api.tagsAnon`/`api.discoverAnon`，同时允许出现 `anonMode.value`、`api.catalogCli`、`api.discoverCli`；保留禁止项（不出现 `MAIN_PICK_IDS`、`filters.year`、`api.discover(`、`api.tagSearch` 等登录筛选旧入口）；`TagFilter` 从禁止项调整为允许或按新用法断言。
  - `:27-55` 目录断言不变，新增 `/api/tags-anon` 响应中不得出现 `"year"` 子串的回归断言仍保留。
  - `:152-172` 对 `/api/discover` 与 `/api/discover-anon` 的 400 断言保持（本方案不改这两条路由）。
- `tests/python/test_anon_source.py:157-190`：在现有前端断言基础上补充 `api.js` 含 `/tags-cli`、`/discover-cli`、`/tags-cli/refresh`，`DiscoverView` 含 `anonMode`、`api.catalogCli`、`api.discoverCli`、`setAnonMode(true)`。
- `tests/python/test_optimizations.py:922-938`：`test_discover_uses_verified_anonymous_catalog` 中「不使用登录目录」的口径改成「匿名分支只用匿名目录」；保留 `const zones = computed`、`const kind = ref('censored')`、`const groups = computed`、`function setFilter(id)` 等既有断言。`:940+` `test_discover_tag_pick_stays_in_anonymous_whitelist` 改为只断言匿名分支的 `setFilter` 不拼登录参数，账号分支参数拼装另行断言。
- `tests/python/test_p0_alignment.py:112-150`（`test_api_tags_adds_stable_key_and_drops_month`）：不再 mock `jc.tag_list`，改为写入临时快照（或断言内置兜底）后调用 `/api/tags`，保留 `key=="subject:51"`、`category_id=="subject"`、`month` 不入的断言；`:158-189` `test_api_pt_square_resolves_stable_key_to_name` 改为快照/内置提供 `subject:51` 名称，断言 `tag_name` 与 `pt_square.fetch` 的 `keyword`。
- `tests/python/test_p1_alignment.py:476-485`、`tests/python/test_tag_list_cli.py`：前者现有断言（`const filter = ref('')`、`api.tagsAnon`、`api.discoverAnon` 等）保持通过即可，若删除匿名分支代码则同步调整；后者保持为客户端方法契约测试，不因路由切换改动。

## 6. 快照生成与导入流程

### 6.1 前置条件（必须由用户本人完成）

1. 重新登录 NAS 上的 JavDB CLI。当前状态已明确失效：`Your sign-in is no longer valid. Run 'javdb auth login' to sign in again`。登录需要人工输入账号/验证码，Agent 不代操作、不轮询等待。
   - 路径一：应用内「设置 → JavDB 登录」（对应 `POST /api/javdb/cli-login`）。
   - 路径二：在 NAS 上按应用相同环境执行 `javdb auth login`。
2. 确认登录态：执行 `javdb auth check` 输出以 `ok` 开头（对应客户端 `cli_logged_in()`，见 `javdb.py:880-896`）；也可通过 `GET /api/auth` 查看应用内状态。注意该检查本身会经过 `site_slot()` 消耗一次站点配额（60 秒内缓存，不会连续消耗）。
3. 环境与二进制（`apps/teaching/fnos/cmd/main:56-65`）：
   - `JAVDB_BIN=/vol1/@appdata/teaching/bin/javdb`
   - `JAVDB_CONFIG_DIR=/vol1/@appdata/teaching/javdb-home`（`_cli_env()` 会把 `HOME` 与 `XDG_CONFIG_HOME` 都指向它）
   - 代理按应用当前配置注入（`_cli_env()` 把代理设置映射为 `HTTPS_PROXY`/`HTTP_PROXY`/`ALL_PROXY`）。
4. 登录后不要立刻关闭登录会话；快照生成只读 CLI 的 `tags --zone censored --json` 输出，不要求重复登录。

### 6.2 方式 A（推荐）：应用内手动刷新

1. 设置页或发现页点击「刷新分类」（仅在账号通道显示），前端调用 `POST /api/tags-cli/refresh`（需登录应用的认证头）。
2. 后端动作：
   - 检查并发锁（拿不到返回「正在生成分类快照，请稍后」）。
   - `cli_available()` 为假 → `fail("未找到 JavDB 命令行程序")`。
   - `_ban_blocked()` 为真 → `fail("当前处于受限状态，请稍后再试")`，不发 CLI。
   - `cli_logged_in()` 为假 → `fail("命令行未登录，请先完成登录")`，不发 `tags`。
   - 执行 `cli_tags_raw()`（`tags --zone censored --json`，超时 40 秒，经 `_JAVDB_LOCK` + `site_slot()` + 风控文本检测）。
   - 失败 → 保留旧快照，返回 `fail`（含可读原因）。
   - 成功 → 构建并完整校验快照 → 原子落盘 → 返回 `ok({snapshot, counts})`。
3. 前端收到成功后重新 `GET /api/tags-cli` 刷新目录并重置选中项；失败时提示原因并保持当前状态（如已有旧快照继续使用）。

### 6.3 方式 B（备选）：NAS 离线导出 + 导入

当应用内刷新不便或需要留档时，由用户在 NAS 上手工执行与应用一致的环境：

```bash
JD=/vol1/@appdata/teaching
export HOME="$JD/javdb-home"
export XDG_CONFIG_HOME="$JD/javdb-home"
export HTTPS_PROXY="http://127.0.0.1:7890"   # 按 NAS 实际代理填写；无代理可省略

"$JD/bin/javdb" auth check                    # 必须输出 ok 再继续
"$JD/bin/javdb" tags --zone censored --json > /tmp/javdb_tags_raw.json
ls -l /tmp/javdb_tags_raw.json                # 确认文件非空、体积合理
```

导入应用（`POST /api/tags-cli/import`，可选实现；请求体即 CLI 原始 JSON，上限 1 MiB）：

```bash
curl -sS --unix-socket /vol1/@appcenter/teaching/app.sock \
  -H "Authorization: Bearer $(cat /vol1/@appdata/teaching/auth_token)" \
  -H "Content-Type: application/json" \
  --data-binary @/tmp/javdb_tags_raw.json \
  http://localhost/api/tags-cli/import
```

- 导入只接受 CLI 结构（顶层 `categories` 数组，分类含 `id/name_en/name_zh/tags`），拒绝网页 `/tags` 抓取结果、拒绝 `month` 组、拒绝缺字段或体积超限；校验与写入走同一套 `tag_snapshot` 逻辑。
- 未实现 `/api/tags-cli/import` 时，可在 NAS 上通过应用同一套 Python 环境调用 `tag_snapshot.build_from_cli_payload()` + `write_snapshot()` 生成文件；不手工编辑快照 JSON，不手写摘要。

### 6.4 生成后校验步骤

1. 文件存在且权限正确：`ls -l /vol1/@appdata/teaching/javdb_tags_snapshot.json`（0644，体积小于 2 MiB）。
2. 接口核对：`GET /api/tags-cli` 返回 `available:true`、`snapshot.schema_version == 1`、`source == "cli-snapshot"`、`snapshot.counts.tags == len(data.tags)`、`data.categories` 中不存在 `id == "month"`。
3. 摘要核对：读取响应里的 `snapshot.data_sha256`，用脚本对响应中的 `data` 做规范 JSON（`ensure_ascii=False, sort_keys=True, separators=(",", ":")`）计算 SHA-256，应与摘要一致。
4. 列表核对：账号通道下切换一个快照里的 `main`/`year`/`tag` 项翻一页，`params` 回显与选中项一致，`anonymous` 为 `false`；`/api/tags-anon` 的匿名白名单响应未变化。
5. 回源核对：打开发现页、切分类、翻页多次后检查 CLI 日志无新的 `tags` 调用，`site_slot` 配额只随 `/api/discover-cli` 列表请求变化。

### 6.5 缺失/损坏/过期降级矩阵

| 快照状态 | `GET /api/tags-cli` | `GET /api/tags` | 发现页账号轨道 | 是否回源 |
|---|---|---|---|---|
| 正常 | 200，`available:true` | 200，`source:"cli-snapshot"` | 使用账号目录与 `/api/discover-cli` | 仅列表请求（账号配额） |
| 缺失 | 200，`available:false, reason:"missing"` | 200，`source:"builtin"`（7 条内置热门） | 显示降级态，提供「改用匿名分类浏览」与「重试」；不调用 `/api/discover-cli` | 否 |
| 损坏 / 摘要不符 / 字段非法 | 200，`available:false, reason:"corrupt"` | 同上内置兜底 | 同上 | 否 |
| schema 不支持 | 200，`available:false, reason:"unsupported_schema"` | 同上 | 同上 | 否 |
| 超过大小上限 | 200，`available:false, reason:"too_large"` | 同上 | 同上 | 否 |
| 过期（>30 天，校验通过） | 200，`available:true, stale:true` | 200，带 `snapshot.stale:true` | 正常可用，显示「分类目录已较久未更新」与「刷新分类」按钮 | 否 |
| 刷新失败（未登录/封禁/超时） | 保持旧状态 | 保持旧状态 | 保持旧快照可用 | 刷新请求本身 1 次（已发生） |

降级原则：账号轨道不静默切换到匿名接口，也不自动回源重建；匿名轨道的端点行为完全不受快照状态影响。

## 7. 与现有风控的关系

1. **快照读取不消耗配额**：`GET /api/tags-cli`、`GET /api/tags`、`GET /api/tags-anon` 以及发现页的目录加载、分类切换、翻页缓存命中都只读本地文件/内存常量，不调用 `site_slot()`、不触发 `scrapers.javdb._gate`、不打开浏览器/子进程，因此不增减 JavDB 请求计数。
2. **两条通道各自使用自己的闸门，且前端一次只走一条**：
   - 匿名轨道：`/api/discover-anon` → `anon_source.discover_page()` → `scrapers.javdb._gate.acquire/report` + 匿名网页抓取（`_fetch_html(anonymous=True, retries=0)`），另有 `_ANON_PAGE_CACHE`（30 分钟）与 `_DISCOVER_LOCK` 串行。
   - 账号轨道：`/api/discover-cli` → `JavDBClient.category_latest()` → 账号客户端的 `site_slot()`（分钟/小时/天滑动窗口与最小间隔）、`_JAVDB_LOCK` 串行、`_ban_blocked()` 与风控文本检测，带 `catlatest:` 缓存。
   - 前端按 `anonMode` 只调用其中一个列表端点；后端 `/api/discover-cli` 失败时不回落 `/api/discover-anon`，`/api/discover-anon` 也不接受登录参数回落账号路径（既有 400 行为保留）。因此不会出现「一次页面加载同时消耗匿名与账号两套配额」的叠加。
3. **匿名通道不占账号配额，账号通道不占匿名闸门**：不要把账号通道的 `category_latest()` 改走匿名 `_gate`，也不要给匿名列表加账号 `site_slot()`；快照刷新属于账号通道行为，走 `JavDBClient.cli_tags_raw()` 即自动经过 `site_slot()` 与 `_JAVDB_LOCK`。
4. **刷新是显式、低频、可失败即止的操作**：一次成功刷新最多产生 `auth check`（60 秒缓存）与 `tags` 各一次站点调用；失败不重试、不循环、不自动排程。并发刷新用写锁挡住，避免重复出站。
5. **封禁/限流保护**：刷新前 `_ban_blocked()` 为真直接拒绝；`_run()` 内 `_inspect_risk_text` 识别 `BannedUser`/`429`/`403` 并写入 `_last_error`，刷新路由将可读错误返回给用户，旧快照继续服务。
6. **不新增任何后台定时任务或启动时预热**：应用启动、热更重启、`/api/tags-cli` 首次访问都不会触发出站拉取，避免升级后静默消耗配额。

## 8. 风险与验收清单

### 8.1 风险与应对

| 风险 | 应对 |
|---|---|
| 快照从未生成（当前状态） | 账号轨道展示降级态与「改用匿名分类浏览」；匿名轨道照常可用；文档与提示明确生成前置条件 |
| CLI 上游字段或分类变化（新增/更名分类） | 构建期用 `_canonical_tag_category()` 归一，未知组归入 `web`；`counts.raw_*` 留痕；`month` 一律排除；校验失败不覆盖旧快照 |
| 历史抓取文件被误当快照使用 | 明确禁止自动播种 `docs/cli-tag-taxonomy.json`；导入仅接受用户当场导出的 CLI 原始输出 |
| 网页标签与 CLI 标签 id 混用 | 快照 `source` 固定 `javdb-cli`；拒绝网页 `/tags` 结构导入；`/api/tags` 不再出现 `source:"web"` |
| 快照文件被手改导致摘要/内容不符 | 读取时校验字段自洽与 SHA-256，不符即 `corrupt` 并降级，不改写原文件 |
| 账号通道与匿名通道叠加消耗 | 前端按 `anonMode` 单选端点；后端两套路由互不回落；测试断言不互调 |
| 前端缓存跨轨道串数据 | `pageCache` 键与本地保存状态按轨道隔离，切换时清缓存并作废旧请求 |
| 既有测试与注释口径冲突 | §5.4 列明必须同步改写的测试；实现时一并更新注释与用户可见文案（如「登录专属筛选已移除」等旧文案需复核） |
| `GET /api/tags` 其他调用方（PT 广场题材筛选）在无快照时标签可选范围变小 | 内置 7 条热门仍可用；页面正常展示；刷新快照后恢复完整目录 |

### 8.2 改代码时的验收清单

单元测试（`apps/teaching/tests/python`）：

1. 现有相关套件全部通过：`test_discover_anon_filters.py`（含改写后的 `:201-211`）、`test_anon_source.py`、`test_optimizations.py`（`:922-940`）、`test_p0_alignment.py`、`test_p1_alignment.py`、`test_tag_list_cli.py`、`test_discover_cli_filters.py`、`test_discover_filters.py`、`test_tag_search.py`。
2. 新增 `test_tag_snapshot.py` 与标签路由测试通过，覆盖 §5.4 新增清单全部用例。
3. 断言 `tag_list` 抛异常桩下，`GET /api/tags-cli`、`GET /api/tags`、`GET /api/tags-anon`、`GET /api/discover-anon` 均不触发 `tag_list` 或任何出站；`GET /api/tags` 无快照时 `source == "builtin"`。
4. 断言 `/api/discover` 与 `/api/discover-anon` 对登录筛选参数仍返回 400 且不调用 `discover_page`（现状测试不得回归）。
5. 断言 `/api/tags-anon` JSON 文本不含 `"year"` 子串，返回独立副本。
6. 断言 `/api/discover-cli` 非法参数 400、合法参数透传归一结果、失败不回落匿名接口。
7. 断言并发刷新第二个请求被写锁拒绝，且失败刷新不改变旧快照文件内容。

前端构建：

8. `cd apps/teaching/frontend && npm run build`（`vite build && node scripts/inline-build.mjs`）成功，产物输出到 `apps/teaching/fnos/app/ui`，内联构建无报错。
9. 构建后检查 `DiscoverView.vue` 相关断言与静态文本测试通过；页面提示文案为正常字号，不引入灰色小字/脚注。

真机检查（部署后，需用户授权且不在本设计任务内）：

10. 快照不存在时：账号通道打开发现页显示降级说明；点击「改用匿名分类浏览」切换为匿名通道，页签为有码/欧美，列表正常；期间抓包/日志无 `/api/tags-cli/refresh` 或 `/discover-cli` 请求。
11. 用户重登 CLI 并点击「刷新分类」后：`GET /api/tags-cli` 返回 `available:true`，目录无「月」分类，翻页/切分类不再触发 CLI `tags`；重启应用后快照仍在。
12. 将快照改坏/改为 2 天前或 40 天前的时间戳，验证降级与过期提示：坏文件走降级态，40 天旧文件正常可用并出现刷新提示。
13. 真机弹窗/页面核对版本行与文案（若本次实现伴随版本发布，另按仓库发布流程生成清单并 `--check`）。

## 9. 边界与后续事项

- 本设计不恢复 CLI 登录态，不包含真实标签数据；快照生成前账号轨道只有降级态。
- `POST /api/tags-cli/import` 为可选实现，若首版只做应用内刷新，文档 §6.3 可保留为离线生成说明。
- 多区标签快照（`uncensored`/`western`/`fc2`）与 `month` 组是否在将来放开，均不在本期范围内。
- `scrapers/_gate.py` 与 `config.DATA_DIR` 的环境变量口径差异属于既有问题，本方案绕开它（统一用 `config.DATA_DIR`），不顺手改动。
