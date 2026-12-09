# 重传覆盖 × 反向删除：共存与全自动设计

> 版本：设计稿 v1（2026-12-09）
> 范围：p115assistant（115 网盘助手，前后端同仓）
> 目标：让「身份冲突 → 重传覆盖」与「反向删除」可以同时开启，并把可确定的关联做到全自动；只在不满足强证据时必须放弃自动、宁可漏删。
> 本文只描述设计与改动点，不含最终实现代码。

---

## 0. 结论先行

1. **共存可以做，但前提是给重传加事务（journal）**。现有实现里，重传是「先 `deleteFile(旧 fileid)` → 再重新上传」，中间必然存在一个云端无该文件的真空期。反向删除如果只看 pickcode，这个真空期会被判成 `absent`（云端确实没有）或走到按名字兜底，前者清掉台账证据、后者可能删错。没有 journal，任何"更新台账"的方案都补不上这个窗口。
2. **全自动的可行边界 = 强证据自动 + 中间态跳过**。强证据只有一条组合：同一 mapping、同一 `cloud_dir`、目录内同名候选唯一、`size` 完全一致、且该 pickcode 未被其他台账记录占用。命中即自动删除，不需要用户点。
3. **不满足强证据时一律不删，转待确认**。这不是妥协，而是唯一能保证「不会删掉别人文件」的做法：候选不唯一时无法从数据上区分，猜错不可逆。
4. 判断「云端没有」需要和「重传中间态」严格区分：前者是 `absent`（可清记录），后者是 `transient`（什么都不做，静默跳过并计数）。
5. 现有代码里有一处会直接吞掉本文所有保证的坑：`_saveStrmRecords()` 内部 `catch` 只 warn、无返回值（`server.js:6774`，底层 `store.js:436` → `_writeJson`）。身份写回失败将静默变成"台账旧身份 + 云端新文件"。本设计把它列为 **P0 改动**。

---

## 1. 现状代码事实（作为设计的锚点）

> 行号取自工作区参照副本：`/home/LittlePigeno/WorkSpace/generated/ia-c1-c3-pending.HCc67W/candidate/apps/p115assistant/fnos/app/server/server.js`（8705 行）。
> 真机部署路径为 `/vol1/@appdata/p115assistant/server/server.js`，行号已因近期改动漂移，**定位请以函数名为准**。

| 关注点 | 现有实现 | 位置 |
| --- | --- | --- |
| 台账（strm_records）读写 | `_getStrmRecords` / `_saveStrmRecords`；底层 `store.getStrmRecords` / `saveStrmRecords`，`_writeJson` 为 tmp+fsync+rename 原子写 | `server.js:6762/6774`，`store.js:427/436/199` |
| 台账单条写入 | `_upsertStrmRecord(records, entry)`，key 形如 `mappingId:rel`，`sameFile` 时保留 `verify_state/verify_at` | `server.js:6054` |
| 全量同步记账 | 每个生成的 `.strm` 写一条，字段齐全（含 `size/mtime/pickcode/cloud_path/cloud_dir/source_cid`） | `server.js:5705` |
| 上传后即时记账 | `accountStrm()` 写入 `pickcode/cloud_path/cloud_dir`，但 **`size: 0, mtime: 0`** | `server.js:7391` |
| 上传成功后本地记录 | `records.markUploaded(...,{  pickcode: result.fileItem.pickcode })` | `server.js:4129` 之后 |
| 身份冲突处理 | `resolveUploadConflicts`，`reupload` 分支 = `deleteFile(旧 fileid)` → `records.remove(p)` → 等下一轮上传 | `server.js:4260` |
| 互斥校验（当前障碍） | `_reuploadReverseDeleteConflict`：`upload_conflict_policy === "reupload"` 且 `strm_reverse_delete === true` 直接拒绝保存 | `server.js:2707`，调用点 `2827` |
| 反向删除执行 | `_processTombstone` → `_deleteTrackedEntry`（返回 `deleted/absent/unresolved` 或抛错） | `server.js:2045/2150` |
| 反向删除批量 | `_drainTombstones`：`pending_confirm` 不自动执行；`armed === false` 不执行 | `server.js:1990` |
| 删除意图台账 | `intent-ledger.js`：原子写，状态 `pending/deleted/absent/unresolved/failed`，先落盘再允许清理本地 | `intent-ledger.js:60/192` |
| 墓碑 | `_addTombstone` / `_saveTombstones`，`state: "pending_confirm"` 为扫描级待确认 | `server.js:854/821` |

**结论**：写回通道、原子写、先记账后清理这三块基础是好的；缺的是"重传期间的身份状态"这一层，以及 `_saveStrmRecords` 的失败可见性。

---

## 2. 数据模型

### 2.1 新增：重传事务日志 `retransfer_journal.json`

位置：`<data>/retransfer_journal.json`（真机为 `/vol1/@appdata/p115assistant/data/` 同级数据目录）。
写入方式：复用 `store._writeJson` 的 tmp+`fsync`+`rename`（`store.js:199`）。**不允许**用裸 `writeFileSync`。

