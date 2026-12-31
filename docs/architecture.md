# fnos-apps 架构规划（原 FnOS-APP）

> 本文档是 fnos-apps 仓库结构（原计划名 FnOS-APP）的**唯一权威文档**。实现与本文档不一致时，以本文档为准；
> 若实现有合理理由偏离，必须改本文档并记录原因。
> 建立日期：2026-09-20。
>
> **修订说明（2026-09-25，对齐官方文档与现状）**：本文初稿描述的「全新独立仓库 FnOS-APP 与
> fnos-apps 并存、fnos-apps 只读参考源」为迁移期计划。**2026-09-20 起统一仓库落点即本仓库
> （fnos-apps）**，原 FnOS-APP 内容已并入，旧版归档 `Projects/archive/fnos-apps-20260920-184738/`
> （只读）。正文中「FnOS-APP」「并存」「只读参考源」表述按历史背景理解；结构/引擎/发布流程设计
> 部分仍为当前有效规范。开发/打包须同时符合 `docs/fnnas-app-requirements.md`（官方要求归纳，
> 冲突时以官方为准）。当前功能版本以 `apps/<slug>/VERSION` 为准（单一事实源）。
>
> **修订说明（2026-12-10，补 p115assistant 运行时架构）**：新增 §8，记录 p115assistant 的
> 进程结构、四条任务链、2.0.x 六个新模块（重传事务 / 上传增量 / 待重建标记 / STRM 目录状态 /
> 自动删除记录 / 签到账本）与数据文件地图。此前本文只描述仓库结构与发布引擎，运行时架构散落在
> `generated/` 的历史文档里。同时补充 `docs/path-convention.md`（路径写法约定）与
> `docs/p115assistant-handover.md`（交接文档）。

## 0. 背景与目标

参照 `fnos-apps` 现有应用更新机制，建立统一维护与更新 fnOS 应用功能的新仓库。
两条已确认的架构决策：

1. **单仓库落点**：统一维护仓库即本仓库 `fnos-apps`（GitHub `LittlePigeno217/fnos-apps`）；
   原计划的独立仓库 `FnOS-APP` 已并入本仓库，不再并存。
2. **统一单一更新引擎**：一份 `scripts/update.sh` 管所有应用（单应用 + all 两种模式），
   各应用仅保留 meta/配置差异（单一事实源），不再每应用一份重复的 update/build 脚本。

存量应用：
- `p115assistant`（115网盘助手，功能版本以 `VERSION` 为准）
- `checkin`（自用签到，功能版本以 `VERSION` 为准）

## 1. 顶层目录树

