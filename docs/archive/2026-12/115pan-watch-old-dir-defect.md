# 缺陷 13：陈旧 watcher 把 `walkRemove` 的自清理报成「用户删除」（`no_local_record`）

> **三条结论先说**
> 1. **`noteSelfUnlink` 没失效，是"登记路径 ≠ 事件路径"。** 登记用 `path.resolve(walkRemove 的 fullPath)`（含 `.old/`），而事件路径由**创建 watcher 时闭包捕获的 `dir` 字符串**拼出来。`mv deepB deepB.old` 之后，`fs.watch` 跟着 **inode** 走到 `deepB.old`，但它报告的路径前缀仍是旧字符串 `deepB` → 事件路径是 `…/deepB/p9-b.strm`（**没有 `.old`**）→ 与登记键对不上 → 不被消费。
>    报告里那条 intent 的 `path` 就是 `…/p9sub/deepB/p9-b.strm`（**无 `.old`**），这是本文最硬的一条证据。
> 2. **更底层的设计缺陷：`_consumeSelfUnlink` 是一次性的，而同一个 inode 上可能同时挂着两个 watcher**（旧名字的陈旧 watcher + 新名字 `.old` 的正常 watcher）。一次删除产生两个事件，标记只能被消费一次 → **必然漏掉一个**。所以这不是"偶发"，只要出现"mv 目录 + mkdir 同名"，就有一次必漏。
> 3. **会不会真删云端：会。** 本次没删，纯属 `confirm` 已经把 records 清掉（于是走了 `no_local_record` 分支）。**若换成 `dismiss` 那次（records 还在），同一条路径会走到 `_recordDeleteIntent(key, entry, "watch")` → 开关 ON → armed 墓碑 → 真删云端。**

> 本文只分析：**没改代码、没碰 NAS**。行号基于 1.6.6（`dcdd8965…` / 269772），与 1.6.5 在这些位置一致。

---

## 1. 问题 1：`noteSelfUnlink` 按什么匹配？

### 1.1 登记侧（`server.js:1449-1460`）

```js
  noteSelfUnlink(filePath) {
    if (!filePath) return;
    const key = path.resolve(String(filePath));      // ← 唯一归一化：path.resolve
    const previous = this._selfUnlinks.get(key);
    if (previous) clearTimeout(previous);
    const timer = setTimeout(() => this._selfUnlinks.delete(key), 15000);   // 15s，一次性
    ...
    this._selfUnlinks.set(key, timer);
  }
```

### 1.2 谁登记、登记的是哪个字符串（`server.js:5014-5019`）

```js
          try {
            this._strmDeleteWatcher.noteSelfUnlink(fullPath);   // fullPath = path.join(directory, name)
            fs.unlinkSync(fullPath);
            this._strmDeleteWatcher.noteSelfCleaned(fullPath);
            removedByCleanup.add(path.resolve(fullPath));
```

`walkRemove` 从 `targetDir` 递归，`fullPath` 是**磁盘上的真实路径**。删 `deepB.old/p9-b.strm` 时，登记键 = `…/_iso_p9/p9sub/deepB.old/p9-b.strm`。

### 1.3 消费侧（`server.js:1370-1376` + `1510-1516`）

```js
  _handleSettledPath(filePath) {
    const key = path.resolve(String(filePath));
    let exists = false;
    try { exists = fs.existsSync(key); } catch { exists = false; }
    if (exists) return;
    if (this._consumeSelfUnlink(key)) return;     // ← 精确字符串比较，命中即删（一次性）
```

```js
  _consumeSelfUnlink(key) {
    const timer = this._selfUnlinks.get(key);
    if (!timer) return false;
    clearTimeout(timer);
    this._selfUnlinks.delete(key);                // ← 一次性：消费后同路径再来就不再豁免
    return true;
  }
```

### 1.4 事件路径是怎么拼出来的（`server.js:1309-1350`）

```js
  _openWatcher(dir) {                                  // dir 是【打开时】的路径字符串
      const watcher = fs.watch(dir, (eventType, filename) => {
        this._onWatchEvent(dir, eventType, filename);  // ← 闭包捕获 dir，之后永不更新
      });
  ...
  _onWatchEvent(dir, eventType, filename) {
    if (!name || !name.toLowerCase().endsWith(".strm")) return;
    fullPath = path.resolve(path.isAbsolute(name) ? name : path.join(dir, name));   // ← 用旧的 dir 拼
```

