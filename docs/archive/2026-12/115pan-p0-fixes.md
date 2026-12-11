# 115 网盘助手 · P0 修复组实施记录（2026-12-02）

> 范围：**P0-0 追溯删除修复**（最高优先）、**P0-4 删除意图记录**、**P0-1 先记账后清理**、
> **P0-2 `skipped` 三分 + 失败可见**。
> 基线：`p115assistant 1.5.0`（git `66b75e8`）。
> 设计依据：`generated/115pan-refactor-design.md` §1.4/§1.8/§2.4/§5-P1；
> 前序记录：`generated/115pan-p0-shadow-ledger.md`。

---

## 0. 一句话结论

**"删了又回来"和"网盘没删"是同一个原因：系统只在 `strm_reverse_delete === true` 时才
记得"用户删过"。** 本轮把"记录事实"与"执行删除"彻底拆开：

- 记录删除意图 → **无条件**（开关关闭也记），只写自有 JSON，**零云端调用**；
- 执行云端删除 → 仍然只在开关打开时发生，且必须先有落盘的意图；
- 开关重新打开时**重置判定基准**，关闭期间的删除**不追认**（堵住批量追溯删除）。

默认配置（`strm_reverse_delete=false`）下，相对 1.5.0 的行为差异只有两条：
**多一条本地记录**、**少一次自动重建**。云端一个字节都不会动。

---

## 1. 四件改动的落点

| # | 改动 | 主要落点（`文件#符号`） |
|---|---|---|
| **P0-0** | 开→关→删→再开 不追溯 | `server.js#StrmDeleteWatcher.resetBaseline`、`#_loadBaseline`、`#_saveBaseline`、`#_tick`（`seen_at` 判据）、`#_drainTombstones`（`armed` 过滤）、`#_addTombstone`（`origin`/`armed`/`baseline_at`）、`server.js#Server._syncStrmDeleteWatcher`（`enable` vs `start` 语义） |
| **P0-4** | 关闭态也记录删除意图 | 新增 `intent-ledger.js`（`DeleteIntentLedger`）；`server.js#Server._intents`/`#_recordDeleteIntent`/`#_markDeleteIntent`/`#_reviveDeleteIntent`/`#_projectionBlocked`/`#_syncIntentSweeper`/`#_sweepIntents`/`#_intentStatus`；`server.js#StrmDeleteWatcher._handleSettledPath`（关闭态分支） |
| **P0-4b** | 四条重建通道统一否决 | `server.js#Server._runStrmMapping`（2.5 步对账 + 第 3 步写回判定）、`#_maybeAutoStrmForFile`（生成判定） |
| **P0-1** | 先记账后清理 | `server.js#StrmDeleteWatcher._processTombstone`（mark 成功才清墓碑/快照/账本）、`#_deleteTrackedEntry`（**移除**内部所有 `_removeRecordByPath`）、`#_runStrmMapping` 第 5 步 |
| **P0-2** | `skipped` 三分 + 失败可见 | `server.js#StrmDeleteWatcher._deleteTrackedEntry`（返回 `deleted`/`absent`/`unresolved`/抛错）、`#_drainTombstones`（分项计数）、`#_recordTombstoneFailure`（`mark("failed")`）、`#status()`（`tombstones.frozen`、`intents`） |
| 记录格式 | 台账 schema | `intent-ledger.js#DeleteIntentLedger`（`strm_delete_intents.json`，原子写、保留期裁剪） |
| 基准格式 | 基准文件 | `server.js#StrmDeleteWatcher._baselineFilePath`（`strm_delete_baseline.json`） |

新增文件：`fnos/app/server/intent-ledger.js`（362 行，零依赖，无网络调用，无 `fs.unlink`）。
新增测试：`tests/delete-intent.test.js`（19 个用例）。

---

## 2. P0-0 追溯删除修复

### 2.1 漏洞

```
开(strm_reverse_delete=true) → 关 → 删若干 .strm → 再开
```

重开瞬间 `StrmDeleteWatcher.start()` 会：
1. 加载旧快照（里面还留着那些 .strm 的坐标）；
2. `_tick` 扫描磁盘 → 发现"快照有、磁盘无" → 转墓碑 → 立即 `_drainTombstones` 删除云端。

**中间没有任何确认**，一次开开关等于按下批量删除。根因是"删除判定基准"从未随开关状态重置：
快照里的差异可能发生在任意久以前。

