# 115 网盘助手 · 现状摸底与交接

> 只读摸底。未修改任何项目文件、未安装依赖、未启动应用、未连接 115 接口、未读取任何 token/cookie/密码的值。
> 摸底时间：2026-12-02。结论以仓库内实际文件与 git 元数据为准。

## 1. 结论速览

| 问题 | 结论 |
|---|---|
| 项目在哪 | **`Projects/fnos-apps/apps/p115assistant`**（仓库根 `Projects/fnos-apps`，git 仓库） |
| 同名兄弟 | `Projects/MoviePilot-Plugins/plugins/p115liteassistant`（115 轻量助手，MoviePilot 插件版，**已停 3 个月、24 处未提交**） |
| 技术栈 | Node.js（≥24，零第三方依赖）+ 原生 HTML/JS 单页；fnOS micro_app 打包 |
| 上次停在哪 | 2026-12-01 04:05 提交 `v1.5.0`：反向删除改以磁盘快照为准 + 逐目录监听 + 上传即记账；**工作树干净** |
| 能不能直接跑 | 依赖齐（零依赖），但本机 `node v22.23.4` 低于声明的 `>=24`；且完整功能要 fnOS 运行时 + 真实 115 账号，本轮未验证 |

## 2. 候选定位与判断依据

### 候选 A（命中，主目标）`Projects/fnos-apps/apps/p115assistant`

判断依据：
- 仓库 `README.md` 应用一览表直接写作 **「115网盘助手」**，slug `p115assistant`，类型 `micro_app（原生）`。
- 应用包 `fnos/manifest` 里 `display_name = 115网盘助手`，`appname = p115assistant`，`maintainer = LittlePigeno`。
- `apps/p115assistant/VERSION` = `1.5.0`，与 git 最近提交的版本号自洽。
- 目录本身 46 个文件 / 1.1 MB，是纯应用内容（不含 node_modules、不含构建产物）。

### 候选 B（相关但非主目标）`Projects/MoviePilot-Plugins/plugins/p115liteassistant`

判断依据：
- 插件名 `P115LiteAssistant`，`__init__.py` + `api.py`(223 KB) + `client.py`(82 KB) 等，是 **MoviePilot 插件形态的 115 轻量助手**。
- 候选 A 的 manifest `desc` 明确写「核心能力移植自 MoviePilot-Plugins 的 115 轻量助手」→ B 是 A 的能力来源/平行实现，不是同一个交付物。
- 最后一次提交 2026-09-12 03:07（`release: P115LiteAssistant 1.3.2`），**之后 3 个月没有任何提交**，但工作树有 24 条未提交改动（详见 §4）。

### 候选 C（仅部署痕迹，非代码）`Nas/p115assistant`

- 只有 `Backups/` 目录，内含 5 个按时间命名的快照（20260918 ~ 20261130），其中最新一个是按账号命名的目录（名称已在源目录侧打码）。
- 判定：**NAS 上的运行实例/热更备份落点**，不是源码仓库。可用于确认线上版本与回滚，不建议在其中改代码。

### 判定不是目标的相邻目录

- `Projects/fnnas-docs`：飞牛应用开放平台文档镜像（无 115 业务代码）。
- `Projects/_login-src`：MapleStory 登录器逆向，与 115 无关。
- `Projects/twms`：游戏服务端逆向，与 115 无关。
- `archive/projects/fnos-apps-20260920-184738`：旧版 fnos-apps 归档（仓库 README 已注明「只读参考不可修改」）。

## 3. 技术栈与启动方式

### 3.1 分层

| 层 | 位置 | 说明 |
|---|---|---|
| 后端 | `fnos/app/server/*.js` | Node.js，11 个模块共 **9,733 行**；`server.js` 4,498 行（业务主脑）、`client.js` 2,354 行（115 协议/上传）、`main.js` 846 行（入口） |
| 前端 | `fnos/app/ui/` | **单页原生 HTML/JS**，`index.html` 4,850 行 / 196 KB；`qrcode.js` 2,297 行；`trimjs-web-app.js` 37,931 B（压缩成单行，非空文件） |
| 生命周期 | `fnos/cmd/main` | POSIX sh，探测 node 位置后拉起服务 |
| 打包 | `fnos/manifest`、`fnos/config/{resource,privilege}`、`fnos/wizard/*` | fnOS 应用包元数据与安装向导 |
| 构建 | `scripts/`（仓库根） | 统一引擎 `update.sh`、`build-fpk.sh`、`gen_runtime_manifest.py`、`lib/build-app.sh` |