**关键**：`fs.watch` 按 **inode** 生效，但报告给我们的路径前缀是**我们当初传进去的 `dir`**。目录被 `mv` 后，watcher 继续盯同一个 inode（现在在 `deepB.old`），而事件路径前缀仍是 `deepB`。

所以：**登记的是 `deepB.old/p9-b.strm`，事件是 `deepB/p9-b.strm` → 两个 key 不同 → 豁免不生效。** 与报告里那条 intent 的 `path` 完全吻合。

### 1.5 那为什么会出现"两个 watcher 盯同一个 inode"？

`syncWatchTargets()`（`1285-1306`）只按**路径字符串**判断要不要重开：

```js
    for (const [dir, info] of Array.from(this._watchTargets.entries())) {
      if (desired.has(dir)) continue;          // ← 只看路径是否还在 desired 里
      this._closeWatcher(dir, info);
    }
    for (const dir of desired) {
      if (this._watchTargets.has(dir)) continue;   // ← 只看"这个路径有没有 watcher"
      this._openWatcher(dir);
    }
```

`mv deepB deepB.old && mkdir deepB` 之后：路径 `deepB` 依然存在（新 inode）、`deepB.old` 也存在。于是：

| 路径 | `_watchTargets` 里有没有 | 结果 |
| --- | --- | --- |
| `deepB` | 有（旧 inode 的 watcher） | **不关闭**（`desired.has` 为真）→ 陈旧 watcher 存活，盯的是 `deepB.old` 的 inode |
| `deepB.old` | 没有 | **新开** watcher → 盯的也是同一个 inode |

**同一个 inode 上挂了两个 watcher**，一次 `unlink` 产生两个事件：`deepB/p9-b.strm` 和 `deepB.old/p9-b.strm`。前者对不上登记键（§1.4），后者能命中并**把标记消费掉**（一次性）。**两个事件必然有一个漏网。**

---

## 2. 问题 2：为什么 `deepA.old` 那次没报错？

先说清**两种可能的机制完全不同**，不能混：

| 机制 | 代码特征 | 后果 |
| --- | --- | --- |
| **M1「真兜住了」** | 事件路径 = `deepA.old/p9-a.strm` → `_consumeSelfUnlink` 命中 → 直接 return（1374） | 什么都不发生，干净 |
| **M2「碰巧不出错」** | 事件路径 = `deepA/p9-a.strm` → 没兜住 → `_lookupTrackedEntry` **在 records 里找到了**（dismiss 没清记录）→ 走"有记录"分支（1401+） | **不是干净**：会落一条 `source=watch` 意图；开关 ON 时还会 armed 墓碑 → **真删云端** |

按 §1.5 的双 watcher 逻辑，**M2 是 9-6 的默认结局**，而它能"看起来没事"只有三种解释：

- **(a) 当时只有一个 watcher**（陈旧的那个已被关掉，或 `.old` 那个还没开）→ 事件路径带 `.old` → M1；
- **(b) 两个事件里"带 `.old`"的先被处理并消费了标记，"不带 `.old`"的那个到达时 `fs.existsSync` 已是 false → 走进 M2**，但因为当时 `deepA` 的 records 还在 → 应该落 `watch` 意图。**而 9-6 报告写的是 `intents` 不涨**（仍 1）。所以 (b) 与观测矛盾 → **反过来推断：9-6 时 stale watcher 不在**，即 (a)。
- **(c) 事件根本没到**（inotify 合并/丢失）。

**要判定到底是哪一种，用他们自己的历史快照，两条命令即可**（只读）：

```bash
# ① 9-6 期间的 watching 数组里有没有同时出现 deepA 与 deepA.old
jq -r '.data.watching[].dir' "$EVID"/st-p9-*.json 2>/dev/null | sort -u | grep -E 'deepA($|\.old)'

# ② 9-6 前后 intents 里有没有一条 source=watch（不是 watch-unresolved）的 deepA 记录
jq -r '.entries | to_entries[]
       | select(.value.path|test("deepA")) | [.value.source, .value.state, .value.path] | @tsv' \
   "$DATA_DIR/strm_delete_intents.json"
```

判读：

- 若 ① 里 `deepA` 与 `deepA.old` **同时存在** → 双 watcher 成立；(b) 就必然发生过 → 再查 ②：若 ② 没有 `watch` 条目，说明 **9-6 的漏网事件因为别的原因没走到 `_recordDeleteIntent`**（例如 `exists` 检查、或记录里的 `path` 与事件路径不完全一致），这就是**另一个待查点**；
- 若 ① 只有 `deepA.old`（没有裸 `deepA`）→ 9-6 是 **M1 真兜住**，与 9-7 的差别就是"陈旧 watcher 是否还活着" —— 那么**9-7 为什么活着**也要回答（大概率是注入与下一次 `syncWatchTargets` 的时序差异）。