### 2.2 修复后的边界定义

| 问题 | 定义 |
|---|---|
| **什么算"关闭期间删除"** | `.strm` 在系统**不处于可判定状态**时消失。包括：①开关关闭期间；②进程未运行期间（停机/崩溃/升级）；③映射输出目录当时不可读（未挂载）。 |
| **以什么时间戳为界** | `baseline_at`（`strm_delete_baseline.json`）。只允许处理 `seen_at >= baseline_at` 的条目。`seen_at` = 最近一次**确实在磁盘上看到该文件**的时间（每次 `_scanStrmRoot` 刷新）。 |
| **重启前后如何对账** | `start()` 一律重建基准（`reason="start"`）：先清掉"快照里有、磁盘上没有"的旧条目（这些差异发生在基准之前，留着就会在下一轮被推断成删除），再把非 `watch` 来源的墓碑 `armed=false`。 |
| **显式关→开如何对账** | `_syncStrmDeleteWatcher` 检测到 `previousFlag === false && shouldRun` → `resetBaseline("enable")`：清差异快照 + **全部**墓碑 `armed=false`（含 `watch` 型，因为它们是关闭前排队的）。 |
| **冻结的意图怎么办** | 保留在墓碑文件里，`armed=false`，`_drainTombstones` 永久跳过。用户点"立即处理"（`retryPending`）时先解冻再执行 —— 手动操作本身就是确认。 |
| **台账写失败怎么办** | `resetBaseline` 抛错 → `_syncStrmDeleteWatcher` **拒绝开启**反向删除并记 `ERROR`（宁可不删，也不带着旧意图进入执行态）。 |

### 2.3 "开→关→删→再开"逐步推演（修复后）

| 步 | 用户动作 | 系统行为 | 云端 |
|---|---|---|---|
| 1 | 打开开关 | `_syncStrmDeleteWatcher`：`previousFlag=null` → `reason="start"`；台账 `resetBaseline("start")`；`baseline_at=t1`；清"磁盘已无"的旧快照条目；`start()` 起 10s 轮询 + 逐目录 `fs.watch` | 无调用 |
| 2 | 正常使用（可选） | 每轮 `_tick` 刷新 `seen_at`；用户删 `.strm` → `_handleSettledPath` → 先写意图 → 墓碑 `origin=watch, armed=true` → 立即删除（进回收站） | 删除 1 个媒体（+附属/空目录） |
| 3 | **关闭开关** | `stop()`：清 interval、关全部 `fs.watch`、清防抖与自删标记；`_syncIntentSweeper()` 启动关闭态扫描（30s） | 无调用 |
| 4 | **删若干 `.strm`** | 无 watch 事件。30s 内扫描：账本 `path` 不存在 → 写 `DELETE_INTENT`（`state=pending, armed=false`），**不删账本、不建墓碑、不调 115** | 无调用 |
| 5 | **再打开开关** | `previousFlag=false` → `reason="enable"`：台账 `resetBaseline("enable")` 落盘 → watcher `resetBaseline("enable")`：`baseline_at=t5`，清"磁盘已无"的快照条目（第 4 步删的那些），现存墓碑全部 `armed=false` → `start()` | 无调用 |
| 6 | 首轮 `_tick` | 快照为空 → 无"快照有磁盘无"条目 → 不产生墓碑 → `_drainTombstones` 无可处理（冻结条目被 `armed===false` 跳过） | **零调用**（测试 T4/T10 断言） |
| 7 | 用户点"立即处理" | `retryPending`：解冻全部 `armed=false` → 逐条 `_processTombstone`（先记账、再删、再记结果、最后清本地） | 按条删除，逐条留账 |

### 2.3.1 对外可见性

`strm/delete/status` 的返回新增两个只读字段，用于让"基准已重置"这件事可见（否则用户只看到"没删"）：

```json
{
  "baseline_at": 1796173373605,
  "baseline_reset": {
    "at": 1796173373605,
    "reason": "enable",
    "dropped_snapshot": 7,
    "disarmed_tombstones": 0
  },
  "tombstones": { "pending": 0, "failed": 0, "frozen": 0 },
  "intents": { "total": 7, "by_state": { "pending": 7 }, "retention_days": 90, "max_entries": 500 }
}
```

对应文案："已重置基准，忽略 7 条关闭期间的删除"。

### 2.3.2 与 `115pan-sync-conflict-analysis.md` §4.1 的差异（重要）

