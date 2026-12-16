# 教材管理（teaching）全面审计报告

> 路径约定：源码根 `apps/teaching/fnos/app/server/`；部署 `/vol1/@appcenter/teaching/`；数据 `/vol1/@appdata/teaching/`；脚本根 `scripts/`。
> 本文 `backend/…`、`server/…` 均相对源码根；前端源码相对 `apps/teaching/frontend/src/`；`www/index.html` 为部署后前端产物路径。

- 审计日期：2026-12-16
- 审计方式：只读。源码通读 + 真机 Unix 套接字只读 GET + 部署哈希/清单比对。未改源码、未构建、未部署、未触发热更或重启。
- 审计对象：`apps/teaching`，版本 1.0.0
- 交付形态：本报告为当前审计文档，历史审计见 `docs/archive/`（只读归档）。

## 0. 应用实际技术栈（本报告统一用词）

这是一个 **fnOS 微应用**，不是 Docker 容器，没有 compose 编排。它的真实运行形态是：

- **打包**：`fnos/manifest` 声明的 FPK 安装包，安装到 `/vol1/@appcenter/teaching/`。
- **进程**：fnOS 依赖应用 python312 提供解释器，依赖装进 `venv`，用 uvicorn 启动 FastAPI，**只监听 Unix 域套接字** `app.sock`，不开 TCP 端口，由 fnOS 统一网关反代。
- **管理**：启停/重装走 `appcenter-cli`；功能升级走**功能热更清单** `runtime-manifest.json`（64 个文件，按 sha256 校验）+ `hotfix.py` 应用后经 `appcenter-cli`/`trim-cli` 重启。
- **前端**：Vue3 + Vite，构建产物由 `inline-build.mjs` 内联进 `fnos/app/ui/index.html`，随热更清单下发。
- **凭据**：站点 Cookie/下载器密码/API Key 用 AES-GCM 或 scrypt 派生密钥加密后存 SQLite / config.json；网关身份头为 `x-trim-userid`，网关令牌 `TRIM_API_TOKEN` 仅在后端环境变量读取。

下文凡涉及运行环境，一律使用上述术语。

## 1. 结论摘要

部署链路**健康**（版本/清单/哈希/监听方式/网关权限/脱敏全部通过），前端源码与内联产物**未见**硬编码凭据、XSS 用法。但存在 **7 项 P1** 与约 **20 项 P2**，最需要优先处理的是三件事：

1. **鉴权完全信任客户端可伪造的两个 HTTP 头**（`x-trim-userid` / `x-teaching-ui`），能连到本机套接字即可越过全部鉴权调管理接口；
2. **热更重启兜底支路引用了不存在的函数**，`trim-cli` 登录失败时会抛异常、提示链断裂；
3. **设置页改了配置后按 ESC / 关闭 / 返回会静默丢改**。

严重级分布：

| 级别 | 安全 | 后端功能 | 前端 | 部署运维 | 合计 |
|---|---|---|---|---|---|
| P1（必修） | 3 | 3 | 1 | 0 | 7 |
| P2（建议） | 3 | 8 | 5 | 4 | 20 |

> 标注「已核验」的项由主审逐行读源码二次确认；其余为只读审计子任务带行号结论，尚未逐条二次确认。

## 2. P1 必修项

### P1-1 鉴权信任可伪造的请求头（安全·已核验）

- 位置：`backend/auth.py:53-60,81-82`；`main.py:227-230,247-253,365-376`
- 现象：`is_gateway_authenticated()` 仅判断 `x-trim-userid` 非空即放行；`is_same_origin_ui()` 仅判断 `x-teaching-ui: 1` 即放行；`require_auth()` 二者任一命中直接 `return`。`GatewayMiddleware` 未剥离/覆盖外部传入的同名头。
- 影响：任何能连到应用 Unix 套接字的本机进程或其它微应用，只要带上 `x-trim-userid: 1` 或 `x-teaching-ui: 1`，即可调用全部 `/api/*` 管理接口——改配置、触发热更加载远程代码并重启、读取业务数据。令牌/凭据体系被绕过。
- 建议：网关层强制剥离外部同名头后再注入可信值；用 Unix 套接字对端凭证（SO_PEERCRED）或专用只读套接字限制来源；对写操作与热更/重启接口二次校验令牌，不能只凭这两个头放行。

### P1-2 下载器连接测试存在 SSRF + 明文密码外带（安全）

