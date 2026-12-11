# 缺陷定位：`walkRemove` 自清理仍落删除意图（`source=sync`）

> 结论先说，四条：
> 1. **是真缺陷，但不是 `noteSelfUnlink` 的问题。** `walkRemove` 每次都**先登记后删**，登记窗口 15 s、单次消费，事件通道（`fs.watch`）确实被挡住了。写意图的是**另一条通道**：同步第 5 步的「账本清理」，它从头到尾**没有**问过自清理标记。
> 2. **和双扩展名无关。** 任何「账本里有记录、`expectedByRel` 里没有、且被 `walkRemove` 删掉」的 `.strm` 都会落一条 `source=sync`。这两个文件只是第一次凑齐了这三个条件。
> 3. **不是 1.6.4 引入的。** 1.6.1 的那两段代码与 1.6.4 **逐字节相同**；1.5.0 是直接 `delete records[key]` 不落意图——缺陷是 P0-1「先记账后清理」那次改造带进来的（1.6.0/1.6.1 时代）。
> 4. **阶段 8 之前必须修**，不能靠 `source` 字段区分（原因见 §4，`source` 会被后续观测覆盖，不是稳定来源标签）。
>
> 本文只做代码分析，**没有改任何代码、没有碰 NAS**。最小修复方案在 §8，等你点头再动手。

---

## 1. 问题 1：`noteSelfUnlink` 与 `walkRemove` 的真实关系

### 1.1 登记侧（`StrmDeleteWatcher`，`server.js:1441-1450`）

```js
  /** 同步的增量清理删除 .strm 前调用：标记这是本应用自己删的。 */
  noteSelfUnlink(filePath) {
    if (!filePath) return;
    const key = path.resolve(String(filePath));
    const previous = this._selfUnlinks.get(key);
    if (previous) clearTimeout(previous);
    const timer = setTimeout(() => this._selfUnlinks.delete(key), 15000);   // ← 窗口 15 s
    if (typeof timer.unref === "function") timer.unref();
    this._selfUnlinks.set(key, timer);
  }
```

- 键：`path.resolve(filePath)`（绝对路径，与账本的 key 口径一致）。
- 有效期：**15 秒**，硬编码（没有具名常量）；重复登记会 `clearTimeout` 后重开窗口。
- `timer.unref()`：不拖住进程退出；`stop()` 时统一 `clearTimeout` 并清空（`server.js:1501-1502`）。
- 内存态：进程重启即丢。**不落盘**。

### 1.2 消费侧（唯一消费者：事件通道，`server.js:1367`）

```js
  _handleSettledPath(filePath) {
    const key = path.resolve(String(filePath));
    let exists = false;
    try { exists = fs.existsSync(key); } catch { exists = false; }
    if (exists) return;
    if (this._consumeSelfUnlink(key)) return;  // ← 同步自身清理产生的删除，不写墓碑
    ...
```

`_consumeSelfUnlink`（`server.js:1459-1465`）是**一次性**：命中即 `clearTimeout` + `delete`，之后同路径再删就得重新登记。

### 1.3 删除侧（`walkRemove`，`server.js:4921-4962`）

```js
          try {
            // 本应用自己的增量清理：标记后再删，目录监听不把它当成「用户删除」写墓碑。
            this._strmDeleteWatcher.noteSelfUnlink(fullPath);   // ← 4948，先登记
            fs.unlinkSync(fullPath);                            // ← 4949，后删除
            counts.removed += 1;
            ...
            console.log(`[STRM] 删除失效 STRM：${relPart}`);
          } catch (err) {
            this._strmDeleteWatcher.clearSelfUnlink(fullPath);  // ← 4954，删失败就撤销登记
```

**所以"删除时压根没登记"和"登记过期了才删"这两种情况都不存在**：登记与 `unlinkSync` 是相邻两行，间隔微秒；删失败还会主动撤销登记。事件通道（`fs.watch` → 300 ms 防抖 → `_handleSettledPath`）在这个窗口里一定能消费到标记。

### 1.4 那意图是谁写的？——第 5 步的「账本清理」，它不查标记

同一次 `_runStrmMapping()` 的第 4、5 步：

