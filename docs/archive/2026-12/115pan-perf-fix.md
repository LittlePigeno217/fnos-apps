# 115 网盘助手 1.6.4 · 全量同步性能修复（两处代码 + 一处明确不动）

> 基线：线上 1.6.3（`fnos/app/server/server.js` 5880 行 / 261 KB）
> 改动文件：**只有 `fnos/app/server/server.js`**，3 个 hunk，`+24 / −3` 行。
> `client.js`、`limiter.js`、`main.js`、UI、配置项、账本格式：**一个字节都没动**。
> 状态：源码已改在工作区，**未部署、未碰 NAS**。部署由运维执行。
> 补丁：`generated/115pan-perf-fix.patch`（`patch -p1` 正向，`patch -R -p1` 回退，两个方向都已验证）

---

## 0. 先回答被点名的问题：Map 预建可行吗？

**可行，但不是这次该用的形状；而且按「base 精确匹配」建 Map 会引入真实回归。** 三条理由，都有代码依据：

1. **固定名刮削件本来就不属于任何媒体 base。** `isScrapeSidecar()`（`server.js:131-146`）对 `FIXED_SCRAPE_NAMES`（`poster.jpg` / `fanart.jpg` / `backdrop.jpg` / `folder.jpg` / `season*` / `movie.nfo` / `tvshow.nfo`）**无条件返回 true，与 base 无关**。所以：
   - 若建 `base → 侧车[]` 时沿用 `isScrapeSidecar` 判定，这些固定名件会被挂到**同目录每一个 base** 上 → 内层长度一点没变，`O(n·m)` 还是 `O(n·m)`，等于没改；
   - 若为了压复杂度改成「只有 base 完全相等才算匹配」，那 `poster.jpg` / `movie.nfo` **永远匹配不上任何 base** → 封面/简介再也下不下来。这不是性能优化，是功能回退。
2. **这里真正的不变量不是"名字匹配"，是"落盘路径"。** 刮削件的目标路径是 `path.join(outDir, sidecar.name)`，而 `outDir = path.dirname(target.outputPath)`。同一个云端目录 `D` 下所有媒体文件，`.strm` 落盘目录**完全相同**（`outputPath = join(targetDir, sanitize(目录部分), strmName)`，dirname 只由目录部分决定；`a.mp4` / `a.mkv` 冲突改成 `a.mp4.strm` 时也还在同一个目录）。也就是说：**`(目录, 侧车名)` 唯一确定一个落盘路径，与它被哪个媒体文件触发无关**。
3. 所以正确的结构是 `Set<目录 + 侧车>` 去重（每轮同步内、每个 `(目录, 侧车)` 只处理一次），而不是 `Map<base → 侧车[]>` 查表。前者把 `Σ_d (n_d × m_d)` 降到 `Σ_d m_d`，减掉的是**纯重复**；后者对固定名件无效，对同名件才有用，而按本次实测，主力恰恰是固定名件。

**侧车集合在循环中会变吗？不会。** `sidecarMap` 在写循环之前就完成构建和过滤（`server.js:4602-4704`），写循环里只读不写；循环里唯一会变的是**磁盘上的本地文件**（第一次下载成功后，后续再 stat 就变成"已一致"）。我的实现正是利用这一点：去重记账放在"要不要尝试"这一层，而本地文件是否已存在仍由 `_copySidecarFile` 里的 `statSync` 现判，所以即便侧车集合将来变成流式（边扫边写），语义也不会变——只要 `(目录, 侧车)` 的落盘路径仍然唯一，去重就是安全的。

---

## 1. 改动一：刮削侧车去重（`server.js:4838-4880` 写循环）

### 改前（1.6.3）

```js
            const base = path.basename(relOut).replace(/\.strm$/i, "").toLowerCase();
            for (const sidecar of sidecars) {
              if (sidecar.kind === "subtitle") {
                if (path.basename(sidecar.name).replace(/\.[^.]+$/, "").toLowerCase() !== base) continue;
                counts.subtitles_skipped += await this._copySidecarFile(client, sidecar, path.dirname(target.outputPath), counts, "字幕");
              } else {
                counts.scrapes_skipped += await this._copySidecarFile(client, sidecar, path.dirname(target.outputPath), counts, "刮削");
              }
            }
```

