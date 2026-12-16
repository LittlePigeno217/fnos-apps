# 2026-12 归档索引

> 2026-12-10 从 `generated/` 首批归档 47 篇 p115assistant 文档；后续陆续增补，本目录现含 55 篇（以实际文件为准）。
> 归档=原样保留，不改内容；需要时按本索引取回。
> `115pan-sync-conflict-analysis.md` 按用户要求留在 `generated/`，未归档。

## 1.1 部署单与发布记录（16 篇）

归档理由：一次性执行记录，步骤与 2.0.3 不匹配；留 1.7.0 作模板即可，但模板也在下面一并归档，需要时从归档取。

| 文件 | 原用途 |
| --- | --- |
| `115pan-deploy-1.6.4.md` | 115 网盘助手 1.6.4 部署单（性能修复 · 单文件投递） |
| `115pan-deploy-1.6.5.md` | 115 网盘助手 1.6.5 部署单（自清理落意图修复 · 单文件投递 + 账本清理） |
| `115pan-deploy-1.6.6.md` | 115 网盘助手 1.6.6 部署单（P0 空 cid 落根 + 缓存失效 + P3 TTL） |
| `115pan-deploy-1.6.7.md` | 115 网盘助手 1.6.7 部署单（缺陷 13：陈旧 watcher 误报 + 自清理标记可重入） |
| `115pan-deploy-1.6.8.md` | 115 网盘助手 1.6.8 部署单（清理三道安全阀 + 强制放行 API） |
| `115pan-deploy-1.6.9.md` | 115 网盘助手 1.6.9 部署单（连带清理侧车 · 新增破坏性能力 · 默认关） |
| `115pan-deploy-1.6.10.md` | 115 网盘助手 1.6.10 部署单（固定名刮削件「目录空了才删」· 仍默认关） |
| `115pan-deploy-1.6.11.md` | 115 网盘助手 1.6.11 部署单（#16 解密双重加密 · #17 孤儿记录 · #18 台账可见） |
| `115pan-deploy-1.6.12.md` | 115 网盘助手 1.6.12 部署单（#18 方案 A：过期 pending → 转终态 `absent` 留痕） |
| `115pan-deploy-1.6.13.md` | 115 网盘助手 1.6.13 部署单（分段计时 · 纯观测 · 默认开） |
| `115pan-deploy-1.6.14.md` | 115 网盘助手 1.6.14 部署单（拆开"其他"那 3m13s · 仍是纯观测） |
| `115pan-deploy-1.6.15.md` | 115 网盘助手 1.6.15 部署单（拆那 3m30s：限流等待 / 意图扫描 / 清理 stat） |
| `115pan-deploy-1.7.0.md` | 115 网盘助手 1.7.0 部署单（UI 换色 · A 档 · 只动颜色不动结构） |
| `115pan-deploy-log.md` | p115assistant 1.6.1 热更部署记录 |
| `115pan-deploy-prep.md` | p115assistant 1.6.1 上线准备（功能热更通道） |
| `115pan-release-1.6.12.md` | 1.6.12 推送清单（给用户照着推） |

## 1.2 真机验证卡（3 篇）

归档理由：阶段编号与 2.0.3 对不上；`nas-verification-steps` 的 D13 版内容已被 `open-items.md` 与交接文档吸收。

| 文件 | 原用途 |
| --- | --- |
| `115pan-validation-steps-0-7.md` | 115 网盘助手 1.6.3 · 真机校验执行卡（阶段 0–7，前段·不含任何删除动作） |
| `115pan-validation-steps-8-12.md` | 115 网盘助手 1.6.7 · 真机校验执行卡（阶段 8–12 · 真删除段） |
| `115pan-nas-verification-steps.md` | 115 网盘助手 · NAS 应用内真机验证手术单（D13 版） |

## 1.3 清理方案（3 篇）

归档理由：三轮测试资产清理均已执行完，后篇覆盖前篇。

| 文件 | 原用途 |
| --- | --- |
| `115pan-cleanup-plan.md` | 115 网盘助手 · 测试资产清理方案（阶段 10 后） |
| `115pan-cleanup-2-plan.md` | 115 网盘助手 · 第二轮清理方案（测试资产收尾） |
| `115pan-cleanup-3-plan.md` | 115 网盘助手 · 第三轮清理方案（1.6.12 收尾） |

## 1.4 配置专题（4 篇）

归档理由：1.6.2/1.6.3 的一次性产物；`config-conflict-matrix` 含已下线的媒体账本与已移除的配置项。

| 文件 | 原用途 |
| --- | --- |
| `115pan-config-conflict-matrix.md` | 115 网盘助手 1.6.2 · 配置项 × 主任务链 冲突矩阵与真机校验方案（v2） |
| `115pan-config-copy-style.md` | 115 配置页文案规范与逐条改写清单（1.6.3） |
| `115pan-config-recrypto.md` | config 4 个加密字段每次被重写 —— 代码级定性 |
| `115pan-trusted-origins-removal.md` | 「可信来源域名」配置项：现状判定与三套处置方案（结论：该配置项已从 2.0.3 代码移除） |

