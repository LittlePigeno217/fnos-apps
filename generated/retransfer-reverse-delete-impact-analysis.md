# 影响分析：重传写回身份 × 现有功能交叉风险

> 配套文档：`generated/retransfer-reverse-delete-design.md`
> 性质：只分析，不改代码。行号取自工作区参照副本 `generated/ia-c1-c3-pending.HCc67W/candidate/apps/p115assistant/fnos/app/server/server.js`（8705 行），真机以函数名定位。
> 新逻辑三个组成部分：① 重传后把新身份（pickcode/size/mtime/cloud_path）写回台账；② 重传事务日志（`retransfer_journal.json` + transient 判定）；③ 五条证据全中才自动删。

---

## 0. 总览：交叉矩阵

图例：● 直接相互影响 / ○ 间接 / — 基本无关。★ = 可能导致误删的组合。

| # | 现有功能 | 影响 | 主要冲突点 | 需补规则 |
| --- | --- | --- | --- | --- |
| 1 | 上传后删源 | ● | 删源时机 vs 事务提交；删源路径可能落在输出目录 | R1-1/2/3 |
| 2 | 上传后生成 strm | ●★ | 现有写序是「先写 .strm 再写台账」，与设计要求相反 | R2-1/2 |
| 3 | 增量同步 / 全量同步 | ●★ | 同步的失效清理会在空窗期删 .strm，反手被反向删除当真 | R3-1/2/3 |
| 4 | 查重删本地 / 删云端 | ● | dup 与重传不互斥；删本地源文件会让事务中途失败 | R4-1/2 |
| 5 | 抑制清单 | ●★ | 清单只拦重建，不拦反向删除 | R5-1/2 |
| 6 | 待重建标记（24h 禁删） | ○ | 该标记在当前代码里**不存在**，只有 60s 级 selfCleaned | R6-1/2 |
| 7 | 强制清理孤儿 | ● | 熔断/跳闸统计会把 transient 算成缺失 | R7-1/2 |
| 8 | 空目录清理 | ●★ | 级联删上级目录，可能删掉别的投影还在用的目录 | R8-1 |
| 9 | 网盘页手动删除 | ●★ | 云端被人工换掉后，台账仍是旧身份 | R9-1/2 |
| 10 | 多配对同一输出目录 | ●★ | 同一 path 被两条记录引用，可能用错 mapping 去删 | R10-1/2/3 |
| 11 | strm 记录重建（一次/映射同步） | ● | `once:<cid>` 记录无稳定映射，重传写回时易被"升级" | R11-1 |

---

## 1. 上传后删源（`upload_delete_source`）

**会不会相互影响**：会。

**影响路径**
`server.js:4129` 上传成功 → `_maybeAutoStrmForFile` → `accountStrm()` 记账 → `server.js:4156` `fs.unlinkSync(filePath)`。
事务提交（`_commitRetransfer`）与删源都在同一段内，**当前顺序是「先 .strm、后台账、最后删源」**。若把 `_commitRetransfer` 接进 `accountStrm`，删源发生在其后，本身安全；但一旦实现者把 commit 挪到删源之后，就会产生「源已删、台账未写」的永久脱节。

另有一条现存硬校验：`_uploadDeleteSourceConflict`（`server.js:2681`）要求上传源不得与任何启用的 `target_dir` 重叠，否则拒绝保存。这条是正确的护栏，**不能因为本次改造被绕过**。

**要不要补规则**：要。
- **R1-1**：`_commitRetransfer` 必须早于 `fs.unlinkSync`；commit 失败则**不删源**（源还在才能重试）。
- **R1-2**：删源前再算一次「`filePath` 是否落在任一 `target_dir` 内」，命中则跳过删除并 WARN（防符号链接、大小写、`..` 绕过保存期校验）。
- **R1-3**：删源后调用 `noteSelfCleaned(filePath)`（`server.js:1599`）。否则一旦上传源与输出目录因配置漂移而重叠，watcher 会把自己删的源当成用户删除。
- **R1-4**：`_reconcileRetransfers` 判据里**禁止**使用本地源文件是否存在（删源是正常流程），只查云端。

---

## 2. 上传后生成 strm（`_maybeAutoStrmForFile`）

**会不会相互影响**：会，且是顺序性冲突（★误删窗口）。

**影响路径**
`server.js:7413` 起：先 `fs.writeFileSync(tmp)` → `fs.renameSync`（`.strm` 已可播）→ 再 `accountStrm()` 写台账（`server.js:7391`）。也就是说存在一个真实的短窗口：**新 `.strm` 指向新 pickcode，台账还是旧 pickcode**。设计要求的顺序恰好相反（先台账后 `.strm`），这是必须改的既有实现。