**每个媒体文件 × 同目录每一个刮削件**都走一次 `_copySidecarFile`：`path.join` + `statSync` + 计数。字幕分支有 base 过滤（不会重复），刮削分支**没有任何过滤**。

### 改后（1.6.4）

```js
    // 循环外，一次同步内有效
    const sidecarScrapeDone = new Set();
    const sidecarFailed = new Set();
```

```js
            const base = path.basename(relOut).replace(/\.strm$/i, "").toLowerCase();
            const outDir = path.dirname(target.outputPath);
            for (const sidecar of sidecars) {
              if (sidecar.kind === "subtitle") {
                if (path.basename(sidecar.name).replace(/\.[^.]+$/, "").toLowerCase() !== base) continue;
                counts.subtitles_skipped += await this._copySidecarFile(client, sidecar, outDir, counts, "字幕", sidecarFailed);
              } else {
                // 同一目录下所有媒体文件的 outDir 相同，刮削件的落盘路径也相同 → 每轮只处理一次。
                // 判据不影响"哪些文件会被复制"：原来命中过的，改完仍由该目录的第一个媒体文件复制。
                const scrapeKey = `${dirKey}\u0000${sidecar.pickcode || sidecar.name}`;
                if (sidecarScrapeDone.has(scrapeKey)) continue;
                sidecarScrapeDone.add(scrapeKey);
                counts.scrapes_skipped += await this._copySidecarFile(client, sidecar, outDir, counts, "刮削", sidecarFailed);
              }
            }
```

（顺带把 `path.dirname(target.outputPath)` 提成 `outDir` 常量：循环里原本每轮都算一次，纯常量提取，不改变任何行为。）

### 为什么"原来能匹配到的，改完还匹配得到"

逐条对拍，不靠直觉：

| 情形 | 1.6.3 行为 | 1.6.4 行为 | 一致？ |
| --- | --- | --- | --- |
| 目录 D 的刮削件 S，本地缺失 | 第一个处理 D 的媒体文件下载它（`scrapes+1`），其余媒体文件 stat 到已存在 → `scrapes_skipped+(n−1)` | 第一个处理 D 的媒体文件下载它（`scrapes+1`），其余不再尝试 | ✅ 落盘结果相同 |
| 目录 D 的刮削件 S，本地已一致 | 每次尝试都返回 1，`scrapes_skipped+n` | 第一次返回 1（`+1`），其余不尝试 | ✅ 落盘结果相同 |
| 目录 D 的刮削件 S，下载失败 | 每个媒体文件都重试一次 → 失败 `n` 次、占 `n` 个 `download_link` 的 1 QPS 名额 | 第一次失败后登记负缓存 → 只失败 1 次 | ⚠️ 见下（计数口径说明） |
| 目录 D 有侧车、但 D 里**所有** `.strm` 都被删除意图拦住（`_projectionBlocked` → `continue`） | 侧车一个都不下载（侧车代码在 `continue` 之后） | 同样一个都不下载（去重记账发生在侧车代码内部，只有真跑到才记账） | ✅ |
| 目录 D 有侧车、D 里第一个媒体文件被拦住、第二个没被拦 | 由第二个媒体文件触发侧车下载 | 由第二个媒体文件触发（第一个还没记账就 `continue` 了） | ✅ |
| 不同目录 D1、D2 的侧车同名 | 各自下载到各自 outDir | 去重键含 `dirKey`，各处理一次 | ✅ |
| 两个云端目录 sanitize 后落到同一个本地目录（极端） | 各处理一次（可能重复下载同一路径） | 去重键不同，仍各处理一次 | ✅ 不比原来差 |
| 字幕（`kind==="subtitle"`） | 按 base 过滤，逐媒体匹配 | **完全没改** | ✅ |
| 某目录一个媒体文件都没有 | 侧车不会被收集（`sidecarMap` 只在有媒体命中时才保留刮削件，`server.js:4697-4704`） | 同上，写循环也不会进入 | ✅ |

**唯一真的变化是"计数口径"，不是"落盘集合"**：

