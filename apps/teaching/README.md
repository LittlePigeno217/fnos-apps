# 教材管理 for fnOS

教材管理 是部署在 fnOS 上的自用工程资料与媒体任务管理应用，提供多源检索、候选对比、下载任务推送、元数据刮削与归档整理。
后端 **Python / FastAPI**，前端 **Vue3 / Vite**，通过 fnOS 统一网关以 Unix Socket 挂载（`/app/teaching`）。
内部 slug 为 `teaching`，安装路径与数据目录保持不变，升级不会迁移或丢失数据。

> 本项目仅供个人学习、研究与自用维护，使用前请阅读
> [`../../docs/DISCLAIMER.md`](../../docs/DISCLAIMER.md)（免责声明与个人研究说明）。

## 版本体系（双版本）

| 版本 | 位置 | 当前值 | 说明 |
|---|---|---|---|
| FPK 版本 | `fnos/manifest` `version` | `1.0.0` | 固定安装包版本；日常功能更新走热更，不随功能版本递增 |
| 功能版本 | `apps/teaching/VERSION`（同步到 `server/version.py`） | `1.3.2` | 每次功能热更递增，设置页页脚与关于信息显示 |

> 运行时源码字面量：`fnos/app/server/version.py` 的 `VERSION = "1.3.2"` 与 `apps/teaching/VERSION` 保持一致，
> 由 `scripts/gen_runtime_manifest.py --app teaching` 同步进热更清单，保证 sha256 校验一致。

## 功能概览

底部 8 个页签，顺序为：**发现 / 广场 / 搜索 / 订阅 / 下载 / 片单 / 演员 / 设置**。

- **发现**：三行筛选「浏览 / 分区 / 分类」，滑动后筛选栏吸顶贴顶（`--main-pt` 负 top 归零），折叠为单行横滑加展开按钮；海报墙分页浏览。
- **广场**：三行筛选「站点 / 分区 / 分类」，题材按 `title_keyword` 标题关键词检索，支持 `role:158`、`c2:158` 与唯一裸 id `158`。
- **搜索**：首页化布局，搜索卡 + 快捷入口仅「题材」「以图搜片」两项 + 热门番号 / 热门题材；搜索后吸顶筛选条、海报结果与分页。
- **订阅**：统一 `PosterCard` 海报格式，「已入库」只在左下角规格行显示一次。
- **下载**：统一海报格式，提供暂停 / 开始 / 删除；不再显示「打开资源目录」按钮。
- **片单**：独立页面 `#lists`，含想看 / 看过 / 最近浏览 / 我的清单；发现页与搜索页派发 `teaching:go-lists` 跳转。
- **演员**：一级收藏演员列表，点开进二级作品史 / 档案卡（别名、作品总数、热门题材）与代表作品；热门题材 chip 与全站筛选 chip 同规格。「从演员榜挑选」弹窗直读本地日更缓存（每天自动预取 3 类 × 5 页落本地，源站失败兜底过期缓存），不再每次翻页打源站。
- **设置**：单页 9 分区（外观主题 / 下载器 / 订阅规则 / 刮削 / 翻译 / 媒体库 / PT 站点 / JavDB 与缓存 / 功能热更），顶部吸顶筛选栏 chip 跳转定位、滚动联动高亮，改动即时生效失败回弹；「下载器与保存位置」「订阅规则明细」两个面板各自直达；配置项规格与全站 chip / 输入框 / 行高令牌统一。

其他能力：

- 入库状态：folder 扫描根自动并入 fnOS 授权目录（无需手动配置媒体目录），影片放在任何已授权目录即可判定已入库。
- JavDB 命令行通道：二进制随热更清单分发，首次安装即可直接用检索、登录与 OCR 模型安装；用户手动放置到数据目录 `bin/javdb` 的版本优先。OCR 模型标识支持带命名空间斜杠（`ddddocr/common-old@r1`），安装模型成功后有明确提示。

- 标题翻译命中上游敏感内容拒答文本时判失败、不写缓存、换提示词或换源重试并回退原文；管理员接口 `POST /api/translate/cache/clean` 清理存量拒答行；前后端共用拒答规则。
- 订阅 / 下载台账中只有种子发布名的条目按番号补已缓存中文片名 `title_zh`，前后端过滤发布名不顶替片名。
- 认证与安全：403 与 401 语义分离（403 只清页面缓存、不清令牌）；官方隧道域 `fnconnect.net`、`5ddd.com` 同源放行；不添加 `X-Frame-Options` / `frame-ancestors` 拒帧头，确保 fnOS 桌面 iframe 可加载。

## 功能热更与自动重启

应用中心按 **FPK 版本** 判升级；日常功能更新走「热更」，不重装 FPK：

1. 开发侧：改代码 → 写好 `release-notes.json` → `python3 scripts/gen_runtime_manifest.py --app teaching <新版本号>` 生成 `runtime-manifest.json` → 提交推送。
2. 设备侧：应用内 `GET /api/update/check` 比对本地文件与远程清单 sha256；
   `POST /api/update/apply` 下载变更文件 → 逐文件 SHA-256 校验（失败换镜像重试一次）→
   写临时文件后原子替换 → 保存 `runtime-manifest.json` 到数据目录 → **自动重启**。
3. 重启优先用 `appcenter-cli`（root 免凭据，detached 执行 `stop; sleep 2; start`，本进程被杀不影响脚本）；
   找不到时回退 `trim-cli` 会话（fnOS 用户名/密码仅本次内存传递，绝不落盘或写日志）。
4. 重启失败时返回 `restarting:false` 并提示在应用中心手动重启。

界面入口：设置页「功能热更」，提供检查更新与立即热更按钮。

