# p115assistant 迁移 Python/FastAPI + Vue3 —— 执行结果

分支：`test/python-vue`（基于 main `4831191`）。未提交、未推送、未连接 NAS。

## M0 骨架（完成）

- 复制 teaching 自带 Python 3.12 运行时到 `apps/p115assistant/fnos/app/server/runtime/`。
- 新增 `server/version.py`、`server/requirements.txt`、`server/main.py`（FastAPI + 网关前缀剥离 + 74 action 白名单 + 写端点身份/同源防线 + 同源校验 + 静态托管 + 匿名 302/stream 路径 + 独立 relay TCP 监听 + 生命周期后台调度）。
- 重写 `fnos/cmd/main`：自带 runtime + `uvicorn main:app --uds $TRIM_APPDEST/app.sock`，PID 文件、socket 清理、start/stop/status。
- 重写 `fnos/manifest`：去掉 `install_dep_apps = nodejs_v24`，desc 更新为 Python/FastAPI + Vue3；FPK 版本保持 `1.0.1`；`VERSION` 保持 `2.1.0`。
- 新增 `runtime-files.json`（server 递归 `*.py` 排除 `__pycache__`/`runtime/*`，ui 收录全部非 map）。

验证：
- `uvicorn --uds /tmp/p115-smoke.sock` 成功启动，socket 就绪；`GET /app/p115assistant/` 返回旧 UI 200；`GET /action/status` 返回 `{"success":true,...}`；未知 action 404「未知动作」；错误方法 405「方法不允许」；无 `X-Trim-Userid` 的 POST 403；合法 POST `save_config` 200；relay 端口 `/nope` 404 空壳信封。
- 用部署形态 `TRIM_APPDEST=... ./fnos/cmd/main start/status/stop` 验证通过（自带 runtime + 数据副本），停止时无取消异常。

## M1 核心层（完成）

新增 `crypto.py`、`store.py`、`records.py`、`record_model.py`、`logs.py`（均保留 JS 同名方法与 camelCase 别名）。

验证：
- **crypto 逐字节对照**：`rsa_encrypt`（默认 RSA_KEY 与自定义 rand_key）、`rsa_gen_key`、`rsa_decrypt`、`pickcode_to_id`/`to_id` 与 Node `crypto.js` 输出完全一致（固定向量写入 `tests/python/test_crypto.py`）。
- **Fernet 互操作**：Node 生成的密文（普通字符串与 tokens）Python 可解，Python 加密 Node 可解；输出无 padding base64url 格式一致。
- **备份数据 79 文件对照**：解压 `~/WorkSpace/Nas/p115assistant/Backups/20261219-054905/p115assistant_data.tgz` 到临时副本，按原数据目录路径解出 redirect secret 并按副本路径重新包装后，Python 与 Node 同时读取比对：
  - `getConfig`（44 键，含解密后的 cookie/tokens/fnos_password/feishu_webhook）：完全一致（3106 字节标准化 JSON）
  - `getUploadRecords`：5156 条，完全一致（1431256 B）
  - `getStrmRecords`：3013 条，完全一致（2110319 B）
  - `getUploadConflicts` / `getUploadFailures`：完全一致
  - `getHistory`：50 条，完全一致
  - `record_model.readRecords`、`legacyRecords`、`legacyAppLog`：完全一致
  - （对照用一次性 Node 脚本位于 `/tmp`，未进入仓库；未打印任何凭据）
- `pytest tests/python/test_crypto.py tests/python/test_store_data.py tests/python/test_record_model_logs.py` 全部通过。

## M2 业务层（完成）

按域拆分并完整移植原 `server.js` 全部模块与方法，方法名保持 JS 原名：