那份文档建议 `baseline_pending`：**第一轮 `_tick` 只重建快照、跳过删除推断**（相当于"延迟一轮"）。
本轮实现**比它更严**：不是延迟一轮，而是**永久不追认** —— 关闭期间消失的差异条目在
`resetBaseline` 里就被从快照**删除**，`seen_at` 判据再兜一层。理由：延迟一轮只把风险推后
10 秒，第二轮仍会把同一批差异判成删除；而用户要的是"这批历史删除永远不作数"。

### 2.4 关键不变式

1. **没有落盘的意图，不允许动云端。**（`_processTombstone` 第一步 `_recordDeleteIntent` 失败即抛错）
2. **没有落盘的结果，不允许清本地。**（`_markDeleteIntent` 失败即抛错，墓碑与账本都保留）
3. **`armed === false` 的条目永不自动执行**（只能手动解冻）。
4. **`seen_at < baseline_at` 的差异永不推断成删除**（且会被从快照里清掉，不再复现）。
5. **输出目录不可读时不做任何"缺失"判定**（`_runStrmMapping` 2.5/5 步、`_sweepIntents` 的 `catch` 都按"不确定"处理）。

---

## 3. P0-4 删除意图记录（关闭态也记）

### 3.1 为什么关闭态必须记

"删了又回来"的机制是：`.strm` 被删 → 下一次同步把它当"缺失"重新生成。
1.5.0 里只有墓碑能阻止这件事，而墓碑只在开关打开时才写。
所以**只要不记录，"不重建"就没有依据**；记录是纯本地、零风险动作，
和"是否执行云端删除"是两个独立决策。

### 3.2 三条记录路径（都不调 115）

| 路径 | 触发 | 落点 | 延迟 |
|---|---|---|---|
| 事件 | 开关打开的瞬间/关闭前 300ms 内的事件 | `StrmDeleteWatcher._handleSettledPath` | 300ms |
| 同步对账 | 任意一次同步（手动 / 上传空闲兜底 / 改配置自动） | `Server._runStrmMapping` 第 2.5 步 | 同步开始时 |
| 关闭态扫描 | 开关关闭时每 `strm_intent_poll_seconds`（默认 30s） | `Server._sweepIntents` | ≤30s |

关闭态扫描同时负责**撤销**：账本 `path` 存在且有意图 → 说明用户把文件放回来了 →
删掉意图（下次同步可以正常重建）。这条避免了"误记一条就永久不生成"。

### 3.3 四条重建通道统一判定

`Server._projectionBlocked(filePath)` = 墓碑命中 **或** 意图台账命中。

| 通道 | 入口 | 是否经 `_projectionBlocked` |
|---|---|---|
| ① 手动同步 | `strmSync` → `_runStrmMapping` 第 3 步写回循环 | ✅（`Server._runStrmMapping` 写回循环首行判定） |
| ② 上传空闲 5s 兜底全量 | `_scheduleUploadStrmSync` → `strmSync` → `_runStrmMapping` | ✅（同一条写回循环） |
| ③ 单文件即时生成 | `_maybeAutoStrmForFile` | ✅（`Server._maybeAutoStrmForFile` 生成前判定） |
| ④ 改 STRM 基址/中转端口后 2s 自动同步 | `saveConfig` → `setTimeout(strmSync, 2000)` → `_runStrmMapping` | ✅（同一条写回循环） |

② 和 ④ 不是独立写盘实现，它们最终都调 `strmSync({})`，因此与 ① 共享同一判定点 —— 这不是推断，
`server.js#_scheduleUploadStrmSync` 与 `saveConfig` 里都是显式的 `this.strmSync(...)` 调用。

### 3.4 台账判据必须"窄"（防误伤）

`_runStrmMapping` 第 2.5 步只对同时满足四条的条目记意图：

1. 属于**本映射**、且**本轮云扫描确实返回了**该媒体（`expectedByRel`）；
2. **账本里有记录**（首次生成不算删除）；
3. **输出根目录本轮可读**（`fs.readdirSync` 成功；不可读=未挂载，整段跳过）；
4. 磁盘上**确实没有**该文件（`existsSync` 抛错按"存在"处理）。

这是本轮设计里最容易写错的地方：放宽到"遍历整个账本做 `existsSync`"会把
**另一条映射的输出目录临时不可用**误判成"用户删了"，进而永久阻止重建。
测试 T7 与 T10 锁定这条判据。

---

