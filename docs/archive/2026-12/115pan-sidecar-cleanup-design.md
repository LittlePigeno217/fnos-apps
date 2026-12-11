# 删除媒体时连带清理之侧车 —— 设计（1.6.9 候选）

> **结论先说**：
> 1. 可以做，但**必须按"归属"而不是按"文件名顺眼"来删**：只删**这一个媒体专属**的侧车；目录级固定名件（`poster.jpg`/`fanart.jpg`/`movie.nfo`/`season*`）**一律不碰**。
> 2. 你说的两条边界我同意，但要**再加一条你没想到的护栏**：**同一 base 还有存活媒体时，base 级侧车也不能删**（`a.mp4` 与 `a.mkv` 同 base 是现实存在的，见 §4.2）。
> 3. 默认**关**、加开关 `strm_cleanup_sidecars=false`；空目录**默认不删**；侧车**不进安全阀统计**。
> 4. 有一处**必须先纠正的前提**：当前清理**并不会**连带删侧车（只 `unlink` `.strm`），所以这不是"改行为"，是**新增能力**。
>
> 本文只做设计：**没改代码、没碰 NAS**。

---

## 1. 磁盘上的真实命名（所有规则都从这里长出来）

### 1.1 `.strm` 有两种形态

| 场景 | 生成的 `.strm` 名 | 代码 |
| --- | --- | --- |
| 常规 | `影片.mkv` → **`影片.strm`**（去掉媒体扩展名） | `strmOutName(sanRel, false)`：`sanRel.replace(/\.[^.]+$/, "") + ".strm"` |
| 同 base 多扩展（冲突）/`.iso` | `影片.mkv` → **`影片.mkv.strm`**（保留媒体扩展名） | `strmOutName(sanRel, true)`；`baseCount > 1` 或 `endsWith(".iso")` |

→ **"双扩展名"是真实存在的形态**，任何按文件名反推 base 的逻辑都必须处理它。

### 1.2 侧车是"云端叫什么，本地就叫什么"

`_copySidecarFile(client, sidecar, outDir, ...)` 落盘路径 = `path.join(outDir, sidecar.name)`，而 `sidecar.name` 直接来自云端列表。
所以对云端媒体 `影片.mkv`，本地同目录可能出现这些**真实文件名**：

```
影片.strm                 ← 投影
影片.nfo                  ← 同名刮削（base = 影片）
影片.jpg                  ← 同名刮削
影片-poster.jpg           ← 成人库后缀刮削（base = 影片-poster）
影片.srt                  ← 同名字幕
影片.mkv.strm             ← 冲突/iso 形态的投影
poster.jpg / fanart.jpg   ← 目录级固定名（base = poster / fanart，与媒体无关）
movie.nfo / tvshow.nfo    ← 目录级固定名
season01-poster.jpg       ← 剧集级固定名
```

### 1.3 当前清理只删 `.strm`（**这是前提，不是现状**）

`walkRemove` 只对 `endsWith(".strm")` 的文件 `unlinkSync`（`server.js:5088` / `5153`）；全仓另一处 `unlinkSync` 是上传路径的 `upload_delete_source`（`3900`）。
→ **侧车现在是纯残留**。所以本设计是**新增能力**，不是"把已有行为改口径"。

---

## 2. 精确范围：三类文件，只有前两类可删

沿用代码里现成的两组常量：`SUBTITLE_EXT` / `FIXED_SCRAPE_NAMES` / `SCRAPE_SUFFIXES` / `isScrapeSidecar()`。

| 类 | 例子 | 归属 | 可否随媒体删除 | 依据 |
| --- | --- | --- | --- | --- |
| **A. 同名侧车** | `影片.nfo`、`影片.jpg`、`影片.png`、`影片.webp`、`影片.srt/.ass/.ssa/.sup/.vtt` | **专属该媒体**（base 相同） | ✅ 可删（仍受 §4 护栏） | `SUBTITLE_EXT`；`isScrapeSidecar` 的「base === mediaBase」分支 |
| **B. 带媒体名的后缀刮削** | `影片-poster.jpg`、`影片-fanart.png`、`影片-thumb.jpg`、`-backdrop/-landscape/-cover/-banner/-boxart` | **专属该媒体**（成人库命名） | ✅ 可删（仍受 §4 护栏） | `SCRAPE_SUFFIXES`；`isScrapeSidecar` 的「base 以 `mediaBase-` 开头」分支 |
| **C. 目录级/剧集级固定名** | `poster.jpg/png`、`fanart.jpg/png`、`backdrop.jpg/png`、`folder.jpg/png`、`season*.jpg/png`、`season*-poster/fanart.jpg/png`、`movie.nfo`、`tvshow.nfo` | **整个目录共用** | ❌ **绝不删** | `FIXED_SCRAPE_NAMES` |