```json
{
  "schema": 1,
  "updated_at": 0,
  "entries": {
    "<绝对本地媒体路径>": {
      "path": "/media/xxx/ABC-123.mkv",
      "strm_path": "/media/xxx/ABC-123.strm",
      "mapping_id": "m1",
      "rel": "ABC-123.strm",
      "cloud_dir": "/电影/ABC-123",
      "cloud_path": "/电影/ABC-123/ABC-123.mkv",
      "name": "ABC-123.mkv",
      "state": "preparing | deleting_old | uploading | uploading_done | committed | aborted | failed",
      "old_pickcode": "",
      "old_fileid": "",
      "new_pickcode": "",
      "new_fileid": "",
      "new_size": 0,
      "new_mtime": 0,
      "gen": 1,
      "attempts": 0,
      "started_at": 0,
      "deadline_at": 0,
      "committed_at": 0,
      "last_error": ""
    }
  }
}
```

字段约束：

- `state` 是唯一的状态源；`gen` 每次重传自增，用于拒绝过期写入（见 §7）。
- `deadline_at = started_at + retransfer_grace_ms`（默认 `180000`，需 ≥ 单文件上传超时）。
- 终态：`committed / aborted / failed`。中间态：其余全部。
- 条目在 `committed` 之后保留 24h（供审计与迟到事件判定），之后清理。

### 2.2 台账（`strm_records.json`）新增字段

在 `_upsertStrmRecord`（`server.js:6054`）里追加，写回时一并保存：

| 字段 | 含义 |
| --- | --- |
| `identity_gen` | 与 journal 的 `gen` 对齐；用于判定"这条记录是不是那次重传的结果" |
| `identity_source` | `sync \| upload \| retransfer \| rebuilt`，标明身份来源 |
| `identity_at` | 身份被确认的时间戳（秒） |

`sameFile` 判据（`server.js:6060`）保持"pickcode 相同则保留 verify 状态"，但增加：`identity_gen` 不同则视为换文件，`verify_state` 必须清空。

### 2.3 删除意图台账（`strm_delete_intents.json`）新增

`intent-ledger.js:record()` 的 `payload` 增加可选字段：

| 字段 | 含义 |
| --- | --- |
| `identity_gen` | 删除该文件时依据的身份代号 |
| `resolver` | `ledger \| rebuilt \| confirmed`，本次删除用的是哪种证据 |
| `evidence` | `{ candidates: n, size: <number>, cloud_dir: "<path>" }` 的摘要，供审计 |

不改状态机，只扩字段（向后兼容：旧条目缺字段按空处理）。

---

## 3. 完整时间线

以「本地同名文件被重传覆盖」为主线（`upload_conflict_policy = reupload`，`upload_scan` 命中已存在云端文件且身份冲突，或用户手动 `resolveUploadConflicts(action="reupload")`）。

### 3.1 步骤与台账状态

| # | 动作 | 代码落点 | journal.state | strm_records 里该路径的 pickcode | 反向删除此时若触发 |
| --- | --- | --- | --- | --- | --- |
| 0 | 扫描/用户操作，判定该路径需重传 | `_handleIdentityConflict` / `resolveUploadConflicts` | 无条目 | 仍是**旧** pickcode | 不会触发（.strm 还在） |
| 1 | 开始事务：写 journal（`preparing`），内存标记 `_retransferPaths.add(path)` | 新增 `_beginRetransfer()` | `preparing` | 旧 | 若被删 → 判定 `transient`，跳过 |
| 2 | 记录旧身份：查云端 `getItem(cloud_path)` 得到 `old_pickcode/old_fileid`，写入 journal | `_beginRetransfer` 内 | `preparing` | 旧 | `transient` |
| 3 | 删除云端旧文件：`deleteFile(old_fileid)` | `resolveUploadConflicts` reupload 分支（`server.js:4291`） | `deleting_old` → 成功后 `uploading` | 旧（**空窗在此**） | `transient`，跳过，**不得**判 `absent` |
| 4 | 上传新文件：`client.uploadFile(parentDir, filePath)`（含秒传 `reused`） | `server.js:4129` | `uploading` | 旧 | `transient` |
| 5 | 拿到新身份，写 journal 提交意图：`new_pickcode/new_fileid/new_size/new_mtime`，state → `uploading_done` | 新增 `_stageRetransfer()`，在 `uploadFile` 返回后紧邻调用 | `uploading_done` | 旧 | `transient` |
| 6 | **提交**：写 strm_records（新 pickcode + `identity_gen/gen` + `identity_source=retransfer`），成功后才算 commit | 新增 `_commitRetransfer()` → `_upsertStrmRecord` + `_saveStrmRecords` | `committed` | **新** | 强证据路径，正常删 |
| 7 | 重写 `.strm` 内容（原子写 tmp+rename，含新 pickcode 签名） | `_maybeAutoStrmForFile`（`server.js:7420` 附近） | `committed` | 新 | 正常 |
| 8 | 清 journal 中间态、清 `_retransferPaths` 标记 | `_finishRetransfer()` | 保留 24h | 新 | 正常，新文件可播 |

**关键不变量（实施时必须守住）**：

