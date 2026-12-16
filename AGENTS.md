# fnos-apps 仓库规范（AI 协作）

本仓库是 115网盘助手（p115assistant）、签到工具（checkin）与 媒体管理器（9KG）（avhelper）的 fnOS 应用统一维护仓库，
由 `scripts/update.sh` 统一引擎驱动。结构权威文档见 `docs/architecture.md`。
受 WorkSpace 根项目规则（`~/WorkSpace/AGENTS.md`）约束。

## 官方要求（权威）

本仓库所有应用开发/打包/发布/升级必须符合飞牛官方应用开发要求：
`docs/fnnas-app-requirements.md`（归纳自官方文档镜像 `~/WorkSpace/Projects/fnnas-docs`，每日自动同步）。
本文件或 `docs/architecture.md` 与之冲突时，**以官方要求归纳为准**。

## 界面设计规范（唯一，强制）

全项目所有应用的界面设计**只有一份规范**：Momo 风，权威文档为
`apps/p115assistant/docs/momo-frontend-spec.md`（深色优先、克制的信息密度、等宽数据、
细分隔线、4px 栅格、低对比层次；配色 / 字体 / 间距 / 组件外观一律以此为准）。

- **新开发的应用界面必须对齐 Momo 风**，严格遵循这份规范，从设计 token、组件样式到交互层级都不得另起一套。
- **严禁再使用另外的设计**：不得为新应用新建独立的设计规范 / 设计系统，不得引入其他 UI 风格体系（另一套配色、圆角、阴影、字号梯度或第三方组件风格）去覆盖或偏离 Momo 风。
- 既有 `apps/p115assistant/docs/design-system.md` 只是 Momo 风在 p115assistant 上的**落地细则与术语 / 测试契约**，不是第二套设计；新应用不得照它复制出独立规范。
- 规范未覆盖的场景，按 Momo 的设计语言推导，而不是引入新模式；拿不准时以 Momo 规范原文为准。

## 仓库边界

- **本仓库是活跃统一开发仓库**（115网盘助手 p115assistant、签到工具 checkin、媒体管理器 9KG avhelper 的统一维护点），可正常修改、提交、推送。
- 旧仓归档已清理；如需追溯旧版本，见 git 历史。
- GitHub 远端：`LittlePigeno217/fnos-apps`（默认分支 main）。发布需用户显式确认。

## 目录架构（与 fnos-apps 的关键差异）

```
fnos-apps/
├── apps/<slug>/            # 应用自身：fnos/ 包内容 + VERSION + runtime-manifest.json
│   ├── VERSION             # 功能版本单一事实源（--bump 递增）
│   ├── runtime-manifest.json # 热更清单（gen_runtime_manifest.py 生成，不手工改）
│   └── fnos/
│       ├── manifest        # appname/display_name/version(=FPK 版本，取 manifest 实值：p115assistant/checkin 1.0.1、avhelper 1.0.0；纯热更模型稳定不递增，见下)/...
│       ├── app/server/     # 后端运行时（打包进 app.tgz → server/）
│       ├── app/ui/         # 前端运行时（打包进 app.tgz → www/）
│       ├── ui/             # 桌面入口配置（config + images）
│       ├── cmd/ config/ wizard/ ICON*.PNG
├── shared/cmd/ + shared/wizard/  # 通用生命周期框架（build-fpk.sh 打底）
├── scripts/
│   ├── update.sh           # ★ 统一更新引擎（<app> | all | list）
│   ├── build-fpk.sh        # 通用 fpk 打包器
│   ├── gen_runtime_manifest.py  # ★ 统一热更清单生成器（--app <slug> 参数化）
│   ├── new-app.sh          # 新应用脚手架
│   ├── lib/build-app.sh    # 公共 app.tgz 构建函数
│   └── apps/<slug>/meta.env    # 构建合约（唯一差异承载点）
└── dist/                   # 构建产物（.fpk），不入 Git
```

**每应用不再有** `update_<app>.sh`、`scripts/apps/<app>/build.sh`、
`scripts/apps/<app>/gen_runtime_manifest.py` —— 全部收敛进统一引擎/公共脚本。

## 目录分类原则

所有文件按以下顺序存放：`应用(slug) → 业务/子系统 → 文件功能 → 文件`

- `apps/<slug>/`：应用自身（fnos/ 包内容、VERSION、runtime-manifest.json、README）。
- `scripts/apps/<slug>/`：应用构建合约 meta.env（唯一差异承载点）与可选参考脚本。
- `shared/`：通用生命周期框架（cmd + wizard），跨应用共用，不放入应用私有逻辑。
- `docs/`：架构与设计文档；`dist/`：构建产物（.fpk，不入 Git）。

