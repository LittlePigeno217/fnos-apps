# 缺陷记录：删除 STRM 映射留下孤儿 records → sweeper 误判成「用户删除」

> **一句话结论**：`delete_strm_mapping` **完全不碰** `p115assistant_strm_records.json`；而关闭态 sweeper（`_sweepIntents`）遍历 records 时**不看映射是否还存在** → 孤儿记录被推成 `source=sweep` 的 `pending` 意图。所以 `intents.json` 是派生表、records 才是真相源，**清 intents 只能管到下一次重启**。
>
> 四条判定：
> 1. **是漏，不是设计**（证据：删除执行通道 `_deleteTrackedEntry` 对"映射不存在"已有明确弃权分支，意图通道却没有）。
> 2. **必然复现**：只要"映射生成过 `.strm` → 删映射 → 那些文件也没了"，孤儿记录就必然被推成意图；`once:<cid>`（一次性任务）更是**设计性孤儿**。
> 3. **1.6.5 没覆盖这条链路**，而且 1.6.5 的两个豁免（`removedByCleanup` / `_selfCleaned`）在语义上**都够不着**它。
> 4. 严重度 **P1**：不删云端、不丢现有数据；但会**永久堵死同名投影的重建**（有条件）+ 让 `intents.total` 无界上涨、`revoff()` 永久红。
>
> **本文只出方案，未改任何代码、未碰 NAS。**

---

## 1. 问题 1：`delete_strm_mapping` 到底清不清 records？

### 1.1 代码（`server.js:4288-4303`，全函数）

```js
  deleteStrmMapping(payload) {
    payload = payload || {};
    const entryId = String(payload.id || "").trim();
    if (!entryId) return error("缺少配对 ID");
    try {
      const config = this.store.getConfig();
      const mappings = Array.isArray(config.strm_mappings) ? config.strm_mappings : [];
      const next = mappings.filter((m) => String(m.id || "") !== entryId);
      if (next.length === mappings.length) return error("配对不存在");
      this.store.updateConfig({ strm_mappings: next });     // ← 只改配置
      this._strmDeleteWatcher.syncWatchTargets();            // ← 只对齐 fs.watch 目录
      return ok(undefined, "配对已删除");
    } catch (err) {
      console.error(`删除 STRM 映射失败：${err.message}`);
      return error(`删除配对失败：${err.message}`);
    }
  }
```

**没有** `_getStrmRecords()`、**没有** `_saveStrmRecords()`、**没有** 清 snapshot / tombstones / intents。三条都不动。

对照 `saveStrmMapping`（同文件 4247+）——同样只 `updateConfig({strm_mappings})`。**映射的增删改与 records 账本之间没有任何联动。**

### 1.2 records 有没有任何 GC / 上限？

`store.js:373-380`：

```js
  getStrmRecords() {
    const records = this._readJson(STRM_RECORDS_KEY);
    return records && typeof records === "object" && !Array.isArray(records) ? records : {};
  }
  saveStrmRecords(records) {
    this._writeJson(STRM_RECORDS_KEY, records && typeof records === "object" ? records : {});
  }
```

纯粹整份读写，**没有 `max_entries`、没有保留期、没有"映射已不存在"的清理**。全仓 `delete records[...]` 只有 5 处（`server.js:2180/5036/5081/5089/5091`），逐一看：

| 行 | 场景 | 是否覆盖孤儿 |
| --- | --- | --- |
| 2180 | `_removeRecordByPath`（反向删除处理完后按路径清） | 只在该路径进过墓碑/确认队列时触发 |
| 5036 | 取消分支（1.6.5，`removedByCleanup` 内的路径） | 只覆盖本轮 walkRemove 删过的 |
| 5081/5089/5091 | 第 5 步账本清理（**只处理 `record.mapping_id === 当前 mappingId`**） | 明确跳过其它映射的记录 |

也就是说：**没有任何代码会因为"映射没了"而清 records。** 结论：**这是漏，不是设计。** 支持这一判断的最强证据在 §1.3。

### 1.3 反证：作者在"删除执行"通道里明确处理过"映射不存在"

`_deleteTrackedEntry()`（`server.js:2018-2032`）：