> **补一条你没提到的、但必须纳入的**：B 类（`影片-poster.jpg`）**是 per-media 的**，不带它我们会把成人库的残留全留下（而这个库恰好是最大的一批）。反过来它如果留在原地，也没有任何其他媒体会用它——所以"随媒体删"是正确语义。

### 2.1 扩展名白名单（**只删 app 管得着的**）

| 类 | 允许的后缀 | 说明 |
| --- | --- | --- |
| A / B 的字幕 | `.srt` `.ass` `.ssa` `.sup` `.vtt` | `SUBTITLE_EXT` |
| A / B 的刮削 | `.nfo` `.jpg` `.png` `.webp` | `isScrapeSidecar` 的白名单 |
| **不删** | `.jpeg`、`.bmp`、`.gif`、`.txt`、`.torrent`、其它 | 应用从不下载/管理它们；删了就是替用户丢文件 |

> ⚠️ 顺带记一个**现存不一致**（不在本设计范围）：`upload_sidecar_extensions` 里有 `.jpeg`，但 `isScrapeSidecar()` 的白名单里没有 → 云端 `.jpeg` 侧车**永远不会被下载**。要不要修是另一个问题。

### 2.2 固定名优先（一个边角必须写死）

如果媒体本身就叫 `poster.mp4`，那么 `poster.jpg` **既是"同名侧车"又是"固定名"**。
规则：**固定名永远赢** → `poster.jpg` 不删。
理由：删了它，同目录其它影片的封面一起没了；而留着的代价只是"一个 200KB 的残留"。

---

## 3. 匹配规则：从 `.strm` 反推 base（**双扩展名是坑**）

### 3.1 base 怎么算

```
① 优先查账本：records[<strm 绝对路径>].name  →  例 "影片.mkv" → base = "影片"（去最后一个扩展名，lower）
② 账本没有（孤儿/别的映射）：从文件名反推
     去尾 .strm            → "影片.mkv" / "影片"
     若余下部分仍以「已知媒体扩展名」结尾（upload_media_extensions）→ 再去一层
     → base = "影片"
③ 都推不出来（例如 "影片.mp4.strm" 但媒体扩展名不在白名单）→ base = 去 .strm 后的原样（"影片.mp4"）
     ⚠️ 这种情况**只允许按"完整名"匹配**（见 3.2 ③），不做 base 级删除
```

> 为什么②要"再去一层"：冲突/iso 形态的 `.strm` 是 `影片.mkv.strm`，直接去掉 `.strm` 得到 `影片.mkv`，此时再删 `影片.mkv.nfo`（如果存在）没问题，但**真正的同名侧车是 `影片.nfo`** —— 必须把媒体扩展名也剥掉才能命中。

### 3.2 三类候选文件（在同一目录里找）

| 匹配式 | 例子 | 安全性 |
| --- | --- | --- |
| ① `base + "." + sideExt` | `影片.nfo`、`影片.srt` | 高（但受 §4.2 "同 base 有存活" 护栏） |
| ② `base + "-" + scrapeSuffix + ".{jpg,png,webp}"` | `影片-poster.jpg` | 高（同上） |
| ③ `fullName + "." + sideExt`（完整媒体文件名做前缀） | `影片.mkv.nfo`、`影片.mp4.srt` | **最高**（这个前缀只会属于这一个媒体，即使同 base 的 `影片.avi` 也抢不走） |

### 3.3 明确**不匹配**的东西

- 任何 `.strm`（避免误删别的投影）；
- 任何固定名（`FIXED_SCRAPE_NAMES`，见 §2.2）；
- 目录、符号链接、非普通文件；
- 白名单外扩展名（§2.1）；
- 不在**本映射 targetDir 内**的路径（防路径穿越：用 `path.resolve` 前缀校验）。