```text
fnos-apps/
├── apps/                        # 应用目录：只含应用自身与 meta 差异
│   ├── p115assistant/           # 115网盘助手
│   │   ├── VERSION              # 功能版本单一事实源（--bump 递增）
│   │   ├── runtime-manifest.json# 热更新清单（gen_runtime_manifest.py 生成，不手工改）
│   │   ├── README.md            # 应用说明（保真复制）
│   │   ├── CHANGELOG.md         # 变更记录（保真复制）
│   │   ├── fnos/                # FPK 包内容（manifest / app / cmd / config / ui / wizard / ICON*.PNG）
│   │   └── icon/                # 图标矢量源（icon.svg + render-icon.sh）
│   └── checkin/                 # 签到工具（结构同上，无 CHANGELOG/icon）
├── shared/                      # 通用生命周期框架（cmd + wizard，原样复制自 fnos-apps）
│   ├── cmd/                     # install/upgrade/uninstall/config 生命周期回调
│   └── wizard/                  # 向导模板
├── scripts/                     # 统一引擎 + 打包器 + 公共库
│   ├── update.sh                # ★ 统一更新引擎（<app> | all | list）
│   ├── build-fpk.sh             # 通用 fpk 打包器（shared 打底 + app 覆盖；原样复制）
│   ├── gen_runtime_manifest.py  # ★ 统一热更清单生成器（--app 参数化，唯一事实源）
│   ├── new-app.sh               # 新应用脚手架（适配统一引擎的新结构）
│   ├── lib/
│   │   └── build-app.sh         # ★ 公共构建函数：生成 app.tgz（server+www+ui+config+bootstrap env）
│   └── apps/
│       ├── p115assistant/
│       │   ├── meta.env         # 构建合约（唯一差异承载点）
│       │   ├── get-latest-version.sh   # 保留参考（旧式上游解析；统一引擎不使用）
│       │   ├── release-notes.tpl       # 保留参考（旧式发布模板；统一引擎不使用）
│       │   └── *.test.js        # 应用级测试（STRM 作业/播放回退/反向删除/侧车、上传事件循环）
│       └── checkin/
│           ├── meta.env         # 构建合约
│           └── *.test.js        # 应用级测试（编辑器往返、NewAPI 上游/供应商、存储迁移）
├── docs/                        # 规范、待办与历史归档
│   ├── README.md                # docs 索引（当前规范 / 待办 / 历史）
│   ├── architecture.md          # ★ 本文件
│   ├── add-app.md               # 新增应用操作指南
│   ├── fnnas-app-requirements.md    # fnOS 官方开发要求归纳（冲突时以官方为准）
│   ├── p115assistant-strm-play-chain.md    # STRM 播放链权威说明
│   ├── p115assistant-strm-remote-guide.md  # 外网自建反代播放指引
│   ├── p115assistant-handover.md  # p115assistant 交接文档（版本以 `VERSION` 为准）
│   ├── path-convention.md       # 源码/部署/数据/脚本路径写法约定
│   ├── open-items.md            # 未修问题清单（当前待办）
│   └── archive/                 # 历史归档（只作留存，不按它核对现状）
│       ├── migration-baseline.md        # 迁移基线快照（迁移已完成，数字失效）
│       ├── checkin-center-redesign.md   # 签到中心重构方案（主体已落地）
│       ├── checkin-ux-design.md         # 签到页交互设计稿（视觉方案已推翻）
│       └── audit-20260921.md            # 2026-09-21 全量审计快照
├── dist/                        # 构建产物（.fpk），不入 Git
├── README.md                    # 仓库总览 + 快速开始
├── AGENTS.md                    # AI 协作规范与项目强制规则
└── CONTRIBUTING.md              # 贡献指南（指向 docs/add-app.md）
```

## 2. 目录/文件职责表

### 2.1 `apps/<slug>/`（应用目录）

| 目录/文件 | 职责 | 该放什么 | 不该放什么 |
|---|---|---|---|
| `apps/<slug>/fnos/` | FPK 包内容 | `manifest`、`app/{server,ui}` 运行时、`cmd/` 生命周期覆盖、`config/` 权限声明、`ui/` 桌面配置、`wizard/` 向导、`ICON*.PNG` | 构建脚本、临时文件 |
| `apps/<slug>/VERSION` | **功能版本单一事实源** | 纯版本号 `x.y.z`（无换行后空白），`--bump` 递增 | 其他任何内容 |
| `apps/<slug>/runtime-manifest.json` | 热更新清单 | 由 `gen_runtime_manifest.py` 生成 | 手工修改 |
| `apps/<slug>/README.md` / `CHANGELOG.md` | 应用说明与变更记录 | 应用自身文档 | 仓库级文档 |
| `apps/<slug>/icon/` | 图标矢量源 | `icon.svg` + `render-icon.sh` | 构建产物 |
| `apps/<slug>/update_<slug>.sh` | ❌ 不允许存在 | — | 每应用更新脚本（统一引擎替代） |

### 2.2 `shared/`（通用生命周期框架）

| 目录 | 职责 | 该放什么 | 不该放什么 |
|---|---|---|---|
| `shared/cmd/` | fnOS 生命周期回调（install/upgrade/uninstall/config 的 init 与 callback、main、common、installer） | 通用脚本，`build-fpk.sh` 打底 | 应用私有逻辑 |
| `shared/wizard/` | 向导模板 | 通用安装向导（uninstall） | 应用定制向导（放 `apps/<slug>/fnos/wizard/`） |

### 2.3 `scripts/`（引擎与工具）