- **I1**：`deleteFile(old_fileid)` 之前，journal 必须已经落盘成功（`preparing` 至少含 `old_pickcode/cloud_path`）。落盘失败 → 放弃重传，不动云端。
- **I2**：`strm_records` 的新身份写入（步骤 6）**不得晚于** `.strm` 内容重写（步骤 7）。顺序反了会出现"新 .strm 可播 + 台账旧身份"，反向删除一旦在两者之间触发，就会按旧身份找不到、按名字兜底删新文件。
- **I3**：步骤 6 的写盘失败不能吞。`_saveStrmRecords` 必须返回 `boolean`（见 §4.3），失败则 `state=committed_pending` 并重试，期间该路径继续按 `transient` 处理。
- **I4**：`_transient` 判定必须早于一切云端查找与 `absent` 结论。否则空窗期会被解释成"云端没有该文件"。

### 3.2 反向删除侧的状态读取顺序（伪代码级契约）

```
_processTombstone(key, tombstone):
  1. 若 fs.existsSync(key)                      → restored（现有逻辑，不动）
  2. 若 _isRetransferTransient(path)            → 返回 "transient"（新）；不删、不清记录、不写 failed
  3. 闸门 1/2（熔断、输出根校验）               → 现有 _deferTombstone
  4. 写删除意图（_recordDeleteIntent）           → 现有，失败即中止
  5. resolveIdentity(tombstone)                 → 返回{  mode, coord, evidence} 或{ mode:"none"}
  6. _deleteTrackedEntry(...)                   → 现有，按 coord 删除
  7. _markDeleteIntent(...) → 清理墓碑/记录      → 现有
```

`_isRetransferTransient(path)` 的实现必须两层：

- 内存层：`_retransferPaths: Set<string>`（步骤 1 加入，步骤 8 移除）。覆盖同进程内写盘前的窗口。
- 磁盘层：读 journal，`state ∈{  preparing, deleting_old, uploading, uploading_done, committed_pending}` 即为 transient。

这两层缺一不可：只靠内存，进程重启后马上丢；只靠磁盘，`_beginRetransfer` 落盘前后的几十毫秒仍有盲区。

---

## 4. 身份更新点

### 4.1 新身份从哪里来

| 来源 | 可用字段 | 可靠性 | 用途 |
| --- | --- | --- | --- |
| `client.uploadFile()` 返回 `result.fileItem` | `pickcode`（必有）、`fileid`、`name`、`size`，秒传同样返回 | **权威** | 步骤 5/6 写 journal 与台账 |
| `client.getItem(cloud_path)` 复查 | `pickcode/fileid/size/mtime` | 权威（多一次请求） | 步骤 3 取 `old_pickcode`；重启恢复时校验 |
| 云端目录列表扫描 | `name/size/pickcode` | 强（受同名歧义影响） | `resolver = rebuilt` 的证据 |
| `.strm` 内容解析 | `pickcode/file_name` | 弱（内容过期不报错） | 现有兜底，仅作最后手段 |

**mtime 不作为身份证据**：115 的 `mtime` 在秒传/重新压制后会变，且解析精度不稳。只在 journal 里留档供人工排查。

### 4.2 写回台账的实现契约

新增 3 个方法（建议放在 `server.js` 的 STRM 相关区段，紧邻 `_upsertStrmRecord`）：

```
_beginRetransfer(path, ctx) ->{  ok:boolean, gen:number, error?:string }
   - 校验 mapping/cloud_dir/cloud_path；取 old 身份
   - 生成 journal 条目，state=preparing，先落盘；成功后 _retransferPaths.add(path)
   - 落盘失败 → 返回 ok:false，调用方必须放弃重传

_stageRetransfer(path, fileItem) ->{  ok:boolean }
   - 写 new_pickcode/new_fileid/new_size/new_mtime，state=uploading_done，落盘
   - 此时**还不改** strm_records（I2：台账写入与 .strm 重写属于同一提交段）

_commitRetransfer(path) ->{  ok:boolean, error?:string }
   - 读 journal 条目，校验 state=uploading_done 且 gen 未过期
   - _upsertStrmRecord(records,{  ..., pickcode:new_pickcode, size:new_size, mtime:new_mtime,
       identity_gen:gen, identity_source:"retransfer", synced_at:now})
   - _saveStrmRecords(records) 必须返回 true 才算成功
   - 成功后 state=committed, committed_at=now，落盘；再清 _retransferPaths
   - 失败 → state=committed_pending，保留内存标记，进入重试队列（见 §5.3）

_finishRetransfer / _abortRetransfer(path, reason)
   - abort 仅在"云端尚未改动"阶段允许（state ∈{  preparing}）；已动云端只能走 failed + 待确认
```

调用点改造：

- `resolveUploadConflicts` 的 `reupload` 分支（`server.js:4291`）：在 `deleteFile` **之前**插 `_beginRetransfer`，失败即返回 `{failed{:path, message}}`，不删旧文件。
- `server.js:4129` 的 `client.uploadFile` 成功分支：`_stageRetransfer(path, result.fileItem)`；随后 `_maybeAutoStrmForFile` 里的 `accountStrm()` 改为调用 `_commitRetransfer`，并写入真实 `size/mtime`（**现在写的是 0**，必须修）。
- 全量同步 `_runStrmMapping`（`server.js:5705`）：写记录时补 `identity_source="sync"`；若该路径处于 transient，**跳过该路径的 upsert**，等 commit（防止同步的旧数据覆盖新身份）。

### 4.3 消除「台账旧身份 + 云端新文件」的空窗