- 位置：`main.py:271-294,256-268,412-418`
- 现象：`POST /api/config/test-downloader` 直接取请求体的 host/port/username/password，host 仅做字符串拼接无 scheme/白名单/IP 限制，随后向该地址 POST 登录，data 里带已配置下载器的解密明文密码。
- 影响：攻击者可指定内网/任意地址让服务以应用身份探测（SSRF），更严重的是把 host 指向自己可控服务器即可套出下载器明文密码。叠加 P1-1 可被本机任意进程利用。
- 建议：仅允许 http(s)、拒绝环回/内网/链路本地地址，优先只用已保存配置的 host（不接受临时传入）；测试用占位密码或复用已存 host，绝不把已存明文密码发往请求体提供的地址；不回显目标响应体。

### P1-3 授权目录查询的 uid 越权枚举（安全）

- 位置：`backend/api/compat.py:573-596`
- 现象：`GET /api/accessible-dirs` 的 uid 可经 query 或 `x-trim-userid` 头任意指定，未校验是否等于当前登录用户，即以其向网关查询已授权目录并回显 paths。
- 影响：可遍历不同 uid 枚举其它用户授权给本应用的目录，泄露 NAS 目录结构（IDOR）；叠加 P1-1 本机任意进程可用。
- 建议：uid 只取网关注入的可信身份，忽略 query/客户端提供值；确需 query 时校验等于当前会话用户否则 403。

### P1-4 热更重启兜底引用未定义函数（后端功能·已核验）

- 位置：`hotfix.py:641`
- 现象：`return False, f"trim-cli 登录失败：{_trim_login_hint(result)}"` —— 全仓库搜索仅此一处，`_trim_login_hint` 无定义；且 `result` 在 644 行才赋值，此处未定义。
- 影响：在「无 appcenter-cli + trim-cli 无会话 + 凭据登录失败」支路上抛 NameError/UnboundLocalError，`/api/update/apply` 返回未捕获异常，用户拿不到「登录失败」提示，重启状态虽已写 failed 但原因链断裂。
- 建议：删除 `_trim_login_hint(result)` 调用，改为返回固定提示或 `_trim_cli_login` 的返回值；不引用尚未赋值的 `result`。

### P1-5 已完成番号被周期性反复退订（后端功能·已核验）

- 位置：`backend/services/download.py:827-840`；`db/conn.py:796-805,726-794`；`scrape_monitor.py:469-474`
- 现象：每次 `sync_states()`（每 30~60 秒一轮）遍历**全部** `completed_numbers()` 调 `del_sub_by_number` 退订，无「仅本次完成」标记；`del_sub_by_number` 也不检查 `auto_check`。
- 影响：已完成后用户重新订阅的番号，会在下一轮被静默删除；手动标记「不参与定时检查」的订阅同样被删。表现为订阅反复消失、无法重下。
- 建议：只在状态首次由非 completed 转 completed 的那轮退订；或 `del_sub_by_number` 增加 created_at > completed_at、auto_check=1 等过滤。

### P1-6 config.json 缺 sites 键即清空站点与凭据（后端功能·已核验）

- 位置：`config_store.py:333-334`（对照严格模式 291-300）
- 现象：宽松模式 `normalize_config_lenient` 用 `raw.get("sites", [])`，键缺失时传空列表；严格模式则沿用 `prev`。首次加载 prev 为空默认配置。
- 影响：config.json 因旧版本/手工编辑/新 schema 缺 sites 键时，站点及加密凭据在内存中被清空，随后任意 `store.update()` 把空 sites 持久化 → 站点配置永久丢失。
- 建议：改为 `raw.get("sites", prev.get("sites", []))` 与 btSources 同理，与严格模式一致；仅键存在且类型错误时才降级为空。

### P1-7 设置页改配置后关闭会静默丢改（前端）

- 位置：`settings/SettingsSheet.vue:135-149,153,168`；`settings/useDirty.js:26-28`；`components/ConfirmDialog.vue:38-58,64`
- 现象：返回、ESC、点遮罩、右上角「关闭」四条关闭路径都直接卸载面板；各面板只在 useDirty 计算 dirty 驱动悬浮保存条，无离开拦截。ESC 监听挂在 document，ConfirmDialog 无 keydown/不 preventDefault，按 ESC 会先关整个设置页，且其命令式 Promise 永不结算。
- 影响：改了缓存目录/刮削/代理等配置后按 ESC 或关闭即丢改且无提示；确认框 Promise 悬挂会卡死异步流程。
- 建议：关闭前读 dirty 快照并用 ConfirmDialog 二次确认；ESC 只交给最顶层弹层处理（ConfirmDialog 自行 preventDefault/stopImmediatePropagation 并结算 Promise）。