| 目录/文件 | 职责 | 该放什么 | 不该放什么 |
|---|---|---|---|
| `scripts/update.sh` | **统一更新引擎**：`<app> \| all \| list` | 公共流程编排（见 §5） | 应用构建逻辑 |
| `scripts/build-fpk.sh` | 通用 fpk 打包器 | shared 打底 + app 覆盖 → `.fpk` | 版本管理逻辑 |
| `scripts/gen_runtime_manifest.py` | 统一热更清单生成器（`--app <slug>` 参数化） | 清单 sha/size 计算、VERSION 读写、源码字面量同步 | 应用私有常量 |
| `scripts/new-app.sh` | 新应用脚手架 | 生成符合本架构的目录与 meta.env 模板 | 生成 update/build 脚本 |
| `scripts/lib/build-app.sh` | 公共 app.tgz 构建函数 | 由 `update.sh` source 调用 | 独立执行入口 |
| `scripts/apps/<slug>/meta.env` | **各应用构建合约（唯一差异承载点）** | FILE_PREFIX / RELEASE_TITLE / DEFAULT_PORT / HOMEPAGE_URL / CATEGORY / POST_INSTALL_NOTE / VERSION_ENV（可选） | 构建逻辑 |
| `scripts/apps/<slug>/` 其他 | 应用私有无逻辑差异 | get-latest-version.sh / release-notes.tpl 等保留参考 | build.sh / gen 脚本（已收敛） |

### 2.4 `docs/` 与根文档

| 文件 | 职责 |
|---|---|
| `docs/architecture.md` | 仓库结构唯一权威文档（本文件） |
| `docs/archive/migration-baseline.md` | 迁移基线快照 + 迁移后对比结果（已归档） |
| `docs/add-app.md` | 新增应用操作指南 |
| `README.md` | 仓库总览、目录布局、快速开始（构建/更新/新增应用/发布流程） |
| `AGENTS.md` | AI 协作规范与项目强制规则 |
| `CONTRIBUTING.md` | 贡献指南（指向 add-app.md） |

### 2.5 `dist/`

| 目录 | 职责 |
|---|---|
| `dist/` | 构建产物 `.fpk`，**不入 Git**（.gitignore 忽略）；保留当前构建结果 |

## 3. 命名规范

### 3.1 应用 slug

- 小写字母数字 + 连字符：`^[a-z0-9]+(-[a-z0-9]+)*$`。
- 目录名与 slug 一致：`apps/<slug>/`、`scripts/apps/<slug>/`。
- 存量应用 slug：`p115assistant`、`checkin`（已确认，不可改）。

### 3.2 manifest 字段规范（`apps/<slug>/fnos/manifest`）

| 字段 | 语义 | 规范 |
|---|---|---|
| `appname` | 安装包应用名 | = slug，`^[a-z0-9-]+$` |
| `display_name` | 桌面显示名 | 人类可读中文名 |
| `version` | **FPK 版本**（安装包维度） | 随 fpk 发布递增，**非强制 `1.0.0`**（fpk 升级只认「版本号高于已安装」）；功能热更走功能版本，不走 fpk 升级。**纯热更模型下当前保持 manifest 实值不递增**（p115assistant `1.0.0`、checkin `1.0.0`、`teaching` `1.0.0`；p115assistant 为 Python 版新基线，旧版需卸载保留数据后重装；不随功能热更变更为 VERSION，避免 fpk 版本漂移）；若启用 fpk 升级通道则按官方语义递增 |
| `platform` | 目标平台 | `all` |
| `distributor_url` | 分发渠道 | `https://github.com/LittlePigeno217/fnos-apps`（当前统一仓库远端） |
| `maintainer_url` | 维护者主页 | `https://github.com/LittlePigeno217`（保留） |
| `checksum` | app.tgz 校验 | 构建时由 build-fpk.sh 写入 |

### 3.3 fpk 文件名模式

- 由 `build-fpk.sh` 生成：`<appname>_<manifest_version>_<platform>.fpk`
- `manifest_version` 直接取应用自身 `fnos/manifest` 的 `version`，随 fpk 发布递增，
  **不强制 `1.0.0`**（`scripts/update.sh` 读 manifest 实值并原样传入 `build-fpk.sh`）。
- 本仓库 file_prefix 与 slug 一致（`FILE_PREFIX=<slug>`）；若某应用需要不同前缀，
  在 meta.env 的 `FILE_PREFIX` 声明，dist 产物命名遵循 `<file_prefix>_<ver>_all.fpk`。

### 3.4 热更 tag 前缀模式（未来 GitHub Release 约定）