三个手段叠加，缺一不可：

1. **前置 journal**（I1）：空窗从"未知"变成"已知中间态"，反向删除可以识别而不是猜测。
2. **提交顺序**（I2）：先台账后 `.strm`，且两者在同一个 `_commitRetransfer` 里串行执行；中间不加任何 `await`。
3. **失败可见**（I3）：`_saveStrmRecords` 改为返回 `boolean`：

```
_saveStrmRecords(records) {
  try{  this.store.saveStrmRecords(records); return true; }
  catch (err){ this.recordLog(`[STRM] 台账写入失败：${err.message}`, "WARN", "STRM"); return false; }
}
```

现有所有调用点（`server.js:2306/5643/5743/6909/7938/8209` 等）保持"不因返回值中断主流程"，但 `_commitRetransfer` 必须检查返回值。

---

## 5. 失败与中断

### 5.1 失败矩阵

| 场景 | journal 处置 | 台账处置 | 反向删除行为 | 用户可见 |
| --- | --- | --- | --- | --- |
| `_beginRetransfer` 落盘失败 | 无条目 | 不动 | 无影响 | 重传失败，日志 WARN |
| 旧文件 `deleteFile` 失败（网络/风控） | `state=failed`，`last_error` | 不动（仍旧身份，云端文件仍在） | 10min 内仍按 transient（防误判窗口），之后按旧身份正常判定 | 失败条目，可重试 |
| 旧文件删除成功、上传失败 | `state=failed`，`old_pickcode` 保留 | 旧身份（云端已无该文件） | **持续 transient 直到 `deadline_at`**；到期后转 `pending_confirm`（reason=retransfer_incomplete） | 待确认区出现"重传未完成，云端文件可能缺失" |
| 上传成功、`_stageRetransfer` 落盘失败 | 内存标记仍在（进程内可见） | 旧身份 | transient（内存层生效）；进程重启后丢失 → 走 §5.2 对账 | 日志 ERROR + 界面计数 |
| `_commitRetransfer` 台账写盘失败 | `state=committed_pending` | 旧身份 | transient（台账未提交，不敢删） | 重试最多 5 次（指数退避 2/4/8/16/32s），仍失败转待确认 |
| 进程重启 | journal 全量重载 | 磁盘上是最后一次成功落盘的状态 | 按 §5.2 对账结果决定 | 启动日志一行对账摘要 |
| 断电 | journal 可能有半截？**不会**（tmp+fsync+rename） | 同上 | 同上 | 同上 |

### 5.2 重启对账（`_reconcileRetransfers()`，在 Server 构造完成后、watcher 启动前执行一次）

对所有 `state ∉{  committed, aborted}` 的条目逐条处理：

```
for each entry:
  if now - started_at > 24h: 标 aborted（last_error="stale"）; continue
  remote = await client.getItem(entry.cloud_path)      // 查不到 = null
  if remote == null:
     if entry.state == committed_pending: 标 failed，写 WARN（台账没提交、云端也没文件）
     else: 标 failed；写 tombstone(pending_confirm, reason="retransfer_incomplete")
  else:
     if entry.new_pickcode && remote.pickcode == entry.new_pickcode:
         补 _commitRetransfer（幂等，见 §7）→ committed
     else if !entry.new_pickcode:
         用 §6 强证据 resolver 重新关联：
            命中 → 写台账(identity_source="rebuilt", gen=entry.gen) → committed
            未命中 → 保留旧身份，标 failed，写 tombstone(pending_confirm, reason="identity_unresolved")
     else:  // 云端 pickcode 既不是 old 也不是 new
         标 failed，tombstone(pending_confirm, reason="identity_changed_again")
```

启动顺序硬性要求：`_reconcileRetransfers()` **必须早于** `_syncStrmDeleteWatcher()`。否则 watcher 第一轮扫描会在"台账未对账"的状态下产生一批假 `pending_confirm`。

对账期间的网络失败：不改变条目状态，标记 `reconcile_deferred=true`，下一轮 intent sweeper 周期重试（不阻塞启动）。

### 5.3 恢复目标

重启后必须达到的一致状态定义（可作为验收断言）：

- 不存在 `state ∈{  preparing, deleting_old, uploading, uploading_done, committed_pending}` 且 `now - updated_at > deadline_at` 的条目。
- 每条 journal `committed` 条目，其 `path` 在 `strm_records` 中对应记录的 `pickcode === entry.new_pickcode`。
- 每条 `failed` 条目，`strm_delete_intents` 里存在同路径的 `pending` 意图（或已 resolved）。

---

## 6. 并发与竞态

