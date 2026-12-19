# 115网盘助手（p115assistant）— fnOS 应用

本地自研 fnOS 应用：115 网盘上传、STRM 生成（含刮削与字幕复制）、签到、302 中转播放、飞书通知。

当前版本（功能版本 `2.1.0`）已整体迁移为 **Python/FastAPI 后端 + Vue3 前端**，业务逻辑、74 个 `/action/<name>` 接口、302 中转监听与磁盘数据格式与 Node 版保持一致，可直接读写 `/vol1/@appdata/p115assistant/` 既有数据。

## 技术架构

| 层 | 位置 | 说明 |
|---|---|---|
| 生命周期脚本 | `fnos/cmd/main` | 启动/停止/状态；用包内自带 Python 3.12 运行时（`server/runtime/`）以 `uvicorn --uds` 监听 `$TRIM_APPDEST/app.sock` |
| 后端入口 | `fnos/app/server/main.py` | FastAPI；剥离网关前缀 `/app/p115assistant`、74 个 action 白名单路由与写端点防线、静态托管、匿名 302 中转路径与独立 relay TCP 端口、定时调度 |
| 核心业务 | `fnos/app/server/server.py` + `server_core.py` / `server_intents.py` / `server_manage.py` / `server_strm_run.py` / `server_dup.py` / `server_misc.py` | `Server` 按业务域拆分为 mixin；保持原 Node 方法名与行为 |
| 数据与账本 | `store.py`、`records.py`、`record_model.py`、`logs.py`、`upload_incremental.py`、`strm_dir_state.py`、`intent_ledger.py`、`checkin_ledger.py`、`auto_delete_runs.py`、`retransfer_journal.py`、`rebuild_pending.py`、`shadow.py` | JSON/NDJSON 文件格式、Fernet 密文、原子写与损坏保护完全兼容 |
| 115 客户端 | `client.py`、`crypto.py`、`limiter.py` | 扫码/Cookie/Open 授权、上传秒传与 OSS 分片、取链、改名/删除、签到；RSA/XOR 加密与 Node 版逐字节一致 |
| 其它模块 | `hotfix.py`、`update.py`、`notify.py`、`qrcode_encoder.py`、`cleanup.py`、`empty_dir_prune.py`、`server_watchers.py`、`server_strmdelete.py`、`log_rotate.py` | 热更（含 Python 清单/版本护栏）、备份回滚与 trim-cli 重启、飞书通知、二维码编码、启动清理、文件监听与 STRM 反向删除（共享单线程目录轮询）、日志 5MB 轮转与统一时间戳 |
| 前端源码 | `frontend/` | Vue3 `<script setup>` 组件化 + Vite（`base:'./'`、IIFE、`target es2015`、`outDir ../fnos/app/ui`）；`src/api.js` 集中全部 action 调用，`src/composables/` 按业务域管理状态/轮询/弹窗，`src/views/` + `src/components/` 渲染各页面；页面/交互/文案与原 `index.html` 对齐；二维码用 npm `qrcode`，宿主 SDK 用 `@trimjs/web-app` |
| 前端产物 | `fnos/app/ui/index.html` | 构建后内联的单个 HTML 文件（`www/index.html`）；重构说明见 `docs/migration/p115-frontend-vue-rewrite.md` |
| 测试 | `tests/python/` | pytest / unittest 风格用例（加密对照、数据备份兼容、接口契约、业务域回归） |
| 热更清单策略 | `runtime-files.json` | `server/` 递归收录 `*.py`（排除 `__pycache__`、`runtime/*`）；`ui/` 收录全部非 map 文件 |

## 数据格式（与 Node 版一致）

`/vol1/@appdata/p115assistant/` 下全部文件名、JSON 字段、NDJSON 结构保持不变，包括：