## 3. P2 建议项

### 安全

- **P2-1 密钥与密文同目录 + 明文降级** `core/secretbox.py:12,38-41,44-75,83-109`；`db/conn.py:989-1076`：db.key 与密文同在 DATA_DIR/keys，备份整体带走即全泄；encrypt 在密钥不可用/缺 cryptography/异常时静默返回明文，decrypt 把无 `v1:` 前缀值当明文返回。建议密钥移出密文目录并支持轮换，密钥不可用时应报错拒写而非明文落库。
- **P2-2 密钥由 machine-id + 固定 salt 派生** `crypto.py:22-45,48-63`；`config_store.py:256-274,394-409`：salt/上下文硬编码，读不到 machine-id 回退固定字符串；fnOS 上 `/etc/machine-id` 通常可读，本机同权进程可复现密钥解开 config.json。建议改用平台密钥环/独立随机密钥文件，移除固定 fallback。
- **P2-3 匿名图片代理白名单偏宽** `services/imgproxy.py:39-54,211-226,570-595,622-670`；`compat.py:44,2990-3042`：`/api/img` 挂无鉴权路由，url 客户端提供，靠 ALLOWED_HOSTS + 后缀匹配限 SSRF，白名单含 raw.githubusercontent.com 等通用域。逐跳校验已有纵深防御，直接打内网较难；建议后缀用标签边界规范化、通用域限路径前缀、解析 IP 拒绝私网/环回防 DNS rebinding、补速率与大小上限。

### 后端功能

- **P2-4 版本号语义双义** `config_store.py:295,325,350` 等：功能版本（VERSION/manifest/runtime-manifest/version.py 均 1.0.0）与 `get_config` 返回的 `CONFIG_VERSION=1`（schema 版本）同名不同义，normalize 每次强制覆写为 1，无迁移逻辑。建议拆成 schema_version/release_version 两个字段。
- **P2-5 自动生成的站点 id 可能串凭据** `config_store.py:104-145`：`_site_id` 对空/非法/重复 id 生成 `type_-n`，normalize_sites 再按此 id 从 prev 继承 apiKey/cookie；历史存在同 id 时会把 A 站凭据继承给新站点。建议自动 id 一律不继承旧凭据。
- **P2-6 一批无前端调用者的后端路由** `compat.py:1587,1797,1803,1811,1816,1821,2872,2889,2919`；`main.py:404,502,516,561`：`/tasks/search`、`/tasks/cancel`、`/queue/*`、`/remotes`、`/notices`、`/javdb/cache/clean`、`/api/search`、`/api/download/push|tasks` 等已 grep 确认无前端调用；`/api/config`、`/api/download/push` 与 compat 路由形成并行第二套写入口。建议确认后删除或标注「兼容专用」并加回归测试。
- **P2-7 btSources/rules 死配置 + site_cookie 死函数** `config_store.py:37,43,433`：BT 源实际走 DB kv `bt_sources`、评分实际走 `db.get_rule()`，config.json 里的 btSources/rules 改了不生效；site_cookie 仅测试调用。建议移除或标 deprecated 单向同步。
- **P2-8 刮削源白名单不一致** `config_store.py:24,211` vs `services/scrape.py:97`：config_store 白名单 javbus/jav321/javdb，会静默丢弃实际受支持的 avsox/avmoo。建议统一到同一常量，未知源返回 400。
- **P2-9 种子 hash 查找上限与台账覆盖** `services/download.py:235,256-282,387-434,672`：`_find_hash` 只取 qB 前 500 条并 sleep，sync_states 取 1000 条；同番号重复下载用 `ON CONFLICT DO UPDATE` 无条件覆盖 hash/state，旧种子成孤儿。建议统一 limit、优先用加种响应 hash、重复下载保留多 hash 台账。
- **P2-10 热更检查缓存掩盖失败 + 版本先写** `hotfix.py:306-318,417-426`：网络异常时 check_hotfix 返回上次成功结果，界面显示「已是最新」；apply_hotfix 重启前先把新清单写入 data_dir，重启失败后本地已记为新版本。建议兜底结果带 stale 标记并在 UI 提示；重启成功后再更新本地版本标记。