```js
    // 4) 增量清理（walkRemove 就住在这里，删文件，但【不动】账本记录）

    // 5) 记账：为 expectedByRel 里的每个文件 upsert 记录
    ...
    // 磁盘上已经不存在的记录：P0-1 先写删除意图（落盘成功），再清账本。
    for (const key of outDirReadable ? Object.keys(records) : []) {
      const record = records[key];
      ...
      let exists = true;
      try { exists = fs.existsSync(owned); } catch { exists = true; }
      if (exists) continue;
      if (!this._recordDeleteIntent(owned, record, "sync")) continue;   // ← 5005：source=sync
      delete records[key];
    }
```

链条读一遍就通了：

1. `walkRemove` 删掉了 `….mkv.strm` / `….mp4.strm`，但**只删文件，不删账本记录**；
2. 第 5 步的 `records`（在本轮 `4900` 左右取的快照，**早于** walkRemove）里**还留着这两条记录**；
3. 清理循环看到"记录在、文件不在" → 判定为"用户删除" → `_recordDeleteIntent(..., "sync")`；
4. 落盘成功后才 `delete records[key]`。

也就是说：**自清理豁免只装在事件通道上，没装在账本清理通道上。** 这不是窗口期问题，是通道覆盖不全。

### 1.5 为什么可以排除另一条 `source=sync` 的生产者

`source=sync` 有两个生产者：

| 行 | 位置 | 触发条件 |
| --- | --- | --- |
| 4789 | 第 2.5 步「同步前对账」 | 该 `.strm` **在同步开始时就已经不存在**（且账本有记录） |
| 5005 | 第 5 步「账本清理」 | 该 `.strm` **在本轮同步过程中消失**（含刚被 walkRemove 删掉） |

现场是 `removed=2`（walkRemove 自己数到的），说明这两个文件**同步开始时存在**——否则 walkRemove 根本没有东西可删。所以 4789 不成立，只能是 5005。

运维端可以用两条日志再确认一次（无需改任何东西）：

```bash
# ① 若第 2.5 步真的触发过，日志里必有这一行；没有就排除 4789
grep -c '同步前对账：.*本轮不写回' "$DATA_DIR"/logs/* 2>/dev/null || true

# ② walkRemove 的删除行（应与两条意图的路径一致）
grep '删除失效 STRM' "$DATA_DIR"/logs/* 2>/dev/null | tail -5

# ③ 时间对齐：意图的 recorded_at 应落在 ② 那两行之后的同一分钟内
jq -r '.entries | to_entries[]
       | select(.value.source=="sync")
       | [.value.recorded_at, .value.state, .value.armed, .key] | @tsv' \
   "$DATA_DIR/strm_delete_intents.json"
```

---

## 2. 问题 2：为什么这次是两个"双扩展名"文件

**机制上与扩展名无关。** 命中条件只有三个，缺一不可：

1. 文件在**账本**里（`p115assistant_strm_records.json`，key = `mapping_id:rel`）——只有生成过的 `.strm` 才有记录；
2. 本轮 `expectedByRel` 里**没有**它（云端已无对应媒体，或输出名变了）；
3. `walkRemove` 判定可以删（不在 `ownedByOthers`、`mtime` 早于 `syncStartedAt - 5s`）。

两个双扩展名文件恰好三条全中：它们是冲突去重逻辑出现前**由旧版本生成、并且写了账本**的产物；云端现在只剩单媒体文件，正确输出名是 `…（ブルーレイディスク.strm`，它俩自然不在 `expectedByRel` 里；mtime 也很老。

**"是不是所有 walkRemove 删除都会落意图？"——不是。** 反例：手工丢进输出目录的、账本里没有记录的 `.strm`，walkRemove 删掉后第 5 步的清理循环根本不会遍历到它（循环遍历的是 `records`），不会产生意图。所以更准确的说法是：

> **凡是"有账本记录"的失效 `.strm`，被同步自清理删掉时，都会落一条 `source=sync` 意图。**

**为什么以前没被观测到**：这个缺陷要求"完整同步真的走到第 4 步"。1.6.3 的整树同步从来没跑完（78 分钟 ETA、被取消在写阶段），所以第 4 步（`walkRemove`）与第 5 步的账本清理**从未在真机上连续执行过**。1.6.4 是第一次跑完的完整同步——不是缺陷新出现，是首次被观测到。

---

## 3. 问题 3：确认不是 1.6.4 引入的

三重证据：

