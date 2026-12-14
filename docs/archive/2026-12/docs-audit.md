# 项目文档盘点与整理建议（按 2.0.3 代码复核版）

> 范围：p115assistant / fnos-apps 相关文档
> 复核时间：2026-12-10（初版基于 1.7.1 副本，本版已按 2.0.3 代码重核）
> 口径：项目仓库里真正的 `docs/` 只有 1 篇。事实上的文档库是两处：
> ① `generated/` 下 54 篇 `115pan-*.md`；
> ② `Projects/fnos-apps/docs/` 下 7 篇（跨应用 + 2 篇 p115assistant 专题）。

---

## 0. 代码基线（本版修正）

| 项 | 初版判断 | 复核后事实 |
| --- | --- | --- |
| 工作区代码版本 | "只有 1.7.1 副本" | **错**。`Projects/fnos-apps/apps/p115assistant/` 就是 **2.0.3 源码**（`VERSION`=2.0.3，`server.js` 10532 行），与线上部署产物逐文件一致 |
| 文档最高版本 | 1.7.1 | 确认。仍落后 3 个版本 |
| 媒体账本 | "21 篇在讲已下线功能" | **修正为 15 篇**（见 §0.1） |
| 失效引用 | "17 篇，主要是脚本旧名" | **修正**：脚本没改名，是路径口径混用（见 §4） |

**新增的部署基线**：`Projects/p115assistant-2.0.3/`（线上部署产物，34 文件 / 1.5M，`runtime-manifest.json`、`store.js`、前端徽标三处均为 2.0.3）。

### 0.1 初版结论的三处修正

**修正 1：媒体账本"21 篇" → 15 篇。**
初版用 `ledger` 宽匹配，把两类**仍在用**的东西算了进去：

| 实际对象 | 篇数 | 状态 |
| --- | --- | --- |
| 媒体账本（`ledger.js` / `ledger_verify` / `library_drop`） | **15** | **确实下线**（`server.js:43` 注释确认，仅存注释） |
| 删除意图台账（`intent-ledger.js` / `strm_delete_intents`） | 28 | **仍在用**，不是过时 |
| 影子账本（`shadow.js`） | 32 | **仍在用**，不是过时 |

所以"讲已下线功能"的准确范围是 15 篇，且其中多数是部署单/历史记录，本来就该归档，不属于"需要重写"。

**修正 2：`trusted_origins` / `export_dir` 的结论确认无误。**

- 4 篇提 `trusted_origins` / "可信来源"：`handoff`、`trusted-origins-removal`、`ui-all-layout`、`ui-ia-redesign`。2.0.3 代码 **0 命中**，确认已移除。
- 6 篇提 `export_dir`：`deploy-1.6.8`、`export-pickcode-analysis`、`handover`、`incremental-feasibility`、`safety-valve-and-export`、`vs-p115strmhelper`。2.0.3 代码 **0 命中**，确认从未实现。

**修正 3：`scripts/gen_runtime_manifest.py` 不是失效引用。**
该脚本存在于 `Projects/fnos-apps/scripts/gen_runtime_manifest.py`，`update.sh` 同样存在。初版把它判为"旧名字、照抄会失败"是**误判**，原因是基准目录选成了部署产物（没有 `scripts/`）。真正的路径问题是 `www/index.html` 与 `ui/index.html` 混用（见 §4）。

### 0.2 2.0.3 已实现、但文档里完全没有的东西

这是本次复核最重要的发现：**多篇文档讨论的"要不要做"，线上已经做完了。**

| 能力 | 代码证据 | 文档覆盖 |
| --- | --- | --- |
| 重传事务记录 | `server/retransfer-journal.js`（208 行，状态 `begin/deleting/uploading/uploaded/committed/committed_pending`） | **无** |
| 上传增量（脏集合 + 目录状态） | `server/upload-incremental.js`（251 行，`upload_dirty.json` + `upload_dir_state.json`，6 小时强制深扫） | **无** |
| 待重建标记（放弃并重建后禁删） | `server/rebuild-pending.js`（184 行，1.7.7 修"放弃并重建后仍会删云端"） | **无** |
| STRM 目录状态 | `server/strm-dir-state.js`（168 行） | **无** |
| 自动删除运行记录 | `server/auto-delete-runs.js` | **无** |
| 签到账本 | `server/checkin-ledger.js` | **无** |
| STRM 增量开关 | 配置项 `strm_incremental` | 22 篇提到"增量"，但都是 1.6.x 的可行性讨论，结论已被实现超越 |