---

## 4. 五条护栏（任何一条不满足就不删）

### 4.1 只在该媒体 `.strm` **确实被删掉**之后才删它的侧车

顺序：**先删侧车 → 再删 `.strm`**。
理由：若反过来（先删 `.strm` 再删侧车），侧车删失败后下一轮**再也找不到这个 base** → 永久残留；而"先侧车"失败时 `.strm` 还在，下一轮会重试。

### 4.2 同一 base 还有存活媒体 → **base 级侧车不删**（这条最关键）

现实里 `影片.mp4` 与 `影片.mkv` 同时存在是常见的（同一部片的不同版本）。它们的 `.strm` 是 `影片.mp4.strm` / `影片.mkv.strm`（双扩展名），**base 同为 `影片`**。
如果只删掉 `影片.mp4`，`影片.nfo`/`影片.srt` 可能仍是 `影片.mkv` 那条投影要用的 → **不能删**。

**判据**：删完本轮候选后，该目录里**仍然存在**的 `.strm`（= `expectedByRel` 里该目录的项 + 目录里非候选的 `.strm`）→ 收集它们的 base → 若候选媒体的 base 在这个集合里，**只允许执行 3.2 ③（完整名匹配）**，①②一律跳过。

### 4.3 侧车必须**不在本轮 `expectedByRel` 里**

`expectedByRel` 只含 `.strm`，所以这条天然成立；写出来是为了防止将来有人把侧车也塞进 expectedByRel 时误删。

### 4.4 不吃 grace：侧车 mtime 落在 `syncStartedAt - 5s` 之内 → 跳过

与 `.strm` 的 5 秒宽限同一口径。避免删到"本轮刚下载的侧车"（例如同目录另一个媒体刚补完侧车，而它们的文件名恰好撞上）。

### 4.5 只删本目录里**归属唯一**的侧车

若同一目录里存在**另一个仍在的媒体**，其 base 与候选 base 相同（§4.2），或存在同名文件被多个媒体共用的情况 —— 一律按"宁可留、不可错删"处理。

---

## 5. 边界 2：整个目录空了怎么办 —— **默认不删**

- **默认行为**：什么都不做，侧车跟着删完后目录可能空着，**留着**。
- 理由（同意你的判断）：云端刚删、同步分批、挂载抖动都可能让"目录空"变成暂时的；而删目录是不可逆的（尤其是媒体库根的相对位置）。
- **永不删**：映射的 `target_dir` 根本身（即使空）。
- 若将来要做，单独一个开关 `strm_cleanup_empty_dirs`（默认 false），并且限制为"该目录里**没有任何**文件（`.strm`、侧车、其它都算）"才删 —— 不在 1.6.9 范围。

---

## 6. 边界 3：**纳入行为、不纳入统计**（同意），外加一条独立告警

| 项 | 决定 |
| --- | --- |
| 行为 | 侧车跟着媒体一起删 |
| 安全阀分子/分母 | **仍然只数媒体 `.strm`**（1.6.8 已是这个口径，且刚加了 A10 测试锁住） |
| V3 的 window | 仍只记媒体候选数（同一口径） |
| 计数 | **新增独立计数** `sidecars_removed` / `sidecars_errors`（只加进 `counts` 与日志，**不进 `STRM_COUNT_KEYS` 的 job 汇总**，避免动前端字段） |

**关于"1 个媒体带 50 个侧车要不要告警"——要，但按"总盘子"而不是单个**：

- 单轮连带删除 **> 50 个侧车** → 一条 WARN（`[STRM] 连带清理侧车 51 个（映射 X）；若这不符合预期，请检查 strm_cleanup_sidecars`）；
- 单个媒体连带 **> 20 个** → 同一条 WARN 里附"最多的一条：`影片.xxx` 带 23 个"；
- **不拦截**（侧车不是阈值口径的一部分，拦它等于把用户上一条要求反着做）。

---

## 7. 边界 4：**加开关，默认关** —— `strm_cleanup_sidecars`

### 7.1 为什么加