**证据 A（代码逐字节）**：把 `generated/hotfix-1.6.1/files/server/server.js` 与当前 1.6.4 的这两段整块 diff：

```
$ diff <(extract walkRemove 块 from 1.6.1) <(extract from 1.6.4)   → 无输出（IDENTICAL）
$ diff <(extract 「磁盘上已经不存在的记录」清理块 1.6.1) <(同块 1.6.4) → 无输出（IDENTICAL）
```

1.6.1 里同样的两行：`4507: this._strmDeleteWatcher.noteSelfUnlink(fullPath);`、`4564: if (!this._recordDeleteIntent(owned, record, "sync")) continue;`。

**证据 B（历史）**：1.5.0 的同一段是

```js
      const owned = String(record.path || "");
      if (owned && !fs.existsSync(owned)) delete records[key];   // 只清记录，不落意图
```

——缺陷是 P0-1「先记账后清理」改造时引入的（先 `_recordDeleteIntent` 再 `delete`），与 1.6.4 无关。

**证据 C（补丁范围）**：1.6.4 的 diff 只有 3 个 hunk（`generated/115pan-perf-fix.patch`）：
- `_runStrmMapping` 里 2 个 `Set` 声明；
- 写循环的刮削分支（去重）+ `outDir` 常量；
- `_copySidecarFile` 签名与负缓存。

**没有一处**碰到 `walkRemove`、`noteSelfUnlink`、第 5 步账本清理、`_recordDeleteIntent`。补丁范围内的 `_runStrmMapping` 改动也只在"第 3 步写循环"，与第 4/5 步无交集。

---

## 4. 问题 4：影响面，以及"能不能用 `source` 区分"

### 4.1 三个真实影响（第二个比计数严重）

1. **判据污染**：每清理一个"有记录"的失效 `.strm` 就永久多一条 `pending` 意图 → `intents.total` 再也回不到 0 → `revoff()` 永久红 → 阶段 0/3 前置卡死（现场已经发生）。
2. **行为副作用（更要紧）**：`_projectionBlocked()` 对**任何状态**的意图都一票否决（`intent-ledger.js:131-136` 的 `blocking()`：`get(filePath) !== null`）。也就是说：
   - 对被清理的**真失效**路径：无害（本来也不该重建）；
   - 但对"云端暂时扫不到"的文件：`walkRemove` 删了本地 `.strm`，同步再落一条永久意图，于是**该投影永远不会被重建**——用户的媒体悄悄失去 `.strm`，且没有任何 UI 提示。W1（分页不完整即整体放弃）挡住了大部分误判，但这条路径把"一次误判"放大成"永久损失"。这才是"必须先修"的理由。
3. **台账无界增长**：`_pruneInMemory()`（`intent-ledger.js:316-345`）只淘汰**终态**条目（`deleted/absent/unresolved/failed` 且 `outcome_at` 超 90 天）；`pending` **永不过期**。而 `max_entries` 的溢出淘汰也只挑终态 → **全是 pending 时 `max_entries` 形同虚设，可以无限增长**（每轮清理一个失效文件就 +1）。这是同一处代码的次生缺陷，建议一并记账。

### 4.2 `source` 字段能不能当判据？——**不能当自动判据，只能当人工线索**

- 结构上它是每条记录的字段，`list({source})` 支持过滤，`jq` 也能筛（短期人工判读完全够用）。
- 但它是**可覆盖的**：`DeleteIntentLedger.record()`（`intent-ledger.js:241`）里

  ```js
  if (opts.source) entry.source = str(opts.source);
  ```

  **同一条老条目被另一条通道再记一次，`source` 就被改写**（例如先 `sync` 后 `sweep`/`watch`）。所以 `source` 是"最后一次是谁记的"，不是"最初是谁记的"。
- 更要紧的是：阶段 8 真正要盯的 `pending_confirm`（E2 扫描通道）与 `tombstones` 是**另一套账**，`source` 不在其中；自清理在开启态会经扫描通道污染 `pending_confirm`（见 §8.3），这一层用 `source` 根本区不开。

**结论：先修，再进阶段 8。** 短期（修好之前）允许用 `jq` 按 `source` 做人工判读，但**不要把"扣除 source=sync"写成阶段 8 的自动化判据**——它会在第一轮就失效。

---

