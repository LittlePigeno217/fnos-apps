# 实施计划：重传覆盖 × 反向删除共存（分批 / 验收 / 回退）

> 上游文档
> - 设计：`generated/retransfer-reverse-delete-design.md`
> - 影响分析：`generated/retransfer-reverse-delete-impact-analysis.md`（本文的 R 编号全部来自该文）
>
> 目标：在**不产生误删**的前提下，分 5 批把「重传写回身份 + 事务记录 + 五证据自动删」落地，最后一批才放开共存开关。
> 纪律：任何一批不达标，不得进入下一批；放开共存（B4）是唯一的"能力扩张"批次，前面全是收紧或开关关闭。

---

## 0. 总体顺序与依赖

```
B0 护栏基线（只收紧，无新能力）
   ├─ 解决：风险 2（多配对同目录）、风险 3 前半（写序/size）
   └─ 依赖：无
B1 事务基础设施（开关默认关，行为与现在一致）
   └─ 依赖：无（可与 B0 并行开发，但必须先于 B2 合并）
B2 接入上传/冲突链路（仍开着互斥，反向删除关着也要跑通）
   └─ 依赖：B1
B3 旁路收口（同步清理 / 查重 / 空目录 / 网盘页 / once 记录 / 待重建标记）
   └─ 依赖：B2（要用 journal 的 transient 查询）
B4 放开共存 + 强证据自动删（唯一扩张批次）
   └─ 依赖：B0 + B1 + B2 + B3 全部验收通过
B5 可观测性与体验（状态卡 / 审计页 / 漏删指标）
   └─ 依赖：B4（可后置，但不能阻断 B4 上线后的观察）
```

**必须最先落地（放开共存前一条都不能缺）**：R3-1、R3-2、R3-3、R2-1、R2-2、R2-3、R10-1、R10-2、R10-3、R4-1、R4-2、R7-1、R7-2、R5-1、R8-1、R9-1、R9-2、R1-1、R1-2、R1-3、R1-4、R11-1、R11-2、R6-1、R6-2。

**可以后续（不影响安全性）**：R5-2（抑制清单过期）、B5 的全部观测量化与 UI 打磨、`retransfer_audit.jsonl` 的轮转策略、`retransfer_grace_ms` 的配置化。

---

## 1. 批次总览

| 批 | 名称 | 主要改动 | 解决的风险 | 行为变化 | 开关默认 |
| --- | --- | --- | --- | --- | --- |
| B0 | 护栏基线 | 保存映射硬拦同目录；resolver 唯一性前置；写回 size 真值；identity_gen 语义 | 风险 2、风险 3 前半 | 只收紧 | 无开关（永久） |
| B1 | 事务基础设施 | `retransfer-journal.js`、`_saveStrmRecords` 返回值、台账新字段、审计文件骨架 | 无（为后续铺路） | 无 | `strm_retransfer_journal=false` |
| B2 | 事务接入 | `_begin/_stage/_commit`、上传与冲突分支、启动对账 | 风险 3 后半（写序） | 重传路径多一次落盘 | 关闭→打开，互斥仍在 |
| B3 | 旁路收口 | 同步 transient 跳过、dup 互斥、抑制清单参与判定、空目录守卫、网盘页 stale、once 保护、24h 重建标记 | 风险 1、风险 3 后半、风险 2 残留 | 只收紧 | journal 仍需开 |
| B4 | 放开共存 | 删除互斥校验、五证据自动删、UI 文案与状态卡 | 完成目标 | 能力扩张 | `strm_auto_rebuilt_delete=true`（可关） |
| B5 | 观测与迭代 | 状态卡、漏删指标、阈值配置 | 无 | 无 | — |

---

## 2. B0 护栏基线

### 改什么

