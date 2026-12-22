# javdb-cli 可加入应用的功能方案

审查日期：2026-12-22。基线：`javdb-cli` v0.9.1 命令清单 + 当前 `apps/teaching` 代码。本文只做只读审查与方案评估，不涉及源码改动。

## 一、应用已用 CLI 功能（对照基线）

当前应用通过 `clients/javdb.py` 子进程调用 `javdb-cli`，部分能力另有 `clients/javdb_web.py` 网页通道兜底。

| CLI 命令 | 后端封装 | API / 前端入口 | 说明 |
|---|---|---|---|
| `auth check` / `auth list` / `auth login`（`--ocr`、`--challenge --captcha`） | `javdb.py:1354` `auth_check`、`javdb.py:1113` `auth_login`、`javdb.py:1191` `auth_login_captcha`、`javdb.py:1262` `auth_login_ocr` | `compat.py:295` `/api/javdb/cli-login`；`GeneralPanel.vue:35-124` 登录两阶段；`api.js:233` | 网页登录后顺带登录 CLI 备用通道（`GeneralPanel.vue:90-100`）；`auth.json` 由配置目录管理 |
| `search KEYWORD --json` | `javdb.py:814-836` | `compat.py:1650` `/api/search`；`api.js:257`；`SearchView.vue` | 仅按关键词搜索，未传任何过滤参数 |
| `detail TARGET [--id] [--magnets] --json` | `javdb.py:846-915` | `compat.py:1319` `/api/detail`、`compat.py:1242` `/api/detail/quick`；`api.js:263/268`；`DetailSheet.vue` | 详情含演员、标签、剧照、磁力等；网页通道 `javdb_web.py:853/924` 兜底 |
| `magnets NUMBER [--cnsub] --json` | `javdb.py:1006-1034` | 由详情/磁力相关端点复用；`javdb_web.py:944` | 磁力链接 |
| `rankings movies --period <day\|week\|month> --type <kind> --json` | `javdb.py:525-552` | `compat.py:362` `/api/rankings`；`api.js:243`；`DiscoverView.vue`、`SearchView.vue` 热门 | 榜单 |
| `rankings actors --json` | `javdb.py:699-724` | `compat.py:755/810` 在演员接口中调用；`javdb_web.py:1214` | 演员榜 |
| `browse --zone <kind> --page P --limit 40 [--tag ID] --json` | `javdb.py:588-627`（标签搜片）、`javdb.py:638-673`（分类最新） | `compat.py:414` `/api/discover`、`compat.py:1683` `/api/tag-search`、`compat.py:1674` `/api/tags`；`api.js:246/261` | 发现页、标签云与标签结果页 |
| `actor NAME --page P --limit L --json` | `javdb.py:765-804` | `compat.py:841` `/api/actor`；`api.js:255`；`ActorsView.vue` | 按演员看作品；演员库分页仅网页通道 `javdb_web.py:1260` |
| 网页通道换验证码/登录/登出/状态 | `javdb_web.py:453/521/609/625` | `compat.py:227/261/328`；`api.js:225/226/239` | 会话文件 0600，每日预算保护 |

已生效的约束：

- CLI 调用全局串行锁 `_JAVDB_LOCK`（`javdb.py:47`），最小间隔 `MIN_INTERVAL = 2.2`（`javdb.py:59`），封禁冷却 `BAN_COOLDOWN = 1800`（`javdb.py:62`），缓存 TTL 见 `javdb.py:28-33`。
- 网页通道更保守：`WEB_MIN_INTERVAL = 4.0`、`WEB_DAILY_BUDGET = 500`（`javdb_web.py:81-84`）。
- 代理设置经 `compat.py:3588/3605` 的 `/api/javdb/settings` 落到 `javdb.py:170` `_proxy_from_config` 与 `javdb.py:245` `_cli_env`；网页通道有独立 `_proxy`（`javdb_web.py:212`）。
- 通道选择由 `javdb.py:300` `web_mode` 与 CLI `UpgradeRequired` 退避控制；网页优先/兜底策略下，没有网页实现的新命令只能依赖 CLI，必须自带降级。

## 二、可加入功能清单

### 高价值

#### 1. 影片评论（`comments`）