- `p115assistant_config.json`（配置，敏感字段为 Fernet 密文：cookie / tokens / fnos_password / feishu_webhook）
- `p115liteassistant_redirect_secret.json`（302 取链 secret，按数据目录路径派生的稳定密钥加密）
- `p115assistant_history.json`（执行历史）、`records.ndjson` / `records.migrated.json`、`checkin_ledger.ndjson`
- `p115assistant_strm_records.json`（STRM 记录）、`p115assistant_upload_records.json`、`p115assistant_upload_failures.json`、`p115assistant_upload_conflicts.json`（上传冲突）
- `strm_delete_intents.json`、`strm_delete_tombstones.json`、`strm_delete_baseline.json`、`strm_watch_snapshot.json`、`shadow_items.json`、`shadow_report.json`、`cloud_index_state.json`、`strm_cleanup_guard.json`、`logs/` 等

密钥派生、Fernet 密文格式、配置白名单与旧字段兼容（如 `strm_add_subtitles` → `strm_copy_sidecar`）与 Node 版一致。

## STRM 同步

STRM 同步除生成 `.strm` 外，会把云端同目录的**字幕与刮削元数据**实体复制到本地
STRM 同目录（开关「复制字幕和海报」，配置项 `strm_copy_sidecar`，默认开）：

- **字幕**：与媒体文件同目录同名的 `.srt/.ass/.ssa/.sup/.vtt`（播放器自动加载）。
- **刮削**：
  - 与媒体文件去扩展同名（大小写不敏感）的 `.nfo/.jpg/.png/.webp`；
  - Kodi/Emby/Jellyfin 风格固定刮削名：`movie.nfo`、`tvshow.nfo`、
    `poster.jpg/png`、`fanart.jpg/png`、`backdrop.jpg/png`、`folder.jpg/png`、
    `season*.jpg/png`、`season*-poster.jpg`、`season*-fanart.jpg`。
- 既有本地文件且大小一致时跳过；映射停用/删除时随 `.strm` 一并清理。

旧配置键 `strm_add_subtitles` 仍兼容读取（`true`/未设置均视为开启）。

## 版本双轨制（重要）

| 版本 | 位置 | 含义 |
|---|---|---|
| **功能版本** | `apps/p115assistant/VERSION`（单一事实源）→ 同步到 `runtime-manifest.json` 与 `server/version.py` | 应用内功能热更新版本；设置页「关于」组的版本徽标与「检查功能更新」按钮使用 |
| **FPK 版本** | `fnos/manifest` `version` → 构建注入 `config/bootstrap/p115assistant-version.env` | 安装包版本；固定 `1.0.0`（Python 版新基线，旧版需卸载保留数据后重装）。发布模型=纯热更，不走 fpk 升级（FPK 版本不随功能热更递增） |

**规则**：日常功能开发只升功能版本（改代码 → 生成清单 → 推送 → NAS `apply_hotfix`），无需频繁发 fpk；FPK 版本在纯热更模型下保持 `1.0.1`，若未来启用 fpk 升级通道按官方语义随发布递增。

## 热更新机制

- **清单**：`apps/p115assistant/runtime-manifest.json`（version / generated_at / files{安装相对路径: sha256, size}）
- **映射规则**（`hotfix.py` 的 `rawRel` 与 `gen_runtime_manifest.py` 同源）：
  - 安装 `server/*.py`（含子目录） ← 仓库 `apps/p115assistant/fnos/app/server/*.py`
  - 安装 `www/*` ← 仓库 `apps/p115assistant/fnos/app/ui/*`
- **下载源**：raw.githubusercontent.com 直连，失败自动回退 ghproxy.net / ghproxy.com 镜像（公开只读代码，无敏感）
- **安全**：路径白名单（仅 `server/` `www/`）+ 拒绝路径穿越；下载后 SHA-256 校验（与清单不符不落盘）
- **备份与失败处理**：替换前备份到 `patches/backup/<时间戳>/`（应用数据目录）；任一步失败（含 SHA-256 校验失败）时从备份回滚已替换文件，并写 `patches/rollback.json` 记录原因与回滚清单，避免新旧版本混合
- **生效**：应用功能文件后自动重启（后端）或刷新（前端）；设置页「关于」组的「检查功能更新」入口