```js
    const mapping = mappings.find((item) => String(item.id || "") === mappingId);
    if (!mapping) {
      // 一次性任务的记录（once:<cid>）或映射已删除：没有稳定的源根可校验，放弃处理。
      // P0-2：这是「不知道删哪个」，不是「云端没有」→ unresolved（保留账本记录）。
      console.warn(`[STRM] 反向删除跳过 ${filePath}：映射 ${mappingId || "(空)"} 不存在`);
      this._server._noteResolveFailure(filePath, "mapping_missing", entry, "delete");
      return "unresolved";
    }
```

**同一个"映射不存在"的事实，删除通道弃权（unresolved，不动云端），意图通道却当成"用户删除"落 pending。** 两个通道语义不一致 —— 这是漏判的典型特征，不是有意设计。

### 1.4 影响面

- `records.json` **只涨不降**：每删一个生成过 `.strm` 的映射，就留下一批该 `mappingId:` 前缀的键，永不回收。当前已 3004 键 / 2.7 MB。
- 无 `max_entries` 约束（对比：意图台账有 500 / 90 天；records 什么都没有）。
- 每次同步都要 `_readJson` 整份解析（`_runStrmMapping` 第 4 步、`_sweepIntents`、shadow 各读一次），文件越大越慢 —— 1.6.4 好不容易把同步压到 12 分 58 秒，这部分是**会随使用年限缓慢劣化**的固定成本。

---

## 2. 问题 2：这条孤儿链路会不会重复出现？

### 2.1 三种情形（按"删映射时那些 `.strm` 还在不在"分）

| # | 用户操作 | records | 是否产意图 | 说明 |
| --- | --- | --- | --- | --- |
| ① | 建映射 → 生成 N 个 `.strm` → **删映射**，文件**保留**在输出目录 | N 条孤儿 | **否** | 文件在 → `exists` → sweep 走 revive 分支（无意图可撤），不落意图。但 N 条记录永久留下 |
| ② | 建映射 → 生成 N 个 `.strm` → 删映射 → **文件也被删**（`rm -rf` 输出目录 / 临时目录清理） | N 条孤儿 | **是，N 条 `source=sweep`** | 就是本次事故的形态 |
| ③ | 用「一次性任务台」生成（`strmOnce`）→ 事后删文件 | N 条 `once:<cid>` | **是** | `once:` 映射**永远不会**出现在 `config.strm_mappings` 里 |

### 2.2 `once:` 是设计性孤儿

`strmOnce()`（`server.js:5197-5212`）自己造了一个**不落配置**的临时 mapping：

```js
      const mapping = {
        id: `once:${sourceCid}`,
        name: `一次性生成 ${label}`,
        ...
      };
      const counts = await this._runStrmMapping(this._getClient(), mapping, ...);
```

函数注释也写明「不落映射配置（记录照写，mapping_id 用 once:<cid>）」。所以一次性任务**注定**产生一批"映射不存在"的记录 —— 它连"删映射"这个动作都不需要。

### 2.3 结论：必然复现，手工清 2 条只是治标

- **"删映射就留一批孤儿记录"是必然的**（情形 ① 也算，只是当时不产意图）。
- **"孤儿记录被推成意图"需要第二个条件**：那些文件也不在了（情形 ②/③）。临时目录、测试目录、用户"清空输出目录"都会触发。
- 因此：**不修就会周期性复现**；本次清掉 2 个键之后，下一次谁删一个映射 + 清目录，就再来一批。

---

## 3. 问题 3：1.6.5 覆盖这条链路吗？——**完全没覆盖，而且两个豁免都够不着**

### 3.1 你的理解是对的

`sweeper` 的判据是「**记录在、文件不在**」，`walkRemove` 的判据是「**应用主动 unlink**」。这两件事没有交集：

- 本次事故里，`_iso_测试触发链/*` 是**运维 `rm -rf`** 删的（外部动作），`walkRemove` 根本没参与；
- 即便参与过，1.6.5 的豁免也是**按路径**登记（`removedByCleanup` 只在同一轮 `_runStrmMapping` 内有效、`_selfCleaned` 有 TTL），而这次是**跨会话**（几个小时后重启才被 sweep 发现）——两条豁免都已过期/不存在。

### 3.2 grep 证据