- 运行时：**零第三方依赖**，只用 `node:http` / `node:https` / `node:crypto` / `node:fs` / `node:path` / `node:os` / `node:url`。`server/package.json` 只有 `engines.node >= 24`，没有 `dependencies`。
- 通信：在 `TRIM_APPDEST/app.sock` 上起 Unix Socket HTTP 服务，由 fnOS 网关转发；另有独立 302 播放中转端口（`relay_port`，播放器直连，绕开网关认证）。
- 出站域名（源码里出现的，仅域名）：`proapi.115.com`、`webapi.115.com`、`qrcodeapi.115.com`、`passportapi.115.com`、`115.com`、`life.115.com`，以及热更新用的 `raw.githubusercontent.com` + `ghproxy.net` / `ghproxy.com` 镜像回退。

### 3.2 三种启动路径

**（a）生产启动** —— 由 fnOS 应用中心通过 `fnos/cmd/main` 拉起，依赖 `TRIM_APPDEST` / `TRIM_PKVAR` 等环境变量。

**（b）开发直跑** —— `main.js` 对缺失的 `TRIM_*` 只 `console.warn` 不退出，走兜底路径：

```bash
node fnos/app/server/main.js --socket /tmp/p115.sock --data /tmp/p115_data
```

（`--socket` / `--data` / `--log` 三个参数均支持覆盖；缺 `TRIM_API_TOKEN` 只影响「开放 API」能力，本应用本身不需要。）

**（c）打包成 fpk** —— 仓库根统一引擎：

```bash
./scripts/update.sh list
./scripts/update.sh p115assistant
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
```

- `dist/` 现有 `p115assistant_1.0.0_all.fpk`（2026-09-20）与 `p115assistant_1.0.1_all.fpk`（2026-10-08），`dist/` 与 `*.fpk` 都在 `.gitignore` 里。
- 版本双轨：**功能版本** `apps/p115assistant/VERSION`（当前 1.5.0，热更用）与 **FPK 版本** `fnos/manifest.version`（当前 1.0.1，安装包用，纯热更模型下不动）。

### 3.3 测试

- **没有测试。** 仓库内不存在 `tests/`、`test_*`、`*_test.*`、`pytest.ini`、`package.json` 里的 `test` 脚本。
- 对比：兄弟插件 B（`p115liteassistant`）是有 `tests/` 的，A 移植过来后没有带走测试。

## 4. 当前进度与未提交改动

### 4.1 主项目：`Projects/fnos-apps`

| 项 | 值 |
|---|---|
| 最近提交 | `66b75e8` · 2026-12-01 04:05:16 +0800（约 27 小时前） |
| 提交信息 | `p115assistant 1.5.0：反向删除改以磁盘快照为准（无记录 .strm 也能解析坐标）+ 逐目录监听 + 上传即记账；修复秒传后失效清理误删本轮新增 .strm` |
| 未提交改动 | **0 条**（`git status --porcelain` 为空，工作树干净） |
| 功能版本 | 1.5.0 |

最近 4 次提交的走向（都是 115 助手主线）：

1. `1.5.0` 2026-12-01 —— 反向删除改以磁盘快照为准、逐目录监听、上传即记账、修秒传后失效清理误删
2. `1.4.9` 2026-11-30 —— 反向删除可靠化：`fs.watch` 事件监听 + 墓碑防复活 + 跳过未变化 `.strm`（修每日全量重写）+ 进度上报补全 + 手动重试
3. `1.4.8` 2026-11-30 —— 反向删除重做：实时监听 `.strm` 删除 → 云端媒体/字幕/空剧集目录进 115 回收站（**默认关闭**）；移除旧镜像删除实现
4. `1.4.7` 2026-11-30 —— STRM 同步改后台队列 + 进度上报（`strm_job`/`strm_cancel`）