## 4. P0-1 先记账后清理

### 4.1 顺序（三处强制）

```
① 意图落盘（_recordDeleteIntent → 抛错即中止）
② 执行云端动作（_deleteTrackedEntry）
③ 结果落盘（_markDeleteIntent → 失败即抛错）
④ 清墓碑 → 清快照 → 清账本记录
```

反序（先清后记）在 ③/④ 之间崩溃会同时丢掉"文件没了"和"该删云端"两条证据，
且界面显示"处理完成"，实际云端还在。

### 4.2 代码证据

- `_deleteTrackedEntry` 内部**已无任何** `_removeRecordByPath`（`grep '"skipped"' server.js` 零命中）；
- `unresolved` 时**故意保留**账本记录（坐标不可解析 = 证据不能丢）；
- `deleted`/`absent` 才清记录；
- `_runStrmMapping` 第 5 步：`if (!this._recordDeleteIntent(...)) continue;` 才 `delete records[key]`。

---

## 5. P0-2 `skipped` 三分

| 结果 | 含义 | 判定条件 | 本地处理 | 界面 |
|---|---|---|---|---|
| `deleted` | 删除成功 | `/rb/delete` 返回成功 | 清墓碑/快照/账本 | `last_result` 计数 |
| `absent` | **云端确实没有** | 目录链不存在；或目标目录里找不到该媒体 | 清墓碑/快照/账本 | `skipped` + `absent` |
| `unresolved` | **我们不知道删哪个** | 映射不存在；缺 `cloud_dir`；`cloud_dir` 不在映射源内 | 清墓碑/快照，**保留账本** | `skipped` + `unresolved`，`WARN` |
| `failed`（抛错） | 调用失败 | 网络/接口异常，或台账写盘失败 | **全保留**（墓碑 `attempts++`），到 5 次置 `state=failed` | `ERROR` 日志 + 历史 + `intents.by_state.failed` |
| `restored`（附加） | 处理前发现文件回来了 | `existsSync` 为真 | 撤销意图 + 清墓碑/账本 | 单列，不计入 `skipped` |

`status()` 新增只读字段：`tombstones.frozen`（冻结的历史意图数）、`baseline_at`、
`baseline_reset`（`at`/`reason`/`dropped_snapshot`/`disarmed_tombstones`，见 §2.3.1）、
`intents`（`total`/`by_state`/`retention_days`/`max_entries`/`baseline_at`/`load_error`/`write_error`）。

---

## 6. 配置键与三处白名单

新增 4 个键（默认值即"最安全且修复生效"）：

| 键 | 默认 | 范围 | 作用 |
|---|---|---|---|
| `strm_delete_intent_record` | `true` | bool | 是否记录删除意图（关掉即回退到 1.5.0 的"不记录"） |
| `strm_intent_poll_seconds` | `30` | 10–300 | 关闭态扫描间隔（只做 `existsSync` 对比） |
| `strm_intent_retention_days` | `90` | 1–3650 | 台账保留天数 |
| `strm_intent_max_entries` | `500` | 10–20000 | 台账条数上限（与天数先到者生效） |

三处白名单（漏一处就静默丢）：

1. `store.js#DEFAULT_CONFIG` —— 合并/默认值；
2. `server.js#EDITABLE_CONFIG_FIELDS` —— `saveConfig` 入参过滤 + 区间校验；
3. `server.js#PUBLIC_CONFIG_FIELDS` —— `getConfig` 输出过滤。

**验证证据**：
- 测试 `T8 白名单：四个新键同时在 EDITABLE / PUBLIC 集合中`（集合断言）；
- 测试 `T8 意图配置键：默认值、updateConfig 持久化、saveConfig 端到端可保存`
  —— 真实 `server.saveConfig({...})` 返回 `success=true`，随后**新建 `Store` 实例重新读盘**
  得到 `45 / 30 / 120`，且 `strm_reverse_delete` 仍为 `false`（不会因为记录意图而连带打开删除）。

---

## 7. 测试结果

```
node --test tests/*.test.js
# tests 57   # pass 57   # fail 0
```

> 上述是本轮 P0 组当时的数字。**D13 追加后合计 67 个用例，仍全绿**（见 §12.4）。

| 套件 | 用例 | 说明 |
|---|---|---|
| `shadow-unit` + `shadow-integration` + `state-machine` + `config-whitelist` | 38 | P0 影子账本基线，**全绿未改一行** |
| `delete-intent`（新增） | 19 | 本轮全部改动（含 1 个端到端 T10） |