- 格式：`<slug>/v<feature_version>`，例如 `p115assistant/v1.0.4`、`checkin/v1.0.6`。
- 应用内 `update.js` 的 `UPDATE_REPO` 与 tag 前缀由应用自身维护；当前**仅 checkin 的 Node 版遗留 `update.js` 仍保留**
  `UPDATE_REPO`（`apps/checkin/fnos/app/server/update.js`；checkin 2.1.8 已迁移 Python+Vue3 运行时，
  该 JS 文件不再参与运行）。**p115assistant 的 `update.js` 已无 `UPDATE_REPO`**（FPK 自更新 2026-09-21 下线，
  仅剩 trim-cli 会话能力），两应用的 FPK 升级只走应用中心。
- 上述 tag 前缀是启用 GitHub Release 时才生效的约定，当前未接入发布通道。

### 3.5 VERSION 与 runtime-manifest.json 约定

- `apps/<slug>/VERSION`：功能版本单一事实源（热更发布 `--bump` 递增）。
- `apps/<slug>/runtime-manifest.json`：热更清单，`version` 字段与 VERSION 一致，
  由 `gen_runtime_manifest.py` 生成与校验。
- 运行时源码字面量：`store.js` 的 `version` 与 `ui/index.html` 的版本徽标必须与 VERSION 一致
  （`--bump`/显式版本自动同步，保证热更 sha 校验收敛）。`update.js` 已无版本字面量——
  `gen_runtime_manifest.py` 里针对 `CURRENT_VERSION` 的替换规则对当前代码永不命中，会静默跳过。

## 4. 通用模板

### 4.1 新应用脚手架（`scripts/new-app.sh` 输出结构）

```text
apps/<slug>/
├── VERSION                  # 初始 0.0.1
├── fnos/
│   ├── manifest             # appname/display_name/version=<fpk_version>/...（见 3.2）
│   ├── app/server/          # 后端运行时（Node 源码，入口 main.js）
│   ├── app/ui/              # 前端运行时（打包进 www/）
│   ├── ui/config + images/  # 桌面入口配置
│   ├── cmd/                 # 生命周期覆盖（可留空由 shared 打底）
│   ├── config/{privilege,resource}
│   ├── wizard/              # 向导（可留空由 shared 打底）
│   └── ICON.PNG / ICON_256.PNG
├── README.md                # 应用说明
└── CHANGELOG.md             # 变更记录
scripts/apps/<slug>/
└── meta.env                 # 构建合约
```

### 4.2 meta.env 模板与字段含义

```bash
# <slug> 构建合约（本地项目，无外部上游 release）
FILE_PREFIX=<slug>                          # dist 产物文件名前缀（默认 = slug）
RELEASE_TITLE="应用显示名"                   # 发布标题
DEFAULT_PORT=0                              # 默认端口（0 = 不暴露端口，micro_app——见官方要求 §1 说明）
HOMEPAGE_URL=https://github.com/LittlePigeno217/fnos-apps
CATEGORY=media                              # 应用分类（media/utility/tool…）
POST_INSTALL_NOTE="安装后的操作提示"          # 安装完成引导文案
# VERSION_ENV=<SLUG>_VERSION                # 可选：版本 env 变量名，默认 `<SLUG_UPPER>_VERSION`
```

### 4.3 manifest 模板

```text
appname         = <slug>
version         = <fpk_version>    # FPK 版本：随 fpk 发布递增，非强制 1.0.0
display_name    = <display_name>
platform        = all
maintainer      = LittlePigeno
maintainer_url  = https://github.com/LittlePigeno217
distributor     = LittlePigeno
distributor_url = https://github.com/LittlePigeno217/fnos-apps
os_min_version  = 1.2.0401
install_dep_apps = nodejs_v24   # 运行时依赖（: 分隔，> 声明最低版本）；本仓库两应用均声明 nodejs_v24，漏写会导致安装后缺解释器启动失败
desktop_uidir   = ui
desktop_applaunchname = <slug>.main
service_port    = 0
checkport       = false
ctl_stop        = true
micro_app       = true    # 实测字段：官方文档未收录但装机验证有效（勿盲目移除）
desc            = <应用描述>
source          = thirdparty
changelog       = <面向用户的简洁更新说明>
checksum        =
```