- `scrapes`（新下载数）：**不变**（一个侧车该下载还是下载一次）。
- `scrapes_skipped`（因本地已一致而跳过）：从 `Σ(n_d − 1)·m_d` 降到 `Σ 1·m_d`。这是本次修复要消灭的空转量，**数字会大幅下降（正是验收信号）**。
- `scrapes_errors`（下载失败）：从"每媒体文件一次"降到"每目录每侧车一次"。没有吞错——`_copySidecarFile` 的 catch 分支一行未改，只是不再对同一次失败重复记账。

> 报告里要写一句：`scrapes_skipped` 前后不可直接比较，它是"每个媒体文件各数一遍"的口径变成了"每个侧车数一遍"。**换成同一口径后（除以同目录媒体数）才可比。**

---

## 2. 改动二：单次同步内的失败负缓存（`server.js:5005-5040` `_copySidecarFile`）

```diff
-  async _copySidecarFile(client, sidecar, outDir, counts, label) {
+  async _copySidecarFile(client, sidecar, outDir, counts, label, failed) {
+    const failKey = `${sidecar.pickcode || ""}\u0000${sidecar.size || 0}`;
     const outPath = path.join(outDir, sidecar.name);
     let skip = false;
     try {
       const st = fs.statSync(outPath);
       if (st.isFile() && st.size === sidecar.size) skip = true;
     } catch { /* 不存在则下载 */ }
     if (skip) return 1;
+    // 本地已一致 → 照常计「跳过」（上面的分支先返回），不受失败缓存影响；
+    // 只有"这次同步已经下载失败过"才跳过重试，避免占住 download_link 的 1 QPS。
+    if (failed && failed.has(failKey)) return 0;
     try {
       await client.downloadFile(sidecar.pickcode, outPath, true, sidecar.size);
       ...
     } catch (err) {
+      if (failed) failed.add(failKey);
       if (sidecar.kind === "subtitle") counts.subtitles_errors += 1;
       else counts.scrapes_errors += 1;
```

### 为什么作用域放在这里，而不是 `client.js`

- **`downloadFile()` 全仓只有一个调用点**：`server.js:5014`（就是 `_copySidecarFile`）。把缓存做进 `client.js` 只会多一份"实例级状态 + 需要人记得清理"的负担，而它的唯一使用者正是这个同步循环。
- 放 `client.js` 的真实风险正是你点出的那个：`client.js` 的实例是**长生命周期**的（进程级），一旦忘了清或清理路径被提前 return 绕过，就变成跨会话永久缓存 —— "真修好了再也不重试"，最难查。
- 现在 Set 的持有者是 `_runStrmMapping()`（`server.js:4586`）的**局部变量**：函数返回（跑完／抛错／被取消 `_strmCancelled` 提前 return）→ Set 随栈释放，下一轮同步必然是一个新的空 Set。**结构上不可能跨会话。**
- 作用域比"单次同步"还窄一格：一个同步作业里多个映射时，**每个映射一个 Set**。映射 A 里失败的侧车，在映射 B 里会再试一次（它们的目标目录不同，本来就该各试一次）。

### 键的选择

`pickcode + NUL + size`，不用路径：

- 路径会变（映射改输出目录、目录改名、sanitize 规则变），路径相同也不代表同一个云端文件；
- 只用 `pickcode` 不够：115 同名替换后 pickcode 一定变，但**同名不同内容的"再次刮削"在极端情况下仍可能复用 pickcode 语义**，加上 `size` 是零成本的二次保险；
- 不用 `path` 做键，避免"本地文件被手工替换/尺寸变了"被误判成"同一个失败"。

### `errors` 口径

- catch 分支逻辑**一字未改**，`scrapes_errors` / `subtitles_errors` 仍是"每失败一次 +1"；
- 变了的是"失败次数"本身：同一次失败不再被同一目录里的其它媒体文件重复触发；
- 命中负缓存时**返回 0 且不计数**——因为这次没有发起下载，既不冒充成功、也不虚增错误。这一点在自测里做了断言（见 §6 Part A）。

---

## 3. 改动三：`download_link` 的 1 QPS —— **不动**

**结论：保持 `limiter.js:40-58` 原样（三个 profile 都是 `download_link_qps: 1`）。** 理由按重要性排：