| 规则 | 改动 | 文件/函数 |
| --- | --- | --- |
| R10-1 | `saveStrmMapping` 增加 `target_dir` 冲突校验：与其它启用映射相同或互为前缀 → 拒绝保存，返回冲突路径。存量配置启动时扫描，冲突映射只 WARN + 相关路径写入 `pending_confirm` | `server.js` `saveStrmMapping`、`_syncWatcher` 启动段 |
| R10-2 | resolver 前置：该 `path` 被 ≥2 条记录引用 → 放弃自动。**先只做判定 + 日志，不改变现有删除结果**（黄灯期 1 周） | `_deleteTrackedEntry` 入口 |
| R10-3 | `_removeRecordByPath` 按 `mapping_id` 精确清理，命中 >1 条只删对应那条 | `_removeRecordByPath` |
| R2-2 | `accountStrm` 写入 `fileItem.size` / `fileItem.mtime` 真值（替代 `size:0`） | `_maybeAutoStrmForFile` 的 `accountStrm` |
| R2-3 | `_upsertStrmRecord` 的 `sameFile` 判据加 `identity_gen`；变化即清 `verify_state/verify_at` | `_upsertStrmRecord` |
| R11-2 | 同上（与 R2-3 同一处实现） | 同上 |

### 为什么最先

- R10-1/2/3 是风险 2 的唯一根治点，且与事务无关，越早上线越好；存量冲突数据现在就在，不修就是留着误删窗口。
- R2-2 是"全自动能否成立"的前提。size 恒为 0 时，五证据永远不成立，B4 上线等于空转，用户会误以为功能坏了。
- 这批**不新增任何自动删除能力**，最坏情况是"某些配对保存失败"或"某些路径不再自动删"（都是收紧）。

### 怎么验证

| 场景 | 操作 | 断言 | 通过判据 |
| --- | --- | --- | --- |
| V0-1 同目录被拒 | 建映射 A（输出 `/media/lib`），再建映射 B（同一目录） | 返回错误，文案含冲突路径；`config.strm_mappings` 长度不变 | 手工调 `save_strm_mapping` 两次，第二次 error |
| V0-2 嵌套被拒 | A 输出 `/media/lib`，B 输出 `/media/lib/sub` | 同上 | 同上 |
| V0-3 存量冲突只告警 | 预置两条同目录映射，重启 | 启动日志出现冲突 WARN；相关路径 `pending_confirm` 增加；**没有 deleteFile 调用** | 影子脚本断言 deleteFile 次数 0 |
| V0-4 size 真值 | 上传一个 100MB 文件，跑 `_maybeAutoStrmForFile` | `strm_records` 该条 `size === 云端 item.size`，非 0 | 单测断言 |
| V0-5 identity_gen 清 verify | 同 rel 换 pickcode 且 gen+1 | `verify_state === ""`、`verify_at === 0` | 单测断言 |
| V0-6 回归 | `node --test tests/*.test.js` | 全过（含原有 694 项） | 0 失败 |

### 回退

- 代码级回退：还原 `server.js`（`manual-backup/<ts>/`）。
- 配置级回退：无（R10-1 是硬校验，回退只能靠代码）。因此这条必须在**预发**验证完 V0-1/2 再上真机。
- 数据级：无写入，无需清理。
- 触发回退的条件：出现"正常配对无法保存"的用户反馈，且确认是校验误判（例如符号链接路径解析差异）。

---

## 3. B1 事务基础设施

### 改什么

| 规则 | 改动 | 文件 |
| --- | --- | --- |
| — | 新增 `server/retransfer-journal.js`：`begin/stage/commit/abort/finish/list/transient/get`，原子写（tmp+fsync+rename），终态保留 24h | 新文件 |
| — | `_saveStrmRecords` 返回 boolean，失败记 WARN | `server.js` |
| — | 台账新字段 `identity_gen/identity_source/identity_at`（写入侧先只透传，判定留到 B3/B4） | `_upsertStrmRecord` |
| — | 审计文件骨架 `retransfer_audit.jsonl`（append + 5MB 轮转） | `server.js` 或新模块 |
| R2-1 前半 | 写序准备：把"写 `.strm`"抽成 `_writeStrmContent(target, content)` 单一入口，供 B2 调整调用顺序 | `_maybeAutoStrmForFile` |
| — | 开关 `strm_retransfer_journal`（默认 false） | 配置白名单 + UI 保存链路 |

### 为什么这一批不改行为

开关关闭时：`_beginRetransfer` 直接返回 `{ok:true, gen:0, disabled:true}`；`transient()` 恒 false；`_commitRetransfer` 退化为原来的 `accountStrm` 调用。因此 B1 上线后，任何用户路径的行为与改造前一致。

### 怎么验证