- 这是**破坏性**能力，默认开会让老用户升级后"同步一次突然少了一堆 nfo/jpg"；
- 原版也是可选开关（`remove_unless_file`），我们跟随这个语义。

### 7.2 名字与语义（写进 UI/文档的原文）

`strm_cleanup_sidecars`（bool，默认 `false`）：
> **清理失效 .strm 时，连带删除它专属的侧车文件**（同名 `.nfo/.jpg/.png/.webp`、同名字幕 `.srt/.ass/.ssa/.sup/.vtt`、`影片-poster.jpg` 这类带媒体名的刮削件）。
> **不会**删除 `poster.jpg` / `fanart.jpg` / `movie.nfo` / `season01-poster.jpg` 这类**目录级**刮削文件；**不会**删除空目录。

### 7.3 代价（说清楚，别低估）

| 项 | 改动 | 说明 |
| --- | --- | --- |
| `store.js` `DEFAULT_CONFIG` | +1 行 | 默认 `false` |
| `PUBLIC_CONFIG_FIELDS`（`server.js:183` 附近） | +1 行 | 不加以 `get_config` 读不到，UI 无法显示 |
| `EDITABLE_CONFIG_FIELDS`（`server.js:218` 附近） | +1 行 | 不加以 `save_config` 存不进去 |
| UI 勾选框 | **本次不做** | 动 `index.html` 会破坏 `216c221e…` 审计锚点；1.6.9 先用 `post save_config '{"strm_cleanup_sidecars":true}'` 开启 |
| 清理逻辑 | ~70 行 | 见 §8 |
| 测试 | ~80 行 | 见 §9 |

> 也就是：**1.6.9 = 8 个配置项 + 约 150 行**；UI 留到后续单独一版（和用户确认过"不动 index.html"）。

### 7.4 如果你不想再加配置键（备选）

备选：**模块常量默认关 + 无开关**（等于永远不开），或**默认开 + 无开关**（等于替所有用户做决定）。
我**不建议**这两个：前者是死代码，后者是"升级即删文件"。**建议还是加开关**（默认关）。

---

## 8. 实现要点（给实现同学，约 70 行）

### 8.1 位置

在 1.6.8 的 `walkRemove` 重构里，"删除循环"（`for (const candidate of cleanupCandidates)`）内部，**unlink `.strm` 之前**插入：

```
if (config.strm_cleanup_sidecars === true) {
  const removed = this._removeMediaSidecars(candidate, { ... });
}
```

### 8.2 新方法 `_removeMediaSidecars(candidate, ctx)`

输入：`candidate.fullPath`（`.strm` 绝对路径）、`ctx`（`targetDir / expectedByRel / recordsByPath / syncStartedAt / counts / report`）。
步骤：

1. `base`：按 §3.1 三级回退算；
2. 扫同目录（一次 `readdirSync`，不递归）：得到普通文件列表；
3. 收集**存活 base**（§4.2）：该目录里所有 `.strm` 去掉候选自身后，按同一套 base 规则算出集合；
4. 逐个判定（§2/§3/§4 全过才删）：

```
isFixedName(name)                 → 跳过（固定名永远不删）
!isAllowedSidecarExt(ext)         → 跳过（§2.1）
name 是 .strm                     → 跳过
mtime >= syncStartedAt - 5000     → 跳过（§4.4）
匹配 ③(fullName 前缀)             → 可删
匹配 ①/② 且 base 不在存活集合    → 可删
其它                              → 跳过
```

5. 删除：`fs.unlinkSync`；成功 `counts.sidecars_removed += 1`，失败 `counts.sidecars_errors += 1` + `console.warn`，**绝不抛出**（§9 失败语义）；
6. 单轮结束按 §6 的阈值打 WARN。

### 8.3 与安全阀的交互

- **阀门触发（trip）** → 媒体都不删，侧车当然也不删（一行都不进 `_removeMediaSidecars`）；
- **强制放行（force）** → 媒体删、侧车跟着删（同一开关控制）；
- 侧车删除**不参与**阈值计算（分子分母都不含它）。

### 8.4 与反向删除 watcher 的交互

删侧车不涉及 `.strm`，**不会触发** `_handleSettledPath`（它只收 `endsWith(".strm")` 的事件）→ 不需要 `noteSelfUnlink`。**但**：如果侧车文件名恰好以 `.strm` 结尾（不可能，白名单里没有 `.strm`），也已被 §3.3 排除。