- **功能**：`comments <id> --page --limit`，按影片读取用户评论分页。
- **应用现状**：`compat.py:1319` `/detail` 与 `DetailSheet.vue` 只展示详情、剧照、磁力（预览在 `DetailSheet.vue:1572`），数据模型 `meta` 表（`db/conn.py`）与客户端均无评论字段；`javdb_web.py` 也无评论解析。
- **用户价值**：下载前看真实评价，判断片源/内容是否值得保存，减少下错片。
- **可行性**：`javdb.py` 新增 `comments()`（走现有锁、限速、短缓存）；`compat.py` 新增 `GET /api/comments`（按番号/id 与页码）；`api.js` 加封装；`DetailSheet.vue` 增加可折叠评论段（进入详情或点开时才加载，不做列表预取）。网页通道无对应实现，初期只能 CLI-only，CLI 不可用/封禁时隐藏或提示。粗估 0.5～1 天。
- **风险**：CLI 命令可能要求登录态或受验证码影响；每次加载产生额外请求，必须缓存与手动分页；评论是第三方文本，前端按纯文本渲染，不解析 HTML。
- **优先级**：高。轻量、无副作用，直接提升详情页决策质量。

#### 2. 搜索筛选与更多搜索类型（`search --type/--zone/--cnsub/--hd/--min-size/--sort/--page/--ndjson`）

- **功能**：在关键词搜索上增加类型（movie/code/series/actor/maker/director/list）、区域（censored/uncensored/western/fc2/all）、中字、高清、体积下限、排序与分页。
- **应用现状**：`javdb.py:836` 只传 `search KEYWORD --json`；`compat.py:1650` 只接收 `keyword`；`SearchView.vue` 只有关键词输入与 PT 种子双通道（`api.js:257`）。
- **用户价值**：按「有中字」「高清」「体积够大」「按热度/时间排序」筛结果，支持按系列/片商/番号前缀找片，减少翻页与无效点开。
- **可行性**：扩展 `javdb.py:814` `search()` 的可选参数（保持无参数默认行为不变），同步调整缓存 key；`compat.py:1650` 加查询参数校验；`api.js` 与 `SearchView.vue` 增加筛选条（可复用 `FilterBar.vue`）。`javdb_web.py:803` 网页搜索目前只支持关键词，需补 URL 查询参数或对不支持项做隐藏/降级。粗估 1～2 天。
- **风险**：CLI 枚举值与 `--sort` 取值要按 v0.9.1 实测，不能猜测；网页通道与 CLI 的筛选语义可能不完全一致；筛选参数变化会增加缓存条目，需限制 TTL 与条目数；仍受 `MIN_INTERVAL` 串行限制，翻页不能并发。
- **优先级**：高。改动集中在既有搜索链路，用户感知直接。

#### 3. 按导演 / 片商 / 系列 / 番号前缀浏览（`director`、`maker`、`series`、`code`）

- **功能**：按导演、片商、系列、番号前缀（如 SSIS）列出影片，支持分页/数量限制。
- **应用现状**：应用只有演员维度（`compat.py:841` `/actor`、`ActorsView.vue`）；`meta` 表虽有 `studio`、`series`、`director` 等刮削字段，但没有对应浏览入口；`javdb_web.py` 仅实现 `actor`（`javdb_web.py:1408`）与演员库（`javdb_web.py:1260`）。
- **用户价值**：追某片商/系列的完整作品，或直接按番号前缀批量看同系列，补全「演员之外」的找片方式。
- **可行性**：`javdb.py` 增加 4 个薄封装，复用现有子进程、锁与缓存模式；`compat.py` 增加 `/api/director`、`/api/maker`、`/api/series`、`/api/code`（统一分页参数）；前端可复用 `ActorsView.vue` 的作品列表交互，在发现/搜索页增加入口。网页通道无对应解析，需要 CLI-only 或后续补 HTML 解析。粗估 2～3 天。
- **风险**：新增请求类型多，必须共享全局限速锁并做 5～30 分钟缓存，避免连点触发封禁；名称含中文/日文/别名时参数编码与稳定性要实测；系列/片商命名差异可能导致同名不同实体，需要保留 ID 或回退搜索。
- **优先级**：高。补齐内容发现维度，技术路径与现有 `actor` 完全同构。

#### 4. 个人片单只读（`watched`、`want`、`recent`、`lists show/search/simple/related`）