| 场景 | 操作 | 断言 | 通过判据 |
| --- | --- | --- | --- |
| V1-1 原子写 | 单测：写入后 kill 进程再读 | 读到的是完整 JSON 或旧版本，无半截 | 单测 20 次循环 |
| V1-2 写盘失败可见 | mock `fs.renameSync` 抛错 | `_saveStrmRecords` 返回 false，日志 WARN，主流程不崩 | 单测 |
| V1-3 开关关闭等价 | 关闭开关跑全量同步 | `strm_records` 与改造前逐字段一致（除新增字段为空） | 对比脚本 diff 为空 |
| V1-4 回归 | 全量测试 | 0 失败 | 同 V0-6 |
| V1-5 旧数据兼容 | 用真实 `strm_records.json` 副本启动 | 能读、能写、新增字段缺省不报错 | 启动日志无 ERROR |

### 回退

- 删开关即回旧路径（`strm_retransfer_journal=false`），不需要还原代码。
- journal 文件残留无害：transient 恒 false，不参与任何判定。

---

## 4. B2 事务接入（仍开着互斥）

### 改什么

| 规则 | 改动 | 位置 |
| --- | --- | --- |
| R1-1 | `_beginRetransfer` 落盘成功后才允许 `deleteFile`；失败即放弃重传 | `resolveUploadConflicts` reupload 分支、`_handleIdentityConflict` reupload 分支 |
| R1-2 | 删源前校验不在任何 `target_dir` 内，命中则跳过并 WARN | 上传成功分支 `fs.unlinkSync` 前 |
| R1-3 | 删源后 `noteSelfCleaned(filePath)` | 同上 |
| R1-4 | 对账禁止用本地源文件存在性 | `_reconcileRetransfers` |
| R9-2 | 允许 `old_fileid` 为空（云端已被人工删） | `_beginRetransfer` |
| R2-1 | commit（台账）→ 写 `.strm` 顺序；commit 失败不写 `.strm` | `_maybeAutoStrmForFile` |
| — | 启动对账 `_reconcileRetransfers()`，在 watcher 启动前 | 构造/`start()` |
| — | `_stageRetransfer` 在 `uploadFile` 返回后立即调用 | 上传成功分支 |

### 为什么这一批还不放开

互斥校验（`_reuploadReverseDeleteConflict`）仍在，所以"重传进行中反向删除开火"这条路径在真机上仍不存在。B2 的目的是把事务链路跑通、把重启恢复跑对，风险只落在"重传本身"。

### 怎么验证

| 场景 | 操作 | 断言 | 通过判据 |
| --- | --- | --- | --- |
| V2-1 正常重传 | 单文件改内容 → reupload | journal 走到 `committed`；台账 pickcode = 新；`.strm` 含新 pickcode | 影子脚本读三处一致 |
| V2-2 删除旧失败 | fake client `deleteFile` 抛错 | journal `failed`；台账仍是旧 pickcode；**不进入上传** | 单测 |
| V2-3 上传失败 | fake `uploadFile` 返回 success:false | journal `failed`；台账旧身份；`pending_confirm` 出现（reason `retransfer_incomplete`） | 单测 |
| V2-4 台账写盘失败 | mock `saveStrmRecords` 抛错 | journal `committed_pending`；`.strm` **未被改写**（仍是旧内容）；重试计数 +1 | 单测；这是 R2-1 的核心断言 |
| V2-5 重启对账 A | journal `uploading_done` + 云端已有新 pickcode | 启动后 `committed`，台账更新 | 重启脚本 |
| V2-6 重启对账 B | journal `uploading` + 云端无文件 | 启动后 `failed` + `pending_confirm`；**deleteFile 0 次** | 重启脚本 |
| V2-7 删源安全 | 构造上传源与输出目录重叠（绕过保存校验） | 不删源；日志 WARN | 单测 |
| V2-8 回归 | 全量测试 + 一次真实小目录上传 | 0 失败；上传后 .strm 与台账正确 | 0 失败 |

### 回退

- 开关关闭即可回到旧行为（`strm_retransfer_journal=false`）。
- 若出现"重传卡在 `committed_pending`"：保持开关关闭，手工核对台账（用影子脚本读 journal + 云端 `getItem`），必要时按 journal 的 `new_pickcode` 手工修正台账；journal 文件可保留供排查。

---

