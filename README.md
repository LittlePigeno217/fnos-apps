# fnos-apps

面向飞牛 fnOS 的第三方应用统一维护仓库。本仓库为 115网盘助手（p115assistant）、签到工具（checkin）
与 媒体管理（9KG）（avhelper，内部 slug 保持兼容）的统一维护落点（原 FnOS-APP 仓库已并入；旧仓归档已清理，如需追溯见 git 历史），
由**一份统一更新引擎** `scripts/update.sh` 维护所有应用的构建与热更清单。

> **重要免责声明**：本项目基于逆向方式实现，仅供学习、研究、个人实验和内部验证使用。
> 使用前请阅读下方[重要免责声明](#项目性质与免责声明)（完整版见 [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md)）。

## 项目性质与免责声明

> **重要免责声明**
>
> 本项目基于逆向方式实现，仅供学习、研究、个人实验和内部验证使用，不提供任何商业授权、稳定性保证或可用性保证。
>
> 作者及仓库维护者不对因使用、修改、分发、部署或依赖本项目而产生的任何直接或间接损失、账号封禁、数据丢失、法律风险或第三方索赔负责。
>
> 请勿将本项目用于违反服务条款、协议、法律法规或平台规则的场景。商业使用前请自行确认 LICENSE、相关协议以及你是否获得了作者的书面许可。

- **项目定位**：个人学习、技术研究与自用维护，不是商业产品，不面向公众提供服务。
- **明确禁止**：商业运营、侵权盗版、规避付费/破解、批量滥用、违反法律法规或第三方服务条款。
- **风险与凭据**：自行备份、自行判断合规性；凭据只在本地加密保存；安装包与热更文件仅从可信来源获取。
- **删除机制**：收到侵权/违规反馈并核实后，24 小时内删除相关内容或关闭相关能力。

完整条款见 [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md)。

## 应用一览

| App | slug | 功能版本 | 类型 | 说明 |
|---|---|---|---|---|
| [115网盘助手](apps/p115assistant/) | `p115assistant` | 以 `VERSION` 为准 | micro_app（原生） | 115 网盘浏览/上传/STRM/签到/302取链 |
| [自用签到](apps/checkin/) | `checkin` | 以 `VERSION` 为准 | micro_app（原生） | 多站点自动签到工具 |
| [媒体管理（9KG）](apps/avhelper/) | `avhelper` | 以 `VERSION` 为准 | micro_app / Python+Vue3 | 工程资料与媒体任务管理、多源检索、下载推送与刮削归档 |

功能版本单一事实源 = `apps/<slug>/VERSION`。FPK 安装包版本以各应用 `fnos/manifest` 为准：
`p115assistant`、`checkin` 当前为 `1.0.1`，`avhelper` 固定为 `1.0.0`。功能更新优先走应用内热更，
FPK 仅在需要变更安装骨架或运行时依赖时递增。

## 目录布局

```text
fnos-apps/
├── apps/<slug>/        # 应用自身（fnos 包内容 + VERSION + runtime-manifest.json）
├── shared/             # 通用生命周期框架（cmd + wizard）
├── scripts/            # 统一引擎 + 打包器 + 公共库
│   ├── update.sh       # ★ 统一更新引擎（<app> | all | list）
│   ├── build-fpk.sh    # 通用 fpk 打包器
│   ├── gen_runtime_manifest.py  # 统一热更清单生成器（--app 参数化）
│   ├── new-app.sh               # 新应用脚手架
│   ├── lib/build-app.sh         # 公共 app.tgz 构建函数
│   └── apps/<slug>/meta.env     # 各应用构建合约（唯一差异承载点）
├── docs/               # 规范：README（索引）/ architecture / add-app / fnnas-app-requirements
│                       # + 两份 STRM 文档；待办：open-items.md；历史：archive/（含 2026-12 归档批量）
└── dist/               # 构建产物（.fpk，不入 Git）
```

完整目录/文件职责、命名规范、模板见 [`docs/architecture.md`](docs/architecture.md)。

## 快速开始

### 构建

```bash
./scripts/update.sh list          # 列出应用
./scripts/update.sh p115assistant # 构建单个应用 → dist/p115assistant_<fpk_version>_all.fpk
./scripts/update.sh checkin       # 构建单个应用 → dist/checkin_<fpk_version>_all.fpk
./scripts/update.sh avhelper      # 构建单个应用 → dist/avhelper_<fpk_version>_all.fpk
./scripts/update.sh all           # 构建全部
```

产物输出到 `dist/`；构建后自动重生成对应应用的 `runtime-manifest.json`。

### 功能热更发布

```bash
# 1. 完成代码改动后，递增功能版本并同步源码版本字面量
python3 scripts/gen_runtime_manifest.py --app p115assistant --bump
# 2. 构建（fpk + 重生成热更清单）
./scripts/update.sh p115assistant
# 3. 校验热更清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app p115assistant --check
```

### 新增应用

```bash
./scripts/new-app.sh <slug> "<显示名>" <port>
```

操作指南见 [`docs/add-app.md`](docs/add-app.md)。

### 安装到 fnOS

1. 将 `dist/*.fpk` 拷贝到 NAS（如 `scp dist/*.fpk nas:/vol1/1000/`）。
2. fnOS 应用中心 → 手动安装 → 选择 `.fpk`。

## 项目结构权威文档

- [`docs/README.md`](docs/README.md)：docs 索引（当前规范 / 待办 / 历史）。
- [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md)：免责声明与个人研究说明（使用前必读）。
- [`docs/architecture.md`](docs/architecture.md)：仓库结构唯一权威文档。
- [`docs/fnnas-app-requirements.md`](docs/fnnas-app-requirements.md)：fnOS 官方开发要求归纳（冲突时以官方为准）。
- [`docs/open-items.md`](docs/open-items.md)：当前未修问题清单（待办）。
- [`docs/p115assistant-strm-play-chain.md`](docs/p115assistant-strm-play-chain.md)：STRM 播放链权威说明。
- [`docs/p115assistant-strm-remote-guide.md`](docs/p115assistant-strm-remote-guide.md)：外网自建反代播放指引。
- [`docs/archive/migration-baseline.md`](docs/archive/migration-baseline.md)：从 fnos-apps 迁移的基线与结果（已归档）。
- [`AGENTS.md`](AGENTS.md)：AI 协作规范与项目强制规则。
- [`CONTRIBUTING.md`](CONTRIBUTING.md)：贡献指南。