**读法**：1.4.7 ~ 1.5.0 是同一个专项（STRM 后台队列 + 反向删除）连续四次提交，两天内推完。也就是说「上次停」= 反向删除刚落地到 1.5.0、默认关闭态、尚未有后续迭代。

### 4.2 兄弟项目：`Projects/MoviePilot-Plugins`

| 项 | 值 |
|---|---|
| 最近提交 | 2026-09-12 03:07:59（`release: P115LiteAssistant 1.3.2`），**3 个月前** |
| 未提交改动 | **24 条**（10 个已跟踪文件 `+516 / −53`，12 个未跟踪文件） |
| 改动内容 | `api.py` +271、`__init__.py` +164、若干测试文件；新增未跟踪模块 `pending_store.py`、`upload_worker.py`；新增 10 篇设计/评审文档（`docs/p115-worker-plan.md`、`p115-worker-r1..r4-review.md`、`p115-opt-*`、`p115-ddsrem-plan.md`、`p115liteassistant-upload-queue-refactor.md`） |
| 停在哪 | 「永久 worker 迁移」专项：把上传队列消费从内存搬迁到可持久化 worker（WAL + 单 consumer + claim 语义），**设计已写完到 r4 评审，代码改了一半没提交** |

- 该目录还有 `node_modules/`（33 项）与 `dist/`，属本地构建残留，已跟踪文件里没有它们。
- 这段未提交工作与主项目 A 无关（A 是独立 Node 实现），但 B 的 `upload_watch.py` / `_drain_pending_upload` 那套公平仲裁模型正是 A 的参照物。

## 5. TODO / 未完成标记统计

只统计数量与位置，未贴代码。

| 范围 | 命中数 | 位置 |
|---|---|---|
| 主项目 `apps/p115assistant`（js/md/sh/html） | 1 处真 TODO | `fnos/app/ui/index.html:3495` —— 长列表虚拟化（大目录 >2000 项全量渲染） |
| 主项目（误报） | 3 处 | `fnos/app/server/client.js:595 / 626 / 645` —— 均为错误文案里的「115 Open 授权未完成」，不是待办 |
| `FIXME` / `XXX` / `HACK` | **0** | 全仓库（排除 `.git`/`.venv`/`node_modules`） |
| 兄弟项目 B | 未单独统计 | 其待办以 10 篇未跟踪设计文档承载，而非代码标记 |

**结论**：代码层面几乎没有显式 TODO 债，未完成的工作是「设计文档先行 + 代码未提交」这种形态，不在 `TODO` 关键字里。

## 6. 文档与规则现状

### 6.1 有的

| 文件 | 规模 | 内容 | 时效 |
|---|---|---|---|
| `apps/p115assistant/README.md` | 98 行 / 6,228 B | STRM 同步规则、版本双轨制、热更新机制、两条发布流程 | ⚠ 版本表仍写「功能版本 1.2.7」，落后实际 1.5.0 |
| `apps/p115assistant/CHANGELOG.md` | 3,235 B | 1.0.0 / 1.0.1 / 1.2.1 / 1.3.0 / 1.3.1 | ⚠ **最新只到 1.3.1（2026-09-26）**，1.4.x ~ 1.5.0 全部未记录 |
| `AGENTS.md`（仓库根） | 6,866 B | AI 协作规范：官方要求、仓库边界、目录架构、双版本体系、统一引擎用法、热更发布流程、设备验证、代码改动默认委托 claude、纪律与安全 | 现行 |
| `docs/architecture.md` | 18,323 B | 结构权威文档（README 指向它） | 2026-09-25 |
| `docs/audit-20260921.md` | 27,688 B | 全仓审计记录 | 2026-09-21 |
| `docs/p115assistant-strm-play-chain.md` | 6,839 B | STRM 播放链路说明 | 2026-10-08 |
| `docs/p115assistant-strm-remote-guide.md` | 4,432 B | STRM 远程访问指引 | 2026-10-08 |
| `fnos/app/docs/p115-config-links-0921.md` | — | 115 配置项链接备忘 | 2026-09-21 |