## 5. 问题 5：手工改 `strm_delete_intents.json` 安全吗？

**结论：安全，但必须"先停进程 → 备份 → 结构性编辑 → 校验 → 启动"。** 逐条回答你的四个检查点：

### 5.1 schema / 校验和 / 引用完整性

- **schema**：文件里 `schema: 1`。加载时（`intent-ledger.js:60-110`）**读进来就强制写回 `SCHEMA`**，从不因 schema 值不符拒绝——所以 `schema` 是个常量标记，不是版本闸门。
- **校验和**：**完全没有**。文件里没有任何 hash/签名字段。
- **引用完整性**：**没有跨条目引用**。`entries` 是以绝对路径为 key 的扁平 map，`get/blocking/list/stats` 全部逐条独立；`baseline_at` / `baseline_reason` 是**顶层全局**标注，与条目无外键关系。删 2 条不会让别的条目失效。
- 唯一的"关联"是软关联：某路径被删意图挡住重建（`blocking()`）——这是你想去掉的效果，不是需要维护的约束。

### 5.2 `baseline_reason` 要不要改？

**不要。** 它只在 `resetBaseline(reason)` 里被写（`intent-ledger.js:306`），而**全仓没有任何代码读它**（`grep -rn baseline_reason` 只有这一处写）。它只是给人和诊断用的注记（`"start"` / `"reset"` / `"enable"`）。删条目与它无关。

### 5.3 加载时有没有完整性校验？格式坏了会怎样？

`_load()`（`intent-ledger.js:71-110`）：

- 读不到文件 → 空台账（正常）。
- `JSON.parse` 失败 → **把文件改名成 `strm_delete_intents.json.corrupt-<ts>`，然后从空台账继续**（这条注释写得很清楚："不静默清空（用户证据不能丢）"）。→ 也就是说：**改坏了不是"启动失败"，而是"4 条全丢 + 多一个 .corrupt 文件"**。所以必须"先备份 + 校验后再替换"。
- 字段类型不对（比如 `entries` 不是对象）→ 当成 `{}`。

### 5.4 改完要不要重启？——**要**

台账是**内存缓存**：`_load()` 第一次读盘后把结果放在 `this._data`，之后所有读写都走内存，`_save()` 会把整份 `_data` 序列化覆盖文件。**进程在跑的时候改文件，下一次任何 `_save()` 都会把内存里的旧内容写回去，把你的修改覆盖掉**（或者把删掉的条目又写回来）。而关闭态扫描器每 30 s 跑一次（`_syncIntentSweeper`：`strm_delete_intent_record !== false && strm_reverse_delete !== true` —— 当前配置**正在跑**），随时可能触发一次 `record/mark/revive` → `_save()`。

所以顺序必须是：**stop 应用 → 改文件 → start 应用**。（`save_config` 里改那 4 个 `strm_*intent*` 键会 `this._intentLedger = null` 强制重读，理论上可免重启，但中间任何一次 `_save()` 仍可能覆盖你的改动，不推荐。）

### 5.5 具体操作步骤（在 NAS 上，root）

```bash
DATA_DIR=/vol1/@appdata/p115assistant
F="$DATA_DIR/strm_delete_intents.json"
EVID="$DATA_DIR/evidence/intent-cleanup-$(date +%Y%m%d-%H%M%S)"

# ① 先停进程（避免内存缓存把你的修改覆盖回去）
/usr/local/bin/appcenter-cli stop p115assistant

# ② 留证据：整份文件原样存档 + 指纹（不要用别名覆盖）
mkdir -p "$EVID"
cp -a "$F" "$EVID/strm_delete_intents.json.before"
sha256sum "$F" | tee "$EVID/strm_delete_intents.json.before.sha256"
jq '.entries | to_entries[] | {path:.key, source:.value.source, state:.value.state,
     armed:.value.armed, recorded_at:.value.recorded_at, name:.value.name}' "$F" \
  | tee "$EVID/intents-before.txt"

# ③ 只删 sweep 那 2 条（保留 sync 的作证据）
jq '.entries |= with_entries(select(.value.source != "sweep"))' "$F" > "$EVID/intents.sweep-removed.json"
jq -e '.schema==1 and (.entries|type=="object")' "$EVID/intents.sweep-removed.json" >/dev/null \
  && echo "JSON-OK"
jq '.entries|length' "$EVID/intents.sweep-removed.json"      # 期望 2

# ④ 原子替换（同一文件系统内 mv）
cp -a "$EVID/intents.sweep-removed.json" "$F.new"
chown --reference="$EVID/strm_delete_intents.json.before" "$F.new" 2>/dev/null || true
chmod --reference="$EVID/strm_delete_intents.json.before" "$F.new" 2>/dev/null || true
mv -f "$F.new" "$F"
jq '.entries|length' "$F"        # 期望 2

# ⑤ 起进程并核对
/usr/local/bin/appcenter-cli start p115assistant; sleep 5
# 界面上「删除意图」计数应显示 2；revoff() 仍红（因为还有 2 条 sync）——这是预期的
```