更糟的是 `accountStrm` 里 `size: 0, mtime: 0`：即使窗口期过去，台账里的 size 也永远对不上，"大小一致"证据恒假 → 强证据永不成立 → 全自动退化为全量待确认。

**误删交叉**：窗口期 + 用户恰在此刻删 `.strm` → `_deleteTrackedEntry` 拿旧 pickcode 找不到 → 旧代码按名字兜底（`server.js:48` 解析 `.strm` 内容得新 pickcode，可能反而正确）；若内容也读不到，则 `unresolved`（安全）。真正危险的是「旧 pickcode 恰好在同目录还能匹配到另一个文件」：副本同名不同身份时，pickcode 失配 → 走名字兜底 → 删掉那个同名文件。

**要不要补规则**：要。
- **R2-1**：写序改为 `_commitRetransfer`（台账落盘成功）→ 写 `.strm`；commit 失败则保留旧 `.strm`，事务停在 `committed_pending`。
- **R2-2**：`accountStrm` 写入 `fileItem.size` / `fileItem.mtime`（真值），并带 `identity_source="retransfer"`。
- **R2-3**：`_upsertStrmRecord` 的 `sameFile` 判据从「pickcode 相同」扩成「pickcode 相同且 `identity_gen` 相同」，否则重传换文件时 `verify_state` 会被误保留。

---

## 3. 增量同步 / 全量同步

**会不会相互影响**：会，且是**本次分析里最高危的一条**（★误删）。

**影响路径（三段各自独立）**

1. **upsert 覆盖**（`server.js:5705`）：全量同步按云端目录树重建记录。重传中间态时云端还没有新文件，`expectedByRel` 不含该路径，不会覆盖；但如果同步在事务 `committed` 之后、`.strm` 重写之前跑，会用云端新 pickcode 写一条 `size=真实值` 的记录——反而帮了忙。风险在**反方向**：同步拿着旧的快照跑，遍历到该路径时用旧 pickcode upsert，把刚提交的新身份冲掉。→ 需要 transient 跳过。
2. **失效清理 walkRemove**（`server.js:5630` 附近，调用 `_removeMediaTree`）：云端找不到对应媒体的 `.strm` 会被删掉并 `noteSelfCleaned`。若这一轮跑在**重传空窗期**（旧云端文件已删、新文件未传），该路径在云端"不存在"→ 被判定失效 → `.strm` 被本地删掉。紧接着反向删除轮询看到"`.strm` 消失"→ 但 selfCleaned 豁免通常能挡住（TTL ≥ 60s，`server.js:1601`）。**然而**：豁免是"一次性消费 + 进程内存"，若这中间重启、或两次轮询跨过 TTL、或清理走的是 `removedByCleanup` 之外的路径（例如临时文件 rename 失败分支），豁免丢失 → 墓碑建立 → 强证据命中（云端同名唯一 + size 一致）→ **删掉刚上传的新文件**。
3. **同步前删除意图对账**（`server.js:5360-5375`）：输出文件不存在且台账里有记录 → 写 `pending` 意图。如果在「临时文件 rename」之间被扫到，会写一条假意图，一票否决后续重建（漏删方向，不误删）。

**要不要补规则**：要。
- **R3-1**：`_runStrmMapping` 入口一次性快照 `transientSet`，在「upsert」「walkRemove 清理」「写意图」三处统一跳过；transient 路径不进任何计数。
- **R3-2**：`walkRemove` 删除 `.strm` 时必须同时写一条 `selfCleaned`，并且**禁止**对它写删除意图（现有 `removedByCleanup` 已做到，需确认新代码没破坏）。
- **R3-3**：重传事务进行中，`_scheduleUploadStrmSync` 的防抖同步整体延后（而不是局部跳过），避免半轮同步拿到不一致快照。

---

## 4. 查重：删本地 / 删云端

**会不会相互影响**：会。