- `server_common.py`：常量/配置白名单/日志标签/时间与定时器兼容层/路径与 STRM sanitize 等。
- `server_core.py`（`CoreMixin`）：constructor 启动迁移、风控、115 客户端工厂、配置读写与校验、状态/登录/网盘浏览管理、本地上传配对、上传失败清单、文件监听同步。
- `server_intents.py`（`IntentsMixin`）：删除意图台账、投影/解析失败观测、影子账本、云媒体索引、监听启停、任务取消、上传扫描入口。
- `server_manage.py`（`ManageMixin`）：上传扫描执行/身份冲突、热更检查与应用、签到、STRM 配对管理、清理安全阀视图、待重建标记、联动删网盘状态/确认/反查、relay 地址推导。
- `server_strm_run.py`（`StrmRunMixin`）：STRM 同步、队列/任务/取消、配对运行、字幕/刮削侧车复制、清理安全阀、媒体/固定刮削清理、账本身份对齐、上传让位与恢复。
- `server_dup.py`（`DupMixin`）：查重扫描/执行/孤儿清理、抑制清单、队列/审计、重传事务、跳过原因留痕。
- `server_misc.py`（`MiscMixin`）：清理安全阀落盘、strm_once/upload_once、自动 STRM、302 签名/取链/stream 代理、历史/统一记录/日志、签到状态与调度。
- `server_watchers.py`（`FileWatcher`/`UploadWorker`）、`server_strmdelete.py`（`StrmDeleteWatcher`，含墓碑/基线/事件级 inode 校验/自动删除/轮询监听）。
- `client.py`、`limiter.py`、`notify.py`、`qrcode_encoder.py`、`hotfix.py`、`update.py`、`shadow.py`、`upload_incremental.py`、`strm_dir_state.py`、`intent_ledger.py`、`checkin_ledger.py`、`auto_delete_runs.py`、`retransfer_journal.py`、`rebuild_pending.py`、`cleanup.py`、`empty_dir_prune.py`。
- 已从工作树删除全部旧 Node 运行时文件（`fnos/app/server/*.js`、`package.json`）与旧 JS 测试。

验证：
- `python3 -m py_compile` 全部 Python 模块通过；`server.py` 聚合 6 个 mixin，导入与实例化通过。
- 与 Node 对照通过：qrcode 编码矩阵哈希一致、shadow 纯函数与 fixture 回放一致（8 条、状态分布与弱锚 4）、删除意图/墓碑/文件监听 inode 校验、清理安全阀三闸与集成拦截（20 个 stale 全保留）、STRM 全量/增量产物集合一致（3 个）、身份同步、上传失败重试/忽略、查重分组、签到账本、配置白名单、记录清空保今日签到、日志 v2 格式/去重。

## M3 业务层验收（完成）

- 契约 74 个 action 的 HTTP 方法/处理器名与 `docs/migration/p115-action-contract.json` 完全一致（pytest 精确比对）。
- 全量路由测试：74 个 action 错方法均 405；全部 POST 无网关头均 403；用模拟 client/notifier/hotfix 对 74 个 action 逐一请求，全部 200 且返回 `{success:bool,...}` 信封、无 500/未捕获异常。
- 用备份数据副本启动真实服务，只读 action 冒烟 24 项（get_config/status/check_login/upload_mappings/upload_status/upload_failures/watcher_status/strm_mappings/strm_status/strm_job/upload_conflicts/strm_delete_status/strm_state_compare/shadow_report/logs_list/history/log_tail/records/records_count/dup_report/dup_clear_preview/dup_queue/dup_suppress）全部返回 200 信封；`browse_local` 无参调用原本缺默认值导致 500，已在 `main._call_handler` 按 JS 语义补齐（无参传 None / 有默认参走默认），修复后返回业务错误信封。
- 静态托管、前缀剥离、跨站 CSRF 拒绝、官方隧道域放行、匿名 redirect Location 编码与 HEAD 空 body、stream 代理透传均通过测试。

## M4 Vue3 前端（完成）