### 4.4 新增应用操作指南

见 `docs/add-app.md`（也是 CONTRIBUTING.md 的主体）。

## 5. 统一更新引擎设计（`scripts/update.sh`）

### 5.1 用法

```bash
./scripts/update.sh list          # 列出已注册应用（apps/<slug>/fnos/manifest 存在）
./scripts/update.sh <slug>        # 构建单个应用
./scripts/update.sh all           # 构建全部应用
./scripts/update.sh help          # 帮助
```

### 5.2 版本来源（单一事实源）

| 版本 | 来源 | 用途 |
|---|---|---|
| FPK 版本 | `apps/<slug>/fnos/manifest` `version` | 构建 fpk 时直接采用 manifest 实值（**非强制 `1.0.0`**） |
| 功能版本 | `apps/<slug>/VERSION` | 生成热更清单（**不**覆盖 VERSION 文件） |

> 与旧 `update_<app>.sh` 的差异：旧脚本把 manifest 的 FPK 版本（1.0.0）直接传给
> `gen_runtime_manifest.py`，会把功能版本**误覆盖为 1.0.0**（潜在回归 bug）。
> 新引擎构建流程只读 VERSION 文件生成清单，绝不写 VERSION；递增只能通过
> `gen_runtime_manifest.py --bump`（发布流程）。

### 5.3 公共流程（单应用）

```text
1. 校验应用注册（apps/<slug>/fnos/manifest 存在；scripts/apps/<slug>/meta.env 存在）
2. 读取 meta.env（FILE_PREFIX 等）
3. 读取 FPK 版本（manifest version，直接采用，不强制 1.0.0）
4. 读取功能版本（apps/<slug>/VERSION）
5. 调 scripts/lib/build-app.sh 的 build_app_tgz()：
      server ← fnos/app/server;  www ← fnos/app/ui
      ui ← fnos/ui;  config ← fnos/config
      写 config/bootstrap/<slug>-version.env（<SLUG>_VERSION=<fpk_version>）
      不向源码注入版本；node --check 语法自检（node 在 PATH 时）
      → 仓库根 app.tgz（用完即删）
6. cd 仓库根 → scripts/build-fpk.sh <app_dir> app.tgz <fpk_version>
      → 产出 <slug>_<fpk_version>_all.fpk（build-fpk.sh 自取 appname/platform 命名）
7. mv 产物 → dist/<file_prefix>_<ver>_all.fpk
8. rm app.tgz（中间产物不留在仓库根）
9. python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage]
      # runtime-stage.json 存在时自动/必须加 --dual-stage：主清单固定过渡版 + latest 清单为功能版本
10. python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage] --check
      # 双清单：主清单版本 == 过渡版且无 >8MB 文件、latest 版本 == VERSION、两份 sha/size 与仓库一致
```

### 5.4 各应用差异如何表达（meta.env）

- FILE_PREFIX / RELEASE_TITLE / CATEGORY / POST_INSTALL_NOTE → meta.env 字段。
- 版本 env 变量名（`P115ASSISTANT_VERSION` / `CHECKIN_VERSION`）默认由 slug 推导
  （`<SLUG_UPPER>_VERSION`），如有个别差异用 meta.env `VERSION_ENV` 覆盖。
- 其余全部收敛进引擎/公共库，per-app 只留 meta.env（与可选参考脚本）。

### 5.5 脚本收敛边界（per-app 只剩 meta.env 与参考脚本）

- **per-app `build.sh` 已移除**：早期每个应用各有一份 `build.sh`（p115 固定 1.0.0 强校验、
  checkin 可覆盖版本并注入源码版本），现均已删除；构建统一走 `scripts/lib/build-app.sh` 的
  `build_app_tgz()`（由 `update.sh` source 后调用），行为规范为「FPK 版本取 manifest 实值
  （非强制 1.0.0）+ **不向运行时源码注入版本**」。
  历史结论留此备查：旧 checkin `build.sh` 会把 FPK 版本 sed 进 `store.js`/`update.js`，导致
  **安装后源码与 runtime-manifest（按源码原样 sha）永久不一致**，热更永远提示「有更新」；
  统一后以仓库源码字面量（= 功能版本）为准，热更可收敛。
