# fnos-apps

面向飞牛 fnOS 的第三方应用统一维护仓库，涵盖 **115网盘助手**（`p115assistant`）、**自用签到**（`checkin`）与 **教材管理**（`teaching`）。构建、打包与热更清单由统一引擎 `scripts/update.sh` 驱动。

> **使用前必读**：本项目基于逆向方式实现，仅供学习、研究、个人实验与内部验证，不提供商业授权或可用性保证。完整条款见 [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md)。

## 应用一览

| 应用 | slug | 功能版本 | FPK 版本 | 运行时 | 说明 |
| --- | --- | --- | --- | --- | --- |
| 115网盘助手 | `p115assistant` | `2.1.1` | `1.0.0` | Python + Vue3 | 115 网盘浏览、上传、STRM、签到、302 取链 |
| 自用签到 | `checkin` | `2.1.8` | `1.0.0` | Python + Vue3 | 多站点自动签到、凭据加密、本地防重签到 |
| 教材管理 | `teaching` | `1.4.5` | `1.0.0` | Python + Vue3 | 资料与媒体任务管理、多源检索、下载推送、刮削归档 |

功能版本单一事实源为 `apps/<slug>/VERSION`，热更清单 `version` 与之保持一致。FPK 安装包版本以各应用 `fnos/manifest` 为准，当前三应用均为 `1.0.0`；功能更新走应用内热更，FPK 仅在安装骨架或运行时依赖变化时递增。

## 目录布局

```text
fnos-apps/
├── apps/<slug>/                # 应用自身：fnos/ 包内容、VERSION、runtime-manifest.json
├── shared/                     # 通用生命周期框架（cmd + wizard）
├── scripts/
│   ├── update.sh               # 统一更新引擎：<app> | all | list
│   ├── build-fpk.sh            # 通用 FPK 打包器
│   ├── gen_runtime_manifest.py # 热更清单生成器（--app <slug>）
│   ├── new-app.sh              # 新应用脚手架
│   ├── lib/build-app.sh        # 公共 app.tgz 构建函数
│   └── apps/<slug>/meta.env    # 各应用构建合约（唯一差异承载点）
├── docs/                       # 现行规范、交接与历史归档
└── dist/                       # 构建产物（.fpk，不入 Git）
```

目录职责、命名规范与发布流程的唯一权威文档见 [`docs/architecture.md`](docs/architecture.md)。

## 快速开始

### 构建

```bash
./scripts/update.sh list            # 列出应用
./scripts/update.sh p115assistant   # 构建单个应用 → dist/p115assistant_1.0.0_all.fpk
./scripts/update.sh checkin         # 构建单个应用 → dist/checkin_1.0.0_all.fpk
./scripts/update.sh teaching        # 构建单个应用 → dist/teaching_1.0.0_all.fpk
./scripts/update.sh all             # 构建全部
```

构建会同步校验对应应用的热更清单；`teaching` 为双清单应用，自动带 `--dual-stage`。

### 功能热更发布

平时修改不升版本号；到提交/推送时再按仓库机制递增 patch（patch 达 9 进位 minor，不接受 `.10+` 段）。

```bash
# 1. 先写好 release-notes.json 中新版本的更新说明，再显式传版本号生成清单
python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage] <新版本号>

# 2. 构建（纯热更可不做）
./scripts/update.sh <slug>

# 3. 校验清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage] --check
```

`--bump` 已停用，必须用位置参数显式写版本号。完整发布步骤、双清单要求与热更说明写法见 [`AGENTS.md`](AGENTS.md)。

### 新增应用

```bash
./scripts/new-app.sh <slug> "<显示名>" <port>
```

操作指南见 [`docs/add-app.md`](docs/add-app.md)。

### 安装到 fnOS

1. 将 `dist/*.fpk` 拷贝到 NAS（如 `scp dist/*.fpk nas:/vol1/1000/`）。
2. fnOS 应用中心 → 手动安装 → 选择对应 `.fpk`。
3. 日常应用文件管理、启停与重启优先使用 `fnos` MCP（`~/Magpie/mcp/fnos-mcp`）。

## 文档索引

| 文档 | 用途 |
| --- | --- |
| [`AGENTS.md`](AGENTS.md) | AI 协作规范、版本机制、回归测试与硬性规则 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 贡献流程与提交纪律 |
| [`BUGS.md`](BUGS.md) | 问题台账，当前 74/74 全部关闭 |
| [`docs/README.md`](docs/README.md) | 文档总索引（现行规范 / 历史快照） |
| [`docs/architecture.md`](docs/architecture.md) | 仓库结构与更新引擎权威说明 |
| [`docs/fnnas-app-requirements.md`](docs/fnnas-app-requirements.md) | fnOS 官方开发要求归纳（冲突时以官方为准） |
| [`docs/add-app.md`](docs/add-app.md) | 新增应用接入步骤 |
| [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md) | 免责声明、禁止场景与 24 小时删除机制 |
| [`docs/open-items.md`](docs/open-items.md) | 历史未完成事项快照（2026-12-12 复核） |
| [`docs/p115assistant-strm-play-chain.md`](docs/p115assistant-strm-play-chain.md) | STRM 播放链权威说明 |
| [`docs/p115assistant-strm-remote-guide.md`](docs/p115assistant-strm-remote-guide.md) | 外网自建反代播放指引 |
