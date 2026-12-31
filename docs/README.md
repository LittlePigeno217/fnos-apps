# docs/ 索引

## 路径约定（所有文档通用）

源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。

写法细则、示例与"为什么不逐篇改"见 [`path-convention.md`](path-convention.md)。**新文档请在标题下复制那三行头部声明；既有文档不逐篇回改**，靠头部声明消歧。

## 文档分区

| 位置 | 放什么 | 规则 |
| --- | --- | --- |
| `docs/` | 现行规范、交接、待办 | 少量、常更新；实现与文档冲突时以这里为准 |
| `docs/archive/` | 历史快照、已完成的方案稿 | 只读，不按它核对现状 |
| `generated/` | 历史设计草稿（**已于 2026-12-14 清空并归档**） | 不再使用；历史内容见 `archive/2026-12/` |

---

## 当前规范

| 文件 | 内容 |
| --- | --- |
| [`architecture.md`](architecture.md) | 仓库结构、更新引擎、发布流程的唯一权威文档；§8 为 p115assistant 运行时架构（版本以 `VERSION` 为准） |
| [`DISCLAIMER.md`](DISCLAIMER.md) | 个人研究用途、禁止事项与 24 小时删除机制（使用前必读） |
| [`path-convention.md`](path-convention.md) | 源码 / 部署 / 数据 / 脚本 / 文档互引的路径写法约定（新文档必读） |
| [`data-migration-checklist.md`](data-migration-checklist.md) | 数据迁移检查清单：动了数据结构就必须走完五问，发版前逐条勾 |
| [`copy-sync-checklist.md`](copy-sync-checklist.md) | 文案同步检查清单：改了机制必须同一提交改文案，含旧术语搜索命令与例外登记 |
| [`p115assistant-handover.md`](p115assistant-handover.md) | p115assistant 交接文档（版本以 `VERSION` 为准）：任务链、六个新模块、数据地图、故障排查 |
| [`p115assistant-strm-play-chain.md`](p115assistant-strm-play-chain.md) | STRM 播放链权威说明：生成、验签、302、缓存、事故教训 |
| [`p115assistant-strm-remote-guide.md`](p115assistant-strm-remote-guide.md) | 外网自建反代播放指引 |
| [`fnnas-app-requirements.md`](fnnas-app-requirements.md) | fnOS 官方开发要求归纳（冲突时以官方为准） |
| [`fnnas-developer-platform.md`](fnnas-developer-platform.md) | 官方开发者平台首页原文（平台介绍 / 学习路径 / 工具入口；来源 developer.fnnas.com/docs/guide） |
| [`fnnas-app-framework.md`](fnnas-app-framework.md) | 官方应用框架页原文（包结构 / 目录 / 生命周期脚本 / 运行控制；来源 developer.fnnas.com/docs/core-concepts/framework） |
| [`add-app.md`](add-app.md) | 新增应用的脚手架与接入步骤 |

## 当前版本与状态（2026-12-31）

| App | 功能版本 | FPK 版本 | 真机状态 |
| --- | --- | --- | --- |
| `p115assistant` | 以 `VERSION` 为准（当前 2.1.1） | 1.0.0 | Python+Vue3 运行；Strm 与自动归档闭环已确认无断点 |
| `checkin` | 以 `VERSION` 为准（当前 2.1.8） | 1.0.0 | Python+Vue3 新基线，已在 NAS 运行并热更到 2.1.8；本地防重签到与恩山 WAF 适配生效 |
| `teaching` | 以 `VERSION` 为准（当前 1.4.5） | 1.0.0 | 双清单（1.3.9 过渡 + latest）；全站吸顶 `v-sticky-fallback` 统一兜底与 `.githooks/pre-commit` 检查已推送并应用 |

- 问题台账 [`BUGS.md`](../BUGS.md)：74/74 全部关闭，无未解决项。
- NAS 运维已接入 `fnos` MCP（`~/Magpie/mcp/fnos-mcp`），优先用 MCP 操作应用与文件。

## 当前待办

| 文件 | 内容 |
| --- | --- |
| [`open-items.md`](open-items.md) | 历史未完成事项合并版（2026-12-12 复核快照）；当前状态以 `BUGS.md` 与各 `apps/<slug>/VERSION` 为准 |
| [`audit-teaching-20261216.md`](audit-teaching-20261216.md) | teaching 全面审计快照（2026-12-16，只读）：7 项 P1 + 20 项 P2；历史审计记录，不按它核对现状 |

> 旧的两份待办（`audit-open-items.md` 与 `generated/115pan-open-defects.md`）已合并进 `open-items.md`：
> 前者归档为 [`archive/audit-open-items-20261208.md`](archive/audit-open-items-20261208.md)，
> 后者保留为编号 #1–#18 的历史出处。新增问题请登记到 `open-items.md`，不要另起一份。

## 参考与历史（全部在 `archive/`，只作留存）

| 文件 | 状态 |
| --- | --- |
| [`archive/2026-12/INDEX.md`](archive/2026-12/INDEX.md) | 2026-12 归档（首批 47 篇，目录现含 55 篇）：旧部署单、验证卡、清理方案、配置专题、UI 设计、缺陷记录、P0 记录、旧交接 |
| [`archive/audit-open-items-20261208.md`](archive/audit-open-items-20261208.md) | 2026-12-08 的未修清单，已并入 `open-items.md`；保留作证据 |
| [`archive/audit-20260921.md`](archive/audit-20260921.md) | 2026-09-21 全量审计快照（只读证据） |
| [`archive/checkin-center-redesign.md`](archive/checkin-center-redesign.md) | 2026-09-22 签到中心重构方案，主体已落地；`auth.js` 已放弃 |
| [`archive/checkin-ux-design.md`](archive/checkin-ux-design.md) | 2026-09-20 签到页交互稿，P0 大部分落地；朱印视觉方案后被推翻 |
| [`archive/migration-baseline.md`](archive/migration-baseline.md) | 2026-09-20 迁移基线快照，数字已失效 |

> 历史文档一律放 `archive/`；`docs/` 根只保留当前规范与当前待办，避免旧稿被当成现行规范。