1. **它不是本次 78 分钟的主成分，动它收益小、风险大。** 稳态全量同步里，侧车绝大多数"本地已一致"，走的是 `statSync` 早返回，**根本不发 `download_link` 请求**。1 QPS 只在"确实要新下载"时才生效。
2. **`download_link` 是最容易触发风控的端点。** 三个 preset 全部把它钉在 1，是产品侧的明确决定；失败的代价是 `U115AccessLimitError` → 整个任务中止（`client.js:1623-1656` 里 429 直接抛 `U115AccessLimitError`），而不是"慢一点"。
3. **本次修复已经把"不该发请求"的那部分彻底删掉了**：原来一个下载失败的侧车，会被同目录每个媒体文件各重试一次（实测口径下同目录媒体数可达 200 量级），也就是**一次失败消耗 200 个 1 QPS 名额**。修完之后是 1 个。这才是 1 QPS 场景下的真凶，而不是 QPS 数值本身。
4. 如果将来确认"首轮回填"太慢，正确的杠杆是**离线/分批回填**（每次同步只补 K 个侧车），不是抬 QPS。

---

## 4. 复杂度与预期耗时

### 4.1 复杂度

| 项 | 1.6.3 | 1.6.4 |
| --- | --- | --- |
| 刮削侧车尝试次数 | `Σ_d (n_d × m_d)`（n=目录内媒体数，m=目录内侧车数） | `Σ_d m_d` |
| 单位操作 | `path.join` + `statSync` + 可能 1 次 `download_link`(1 QPS) + 下载 | 同左，但不再重复 |
| 字幕尝试次数 | `Σ_d (n_d × m_d)`（内层有 base 过滤，过滤是纯字符串比较） | **不变**（本来就只对同名件发 I/O） |
| 失败侧车的重试次数 | `n_d`（每媒体一次） | 1 |

注意：**字幕分支没变**，它本来就有 base 过滤，内层只是空转比较字符串，不产生 I/O；没必要为它再加结构（也能减少 diff 面积）。

### 4.2 用实测数字算

实测锚点（16 分钟窗口）：`2012` 个 `.strm` 目标、`392` 个侧车真下载、`79811` 次侧车跳过。反推：

- 每目标侧车尝试数 = `79811 / 2012 ≈ 39.7`
- 跳过 : 下载 = `79811 / 392 ≈ 204` ⇒ 该窗口内**同目录媒体数 ≈ 205**（跳过次数 = `(n−1)×m`，下载次数 = `m`）
- 交叉校验：10 个目录 × 205 媒体 × 39.7 侧车 ≈ `81 000` 次 ≈ 79811 ✓（三个数自洽）
- 每侧车尝试耗时：窗口 960 s，其中真下载 ≈ `392 × 1.2 s ≈ 470 s`（1 QPS 名额 + 传输），余 `490 s / 79811 ≈ 6.1 ms/次`（NAS 上 `statSync` 的实测级开销）

**结论：在那个窗口里，侧车空转约占一半时间，1 QPS 下载约占一半。**

### 4.3 改后耗时模型

```
T ≈ T_scan + T_write + T_cleanup
T_scan    ≈ 745 目录 ÷ 4 QPS ≈ 186 s（≈3.1 min，本补丁不影响，是固定成本）
T_write   ≈ 9819 × 本机 fs 开销 + Σ m_d × 6.1 ms + M × 1.2 s
T_cleanup ≈ 9819 次本地 stat ≈ 1 min
M = 本轮真正缺失、需要下载的侧车数（唯一压不下来的项）
```

**关键结论：能不能进 10 分钟，取决于 `M`。**

| M（本轮缺失侧车数） | 下载地板 `M×1.2s` | 预期总耗时 | 能不能 <10 min |
| --- | --- | --- | --- |
| 0 | 0 | **≈ 6–7 min** | ✅ |
| 150 | 3 min | ≈ 9–10 min | ✅（临界） |
| 500 | 10 min | ≈ 16 min | ❌ |
| 1900（按 16 分钟窗口线性外推） | 38 min | ≈ 45 min | ❌ |

也就是说：**"78 分钟 → 10 分钟以内"在稳态（`M` 很小）成立；如果每轮都在真下载上千个侧车，那 1 QPS 是硬地板，任何算法改动都到不了 10 分钟。**

而"每轮都在真下载上千个侧车"本身就是**另一个 bug**（下载失败/尺寸不符导致每轮重下），不是性能问题。部署后第一件事就是看 `M`（= job 结果里的 `scrapes`）：