**注意**：`jq` 重排会改变格式（原文件是 `_save()` 写的单行紧凑 JSON）。这没有影响——下一次 `_save()` 会重新压成单行；`updated_at` 也会被刷新。但**别动 `schema`、别动 `baseline_at`**。

---

## 6. 问题 6：有没有"正规"清理路径？`pending + armed=false` 会不会自己消失？

### 6.1 没有 API / 没有 UI

- `grep` 全仓：`_reviveDeleteIntent` 是**私有方法**，没有对应的 HTTP action（`main.js` 路由表里没有任何 `intent` 字样）。
- 配置项 `strm_delete_intent_record=false` 只能**停止新增**，不能清除已有；而且它会让关闭态扫描器整体停摆（`_syncIntentSweeper` 的 `wanted` 为假），连"文件回来→撤销意图"都不再跑。

### 6.2 唯一"正规"路径：让文件重新出现，由扫描器自动撤销（`revive`）

`_sweepIntents()`（`server.js:3316-3355`）在**关闭态**（当前就是）每 `strm_intent_poll_seconds`（默认 30 s）跑一次：

```js
        if (exists) {
          if (ledger.blocking(full) && this._reviveDeleteIntent(full)) summary.revived += 1;
          continue;
        }
```

`revive()`（`intent-ledger.js:270-283`）就是**删除该条目**并落盘。开启态（`reverse_delete=true`）则由 `_tick` 做同样的事。

所以一条"不用手改 JSON"的做法是：**把那个路径的 `.strm` 重新创建出来 → 30 s 内意图自动消失 → 再把文件删掉**。删的时候没有记录（记录当时已被清掉）→ `walkRemove` 视为"无记录"，**不会**再落意图。对你那 2 条 `sweep`（目录已被 `rm -rf`）就是 `mkdir -p` + `touch` + 等 30 s + `rm`。

代价与风险：在生产 `Strm/` 里短暂创建一个假 `.strm`（那 2 条 sync 的路径），若这 30 s 内恰好有一次同步，`walkRemove` 的 5 s 宽限（`STRM_SYNC_CLEANUP_GRACE_MS`）会保护它不删，之后你手工 `rm` 时它已无记录 → 干净。**可行但脏**：在生产媒体目录里造文件，我不推荐。**手改 JSON 更干净、可审计。**

### 6.3 `pending + armed=false` 会过期吗？——**不会，永远不会**

`_pruneInMemory()`（`intent-ledger.js:316-345`）两条淘汰规则都要求**终态**：

```js
      if (TERMINAL_STATES.has(entry.state) && intOr(entry.outcome_at,0) > 0 && ... < cutoff) { delete ... }
      ...
      .filter((key) => TERMINAL_STATES.has(data.entries[key] && data.entries[key].state))   // ← 溢出淘汰也只挑终态
```

`armed=false` 只是"永不执行"，跟过期无关。所以：**等它自己消失 = 永远等不到**；而且 `pending` 多了会把 `max_entries` 顶穿（见 §4.1 第 3 点）。

---

## 7. 问题 7：那 2 条 `source=sync` 怎么处理

我的建议：**证据外置，然后一起清掉，`revoff()` 保持严格（`intents.total == 0`）。**

理由：

