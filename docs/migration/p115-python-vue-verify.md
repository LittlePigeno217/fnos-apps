# p115assistant Python/FastAPI + Vue3 换装与回退验证指南

本文件对应 M7：本机验证步骤与实测结果、NAS 真机换装与回退步骤。真机操作由 Hermes 执行，本文档不包含任何自动连接 NAS 的动作。

## 一、本机验证（已完成）

### 1. 环境与数据副本准备

```bash
cd ~/WorkSpace/Projects/fnos-apps
# 备份数据只解压到临时目录，绝不写回 NAS；按原数据目录路径解开 redirect secret 后
# 为临时路径重新包装（Store 的稳定密钥由数据目录路径派生，与 Node 版一致）
# 备份源：~/WorkSpace/Nas/p115assistant/Backups/20261219-054905/p115assistant_data.tgz
# 临时副本：/tmp/p115-verify-data
```

### 2. 部署形态启动（自带 runtime + uvicorn --uds）

```bash
cd ~/WorkSpace/Projects/fnos-apps/apps/p115assistant
rm -rf /tmp/p115-verify-app && mkdir -p /tmp/p115-verify-app
cp -a fnos/app/server /tmp/p115-verify-app/server
cp -a fnos/app/ui /tmp/p115-verify-app/www

TRIM_APPDEST=/tmp/p115-verify-app TRIM_PKGVAR=/tmp/p115-verify-data ./fnos/cmd/main start
TRIM_APPDEST=/tmp/p115-verify-app TRIM_PKGVAR=/tmp/p115-verify-data ./fnos/cmd/main status
```

实测结果：

- `start` 退出码 0，生成 `/tmp/p115-verify-app/app.sock`（`srw-rw-rw-`），`status` 退出码 0。
- `curl --unix-socket /tmp/p115-verify-app/app.sock http://localhost/app/p115assistant/action/status`：
  `{"success":true,"data":{"authenticated":true,"auth_mode":"open","login_client_type":"alipaymini",...}}`。
- `get_config`：`success=true`，返回 44 项白名单配置（不含 cookie/tokens/fnos_password，webhook 掩码），`function_version=2.1.0`。
- `GET /app/p115assistant/`：HTTP 200，442,445 字节单文件前端。
- `stop` 退出码 0，日志显示 `Application shutdown complete`，无残留 `uvicorn main:app` 进程。

### 3. 本机只读接口冒烟（备份数据副本）

在数据副本上用 unix socket 请求只读 action：`get_config`、`status`、`check_login`、`upload_mappings`、`upload_status`、`upload_failures`、`watcher_status`、`strm_mappings`、`strm_status`、`strm_job`、`upload_conflicts`、`strm_delete_status`、`strm_state_compare`、`shadow_report`、`logs_list`、`history`、`log_tail`、`records`、`records_count`、`dup_report`、`dup_clear_preview`、`dup_queue`、`dup_suppress` 均返回 200 且 `{success: bool, message, data}` 信封。`browse_local` 无白名单环境变量时返回「没有可访问的本地目录」业务信封。

### 4. 自动化测试

```bash
cd ~/WorkSpace/Projects/fnos-apps/apps/p115assistant
RT="$PWD/fnos/app/server/runtime"
LD_LIBRARY_PATH="$RT/lib" \
PYTHONPATH="$RT/lib/python3.12:$RT/site-packages:/home/LittlePigeno/.local/lib/python3.12/site-packages" \
"$RT/python3.12" -m pytest -q
# 或无 pytest 环境：
PYTHONPATH=fnos/app/server python3 -m unittest discover -s tests/python -p 'test_*.py'
```

实测：72 passed；unittest 同样 72 OK。其中 `test_backup_compat.py` 在本机自动读取 NAS 备份到临时目录并验证跨版本配置/账本读取。

### 5. 清单与构建

```bash
cd ~/WorkSpace/Projects/fnos-apps
python3 scripts/gen_runtime_manifest.py --app p115assistant 2.1.0
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
./scripts/update.sh p115assistant
```

实测：清单 34 文件（33 个 `server/*.py` + `www/index.html`），`--check` 通过；构建产出 `dist/p115assistant_1.0.1_all.fpk`，Python 语法自检通过。

## 二、NAS 真机换装步骤（由 Hermes 执行）

1. **备份现状**（已有 `Backups/20261219-054905/`，换装前建议再取一次带时间戳备份，核对 SHA-256）：
   - 数据目录 `/vol1/@appdata/p115assistant/`（含 config/records/strm/upload 账本等）
   - 安装目录 `/vol1/@appcenter/p115assistant/`（旧 Node `server/*.js`、`www/`）
2. 上传新包并安装：
   ```bash
   scp dist/p115assistant_1.0.1_all.fpk nas:/tmp/
   trim-cli app install-fpk /tmp/p115assistant_1.0.1_all.fpk --accept-license --yes --custom-parameters "[]"
   ```
3. 启动后检查：
   - `curl --unix-socket /vol1/@appcenter/p115assistant/app.sock http://localhost/app/p115assistant/action/status` → `success=true`
   - `get_config` 能读到原有配置（cookie/tokens 解密成功、`authenticated=true`）；`upload_mappings` / `strm_mappings` / `upload_failures` / `history` / `records_count` 能看到既有数据。
   - 首页可打开，主题、导航、设置/日志/查重/STRM 页正常；二维码登录可生成。
   - 302 中转端口（默认 3667）监听正常，旧 `.strm` 链接可播放（v2 签名 + 旧 v1 默认拒绝，按配置 `redirect_allow_v1`）。
   - 数据目录未出现 `.corrupt-*` 新备份文件；未出现旧 JS 文件残留。
4. 功能抽查（建议低风险顺序）：状态/浏览目录、签到手动触发、STRM 增量同步（先只读比对再全量）、上传扫描（空源目录）、日志页与清空审计。

## 三、回退步骤（Node 版回退）

1. 停止服务（应用中心停止或 `./cmd/main stop`）。
2. 用备份恢复安装目录与数据目录（若新版本已产生新记录，先完整归档当前 `/vol1/@appdata/p115assistant/` 再恢复；新旧数据格式兼容，但回退时保留归档便于排查）：
   ```bash
   # 示例：恢复备份 tar 到临时目录核对后覆盖
   tar xzf /vol1/1000/p115assistant_backup_<TS>.tgz -C /vol1/@appdata/
   # 恢复旧安装目录（Node 版 FPK / 或旧 server/www 文件）
   ```
3. 安装旧版 FPK（main 分支构建的 Node 版 `p115assistant_1.0.1_all.fpk`），启动后确认 `action/status` 与配置读取正常。
4. 若仅需回退代码不换数据：数据文件格式完全兼容，可直接替换安装目录回 Node `server/*.js` + `www/`（注意 `fnos/manifest` 的 `install_dep_apps = nodejs_v24` 需回退，目标 NAS 需保留/重装 nodejs_v24 依赖）。

## 四、已知注意事项

- Python 服务必须使用包内 `server/runtime/`（`fnos/cmd/main` 已自动设置 `LD_LIBRARY_PATH` / `PYTHONPATH`）；不要用 NAS 系统 python 直接跑 `uvicorn`。
- 302 中转监听端口以配置 `relay_port` 为唯一权威；修改后需确认新端口已在防火墙/路由器放行（与旧版一致）。
- 真机若出现 115 风控/限流，请等待冷却后重试；本机未对真实账号执行写操作。