**影响路径**
- `dupExecute`（`server.js:6665`）把本地重复副本移到 `trash/`（`_dupTrashTarget`），并写抑制清单（`server.js:6874`，`reason: dup_execute_trash`）。
- 互斥条件只有 `_strmBusy || uploadWorker.active()`（`server.js:6719`）。**重传事务不在这个判断里** → 用户点了重传（`resolveUploadConflicts`，独立调用、不走 upload worker），同时在查重页把源文件移走 → `client.uploadFile` 读不到文件 → 事务 `failed`，而云端旧文件**已经删了**。结果是云端文件丢失（既不旧也不新）。这条不是误删，但属于数据丢失，严重度同级。
- `lstat` 只校验"是普通文件"，**没有按扩展名过滤**（`server.js:6709`），所以 `.strm` 也可能被移入 trash。若移的是账本内的 `.strm`，反向删除会把它判成"用户删除"，进而删云端媒体——而查重的本意只是清理本地重复文件。

**要不要补规则**：要。
- **R4-1**：`dupExecute` 的互斥集合加上 `_retransferPaths`（任一非空即拒绝，理由"有文件正在重传"）。
- **R4-2**：`dupExecute` 对 `path.extname === ".strm"` 且命中账本的路径直接拒绝（reason：`"投影文件请用删除流程处理"`）；对未命中的 `.strm` 允许，但必须 `noteSelfCleaned`。

---

## 5. 抑制清单（`_dupSuppress*`）

**会不会相互影响**：会（★小概率误删）。

**影响路径**
抑制清单只被 `_projectionBlocked`（`server.js:3493-3505`）读取，作用是「不重建投影」。**反向删除链路完全不读它**。所以：
- 正常情况：dup 移走的是媒体文件，`.strm` 未消失 → 反向删除不触发 → 无影响。
- 危险情况：某个 `.strm` 被移入 trash / 或被同一批操作删掉，且抑制清单里有该路径 → 重建被拦住（对），但反向删除仍然照删云端（错）。用户的意图是"清理本地重复"，不是"删云端"。

**要不要补规则**：要。
- **R5-1**：`_processTombstone` 的 transient 判定里并入 `_dupSuppressCheck(path)` 命中 → 视为"应用自己动的文件"，跳过自动删除、不写墓碑（与 selfCleaned 同级）。
- **R5-2**：抑制清单条目加 `expires_at`，避免历史条目永久让某些路径无法自动删（否则变成永久漏删，用户会以为功能坏了）。

---

## 6. 待重建标记（放弃并重建后 24h 内禁删）

**会不会相互影响**：间接，且**当前代码里没有这个标记**。

**影响路径**
`dismiss`（`server.js:1935`）→ `_reviveDeleteIntent` → `_removeRecordByPath`，之后靠同步重建 `.strm` 并按云端重新 upsert 记录。现有唯一的"自家删除"豁免是 `_selfCleaned`（TTL = max(3×轮询, 60s)，内存态，重启即丢，`server.js:1589-1621`）。没有 24h 保护。

**误删交叉（概率小但存在）**：dismiss 后同步重建 `.strm`（内容指向旧 pickcode）→ 若此时恰好有重传提交了新身份 → 重建的 `.strm` 内容与台账不一致 → 用户点播失败 → 用户删掉这个"看起来坏的" `.strm` → 反向删除按台账新身份删云端（其实这正是用户想要的？不一定）。反向风险：重建的 `.strm` 刚落地就被 watcher 当成"恢复"，撤销意图；若用户在 1 秒内又删掉，判定为删除 → 删云端。

**要不要补规则**：要。
- **R6-1**：新增 `rebuild_guard_until = now + 24h`，写进 records 记录（不新建文件），`dismiss` 与「记录重建」时设置；期间该路径一律不自动删，只能人工确认。
- **R6-2**：`_commitRetransfer` 提交时清除该标记（身份已换新，重建保护失去意义），否则重传后 24h 内都删不掉。

---

## 7. 强制清理孤儿（`strmCleanupForce`）

**会不会相互影响**：会。

**影响路径**
`strmCleanupForce`（`server.js:4663`）→ `strmSync{(force_cleanup:true})` → `_runStrmMapping` 里跳过清理安全阀（三道闸）。安全阀的计数来自"本轮失效 .strm 数量/比例"。
重传空窗期会让 transient 路径在扫描里"像失效"，若计入计数 → 触发熔断 → 整批转 `pending_confirm`（漏删，不误删）。反向滥用则相反：用户点"强制清理"跳过闸门，本轮若正好包含 transient 路径，就直接删云端 → 误删。

**要不要补规则**：要。
- **R7-1**：`force_cleanup` 只跳过闸门，**不跳过** transient 判定；transient 路径即便强制也不处理。
- **R7-2**：熔断统计的分子分母都排除 transient 路径，避免重传把冷却打开。

---

## 8. 空目录清理

**会不会相互影响**：会（★级联）。