| 场景 | 会发生什么 | 设计处置 |
| --- | --- | --- |
| 全量同步正在跑，同时点重传 | 同步按云端目录树重建，可能把还没提交的路径按旧坐标写回；或同步刚写完旧数据，重传提交新数据 | ① `_beginRetransfer` 先 `_transient` 标记，同步的 upsert 循环里跳过 transient 路径（§4.2）；② `_commitRetransfer` 若 `_strmBusy` 为真，串行排队到同步结束（`_strmBusy` 现成，见 `server.js:7487` 附近）；③ 同步结束后由 `_scheduleUploadStrmSync` 防抖 5s 再跑一次兜底 |
| 反向删除轮询恰好落在删除旧文件→上传的窗口 | 旧代码：`getItem(cloud_path)` 返回 null → `absent` → 清台账记录，新文件上传后变成"台账无记录"，从此删除不联动 | `_isRetransferTransient` 早于一切查找；`absent` 只允许在"无 transient 且云端目录链存在但无同名文件"时给出 |
| 事件监听（inotify）在窗口内触发 | 同上，且事件比轮询更快、更危险 | 事件路径与轮询路径共用 `_processTombstone`，靠同一处 transient 判定收口；不允许在事件侧另写一份判断 |
| 用户同时在界面删 `.strm` | 删除意图先落盘 → `_projectionBlocked` 拦住后续投影重建 → 但重传仍会上传、仍会生成 `.strm` | 重传开始前检查 `_server._projectionBlocked(strm_path)` 与 intent 台账：有意图 → 直接放弃重传并提示"该文件已被标记删除" |
| 用户在重传过程中删除 `.strm` | 墓碑建立，但此时云端可能无文件 | 墓碑执行前先判 transient → 跳过；等重传 commit 后，下一轮事件把 `.strm` 缺失判定为真实删除，按强证据删除新文件（这是**期望行为**） |
| 两次重传重叠（上一次没结束又点一次） | 两条 journal 条目竞争同一路径 | 以 `gen` 为准：`_beginRetransfer` 若发现同路径存在非终态条目 → 拒绝第二次（返回"正在重传中"），或按"取消旧事务 + gen++"策略，二选一，**实施时选拒绝**（简单、可验证） |
| 同 pickcode 被两条台账记录引用 | 关联串台（把 A 的新文件算给 B） | 强证据校验里加"该 pickcode 未被其他 `rel` 的记录占用"；命中冲突 → 放弃自动 |
| 同一 tick 内重复处理 | 现有 `_inflightPickcodes` / `_deletedThisTick` 已覆盖 | 保持；transient 分支不进入这两个集合 |

---

## 7. 幂等性

| 操作 | 重复执行的行为 | 保证方式 |
| --- | --- | --- |
| `_beginRetransfer` 重复调用（同路径、同 gen） | 返回 `ok:true`、不改 `started_at` | journal 条目存在且 state 为 `preparing` 时直接返回 |
| `_beginRetransfer` 新 gen | 覆盖旧条目（旧条目若已动云端则拒绝，见 §6） | `gen` 比较 |
| `_stageRetransfer` 重复写入同一 fileItem | 无变化 | 逐字段比较后写 |
| `_commitRetransfer` 重复执行 | 第二次读到的 `state == committed` → 直接返回 `ok:true`，不重新拼记录、不改 `committed_at` | 终态短路 |
| `_commitRetransfer` 在 `gen` 过期后执行（被新事务取代） | 拒绝，返回 `ok:false, error:"stale_gen"`，不写台账 | `entry.gen !== gen` |
| 删除意图 `record()` 重复 | 现有实现：终态被重置为 `pending`（`intent-ledger.js:211`）；对 transient 路径不会调用，无副作用 | 现有 |
| 墓碑 `_addTombstone` 重复 | 现有实现只刷新坐标，状态由调用方强制覆盖（`server.js:1189`） | 现有 + transient 前置 |
| 自动删除同一 pickcode | `_deletedThisTick` + 删除后清记录 | 现有 |
| 重启后对账重复跑 | 幂等：终态条目跳过；`committed` 条目比对一致即 no-op | §5.2 短路 |

**统一原则**：所有写操作以"状态 + gen"为幂等键，不以时间为键（时间会被时钟回拨和重启破坏）。

---

## 8. 兜底规则（必须放弃自动、宁可漏删的边界）

以下条件**任意一条**成立，自动关联立即放弃，转 `pending_confirm`，并带上 `reason`：

| # | 边界条件 | 判定依据 | reason 文案（界面展示） |
| --- | --- | --- | --- |
| B1 | 该路径处于重传中间态且未超时 | `_isRetransferTransient` | 传输中，暂不处理 |
| B2 | 中间态已超时（> `deadline_at`） | journal | 重传未完成，请确认 |
| B3 | mapping 不存在 / 被禁用 | `config.strm_mappings.find(id)` | 映射已删除，无法定位 |
| B4 | `cloud_dir` 为空 / 不在 mapping 源路径内 | `relativeCloudSegments` 返回 null（`server.js:2168`） | 云目录越界，未自动删除 |
| B5 | 记录 `source_cid` 与 mapping `source_cid` 不一致 | 字段比较 | 映射已变，未自动删除 |
| B6 | 同 `cloud_dir` 下同名候选 ≥ 2 | 目录列表计数 | 存在多个同名文件，请确认 |
| B7 | 同名候选 == 0 且目录链存在 | 目录列表 | 云端已无该文件（`absent`，可清记录，**不算待确认**） |
| B8 | 同名候选 == 1 但 `size` 不一致或缺失 | 字段比较（`size` 必须 > 0） | 文件大小不符，请确认 |
| B9 | 同名候选的 pickcode 已被其他 `rel` 的记录占用 | 台账反查 | 身份冲突，请确认 |
| B10 | 记录 `source_cid` 与云端目录实际不符（目录被改名/搬动） | `getItem` 路径不存在 | 云端结构已变，请确认 |
| B11 | 记录带 `dup_exact` 标记（查重产物） | 字段 | 查重产物，请确认 |
| B12 | 跨 mapping 才找到同名候选 | 搜索范围越界 | 仅在其它映射中找到，请确认 |
| B13 | 云端 API 调用异常（网络/风控/400） | 抛错 | 云端查询失败，将重试（走 `failed`，不属放弃自动） |
| B14 | 单轮删除数超过熔断阈值 | `_breakerActive`（现有） | 批量冷却中，已转人工确认 |