1. **证据不需要活在台账里。** 台账是运行时状态，不是审计档案。整份文件已经 `cp` 到 `$EVID/strm_delete_intents.json.before` + sha256 + `intents-before.txt`（§5.5 的 ②），再加一条缺陷记录（本文档本身就是证据链的一部分）。留 2 条 `pending` 在台账里，唯一效果是**永久卡住 `revoff()`**，并且（按 §4.1）在 `blocking()` 层面永久否决那 2 个路径的重建。
2. **降级 `revoff()` 是个坏主意。** 这次缺陷能被发现，恰恰是因为 `revoff()` 是严格的；一旦改成"墓碑 0 + 队列空"，`walkRemove` 污染就会永久隐身——下一次真出问题时（比如自清理开始误删有效投影）你会看不到。**判据严格是资产，不是负担。**
3. **清掉之后那两个路径会不会"复活"？不会**：
   - 两个双扩展名路径：`strmOutName` 只有在"同 base 存在两个不同媒体扩展"时才会产出 `….mkv.strm / ….mp4.strm`。现在云端同目录只剩一个媒体文件、输出名是 `…（ブルーレイディスク.strm`，所以这两个名字不会再被生成。执行前用一条命令确认即可（`ls` 云端目录或看本地 `Strm/` 该目录下的 `.strm` 数量是否为 1）。
   - 两个 `_iso_测试触发链/*` 路径：映射已删、目录已 `rm -rf`，不会再有同步写那里。
4. **顺序：先修代码 → 再清账本。** 反过来的话，只要库里还有"有记录的失效 `.strm`"，下一次完整同步又会造出新的 `source=sync` 意图，你会以为"清完又回来了"。

---

## 8. 最小修复方案（**已实施于 1.6.5**，实施细节见 §8.4）

> 状态：方案 A + §8.3 已落地，`server.js` 由 `79773127…`（1.6.4）变为 `e74b3daa…`（1.6.5，`268622` B），10 个 hunk `+86 / −1`。方案 B 未做（残余仅"崩溃窗口"，见 §8.2）。

### 8.1 方案 A（最小，4 行，推荐先上）

核心思路：让**账本清理通道**也认"这一轮被我自己删掉的路径"。用本轮内的 `Set` 传递事实，不依赖 15 s 的定时标记（那个是给事件通道用的，跨步骤不可靠）。

```diff
--- a/fnos/app/server/server.js
+++ b/fnos/app/server/server.js
@@ 第 3 步写循环之前 @@
     const tombstoneSkipLogged = new Set();
     const sidecarScrapeDone = new Set();
     const sidecarFailed = new Set();
+    // 缺陷修复（下一版）：本轮由 walkRemove（同步自身的失效清理）删掉的路径。它们是本应用删的，
+    // 不是用户删的——第 5 步的账本清理不得据此写删除意图（否则 revoff 被自清理污染）。
+    const removedByCleanup = new Set();

@@ walkRemove 删除成功后 @@
             this._strmDeleteWatcher.noteSelfUnlink(fullPath);
             fs.unlinkSync(fullPath);
             counts.removed += 1;
+            removedByCleanup.add(path.resolve(fullPath));

@@ 第 5 步账本清理 @@
       if (exists) continue;
+      // 同步自身的失效清理已经处理过这个文件：只清账本记录，绝不写「用户删除」意图。
+      if (removedByCleanup.has(path.resolve(owned))) { delete records[key]; continue; }
       if (!this._recordDeleteIntent(owned, record, "sync")) continue;   // 记账失败 → 保留记录
```

- 影响面：只在 `_runStrmMapping` 内，`removedByCleanup` 是函数局部变量，随本轮结束释放；不持久化、不跨映射。
- 语义：`walkRemove` 删的本来就是"云端已无、本地残留"的失效投影，属于应用自主行为——与 `noteSelfUnlink` 的语义完全一致，只是这次作用在账本通道。
- 边界：`_strmCancelled` 中途返回时，已删的已在集合里，无副作用；删失败走 `catch`，不加入集合（也就不会误豁免）。
- **风险**：极低。唯一行为变化是"自清理不再产生意图"，而清理本身的判据（三条）一行未动。

### 8.2 方案 B（方案 A + 关闭态扫描的竞态兜底，可暂不做）

`_sweepIntents()`（30 s 轮询）遍历的是**账本记录**。方案 A 之后，被清理的路径记录当场删除并 `_saveStrmRecords`，扫描器看不到它 → 不会补记。**但**如果进程在这两者之间崩溃（walkRemove 删了文件、记录还没清），重启后扫描器会补一条 `source=sweep`。概率极低（窗口是同一个同步块，中间没有 `await`），属于可接受残余。真要堵：把 `removedByCleanup` 提升为实例级 `Map<path, expiry>`（如 10 分钟）供扫描器查询——**不建议现在做，收益/风险不划算。**