### 前端

- **P2-11 ConfirmDialog 不支持 ESC** `components/ConfirmDialog.vue:38-58,64-97`：对比 Sheet/Lightbox 均支持 ESC。建议补 keydown Escape → close() 并结算 Promise。
- **P2-12 Sheet/Lightbox ESC 事件链冲突** `Sheet.vue:43-45`；`Lightbox.vue:168-172`：document 冒泡先于 window，看大图按 ESC 会同时关灯箱与底层抽屉。建议 Sheet.onKey 增加 `if (e.defaultPrevented) return` 或统一顶层处理。
- **P2-13 目录选择器 SDK 未就绪/异常降级** `settings/useDirPicker.js:10-12,21-22,24`：本次刚恢复的原生选择器中，`getSdk()` 在 try 之外调用，构造异常会直接 reject 且四个调用方无 try/catch；同步读 `sdk.isStandaloneWeb` 未先 `await sdk.ready()`，首次点选可能误判环境。建议把 getSdk 纳入 try/catch 统一降级文案，判断前 await ready()。
- **P2-14 三个死 API 端点** `api.js:295-303,382`：`/bt/search_api`（回退 `/bt/search`）与 `/media-libraries` 后端全量路由无注册，前端也无组件调用；BT 搜索入口实际不可用。建议删除或补齐路由并做前后端联调。
- **P2-15 错误 toast 可达性** `store.js:13-20`；`App.vue:294-297,220`：错误 toast 无 role、容器仅 aria-live=polite，读屏用户不能及时感知保存/请求失败。建议按 kind 动态绑定 role：err 用 alert/assertive。

## 4. 部署运维维度（本次主审，已核验）

| 项 | 结果 | 证据 |
|---|---|---|
| 功能热更清单一致性 | 通过 | `gen_runtime_manifest.py --check`：64 文件、版本 1.0.0 一致 |
| 版本元数据一致性 | 通过 | VERSION/manifest/runtime-manifest/version.py 均 1.0.0 |
| 真机运行状态 | 通过 | appcenter-cli status = running |
| 监听方式 | 通过（符合设计） | uvicorn `--uds .../app.sock`，无 TCP 监听 |
| 部署文件哈希 | 通过 | ui=7ab25803…、backend/fnos_api.py=0386f645…，与仓库一致 |
| 网关权限 scope | 通过 | config/resource 含 trim.file.userAccess |
| 凭据脱敏 | 通过 | 真机日志 grep token/password/Bearer 命中 0；无调试标记残留 |

**运维 P2 项（4 项）**

- **OPS-1** 仓库内遗留 16 个 `.bak-*` 备份文件混入源码树，部分在热更清单覆盖目录内；当前未被纳入清单，但属隐患。建议确认无需回滚后清理并在 .gitignore 加 `*.bak-*`。
- **OPS-2** 真机 `/vol1/@appdata/teaching.bak-20261216-accessdirs` 与 `.bak-20261216-reinstall` 各约 80M，共约 160M 长期占用且散落旧凭据快照。建议确认数据完好后清理。
- **OPS-3** 真机 `/tmp/fnos_api_debug_a4f2.py`、`/tmp/fnos_api_clean_a4f2.py`、`/tmp/inspect_cfg.py` 调试脚本未清理，/tmp 全局可读。建议删除。
- **OPS-4** 真机安装目录内 `config/resource.bak-20261216-dirpicker` 等备份残留，可能被误读为当前生效配置。建议下次 FPK 重装时清除或手动删除。

## 5. 建议修复顺序

1. **先修 P1**：鉴权信任链（P1-1/2/3 一起处理）→ 热更兜底崩溃（P1-4）→ 配置/订阅数据丢失（P1-5/6）→ 设置页丢改（P1-7）。
2. **再清数据一致性**：P2-4/5/6/7/8/9/10，尤其死路由与双份配置，避免后续改动踩到并行写入口。
3. **最后做加固与整洁**：密钥存放（P2-1/2）、图片代理（P2-3）、前端可达性（P2-11~15）、运维残留（OPS-1~4）。
4. 本次审计全程只读，**未改任何源码、未部署真机**。任何修复落地后仍按惯例走「构建 → 182 项测试 → 部署真机 → 浏览器验证」。