```
$ grep -n '_selfCleaned' server.js
527:    this._selfCleaned = new Map();
647/1552: clear()
1466-1505: key/note/consume/drop 五个方法
1694:  if (this._consumeSelfCleaned(filePath)) { delete snapshot[filePath]; continue; }   ← 唯一消费点，在 _tick
5013: this._strmDeleteWatcher.noteSelfCleaned(fullPath);                                  ← 唯一登记点，在 walkRemove

$ grep -n '_sweepIntents' server.js   # 函数体内没有任何 _selfCleaned 引用
```

`removedByCleanup` 同理：只在 `_runStrmMapping` 内部（声明 4861 / add 5014 / 用 5036、5089），**出不了这个函数**。

### 3.3 语义差别（这是为什么"加豁免"不能解决它）

| | 1.6.5 覆盖的 | 本次这条 |
| --- | --- | --- |
| 触发者 | 应用自己 `unlinkSync`（`walkRemove`） | 用户/运维删文件，或**根本没人删**（`once:` 任务早已结束） |
| 判据 | 我知道我刚删了谁 | 我只能看到"记录说应该有、磁盘上没有" |
| 正确解释 | 本应用自清理 | **映射生命周期结束**（映射没了 / 一次性任务），或**用户真删了投影** |
| 需要的豁免 | 路径级、短时（按轮） | **映射级、永久**（按 `mapping_id` 是否还活着） |

所以 1.6.5 的修法在这里不适用 —— 不是"漏加了一个调用点"，而是**判据本身缺一维（映射存活）**。

---

## 4. 问题 4：严重程度 + 最小修法

### 4.1 严重程度：**P1（阻塞校验流程 + 有条件产生用户可见损失），不是 P0**

| 维度 | 风险 | 说明 |
| --- | --- | --- |
| 云端数据 | **无** | 关闭态 sweep 只写台账；开启态该记录走 `_tick` 也只能进 `pending_confirm`（E2 人工确认）。任何路径都不会自动删云端 |
| 现有本地文件 | **无** | 只读 + `existsSync`，不删不改 |
| **用户可见损失** | **有，有条件** | 若之后**用同一个 `target_dir` 重建映射**（测试目录最容易发生），这些路径会被 `_projectionBlocked` 永久拦下 → `.strm` 不再生成，而自动撤销意图的唯一条件是"文件存在"（死锁），只能手改台账 |
| 意图台账 | **无界上涨** | 每条孤儿 → 1 条 `pending`；`_pruneInMemory` 只淘汰终态 → `pending` 永不过期、`max_entries` 对 pending 无效 |
| 校验流程 | **阻塞** | `revoff()` 要求 `intents.total == 0` → 阶段 0/3/8 前置永久红（本次已发生，清了 12 秒后又回来） |
| records 账本 | 只涨不降 | 无 GC、无上限；文件越大，每次同步解析越慢 |

**分级理由**：不满足 P0（不删云端、不丢现有文件），但满足 P1（会阻塞既定校验、且存在"重建即永久失效"的用户可见路径）。

### 4.2 最小修法：**方案 B（sweeper 按映射存活过滤），约 6 行**

与既有语义对齐（`_deleteTrackedEntry` 已经把"映射不存在"当 `unresolved` 弃权，这里只是把同一判断补到意图通道）：

```diff
   async _sweepIntents() {
       const ledger = this._intents();
       const records = this._getStrmRecords();
+      // 已知映射集合（含 disabled：只要还配置着就仍属"活的"，不改变原有行为）
+      const known = new Set(
+        (Array.isArray(config.strm_mappings) ? config.strm_mappings : [])
+          .map((m) => String((m && m.id) || "")).filter(Boolean)
+      );
       const list = Object.values(records || {}).filter((r) => r && typeof r === "object" && r.path);
       for (const record of list.slice(0, limit)) {
+        // 映射已删除 / 一次性任务（once:<cid>）：记录属"生命周期结束"，不是"用户删了投影"。
+        // 没有人会重建这些路径，落意图只会把 revoff() 永久染红（孤儿链）。
+        const mid = String(record.mapping_id || "");
+        if (mid && !known.has(mid)) continue;
         const full = String(record.path || "").trim();
```