### 8.3 方案 C（阶段 8 前需要，另外一件事）：扫描通道的 `pending_confirm`

`_tick()` 的快照推断（`server.js:1655-1674`）**不查自清理标记**：文件消失 → `miss_count+1` → 连续 2 轮 → `_recordDeleteIntent(..., "scan")` + `_addTombstone(..., {origin:"snapshot", state:"pending_confirm"})`。

所以阶段 8（`reverse_delete=true`）跑一次完整同步、`walkRemove` 清掉失效 `.strm` 之后：

- 事件通道：被 `noteSelfUnlink` 挡住 → **不会**建 `armed` 墓碑（这条是对的）；
- 扫描通道：**会**在 2 个 tick（默认 10 s ×2）后进 `pending_confirm`（**只进确认队列，不动云端**，安全但脏）。

因此阶段 8 的判据必须预先写清：**`pending_confirm` 里允许出现"本轮 `walkRemove` 删除过"的路径**，用 `removed` 计数与日志 `删除失效 STRM` 逐条对账；或者按方案 B 的实例级标记一并豁免。**这个不影响云端安全（E2 永不自动删），但会影响"墓碑为 0"的干净程度。**

---

### 8.4 1.6.5 实际实施（与上面方案的差异都写在这里）

**A 部分（账本清理豁免）——按方案 A 原样落地，4 行**：

```js
    const removedByCleanup = new Set();            // _runStrmMapping 局部，随轮释放
    ...
            this._strmDeleteWatcher.noteSelfUnlink(fullPath);
            fs.unlinkSync(fullPath);
            this._strmDeleteWatcher.noteSelfCleaned(fullPath);   // ← 给 §8.3 用
            removedByCleanup.add(path.resolve(fullPath));        // ← 给本节用
    ...
      if (removedByCleanup.has(path.resolve(owned))) { delete records[key]; continue; }
```

- 清理判据（`expectedByRel` / `ownedByOthers` / 5 秒宽限）**一行未动**。
- 顺带堵了一个同源缺口：**取消恰好落在 `walkRemove` 之后、第 5 步之前**时，原代码 `if (this._strmCancelled()) return counts;` 会直接返回 → 已删文件的记录只留在内存 → 下一次关闭态扫描（每 30s）把"记录在、文件不在"补记成 `source=sweep`（缺陷从另一条通道复现）。现在该分支先用同一口径清掉这些记录并落盘（只删记录、不写意图），再返回。

**B 部分（`_tick` 快照推断，原 §8.3）——实现成"实例级带过期登记"**：

```js
    this._selfCleaned = new Map();   // 绝对路径 -> 过期时间(epoch ms)

    noteSelfCleaned(filePath) {      // 唯一调用点：walkRemove 删除成功之后
      const interval = Math.max(Number(this._intervalMs) || 0, 10000);
      this._selfCleaned.set(key, Date.now() + Math.max(interval * 3, 60000));
      if (this._selfCleaned.size > 2000) { /* 先清过期，再按最早登记淘汰 */ }
    }
    _consumeSelfCleaned(filePath) {  // 一次性：命中即删，且校验未过期
      const exp = this._selfCleaned.get(key); if (exp === undefined) return false;
      this._selfCleaned.delete(key); return exp > Date.now();
    }
```

`_tick` 里插在"文件确实不在 + 在扫描根内"之后、"`_deletionCovered` / 意图 / `pending_confirm`"之前：

```js
        if (this._consumeSelfCleaned(filePath)) { delete snapshot[filePath]; continue; }
```

**为什么必须是带 TTL 的实例级登记，而不是复用 `_selfUnlinks`（15 s）**：