### 6.2 没有的

- **没有 `.env.example`**（`.gitignore` 里留了 `!*.env.example` 豁免规则，但文件不存在）。
- **没有 CHANGELOG 之外的「已知问题」记录**；已知问题散落在 CHANGELOG 条目与 `docs/audit-20260921.md` 里。
- **没有测试说明、没有本地开发环境文档**（§3.2 的直跑方式是我从 `main.js` 参数解析里读出来的，文档未写）。

### 6.3 配置模板（只列键名，无任何值）

- 构建合约 `scripts/apps/p115assistant/meta.env` 键名：`FILE_PREFIX`、`RELEASE_TITLE`、`DEFAULT_PORT`、`HOMEPAGE_URL`、`CATEGORY`、`POST_INSTALL_NOTE`。
- 安装向导 `fnos/wizard/config` 是 JSON 数组，字段：`stepTitle`、`items[].type`、`items[].label`、`items[].helpText`。
- 应用运行时默认配置（`store.js` 默认值对象的键名，**值未读取**）：`enabled`、`version`、`cookie`、`tokens`、`trusted_origins`、`login_client_type`、`rate_limit_profile`、`upload_mappings`、`upload_media_extensions`、`upload_sidecar_extensions`、`upload_conflict_policy`、`upload_delete_source`、`upload_generate_strm`、`upload_include_sidecars`、`upload_risk_profile`、`strm_mappings`、`strm_base_url`、`strm_incremental`、`strm_copy_sidecar`、`strm_play_mode`、`strm_reverse_delete`、`strm_delete_poll_seconds`、`watch_enabled`、`checkin_enabled`、`checkin_notify`、`checkin_time_range`、`feishu_enabled`、`feishu_webhook`、`relay_port`、`fnos_username`、`fnos_password`。

> 说明：`cookie`、`tokens`、`feishu_webhook`、`fnos_password` 这几个键**存在**，但本轮只读了键名，未读值，也未确认仓库内是否有落盘的真实值（`.gitignore` 已忽略 `Backups/`、`*.env`，配置实际存在 App 数据目录）。

## 7. 能不能直接跑（静态判断）

| 检查项 | 结果 |
|---|---|
| 第三方依赖 | **零**，无需 `npm install`（`server/package.json` 无 `dependencies`） |
| Node 版本 | 声明 `>=24`；**本机 `node v22.23.4`** → 不满足声明 |
| 是否用到 Node 24 专有 API | 静态线索未见（无 `node:sqlite`、无 `import.meta`、无 `--experimental` 依赖），但未逐一比对 API 版本 |
| 启动阻塞点 | 无硬阻塞：缺 `TRIM_*` 只 warn，socket/data 路径都有 `/tmp` 兜底 |
| 功能完整性 | 完整能力（上传/STRM/签到/302）需要 fnOS 运行时 + 真实 115 账号，**本轮未验证、也不该验证** |
| 测试 | 无，改完只能靠真机 |
| 构建链 | `scripts/update.sh` + `build-fpk.sh` + `gen_runtime_manifest.py` 齐全，`--check` 可自校验清单 |

**判断**：**「能起」概率高，「能跑通」未验证。** 最稳的路径是先升到 Node 24（或用 fnOS 的 `nodejs_v24`）再直跑；在 v22 上有一定概率因 API 差异报错。任何真实 115 交互都需要用户账号，必须由人在真机侧点。

## 8. 我看到的下一步候选工作（**均为推测**）

> 以下全部是基于「git 提交轨迹 + CHANGELOG 缺口 + 代码里唯一的 TODO + 未提交文档」推断出来的候选，不是用户已确认的计划。按我认为的性价比排序。

### 8.1 文档债回填（风险最低，收益立竿见影）

1. **CHANGELOG 缺 1.4.7 ~ 1.5.0 共 5 个版本条目**（1.4.7 / 1.4.8 / 1.4.9 / 1.5.0）。提交信息里其实已经把变更写清楚了，只是没搬进 CHANGELOG。这是最确定的一件欠账。
2. **README 版本表过期**：应用一览写「功能版本 1.2.7」，实际 1.5.0。
3. **`.env.example` 缺失**：`.gitignore` 已经预留豁免位，但没有模板文件；补一份只有键名和说明、不含值的模板，能顺手消除「配置靠记忆」的问题。