- **功能**：读取登录账号的看过、想看、最近浏览，以及个人清单的查看/搜索/简单列表/关联清单。
- **应用现状**：应用只有本地演员收藏 `/api/favs`（`compat.py:775/783/828`）、下载台账与订阅，没有 JavDB 个人片单；CLI 登录态已存在（`GeneralPanel.vue:90-100` 网页登录后顺带 `javdbCliLogin`）。
- **用户价值**：在应用内直接查看「想看/看过/最近浏览」，不用再打开 JavDB 网页；可与本地下载/订阅对照，避免重复找片。
- **可行性**：`javdb.py` 增加只读方法；`compat.py` 增加 `/api/javdb/watched`、`/want`、`/recent`、`/lists` 等端点，未登录时返回明确登录提示；前端可在演员/发现页加「我的片单」标签或独立抽屉。仅只读，不碰 `mark/unmark/add/remove`。无网页通道实现，依赖 CLI 登录态。粗估 2 天。
- **风险**：必须登录，CLI 凭据过期时要有清晰提示；个人观看记录属隐私数据，端点需沿用鉴权且不写日志；短缓存避免频繁请求；不需要也不应保存用户密码，只复用 CLI 已有会话。
- **优先级**：高（只读部分）。对已登录用户价值明确；与「修改远端片库」严格拆开，后者不建议默认提供。

### 中价值

#### 5. 以图搜片（`search --image` / `reverse_search`）

- **功能**：上传本地封面或截图，反查番号/影片。
- **应用现状**：`SearchView.vue` 只有文本与 PT 搜索；无上传、无图像反查端点，`javdb_web.py` 无实现。
- **用户价值**：手里只有图片、不知道番号时可直接识别。
- **可行性**：前端加图片选择与预览；`compat.py` 新增上传端点，后端限制大小/类型、落临时文件、调用 CLI、用后立即删除；`javdb.py` 增加封装并复用代理与限速。粗估 1～2 天。
- **风险**：图片会上传到第三方服务，隐私最敏感——必须每次明确确认、默认不开启、不自动上传；注意临时文件清理与日志脱敏；依赖 CLI 与网络，CLI 不可用即失效；图片搜索配额与触发验证码风险未知，需先做小规模验证。
- **优先级**：中。需求真实但隐私与外部依赖风险高，放在只读文本功能之后。

#### 6. TOP250 榜（`top250 --from`）

- **功能**：读取 JavDB TOP250 榜单（需登录），支持起始偏移。
- **应用现状**：发现页已有日/周/月 `rankings movies`（`javdb.py:525`、`compat.py:362`），没有全站高分榜；`javdb_web.py` 无 `top250`。
- **用户价值**：补一个长期高评分发现入口，适合片荒。
- **可行性**：`javdb.py` 增加 `top250()`；`compat.py` 增加 `/api/top250`；`DiscoverView.vue` 增加榜单页签；10 分钟级缓存。粗估 0.5～1 天。
- **风险**：需登录且 CLI-only，登录失效时入口应隐藏/提示；列表页加载固定产生请求，必须缓存。
- **优先级**：中。实现便宜，但依赖登录、价值低于评论与筛选。

#### 7. 分类条目索引（`collections actors|series|codes|makers|directors`）

- **功能**：获取演员、系列、番号、片商、导演等分类条目，作为浏览索引（需登录）。
- **应用现状**：演员库有网页通道 `javdb_web.py:1260` 对应 `/api/actors`（`compat.py:661`），但没有系列/片商/导演等索引；CLI `collections` 未接入。
- **用户价值**：为「按片商/系列/导演浏览」提供入口列表，不必手输名称。
- **可行性**：与第 3 条共用前端列表组件；`javdb.py` 加 `collections()`，`compat.py` 加端点；缓存 30 分钟。粗估 1 天（含在第 3 条之后）。
- **风险**：需登录、CLI-only；条目可能带分页，需限制单次数量；登录态与风控同第 4 条。
- **优先级**：中。是第 3 条的配套索引，做第 3 条时一起评估。

#### 8. 素材列表与下载（`assets list --type image|video`、`assets download`）

- **功能**：列出影片图片/视频素材并下载。
- **应用现状**：详情页已有剧照预览与灯箱（`DetailSheet.vue:1572`、`Lightbox.vue`），后端有图片代理与本地缓存；没有素材批量下载入口，`assets` 命令未用。
- **用户价值**：保存更多预览图/预告视频到本地或 NAS。
- **可行性**：`javdb.py` 加列表/下载封装；`compat.py` 加列表与受控下载端点，下载复用现有下载/缓存目录策略；前端在详情页加「更多素材」。粗估 1～2 天。
- **风险**：与现有剧照预览重复度高；批量下载增加请求量与磁盘占用，可能触发限速；视频素材版权与存储配额需用户确认；下载路径要限制在应用缓存/数据目录内。
- **优先级**：中偏低。先确认用户是否真的需要保存原素材，否则不建议做。