热更安全约束：清单仅从 GitHub raw 主源拉取（不走镜像，防止清单被劫持）；文件路径白名单仅
`server/` 与 `www/`；禁止 `..`、绝对路径；每文件 sha256 必须匹配，任一失败整体回滚。

### GitHub 令牌（可选能力，当前未启用）

代码中已预留 GitHub 令牌设置入口，用于**未来可选**的私人仓库热更（如私有分发渠道）。
当前项目仍以**公开仓库 + 热更**模式运行，**未启用私人仓库热更**，日常使用不需要填写任何令牌。
若将来启用该能力，令牌仅保存在本地加密配置中，不会随热更上传或写入日志。

## 目录与运行

```
apps/teaching/
├── VERSION                     # 功能版本单一事实源
├── README.md / CHANGELOG.md    # 现行说明与变更日志
├── release-notes.json          # 热更弹窗更新说明
├── runtime-manifest.json       # 热更清单（生成器产出，不手工改）
├── fnos/
│   ├── manifest                # FPK 版本固定 1.0.0，display_name=教材管理
│   ├── health.json             # 健康检查 path=/api/health
│   ├── cmd/ config/ wizard/    # 生命周期脚本与权限配置
│   └── app/
│       ├── server/             # Python 后端（FastAPI）
│       │   ├── main.py         # 入口：前缀剥离/鉴权/同源校验/API/静态托管
│       │   ├── config_store.py # 配置读写（白名单/原子写/自愈/凭据加密）
│       │   ├── crypto.py       # AES-256-GCM（scrypt 派生密钥）
│       │   ├── hotfix.py       # 功能热更 + 自动重启
│       │   ├── version.py      # VERSION 字面量（1.3.2）
│       │   └── requirements.txt
│       └── ui/                 # 后端托管静态入口（构建产物落点之一）
├── frontend/                   # Vue3 前端源码（Vite；npm test / npm run build）
│   ├── src/                    # views / components / settings / composables / styles
│   ├── tests/                  # node --test 前端测试
│   └── scripts/inline-build.mjs
├── tests/python/               # stdlib unittest（后端）
└── docs/                       # 现行文档、preview/ 与 archive/ 历史快照
```

运行时数据在 `TRIM_PKGVAR`（`/vol1/@appdata/teaching`）：`config.json`、`config.json.bak`、
`auth_token`、`runtime-manifest.json`、`patches/`、`venv/`、`app.log`。

- 依赖安装：`install_callback` / `upgrade_callback` 幂等创建 `$TRIM_PKGVAR/venv` 并
  `pip install -r server/requirements.txt`（默认清华镜像，可用 `TEACHING_PIP_INDEX` 覆盖）；失败仅告警。
- 服务：`cmd/main start` 在 `server/` 目录下 `python -m uvicorn main:app --uds <TRIM_APPDEST>/app.sock`，
  不监听 TCP；`status` 退出码 0=运行中 / 3=未运行。

## API

| 方法 | 路径 | 鉴权 | 说明 |
|---|---|---|---|
| GET | `/api/health` | 免 | 服务名 / 功能版本 / Python 版本 |
| GET | `/api/ui-version` | 免 | 前端版本信息 |
| GET | `/api/auth/verify` | 需 | 校验登录态 |
| GET | `/api/config` | 需 | 配置公开视图（凭据只回布尔标志） |
| PUT | `/api/config` | 需 | 部分更新配置 |
| POST | `/api/config/test-downloader` | 需 | qBittorrent 登录测试（密码不回传） |
| GET | `/api/update/check` | 需 | 检查功能热更 |
| GET | `/api/update/applied-notes` | 需 | 读取已应用版本更新说明 |
| POST | `/api/update/apply` | 需 | 应用热更并自动重启 |
| POST | `/api/update/restart` | 需 | 重启应用 |
| POST | `/api/search` | 需 | 检索 |
| GET | `/api/discover`、`/api/discover-cli`、`/api/discover-anon` | 需 | 发现页分类 / 账号 / 匿名轨道 |
| GET | `/api/pt-square`、`/api/pt-square/cover` | 需 | 广场列表与封面 |
| POST | `/api/pt-square/download` | 需 | 广场种子的下载 / 订阅推送 |
| GET | `/api/downloads`、`/api/downloads/resource-dir` | 需 | 下载台账与资源目录 |
| POST | `/api/downloads/pause`、`/api/downloads/resume`、`/api/downloads/remove` | 需 | 下载任务控制 |
| GET | `/api/subs`；POST `/api/subs/add`、`/api/subs/update`、`/api/subs/check` | 需 | 订阅列表与维护 |
| GET/POST | `/api/javdb/lists`、`/api/javdb/personal` 等 | 需 | 片单与个人只读列表 |
| POST | `/api/translate/cache/clean` | 管理员 | 清理翻译缓存中的拒答污染行 |

鉴权：`x-trim-userid` 非空视为网关已认证；否则可带 `Authorization: Bearer <data/auth_token>`。
写请求（POST/PUT/PATCH/DELETE）校验 Origin/Referer 与 Host 同源，跨站 403；无来源头的本地
socket 直连放行（身份头把关）。官方隧道域 `fnconnect.net`、`5ddd.com` 同源放行。
统一响应 `{ok:true,data}` / `{ok:false,error:{code,message}}`。

## 构建与测试

```bash
./scripts/update.sh teaching                       # 构建 FPK
python3 -m compileall -q apps/teaching/fnos/app/server
python3 -m unittest discover -s apps/teaching/tests/python -v
cd apps/teaching/frontend && npm test && npm run build
python3 scripts/gen_runtime_manifest.py --app teaching --check
```

当前基线：Python unittest 801 项通过（skipped=1）；前端 `npm test` 88/88 通过；`npm run build` 成功；清单 `--check` 通过（71 文件）。