结论：`115pan-handover.md` 停在 1.7.1 不是"少更新几次"，而是**缺了整整一层任务链**（重传事务、增量上传、待重建标记），必须重写，不能打补丁。

---

## 1. 盘点总表（分类不变，理由已按 2.0.3 校正）

| 类别 | 篇数 | 建议 | 理由 |
| --- | --- | --- | --- |
| 版本部署单（deploy-1.6.4～1.7.0、deploy-log、deploy-prep、release-1.6.12） | 16 | **归档** | 一次性执行记录，步骤与 2.0.3 不匹配 |
| 真机验证卡（validation-steps-0-7 / 8-12、nas-verification-steps） | 3 | **归档**（留 1 篇作回归用例库） | 阶段编号已对不上 |
| 清理方案（cleanup-plan / -2 / -3） | 3 | **归档**，合并 1 篇总结 | 三轮均已执行完 |
| 配置专题（config-conflict-matrix、config-copy-style、config-recrypto、trusted-origins-removal） | 4 | 前 3 篇**归档**；第 4 篇**删除** | 对象已不存在 |
| UI 设计（ui-all-layout、ui-ia-redesign、ui-momo-style、ui-redesign、ui-wnagpan-layout） | 5 | **合并归档**为 1 篇 | 5 篇互相重复，Momo 已实施 |
| 缺陷记录（browsecache、orphan-records、walkremove-intent、watch-old-dir、pickcode-invalidation） | 5 | **归档** + 抽 1 页回归索引 | 已修复，价值在复现步骤 |
| 性能（perf-fix、incremental-feasibility） | 2 | **归档** | 结论已被 2.0.3 实现超越 |
| 计划（18-expiry-plan、p12-plan、test-library-plan） | 3 | **更新**或**归档** | 需人工确认未完成项 |
| 交接（handoff、handover、resume-after-p2） | 3 | handoff **删除**；handover **重写**；resume **归档** | handover 缺 2.0.x 整层任务链 |
| P0 实施记录（p0-fixes、p0-shadow-ledger） | 2 | **归档** | 结论已并入 CHANGELOG |
| 设计稿（refactor-design、sync-conflict-analysis、fixed-scrape-cleanup-design、sidecar-cleanup-design、safety-valve-and-export） | 5 | **归档**（sync-conflict-analysis 留作决策依据） | 已实施或已决策 |
| 对照评估（vs-p115strmhelper、export-pickcode-analysis） | 2 | **更新** | 结论随版本变化 |
| 待办（open-defects） | 1 | **必须更新** | 自称"单一来源"却停在 1.6.8 |
| `Projects/fnos-apps/docs/`：README、add-app、architecture、audit-open-items、fnnas-app-requirements | 5 | README/architecture **更新**；其余保留 | 索引与架构未反映 2.0.3 |
| `Projects/fnos-apps/docs/`：strm-play-chain、strm-remote-guide | 2 | **更新** | 10 月内容，早于 1.6 全部改造 |
| `Projects/fnos-apps/docs/archive/` | 4 | **保留** | 已是归档区 |

---

## 2. 必须优先处理的 6 篇

| 文档 | 问题（按 2.0.3 校正） | 动作 |
| --- | --- | --- |
| `generated/115pan-handover.md` | 停在 1.7.1，缺重传事务、上传增量、待重建标记、STRM 目录状态整层 | **重写** |
| `generated/115pan-open-defects.md` | 停在 1.6.8，与 `audit-open-items.md` 打架 | **合并或下线** |
| `Projects/fnos-apps/docs/README.md` | 索引未反映 2.0.3 与文档分区 | **更新** |
| `Projects/fnos-apps/docs/architecture.md` | 未含 2.0.3 任务链（增量上传 / 重传事务 / 调度） | **更新** |
| `Projects/fnos-apps/docs/p115assistant-strm-play-chain.md` | 早于 1.6 全部反向删除改造 | **更新或归档** |
| `generated/115pan-config-conflict-matrix.md` | 53KB，含已下线 ledger 与已移除配置 | **归档** + 抽取仍有效部分 |