#### 9. OCR 模型管理（`model list/install/use/remove`）

- **功能**：列出、安装、切换、删除验证码 OCR 模型。
- **应用现状**：CLI 登录已支持 `--ocr`（`javdb.py:1262-1282`），但模型安装/切换无 UI；模型缺失或识别失败时用户只能看报错；`javdb_web.py` 登录走图形验证码人工输入。
- **用户价值**：OCR 登录失败时能自助换模型，降低登录门槛。
- **可行性**：`javdb.py` 加模型封装；`compat.py` 加管理端点；`GeneralPanel.vue` 或设置中加模型列表与操作。粗估 1 天。
- **风险**：安装模型需联网下载、占磁盘，且会改动 CLI 配置目录；下载失败/权限错误要可回滚；不能让模型管理影响正在进行的登录请求（串行锁）。
- **优先级**：中。属于登录体验增强，非核心找片功能。

### 低价值或谨慎

#### 10. 标记看过/想看（`mark` / `unmark`）

- **功能**：修改 JavDB 远端片库的看过/想看状态（需登录）。
- **应用现状**：未接入；应用只在本地记录下载、订阅、演员收藏。
- **用户价值**：把应用内操作同步回 JavDB 账号。
- **可行性**：`javdb.py` 加写操作封装，`compat.py` 加端点，前端加二次确认。
- **风险**：**有远端写入副作用**，误触会污染用户账号；需登录；可能触发风控。不得默认开启或批量自动同步。
- **优先级**：低/谨慎。除非明确需要双向同步，否则不做。

#### 11. 清单新增/移除（`lists add/remove` 等写操作）

- **功能**：修改个人清单内容。
- **应用现状**：未接入；应用本地有订阅与收藏，不写 JavDB。
- **用户价值**：整理 JavDB 个人清单。
- **可行性**：同第 10 条。
- **风险**：远端写入且不可轻易撤销；需登录、需逐个确认；与只读 `lists` 应分端点、分权限。
- **优先级**：低/谨慎。默认只做只读，不做写回。

#### 12. CLI 自动更新检查（`update --check` / `--json` / `--prerelease`）

- **功能**：检查 javdb-cli 自身是否有新版本，并支持升级。
- **应用现状**：应用自身有功能热更检查与更新（`UpdateSection.vue:88/173`、`api.js:471-479`），CLI 二进制随应用打包，版本基线为 v0.9.1；没有 CLI 版本检查入口。
- **用户价值**：提示 CLI 是否有更新，便于排查接口变化。
- **可行性**：若只做「检查」，可在设置页展示只读版本信息；不建议在应用内执行 CLI 自更新。
- **风险**：**自更新会让二进制偏离仓库测试与打包版本**，CLI 输出/JSON 结构变化可能直接打断现有解析；升级写入应用数据目录并绕过应用发布校验；升级失败可能留下不可用二进制。需网络与写权限。
- **优先级**：低/谨慎。推荐只做只读版本提示，不开放一键自更新；由应用发布流程统一升级。

#### 13. 多账号管理（`auth list/use/remove` 与 `auto_relogin`）

- **功能**：查看/切换/删除 CLI 保存的多个账号，以及自动重登。
- **应用现状**：应用按单账号使用（`GeneralPanel.vue` 登录/登出，`javdb.py:1354` 检查登录态），没有账号切换 UI；`--ocr` 已用，`auto_relogin` 未用。
- **用户价值**：账号失效时切备用账号，或减少重复登录。
- **可行性**：账号列表展示容易；自动重登需要保存凭据或依赖 CLI 会话文件。
- **风险**：多账号切换易引发账号关联/风控，且应用 UI 没有多用户概念；保存密码违背最小化原则；自动重登在密码错误或验证码出现时可能反复请求。不建议自动重登。
- **优先级**：低/谨慎。仅可考虑「显示当前账号 + 退出登录」，不做多账号与自动重登。

#### 14. 反向搜索缓存查看/清理（`cache`）

- **功能**：查看/清理以图搜的本地缓存。
- **应用现状**：现有 `CachePanel.vue` 管理图片/详情缓存，`compat.py:4051` `/api/javdb/cache/clean` 清内存结果缓存；与 CLI 反向搜索缓存无关。
- **用户价值**：清理以图搜产生的临时缓存。
- **可行性**：若上线第 5 条，再补一个清理入口即可。
- **风险**：误清缓存只影响下次重查，风险低；需确认缓存路径在应用可管理目录内。
- **优先级**：低。随以图搜一并做。