**影响路径**
`_deleteTrackedEntry` 尾部 `_cleanupCloudDirs`（`server.js:2229/2274/2281`）：删完媒体后，若父目录递归无媒体就删目录，再逐级向上，直到映射源根。判断依据是"目录里还有没有媒体扩展名文件"。

**误删交叉**：
- 同一云目录被多条记录引用（一云文件多投影，或多配对同输出目录）时，删 A 的投影 → 删云端媒体 → 目录空 → 删目录 → B 的投影变死链，且 B 下次同步会走失效清理（`selfCleaned` 能挡住误删，但用户会看到"B 也无缘无故消失"）。
- transient 路径所在的目录若被判空，会把**正在重传的文件所在的目录**删掉。上传侧 `ensureRemoteDir` 会重建（幂等），但重建的 cid 与 journal 里的 `source_cid/chain` 不一致 → 后续删除可能 `unresolved`（漏删）或删错同路径目录。

**要不要补规则**：要。
- **R8-1**：`_cleanupCloudDirs` 删目录前检查：①该目录下存在 transient 路径的记录 → 跳过；②该 `cloud_dir` 被 ≥2 条记录引用 → 跳过并 WARN。

---

## 9. 网盘页手动删除（`diskDelete`）

**会不会相互影响**：会（★）。

**影响路径**
`diskDelete`（`server.js:3078`）直接 `client.deleteFile(ids)`，不写意图、不动 `strm_records`、不登记 selfCleaned。它是"绕过所有台账"的旁路。

- 用户手工删云端媒体 → 本地 `.strm` 变死链 → 下一轮同步判定失效 → 清理 `.strm`（`selfCleaned` 豁免）→ 不触发反向删除。**这条链路是正确的，别破坏。**
- 危险场景：用户手工删掉旧文件、想自己重传一个同名文件。台账仍是旧 pickcode，云端出现同名新文件（pickcode 不同、大小可能不同）。若之后用户删掉 `.strm`，旧代码按 pickcode 失配 → 名字兜底 → 可能删掉用户刚手工上传的那个文件（★）。
- 重传场景：用户手工删掉旧文件的同一时刻事务开始 → `getItem` 返回 null → `_beginRetransfer` 拿不到 `old_fileid`。必须允许"old 为空"继续（此时第 3 步跳过删除），否则重传直接失败。

**要不要补规则**：要。
- **R9-1**：`diskDelete` 成功后，按 `file_ids` 反查台账记录，把命中记录标 `identity_stale=true` + `stale_at`。反向删除遇 `identity_stale` 一律转 `pending_confirm`，**不许**走名字兜底。
- **R9-2**：`_beginRetransfer` 允许 `old_fileid` 为空（云端已被人工删除），此时 journal 记 `old_pickcode=""`，第 3 步直接进 `uploading`。

---

## 10. 多个配对指向同一输出目录

**会不会相互影响**：会，**结构性风险最高的一条**。

**影响路径**
`saveStrmMapping`（`server.js:4543`）只校验「上传源 vs 输出目录重叠」（`_uploadDeleteSourceConflict`，`server.js:2681`），**不校验两个映射的 `target_dir` 相同或嵌套**。后果：
- 两条映射写同一目录 → 同名 `.strm` 冲突 → 设计上"追加 -N"（`server.js:5306`）→ 同一云端媒体产生 `a.strm` + `a-1.strm` 两条记录（key 不同、path 不同）。
- 若两条映射的 `rel` 恰好相同（不同 `source_cid` 但同名文件），后写覆盖先写 → **同一 path 被两条记录引用**（key 不同、path 相同）。
- `_removeRecordByPath`（`server.js:2295`）按 path 删记录，会把两条都删掉。
- `_deleteTrackedEntry` 通过 `entry.mapping_id` 找 mapping（`server.js:2159`）。若拿到的是"错的那条"（`recordByPath` 遍历取最后一条，`server.js:5352`），就会用**另一个映射的 `source_cid/cloud_dir`** 去解析坐标 → 删掉另一个映射里的同名文件（★误删）。

**要不要补规则**：要，且必须是硬校验。
- **R10-1**：`saveStrmMapping` 增加校验：`target_dir` 与其它启用映射相同或互为前缀 → 拒绝保存（返回具体冲突路径）。存量配置在启动时检测，冲突的映射只告警 + 相关路径转 `pending_confirm`，不自动删。
- **R10-2**：resolver 前置检查"该 `path` 在 `strm_records` 里只被 1 条记录引用"；≥2 条 → 放弃自动（reason `ambiguous_projection`）。
- **R10-3**：`_removeRecordByPath` 改为按 `(path)` 清理时，若命中 >1 条，只删 `mapping_id` 与 `entry.mapping_id` 一致的那条。

