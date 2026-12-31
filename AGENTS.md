# fnos-apps 仓库规范（AI 协作）

本仓库是 115网盘助手（p115assistant）、签到工具（checkin）与 教材管理（teaching）的 fnOS 应用统一维护仓库，
由 `scripts/update.sh` 统一引擎驱动。结构权威文档见 `docs/architecture.md`。
受 WorkSpace 根规则（`~/WorkSpace/README.md` 与 `Shared/Documentation/storage-policy.md`）约束。

## 官方要求（权威）

本仓库所有应用开发/打包/发布/升级必须符合飞牛官方应用开发要求：
`docs/fnnas-app-requirements.md`（归纳自官方文档镜像 `~/WorkSpace/Projects/fnnas-docs`，每日自动同步）。
本文件或 `docs/architecture.md` 与之冲突时，**以官方要求归纳为准**。

## 界面设计

全项目**不设统一的强制界面风格**，各应用可按自身定位自主设计配色、圆角、字号与组件风格。

- `apps/p115assistant/docs/momo-frontend-spec.md` 记录了一套 Momo 风设计语言，现作为**可选的历史风格参考**，不再强制；既有 Momo 风应用可继续沿用，新应用也可完全不采用。
- 各应用自身的设计规范（如 `apps/p115assistant/docs/design-system.md`）由该应用自行维护，只约束该应用自身，不构成全项目统一规范。
- 已有应用若要重构界面，不受 Momo 风限制，可按目标场景（不同分辨率、人性化交互）自由设计。

## 仓库边界

- **本仓库是活跃统一开发仓库**（115网盘助手 p115assistant、签到工具 checkin、教材管理 teaching 的统一维护点），可正常修改、提交、推送。
- 旧仓归档已清理；如需追溯旧版本，见 git 历史。
- GitHub 远端：`LittlePigeno217/fnos-apps`（默认分支 main）。发布需用户显式确认。

## 目录架构