新增用例与验收点对照：

| 验收点 | 用例 |
|---|---|
| ① 追溯修复（重开后历史删除不执行） | `T4 开→关→删→再开：历史删除不被追认，零云端调用`、`T10 端到端` |
| ① 对照：修复不误伤正常删除 | `T4 对照组：开启之后删的 .strm 仍会正常执行删除` |
| ② 关闭态记录意图且零云端调用 | `T2`、`T9 关闭态扫描`、`T9 可关断` |
| ② 用户恢复后撤销意图 | `T9`（`revived=1`，`blocking=false`） |
| ③ `canGenerate()` 被意图否决 | `T3 _projectionBlocked` |
| ④ 重建通道被拦 | `T7 通道①手动同步`、`T7 通道③单文件即时生成`、`T7 通道③对照`、`T10`（同步不写回） |
| ⑤ `skipped` 三分语义 | `T5 unresolved/absent`、`T5 调用抛错向上抛` |
| ⑥ 台账先记后清 | `T6 先写台账再清；台账写失败则全部保留` |
| 配置三处白名单 | `T8 ×2` |
| 台账本身（落盘/否决/撤销/裁剪语义） | `T1 ×2` |

T10 是最终验收：完整走「开 → 关 → 删 → 再开 → 全量同步」，断言
`.strm` 不存在、`deleteFile` **调用 0 次**、意图 `state=pending, armed=false`。

---

## 8. 保持不变的行为（相对 1.5.0）

1. `strm_reverse_delete` **默认仍为 `false`**；默认配置下**零云端删除调用**（T2/T9/T10 断言）。
2. 云端删除仍走 `/rb/delete`（115 回收站），不做物理删除；`client.js` 未改。
3. 删除范围不变：媒体 + 同名字幕/刮削 + 干净的剧集目录；映射源根目录永不删。
4. 同 `pickcode` 的多投影仍不做引用计数（P1-3），本轮不引入"因多投影而放弃删除"的新逻辑。
5. `upload_generate_strm` 默认仍 `false`；上传/秒传/上传账本未改。
6. `strm_incremental` 失效清理逻辑未改（只加了"目录不可读则跳过"的保险）。
7. 前端未改；`status()` 只**新增**字段，旧字段名与语义保持不变（`pending`、`tombstones.pending/failed`）。
8. 影子账本（`strm_shadow_*`）零改动，38 个用例仍全绿。
9. `noteSelfUnlink`（15s 自删标记）保留原样，仅作为"本次删除不是用户操作"的即时过滤。

---

## 9. 备份与回滚

**备份目录**：`Projects/fnos-apps/apps/p115assistant/Backups/p0-intent-20261202/`

```
fnos/app/server/server.js        # 改后快照
fnos/app/server/store.js
fnos/app/server/intent-ledger.js # 新文件
tests/delete-intent.test.js
p0-intent.patch                  # git diff（相对 1.5.0 基线，1043 行）
```

**回滚方式（三档，从快到彻底）**：

| 档 | 操作 | 效果 |
|---|---|---|
| 1（改配置，立即生效） | `strm_delete_intent_record = false` | 停止记录意图、停止扫描；同步恢复 1.5.0 的"删了会回来"，但**P0-0 追溯修复仍生效**（它独立于该键） |
| 2（清数据） | 删 `<data>/strm_delete_intents.json`、`strm_delete_baseline.json` | 意图与基准归零，下一轮 `start()` 自动重建基准；**不会**因此批量删除（无墓碑） |
| 3（回代码） | `git checkout 66b75e8 -- fnos/app/server/server.js fnos/app/server/store.js && rm fnos/app/server/intent-ledger.js tests/delete-intent.test.js` | 完全回到 1.5.0 |

注意：回滚第 3 档会**同时移除** P0-0 追溯修复，重新暴露"开→关→删→再开 批量追溯删除"漏洞 ——
若要保留漏洞修复但关闭新功能，只能用第 1 档。

---

## 10. 待 Windows 真机验证清单

本次全部验证在 Linux 沙箱完成（无真实 115 账号、未启动正式服务、未碰凭据）。
以下必须在真机复核：

> **执行方式已改为「NAS 应用内操作」**：16 项的逐步操作、判定、证据格式、部署与回滚步骤，
> 见 **`generated/115pan-nas-verification-steps.md`**（本表只保留"要验什么"的索引；两份冲突以新文档为准）。