## 5. B3 旁路收口（防误删的主体）

这一批是"放开共存"之前必须全部落地的部分，逐条对应影响分析里的高危链路。

### 5.1 改什么

| 规则 | 改动 | 位置 | 解决哪条风险 |
| --- | --- | --- | --- |
| R3-1 | `_runStrmMapping` 入口取一次 `transientSet`，在 upsert / walkRemove / 写意图三处统一跳过，且不计入任何计数 | `_runStrmMapping` | 风险 1 |
| R3-2 | `walkRemove` 删 `.strm` 必须写 `selfCleaned`，且不写删除意图（校验 `removedByCleanup` 未被破坏） | `_removeMediaTree` / 清理段 | 风险 1 |
| R3-3 | 事务进行中整体延后 `_scheduleUploadStrmSync`（不是局部跳过） | `_scheduleUploadStrmSync` | 风险 1 |
| R4-1 | `dupExecute` 互斥集合加入 `_retransferPaths` 非空即拒 | `dupExecute` | 风险 3 |
| R4-2 | `dupExecute` 拒绝账本内的 `.strm`；未命中的 `.strm` 允许但 `noteSelfCleaned` | `dupExecute` | 风险 3 |
| R5-1 | `_processTombstone` 的 transient 判定并入 `_dupSuppressCheck` 命中 | `_processTombstone` | 误删（小概率） |
| R7-1 | `force_cleanup` 只跳过闸门，不跳过 transient | `_runStrmMapping` | 风险 1 放大 |
| R7-2 | 熔断统计排除 transient（分子分母都排） | `_cleanupGuard` 统计段 | 风险 1 放大 |
| R8-1 | `_cleanupCloudDirs` 删目录前检查 transient + 该 cloud_dir 被 ≥2 条记录引用 | `_cleanupCloudDirs` | 级联误删 |
| R9-1 | `diskDelete` 成功后反查台账标 `identity_stale`；反向上遇 stale 一律 `pending_confirm`，禁名字兜底 | `diskDelete`、resolver | 风险 2 残留 |
| R11-1 | `once:` 记录不进入强证据自动删；`_commitRetransfer` 保留原 `mapping_id` | `_resolveIdentity`、`_commitRetransfer` | once 升级 |
| R6-1 | 新增 `rebuild_guard_until`（now+24h），`dismiss` 与记录重建时设置；期间禁自动删 | `dismiss`、`_upsertStrmRecord` 调用侧 | 重建后立刻删 |
| R6-2 | `_commitRetransfer` 清除该标记 | 同上 | 重传后能正常删 |
| R5-2 | 抑制清单条目加 `expires_at`（默认 7 天） | `_dupSuppressAdd` | 永久漏删 |

### 5.2 关键实现约束

1. `transientSet` 必须是**快照**（进入函数时取一次），不能在循环里反复读 journal，否则性能塌方（当前全量同步对 3000+ 记录）。
2. 所有"跳过"必须分计数：`skipped_transient`、`skipped_intent`、`skipped_stale`，不能混进 `skipped`。否则用户看到"跳过 N 条"无法判断是否正常。
3. `_cleanupCloudDirs` 的"目录被引用"检查要覆盖**所有映射**的记录，不只是当前 mapping。
4. `identity_stale` 与 `rebuild_guard_until` 都是记录字段，必须进 `_upsertStrmRecord` 的白名单，否则同步一写就丢。

### 5.3 怎么验证