> 我不能在没有 `watching[]` 快照的情况下断言是哪一种 —— 上面两条命令 30 秒就能定性。**但无论哪一种，§1.4/§1.5 的代码缺陷都成立**：stale watcher 会以旧路径上报事件，而一次性标记撑不住双事件。

---

## 3. 问题 3：`*.old` 该不该整体排除在 watcher 之外？

**不建议按名字排除。** 三条理由：

1. **治不了根因。** 用户不会只用 `.old`：`mv 电影 电影-备份`、`rsync --delete` 重建目录、`mv 电影 电影.tmp` 都一样。按名字排除只是把 `.old` 这一个特例藏起来。
2. **顺手会把正常目录也排掉**：真有用户目录叫 `xxx.old`（媒体库里很常见），排除它 = 该目录里的 `.strm` 删除**永不被检测**（丢功能，且没有任何提示）。
3. **真正的错在"watcher 认路径、不认 inode"。** 同一个 inode 换了名字，我们却继续用旧名字解释它的事件 —— 这才是要修的地方。

**用户场景推广（这是比 `*.old` 更值钱的部分）**：用户在输出目录里改名/搬迁目录时，watcher 跟着 inode 走、路径不跟。要分两种情形，风险差别很大：

| 情形 | 陈旧 watcher 能活多久 | 后果 |
| --- | --- | --- |
| **纯改名** `mv 目录A 目录B`（旧路径不再存在） | **≤ 1 个 tick**（10s）：下一轮 `syncWatchTargets` 发现 `目录A` 不在 `desired` 里 → `_closeWatcher` 关掉。窗口内若在 `目录B` 里删 `.strm`，事件报成 `目录A/x.strm` → 若 records 里还有 `目录A/x.strm` → **armed 墓碑 → 删云端** | 窗口短（10s），但确实存在；且窗口内的事件**没有豁免**（登记的是 `目录B/...`） |
| **改名 + 重建同名** `mv 目录A 目录A.bak && mkdir 目录A`（旧路径仍存在） | **无限期**：`desired` 里始终有 `目录A`（新 inode）→ 陈旧 watcher 不关；`目录A.bak` 又被新开一个 watcher → **同一 inode 两个 watcher** | 就是本次的形态（测试脚本、备份脚本、`rsync --delete` 重建、编辑器"安全保存"都可能这么干）→ 每次自清理都必漏一个事件，且`intents` 会被持续污染 |

也就是说：**只要"旧路径还在"，陈旧 watcher 就一直活着**；这也是为什么 `*.old` 这个特例值得单独立一条，但修法不能只针对 `.old`。

---

## 4. 问题 4：这条路径会不会导致实际删除？

**会。** 条件是四件事同时成立（本次差一件）：

| # | 条件 | 本次（deepB） | 若换成 dismiss 的那次（deepA） |
| --- | --- | --- | --- |
| 0 | 旧路径的文件在 settle 时**不存在**（否则直接 `return`） | ✅（没被重建） | ❌ **被同轮重建了** → 见下 |
| 1 | stale watcher 活着，事件路径是**旧名字** | ✅（intent 的 path 无 `.old` 已证明） | ？ |
| 2 | `_consumeSelfUnlink` 没命中（路径不同） | ✅ | ✅ |
| 3 | `_lookupTrackedEntry(key)` 能拿到坐标 | ❌ `confirm` 已清 records → `no_local_record` | ✅ records 还在 |
| 4 | `strm_reverse_delete === true` | ✅ | ✅ |

- 本次止步于条件 3 → 只落 `unresolved`（`armed=false`、不删、删除计数不涨）。
- **条件 0 + 3 同时成立 → 直接进 E1 主链路**：`_recordDeleteIntent(key, entry, "watch")` → 两道闸门 → `_addTombstone(armed)` → `_scheduleDrain` → `_deleteTrackedEntry` → **`deleteFile`（进 115 回收站）**。
- 云端可回收站恢复，但这是"**用户没删，应用替用户删了**"，定性上是数据事故。