- **gen_runtime_manifest.py 已收敛为单一公共脚本**（`--app` 参数化）。四个私有常量
  （ROOT / MANIFEST_PATH / VERSION_FILE / VERSION_ENV）均可由 slug 推导，无需 per-app 副本。
- **保留 per-app 参考脚本**：`scripts/apps/p115assistant/{get-latest-version.sh,
  release-notes.tpl}` 为旧式上游解析/发布模板参考，统一引擎不使用，仅存档参考（不重复逻辑）；
  `scripts/apps/<slug>/` 下另有应用级 `*.test.js`，不参与构建。

## 6. 统一发布流程设计（`docs/update-flow.md` 并入本文）

### 6.1 功能热更发布全链路

```text
改代码 → gen_runtime_manifest.py --bump
       → （VERSION +1，同步 store.js/update.js 字面量）
       → update.sh <slug>（构建 fpk + 重生成清单）
       → gen_runtime_manifest.py --check
       → 提交推送 → 应用内「检查功能更新」
```

对应命令：

```bash
# 1. 完成代码改动后，递增功能版本并同步源码字面量
python3 scripts/gen_runtime_manifest.py --app p115assistant --bump
# 2. 构建（fpk + 清单重生成）
./scripts/update.sh p115assistant
# 3. 校验清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
# 4. 提交推送（本轮不 push，纯本地）
git add -A && git commit
```

### 6.2 未来 GitHub Release 接入约定（本轮只设计，不落地）

- **tag 前缀**：`<slug>/v<feature_version>`（应用内 update.js 已按此前缀过滤 Release）。
- **latest.json**：`dist/latest.json` 聚合各应用最新 fpk 下载地址（参照旧仓库命名）。
- **Actions 参数化设计**：workflow 输入 `<app>`，复用引擎公共流程
  `./scripts/update.sh <app>` → 上传 `dist/<file_prefix>_<ver>_all.fpk` →
  打 tag `<slug>/v<feature_version>` → 生成 `dist/latest.json`。
- **发布通道仍指向 `LittlePigeno217/fnos-apps`**：在新仓库启用 GitHub 发布前，应用内
  `UPDATE_REPO` 与 tag 前缀一律不变；切换发布通道需单独评估并同步改 update.js。

## 7. 安全与纪律（延续 fnos-apps）

- `dist/`、`app.tgz`、`*.fpk`、`*.env`（含 `!*.env.example`）、`Backups/`、`backups/` 不入 Git。
- 展示配置和日志时隐藏密码、令牌、密钥、Cookie、连接串凭据。
- 未经用户明确要求，不创建提交、不推送远程仓库。
- 修改远程设备前强制备份到 `设备/业务/Backups/`（含时间戳），生成 SHA-256 清单。

---

## 8. p115assistant 运行时架构

> **2026-12-31 状态注**：本节表格与文件名记录的是 **Node 版历史架构**（2.0.x 基线），保留作追溯。
> 当前 p115assistant 已迁移为 **Python FastAPI + Vue3**（功能版本 2.1.1，入口 `apps/p115assistant/fnos/app/server/main.py`，
> 依赖见 `requirements.txt`；迁移与核验结论见 `docs/migration/p115-python-vue-result.md`）。
> 核对当前实现请以源码为准，不要按本节的 `.js` 文件名与「零第三方依赖」描述判断现状。

> 路径约定：源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。
> 本文 `server/…`、`ui/…` 均相对源码根；`www/…` 为部署后路径。

### 8.1 进程与请求链路

单进程、零第三方依赖（只用 `node:http/https/crypto/fs`），要求 Node ≥ 24。

```
fnOS 应用中心
  └─ node main.js --socket <app.sock> --data <data目录> --log <app.log>
       ├─ HTTP 服务（Unix socket，前端 www/index.html 静态资源）
       ├─ 路由表：server/main.js 顶部 ACTION 映射（约 60–110 行）
       ├─ Server 实例：server/server.js（单类，12086 行）
       └─ 60s 调度：main.js 的 setInterval → Server.schedulerTick()（签到）
```