| 场景 | 操作 | 断言 | 通过判据 |
| --- | --- | --- | --- |
| V3-1 空窗期同步不删投影 | 事务 `uploading`，云端无文件，跑全量同步 | 该路径 `.strm` 仍在；`counts.removed` 不含它；不写删除意图 | 单测 + 影子 |
| V3-2 空窗期反向删除不删云端 | 事务 `uploading`，删除 `.strm` 触发 `_tick` | `deleteFile` 0 次；`summary.transient === 1`；无墓碑 | 单测（RT-1/RT-2 同型） |
| V3-3 事务期间 dup 被拒 | 事务 `uploading`，点查重处理同一文件 | 返回 rejected，reason 含"正在重传"；文件未被移动 | 单测 |
| V3-4 dup 对 `.strm` 拒收 | 查重处理一个账本内 `.strm` | rejected；文件不动 | 单测 |
| V3-5 抑制清单防误删 | 加抑制清单条目 → 删 `.strm` | 不自动删云端；转 `pending_confirm`（reason 命中抑制） | 单测 |
| V3-6 强制清理不越权 | `force_cleanup:true` + 存在 transient 路径 | 该路径仍不处理；其余正常清理 | 单测 |
| V3-7 熔断不被重传触发 | 事务进行中跑同步 | 熔断计数为 0，不进入冷却 | 单测 |
| V3-8 空目录不误删 | 目录内另有 1 条其它映射的记录 | 目录不删；日志 WARN | 单测 |
| V3-9 网盘页删云端后不按名字删 | `diskDelete` 后删 `.strm` | 记录标 `identity_stale`；结果 `pending_confirm`；`deleteFile` 0 次 | 影子脚本 |
| V3-10 once 记录不自动删 | `once:<cid>` 记录 + 五证据齐全 | 仍 `pending_confirm` | 单测 |
| V3-11 24h 重建保护 | `dismiss` 后立刻删 `.strm` | 24h 内不自动删 | 单测（注入 now） |
| V3-12 回归 | 全量测试 | 0 失败 | 0 失败 |

### 5.4 回退

- 本批全部是"收紧"，回退只需还原代码；数据字段（`identity_stale`/`rebuild_guard_until`）残留无害（旧代码忽略）。
- **不允许**用"关掉 `strm_reverse_delete`"当借口上线 B3 半成品：本批的验收必须在反向删除开启状态下完成。

---

## 6. B4 放开共存（唯一扩张批次）

### 前置门禁（缺一不可）

1. B0～B3 全部验收通过，且真机连续运行 ≥ 7 天无相关 WARN。
2. 影子验证的 15 个用例（RT-1～RT-15）全绿。
3. 真机 `strm_delete_status` 中 `pending_confirm` 数量稳定，无异常增长。
4. 用户已确认"接受漏删"（五证据不成立时转待确认，而不是猜）。

### 改什么

| 规则 | 改动 | 位置 |
| --- | --- | --- |
| — | 删除/禁用 `_reuploadReverseDeleteConflict` 与 `_validateDangerousCombos` 里的调用 | `server.js:2707`、`2827` |
| — | `_processTombstone` 插入 transient 分支（在 `existsSync` 之后、闸门前） | `_processTombstone` |
| — | 新增 `_resolveIdentity`：五证据（同映射 / 同 cloud_dir / 同名唯一 / size 完全一致 / pickcode 未被他人占用） | 新增 |
| — | `_deleteTrackedEntry` 按 `resolver` 分流（ledger / rebuilt / confirmed），写 evidence | `_deleteTrackedEntry` |
| — | `summary.transient` 单独计数 | `_drainTombstones` |
| — | UI：解除互斥提示改说明卡；待确认列表显示 reason 与证据；状态卡显示 `rebuilt_deletes_24h` | `app/ui/index.html` |
| — | 开关 `strm_auto_rebuilt_delete`（默认 true，可关） | 配置 |

### 怎么验证

| 场景 | 操作 | 断言 | 通过判据 |
| --- | --- | --- | --- |
| V4-1 五证据全中自动删 | 单文件重传 → 删 `.strm` | `deleteFile` 1 次，目标是新 pickcode 的 fileid；历史里出现"按重建身份删除" | 影子脚本 + 真机 |
| V4-2 候选不唯一 | 同目录 2 个同名 | `pending_confirm`，`deleteFile` 0 次 | 单测 |
| V4-3 size 不符 | 唯一同名，size 差 1 字节 | `pending_confirm`，0 次 | 单测 |
| V4-4 pickcode 被占用 | 另一条记录用同一 pickcode | `pending_confirm`，0 次 | 单测 |
| V4-5 跨映射 | 只在另一个映射找到同名 | `pending_confirm`，0 次 | 单测 |
| V4-6 空窗期（真机） | 重传进行中手工删 `.strm` | 0 次；日志"传输中，暂不处理" | 真机单目录 |
| V4-7 开关关闭 | `strm_auto_rebuilt_delete=false` | 只走 ledger 身份，不重建；行为回到 B3 | 配置切换测试 |
| V4-8 首周观察 | 真机跑 7 天 | `rebuilt_deletes_24h` 与用户实际删除次数一致；无投诉 | 日终核对 |

