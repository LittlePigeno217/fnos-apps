# 贡献指南

## 新增应用

完整操作指南见 [`docs/add-app.md`](docs/add-app.md)。流程要点：

```bash
# 1. 脚手架：生成 apps/<slug>/ 与 scripts/apps/<slug>/meta.env
./scripts/new-app.sh <slug> "<显示名>" <port>

# 2. 按 docs/add-app.md 填充 fnos/ 包内容（manifest / app 运行时 / cmd / config / ui / wizard / ICON*）

# 3. 检查是否可构建
./scripts/update.sh <slug>
python3 scripts/gen_runtime_manifest.py --app <slug> --check
```

## 修改应用代码

改 `apps/<slug>/fnos/app/` 下运行时源码后，按功能热更发布流程：

```bash
python3 scripts/gen_runtime_manifest.py --app <slug> --bump   # 递增功能版本 + 同步字面量
./scripts/update.sh <slug>                                    # 构建 fpk + 重生成清单
python3 scripts/gen_runtime_manifest.py --app <slug> --check  # 校验
```

改完代码先跑该应用的测试，再进发布流程。测试分两类：

- 构建合约测试：`scripts/apps/<slug>/*.test.js`（当前 p115assistant 5 个、checkin 4 个）。
- 应用功能测试：`apps/<slug>/tests/`（Python `unittest` 为主；如 avhelper 一次全量约 180+ 用例）。

以各应用目录实际文件为准，上文数量仅为参考。

## 行为准则

- 贡献者同样受 [`docs/DISCLAIMER.md`](docs/DISCLAIMER.md) 约束。
- 不得提交侵权、违规、规避付费、批量滥用或违反第三方服务条款的内容。
- 发现违规内容可按 issue 反馈，核实后 24 小时内处理。

## 提交纪律

- 不得提交：`dist/`、`app.tgz`、`*.fpk`、`*.env`、`Backups/`、`backups/`。
- 未经明确要求，不创建提交、不推送远程仓库。