## 构建与本地校验

```bash
# 1. 后端语法自检（仓库根）
python3 -c 'import glob,pathlib; [compile(pathlib.Path(f).read_text("utf-8"), f, "exec") for f in glob.glob("apps/p115assistant/fnos/app/server/**/*.py", recursive=True)]'

# 2. 单测（apps/p115assistant 下；可用自带 runtime 或系统 python3 跑）
cd apps/p115assistant
#   自带 runtime  + pytest：
RT="$PWD/fnos/app/server/runtime"
LD_LIBRARY_PATH="$RT/lib" \
PYTHONPATH="$RT/lib/python3.12:$RT/site-packages:/home/LittlePigeno/.local/lib/python3.12/site-packages" \
"$RT/python3.12" -m pytest -q
#   或无 pytest 时用 unittest：
PYTHONPATH=fnos/app/server python3 -m unittest discover -s tests/python -p 'test_*.py'

# 3. 前端构建（产物写入 fnos/app/ui/index.html，单文件内联）
cd frontend && npm ci && npm run build

# 4. 清单 + FPK 构建（仓库根）
python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
./scripts/update.sh p115assistant
```

> 新增运行时 Python 文件：`server/**/*.py` 自动被清单发现（排除 `runtime/*`、`__pycache__`），无需手动注册。

## 发布流程（功能热更，统一引擎）

```bash
# 1. 修改 fnos/app/server 或 frontend 源码并重新构建前端
# 2. 递增功能版本 + 同步 version.py + 生成热更清单（显式版本号）
python3 scripts/gen_runtime_manifest.py --app p115assistant <新版本号>
# 3. 构建（可选；纯热更可不做）+ 重生成清单
./scripts/update.sh p115assistant
# 4. 校验清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
# 5. 提交并推送（runtime-manifest.json 必须随代码一起提交）
git add apps/p115assistant && git commit && git push
# 6. 等 CDN 传播（1-3 分钟），NAS 上 POST /apply_hotfix → 自动重启
```

## 发布流程（fpk 安装包）

```bash
./scripts/update.sh p115assistant     # 产物 dist/p115assistant_<fpk_version>_all.fpk（fpk 版本取 manifest 实值）
scp dist/*.fpk nas:/tmp/
trim-cli app install-fpk /tmp/p115assistant_<fpk_version>_all.fpk --accept-license --yes --custom-parameters "[]"
```

## 安全边界（威胁模型）

> 以下描述的是当前**实际**具备的安全属性，供部署与风险评估参考，非承诺性保证。

- **凭据加密 = 混淆而非防护**：cookie / tokens / fnos_password / feishu_webhook 用 Fernet
  （AES-128-CBC + HMAC-SHA256）加密落盘，但密钥种子（`p115liteassistant_redirect_secret.json`，
  经 PBKDF2 派生密钥）与密文**同在一个数据目录**。对能读取该目录的本地攻击者，种子与密文
  同时可得，「加密存储」不构成实质保护。它只防「意外读取 / 备份被拖走明文」这类场景；
  真正的部署侧防护是数据目录权限最小化（`0o700`）与运行账号 root 化。
- **写端点防线**：所有 POST `/action/*` 要求 `X-Trim-Userid` 非空且 Origin/Referer 与 Host
  同源（官方远程隧道域 `*.fnconnect.net` / `*.5ddd.com` 豁免）；无来源头的本地 socket 直连仍受用户头约束。