#### 15. 原始配置读写（`config get/set/unset`）与 shell 补全（`completion`）

- **功能**：查看/修改 CLI 配置；生成 shell 补全脚本。
- **应用现状**：应用通过 `javdb.py:245` `_cli_env` 管理配置目录与代理环境变量；`/api/javdb/settings` 只暴露代理开关（`compat.py:3588/3605`）。
- **用户价值**：几乎没有面向普通用户的价值。
- **可行性**：技术上可直接调 CLI，但不建议暴露。
- **风险**：任意配置修改可能破坏登录态、代理、并发/配额等应用假设；`completion` 只用于交互式 shell，后端无场景。Go SDK 同理不适用于当前 Python 子进程架构。
- **优先级**：低/不做。若排障需要，最多提供只读诊断输出。

## 三、推荐落地顺序

1. **影片评论 `comments`**：无副作用、详情页价值最高，先验证 CLI 稳定性与是否需要登录。
2. **搜索筛选与更多类型**：复用现有 `/api/search` 与搜索页，收益覆盖全部用户。
3. **导演/片商/系列/番号前缀浏览**：复用演员作品页模式，补齐发现维度；随后按需补 `collections` 索引。
4. **个人片单只读（`watched`/`want`/`recent`/`lists show`）**：在登录态稳定的前提下做，严格只读；写回类命令不做。
5. **TOP250**：实现成本低，作为发现页补充。
6. **以图搜片、OCR 模型管理、素材下载**：按用户反馈决定；以图搜必须带隐私确认，素材下载先确认存储需求。
7. **不做或仅做只读提示**：`mark/unmark`、`lists add/remove`、CLI 自更新、多账号自动切换、原始 `config` 修改、`completion`。

## 四、注意事项

- **登录态分离**：网页会话（`data/javdb-web.json`，`javdb_web.py:254-270`）与 CLI 账号（`auth.json`）是两套。`GeneralPanel.vue:90-100` 只在网页登录成功后顺带尝试 `cli-login`；只读个人片单、TOP250、collections 依赖 CLI 登录态，CLI 未登录或过期时必须明确提示，不要静默失败。
- **通道降级**：`javdb.py:300` `web_mode` 与 CLI `UpgradeRequired` 退避决定实际通道；新功能大多没有 `javdb_web.py` 对应解析，CLI 不可用时应隐藏/降级并提示，不要写新命令硬冲限速。
- **限速与封禁**：所有新增 CLI 调用必须复用 `_JAVDB_LOCK`（`javdb.py:47`）、`MIN_INTERVAL = 2.2`（`javdb.py:59`）与封禁冷却 `BAN_COOLDOWN = 1800`（`javdb.py:62`）；网页新增解析必须遵守 `WEB_MIN_INTERVAL = 4.0`、`WEB_DAILY_BUDGET = 500`（`javdb_web.py:81-84`）。评论分页、素材翻页、列表翻页最容易放大请求量，只能按需加载并加缓存，禁止并发批量拉取。
- **副作用红线**：`mark`、`unmark`、`lists add/remove` 会修改远端片库，不得做自动同步、默认开启或批量操作；若将来提供，必须单次确认并记录操作日志。首批上线功能应全部是只读。
- **代理一致性**：`javdb.py:170`、`javdb.py:245` 与 `javdb_web.py:212` 已统一读取代理设置；新方法不得绕开现有环境构造与 opener。以图搜上传也走同一代理链路，并在 UI 明确说明图片会发送到第三方。
- **自动更新风险**：应用更新走自身热更/版本机制（`UpdateSection.vue:88`、`api.js:471-479`）；不要让 `javdb-cli update` 自行替换 `/vol1/@appdata/teaching/bin/javdb` 下的二进制，避免版本与仓库测试、解析契约脱节。最多提供只读版本检查。
- **证书与凭据**：不要为了新功能新增密码存储；CLI 登录仍沿用临时凭据文件并删除的策略（`javdb.py:1113-1148`、`1262-1282`）。日志和错误信息不得包含 Cookie、账号、验证码或图片内容。
- **数据模型复用**：`meta` 表已有 `studio`、`series`、`director` 等字段，浏览功能优先复用这些字段与现有缓存，不要为评论/片单引入无必要的表结构改动；如新增缓存优先复用现有 `kv`/`cache_idx` 与统一 TTL 机制。