**绝对禁止的自动行为**（写进代码注释，防回归）：

- 禁止在 `B1/B2` 未排除时给出 `absent`。
- 禁止在候选 ≥ 2 时"选最可能的一个"删除。若未来要开这个口子，必须做成独立开关 + 默认关 + 回收站兜底 + 逐条审计，且不与本次共存改造混在同一个提交里。
- 禁止用文件名兜底删除，除非该条目 `confirmed_at` 存在（用户显式确认）。

**漏删的可接受性**：`B1/B2/B6/B8/B9` 会导致云端留下垃圾文件。这是有意的：漏删可回收，误删不可逆。界面上用"待确认 N 条"暴露，不让它静默堆积。

---

## 9. 可观测性

### 9.1 日志（`recordLog` + `console`，前缀统一 `[STRM][RT]`）

| 事件 | 级别 | 内容要点 |
| --- | --- | --- |
| 事务开始 | INFO | `重传开始：<name> gen=<n> old=<old_pickcode>` |
| 旧文件已删 | INFO | `重传删除旧云端文件：<name> old=<pickcode>` |
| 阶段写入 | INFO | `重传已拿到新身份：<name> new=<pickcode> size=<n>` |
| 提交成功 | INFO | `重传提交：<name> gen=<n> new=<pickcode>` |
| 提交失败 | ERROR | `重传台账提交失败（第 k 次）：<name>：<err>` |
| transient 跳过 | DEBUG（不刷屏） | `反向删除跳过：<name> 重传中（state=uploading）` |
| 强证据自动删除 | INFO | `反向删除：按重建身份删除 <name>（唯一同名 + size 一致）` |
| 放弃自动 | WARN | `反向删除已拦截（<reason>）：<name> → 不删云端，转待确认` |
| 对账摘要 | INFO | `重传对账：committed=<n> failed=<n> pending_confirm=<n>` |

transient 跳过必须限流：同一路径 60s 内只记一次，避免空窗期轮询刷日志。

### 9.2 审计记录

新增 `<data>/retransfer_audit.jsonl`（append-only，单行 JSON，超过 5MB 轮转一份 `.1`）：

```
{"ts":..., "event":"commit|rebuilt_delete|blocked|reconcile", "path":"...", "rel":"...",
 "mapping_id":"...", "gen":2, "old_pickcode":"...", "new_pickcode":"...",
 "resolver":"retransfer|rebuilt|confirmed", "evidence":{"candidates":1,"size":123456,"cloud_dir":"..."},
 "result":"deleted|absent|pending|failed", "error":""}
```

`strm_delete_intents` 里的 `deleted` 终态条目同时保留 `resolver/evidence`（§2.3），保证"为什么删了它"在本地可查，不依赖日志滚动。

### 9.3 界面（`www/index.html` / 源 `fnos/app/ui/index.html`）

1. **设置页**：解除 `_reuploadReverseDeleteConflict` 后，把原互斥提示改成说明卡片——"重传覆盖 + 反向删除已支持共存；重传期间的反向删除会自动跳过，冲突项进入待确认"。
2. **待确认列表**（`pendingConfirmList`，`server.js:1962`）：`reason` 字段用上面的中文文案分档展示；对于 `B6/B8`，附一行证据"该目录下有 2 个同名文件，大小分别为 X / Y"。
3. **状态卡**：`status` 响应新增 `retransfer` 段：`{ active: n, failed: n, committed_24h: n, rebuilt_deletes_24h: n, last_error }`。`rebuilt_deletes_24h` 是**误删风险的核心指标**，单独露出来。
4. **漏删提示**：待确认 > 0 时列表 tab 显示数字徽标（若已有徽标机制，复用）。
5. 不新增页面、不新增路由，全部挂在现有 STRM 设置与待确认列表内。

---

## 10. 验证方案

### 10.1 单元/集成测试（`tests/`，`node --test tests/*.test.js`）

新增 `tests/retransfer-reverse-delete.test.js`，覆盖：