> **更正（1.6.7 出单时复核）**：dismiss 那一次（9-6）**不会**真删 —— `dismiss` 不动云端，云端媒体还在 → 本轮同步会把 `deepA/p9-a.strm` **重新写出来** → 陈旧事件到点时 `fs.existsSync` 为真 → `_handleSettledPath` 第一行就 `return`。所以 9-6 是 **M0（同轮重建被 exists 拦下）**，既不是 M1 也不是 M2，**没有擦过真删**。
> 真删需要「旧路径未被重建（云端媒体已不在）**且** 记录活到事件时刻」，后者只可能发生在：**多个映射共用同一输出目录**（第 5 步只清本映射的记录）或**本轮在 walkRemove 之后被取消**。详见 `generated/115pan-deploy-1.6.7.md` §6。

---

## 5. 问题 5：三条修法对比

### 方案 A：`walkRemove` 里跳过 `*.old` / 非 `expectedByRel` 的路径，不登记事件

| 维度 | 评价 |
| --- | --- |
| 效果 | 只挡住".old 目录由同步清理"这一种；**stale watcher 依旧存在**，用户在改名后的目录里删文件照样误判 |
| 语义 | "非 `expectedByRel` 就不登记"——`walkRemove` 删的本来就是非 `expectedByRel` 的文件，等于把自清理豁免**全关掉**，反而制造更多 unresolved |
| 结论 | **不推荐**（治标且会反向扩大问题） |

### 方案 B：`no_local_record` 不落 unresolved，静默忽略

| 维度 | 评价 |
| --- | --- |
| 效果 | 直接消掉本次的 WARN/intent |
| 语义风险 | **回归 P0-5**：那条注释写得很清楚——"不落意图 → `_projectionBlocked` 不拦 → 下一次同步把 `.strm` 原样建回来"。典型场景：用户手工拷进来一个没有账本的 `.strm`，然后删掉它 → 现在会被意图拦住不重建，改成静默就会"删了又回来" |
| 结论 | **不推荐**（用已知的回归换一个显示上的干净） |

### 方案 C：事件级 inode 校验（推荐，约 4 行）

在 `_openWatcher` 时记下 `dev:ino`，在 `_onWatchEvent` 里比对"这个 `dir` 现在还是不是当初那个 inode"；不是 → 这条事件**丢弃**，并把该 watcher 标记为"待重建"（由下一次 `syncWatchTargets` 关掉重开）。

```js
// _openWatcher：info = { watcher, ok, error, dev, ino }（statSync 一次）
// _onWatchEvent：进入前
const st = fs.statSync(dir);            // 事件量很低，一次 stat 可忽略
if (st.dev !== info.dev || st.ino !== info.ino) return;   // 陈旧 watcher：丢弃
```

| 维度 | 评价 |
| --- | --- |
| 效果 | 从源头消灭"旧路径上报"，同时修好"用户给目录改名"的误删风险（§3） |
| 成本 | 打开时 1 次 stat；**每条事件 1 次 stat**（不是每个目录每轮），可忽略 |
| 风险 | 目录被 `mv` 后，那个 watcher 会**静默丢弃事件**直到下一轮 `syncWatchTargets` 关掉它 —— 这段窗口（≤1 个 tick，默认 10s）里该目录的事件不被处理，但 `_tick` 的快照推断是兜底（且 1.6.5 的 `_selfCleaned` 已覆盖自清理） |
| 回滚 | 独立 hunk，一行 return 即可回退 |

### 方案 D：`syncWatchTargets` 每轮校验所有 watcher 的 inode（关掉重开）

| 维度 | 评价 |
| --- | --- |
| 效果 | 更彻底：陈旧 watcher 在下一次 tick 就被替换成正确的（旧名字消失、新名字盯新 inode） |
| 成本 | **每个被监听目录每轮 1 次 stat**：745 目录 × 每 10s ≈ 74 stat/s（本地 FS，约 0.5–1 ms/次 → 每轮 0.4–0.7s CPU）。对 745 目录的库是可接受的，但比 C 贵 3 个数量级 |
| 风险 | 需要小心"路径不存在了"的处理（该关就关） |

### 方案 E（补充，2 行）：把一次性标记改成"可重入"

```js
// _consumeSelfUnlink：命中后不立即 delete，而是保留到 TTL 自然过期
// （或在 delete 前记录 lastHit，允许同路径在 1s 内被消费多次）
```

| 维度 | 评价 |
| --- | --- |
| 效果 | 直接解决"双 watcher 必然漏一个"的问题 |
| 风险 | 豁免窗口从"一次性"变成"15s 内一直生效"——这本身是**更强**的豁免，会挡住"用户在同一秒内删了同名文件"的极端场景（概率极低，但方向上是放宽保护） |
| 结论 | 可与 C 组合（C 解决路径错误，E 解决重复事件），但**单用 E 不够**（路径还是错的） |