### 8.5 与账本的关系

`strm_records` 只记 `.strm`，侧车不在账本里 → **删侧车不需要动账本，也不会产生意图**。这一点要写进代码注释，避免后人以为要"先记账后清理"。

---

## 9. 失败语义（明确回答）

| 情形 | 处理 |
| --- | --- |
| 某个侧车 `unlink` 失败（EACCES/EBUSY） | **不让整条失败**：`sidecars_errors += 1` + WARN（含文件名与 errno），**继续删下一个**，然后**照常删 `.strm`** |
| 为什么照常删 `.strm` | 侧车是"附带清理"，删不掉只是残留（用户可见、可手动清）；而 `.strm` 是失效投影，不删会导致播放器一直看到一个 404 的条目 |
| 目录不可读（`readdirSync` 抛错） | 跳过该媒体的侧车清理（`sidecars_errors += 1` + WARN），`.strm` 照常删 |
| 侧车删除成功但 `.strm` 删除失败 | 下一轮该 `.strm` 仍是候选 → 侧车已没了（幂等：再删一次找不到文件，`ENOENT` 视作成功） |

> `ENOENT` 必须按成功处理（并发/重试常见），否则 `sidecars_errors` 会虚高。

---

## 10. 测试清单（8 条，含你点名的"固定名不被删"）

| # | 用例 | 断言 |
| --- | --- | --- |
| **T1** | 媒体 `影片.mkv` → `.strm` 是 `影片.strm`；同目录有 `影片.nfo`/`影片.srt`/`影片.jpg` | 三个都删；`sidecars_removed=3` |
| **T2** | 同上 + `影片-poster.jpg`/`影片-fanart.png` | 后缀件也删（B 类） |
| **T3** | 同上 + **`poster.jpg`/`fanart.jpg`/`movie.nfo`/`season01-poster.jpg`** | **一个都不删**（固定名优先）← 你点名的 case |
| **T4** | 媒体 `影片.mkv` 被删，但同目录还有 `影片.mp4.strm`（同 base 存活） | `影片.nfo`/`影片.srt` **不删**；`影片.mkv.nfo`（完整名前缀）**删** |
| **T5** | 开关 `strm_cleanup_sidecars=false`（默认） | 侧车一个都不动，与 1.6.8 行为**逐条一致** |
| **T6** | 侧车 `unlink` 失败（用只读目录或 mock） | `.strm` 仍被删、`sidecars_errors=1`、不抛异常 |
| **T7** | 安全阀触发 | 媒体与侧车**都不删** |
| **T8** | 侧车 200 个 + 媒体 20 个（口径回归） | `held.count=20`（侧车不计入阈值）、`sidecars_removed=0`（被拦） |

---

## 11. 风险与回滚

| 风险 | 说明 | 缓解 |
| --- | --- | --- |
| **误删共用侧车** | `a.mp4` 与 `a.mkv` 同 base | §4.2 存活 base 护栏 + T4 |
| **误删固定名** | `poster.jpg` 被当同名件 | §2.2 固定名优先 + T3 |
| **白名单外文件被删** | `.jpeg`/`.txt` | §2.1 白名单 + 默认关 |
| 目录被误删 | 本设计**不删目录** | 无 |
| 回滚 | 开关默认关；关掉即回到 1.6.8 行为 | 关配置即可（不用回滚代码） |

---

## 12. 需要你拍板的三件事

1. **B 类（`影片-poster.jpg`）要不要算"专属侧车"一起删？** 我建议**要**（否则成人库残留清不掉）。如果你认为风险大，可以让它也留在原地，只删 A 类——但那样这个功能的实际收益会掉一大半。
2. **空目录**：确认**默认不删**（我按这个写的），未来要做得单独开关。
3. **开关**：确认加 `strm_cleanup_sidecars`（默认 `false`），**1.6.9 不提供 UI 勾选框**（用 `post save_config` 开）。如果你希望有 UI，那这一版就必须动 `index.html`，需要你重新给一个"UI 审计锚点"的替代方案。

**审完再排版本。这一轮没改代码、没碰 NAS。**
