# p115assistant 迁移 Python/FastAPI + Vue3（测试分支 test/python-vue）

> 本文件是执行蓝图，由 Hermes 写好交本机 claude 执行。分支：`test/python-vue`（基于 main `4831191`）。
> 本分支上 `apps/p115assistant` 整体换成 Python 后端 + Vue3 前端；**main 分支保持 Node 版不动**作为回退。
> 数据备份：`~/WorkSpace/Nas/p115assistant/Backups/20261219-054905/`（tar.gz + 79 个文件 SHA-256 清单）。
> 接口契约清单：`docs/migration/p115-action-contract.json`（74 个 action + 404 个 Server 方法名）。

## 0. 铁律

1. **不改既有数据格式**：`/vol1/@appdata/p115assistant/` 下全部文件名、JSON 字段、NDJSON 结构保持与 Node 版一致；Python 版必须能直接读写现有数据（含 `p115assistant_config.json` 里 Node 加密的 cookie/tokens/feishu_webhook/fnos_password、`records.ndjson`、旧 `p115assistant_*_records.json`、`shadow_items.json` 等）。
2. **不改对外接口**：74 个 `/action/<name>` 的 HTTP 方法、入参、返回 JSON 结构、状态码、错误信封与 Node 版逐字段一致；静态资源仍由后端托管，网关前缀 `/app/p115assistant` 处理逻辑一致。
3. **不丢功能**：Node 版所有业务（浏览/上传/STRM/302 取链与中转/签到/记录审计/影子账本/去重/清理/飞书通知/日志/热更）全部迁齐；不新增未要求的功能，不改变既有文案（Vue 前端页面文字与交互逐项对齐旧 index.html）。
4. **不做双轨**：不在同一分支并存 Node 与 Python 后端。旧 JS 文件随对应模块迁移完成即从工作树删除（git 历史保留）；迁移期间允许先删后用 git show 参考。
5. **不 git commit、不 git push**（由 Hermes 在验收后处理）。
6. 明文凭据不进代码、不进日志、不进测试夹具；用备份数据验证时只在本机临时目录操作，不写回 NAS。

## 1. 目录结构（照 teaching 先例）

```
apps/p115assistant/
├── VERSION                        # 保持 2.1.0 不动（平时不升版本）
├── fnos/manifest                  # FPK 版本 1.0.1 不动；install_dep_apps 由 nodejs_v24 改为去掉（Python 运行时自带）
├── fnos/cmd/                      # 启动脚本改 Python 版（照 apps/teaching/fnos/cmd/main）
├── fnos/app/server/
│   ├── main.py                    # FastAPI + uvicorn --uds app.sock，前置 /app/p115assistant 剥离、身份头、同源校验
│   ├── crypto.py                  # crypto.js 逐字节移植（115 p115cipher / pickcode / 配置加密）
│   ├── store.py                   # store.js 移植（配置/记录/历史/密钥文件，原子写+损坏备份）
│   ├── server.py                  # server.js 主业务（按域拆模块：client.py, records.py, shadow.py, ...）
│   ├── hotfix.py, update.py, ...  # hotfix.js/update.js/qrcode-encoder.js/... 同名对应
│   ├── runtime/                   # 内嵌 CPython 3.12 + site-packages（从 apps/teaching/fnos/app/server/runtime 复制）
│   └── requirements.txt
├── fnos/app/ui/                   # Vue 构建产物（由 frontend 构建覆盖写入）
├── frontend/                      # Vue3 源码（Vite，base:'./'，outDir ../fnos/app/ui，IIFE，target es2015）
│   ├── index.html package.json vite.config.js src/...
├── tests/                         # pytest（Python）；入口命令见 §5
└── runtime-files.json             # 热更清单发现策略（照 teaching：runtime/ 等排除，www/ 纳入）
```

参考先例（照抄其工程模式，不要改 teaching 本身）：
- `apps/teaching/fnos/cmd/main`（启动脚本 + 自带运行时 + LD_LIBRARY_PATH/PYTHONPATH + PID/socket）
- `apps/teaching/fnos/app/server/main.py`（FastAPI 中间件/前缀/静态/响应封装）
- `apps/teaching/fnos/app/server/hotfix.py`、`apps/teaching/runtime-files.json`、`apps/teaching/frontend/*`
- `scripts/gen_runtime_manifest.py` 已支持 `server/` `www/` 与 runtime-files.json 策略；`scripts/lib/build-app.sh` 已排除 `__pycache__`/`*.pyc`。

## 2. 硬兼容清单（逐项核对源码，不得凭印象）

