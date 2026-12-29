# javdb-cli 功能对齐与只读边界说明

同步日期：2026-12-26（现行页面与数据库口径核对）。基线：`javdb-cli` **v0.9.1（2026-12-16）** 命令清单 + 当前 `apps/teaching` 代码。本文记录已接入能力、参数差异、有意不接入项与只读边界，供后续维护与验收对照。

## 一、已使用 CLI 功能（当前实现）

应用通过 `backend/clients/javdb.py` 子进程调用 `javdb-cli`，部分能力由 `backend/clients/javdb_web.py` 网页通道兜底；CLI 调用统一复用 `_JAVDB_LOCK`、`MIN_INTERVAL = 2.2`、`BAN_COOLDOWN = 1800`、结果缓存与代理配置。

| CLI 命令 | 后端封装（`javdb.py`） | API / 前端入口 | 当前状态与参数 |
|---|---|---|---|
| `auth check` / `auth list` | `auth_check` / `auth_accounts` | `/api/javdb/accounts`；`GeneralPanel.vue` 命令行账号区 | 只读展示当前账号与已保存账号；不返回/不回显 token，只显示是否已配置登录凭据 |
| `auth login`（`--ocr`、`--challenge --captcha`） | `auth_login` / `auth_login_captcha` / `auth_login_ocr` | `/api/javdb/cli-captcha`、`/api/javdb/cli-login`；`GeneralPanel.vue` | 自动识别登录失败可改手动验证码；密码只走临时 0600 凭据文件并删除，服务端内存一次性 ticket 暂存阶段一凭据；失败提示重新获取验证码 |
| `auth use` / `auth remove` | `auth_use` / `auth_remove` | `/api/javdb/accounts/use`、`/api/javdb/accounts/remove`；`GeneralPanel.vue` | 设置页可切换/退出命令行账号，均需二次确认；`auth remove` 只清本机 CLI 账号凭据，不删除线上账号 |
| `model list` / `model install` / `model use` / `model remove` | `models_list` / `model_install` / `model_use` / `model_remove` | `/api/javdb/models` 及 `/models/install`、`/models/use`、`/models/remove`；`GeneralPanel.vue` | 不再写死模型版本；按列表项展示已安装/已启用状态，支持逐项安装、启用、删除；安装/启用/删除失败返回具体原因且不输出凭据 |
| `search KEYWORD` | `search` | `/api/search`；`SearchView.vue` | 首页化为搜索卡 + 快捷入口（仅「题材」「以图搜片」）+ 热门番号 / 热门题材；搜索后吸顶筛选条与海报结果分页；支持 `--limit`、`--filter-by` 及 P1 搜索筛选参数（类型、分区、字幕、高清、最小体积、排序等） |
| `detail TARGET [--id] [--magnets]` | `detail` | `/api/detail`、`/api/detail/quick`；`DetailSheet.vue` | 网页通道兜底；P1 补全 `jp`/`gender`/`id` 等字段解析 |
| `magnets NUMBER` | `magnets` | 详情/磁力相关端点 | 支持 `--best`、`--cnsub`、`--hd`、`--min-size`、`--id` 等参数 |
| `rankings movies --period --type` | `rankings` | `/api/rankings`；`DiscoverView.vue` | 日/周/月榜与分区筛选 |
| `rankings actors` | `actors_rank` | 演员页内部榜单兜底 | 以 `rankings actors --json` 获取演员榜，用于演员列表排序/兜底，不单独提供独立榜单页 |
| `browse --zone --main --page --limit [--tag] [--sort] [--order]` | `discover` / `tag_search` | `/api/discover`、`/api/tag-search`、`/api/tags`；`DiscoverView.vue`、`TagCloud.vue`、`TagFilter.vue` | 发现页三行筛选「浏览 / 分区 / 分类」，删月份；仅 `sort=release` 时传 `--order`；分类参数 `--main p`（与 `m` 等价）；标签只用裸 id/名称，见下节 |
| `actor NAME [--tag] [--zone] [--sort] [--order] [--has-magnets]` | `actor` | `/api/actor`；`ActorsView.vue` | P1 支持演员页标签与筛选参数 |
| 个人片单只读：`watched` / `want` / `recent` | `personal_list` | `/api/javdb/personal`；`ListsView.vue`（独立页 `#lists`） | 支持 `--has-magnets`；只读，不写回；页面含想看 / 看过 / 最近浏览 / 我的清单 |
| `lists` / `lists show` | `lists` / `list_show` | `/api/javdb/lists`、`/api/javdb/lists/show`；`ListsView.vue` | `lists` 支持 `--sort-by created\|name\|movies_count\|views_count\|updated\|default` |
| `lists search KEYWORD` | `lists_search` | `/api/javdb/lists/search`；`ListsView.vue` | 支持 `--zone all\|censored\|uncensored\|western\|fc2` |
| `lists related NUMBER` | `lists_related` | `/api/javdb/lists/related`；`ListsView.vue` | 支持 `--id`（按影片 ID 查询相关清单） |
| `comments TARGET [--id]` | `comments` | `/api/comments`；`DetailSheet.vue` | 评论只读分页 |
| `top250` | `top250` | `/api/top250`；`DiscoverView.vue` | 支持起始偏移、分区、年份、是否忽略已看、磁力等参数 |
| `collections actors\|series\|codes\|makers\|directors` | `collections` | 分类条目接口 | 只读分类索引 |
| `assets list --type image\|video` | `assets` | 详情素材列表 | 只读列素材；`assets download` 有意不接入 |
| `search --image PATH [--source] [--no-cache]` | `image_search` | `/api/javdb/image-search`；`JavdbImageSearchSheet.vue` | 前后端图片上限统一 **6MB**；支持反搜来源（最多 64 字符）与跳过缓存；上传前隐私确认，临时文件用后即删 |
| `update --check --json` | `cli_update_check` | `/api/javdb/cli-update`；`GeneralPanel.vue` | 只读检查 CLI 是否有新版本；不自动替换二进制 |
| 网页通道换验证码/登录/登出/状态 | `javdb_web` | `/api/javdb/captcha`、`/web-login`、`/logout`；`GeneralPanel.vue` | `/api/javdb/logout` 只清除本机网页会话，不影响 CLI 命令行账号；封禁状态可在设置页二次确认后清除 |

