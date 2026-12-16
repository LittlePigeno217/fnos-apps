# 媒体管理器（9KG） for fnOS

媒体管理器（9KG） 是部署在 fnOS 上的自用工程资料与媒体任务管理应用，提供多源检索、候选对比、下载任务推送、元数据刮削与归档整理。
后端 **Python / FastAPI**，前端 **Vue3**，通过 fnOS 统一网关以 Unix Socket 挂载（`/app/avhelper`）。
内部 slug 仍为 `avhelper`，安装路径与数据目录保持不变，升级不会迁移或丢失数据。

> 本项目仅供个人学习、研究与自用维护，使用前请阅读
> [`../../docs/DISCLAIMER.md`](../../docs/DISCLAIMER.md)（免责声明与个人研究说明）。

## 版本体系（双版本）

| 版本 | 位置 | 当前值 | 说明 |
|---|---|---|---|
| FPK 版本 | `fnos/manifest` `version` | `1.0.0` | 固定安装包版本；日常功能更新走热更，不随功能版本递增 |
| 功能版本 | `apps/avhelper/VERSION`（同步到 `server/version.py`） | `0.4.1` | 每次功能热更递增，前端页脚与关于页显示 |

> 运行时源码字面量：`server/version.py` 的 `VERSION = "0.4.1"` 与 `apps/avhelper/VERSION` 保持一致，
> 由生成器同步进热更清单，保证 sha256 校验一致。

## 功能热更与自动重启

应用中心按 **FPK 版本** 判升级；日常功能更新走「热更」，不重装 FPK：

1. 开发侧：改代码 → `python3 scripts/gen_runtime_manifest.py --app avhelper --bump` 递增功能版本并
   生成 `runtime-manifest.json` → 提交推送。
2. 设备侧：应用内 `GET /api/update/check` 比对本地文件与远程清单 sha256；
   `POST /api/update/apply` 下载变更文件 → 逐文件 SHA-256 校验（失败换镜像重试一次）→
   写临时文件后原子替换 → 保存 `runtime-manifest.json` 到数据目录 → **自动重启**。
3. 重启优先用 `appcenter-cli`（root 免凭据，detached 执行 `stop; sleep 2; start`，本进程被杀不影响脚本）；
   找不到时回退 `trim-cli` 会话（fnOS 用户名/密码仅本次内存传递，绝不落盘或写日志）。
4. 重启失败时返回 `restarting:false` 并提示在应用中心手动重启。

界面入口：`我的` → `系统` → `关于` → `功能热更`，提供「检查更新」与「立即热更」按钮。

热更安全约束：清单仅从 GitHub raw 主源拉取（不走镜像，防止清单被劫持）；文件路径白名单仅
`server/` 与 `www/`；禁止 `..`、绝对路径；每文件 sha256 必须匹配，任一失败整体回滚。

### GitHub 令牌（可选能力，当前未启用）

代码中已预留 GitHub 令牌设置入口，用于**未来可选**的私人仓库热更（如私有分发渠道）。
当前项目仍以**公开仓库 + 热更**模式运行，**未启用私人仓库热更**，日常使用不需要填写任何令牌。
若将来启用该能力，令牌仅保存在本地加密配置中，不会随热更上传或写入日志。

## 目录与运行

```
apps/avhelper/
├── VERSION                     # 功能版本单一事实源
├── fnos/
│   ├── manifest                # FPK 版本固定 1.0.0，display_name=媒体管理器（9KG），install_dep_apps=python312
│   ├── health.json             # 健康检查 path=/api/health
│   ├── cmd/                    # 生命周期脚本（main/install/upgrade/...）
│   ├── config/                 # privilege(root) / resource(api-scope)
│   └── app/
│       ├── server/             # Python 后端（FastAPI）
│       │   ├── main.py         # 入口：前缀剥离/鉴权/同源校验/API/静态托管
│       │   ├── config_store.py # 配置读写（白名单/原子写/自愈/凭据加密）
│       │   ├── crypto.py       # AES-256-GCM（scrypt 派生密钥）
│       │   ├── hotfix.py       # 功能热更 + 自动重启
│       │   ├── version.py      # VERSION 字面量
│       │   └── requirements.txt
│       └── ui/                 # Vue3 前端源码（构建后为 www/）
└── tests/python/               # stdlib unittest
```

运行时数据在 `TRIM_PKGVAR`（`/vol1/@appdata/avhelper`）：`config.json`、`config.json.bak`、
`auth_token`、`runtime-manifest.json`、`patches/`、`venv/`、`app.log`。

- 依赖安装：`install_callback` / `upgrade_callback` 幂等创建 `$TRIM_PKGVAR/venv` 并
  `pip install -r server/requirements.txt`（默认清华镜像，可用 `AVHELPER_PIP_INDEX` 覆盖）；失败仅告警。
- 服务：`cmd/main start` 在 `server/` 目录下 `python -m uvicorn main:app --uds <TRIM_APPDEST>/app.sock`，
  不监听 TCP；`status` 退出码 0=运行中 / 3=未运行。

## API

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/api/health` | 免 | 服务名 / 功能版本 / Python 版本 |
| GET | `/api/config` | 需 | 配置公开视图（凭据只回布尔标志） |
| PUT | `/api/config` | 需 | 部分更新配置 |
| POST | `/api/config/test-downloader` | 需 | qBittorrent 登录测试（密码不回传） |
| GET | `/api/update/check` | 需 | 检查功能热更 |
| POST | `/api/update/apply` | 需 | 应用热更并自动重启 |

鉴权：`x-trim-userid` 非空视为网关已认证；否则可带 `Authorization: Bearer <data/auth_token>`。
写请求（POST/PUT/PATCH/DELETE）校验 Origin/Referer 与 Host 同源，跨站 403；无来源头的本地
socket 直连放行（身份头把关）。统一响应 `{ok:true,data}` / `{ok:false,error:{code,message}}`。

## 构建与测试

```bash
./scripts/update.sh avhelper                       # 构建 FPK
python3 -m compileall -q apps/avhelper/fnos/app/server
python3 -m unittest discover -s apps/avhelper/tests/python -v
```