- **HTTP/入口**（`main.js`）：`ACTIONS` 表 74 项原样保留方法+http method 校验；body 解析、`ok/error/gatewayError` 信封（`server.js` L190-215）；`/health` 或探活路径；请求日志与脱敏；socket 清理；错误兜底。
- **302 中转 / stream 监听**（`main.js` L560-800 与 `server.js` relay 相关）：`relay_port`（默认 3667，配置改动即重绑；`P115_RELAY_PORT` 兜底）、`HTTPS_STREAM_PORT=3668` 常量保留、限流桶、播放日志节流、Location 生成与 v1 开关、X-Trim 等头。
- **定时器**：签到时间窗、watcher（FileWatcher/StrmDeleteWatcher）、shadow、自动删除、去重等周期任务。
- **加密**（`crypto.js`）：p115cipher（RSA 模幂 + XOR 混淆、G_kts 表）、pickcode、配置字段加密/解密；**必须与 Node 版同输入同输出逐字节一致**（开发机有 node v22 可对照，旧 JS 在 git 里取）。
- **数据**（`store.js`, `records.js`, `record-model.js`, 各 ledger/state 模块）：所有文件（见备份清单：config/history/upload_records/strm_records/records.ndjson/conflicts/failures/shadow/cloud_index/checkin_ledger/auto_delete_runs/strm_*/upload_*/watcher_state/projection_state/redirect_secret/patches/...）格式与语义完全一致；原子写（tmp+rename）、损坏自动备份不回写、旧格式迁移逻辑照搬。
- **热更**（`hotfix.js`/`update.js`）：清单 URL（raw.githubusercontent.com + ghproxy 兜底）、白名单 `server/` `www/`、sha256 校验、备份到 `<data>/patches/backup/<ts>/`、失败回滚与 `rollback.json`、trim-cli 登录重启；安装路径映射改为 server/*.py 与 www/**。
- **通知/日志**（`notify.js`/`logs.js`）：飞书 webhook 加密存储与消息格式、日志轮转与 tail、脱敏。

## 3. 里程碑（按顺序做，每个里程碑要自己跑通再进入下一个）

- **M0 骨架**：复制 teaching 运行时为 `apps/p115assistant/fnos/app/server/runtime`；写 `main.py` FastAPI 骨架 + `cmd/main` 启动脚本 + 重写 `fnos/manifest`（去 nodejs_v24）；占位 `/action/*` 路由先能起服务、静态托管旧 ui。
- **M1 核心层**：`crypto.py`（配 Node 对照测试向量）、`store.py`、`record-model.py`、`records.py`、`logs.py`；用备份数据在本机 pytest 验证：读出 79 文件里全部配置/记录与 Node 版读结果一致（写一次性 Node 脚本 dump 对照，跑完删除）。
- **M2 业务层**：按域移植 `server.js` 全部 404 方法 + 其它模块（client.js 115 API、shadow、upload-incremental、intent-ledger、checkin-ledger、auto-delete-runs、cleanup、empty-dir-prune、strm-dir-state、retransfer-journal、rebuild-pending、limiter、notify、qrcode-encoder、hotfix、update）。每个域完成即删对应 JS 并补 pytest。
- **M3 业务层验收**：/action 路由全量接上；pytest 覆盖契约 74 action 的方法存在性与基本入参校验；用备份数据副本冒烟所有只读 action。
- **M4 Vue3 前端**：`apps/p115assistant/frontend` 用 Vue3 + Vite（照 teaching 配置：base './'、IIFE、target es2015、outDir ../fnos/app/ui、构建后内联脚本如需）；页面/交互/文案逐项对齐旧 `index.html`；`npm run build` 产物落到 `fnos/app/ui/`；删除旧 `index.html`/`qrcode.js`/`trimjs-web-app.js`（qrcode 用 npm 包）。
- **M5 测试**：旧 146 个 Node 测试的业务断言迁移为 pytest 重点集（不是逐行翻译，按域挑关键断言）；新增接口信封/加密/数据兼容测试；全部 pytest 通过。
- **M6 打包与清单**：`scripts/apps/p115assistant/meta.env` 不变；`fnos/manifest` 更新（desc 改 Python/FastAPI + Vue3）；`runtime-files.json`；`python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0` 生成清单并 `--check` 通过；`./scripts/update.sh p115assistant` 构建 FPK 成功（语法自检、无 JS 残留）。
- **M7 真机验证准备**：写 `docs/migration/p115-python-vue-verify.md`：本机启动（自带 runtime + uvicorn --uds + 数据副本）验证步骤与结果、NAS 换装/回退步骤。真机操作由 Hermes 执行，不自己连 NAS。

## 4. 验证（本机可做的都要做）

```bash
cd ~/WorkSpace/Projects/fnos-apps
# 语法
python3 -c 'import glob,pathlib; [compile(pathlib.Path(f).read_text("utf-8"), f, "exec") for f in glob.glob("apps/p115assistant/fnos/app/server/**/*.py", recursive=True)]'
# 单测（在 apps/p115assistant 下，用自带 runtime 或系统 python3 跑）
cd apps/p115assistant && python3 -m pytest -q
# 本机起服务冒烟（数据副本 + 临时 socket，不碰 NAS）
# 前端构建
cd apps/p115assistant/frontend && npm ci && npm run build
# 清单 + 构建
cd ~/WorkSpace/Projects/fnos-apps && python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0 && python3 scripts/gen_runtime_manifest.py --app p115assistant --check && ./scripts/update.sh p115assistant
```

## 5. 收尾交付

- 更新 `apps/p115assistant/README.md`（Python/FastAPI + Vue3 架构、目录、构建、热更映射）。
- 交接报告写到 `docs/migration/p115-python-vue-result.md`：完成项、剩余风险、未验证项（如实写）。
- 不要修改 main 分支、不要推送、不要碰 NAS。