| # | 场景 | 期望 |
|---|---|---|
| 1 | 关闭态（默认）删 `.strm` → 手动同步 | 不复活；`status().intents.total` +1 |
| 2 | 关闭态删 → 把文件放回 → 30s 后看 `intents` | 意图被撤销（`total` 回落） |
| 3 | 开 → 关 → 删 5~10 个 → 再开 → 观察 2 分钟与日志 | **零**删除；日志出现"基准已重置（enable）：丢弃 N 条历史差异快照，冻结 M 条历史删除意图" |
| 4 | 开启态正常删 1 个 `.strm` | 进 115 回收站（网页确认）；`intents.by_state.deleted` +1 |
| 5 | 开启态删 → 立刻点"立即处理" | 不重复删除；`DELETE_FAILED` 不出现 |
| 6 | 开过"上传后生成 STRM"，再删 `.strm`，等上传队列空闲 5s | 不复活（通道②被拦） |
| 7 | 改 `strm_base_url` / 中转端口，等 2s 自动同步 | 不复活（通道④被拦） |
| 8 | SMB / 网络盘：`.strm` 所在目录**临时断连**后跑同步 | **不得**产生意图、不得清账本（日志出现"输出目录不可读，跳过账本清理与意图记录"） |
| 9 | 批量删 50 个再同步 | 逐个都有意图，无漏判；扫描一轮耗时 < 2s（万级账本 < 5s） |
| 10 | 断网时开启态删 1 个 | 墓碑 `attempts` 递增、`intents` 保持 `pending`；恢复网络后自动成功 |
| 11 | 进程重启后看 `intents` / `baseline_at` | 台账持久、基准已刷新为本次启动时间；未处理墓碑被冻结（`tombstones.frozen > 0`） |
| 12 | `strm_delete_intents.json` 写保护（只读） | 记录失败 → `ERROR` 日志 + **不删云端**；同步不被阻断 |
| 13 | `fs.watch` 在 SMB 上不可用（ENOSPC/不支持） | 退回轮询，行为与 1.5.0 一致，无异常日志风暴 |
| 14 | 大目录（> 2000 个 `.strm`）连续 3 天 | 无内存增长、无重复意图膨胀（保留期裁剪生效） |

---

## 11. 明确未做（留给后续阶段）

| 项 | 原因 |
|---|---|
| P0-3 删除后复核（删完再 `getDirList` 确认） | 115 删除可能异步可见，立即复核会误判 `failed`；需先测真实延迟 |
| P1-3 同 `pickcode` 引用计数 | 与本组改动正交；本轮不引入"因多投影而放弃删除" |
| P2 执行器接管（`items.js`/`executor.js` 实体化） | 本轮只做"记录 + 抑制 + 修复"，执行器仍由 `StrmDeleteWatcher` 承担 |
| UI"已记录删除 N 条 + 单条取消" | ~~未做~~ → **本轮 D13 已补**（待确认队列 + 逐条"确认删除/放弃并重建"，见 §12）；`status().intents` 的逐条撤销面板仍未做 |
| 弱信号（仅文件名匹配）自动删除的门禁收紧 | 现有 `L3+L5` 判定未改；本轮不动**事件级**弱锚的删除授权条件（D13 只拦扫描级，见 §12） |

---

## 12. 追加（2026-12-02 晚）：D13 —— 扫描级缺失（E2）不再自动删云端

### 12.1 决议

| 项 | 内容 |
|---|---|
| 决策 | **D13 定为"不自动"**（决策表在 `115pan-sync-conflict-analysis.md` §4.13；本文件是其实现记录） |
| E1 事件级 | `fs.watch` 事件 + 300ms 后复核确实不存在 → **保持自动删**（原来的"删 .strm 就删云端"不变） |
| E2 扫描级 | 只有快照差异（本轮扫过、连续 2 轮缺失）→ **永不自动删**，进"待确认"列表，等用户按条或批量的确认 |
| E3/E4 | 坐标解析不出 / 不可判定 → 照旧不删（`unresolved`） |
| 与 §2.3.2 的关系 | 不冲突。§2.3.2 管的是"基准之前的差异不追认"；D13 管的是"基准之后、但没有事件证据的差异只进人工"。两层叠加：先过基准，再过来源。 |

### 12.2 落点（`文件#符号`）