| | `_selfUnlinks`（事件通道） | `_selfCleaned`（快照通道） |
| --- | --- | --- |
| 触发节奏 | `fs.watch` 事件，毫秒级、与删除**同频** | `_tick` 定时器，默认 **10 s 一轮**、可配到 **300 s** |
| 需要的存活时间 | 覆盖 300 ms 防抖即可 → 15 s 有 50 倍余量 | 必须活到"下一个 tick 看见它"，最坏 1 个周期；慢配置下更长 |
| 取值依据 | 15 s（既有实现，不动） | `max(3 × 轮询间隔, 60 s)`：默认 10 s → **60 s**（= 6 个周期）；配到 300 s → **900 s**（= 3 个周期）。留 3 个周期是给"恰好错过一个周期 / tick 被长任务推迟"的余量 |
| 消费语义 | 一次性 + 15 s 自然过期 | 一次性 + TTL 过期 + 容量上限 2000 |
| 生命周期 | `stop()` 清理 | `stop()`、基准重置（`resetBaseline`）都清理；**进程重启即全丢** |

**红线自证（豁免不越界）**：

- `noteSelfCleaned()` 全仓**只有 1 个调用点**：`walkRemove` 删除成功分支（`server.js:5013`）。用户 `rm`/`mv`、其它工具、挂载异常都不会经过它 → 照常落意图 / 进 `pending_confirm`。
- 文件**重新出现**时会 `_dropSelfCleaned(filePath)`（`_tick` 的 `exists` 分支），避免 TTL 内的陈旧豁免挡住"用户随后真的删了同一路径"的判定（豁免过头 = 漏判）。
- 自测用例 `generated/115pan-1.6.5-selftest.cjs` 第 B 部分专门断言了这条红线：同一轮里"自清理路径不落意图" **且** "用户手删路径照常落意图"。

**已知残余（不修，写清理由）**：

1. 方案 B 的崩溃窗口仍在：`walkRemove` 删完、记录还没清时进程被杀 → 重启后关闭态扫描补一条 `source=sweep`。窗口是同一个同步块（中间无 `await`），概率极低；**本次已在取消分支上堵掉主路径**。
2. `_selfCleaned` 上限 2000：一次同步若删掉 **2000 个以上**失效 `.strm`，最早登记的会被淘汰 → 其中一部分会退回"进 `pending_confirm`"（只进人工确认队列，**永不自动删云端**）。属可接受残余。
3. 台账 `pending` 条目仍不参与过期淘汰（本文 §4.1 第 3 点）—— 那是另一个独立缺陷，**本版没动**（会改台账保留语义，需单独评审）。

**验证（本机已跑）**：`node --check` 通过；`generated/115pan-1.6.5-selftest.cjs` 17 项断言全过；现有 7 个 `node:test` 套件与 1.6.4 完全一致（唯一失败 `T6 _processTombstone` 为存量失败）。


## 9. 给运维的落地顺序（1.6.5 已实施，下面是执行顺序）

| # | 动作 | 依赖 |
| --- | --- | --- |
| 1 | 用 §1.5 的三条命令**确认**意图来源是第 5 步（不是第 2.5 步） | 只读 |
| 2 | 投递 1.6.5（单文件 `server/server.js`），重启走 docker + `appcenter-cli stop; sleep 2; start` | 见 `generated/115pan-deploy-1.6.5.md` |
| 3 | 停机 → 证据外置（`cp` 台账 + sha256 + `intents-before.txt`）→ `jq` 清 4 条 → `jq -e` 校验 → 原子替换 → 启动 | 需要停机窗口 |
| 4 | 跑一次完整同步，确认 `intents.total` 保持 0、`removed` 照常、落盘零差异 | 见部署单 §8 |
| 5 | 校验通过 → **交用户决定是否推送远端**（本轮不推） | 用户决定 |
| 6 | 阶段 8 前把 §8.4 的口径写进执行卡（`pending_confirm` 不应再出现自清理路径） | — |

---

## 10. 一句话总结

`noteSelfUnlink` 没坏，**坏的是它只装在了事件通道上**：`walkRemove` 删完文件后，第 5 步的账本清理把"记录在、文件不在"当成用户删除，写了 `source=sync` 意图。这个缺陷从 P0-1 改造起就在（1.5.0 没有、1.6.1 与 1.6.4 逐字节相同），只是因为整树同步直到 1.6.4 才第一次跑完第 4 步才被观测到。台账可以安全手改（无校验和、无外键、`baseline_reason` 只写不读），但必须停机改；`pending` 永不自动过期，所以"等它消失"不可行。修复只需 4 行（1.6.5 已实施：`server.js` = `e74b3daa…` / 268622 B），但顺序仍是**先修再清账本**。