- 新增 `apps/p115assistant/frontend/`：Vue3 + Vite + `@vitejs/plugin-vue`，配置与 teaching 对齐（`base:'./'`、IIFE、`target es2015`、`outDir ../fnos/app/ui`、单文件内联脚本）。
- `src/App.vue` 保留原页面完整 DOM 结构与全部 302 个 id；`src/styles/app.css` 原样迁移 CSS；`src/legacy.js` 迁移原主脚本与日志页 v2 逻辑，并把 333 个顶层函数挂到 `window` 供 inline handler 使用（Vue 模板中暂存为 `data-on*`，启动时还原原生事件属性）。
- 二维码改用 npm `qrcode` 绘制到 `#qrCanvas`；宿主 SDK 改用 npm `@trimjs/web-app` 设置 `window.TrimApp/trimApp` 并派发 `trimapp-ready`。
- `npm install` + `npm run build` 成功：89 modules，inline-build 产物为单文件 `fnos/app/ui/index.html`（442,445 字节），`fnos/app/ui/` 下无 `assets/`、`qrcode.js`、`trimjs-web-app.js`。
- 无头 Chromium 冒烟：Vue 挂载、boot 执行、`window.call/escapeHtml/showToast/confirmAction`、`trimApp`、账号菜单、二维码 240×240 渲染均正常。

## M5 测试（完成）

新增 `tests/python/`（pytest 与 unittest 双兼容）共 72 个用例：

- `test_crypto.py`：Node 固定向量逐字节对照。
- `test_store_data.py`：Fernet 互操作、配置加密/旧字段兼容/损坏备份拦截回写、原子写、上传记录/历史。
- `test_backup_compat.py`：本机存在 NAS 备份时自动解压到临时目录验证跨版本数据读取（不存在时 skip；本次实际执行通过）。
- `test_record_model_logs.py`：18 字段 schema/模板/toLegacy/迁移幂等/sink、日志格式/去重/存储清空。
- `test_server_domains.py`：配置白名单与保存校验、配对重叠护栏、上传失败重试/忽略、查重分组、清理安全阀、签到账本、记录清空保签到、logTail/logsList/logsClear、302 签名、STRM 缓存、台账写失败状态。
- `test_aux_modules.py`：限流、通知、空目录清理、二维码编码、影子纯函数、上传增量/目录状态、STRM 目录状态、删除意图/待重建/重传事务、自动删除轮次、启动清理、热更路径、client 纯函数。
- `test_strm_run_ops.py`：STRM 全量/增量一致性、清理安全阀集成、身份同步、STRM 反删监听（inode 校验/意图/墓碑/自动删除身份检查）、shadow fixture 回放。
- `test_main_http.py`：契约矩阵、静态与前缀、unknown/405、POST 安全头与 CSRF/隧道域、JSON 解析、query 传递、匿名 redirect/stream。
- `test_actions_contract.py`：74 action 路由方法约束、POST 网关头、模拟环境下全部 action 无 500、常见非法入参校验。

结果：**72 passed**（自带 runtime + pytest 与 `python3 -m unittest discover` 均 72 通过）。

## M6 打包与清单（完成）

- `fnos/manifest`：desc 改为 Python/FastAPI + Vue3；`install_dep_apps` 移除；版本保持 1.0.1。
- `runtime-files.json` 生效；`python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0` 生成清单：34 个文件（33 个 `server/*.py` + `www/index.html`），不含 runtime 与任何 `.js`。
- `python3 scripts/gen_runtime_manifest.py --app p115assistant --check` 通过（与仓库一致）。
- `./scripts/update.sh p115assistant` 构建成功：Python 语法自检通过，app.tgz 36M，产物 `dist/p115assistant_1.0.1_all.fpk`（35M），无 JS 残留。

## M7 真机验证准备（完成）

- 新增 `docs/migration/p115-python-vue-verify.md`（本机启动步骤与实测结果、NAS 换装/回退步骤）。
- 本机实测：复制部署形态到 `/tmp/p115-verify-app`（server+www），使用备份数据副本 `/tmp/p115-verify-data`，`./fnos/cmd/main start/status/stop` 均成功；通过 unix socket 访问 `/action/status` 显示已登录（`auth_mode=open`）、`get_config` 正常且不回传 cookie、首页 442,445 字节；停止干净无残留进程。

## 遗留与未验证项（如实）