| 用例 | 断言 |
| --- | --- |
| RT-1 事务开始即 transient | `_beginRetransfer` 后立刻 `_drainTombstones` → `summary.deleted === 0`，`deleteFile` 调用 0 次 |
| RT-2 空窗期不产生 absent | journal `state=uploading`、云端 `getItem` 返回 null → 结果 `transient`，台账记录**仍在** |
| RT-3 提交后按新身份删除 | commit 后删除 `.strm` → 删除调用 1 次，参数为 `new_pickcode` 对应的 fileid |
| RT-4 台账写盘失败不 commit | mock `store.saveStrmRecords` 抛错 → `state=committed_pending`，`deleteFile` 0 次，重试计数 +1 |
| RT-5 重启对账（云端已有新文件） | 构造 journal `uploading_done` + 云端返回 `new_pickcode` → 启动后 `committed`，台账 pickcode 已更新 |
| RT-6 重启对账（云端无文件） | `getItem=null` → `failed` + `pending_confirm`，`deleteFile` 0 次 |
| RT-7 候选不唯一 | 目录返回 2 个同名 → `pending_confirm`，`deleteFile` 0 次 |
| RT-8 size 不符 | 1 个同名、size 不同 → `pending_confirm`，`deleteFile` 0 次 |
| RT-9 pickcode 被他人占用 | 另一条记录的 pickcode 撞上 → `pending_confirm`，`deleteFile` 0 次 |
| RT-10 重复 commit 幂等 | 连调两次 → 第二次 no-op，verify_state 不被清空 |
| RT-11 重复 begin 拒绝 | 同路径非终态时再 begin → `ok:false`，不产生第二条 |
| RT-12 stale gen 拒绝 | 旧 gen 的 commit → `ok:false`，台账不变 |
| RT-13 用户先删 `.strm` 再重传 | 重传被拒（intent 存在），云端不动 |
| RT-14 同步与重传并发 | transient 路径不被同步 upsert 覆盖 |
| RT-15 断电模拟（journal 半旧） | `updated_at` 早于 deadline 且 state=uploading → 对账后转 pending，不删 |

现有 694 项必须全过；允许修改的既有用例仅限"互斥校验"相关的 1-2 条（原本断言"同开被拒"）。

### 10.2 影子验证（不动真实 115 文件）

复用已有做法（工具师当前方案）：直接 `require` 线上部署的 `server.js`，把 115 客户端换成假对象（记录所有 `deleteFile/getItem/uploadFile` 调用），数据目录指向临时目录。跑 10.1 中的 RT-1/2/3/5/6/7/8/9。

产出：`deleteFile` 调用序列 + journal 终态 + `strm_records` 差异，三者互相印证。

### 10.3 真机场景（单个测试目录，1 个文件）

1. 建映射 → 生成 1 条 `.strm`（记录 pickcode A）。
2. 开启「重传覆盖 + 反向删除」并存（验证 §11-6 的校验已解除）。
3. 本地改动该媒体文件 → 触发上传 → 重传完成。
4. 断言：`getItem` 返回 pickcode B；`strm_records` 该条 pickcode 已为 B；`.strm` 内容含 B；journal 终态 committed。
5. 删除 `.strm` → 断言云端 B 进回收站，删除调用仅 1 次。
6. **误删方向验证（最重要）**：在步骤 3 进行中（journal=uploading）手工制造事件（touch/删除 `.strm`），断言 `deleteFile` 调用 0 次、无 `absent` 记录、该路径短暂出现 transient 日志。
7. 重启服务，断言 `重传对账` 摘要出现且 `active=0`。

### 10.4 回归开关

`strm_retransfer_journal`（默认 `true`，可关）。关闭时：`_beginRetransfer` 直接返回 `{ok:true, gen:0, disabled:true}`，所有 transient 判定返回 false → 行为回到改造前（但仍保留 `_saveStrmRecords` 返回值与 identity-mismatch 拦截）。用于出问题时 1 秒回退，不用回滚代码。

---

## 11. 改动清单（文件 → 函数 → 类型）

| # | 文件 | 位置/函数 | 类型 | 说明 |
| --- | --- | --- | --- | --- |
| 1 | `server/retransfer-journal.js`（新增） | 类 `RetransferJournal` | 新增 | 原子读写 `retransfer_journal.json`；`begin/stage/commit/abort/list/transient`；参照 `intent-ledger.js` 结构 |
| 2 | `server/server.js` | `_beginRetransfer/_stageRetransfer/_commitRetransfer/_abortRetransfer/_finishRetransfer` | 新增 | §4.2 契约 |
| 3 | `server/server.js` | `_reconcileRetransfers()` | 新增 | 构造完成后、`_syncStrmDeleteWatcher()` 之前调用（§5.2） |
| 4 | `server/server.js` | `_upsertStrmRecord`（`server.js:6054`） | 修改 | 增 `identity_gen/identity_source/identity_at`；`identity_gen` 变化即清 verify |
| 5 | `server/server.js` | `_saveStrmRecords`（`server.js:6774`） | 修改 | 返回 boolean（§4.3） |
| 6 | `server/server.js` | `_processTombstone`（`server.js:2045`） | 修改 | 插入 transient 分支，位置在 `existsSync` 之后、闸门之前 |
| 7 | `server/server.js` | `_deleteTrackedEntry`（`server.js:2150`） | 修改 | 身份解析改为 `resolveIdentity()`；保留工具师已加的 identity-mismatch 拦截；`resolver=rebuilt` 时写入 evidence |
| 8 | `server/server.js` | 新增 `_resolveIdentity(tombstone)` | 新增 | §8 边界表 + 强证据规则 |
| 9 | `server/server.js` | `_drainTombstones`（`server.js:1990`） | 修改 | `transient` 单独计数 `summary.transient`，不计入 skipped |
| 10 | `server/server.js` | `resolveUploadConflicts`（`server.js:4260`） | 修改 | reupload 分支接 journal；删除前检查 intent |
| 11 | `server/server.js` | `_maybeAutoStrmForFile` 的 `accountStrm`（`server.js:7391`） | 修改 | 改调 `_commitRetransfer`；写入真实 `size/mtime` |
| 12 | `server/server.js` | `_runStrmMapping` 记账段（`server.js:5705`） | 修改 | transient 路径跳过 upsert |
| 13 | `server/server.js` | `_reuploadReverseDeleteConflict`（`server.js:2707`） | 删除/禁用 | 解除互斥（§12 风险 1） |
| 14 | `server/server.js` | `pendingConfirmList`（`server.js:1962`） | 修改 | `reason` 文案分档 + evidence 摘要 |
| 15 | `server/intent-ledger.js` | `record()`（`intent-ledger.js:192`） | 修改 | 扩展字段 `identity_gen/resolver/evidence`（向后兼容） |
| 16 | `app/ui/index.html`（部署为 `www/index.html`） | 待确认列表渲染 + 状态卡 | 修改 | §9.3；仅渲染，不加路由 |
| 17 | `tests/retransfer-reverse-delete.test.js`（新增） | — | 新增 | §10.1 的 RT-1～RT-15 |