## 二、CLI 实测差异与标签分类异常

- **CLI 基线**：`javdb version` 输出 `javdb version 0.9.1 (2026-12-16)`。
- **标签 `--tag` 参数**：CLI 只接受裸 id 或名称；传 `c2:158` 这类带分类前缀的键会报 `unknown tag`，必须解析为裸 id 再传。应用内部标签筛选仍使用稳定 key `category_id:id`（P0 已统一），展示层保留分类，调用 CLI 时取冒号后的裸 id。
- **月份分类异常**：CLI `browse --month` 实测不生效，且 `month` 分类会污染标签集合；发现页已删除月份筛选，标签清单剔除 `month` 类别（P0）。
- **`--order` 限制**：仅 `--sort release` 时生效；其他排序下不传，避免无效参数。
- **分类值映射**：`--main p` 与 `--main m` 实测等价，发现页统一传 `p`。
- **命令清单差异**：`auth list --json` 不支持（会报 unknown flag），因此账号列表解析 `auth list` 文本输出；`auth list` 无账号时输出 `(no accounts)`。

## 三、P0/P1/P2 对齐变更摘要

- **P0**：标签稳定 key（`category_id:id`）与剔除 `month`；发现页删除月份与 `--order`（仅 `release` 保留）；详情字段补全合并；演员标签/筛选；磁力参数 `--best`/`--cnsub`/`--hd`/`--min-size`/`--id`。
- **P1**：搜索支持 `limit`、`filter_by` 与筛选参数；TOP250 参数；网页详情 `jp`/`gender`/`id`；演员筛选与磁力参数；以图搜片来源/缓存选项。
- **P2**：
  - 设置页补全 CLI 通道登录、账号切换/退出、封禁清除、网页退出入口；`/api/javdb/logout` 明确只清网页会话；手动验证码失败给可操作提示；凭据值不写日志/不回显，只显示是否配置。
  - OCR 模型管理去掉写死版本，列表项支持安装/启用/删除并调用对应 CLI；失败提示具体原因且不输出敏感值。
  - 修复前端死方法：`javdbLogout` / `javdbClearBan` 已接入设置页并做二次确认。
  - 以图搜片限制统一为 6MB（前后端一致），界面文案说明上限。
  - 清单参数透传：`lists search` 的 `zone`、`lists related` 的 `use_id`、`lists` 的 `sort_by`。
  - 文档与测试同步上述参数范围。

## 四、有意不接入（只读边界）

以下能力经评估**有意不接入**，不要凭空增加前端 UI 或端点；如未来需求变化，需先更新本文与测试：

