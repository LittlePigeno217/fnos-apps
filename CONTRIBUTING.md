# 贡献指南

## 新增应用

完整步骤见 [`docs/add-app.md`](docs/add-app.md)，要点如下：

```bash
# 1. 生成 apps/<slug>/ 与 scripts/apps/<slug>/meta.env
./scripts/new-app.sh <slug> "<显示名>" <port>

# 2. 按 docs/add-app.md 填充 fnos/ 包内容
#    manifest、app/server、app/ui、cmd、config、ui、wizard、ICON*

# 3. 校验是否可构建、清单是否自洽
./scripts/update.sh <slug>
python3 scripts/gen_runtime_manifest.py --app <slug> --check
```

## 修改应用代码

改动 `apps/<slug>/fnos/app/` 下运行时源码后，先跑该应用测试，再走功能热更发布流程：

```bash
# 显式传新版本号（--bump 已停用），同步 VERSION、version.py 与清单
python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage] <新版本号>

# 构建并校验
./scripts/update.sh <slug>
python3 scripts/gen_runtime_manifest.py --app <slug> [--dual-stage] --check
```

测试分两类，以各应用目录实际文件为准：

| 类别 | 位置 | 说明 |
| --- | --- | --- |
| 构建合约测试 | `scripts/apps/<slug>/*.test.js` | 校验构建契约与清单生成 |
| 应用功能测试 | `apps/<slug>/tests/` | Python `unittest` / `pytest` 为主 |

新增功能必须补对应回归测试并跑全量回归全绿；删除功能同步删除其专测用例。详细规范见 [`AGENTS.md`](AGENTS.md)。

## 行为准则

- 贡献者同样受 [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md) 约束。
- 不得提交侵权、违规、规避付费、批量滥用或违反第三方服务条款的内容。
- 发现违规内容可按 issue 反馈，核实后 24 小时内处理。

## 提交纪律

- 提交信息一律使用简体中文。
- 不得提交：`dist/`、`app.tgz`、`*.fpk`、`*.env`、`Backups/`、`backups/`。
- 未经用户明确要求，不创建提交、不推送远程仓库。
- 提交前运行 `.githooks/pre-commit`（新克隆先执行 `git config core.hooksPath .githooks`），检查全站吸顶元素是否挂 `v-sticky-fallback`。