| 层 | 文件 | 职责 |
| --- | --- | --- |
| 入口/路由 | `server/main.js` | 解析 action、鉴权、分发、进程生命周期 |
| 业务核心 | `server/server.js` | 上传、STRM、反向删除、查重、签到、状态接口 |
| 115 客户端 | `server/client.js` | 登录、列表、上传、删除、302 取链 |
| 存储 | `server/store.js` | 配置与各 JSON 文件读写（原子写） |
| 限流 | `server/limiter.js` | 115 接口 1 QPS |
| 记录模型 | `server/records.js`、`server/record-model.js` | 任务历史、日志环 |
| 前端 | `ui/index.html`（部署为 `www/index.html`） | 单页应用，三个 `<script>` 块 |

### 8.2 四条任务链

| 链 | 触发 | 入口函数 | 产出 |
| --- | --- | --- | --- |
| 上传 | FileWatcher 30s 轮询 / 事件 / 手动 | `UploadWorker.submit` → 扫描 → `client.uploadFile` | 云端文件、`upload_records`、可选 `.strm` |
| STRM 生成 | 手动 / 配置变更 / 上传后触发（防抖秒数以代码常量为准） | `strmSync` → `_runStrmMapping` | `.strm` 文件、`strm_records` |
| 反向删除 | `fs.watch` 事件（300ms 防抖）/ 10s 轮询 | `_tick` → `_processTombstone` → `_deleteTrackedEntry` | 云端进回收站、删除意图状态、`auto_delete_runs` |
| 签到 | `schedulerTick` 每 60s | `checkinNow` | `checkin_ledger.ndjson`、历史、通知 |

### 8.3 2.0.x 六个新模块

| 模块 | 文件 | 数据文件 | 职责 | 关键约束 |
| --- | --- | --- | --- | --- |
| 重传事务 | `server/retransfer-journal.js` | `retransfer_journal.json` | 记录重传全过程，供重启对账 | 原子写；只写自有 JSON；终态保留 24h；不参与删除判定 |
| 上传增量 | `server/upload-incremental.js` | `upload_dirty.json`、`upload_dir_state.json` | 脏集合（断点续跑）+ 目录状态（未变目录跳过逐文件 stat） | 目录 mtime 不变但内容可能变 → 默认 6h 强制深扫 |
| 待重建标记 | `server/rebuild-pending.js` | `strm_rebuild_pending.json` | 「放弃并重建」后允许重建、禁止自动删 | TTL 24h；重建成功/重传提交后清除 |
| STRM 目录状态 | `server/strm-dir-state.js` | `strm_dir_state.json` | 云端目录 `uet` + 子项数 + 指纹，决定是否下钻 | `uet` 未变但指纹变了按"变了"处理；默认 24h 兜底深扫（`strm_deep_scan_minutes`，默认 1440） |
| 自动删除记录 | `server/auto-delete-runs.js` | `auto_delete_runs.ndjson` | 每轮删除计数与待确认原因 | 保留 500 轮；写盘失败不影响主流程 |
| 签到账本 | `server/checkin-ledger.js` | `checkin_ledger.ndjson` | 签到记录独立落盘 | 启动迁移一次；支持压实/裁剪 |

接线点（按函数名定位）：

- `Server` 构造里实例化：`_retransferJournal`、`_uploadDirty`、`_uploadDirState`、`_strmDirState`、`_rebuildPendingStore`。
- 上传成功/失败：`_uploadDirty.remove` / `markAttempt`。
- 反向删除前置：`_retransferBusyPaths()`、`_isRebuildPending()`。
- 自动删除判定：`_autoDeleteEffective`（总开关条件）。注：原五证据判定 `_autoDeleteVerdict` 已于 2026-12-14 移除（见 §8.6），当前删除不经过证据判定。
- 状态接口：`strmDeleteStatus` 返回 `rebuild_pending`、`auto_delete`、`auto_delete_runs`。

### 8.4 数据文件地图

| 文件 | 归属模块 | 可否重建 |
| --- | --- | --- |
| `p115assistant_strm_records.json` | STRM 台账 | 可由全量同步重建（会丢 verify 状态） |
| `strm_delete_intents.json` | 删除意图台账 | **不可**（重建=丢证据） |
| `strm_delete_tombstones.json` | 墓碑 | 不可 |
| `retransfer_journal.json` | 重传事务 | 可删（只影响对账） |
| `strm_rebuild_pending.json` | 待重建标记 | 可删（会失去 24h 保护） |
| `upload_dirty.json` / `upload_dir_state.json` | 上传增量 | 可删（触发全量重扫） |
| `strm_dir_state.json` | 云端目录状态 | 可删（触发深扫） |
| `auto_delete_runs.ndjson` | 删除轮次 | 可删（只影响统计） |
| `checkin_ledger.ndjson` | 签到账本 | 不可（删了会重复签到） |