### 受影响调用链（改动 6/7/8 的辐射面）

```
STRM watcher 事件 (_onFsEvent)
  └─ _recordDeleteIntent → _addTombstone → _tick
       └─ _drainTombstones
            └─ _processTombstone           ← 改：transient 分支
                 ├─ _verifyOutputRoot / _breakerActive（现有闸门）
                 ├─ _recordDeleteIntent（现有）
                 ├─ _resolveIdentity        ← 新增
                 ├─ _deleteTrackedEntry     ← 改：按 resolver 走 ledger / rebuilt
                 └─ _markDeleteIntent → _deleteTombstone → _removeRecordByPath

轮询 (_poll) / 快照扫描 (_scanMissing)
  └─ 同上（scan 分支写 pending_confirm，永不自动执行）

上传 (UploadWorker)
  └─ client.uploadFile
       └─ _maybeAutoStrmForFile
            ├─ _stageRetransfer（新）
            └─ _commitRetransfer（新）→ _upsertStrmRecord → _saveStrmRecords
```

### 验证命令（实施成员执行）

```
# 全量
node --test tests/*.test.js

# 只跑新增
node --test tests/retransfer-reverse-delete.test.js

# 语法体检（本项目历史踩过 index.html 内联脚本语法错误，见记忆）
# 在 fnos 目录执行；含 import 的 script 块会误报 "Cannot use import statement"，属正常
node --check server/server.js
node --check server/retransfer-journal.js
node -e 'const fs=require("fs");const s=fs.readFileSync("app/ui/index.html","utf8");const parts=s.split("<script");for(let i=1;i<parts.length;i++){const src=parts[i].slice(parts[i].indexOf(">")+1).split("</script>")[0];try{new Function(src)}catch(e){console.log("block",i,e.message)}}'
```

---

## 12. 风险与未决

1. **风险：解除互斥后，用户既有的"重传覆盖"配置会立即暴露在新的删除路径上。** 缓解：`strm_retransfer_journal` 默认开但保留关闭开关；发布说明必须写明"重传期间的反向删除会自动跳过"；首版上线后观察 `rebuilt_deletes_24h` 与 `pending_confirm` 数量。
2. **风险：`rebuilt` 自动删除是本次唯一新增的"自动删别人文件"的能力。** 缓解：强证据条件（唯一同名 + size 一致 + pickcode 未被占用 + 同 mapping）+ 审计落盘 + 24h 指标。若首周 `rebuilt_delete` 出现任何一次用户投诉，直接关开关（不改代码）。
3. **风险：`size` 在"上传后即时记账"路径当前写 0**（`server.js:7391`）。若不在本次一并修掉，强证据判据在这些路径上永远不成立 → 退化成"全部转待确认"，用户会感觉"全自动没生效"。列为 P0。
4. **未决：`mtime` 是否作为二级确认。** 建议不用（见 §4.1），但保留字段。
5. **未决：超时阈值。** `retransfer_grace_ms` 默认 180s，可能需要按用户网络实测调整成配置项。
6. **待确认：真机行号漂移。** 本文行号基于工作区参照副本（8705 行）；实施时以函数名定位，改完在真机上 `grep -n` 复核。
7. **回滚点**：改动前把 `server/server.js`、`app/ui/index.html` 备份到 `manual-backup/<timestamp>/`（沿用现有约定）。回滚 = 还原两个文件 + 重启；journal 文件残留无害（transient 判定只跳过，不删除）。

---

## 13. 实施顺序（建议切 3 个提交）

1. **提交 1（基础设施，无行为变化）**：`retransfer-journal.js`、`_saveStrmRecords` 返回值、台账新字段、`strm_retransfer_journal` 开关（默认关）。测试全过、行为与现在一致。
2. **提交 2（接事务）**：`_begin/_stage/_commit`、上传与冲突分支接线、`_reconcileRetransfers`、大小写回。开关打开后跑影子验证。
3. **提交 3（放开共存 + 强证据自动删除）**：`_resolveIdentity`、transient 分支、解除互斥、UI 文案与状态卡、新增测试。真机验证后再提交。

每个提交都必须：`node --test tests/*.test.js` 全过 + 备份目录存在。