### 推荐

**C（事件级 inode 校验，4 行）+ E（标记可重入，2 行）**，分两个 hunk 便于独立回滚；**不做 A、不做 B**。D 可作为后续优化（如果发现"改名后 10 秒窗口"仍有实际问题）。

验收（单测可覆盖，不需要 NAS）：

1. 造一个目录 + watcher，`mv dir dir.bak && mkdir dir`，再删 `dir.bak/x.strm` → 断言**没有** `_handleSettledPath` 被调用（事件被丢弃）、`_selfUnlinks`/`intents` 无新增；
2. 同名双事件（模拟两个 watcher）→ 断言两次 `_handleSettledPath` 都被豁免（E 生效）；
3. 用户正常删除（无 mv）→ 断言仍然落 `watch` 意图（**不能因为修这个把 E1 主链路弄哑**）。

---

## 6. 优先级

**建议放在 P0（已随 1.6.6 上线）之后、P1/P2 之前 —— 即"下一个代码窗口的第一项"。**

| 项 | 触发条件 | 后果 | 可逆性 |
| --- | --- | --- | --- |
| P0 空 cid 落根 | 上游传空 cid | 在用户云端根建垃圾目录 | 可删（已发生） |
| **缺陷 13（本文）** | **输出目录被改名/搬迁 + 之后删过文件 + records 还有旧路径** | **可能替用户删云端媒体** | 回收站可恢复，但属"误删" |
| P1 解密失败双加密 | 密钥漂移（换数据目录/secret 丢） | 不可逆损坏 + token 清空 | **不可逆** |
| P2 孤儿 records | 删映射 + 文件不在 | 堵死重建 + intents 无界增长 | 手工可清 |

理由：**它是唯一"会导致误删用户云端数据"的未修项**（P0 已修掉"写脏根目录"那条）。它比 P2 严重——P2 只是阻断重建、可手工清；也比 P1 常见——P1 要先有密钥漂移。虽然触发面窄（改名/搬迁 + 删除），但**修起来只要 6 行**，性价比高。

> 如果排期紧张，最低限度也应把**方案 C 的 inode 校验**先上（4 行、零行为变化、挡住误删）；E 可以晚一轮。

---

## 7. 附：本次现场的两条只读核对

```bash
DATA_DIR=/vol1/@appdata/p115assistant

# ① 那条 unresolved 到底走的哪条分支（source=watch-unresolved 且 last_error=no_local_record）
jq -r '.entries | to_entries[] | select(.value.state=="unresolved")
       | [.key, .value.source, .value.last_error] | @tsv' "$DATA_DIR/strm_delete_intents.json"

# ② 该路径在 records / snapshot 里是否真的都没有（复现"no_local_record"的判断依据）
jq -r --arg p "/vol1/1000/媒体库/_iso_p9/p9sub/deepB/p9-b.strm" \
  '[to_entries[]|select(.value.path==$p)]|length' "$DATA_DIR/p115assistant_strm_records.json"
jq -r --arg p "/vol1/1000/媒体库/_iso_p9/p9sub/deepB/p9-b.strm" \
  'has($p)' "$DATA_DIR/strm_watch_snapshot.json"
#   期望：0 与 false —— 正好解释为什么是 no_local_record 而不是 missing_coords

# ③ 当时 watcher 都挂在哪些路径上（判定 stale watcher 是否共存）
jq -r '.data.watching[].dir' "$DATA_DIR"/../evidence/st-p9-*.json 2>/dev/null | sort -u | grep deep
```

---

## 8. 一句话总结

`noteSelfUnlink` 登记的是**磁盘真实路径**（带 `.old/`），事件却是用**watcher 打开时的旧路径字符串**拼出来的（不带 `.old`）——`fs.watch` 跟 inode 走、路径不跟；再加上 `_consumeSelfUnlink` **一次性**消费，而 `mv dir dir.old && mkdir dir` 会让同一个 inode 上同时挂两个 watcher，**一次删除两个事件、必漏一个**。本次漏的那个因为 `confirm` 已清 records 只落了 `unresolved`；**若记录还在，同一条路径会直接 armed 墓碑并删掉云端媒体**。修法是"事件级 inode 校验（4 行）+ 标记可重入（2 行）"，不按 `.old` 名字排除、也不静默 `no_local_record`；优先级排在 P0 之后、P1/P2 之前。