## 版本体系（双版本）

| 版本 | 位置 | 语义 | 变化时机 |
|---|---|---|---|
| FPK 版本 | `fnos/manifest` `version` | fnOS 安装/升级包版本 | `p115assistant`/`checkin` 为 1.0.1；`avhelper` 固定 1.0.0；发布模型=纯热更（不走 fpk 升级）。若未来启用 fpk 升级通道，按官方语义随发布递增（勿降级） |
| 功能版本 | `apps/<app>/VERSION` + 热更清单 `version` | 应用「关于」页显示的功能版本 | **每次功能热更发布递增** |

- 版本号不接受 `.10+` 段：`gen_runtime_manifest.py` 直接拒绝 patch ≥10；超标时应进位到
  下一个 minor（如 1.6.9 之后是 1.7.0，而非 1.6.10）。历史上曾出现 `1.6.12`，正是靠跳到
  `1.7.0` 才回到合规版本线。
- 运行时源码中 `store.js` 的 `version` 与 `ui/index.html` 的版本徽标必须与 VERSION 一致
  （`--bump` 自动同步，保证热更下载 sha 校验通过）。`update.js` 已无版本字面量（自更新下线），
  无需同步。
- 构建流程**不向源码注入版本**（保证清单 sha 与源码一致）。

## 统一引擎用法

```bash
./scripts/update.sh list            # 列出应用
./scripts/update.sh <app>           # 构建单个应用 → dist/<file_prefix>_<fpk_version>_all.fpk（fpk 版本取 manifest 实值）
./scripts/update.sh all             # 构建全部
```

## 功能热更发布流程（必须执行）

```bash
# 1. 完成代码改动后，递增功能版本并生成清单（自动同步源码版本字面量）
python3 scripts/gen_runtime_manifest.py --app <app> --bump
# 2. 构建（可选，纯热更可不做）
./scripts/update.sh <app>
# 3. 校验清单与仓库一致
python3 scripts/gen_runtime_manifest.py --app <app> --check
# 4. 提交（提交信息一律简体中文）
git add apps/<app> scripts/apps/<app> scripts/gen_runtime_manifest.py scripts/update.sh
git commit -m "简体中文总结"
# 5. 推送（仅用户明确要求时）
git push origin main
# 6. NAS 热更：等 CDN 传播（1-3 分钟）→ POST /apply_hotfix → 自动重启（root + appcenter-cli）
```

注意：发布前必须 `--check` 通过。

## 构建 FPK

```bash
./scripts/update.sh all      # 构建全部 → dist/*.fpk + 自动重生成清单
```

## 设备验证

- 部署到 NAS：`scp dist/*.fpk nas:/vol1/1000/` + trim-cli `app install-fpk --remote-path`
- 应用数据：`/vol1/@appdata/<app>/`（config / 上传记录 / 日志 / patches 热更记录）
- UI 资源：`/vol1/@appcenter/<app>/ui/`；后端 API：Unix socket `/vol1/@appcenter/<app>/app.sock`
- 打开应用 404 排查：网关以 `/app/<app>` 前缀转发，后端须剥离前缀（main.js handle）

## 代码改动默认委托 claude

本仓库（含 `.git`）的**代码改动**默认委托 claude 执行，不直接编辑文件。

```bash
claude --title "<一句话简述>" "<完整任务描述>"
```

**例外（自己做，不委托）**：只读操作（查看、搜索、`git status/log/diff/show`）；单行小修；本仓库之外的文件。

**委托要点**：

- 异步：命令立即返回，任务在 paseo 后台跑；完成后结果作为新一轮消息回报，期间自动推送进度
- 要当场拿结果：`PASEO_DELEGATE_WAIT=1 claude --title X --timeout 150 "…"`
- 任务落点 = 当前工作目录（`$PWD`），不用传 `--cwd`
- 提示词写清**验收标准**，并要求子代理按 `===DELEGATE-REPORT===` 契约输出结论
- 查看任务：`paseo ls --json` / `paseo logs <id> -f`

## 纪律与安全

- 修改 NAS 运行文件前先备份到本地 `WorkSpace/Nas/<app>/Backups/<TS>/` 并校验 SHA-256。
- 远程清理前核对挂载/引用；无法确认的目录先记录 `Inventory/` 或 `Reports/`。
- `dist/`、`app.tgz`、`*.fpk`、`*.env`、`Backups/`、`backups/` 不入 Git。
- 展示配置和日志时必须隐藏密码、令牌、密钥、Cookie、连接串凭据等敏感值。
- 未经用户明确要求，不创建提交、不推送远程仓库。