```
fnos-apps/
├── apps/<slug>/            # 应用自身：fnos/ 包内容 + VERSION + runtime-manifest.json
│   ├── VERSION              # 功能版本单一事实源（显式传版本号递增）
│   ├── runtime-manifest.json # 热更清单（gen_runtime_manifest.py 生成，不手工改）
│   └── fnos/
│       ├── manifest        # appname/display_name/version(=FPK 版本，取 manifest 实值：p115assistant 1.0.0、checkin 1.0.0、teaching 1.0.0；纯热更模型稳定不递增，见下)/...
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
| FPK 版本 | `fnos/manifest` `version` | fnOS 安装/升级包版本 | `p115assistant` 固定 1.0.0（Python 版新基线，旧版需卸载保留数据后重装）；`checkin` 固定 1.0.0（Python+Vue3 新基线，旧 Node 版需卸载保留数据后重装）；`teaching` 固定 1.0.0；发布模型=纯热更（不走 fpk 升级）。若未来启用 fpk 升级通道，按官方语义随发布递增（勿降级） |
| 功能版本 | `apps/<app>/VERSION` + 热更清单 `version` | 应用「关于」页显示的功能版本 | **每次功能热更发布递增** |

- 版本号不接受 `.10+` 段：`gen_runtime_manifest.py` 直接拒绝 patch ≥10；超标时应进位到
  下一个 minor（如 1.6.9 之后是 1.7.0，而非 1.6.10）。历史上曾出现 `1.6.12`，正是靠跳到
  `1.7.0` 才回到合规版本线。
- 运行时源码中的版本字面量（`server/version.py`、`config_store.py` 的 `version`、`ui/index.html` 的版本徽标等）必须与 VERSION 一致（生成器显式传版本时自动同步，保证热更下载 sha 校验通过）。`update.js` 已无有效版本同步职责（自更新下线），无需维护。
- 构建流程**不向源码注入版本**（保证清单 sha 与源码一致）。

## 统一引擎用法

```bash
./scripts/update.sh list            # 列出应用
./scripts/update.sh <app>           # 构建单个应用 → dist/<file_prefix>_<fpk_version>_all.fpk（fpk 版本取 manifest 实值）
./scripts/update.sh all             # 构建全部
```

## 功能热更发布流程（必须执行）

**平时修改不更新版本号**：开发/改动过程中保持 `VERSION` 和清单版本不变，不递增。
**到用户要求提交/推送时**再自动按仓库版本机制提升（`bump_version` 规则：patch +1，1.2.3 → 1.2.4；patch 达 9 进位 minor，永不 `.10+`）：

双清单应用（`apps/<app>/runtime-stage.json` 存在，如 teaching）所有清单命令必须带 `--dual-stage`：
主清单固定过渡版本（兼容旧客户端 8MB 上限），`runtime-manifest-latest.json` 才是功能版本。
`scripts/update.sh` 已自动检测该文件，构建后自动执行 `--dual-stage` 生成与 `--dual-stage --check` 校验。
发布前须跑单测 `env -u PYTHONPATH python3 -m pytest apps/teaching/tests/python/test_hotfix_dual_stage_chain.py -q`；
真机双阶段升级回归：`bash apps/teaching/tests/real_device/hotfix_chain_regression.sh nas`（从旧版本经主清单过渡到 latest；自动备份并校验 SHA-256，失败自动恢复）。

```bash
# 1. 提交推送时：先写好/合并 release-notes.json 该新版本的更新说明，再显式传新版本号生成清单（同步 VERSION 与 version.py）
python3 scripts/gen_runtime_manifest.py --app <app> [--dual-stage] <新版本号>
# 2. 构建（可选，纯热更可不做；双清单应用会自动生成并校验两份清单）
./scripts/update.sh <app>
# 3. 校验清单与仓库一致（双清单应用务必带 --dual-stage，同时校验主清单与 latest）
python3 scripts/gen_runtime_manifest.py --app <app> [--dual-stage] --check
# 4. 提交（提交信息一律简体中文）
git add apps/<app> scripts/apps/<app> scripts/gen_runtime_manifest.py scripts/update.sh
git commit -m "简体中文总结"
# 5. 推送（仅用户明确要求时）
git push origin main
# 6. NAS 热更：等 CDN 传播（1-3 分钟）→ POST /apply_hotfix 或 fnos__app_restart → 应用重启
```

注意：发布前必须 `--check` 通过；`--bump` 已停用，必须用位置参数显式写版本号。

### 更新内容（release-notes）编写规则

- **一条尽量一行**：每条 `items[].text` 控制在约 10～15 字，任何设备上都不换行；`summary` 同样一句话说完，不堆细节。
- **弹窗按分类各占一行**：`UpdateNotesDialog` 里「新增 / 改进 / 修复」每个分类合并成一行显示（同类条目用 `；` 连接成一句，末尾一个句号，超长省略号并在 `title` 保留全文），不逐条换行、不重复标点。
- **大白话、短句**：只写用户能感受到的变化，用主谓短句；不写操作步骤（「点右上角…」）、不写术语/行话（PT、BT、番号、接口、缓存等）、不写内部文件名与路径。
- **同版本合并概括**：一个版本本地可能改很多轮，写说明前把本轮全部改动合并成几条；已有说明后又有新改动就整体重写，不逐条累加。旧版本说明同样按此规则精简。
- **版本行标题要正式规范**：`releases[].title` 用名词性短语（如「下载体验与归档优化」「订阅挑片规则升级」），不用口语化长句；版本行显示 `v<version> <title>`。
- 改完说明必须重新生成清单（不升版本时也用当前版本号显式传参）并 `--check`，同步 NAS 已应用清单，再在真机弹窗核对版本行与条目显示。

## 构建 FPK

```bash
./scripts/update.sh all      # 构建全部 → dist/*.fpk + 自动重生成清单
```

## 设备验证

- 部署到 NAS：`scp dist/*.fpk nas:/vol1/1000/` + trim-cli `app install-fpk --remote-path`
- 应用数据：`/vol1/@appdata/<app>/`（config / 上传记录 / 日志 / patches 热更记录）
- UI 资源：`/vol1/@appcenter/<app>/ui/`；后端 API：Unix socket `/vol1/@appcenter/<app>/app.sock`
- 打开应用 404 排查：网关以 `/app/<app>` 前缀转发，后端须剥离前缀（main.js handle）

## 功能更新时的文案同步（硬性规则）

功能更新（行为、流程、面板结构变化）必须**连同功能文案与说明文案一起更新**，不允许只改代码留旧文案：

- 面板/页面里的字段标签、提示语（field-hint/note）、空态与确认弹窗文字，随行为变化同步重写；
- 文案用用户视角的大白话短句，一句话说清「是什么 / 会怎样」，不堆术语；
- 行为与文案不一致会让用户误解（例：换缓存目录已支持自动搬迁，提示还写「旧缓存留在原地」即是 bug）；
- 断言文案的测试随文案一起更新（源码文本断言随设计走）。

## 回归测试纪律（硬性规则）

- **新增功能必须补/跑对应回归测试**：每个新功能随代码一起补测试用例，完成后跑全量回归（如 `pytest apps/<app>/tests/python/ -q`）全绿才算完成。
- **删除功能必须同步删除其对应回归测试**：功能删了，专测它的用例一起删，不留死测试；测试覆盖的是被改动行为时，随改动同步更新断言。
- 修复 bug 时优先先补复现测试再修（regression-first）；委派 claude/codex 时任务描述里要写明该纪律与验收标准（回归通过）。

## 吸顶栏规范（硬性规则）

- fnOS 手机 WebView 可能出现高度链断裂，真实滚动发生在 body/文档层而非 `.app-main`，原生 `position: sticky` 会失效。
- **新增任何吸顶元素必须挂 `v-sticky-fallback`**（全局指令，见 `apps/teaching/frontend/src/utils/stickyFallback.js`）；用 transform 平移兜底，不插占位、不改 flex/grid 结构。
- `apps/teaching/frontend/tests/sticky-fallback.test.mjs` 全站扫描漏挂位点；`.githooks/pre-commit` 在提交前自动运行该测试。新克隆需先执行 `git config core.hooksPath .githooks` 启用钩子。
- 遇到吸顶相关 bug 时先按「机制问题」全站排查所有 sticky 位点，不要只修报错的那一页。

## 代码改动

本仓库（含 `.git`）的代码改动**不强制委托**，由 Hermes **自主判断**处理方式，无需逐次询问用户：

- 简单、局部、需精确控制的改动（文档、单行小修、配置、方案已明确的小改）：Hermes 直接编辑文件。
- 体量大、可整体交接的任务（如前端整体重构、批量改造）：Hermes 可自主决定把任务**直接交给本机 claude（Claude Code CLI）**执行；不经 paseo，也不必先征得用户同意。

委派 coding agent 统一走 `skills/claude-code/scripts/delegate_claude.sh <slug> <workdir> <task-file> [max-turns] [title]`（会话标题「委派·中文任务简述」），不要裸写 `cd <项目> && claude -p`（会受 `TERMINAL_CWD` 注入影响而写错会话目录）。需要异步时放后台运行、完成后回收结果。委派前写清验收标准。

README、规范文档、单行小修等也都可以直接改。涉及 NAS 运行文件的改动仍遵守下方「纪律与安全」。

## 纪律与安全

- 修改 NAS 运行文件前先备份到本地 `WorkSpace/Nas/<app>/Backups/<TS>/` 并校验 SHA-256。
- 只改前端/UI 静态资源时**不重启应用**；只有改了后端运行文件才重启（用 `POST /api/restart`，无需写 `hotfix-restart.json`）。
- 远程清理前核对挂载/引用；无法确认的目录先记录 `Inventory/` 或 `Reports/`。
- `dist/`、`app.tgz`、`*.fpk`、`*.env`、`Backups/`、`backups/` 不入 Git。
- 展示配置和日志时必须隐藏密码、令牌、密钥、Cookie、连接串凭据等敏感值。
- 未经用户明确要求，不创建提交、不推送远程仓库。