---

## 3. 建议删除的 4 类

1. `generated/115pan-handoff.md`（1.4.9 交接，已被 handover 取代，标题只差一个字母）。
2. `generated/115pan-trusted-origins-removal.md`（对象已从代码移除）。
3. `generated/115pan-deploy-log.md`（2.9KB 流水，信息已被 CHANGELOG 覆盖）。
4. `generated/115pan-cleanup-plan.md` 与 `115pan-cleanup-2-plan.md`（合并进 cleanup-3 总结后删原件）。

其余**归档而非删除**：缺陷记录是当前设计的证据链（例如 `walkremove-intent-defect` 正是"先记账后清理"的来源）。

---

## 4. 路径口径问题（修正初版的"17 篇失效引用"）

复核结论：**脚本没有失效**，`scripts/gen_runtime_manifest.py`、`scripts/update.sh` 都在 `Projects/fnos-apps/scripts/` 下。真正需要统一的是三种路径写法：

| 写法 | 出现篇数 | 对应位置 | 处理 |
| --- | --- | --- | --- |
| `fnos/app/server/server.js`、`fnos/app/ui/index.html` | 11 | 源码仓库（`Projects/fnos-apps/apps/p115assistant/`） | **正确**，保留 |
| `server/server.js`、`ui/index.html`（省略 `fnos/app/`） | 25 / 10 | 同上，只是省略前缀 | 建议统一补全前缀 |
| `www/index.html` | 11 | 部署产物（`Projects/p115assistant-2.0.3/www/`） | 建议标注"部署路径"，避免与源码路径混用 |

**建议**：在文档头部加一行"路径约定：源码路径以 `fnos/app/` 开头；部署路径以 `www/` 开头"，比逐篇改写更省事。

---

## 5. 重复内容簇（合并可减一半）

| 簇 | 篇目 | 重复度 | 建议 |
| --- | --- | --- | --- |
| 交接 | handoff / handover / resume-after-p2 | 高 | 合成 1 篇《交接与现状》 |
| 清理 | cleanup-plan / -2 / -3 | 高 | 合成 1 篇《测试资产清理记录》 |
| UI | ui-redesign / ui-ia-redesign / ui-all-layout / ui-wnagpan-layout / ui-momo-style | 中高 | 合成 1 篇《UI 现状与沿革》 |
| 部署 | deploy-1.6.4～1.7.0（12 篇） | 结构同构 | 留 1.7.0 作模板，其余归档 |
| 验证 | validation-steps-0-7 / 8-12 / nas-verification-steps | 中 | 留 D13 版，其余归档 |
| 缺陷 | browsecache / orphan-records / walkremove-intent / watch-old-dir | 中 | 各留复现步骤，原文归档 |

---

## 6. 建议目录结构

```
docs/
  README.md            # 索引 + 当前版本 + 路径约定
  architecture.md      # 现行架构（含 2.0.3 任务链）
  operations.md        # 部署 / 热更 / 回滚 / 排障
  strm-play-chain.md
  config-reference.md  # 由 conflict-matrix 抽取有效部分
docs/archive/
  2026-09/ 2026-10/ 2026-11/ 2026-12/
```

规则：新文档进 `docs/`，一次性记录直接进 `docs/archive/<年月>/`。`generated/` 现有 439 个 md，已成分散堆放地。

---

## 7. 执行顺序

1. 更新 6 篇"活的"文档（§2）。
2. 统一路径口径（§4），纯机械操作。
3. 按簇合并（§5），新文档里留"来源"一行。
4. 归档（§6），保留原文件名与内容。
5. 只删 §3 的 4 类，删前在 CHANGELOG 或 archive 索引留记录。

---

## 8. 风险

- **别按"版本号旧"删**：缺陷记录是当前设计的证据链。
- **别再把 `ledger` 一律当"已下线"**：删除意图台账（28 篇）与影子账本（32 篇）仍在用，误删会丢掉当前机制的说明。
- **`generated/` 里有正在被引用的设计稿**（本次三份新文档都在其中），先确认引用关系再移动。
- **源码与部署产物要分清**：`Projects/fnos-apps/apps/p115assistant` 是 2.0.3 源码，`Projects/p115assistant-2.0.3` 是部署产物；两者内容一致但结构不同，别混用行号。