- `scrapes` 每轮都在几百以上且不下降 → 侧车落地逻辑有缺陷，另开单子查（`downloadFile` 的 `expectedSize` 校验 vs 115 实际返回大小）；
- `scrapes` 首轮几百、之后接近 0 → 一次性回填，正常，本次修复已经把它的**重试放大**消掉了。

---

## 5. 回退方式

改动只在一个文件的三个 hunk，且**不涉及配置、账本、数据格式**，所以回退是"换回文件 + 重启"：

```bash
# 方式 A：反向打补丁（推荐，最小）
cd <app 根目录>            # 与 fnos/ 同级
patch -R -p1 < generated/115pan-perf-fix.patch
node --check fnos/app/server/server.js && echo ROLLBACK-OK

# 方式 B：整文件还原
# 用部署时留的备份（见下）覆盖 fnos/app/server/server.js
```

指纹（本次交付的两侧，可直接比对）：

| 文件 | sha256 |
| --- | --- |
| 1.6.3 原始 `server.js`（回退目标） | `801d29f8127fe90aa346ed11561f9b39276f7ebfd03f2e3ef8eeb42f0ef35cd4` |
| 已打补丁的 `server.js` | `79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad` |

回退判定：`sha256sum` 与左列一致即回到 1.6.3 行为。补丁正反向都已用 `patch --dry-run` 与"正向重放后 `cmp` 逐字节一致"验证过。

> **基线自证**：`runtime-manifest.json` 里 `server/server.js` 记录的 sha256 正是 `801d29f8…`、size `261381` ——与我用于反向重建的 1.6.3 原件**逐字节一致**。也就是说这份补丁的基线就是线上那份文件，`patch` 不会因行号漂移失败。

> 部署前请运维先 `cp -a fnos/app/server/server.js server.js.bak-1.6.3` 留档——这是回退最快的路径。

### 5.1 部署前必须处理的一件事（否则补丁可能被自动更新覆盖）

打上补丁后 `server.js` 的 sha256 与 `runtime-manifest.json`（1.6.3 清单）不再一致。应用内的「检查功能更新」是**按清单哈希判差异**的（`hotfix.js:146-165`）：

```json
"server/server.js": { "sha256": "79773127e2dca28e50cb84430c7780f83b8ee8b6cc017bebd5c0eb1099e2a1ad",
                      "size": 263240 }
```

所以二选一，别两个都不做：

- **A（推荐，走发版）**：打包时把 `runtime-manifest.json` 的 `server/server.js` 换成上面的值与 `VERSION` 一起升版（1.6.4），清单与文件自洽；
- **B（内网灰度）**：本机拉不到 GitHub raw 时无风险（`install-hotfix.sh` 头部注释已说明这种场景），但请**临时关掉应用内自动更新检查**，避免有人点「立即更新」把 1.6.3 拉回来覆盖补丁。

本次交付**故意没有**改 `runtime-manifest.json` 和 `VERSION`：一是保持"只改一个源文件"的可审阅性，二是清单属于发版产物、应由打包步骤生成（值已给出，改成机械操作）。

---

## 6. 自检结果

### 6.1 语法

```
$ node --check fnos/app/server/server.js  → OK
$ node --check fnos/app/server/client.js  → OK（未改动，一并校验）
$ node --check fnos/app/server/limiter.js → OK（未改动，一并校验）
```

> 项目**没有** `--check` / `--selftest` 版本自检入口（`main.js` 无该分支，`server/package.json` 也没有 `scripts`，只有 `node:test` 用例），所以按"`node --check` + 现有 `node:test` 套件 + 本次专项自测"三件套做。Node 版本要求 ≥24（`package.json engines`），本机 v22 只用于静态检查与单元测试，真机由运维按 1.6.3 现有运行环境执行。

### 6.2 专项自测（`generated/115pan-perf-selftest.cjs`，可重复执行）

直接 `require` 真实的 `Server.prototype._copySidecarFile` 跑，不是复制一份逻辑：