---

## 11. strm 记录重建（生成一次 / 映射同步）

**会不会相互影响**：会。

**影响路径**
- `once:<cid>`（一次性生成）记录：`_deleteTrackedEntry` 找不到对应 mapping 时返回 `unresolved`（`server.js:2159`），即"永不自动删"。这是**正确**的保守设计。
- 重传写回身份时，若把 `mapping_id` 从 `once:<cid>` 改写成真实 mapping id，就会把"永不自动删"升级成"可自动删"，且 `source_cid` 可能来自错误的映射。
- 记录重建走 `_upsertStrmRecord`：`sameFile` 为 false 时清 `verify_state/verify_at`（`server.js:6074`），这是对的；但配合新字段要确保 `identity_gen` 变化时也清。

**要不要补规则**：要。
- **R11-1**：`_commitRetransfer` 保留原 `mapping_id` 原样；`once:` 前缀的记录不进入强证据自动删除（resolver 直接返回 `pending`，reason `once_task`）。
- **R11-2**：`identity_gen` 变化 → 强制清 `verify_state/verify_at`（不只是 pickcode 变化）。

---

## 12. 结论

新逻辑与现有功能的冲突，**不是"能不能共存"的问题，而是三处既有实现的顺序/范围假设与事务模型相反**：

1. 上传后生成 `.strm` 的顺序是「先文件、后台账」，而事务要求「先台账、后文件」；
2. 同步的失效清理把「云端暂时没有」当成「用户删了本地」，而事务要求把这段判为 transient；
3. 映射保存允许两个配对共享输出目录，导致同一 path 可能被两条记录引用，而删除侧按 path 取记录。

其余 8 项属于"规则没覆盖到"的缺口（dup 与重传不互斥、抑制清单不参与反向删除判定、空目录级联、网盘页旁路删云端、缺 24h 重建保护、强制清理跳过闸门但不该跳过 transient、once 记录不能被升级），都是加判定就能收口的，不需要改架构。

按设计文档的分阶段实施（基础设施 → 接事务 → 放开共存），上面所有 R 规则应在前两个提交里落地，第三个提交只负责"放开 + 自动删除"，否则放开那一刻就是误删窗口。

---

## 13. 最关键的三条风险

### 风险 1（最高危，误删）：同步的失效清理在重传空窗期制造「用户删除」假象
链路：重传删旧文件 → 同步跑 `walkRemove`，云端找不到媒体 → 删掉本地 `.strm` → 反向删除看到 `.strm` 消失 → 强证据命中（云端此时已有新文件、同名唯一、size 一致）→ 删掉刚上传的新文件。
为什么概率不低：`_scheduleUploadStrmSync` 在上传队列空闲后 5s 防抖触发，而重传正是"上传一轮"的一部分；`selfCleaned` 豁免只有 60s 且是内存态，重启或慢轮询就失效。
挡法：R3-1（三处统一 transient 跳过）+ R3-3（事务期间整体延后同步）。

### 风险 2（高危，误删）：同一输出目录被多条记录引用，删除时用错 mapping
链路：两条映射写同一 `target_dir`，产生"同一 path、两条记录"→ 用户删 `.strm` → `recordByPath` 取到最后一条（可能是另一个映射）→ 用它的 `source_cid/cloud_dir` 解析 → 删掉另一个映射里的同名文件。
为什么概率不低：`saveStrmMapping` 现在完全不拦同目录配对，而"多个 115 目录同步到一个媒体库目录"是很自然的用法。
挡法：R10-1（保存期硬拦）+ R10-2（resolver 前置唯一性检查）+ R10-3（按 mapping_id 精确清记录）。

### 风险 3（高危，两类）：写序颠倒 + 查重不互斥
- 写序：`_maybeAutoStrmForFile` 先写 `.strm` 后写台账（`server.js:7413` vs `7391`），窗口内"新投影 + 旧身份"，再叠加 `size: 0`，会让强证据判定在这条路径上恒假（漏删）或按名字兜底（误删）。
- 互斥：`dupExecute` 只挡 `_strmBusy`/上传 worker，不挡重传事务，用户可在重传中途把源文件移进回收区，导致"云端旧文件已删、新文件没传"的数据丢失。
挡法：R2-1/R2-2（写序 + 真实 size）、R4-1/R4-2（互斥 + `.strm` 拒收）。