- **302 播放中转暴露面**：`/redirect` 中转监听绑定 `0.0.0.0:<relay_port>`（默认 `3667`），对
  所在网段全部网卡开放。请求靠 **HMAC 签名 + 每 IP 60 req/60s 限流**保护，无用户名/密码认证
  （播放器直连取链的用例所需）。它不是开放代理（无有效签名不转发生效），但可被局域网内端口
  扫描探测。若 NAS 直连不可信网段（客用 Wi-Fi / 公网），建议在防火墙或路由器层面把
  `<relay_port>` 的入站访问限制到受信 VLAN / 网段。
- **`get_config` 不泄露敏感值**：响应只下发 `PUBLIC_CONFIG_FIELDS` 白名单字段，cookie /
  tokens / fnos_password 永不下发，feishu_webhook 掩码显示。

## 本地校验（清单）

```bash
# 清单与仓库一致性校验（发布前跑）
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
```

## 构建合约（scripts/apps/p115assistant/）

| 脚本 | 作用 |
|---|---|
| `meta.env` | 构建合约（唯一差异承载点：FILE_PREFIX / RELEASE_TITLE / DEFAULT_PORT / HOMEPAGE_URL / CATEGORY / POST_INSTALL_NOTE） |
| （统一引擎）`scripts/update.sh` | 构建 → `dist/<file_prefix>_<fpk_version>_all.fpk` + 自动重生成热更清单 |
| （统一引擎）`scripts/gen_runtime_manifest.py` | 生成/校验热更新清单（自动发现 + 双向映射校验；`--check` 模式供 CI） |

## 真机验证问题修复（2026-12-19）

依据 `docs/migration/p115-python-vue-realfunc-verify.md` 第四节完成全部修复（74 个 action 契约与数据格式不变）：

- **P0-1 监听线程爆炸**：`server_strmdelete.py` 用共享单线程 `_SharedDirPoller` 替换每目录一层的 `_DirPollWatcher`；每轮遍历全部监听目录（每批 64 个让出 GIL），复用原有 300ms 防抖与 `_handleSettledPath` 流程。
- **P0-2 热更清单护栏**：`hotfix.py` 校验清单必须为 Python 布局（`server/*.py` 且含 `server/main.py`，拒绝 Node `.js` 清单；`www/` 静态后缀白名单），`check_hotfix`/`apply_hotfix` 仅在清单版本高于本地 `VERSION` 时才视为可更新，`hotfixLastOk` 缓存绑定 URL/版本/schema 指纹，`restartApp` 补充 `/usr/trim/bin/appcenter-cli` 候选路径。
- **P1-1 访问日志脱敏**：`fnos/cmd/main` 给 uvicorn 加 `--no-access-log`，不再把 `sign`/`pickcode` 查询串写入 `app.log`。
- **P2-1 日志轮转与时间戳**：新增 `log_rotate.py`；`cmd/main` 导出 `P115_APP_LOG`，应用启动后统一 `print` 与 uvicorn 日志为 ISO 时间戳，每 60s 检查并在达到 5MB 时轮转为 `app.log` + `app.log.1`（通过 `dup2` 继续写新文件）。
- **P2-2 `log_tail` 参数**：`server_misc.py` 的 `logTail` 兼容 GET 查询字典入参（`limit`/`offset` 生效）并保留位置/关键字调用兼容。
- **P2-3 FileWatcher 防重入**：`server_watchers.py` 增加 `_tickBusy` 互斥，并把定时扫描改为完成后链式调度（`setTimeout`），避免慢扫描重叠。
- **P2-4 监听失败重开与停机清理**：`syncWatchTargets` 自动重开 `ok=False`/无句柄目录（错误日志 60s 节流）；`main.py` 停机清理统一停止 STRM 监听、`FileWatcher` 与 `_watchRetryTimer`。
- **P2-5 签到 source 规范化**：`checkinNow` 忽略非字符串/非法 `source` 并按 `manual` 走总开关与签到开关校验。

回归测试见 `tests/python/test_regression_fixes.py`（18 条），全套共 90 条通过。
