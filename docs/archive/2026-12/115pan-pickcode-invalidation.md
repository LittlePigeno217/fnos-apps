# 账本里的 pickcode 什么时候会失效（只查代码，不改）

> **结论**：真正会让"账本里的 pickcode"变成错的只有 **一类**：**同一个云端路径上换了一个文件实体**。
> 代码里能证明的触发场景有 3 个，另有 1 个"pickcode 没变但账本对不上"的场景，以及 1 个反例（秒传不换 pickcode）。
> 导出方案要防的就是这 3 个场景；其中 2 个**我们自己的上传路径就会产生**，所以不是概率问题，是必然会发生。

---

## 0. 先看账本结构：键是 `映射:相对路径`，值里才有 pickcode

`server.js` `_upsertStrmRecord`：

```js
  _upsertStrmRecord(records, entry) {
    const mappingId = String(entry.mapping_id || "");
    const rel = String(entry.rel || "");
    const key = `${mappingId}:${rel}`;          // ← 键是「映射 + 相对路径」
    const previous = records[key];
    const sameFile = previous && String(previous.pickcode || "") === String(entry.pickcode || "");
```

所以"失效"有两种形态，必须分开看：

| 形态 | 现象 | 后果 |
| --- | --- | --- |
| **A. 路径不变、实体换了** | `mapping:rel` 还在，但云端那一格的 pickcode 变了 | `.strm` 里的 pickcode 指向不存在的文件 → 播放 404 |
| **B. 路径变了、实体没变** | 云端移动/重命名 → `rel` 变了，旧键成了"孤儿" | 旧记录没人用（幂等无害），新路径要重新拿 pickcode |

---

## 1. 会让 pickcode 失效的场景（A 类）

### 1.1 同名重传（覆盖上传）—— **代码里已经写死了这个事实**

`server.js`（`_reuploadReverseDeleteConflict` 的注释）：

```js
  /** reupload 与 strm_reverse_delete 不得同开。
   *  原因：重传会改变云端 pickcode，反向删除在 pickcode 失配时会按文件名兜底匹配，
   *  可能把刚重传上来的新文件当成旧文件删掉（同名但不同身份）。 */
```

触发来源有两处：

1. **用户自己的策略**：`upload_conflict_policy = "reupload"`（1.6.x 的"身份冲突"三选一），代码会**主动删远端再重传**：

```js
      if (policy === "reupload" && filePath && target) {
        // 本地是权威：删掉远端那份（进回收站）、清掉本地记录，下一轮增量重新上传。
        const fileItem = (await this._getClient().getItem(target)) || {};
        ...
          await this._getClient().deleteFile(fileId);
```

→ 重传后的文件 **pickcode 必然不同**。

2. **用户在 115 网页端/其它工具重新上传同名文件**（我们看不到，只能靠名单比对发现）。

### 1.2 删除后重新上传同名（内容相同也可能换实体）

- 走**普通上传** → 新文件实体 → 新 pickcode；
- 走**秒传**（`result.reused === true`）→ 复用账号内已有文件 → **pickcode 不变**（见 §2 反例）。

所以 1.2 是"可能换，也可能不换"，取决于是否命中秒传。

### 1.3 从别处转存 / 复制一份同名文件到同一目录

`client.js` 里有 `POST /open/ufile/copy`。转存/复制会产生**新的文件实体** → 新 pickcode。
我们自己的代码目前**不做**跨目录复制到映射目录，但用户可能用 115 官方工具做（比如"转存到媒体库"）。

> 以上三个就是代码能证明的全部 A 类场景。**没有任何代码路径会"为了省事"悄悄改账本里的 pickcode** —— 唯一的例外是 `adopt` 策略（见 1.4），那是**显式修正**。

### 1.4 反例：`adopt` 策略会**修正**账本，不是让账本失效

```js
      if (policy === "adopt" && filePath) {
        // 远端是权威：把记录的 Pickcode 改成远端现状。
        const adrecords = this.store.getUploadRecords();
        adrecords.updateMetadata(filePath, { pickcode: remotePickcode });
```

→ 这是"发现身份冲突后，把账本改成远端现状"。对导出 diff 方案来说，**这正是我们希望的行为**：只要上传路径仍然会做这套身份校验，账本就不会长期停在错的 pickcode 上。

---

## 2. 不会让 pickcode 失效的场景（重要，能缩小风险面）

| 场景 | 结论 | 依据 |
| --- | --- | --- |
| **移动 / 重命名** | pickcode **不变**（文件实体没变），但 `rel` 变了 → 属 B 类 | `_upsertStrmRecord` 键是 `映射:rel`；移动后旧键成孤儿、新键会重新取 pickcode |
| **秒传**（同内容、账号内已有） | pickcode **不变** | `result.reused` 分支里 `pickcode` 取自 `result.fileItem`（复用同一个实体） |
| **普通下载/播放** | 不影响 | pickcode 只在"换实体"时变 |
| **回收站删除后恢复** | 大概率不变（同一实体） | 无代码证据，**标记为未知**（恢复后若被移动，按 B 类处理） |

---

## 3. 这对"导出 + diff + 账本 pickcode"意味着什么

### 3.1 风险是**必然存在**的，不是"极小概率"

因为 `upload_conflict_policy = "reupload"` 是**我们自己的功能**，用户一旦选它（或用户在 115 网页端重传），账本里的 pickcode 就会过期。
**而导出产物只有路径**（没有 size、没有 mtime），所以 diff **看不见**这类变化。

### 3.2 但有三条现成的兜底，成本都很低

| 兜底 | 实现要点 | 兜住的场景 |
| --- | --- | --- |
| **① 上传即标脏** | 上传成功后（`markUploaded` 之后）把该文件所在目录记进一个 `dirty_dirs` 小集合；下一轮**强制对该目录 getDirList** | 1.1 / 1.2（我们自己的重传） |
| **② 周期全量** | 每 N 轮（建议 **7 天**一次，或"每 5 轮"）走一次今天的完整 `getDirList` 路径 | 1.2 / 1.3（外部改动） |
| **③ 播放失败回查** | 302 取链遇到 404/`pickcode` 失效时，把该路径标脏并触发一次单目录重查 | 所有场景，用户无感 |

> ①③ 加起来能覆盖"我们自己造成"和"用户会碰到"的部分；② 是保险丝。
> 三者都不依赖导出，**可以先做 ①③**（它们对现有实现也有效：能减少无谓的全量）。

### 3.3 顺带一个更划算的中间态

即使**不做导出**，只做 ①（上传后标脏）+ ②（周期全量）+ ③（失败回查），就能把"每轮全量"降级成"只有脏目录 + 周期全量"——**这本身就是收益**，而且不需要碰 cookie / web API / 导出任务。
如果 1.6.14 的明细显示"扫描 7m50s"确实是最大头，那么这条路的性价比甚至高于导出（无新依赖、无风控、无残留）。

---

## 4. 一句话总结

- **会失效**：同名重传（我们自己的 `reupload` 策略必然产生）、删除后非秒传重传、从别处转存同名文件。
- **不会失效**：移动/重命名（换键不换 pickcode）、秒传（复用实体）。
- **结论**：做导出 diff 之前，先把"①上传标脏 + ②周期全量 + ③失败回查"这三件兜底定下来；它们同时也是"不做导出也能提速"的备选方案。