### 8.5 两处增量策略

**上传增量**（`upload-incremental.js`）

- 脏集合：哪些文件还没传成功；重启后可续跑。
- 目录状态：目录 `mtimeMs` + 直接子项数未变、且目录下无脏条目 → 跳过逐文件 `stat`。
- 兜底：默认 6 小时强制深扫一次（内容改动不改父目录 mtime）。

**STRM 增量**（`strm-dir-state.js`）

- 云端目录记 `uet`（115 最后修改时间）、直接子项数、子项指纹（名字+大小+uet 的 SHA-1）。
- 收敛：`uet` 相同且未到深扫周期 → 整支跳过。
- 交叉校验：真的下钻时算指纹，`uet` 说没变但指纹变了 → 按"变了"处理（抓改名）。
- 兜底：`strm_deep_scan_minutes`（默认 1440 分钟）强制下钻。

### 8.6 安全阀

| 机制 | 位置 | 规则 |
| --- | --- | --- |
| 旧五证据判定（**已移除**） | 原 `_autoDeleteVerdict` | 该函数已无调用点，2026-12-14 已删除；当前删除路径不经过证据判定，开关打开即直删 |
| 唯一拦阻 | `_deleteTrackedEntry` | **只剩「正在重传」（`retransfer_busy`）一条**；`identity_stale` / `once_task` / `rebuild_guard` 判定已移除 |
| 自动删除总开关 | `_autoDeleteEffective` | 默认 **false**；需同时满足：反向删除开 + 事务记录开 + 至少一个启用配对 |
| 清理三道阀 | `_runStrmMapping` | 绝对数 10 / 比例 2% / 连续三轮变异系数 |
| 熔断 | `_breakerActive` | 同根 30s 内失效超过 50 条 → 全批转人工 |
| 抑制清单 | `_dupSuppressCheck` | 查重产物不重建投影 |
| 重建一票否决 | `_projectionBlocked` | 墓碑 / 抑制清单 / 删除意图任一命中即不重建 |

### 8.7 并发与已知债务

**现状**：没有统一调度器。各任务用 `setInterval`/`setTimeout` 各自触发；STRM 生成已改为**串行队列**（不再用 `_strmBusy` 拒绝并发提交），并有 5 秒心跳 `_strmHeartbeat` 上报进度；查重与上传仍分别用 `_dupBusy`、`_uploadWorker.active()` 做互斥。

**已知债务**：

1. 目录遍历（**部分修**）：STRM 全量同步侧已消除同步阻塞（整树 readdir 替代逐文件 stat + 签名密钥缓存 + 异步分批，单次停顿 109s → <500ms）；**剩余**：上传源轮询（30s）与反向删除轮询（10s）仍是同步递归。历史方案见 `docs/archive/2026-12/listener-redesign.md`（历史出处）。
2. 反向删除轮询 10s、上传源轮询 30s，都是全量遍历，缺少增量与降频。
3. `strm_deep_scan_minutes` 是**内部配置键**：不在 `CONFIG_LABELS`、界面不暴露，仅代码读取；不要按用户可配项写文档。

### 8.8 可观测性

| 通道 | 内容 |
| --- | --- |
| `strm_delete_status` | 反向删除运行态、墓碑分布、意图台账摘要、`rebuild_pending`、`auto_delete`、最近 8 轮 `auto_delete_runs` |
| `status` | 应用状态、上传脏集合统计（`dirty`） |
| `run-log.ndjson` | 运行日志环（2000 条，重启读回） |
| `[STRM][timing]` 日志 | 同步分段耗时：扫描 / 写 / 侧车 / 清理 / 其余（含账本、快照、日志、云端等待） |
| `auto_delete_runs.ndjson` | 每轮删除计数 + 待确认原因归类 + 最多 10 条明细 |