| 改动 | 落点 |
|---|---|
| 墓碑按来源分级：`origin="snapshot"` 恒为 `state="pending_confirm"`、`armed=false` | `server.js#StrmDeleteWatcher._addTombstone` |
| 待确认识别（含旧版 `origin="snapshot"` 落盘数据降级） | `server.js#StrmDeleteWatcher._isPendingConfirm` |
| 扫描路径改为"连续 2 轮缺失 + 先写台账 + 只建待确认" | `server.js#StrmDeleteWatcher._tick` 第 3 步（`miss_count`） |
| 自动 drain 一律跳过待确认 | `server.js#StrmDeleteWatcher._drainTombstones(limit, includeFailed, attempted, includeConfirmed)` |
| 唯一执行入口：用户指名确认 | `server.js#StrmDeleteWatcher.retryPending(onlyPaths)`（`onlyPaths` 为空 = "立即处理"，**不碰** E2） |
| "放弃并重建"：撤销墓碑 + 撤销意图 + 清账本 | `server.js#StrmDeleteWatcher.dismissPending`、`#_removeRecordByPath` |
| 只读待确认队列 | `server.js#StrmDeleteWatcher.pendingConfirmList`、`#status()` 新增 `tombstones.pending_confirm` 与 `confirm_queue` |
| HTTP 出口 | `server.js#Server.strmDeleteResolve`（`POST strm_delete_resolve`，`main.js` 路由表注册） |
| 前端 | `ui/index.html#renderStrmDeleteConfirm` / `#resolveStrmConfirm`（逐条 + 全部确认/全部放弃，二次确认弹窗） |

### 12.3 三条容易做错的地方（本轮已避开）

1. **`miss_count` 必须是"连续"语义**：文件还在就清零（`_tick` 第 3 步 `exists` 分支）。
   否则间歇性缺失会累计到 2 轮，把正常文件列进待确认 —— 列表一旦刷屏就没人看了。
2. **"立即处理"不能顺带确认 E2**：`retryPending()` 无参时 `includeConfirmed=false`，
   且不解冻 `pending_confirm` 的 `armed`。否则"一个按钮删光云端"，等于把 D13 绕过去。
3. **"放弃并重建"必须撤销意图**：只删墓碑不撤台账，`_projectionBlocked` 会继续拦着，
   `.strm` 永远回不来（文档 §3.3 的"删了又回来"会变成"删了就永久消失"）。

### 12.4 测试

新增 `tests/d13-e1-e2.test.js`（10 个用例）：

| 用例 | 断言要点 |
|---|---|
| E2 扫描缺失 | 两轮 `_tick` 后墓碑进 `pending_confirm`；`deleteFile` **0 次** |
| E2 瞬时缺失（文件回来） | `miss_count` 清零，不进待确认 |
| E2 目录不可读 | 不做缺失推断，列表不增长 |
| E1 实时删除 | `deleteFile` **恰好 1 次**，台账写回 `deleted` |
| E1 + E2 共存 | 自动流程只删 E1 那一条 |
| "立即处理" | E2 一个都不动（`deleteFile` 仍 0） |
| 指名确认 | 只执行被确认的那条（`deleteFile` 恰好 1 次），另一条仍待确认 |
| 放弃并重建 | 墓碑消失、意图撤销、账本清掉；`deleteFile` 0 次 |
| 端点路由 | `strm_delete_resolve` 的 action/paths 校验与 confirm/dismiss 分支 |
| 旧数据兼容 | 旧版 `origin="snapshot"` 墓碑一律按待确认处理 |

全量回归：

```
node --test tests/*.test.js
# tests 67   # pass 67   # fail 0
```

38 个影子账本基线 + 19 个 P0 用例**一行未改**仍然全绿；新增 10 个用例。

### 12.5 真机验证追加两项（补进 §10）

| # | 场景 | 期望 |
|---|---|---|
| 15 | 开启态：把某个 `.strm` 在**应用停止期间**删掉，重开后等 2 轮扫描 | 只出现在"扫描发现本地缺失"列表；云端不动；点"确认删除"才删一次 |
| 16 | 同上，点"放弃并重建" → 手动同步 | `.strm` 重新生成、云端仍在；再删该 `.strm`（事件级）能正常删云端一次 |

> #15/#16 已并入新文档的 C/D 段，含停机步骤、待确认界面判据与「确认删除」附录验证：
> `generated/115pan-nas-verification-steps.md` §4-C / §4-D。