- **为什么安全**：`mid === ""`（早期无 `mapping_id` 的记录）保持原行为，不静默改变历史语义；`disabled` 的映射仍在 `known` 里，行为不变。
- **副作用**：这些记录不再产生意图 → 也不再 `blocking()` 那些路径。因为映射已不存在，**没有任何同步会重建它们**，所以"不 block"不构成风险（反而修掉了 §4.1 的死锁）。
- **风险**：极低。唯一"行为变化"是"删映射后不再记录意图"，这本来就是期望语义。

**建议同时补一处（2 行，同一判断，影响开启态）**：`_collectScanRoots()` 现在会**用 records 反推扫描根**（`server.js:867` → `add(record.target_dir, byId.get(mappingId) || null, mappingId)`）。孤儿记录会让 `_tick` 去扫一个**已不属于任何映射的目录**（多扫盘 + 可能产生 `pending_confirm` 噪声）。用"映射彻底不存在"（而非 disabled）为条件跳过即可：

```js
    const allIds = new Set(mappings.map((m) => String(m.id || "")).filter(Boolean));
    for (const record of Object.values(records || {})) {
      const mappingId = String(record.mapping_id || "");
+     if (mappingId && !allIds.has(mappingId)) continue;   // 映射已删除：它的输出目录不再是扫描根
      add(record.target_dir, byId.get(mappingId) || null, mappingId);
```

### 4.3 方案 A（`delete_strm_mapping` 里顺带清 records）：**不建议现在做**

- 语义上是产品决策：records 是"我生成过什么"的账本，删映射不等于"我从未生成过"。删掉会连带影响影子账本核对、`_removeRecordByPath` 的证据链。
- 若要做，必须同时处理三样：该 `mappingId` 的 records 键、`strm_watch_snapshot.json` 里对应条目、以及**已存在的 intents**（否则清了 records，旧意图还在 block）。
- 收益（阻止 records 增长）远小于风险（动账本语义）。**先用 B 止血，A 留到有产品结论时再做。**

### 4.4 方案 C（一次性审计/清理已有孤儿）：**只读报告，人工确认后删**

见 §5 的命令。本次要删的就是这 2 个键（运维已在做，`3004 → 3002` 与 `strmcount=3002` 对齐，正确）。

> 注意：**清 records 前必须先清 intents**（否则 records 清了、意图还在，`revoff()` 仍红）；反过来先清 intents 也安全（records 还在 → 12 秒后又写回来，白做）。**正确顺序是一次停机里两个文件一起改**（运维这次的方案是对的）。

### 4.5 不修的话，日常运维怎么规避

1. **不要复用旧 `target_dir` 建新映射**（尤其 `_iso_*`、测试目录）——这是唯一会造成用户可见损失的路径。
2. **删映射前先决定输出目录去留**：要留 `.strm` 就留着（文件在 → 不产意图）；要删就在**同一个停机窗口**里把 records 里该 `mappingId:` 的键一起清掉（§5 命令先报告、再删）。
3. **`_iso_*` / 临时目录用完立刻"删映射 + 清 records 键 + 清 intents"**，三件一起做（本次就是这样漏的）。
4. **监控口径**：`intents.total` 在"没人手工删 `.strm`"的情况下上涨 = 孤儿链（`source` 会是 `sweep`）。可以用 §5 的报表定期比对 `records` 的 `mapping_id` 集合与 `config.strm_mappings`。
5. **开反向删除（阶段 8 必开）之前**必须先让 `intents.total == 0`、并把孤儿清干净，否则 `pending_confirm` 会混进孤儿路径。

---

## 5. 只读审计命令（不改任何东西）