### 回退

- **一级（秒级）**：`strm_auto_rebuilt_delete=false` → 立即停止重建身份删除，其他不变。
- **二级（分钟级）**：`strm_reverse_delete=false` → 反向删除整体停摆，只记录意图。
- **三级（还原代码）**：还原 `server.js` + `app/ui/index.html`，重启；journal 与新增字段残留无害。
- 触发任一级的硬条件：出现任何一次"用户确认没删、云端却被删"的实例 → 直接一级回退 + 冻结 B4。

---

## 7. B5 观测与迭代（可后置）

| 项 | 内容 | 验收 |
| --- | --- | --- |
| 状态卡 | `status.retransfer ={ active, failed, committed_24h, rebuilt_deletes_24h, last_error}` | 界面可见且与 journal 一致 |
| 漏删指标 | 待确认列表按 reason 分组计数；`pending_never_attempted` 复用 | 数字与实际条目一致 |
| 审计 | `retransfer_audit.jsonl` 轮转、按 14 天裁剪 | 文件不超过 2 个 |
| 阈值配置 | `retransfer_grace_ms`、抑制清单 `expires_at` 可配 | 改配置后生效 |

回退：纯展示，无风险；出问题隐藏入口即可。

---

## 8. 每批的通用验收命令

```bash
# 在 fnos 目录执行
node --check server/server.js
node --check server/retransfer-journal.js
node --test tests/*.test.js
node --test tests/retransfer-journal.test.js
node --test tests/retransfer-transient.test.js
node --test tests/identity-resolver.test.js
```

影子验证（不动真实 115）：`require` 线上 `server.js`，注入 fake client，记录 `deleteFile/getItem/uploadFile` 调用序列，数据目录指向临时目录。

**验收硬指标（每批都必须满足）**：

1. 全量测试 0 失败。
2. 涉及删除的用例，`deleteFile` 调用次数与预期**逐个相等**（不是"大致"）。
3. 启动日志无 ERROR；重启后 journal `active` 归零或全部转终态。
4. 备份目录存在且时间戳对应当前批次。

---

## 9. 误删方向的"反向验证"清单（贯穿各批）

每条都要有专门用例，验证的是"不该删的时候一次都没删"：

| 编号 | 不该发生的删除 | 归属批次 |
| --- | --- | --- |
| N-1 | 事务中间态（preparing/deleting_old/uploading/uploading_done/committed_pending）下删云端 | B2/B3 |
| N-2 | 同步刚清理掉的 `.strm` 被当成用户删除 | B3 |
| N-3 | 抑制清单命中的路径被自动删 | B3 |
| N-4 | `once:` 记录被自动删 | B3 |
| N-5 | 24h 重建保护期内被自动删 | B3 |
| N-6 | 同一 path 多条记录时删云端 | B0/B3 |
| N-7 | 目录内还有其它映射记录时删空目录 | B3 |
| N-8 | 网盘页手工换过文件的路径被按名字删 | B3 |
| N-9 | 查重移走文件后云端被删 | B3 |
| N-10 | 关闭 `strm_auto_rebuilt_delete` 后仍发生重建删除 | B4 |

---

## 10. 时间与人力建议

| 批 | 预估 | 关键角色 |
| --- | --- | --- |
| B0 | 0.5 天 | 后端 + 测试（V0-1/2 需手工调接口） |
| B1 | 1 天 | 后端（journal 模块 + 单测） |
| B2 | 1.5 天 | 后端（接线 + 重启对账） |
| B3 | 2 天 | 后端 + 测试（旁路多，用例最多） |
| B4 | 1.5 天 | 后端 + 前端（文案/状态卡） |
| 影子验证 + 真机 7 天 | — | 运维配合 |

批次之间**不合并提交**：每批一个独立提交 + 一个 `manual-backup/<ts>/` 备份，便于按批回退。

---

## 11. 一句话总结

先把"不可能误删"的地基（B0～B3）全部铺完，再开闸（B4）。开闸那一刻，能自动删的只有一种情况：同一映射、同一目录、同名唯一、大小一致、身份没被占用。其余一律转待确认——宁可留垃圾，不删错文件。任何一批不达标，就在那一批停下，不要往下推。