### 8.2 反向删除专项的收尾（推测为下一个功能迭代点）

- `1.4.8` 引入、`1.5.0` 重做的**反向删除默认是关闭的**（`strm_reverse_delete` 默认关）。连着四次提交都在磨这条链路，说明它尚未走完「默认关闭 → 灰度 → 默认开启」的后半程。
- 推测待做：真机验证矩阵（删除本地 `.strm` → 云端进回收站；墓碑防复活；秒传后失效清理不再误删本轮新增）、以及是否把默认值改开。

### 8.3 前端长列表（代码里唯一显式 TODO）

- `fnos/app/ui/index.html:3495`：大目录（>2000 项）全量渲染，需要虚拟化。属性能优化，不是功能缺失。

### 8.4 补最小回归测试（结构性缺口）

- 现在**零测试**，改动全靠真机手验。最小可行方案：用 `node --test`（内置，无需依赖）覆盖纯函数层——`crypto.js` 的签名大小写、`store.js` 的配置合并与迁移、`hotfix.js` 的路径白名单与拒绝穿越、`limiter.js` 的限速窗口。这些不需要 115 账号，可在 CI 或本地跑。
- 提醒：`client.js` 里 `sign_val` 大小写那类回归（CHANGELOG 1.3.1 记的 code=702 bug）正是没测试才会复发的问题类型。

### 8.5 兄弟项目 B 的未提交工作要「决断」而不是「继续写」

- `MoviePilot-Plugins` 里 516 行未提交代码 + 12 个未跟踪文件（含 `pending_store.py`、`upload_worker.py` 新模块）已躺了 3 个月。三种处置：合并提交、开分支存档、明确废弃删除。**继续悬着是风险最高的选项**（下次谁碰这个仓库都会被 dirty 工作树绊住）。

### 8.6 线上版本对齐（需要用户确认）

- `Nas/p115assistant/Backups/` 最新快照是 2026-11-30，而仓库 1.5.0 提交在 2026-12-01 04:05 —— 时间上 NAS 侧可能还没吃到 1.5.0 的热更。**是否已热更到线上，只有用户能确认**（走 `POST /apply_hotfix` + 看应用内版本徽标）。

## 9. 搜索范围（避免「没找到」的争议）

已覆盖：

- 工作区顶层全部 15 个目录 + `Projects/` 下 6 个子项目，目录名匹配 `*115*` / `*pan115*` / `*115pan*` / `*cloud115*` / `*115yun*` / `*yunpan*`（深度 4，排除 `Projects/twms/assets`、`.git`、`.venv`）。
- 文件名匹配 `*115*`（深度 4）。
- 各项目 `README.md` 首部、`package.json`、`requirements.txt`、`go.mod`、`pyproject.toml`、`manifest` 的存在性与描述。
- `archive/` 与 `Projects/archive/` 下的旧版归档。

命中 3 个位置（A 主项目 / B 兄弟插件 / C 部署备份），无遗漏候选；`Pve`、`Ikuai`、`IstoreOS`、`Shared`、`outbound`、`temp`、`tmp`、`Nas`（除 `Nas/p115assistant`）内无 115 项目代码。

## 10. 红线执行说明

- **只读**：仅执行 `find` / `ls` / `stat` / `git log` / `git status` / `git diff --stat` / `grep` / `head` / `wc`。未改任何项目文件，未 `git add`/`commit`，未安装依赖，未启动 `main.js`，未发起任何网络请求。
- **未触碰凭据值**：只统计「某键是否存在」。`store.js` 默认配置仅提取键名；`meta.env` 仅列键名；未打开任何可能含 cookie/token 的数据文件或 `Backups/` 内容。
- **未贴源码正文**：只给模块名、行数、字节数、行号位置。
- **核查**：摸底结束时 `Projects/fnos-apps` 的 `git status --porcelain` 仍为 0 条，工作树与摸底前一致。