- **Part A（负缓存）**：首次失败 → 返回 0、`scrapes_errors=1`；同一 `pickcode+size` 后续 2 次 → **不再调用 `downloadFile`**、errors 仍为 1、返回值不冒充成功；换新 Set（模拟下一轮同步）→ 会重试；`pickcode` 变化 → 会重试并成功；本地 size 一致 → 返回 1 计入跳过且不受缓存影响；不传 `failed`（老调用方式）→ 行为与 1.6.3 完全一致。
- **Part B（去重等价性，差分测试）**：同一份合成目录（3 个媒体 + 1 个同名刮削 + 1 个固定名刮削 + 2 个同名字幕 + 1 个孤儿字幕），分别用 1.6.3 循环和 1.6.4 循环跑两遍到两个独立目录，断言：
  - 落盘文件集合一致、每个文件**字节内容一致**；
  - `scrapes` 一致、`subtitles` 一致、`subtitles_skipped` 一致、`errors` 都是 0；
  - `scrapes_skipped`：旧 `4` → 新 `0`（3 媒体 × 2 刮削件，重复的 4 次全消）；
  - 孤儿字幕 `zzz.srt` 两版都不复制（说明没有顺手放宽匹配）。

```
全部通过 ✅（Part A 16 项断言 / Part B 15 项断言）
```

### 6.3 现有回归套件

| 用例 | pass | fail |
| --- | --- | --- |
| config-whitelist | 5 | 0 |
| d13-e1-e2 | 10 | 0 |
| delete-intent | 18 | **1** |
| resolve-failure-visibility | 6 | 0 |
| shadow-integration | 5 | 0 |
| shadow-unit | 19 | 0 |
| state-machine | 9 | 0 |

唯一失败的 `T6 _processTombstone`（`guard_blocked` vs `deleted`）**是改动前就存在的**：把 `server.js` 换回 1.6.3 原件跑同一用例，结果同样是 `18 pass / 1 fail`。它来自 1.6.3 的根目录守卫（`_rootIdentities`），与本次侧车改动无交集。

---

## 7. 部署后：看哪几个数就能证明修复生效

按这个顺序看，一次完整同步就能定性：

1. **`strm_job` 的最终计数**（`get strm_job` → `.data.job`）
   - `scrapes_skipped`：**必须大幅下降**。同一库同一状态下，改前与改后的比值应接近"同目录媒体数"（实测口径下 200 量级）；
   - `scrapes`：**应与改前持平**（该下载的还是下载一次）；
   - `scrapes_errors`：**应持平或下降**（不允许上升——上升说明不是并发/重试问题就是新引入的问题，立即停）；
   - `errors` / `added` / `updated` / `removed`：**必须与改前同状态同基线持平**（这几个是本补丁的"不该动"清单）。
2. **日志汇总行**（`server.js:4534`）：`刮削 <下载>/<跳过>/<失败>` 的第二个数应该塌下来；`STRM 同步完成：新增 X，更新 Y，删除 Z，跳过 W` 里的 `删除 Z` 不应变化。
3. **耗时**：`STRM 同步完成` 的时间戳差。判据用**同一 `M` 可比的两轮**：改后第一轮（含回填）与改后第二轮（稳态）分别记录；**稳态轮才是"78 → ?"的对照量**。
4. **负缓存生效证据**：如果某目录有坏侧车，改前日志里 `[STRM] 刮削下载失败 xxx.jpg` 会**每媒体文件重复一次**（同一条刷几百遍），改后同一轮只出现一次。
5. **取消/中断**：跑一半 `post strm_cancel '{}'`，确认进程无残留、下一轮从头正常（Set 是局部变量，无需清理）。

**判红条件**（出现即回退）：`scrapes_errors` 上升、`errors` 上升、封面/简介文件数量下降、或同步耗时**变长**。

---

## 8. 这次明确没做的事（遵守红线）

- 没改 `client.js`（负缓存放在唯一的调用点上，理由见 §2）；
- 没改 `limiter.js`（QPS 保持 1，理由见 §3）；
- 没动字幕分支的任何一行；
- 没改 `strm_incremental` / 扫描逻辑 / `walkRemove` / 账本格式 / 配置项 / UI；
- 没有新增日志文案、没有重命名、没有格式化整文件（diff 只有 3 个 hunk）；
- 没有改 `VERSION`（`1.6.3` 保留，是否 bump 由发版流程决定）；
- **没有部署、没有连 NAS、没有碰线上文件。**