| CLI 能力 | 不接入原因 | 边界说明 |
|---|---|---|
| `lists simple` | 现有清单搜索/我的清单已覆盖只读浏览；简单列表缺少应用内必要的交互价值 | 如需排障可后续在只读诊断中评估，不提供 UI |
| `rankings playback` | 播放量榜与现有日/周/月榜及演员榜定位重复，且无对应产品入口 | 不新建独立榜单页 |
| `cache reverse-search`（查看/清理） | 以图搜片已通过 `--no-cache` 控制本次查询；整库缓存清理影响面大且缺少产品诉求 | 不暴露清理入口 |
| `assets download` | 现有剧照预览/灯箱已满足浏览；批量下载增加请求量、版权与磁盘配额风险 | 只读列出素材，不下载 |
| `mark` / `unmark` | 有远端写入副作用，可能污染用户账号并触发风控 | 只读，不做自动同步 |
| `lists add` / `lists remove` 等写操作 | 直接修改 JavDB 远端个人清单，不可轻易撤销 | 只读，不写回 |
| `config get/set/unset` | 任意配置修改可能破坏登录态、代理与限速假设 | 不暴露；代理只走应用设置 |
| `completion` | 仅交互式 shell 使用，后端无场景 | 不接入 |
| `update` 自更新 / `--prerelease` | 自更新会让二进制偏离仓库测试与打包版本，破坏解析契约 | 只提供 `update --check` 只读提示，由应用发布流程升级 |
| `auto_relogin` / 多账号自动重登 | 保存密码违背最小化原则，验证码/密码错误时易反复请求 | 手动登录 + 账号切换/退出（`auth use`/`auth remove`），不自动重登 |
| 模型任意 ref 直接安装 | 仅允许列表中的 `MODEL@REVISION` 格式与设置页操作，前端不写死版本 | 模型安装/启用/删除仅限用户显式点击 |

## 五、约束与注意事项

- **登录态分离**：网页会话（`data/javdb-web.json`）与 CLI 账号（`auth.json`）独立保存；`/api/javdb/logout` 只清网页会话，不影响 CLI 账号，设置页分别提供退出入口。
- **通道降级**：无网页实现的 CLI-only 能力（个人片单、TOP250、模型/账号管理、以图搜片等）在 CLI 不可用或仅网页模式时给出明确提示，不静默失败。
- **限速与封禁**：所有 CLI 调用复用 `_JAVDB_LOCK`、`MIN_INTERVAL = 2.2`、`BAN_COOLDOWN = 1800`；网页通道遵守 `WEB_MIN_INTERVAL = 4.0`、`WEB_DAILY_BUDGET = 500`；个人片单与列表分页按需加载并缓存。
- **代理一致性**：CLI 与网页通道统一读取应用设置中的代理；以图搜片通过同一代理链路并明确提示图片会发送至第三方。
- **凭据纪律**：任何密码、token、验证码、Cookie 不写日志、不回显、不落在错误信息中；CLI 登录仅用临时 0600 凭据文件并即用即删；验证码阶段二凭据仅在服务端内存暂存 5 分钟且一次性使用。
- **分发方式**：javdb-cli 二进制随热更清单分发（落 `server/bin/javdb`），启动时自动补执行位；数据目录 `bin/javdb` 若由用户手动放置则优先，不被随包版本覆盖。
- **界面文案同步**：功能与参数变化须同步更新面板文案、提示语与断言测试；以图搜片上限文案与前后端限制保持一致（6MB）。

## 六、现行页面与入口（2026-12-26 核对）

- **底部页签**（8 个，顺序固定）：发现 / 广场 / 搜索 / 订阅 / 下载 / 片单 / 演员 / 设置。
- **搜索页**：首页化为搜索卡 + 快捷入口仅「题材」「以图搜片」两项 + 热门番号 / 热门题材；搜索后显示吸顶筛选条、海报结果与分页。「分类索引」「我的片单」旧入口已隐藏。
- **片单页**：独立页面 `#lists`，不再以弹窗承载；发现页 / 搜索页派发 `teaching:go-lists` 跳转。
- **广场页**：三行筛选「站点 / 分区 / 分类」，题材按 `title_keyword` 标题关键词检索，支持 `role:158`、`c2:158` 与唯一裸 id `158`。
- **设置页**：常用配置平铺（外观、下载时机、挑片优先级预设、启用刮削 / 翻译 / 入库标记、JavDB 访问模式与登录态）+ 功能热更；原设置面板收进「更多」3 组 6 项（下载与挑片、刮削与命名、媒体库来源、翻译来源与密钥、PT 站点与代理、JavDB 与缓存）。
- **订阅 / 下载页**：统一 `PosterCard` 海报格式；订阅页「已入库」只在左下规格行显示一次；下载页保留暂停 / 开始 / 删除。