- **真机 115 网络链路未实测**：扫码登录、上传秒传/分片、取链/stream 代理、热更下载与 trim-cli 重启、签到真实请求均未对真实账号/NAS 执行（按约束不连 NAS；client.py/hotfix.py 已做离线 mock 验证）。
- **取消/换装在真机的校验**：需按 `p115-python-vue-verify.md` 由 Hermes 执行；当前仅本机备份数据副本验证。
- **fs.watch 事件源**：Python 侧以轮询守护线程实现目录变化/删除监听（默认 0.5s 轮询 + 原有 300ms 防抖/10s 兜底），行为函数与 JS 的 `_onWatchEvent`/墓碑/意图链路一致，但不是内核 inotify 事件；极端高频变更场景延迟略高于 inotify。
- **前端构建依赖**：`npm install` 报告 2 个依赖告警（1 moderate / 1 critical，来自传递依赖），未强制升级，避免偏离 teaching 版本组合；正式发布前可按需 `npm audit` 评估。
- **旧 Node 测试非逐条翻译**：已按域挑选关键断言迁移为 pytest 核心集（72 条），未一一复刻 146 个前端源码文本断言（原 `index.html` 单文件结构已改为 Vue 构建产物，部分“源码文本 grep”类测试不再适用）。
- **运行时包大小**：自带 CPython 3.12 runtime 约 114MB（与 teaching 同模式），FPK 约 35MB。

## Hermes 独立复核与 NAS 真机验证（已完成）

复核（本机）：
- 自带 runtime + `/usr/bin/python3.12` 运行 `tests/python`：**72 passed**。
- `python3 scripts/gen_runtime_manifest.py --app p115assistant --check` 通过（34 文件，v2.1.0）。
- FPK 解包核对：`dist/p115assistant_1.0.1_all.fpk`（35M）内含自带 runtime（1717 个文件）、`www/index.html`，无 `.js`、无 `__pycache__`。
- 部署形态本机冒烟（备份数据副本 + 临时 socket）：status / upload_mappings / strm_mappings / records_count / upload_failures / history 正常，首页 442,445 字节。
- 修正 manifest changelog 一处错字（「浏览器」→「浏览」）。

NAS 真机（备份 → 换装 → 实测）：
- 换装前再次备份：数据目录 `Backups/20261219-054905/`；旧安装目录 `Backups/20261219-063241-pre-python/`（79+文件 SHA-256 校验一致）；旧 Node 回退包 `Backups/p115assistant_node_rollback_1.0.1.fpk`（main 分支构建，690KB）。
- `trim-cli install-fpk` 因本机 trim token 失效（errno 135168）不可用，改用等价的文件部署：停应用 → rsync 新 `server/`、`www/` 到 `/vol1/@appcenter/p115assistant/`（--delete 清掉旧 JS）→ 替换 `/var/apps/p115assistant/cmd/main` 与 `manifest` → chown p115assistant → 启动；`appcenter-cli status` = running。
- 实测（真机 socket，真实数据）：`status` 登录态正常（`authenticated=true`，`auth_mode=open`，user_id=2442750）；`get_config` 40 键与旧版白名单完全一致（cookie/tokens/fnos_password 不回传，webhook 掩码）；`upload_mappings`/`strm_mappings`/`upload_failures`/`history`/`records_count`(2000)/`upload_status`/`strm_status`/`watcher_status`(running)/`strm_delete_status`(3013 条快照)/`shadow_report`/`logs_list`/`dup_report`/`strm_state_compare`/`upload_conflicts` 全部 200 且数据与旧版一致；首页 442,445 字节；relay 端口 3667 正常监听；启动后日志无 error/traceback；应用数据目录无 `.corrupt-*` 文件；周期任务（自动检查 852 目录 / 3013 文件）正常运行。
- 已知限制：测试包的热更清单地址仍指向 main（Node 版），测试期间不要点「检查功能更新」；回退方式见 `p115-python-vue-verify.md` 第三节（重装 Node 回退 FPK 或恢复安装目录备份，数据格式兼容）。