```bash
DATA_DIR=/vol1/@appdata/p115assistant
CFG="$DATA_DIR/p115assistant_config.json"
REC="$DATA_DIR/p115assistant_strm_records.json"
INT="$DATA_DIR/strm_delete_intents.json"

# ① 孤儿记录：mapping_id 不在 config.strm_mappings 里（含 once:<cid>）
jq -r --slurpfile cfg "$CFG" '
  ($cfg[0].strm_mappings // [] | map(.id)) as $ids
  | [to_entries[] | select((.value.mapping_id // "") as $m | ($ids | index($m)) == null)
     | {key:.key, mapping_id:.value.mapping_id, path:.value.path}]
  | {orphan_count: length,
     by_mapping: (group_by(.mapping_id) | map({mapping_id:.[0].mapping_id, n:length})),
     sample: .[0:5]}
' "$REC"

# ② 这些孤儿里，哪些的路径真的已不存在（= 下一轮 sweep 会写意图的候选）
jq -r --slurpfile cfg "$CFG" '
  ($cfg[0].strm_mappings // [] | map(.id)) as $ids
  | to_entries[]
  | select((.value.mapping_id // "") as $m | ($ids | index($m)) == null)
  | .value.path
' "$REC" | while read -r p; do [ -e "$p" ] || echo "MISSING $p"; done

# ③ 现有意图与 records 的对账（意图路径是否仍有记录）
jq -r --slurpfile int "$INT" '
  . as $rec
  | ($int[0].entries // {}) | keys[]
  | . as $p
  | [$p, ((($rec | to_entries[] | select(.value.path == $p) | .key)) // "(无记录)")] | @tsv
' "$REC"
```

> 全部是 `jq`/`read` 只读操作，不改任何文件；在**停机窗口之外**也能跑。

---

## 6. 本次事故的处置（与运维已定的第二次停机一致）

| 步 | 动作 | 备注 |
| --- | --- | --- |
| 1 | `stop`（走 docker：`appcenter-cli stop`） | 账本与 records 都是内存缓存 + 整份覆盖，必须停机 |
| 2 | 备份 `strm_delete_intents.json` **和** `p115assistant_strm_records.json` + sha256 | 两份都要，缺一不可 |
| 3 | records：`jq 'del(.["test-isolated:t1-a.strm"], .["test-isolated:trigger_test.strm"])'` → 3004 → 3002 | 与 `strmcount=3002` 对齐 |
| 4 | intents：清空 `entries`（4 条：2 sweep + 2 sync） | 证据已在 `$EVID` 外置 |
| 5 | `jq -e` 两个文件都校验通过 → 原子替换 | 解析失败会被改名 `.corrupt-<ts>` 并从空台账继续，必须替换前校验 |
| 6 | `start` → 复核：`intents.total == 0`，`sleep 35` 后再看仍是 0 | 35 秒覆盖一轮 30 秒 sweeper |
| 7 | 跑一次完整同步，确认 `intents.total` 仍是 0、`removed` 照常 | 1.6.5 的 walkRemove 豁免此时才真正生效 |

**做完这一轮，本次就干净了**；但**下次谁再"删映射 + 清目录"就会重演** —— 所以要修的是 §4.2 的 6 行，不是再清一遍。

---

## 7. 附：为什么现成的 `dismiss` API 救不了孤儿意图

`strm_delete_resolve`（`main.js:88` → `server.js:4348`）的 `dismiss` 分支：

```js
      if (action === "dismiss") {
        const summary = this._strmDeleteWatcher.dismissPending(paths);
```

而 `dismissPending()`（`server.js:1815-1837`）遍历的是 **tombstones**：

```js
    for (const [key, tombstone] of Object.entries(tombstones)) {
      if (!this._isPendingConfirm(tombstone)) continue;   // ← 只处理"待确认"墓碑
      delete tombstones[key];
      this._server._reviveDeleteIntent(key);              // ← 撤销意图的唯一 API 路径
      this._removeRecordByPath(key);
```

孤儿意图**没有墓碑**（关闭态 `reverse_delete=false` 时整个 `_tick`/墓碑链路都不跑）→ `dismissPending` 返回 `dismissed: 0`，什么都没做。所以"有 API 能撤意图"这个说法只对**待确认队列里的**条目成立，对孤儿意图不成立 —— 这也是为什么本次只能停机手改。

---

## 8. 一句话总结

`delete_strm_mapping` 只删配置不删账本，`records` 又没有任何 GC；于是"删映射 + 文件不在"这个组合必然把孤儿记录推成 `source=sweep` 的 `pending` 意图——`intents.json` 只是派生表，清它只是治标。1.6.5 的豁免按"应用删了文件"设计，**按映射存活**这一维根本没有，所以覆盖不到。最小修法是给 `_sweepIntents`（以及 `_collectScanRoots`）加一条"映射已不存在就跳过"，约 6+2 行，与既有 `mapping_missing → unresolved` 的语义一致；`delete_strm_mapping` 里清 records 是产品决策，建议先不做。