## 1.5 UI 设计（5 篇）

归档理由：五篇互相重复，Momo 方案已实施；最终态写进 `docs/` 或直接看 `ui/index.html`。

| 文件 | 原用途 |
| --- | --- |
| `115pan-ui-all-layout.md` | 115 网盘助手 · 7 页签统一布局重设计（方案稿） |
| `115pan-ui-ia-redesign.md` | p115assistant 全站信息架构重构方案（配置归位 + 导航重排 + 日志历史合并） |
| `115pan-ui-momo-style.md` | UI 参考 Momo 风格：配色对照 + A 档实施方案（已拿到真实色值） |
| `115pan-ui-redesign.md` | 115 网盘助手 · 前端视觉重构（fnOS 原生风） |
| `115pan-ui-wnagpan-layout.md` | 115 网盘页 · 布局盘点与重设计方案 |

## 1.6 缺陷记录（5 篇）

归档理由：缺陷均已修复（#13 在 1.6.7、#16/#17 在 1.6.11、#9/#10 在 1.6.6）；保留价值在"怎么复现"，已在 `open-items.md` §3 留了结论与出处。

| 文件 | 原用途 |
| --- | --- |
| `115pan-browsecache-defect.md` | `_browseCache` 相关两个缺陷 —— 代码级定位与修复方案 |
| `115pan-orphan-records-defect.md` | 缺陷记录：删除 STRM 映射留下孤儿 records → sweeper 误判成「用户删除」 |
| `115pan-walkremove-intent-defect.md` | 缺陷定位：`walkRemove` 自清理仍落删除意图（`source=sync`） |
| `115pan-watch-old-dir-defect.md` | 缺陷 13：陈旧 watcher 把 `walkRemove` 的自清理报成「用户删除」（`no_local_record`） |
| `115pan-pickcode-invalidation.md` | 账本里的 pickcode 什么时候会失效（只查代码，不改） |

## 1.7 性能与可行性（2 篇）

归档理由：1.6.4 性能修复已完成；增量可行性分析的五档方案已被 2.0.x 的实际实现取代。

| 文件 | 原用途 |
| --- | --- |
| `115pan-perf-fix.md` | 115 网盘助手 1.6.4 · 全量同步性能修复（两处代码 + 一处明确不动） |
| `115pan-incremental-feasibility.md` | "能不能只走增量" —— 接口能力 + 当前实现 + 五档方案 |

## 1.8 P0 实施记录（2 篇）

归档理由：结论已并入 CHANGELOG 与 `open-items.md`。

| 文件 | 原用途 |
| --- | --- |
| `115pan-p0-fixes.md` | 115 网盘助手 · P0 修复组实施记录（2026-12-02） |
| `115pan-p0-shadow-ledger.md` | P0 影子账本：实施记录 |

## 1.9 设计稿（5 篇）

归档理由：均已实施或已决策；`sync-conflict-analysis` 是"先记账后清理"的决策依据，归档后仍可查。

| 文件 | 原用途 |
| --- | --- |
| `115pan-refactor-design.md` | 115 网盘助手：兼容性重构总体设计 |
| `115pan-fixed-scrape-cleanup-design.md` | 固定名刮削件「目录空了才删」——设计（1.6.10 候选） |
| `115pan-sidecar-cleanup-design.md` | 删除媒体时连带清理之侧车 —— 设计（1.6.9 候选） |
| `115pan-safety-valve-and-export.md` | 1.6.8 清理安全阀方案 + `export_dir` 最小验证方案 |

## 1.10 旧交接（2 篇）

归档理由：内容已由 `docs/p115assistant-handover.md`（2.0.3 重写版）取代。

| 文件 | 原用途 |
| --- | --- |
| `115pan-handoff.md` | 115 网盘助手 · 现状摸底与交接 |
| `115pan-handover.md` | 115 网盘助手 · 交接文档 |

## 1.11 过程记录（1 篇）

归档理由：阶段性续跑指令，任务已结束。

| 文件 | 原用途 |
| --- | --- |
| `115pan-resume-after-p2.md` | 阶段 2 处置与续跑指令（给运维） |


## 补归档（2026-12-14，7 篇）

> 从 `generated/` 整批移入，原因：`generated/` 已清空，历史草稿统一归档；内容未改，仅作证据留存。

| 文件 | 原用途 |
| --- | --- |
| `docs-audit.md` | 文档审计记录 |
| `listener-redesign.md` | 监听/同步耗时拆分设计 |
| `retransfer-reverse-delete-design.md` | 重传 × 反向删除设计 |
| `retransfer-reverse-delete-impact-analysis.md` | 重传 × 反向删除影响分析 |
| `retransfer-reverse-delete-plan.md` | 重传 × 反向删除实施方案 |
| `reverse-delete-chain-and-config.md` | 反向删除链路与配置说明 |
| `reverse-delete-redesign.md` | 反向删除改版设计 |
