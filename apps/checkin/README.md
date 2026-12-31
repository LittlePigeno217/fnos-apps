# 自用签到（checkin）— fnOS micro_app（Python + Vue3）

后端 FastAPI（Python 3.12，仅监听 Unix Socket `/app/<name>` 统一网关），前端 Vue3/Vite 构建为单文件内联 HTML。依赖 NAS 的 `python312` 应用，Python 依赖安装到应用数据目录 `$VAR_DIR/pydeps`，不捆绑运行时。

当前为**分批迁移骨架**：已实现恩山无线论坛的新签到规则；易破解、定时补签、签到历史、飞书通知、应用内热更新仍待迁移（旧 Node 实现留在 `fnos/app/server/*.js` 作参考，不参与热更清单）。

## 恩山无线论坛新规则

- 新版不再有 `erling_qd` 签到插件；**每日登录即送 1 积分**，积分日志：`https://www.right.com.cn/forum/home.php?mod=spacecp&ac=credit&op=log`
- 手填 Cookie 或账号密码登录（formhash + loginhash，成功判据 `*_auth` Cookie）
- 从积分日志解析当日「每日登录 / 登录」类 +N 积分记录，核对当日积分变化；刚登录暂无记录时短暂等待复查一次
- 积分余额解析：`extcreditmenu` 优先，回退到「积分」数字
- 凭据沿用旧版 AES-256-GCM 加密（`enc:v1:<iv>:<tag>:<ct>`，密钥 `<数据目录>-keys/credential.key`），Python 与旧 Node 密文互通；接口只返回 `has_password` / `has_cookie` 布尔标记，不回传明文

## 版本语义

| 版本 | 位置 | 含义 |
|---|---|---|
| **功能版本（前端徽标）** | `apps/checkin/VERSION`（单一事实源）→ `runtime-manifest.json` 的 version | 热更清单版本；开发期保持 `2.1.7` |
| **fpk 版本** | `fnos/manifest` `version` | 安装包版本；固定 `1.0.0`（Python+Vue3 新基线，与旧 Node 版本区分）；纯热更模型 |

## 开发与构建

```bash
# 前端单文件构建（产物 fnos/app/ui/index.html）
cd apps/checkin/frontend && npm install && npm run build

# Python 单测
python3 -m unittest discover -s apps/checkin/tests/py -v

# 重生成热更清单 + 一致性校验
python3 scripts/gen_runtime_manifest.py --app checkin
python3 scripts/gen_runtime_manifest.py --app checkin --check

# 构建 fpk（可选）
./scripts/update.sh checkin             # 产物 dist/checkin_<fpk_version>_x86.fpk
```

## 发布流程（功能热更新）

1. 修改 `fnos/app/server/*.py` 或 `fnos/app/ui/*`
2. `python3 scripts/gen_runtime_manifest.py --app checkin <新版本号>`（禁止 `--bump`，显式给版本号；patch 位 < 10）
3. 校验：`python3 scripts/gen_runtime_manifest.py --app checkin --check`
4. 提交并推送（`runtime-manifest.json` 必须随代码提交）
5. 等 CDN 传播（1-3 分钟），应用内触发热更新并自动重启；热更脚本只推 Python 与 UI，不推 `pydeps`

## 部署到 NAS

```bash
scp dist/checkin_<fpk_version>_x86.fpk nas:/vol1/1000/
ssh nas "trim-cli app install-fpk --remote-path /vol1/1000/checkin_<fpk_version>_x86.fpk --accept-license --yes --custom-parameters '[]'"
```

## 构建合约（scripts/apps/checkin/）

| 脚本 | 作用 |
|---|---|
| `meta.env` | 构建合约（FILE_PREFIX / RELEASE_TITLE / DEFAULT_PORT / HOMEPAGE_URL / CATEGORY / POST_INSTALL_NOTE） |
| `scripts/update.sh` | 构建 → `dist/<file_prefix>_<fpk_version>_x86.fpk` + 自动重生成热更清单 |
| `scripts/gen_runtime_manifest.py` | 生成/校验热更新清单（按 `apps/checkin/runtime-files.json` 过滤） |
