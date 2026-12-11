# p115assistant 1.6.1 上线准备（功能热更通道）

> 目标机器：fnOS NAS 上正在运行的 p115assistant **1.5.0**（FPK 1.0.1）
> 交付形态：**功能热更**（不重装 FPK、不动数据目录、不停业务配置）
> 代码状态：8 个提交在本地 `main`，**尚未 push**
> 测试：73/73 通过
> 根因口径：~~「坐标解析失败被静默吞掉」~~ **已被日志推翻**（反向删除 13 次全部成功）。本轮真正要解释的是**重建侧**，见 §5。

---

## 0. 一句话结论

清单只从 `raw.githubusercontent.com/.../main/...` 读，所以 **不 push 就等于没发布**。push 完在 NAS 界面左下角点「检查功能更新 → 应用功能更新」，应用会自校验 16 个文件的 sha256、备份旧文件、覆盖、自动重启（无 fnOS 凭据则提示手工重启）。整个升级可逆：回滚产物已备好，一条脚本回到 1.5.0。

**关于「删了又回来」**（已由实盘证据定案）：删除走 115 **回收站**（`/rb/delete`，秒传索引保留）+ `upload_generate_strm=true`（上传完成即生成）+ 墓碑删除成功即清空 + **没有任何持久删除意图** → 只要源文件重新出现在 `link`，`.strm` 就被原样重造。本案路径稳定、名字一字未变，1.6.0 的意图台账正好能拦住这条通道。完整六步因果链见 §5.3，验收硬指标见 §5.6。

---

## 1. 为什么这轮不发 FPK

| 维度 | 热更（本次） | FPK（本次不发） |
|---|---|---|
| 生效时间 | push 后 1～2 分钟 | 打包 → 上传 → 应用中心升级 → 重启 |
| 改动范围 | 只能替换 `runtime-manifest.json` 列出的 16 个文件 | 任意文件、依赖、`fnos/manifest`、启动脚本 |
| 数据风险 | 不碰数据目录 | 卸载/重装类操作需谨慎 |
| 回滚 | 覆盖旧文件 + 重启（§7.4） | **不使用**：FPK 不参与回滚 |
| 版本感知 | `patches/current.json` 的 `version` | 应用中心显示的 FPK 版本 |

本轮全部改动都落在 `server/*.js` + `www/index.html`，无新依赖、无 manifest 结构变化，所以热更够用。**硬约束（按字面执行）**：

1. **FPK 版本固定 1.0.1，永不 bump**：`fnos/manifest` 的 `version` 一行不动（`a088059` 只改功能版本）。不构建、不打、不装、不覆盖安装。
2. **功能版本只走应用内热更**：`runtime-manifest.json` 的 `version`（1.6.1）+ `patches/` 那套机制。
3. **回滚只走热更通道**：替换回旧文件 + 重启进程（§7.4）。**不用 FPK 覆盖安装来「回滚」**——「1.0.7 覆盖 1.0.6」的思路作废。

**代价要认清**：热更链路依赖 GitHub raw 可达；且清单没有签名（信任根 = 仓库 `main` 分支），谁能改 `main` 谁就能下发代码。

---

## 2. 热更机制（机制 / 权限边界 / 回滚能力）

### 2.1 入口与交互
- 界面左下角「检查功能更新」→ 有更新时按钮变「应用功能更新」→ 二次确认弹窗（`confirmDanger`）→ 下载并覆盖 → 提示重启，成功后 12 秒自动刷新页面。
- 自动重启走 `appcenter-cli stop/start p115assistant`（需 fnOS 凭据）；拿不到凭据时**不会**重启，界面提示「去应用中心重启应用」。
- 前置条件：检查/应用走应用自己的后端接口（`check_hotfix` / `apply_hotfix`），NAS 必须能访问 `raw.githubusercontent.com`。

### 2.2 信任根与下载源
- 清单 `https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/apps/p115assistant/runtime-manifest.json`，**只走 raw 主源，不接受任何镜像提供的清单**（防「镜像换清单 → 注入任意 files+sha256 → 任意代码」）。
- 清单拉取带时间戳参数破 CDN 缓存；主源失败时用上一次成功结果兜底返回（陈旧但可用）。
- 具体文件下载：raw 直链为主，失败依次回退 `ghproxy.net`、`ghproxy.com`。

### 2.3 校验
- 清单逐文件给出 `size` + `sha256`，下载后逐个校验，任一不符即中止（不写半套文件）。
- 版本必须是合法版本行且**大于当前**才判定「有更新」（`isVersionLine` + 版本比较）。手工回滚后版本变小，`check_hotfix` 会再次提示可升级到 1.6.1 —— 这是预期的。

### 2.4 它能改什么、不能改什么
- **能**：`runtime-manifest.json` 里列出的 16 个文件（`server/*.js` 14 个、`www/*` 3 个，其中 1.6.x 新增 `intent-ledger.js`、`shadow.js`）。
- **不能**：`fnos/manifest`、启动/守护脚本、`node_modules` 新依赖、端口与 systemd 配置、数据目录结构。
- 结论：需要新依赖或改 FPK 元数据的改动，只能走 FPK。

### 2.5 备份与应用记录（回滚的物理基础）
- 覆盖前把**被替换的旧文件**备份到 `<DATA_DIR>/patches/backup/<ISO时间戳>/`（`DATA_DIR` 默认 `/vol1/@appdata/p115assistant`）。
- 应用成功后写 `<DATA_DIR>/patches/current.json`：`{version, applied_at, files}` —— 界面功能版本徽标读的就是它。
- 热更**自身没有「一键回滚」按钮**，回滚靠 §7.4：覆盖旧文件 + 改 `current.json` + 重启（脚本已封装）。

---

## 3. 本轮改了什么（7 个提交）

| 提交 | 主题 | 主要文件 | 净增行数 |
|---|---|---|---:|
| `65d394d` | P0-1/2/4 删除意图台账：关闭态也留证据，先记账后清理 | `intent-ledger.js`(新) `server.js` `store.js` | +879 |
| `4628c31` | P0-0 删除判定基准：绝不追认历史删除 | `server.js` | +140 |
| `02da0bf` | D13：扫描级缺失只能进「待确认」，自动流程永不删云端 | `server.js` `index.html` | +295 |
| `0cf431c` | 影子账本（只读观测）：先看清再改判 | `shadow.js`(新) `main.js` `server.js` | +658 |
| `295dfe9` | 新增 67 项回归测试 + fixtures | `tests/*` | +1,783 |
| `cb4d63f` | P0-5：坐标解析失败不再静默（**非根因，保留待议**，见 §4） | `server.js` + 6 项测试 | +423 |
| `a088059` | bump 功能版本 1.5.0 → 1.6.1（**FPK 版本不动**，仍 1.0.1） | `VERSION` `store.js` `index.html` `runtime-manifest.json` `CHANGELOG.md` | +31 |

合计 `66b75e8..a088059`：**+4,224 / −59**（生产代码 `fnos/` 部分 +2,105 / −48；测试 +2,077）。核心业务改动集中在 `server/server.js`（+995 / −43）。

> 口径差异说明：此前口头说的「905 行」按的是净逻辑行（剔除注释/空行/模板），上方是 `git diff --numstat` 原始行数，两者以 git 为准。

### 对使用者可见的行为变化（验收逐条对）
1. **扫描级缺失只进「待确认」**：盘上文件消失但云端还在 → STRM 页出现「待确认」区块，自动流程不删云端。
2. **不追认历史删除**：删除判定以台账建立时间为基准，早于建账的「历史缺失」不作为删除依据。
3. **关闭态也记账**：即使删云功能处于关闭状态，删除意图仍写台账（先留证据，再谈清理）。
4. **影子账本**：以只读方式记录「若按旧逻辑会删什么」，不改判，用于观察期对账。
5. **配置三处白名单**：`PUT /config` 只接受白名单字段，越权字段被拒（防改 key/敏感项）。
6. **删除后不再被重建**（本案路径稳定，能拦住）：`.strm` 被删后写**持久**删除意图，四条重建通道（含「上传完成 → 单文件生成」）在写盘前一票否决。前提是输出路径不变；改名/移动/命名漂移仍会重建，边界见 §5.4，验收见 §5.6。

---

## 4. P0-5：坐标解析失败可见化（非根因，保留待议）

> **状态：代码在 1.6.1 里，但不作为本次问题的解释。** 依据：`run-log.ndjson` 有 `坐标` 1 次、`未找到` 1 次、`解析` 0 次、`skipped` 0 次，而反向删除成功 13 次——「解析不出坐标被静默吞掉」这个假设**没有日志支撑**，放弃。这个修复本身无害（把原本的静默失败变成可查证据），保留，是否值得单独发布由后续判断。

现在的行为：
1. 坐标解析失败时写结构化日志（`type=STRM`，`level=WARN`，带路径与原因）并计数；
2. 落一条 `unresolved` 意图到台账，**阻止该 `.strm` 被重建**；
3. 通过 `strm_delete_status` 返回，字段 `intents.resolve_failures`（1.5.0 没有这个字段，可作接口级「新版本已生效」标志）；
4. `_tick` 对账：文件重新出现时自动撤销该 `unresolved` 意图。

边界：只留证据 + 拦重建，不替你去云端删任何东西。

---

## 5. 最终因果链：`link` 目录 + 回收站删除 + 上传生成

> **本节已由实盘证据定案。** 上一版「命名漂移」假设**作废**：它在机制上确实存在（同目录同名不同扩展时输出 `X.mkv.strm` / `X.mp4.strm`，`香港探秘地图 S01E10` 的 mkv+mp4 双段并存就是活例），但 **Doctor X 源侧只有 mkv 一份、`baseCount` 恒为 1，从第一天起就是单段 `X.strm`**，前提不满足。删除前后文件名一字未变，磁盘上也没有任何 `.mkv.strm` / `.mp4.strm` 残留。

### 5.1 现象与核心结论

现象：08:30 删除的 12 集 `.strm`（反向删除成功 13 次），08:58 又出现在原位置——**文件名完全相同**（单段 `… - S01E0x - 第 x 集.strm`），台账 `rel` / `path` 也全是单段，`name` 全是 `.mkv`。

> **四件事叠加，构成本次必然结果：**
> ① **回收站删除**（文件可恢复、云端 SHA1 索引保留，秒传必然命中）
> ② **`upload_generate_strm = true`**（上传完成 → 自动生成 `.strm`）
> ③ **墓碑在删除成功后即刻清空**（`strm_delete_tombstones.json` 恒 2 字节 = 队列处理完，是健康态，但**不构成抑制**）
> ④ **没有任何持久化的删除意图**
> → 只要源文件重新出现在 `link`，`.strm` 就会被**原样重造**。

四条缺一不可，这也解释了为什么「删了又回来」看起来像 bug 却复现不了：**它需要一个外部动作把源文件放回上传源**。1.6.1 补的是第 ④ 条（持久意图），前三条是链路本身的性质，不是缺陷。

### 5.2 正向生成的数据源：115 云端清单（不是本地源目录）

| 项 | 结论 |
|---|---|
| 函数 | `_runStrmMapping(client, mapping, sourceCid, targetDir, baseUrl, incremental, mediaExts, progress)` |
| 遍历入口 | `const stack = [{ cid: sourceCid, prefix: "" }]` → `await client.getDirList(current.cid)` 递归子目录 |
| 代码原话 | 「递归收集 **115 目录树**中的媒体文件（不依赖 cache，直接走 getDirList）」 |
| 本地源目录（`/媒体库/已整理`）的角色 | **不读盘**，只用 `_resolveSourcePath()` 拼云路径字符串，给账本核对与反向删除用 |

所以本地 `.strm` 只是云端目录树的一份**投影**。这决定了：云端删了不会重建；重建 ⇒ 云端仍有该媒体（本案就是**云端被秒传恢复了一份**）。

### 5.3 `link` 目录与 115 回收站删除：六步因果链

| # | 事实 | 证据 |
|---|---|---|
| 1 | `link` = `/vol1/1000/媒体库/link`，btrfs 上的**普通实体目录**（非挂载点、非软链），属主 **root:root 0705**；当前 0 文件 / 17 空目录 | `stat` / `/proc/mounts` 无相关条目 |
| 2 | **08:57:26.105**，`link/电视剧` 与 `link/电视剧/外语剧集` 在同一毫秒被创建（一次性建链），Doctor X 目录树被放入；与用户 08:30 的删除动作相隔 **27 分钟** | 两级目录 mtime 同毫秒 |
| 3 | FileWatcher **30 秒轮询**扫到（08:58:31）→ 08:58:36 **秒传**（`method=reused`）→ 上传完成 → 08:58:43 起 12 个 `.strm` 逐个落地 | `upload_records` / 文件 mtime |
| 4 | **1.5.0 的删除走 115 回收站，不是永久删除**：`client.js:249` → `https://webapi.115.com/rb/delete`（rb = recycle bin）；`client.js:1794` → `/open/ufile/delete`；`store.js:41-42` 注释原话「删除全部走 115 回收站可恢复」 | 代码原文 |
| 5 | **应用自身没有把媒体回填到上传源的能力**：唯一的 `downloadFile()` 只拉刮削附属（poster/nfo/字幕）到 `Strm` 输出目录，`main/client/store/server` 四个文件里没有任何向 `link` 写媒体的路径 | 源码全文检索 |
| 6 | 删除之后**同步通道 0 次**触发，**上传通道 13/13 先到**，延迟 1698–1812 秒（≈28–30 分钟）且顺序一致 | `run-log.ndjson` 计数 |

**时间线**

| 时间 | 事件 |
|---|---|
| 08:30:24–08:31:32 | 13 条反向删除（12 集 + 1 个附属组），云端进回收站 |
| 08:57:26.105 | `link/电视剧`、`link/电视剧/外语剧集` 同毫秒创建，Doctor X 12 集被放入 |
| 08:58:31 | FileWatcher 30s 轮询命中 |
| 08:58:36 | 秒传命中（`method=reused`，回收站里的 mkv 仍在索引中） |
| 08:58:43–09:01:44 | 12 个 `.strm` 逐个写盘（单段命名） |
| 09:49:05 | 台账 `synced_at` 更新 |

**唯一未闭合项**：08:57 那批文件**由谁放入**，目前没有任何内核级记录（NAS 无 auditd / fanotify），应用日志也只记「FileWatcher 检测到新增文件」、不记写入方。以 root 身份运行的外部文件管理操作（飞牛 Web 文件管理器一类）是唯一符合权限的候选，但要坐实只能：**用户回忆确认**，或在 `link` 上挂常驻写入监控（`inotifywait` / fanotify，需 root，属变更操作，需批准）。这条不影响 1.6.1 的修法——不管谁放的，重建都该被持久意图拦住。

### 5.4 1.6.1 能拦住什么 / 拦不住什么

**先确认覆盖范围**：`_projectionBlocked(path)` = 墓碑命中 **或** 台账 `blocking(path)`（任何状态都拦，含 `deleted` / `absent` / `unresolved` / `failed`），四条通道在写盘前都调用它：

| 通道 | 调用位置 | 是否覆盖 |
|---|---|---|
| **上传完成 → 单文件即时生成** | `_maybeAutoStrmForFile()` 写盘前 `if (this._projectionBlocked(outPath)) return` + 打「删除意图保护，跳过生成」 | **是**（本案走的就是这条） |
| 上传空闲兜底全量同步 | `_runStrmMapping()` 写盘循环前 | 是 |
| 手动 / 定时同步 | 同上 | 是 |
| 同步的失效清理 | `finalize` 前同样判定 | 是 |

**本案能拦住**：文件名 `X.strm` → `X.strm` 一字未变，台账 key 与输出路径完全一致 → `blocking()` 命中 → 跳过生成。**之前「路径不稳定所以拦不住」的顾虑，在 Doctor X 这个场景不成立。**

**真拦不住的情况（诚实边界）**

| 场景 | 结果 | 说明 |
|---|---|---|
| 源文件**改名**后重新上传 | 会被重建 | 新路径没有台账记录；这在语义上也是「新文件」，拦截与否需产品决策 |
| 源文件**移动目录**后重新上传 | 会被重建 | 同上 |
| 云端重传产生**同名新 pickcode** | 仍被拦（路径相同） | 内容签名变了但路径没变，符合用户「别回来」的意图 |
| **命名变化**（同 base 数量变化） | 会被重建 | 本案不涉及；`X.mkv.strm` ↔ `X.strm` 这种漂移仍无解（见 §12.1） |
| **上限溢出** | 旧条目被淘汰后会重建 | 默认 500 条 / 90 天，先淘汰终态旧条目 |

**上限必须调（重要）**

- 现状：`strm_intent_max_entries = 500`（默认），可配范围 10–20000。
- 你的库：**3003 个 `.strm`**，3003 条台账记录。500 条意图意味着删除量一上来就会溢出，**溢出的那些条目会重新长回来**，等于修了一半。
- **建议值：`strm_intent_max_entries = 5000`**（覆盖 3003 规模下 90 天窗口内的删除事件，留 1.6 倍余量）；若你会批量清理（一次删几百集），建议直接 **8000–10000**。`strm_intent_retention_days` 保持 90 天。
- 代价：`strm_delete_intents.json` 单条约 300–400 字节，5000 条约 2 MB，可忽略。

### 5.5 配置项开关影响矩阵

| 配置 | 现值 | 关掉/调整后的影响 | 能不能用来定位复活 |
|---|---|---|---|
| `upload_generate_strm` | `true` | `false` → 单文件即时生成与上传空闲兜底全量**都停**，只剩手动/定时同步 | **能，最快的判别开关**：关掉后不再重现，说明复活的触发是上传链（与本案一致） |
| `strm_incremental` | `true` | `false` → 不做失效清理；扫描照样全量 | 不能。它不拦重建，只决定「本地多出来的 `.strm` 要不要删」 |
| `strm_reverse_delete` | `true` | `false` → 只记录不删云端（1.6.x 切到关闭态意图扫描） | 能，用来区分「云端没删」与「删了又建」 |
| `strm_delete_poll_seconds` | `10` | 调到 `5` → 事件丢失时的补偿更快 | 辅助项，与本案关系不大（本案是上传链触发） |
| `strm_intent_max_entries` | `500` | **调到 5000+** → 意图保留得住 | 1.6.1 才有意义；**必调**，否则溢出后旧条目会回来 |

### 5.6 最小验收实验（证明修复有效的唯一硬指标）

前提：用**专用测试映射**（例如源 `/媒体库/_strm_test` → 目标 `/tmp/strm_test`），不要拿真实库试。选一个**无同名冲突**的条目。

| 步 | 操作 | 观测点 | 通过判据 |
|---|---|---|---|
| 1 | 记下该条目 `rel`（如 `T.strm`），确认云端源文件仍在 `link` 对应目录 | `strm_records` 里该 `rel`/`path` | 记录存在、单段命名 |
| 2 | 删掉输出目录里的 `T.strm` | 等一轮 `strm_delete_poll_seconds`（10s）+ 处理时间 | — |
| 3 | 查删除意图是否落盘 | `strm_delete_status` → `intents.by_state.deleted ≥ 1`；或直接看 `<DATA>/strm_delete_intents.json` 里有 `T.strm` 的绝对路径 key | **必须在这里看到该路径**，否则后面的拦截无从谈起 |
| 4 | 把源文件重新放回 `link`（模拟 08:57 的 root 投递） | FileWatcher 轮询 ≤30s | 日志「检测到新增文件」/ 上传开始 |
| 5 | 等上传完成（秒传或真传均可） | 上传记录 `method` 为 `reused` 或 `uploaded` | 上传成功 |
| 6 | **断言**：输出目录没有 `T.strm`；日志出现 `[STRM] 删除意图保护，跳过生成：T.strm` | 两处都要看 | **文件不回来 + 有该日志 = 修复生效**；文件回来且无日志 = 修复未生效，按 §7.4 回滚 |

**对照实验（可选）**：同步骤在 1.5.0 上做 → 第 6 步文件立刻回来（就是本次事故的复现，证明实验设计有效）。
**上限实验（可选）**：把 `strm_intent_max_entries` 设 500，制造 500+ 条终态意图 → 最早条目被淘汰后对应文件会重新长出来 → 证明 §5.4 的上限建议不是多虑。

---

## 6. 测试

```
node --test tests/*.test.js
# pass 73  fail 0  cancelled 0  skipped 0   (≈4.3s)
```

73 = 原有 67 + P0-5 新增 6。新增用例断言：**不产生任何云端删除调用**、**不重建 `.strm`**、**失败状态可查询**（`intents.resolve_failures`）。

覆盖文件：`delete-intent`(560) `d13-e1-e2`(386) `resolve-failure-visibility`(294) `shadow-integration`(241) `shadow-unit`(243) `state-machine`(128) `config-whitelist`(114) `tests/lib/transitions.js` + `fixtures/sample-tree`。

> 缺口（待办，不在本轮）：**「删 `.strm` → 源文件回填 `link` → 上传完成 → 断言不重建」这条端到端链路没有自动化用例**（§5.6 目前是手工验收）。补法：在 `tests/delete-intent.test.js` 里用 mock 上传回调驱动 `_maybeAutoStrmForFile`，断言 `_projectionBlocked` 命中时不写盘。命名漂移（同 base 数量变化）与墓碑竞态同样无用例，属次要。

---

## 7. 热更新投递与回滚

### 7.0 交付物边界：FPK 一律不动

| 项 | 状态 |
|---|---|
| `p115assistant_1.0.6_all.fpk` | **作废**。曾构建，已从 `dist/` 删除；不作为交付物，不安装、不覆盖升级、不回滚 |
| `p115assistant_1.0.7_all-rollback-1.5.0.fpk` | **作废**（从未构建）。「1.0.7 覆盖安装 1.0.6」的回滚思路同样作废 |
| `fnos/manifest` 的 `version` | **固定 1.0.1**，本轮零改动（`a088059` 只 bump 功能版本），以后也不 bump |
| 真正的交付物 | 16 个运行时文件（§7.1）+ `runtime-manifest.json` + 两个脚本 + 两个 tgz |

> 判断「升级有没有生效」不看应用中心里的 FPK 版本（永远 1.0.1），只看 `server.js` 字节数、`patches/current.json` 的 `version`、界面徽标这三处（§9）。

### 7.1 投递文件清单（16 个，全量）

全部按「相对安装目录」的路径落位。除 `intent-ledger.js`、`shadow.js` 是 1.5.0 没有的新增文件外，其余 14 个都是覆盖旧文件。

| 安装相对路径 | 字节 | sha256（完整） |
|---|---:|---|
| `server/client.js` | 90,144 | `2a9a2936769ef1f4187dc2f95b7c9ff82ef35a1d8714c4cd8d66031ef4bab409` |
| `server/crypto.js` | 9,885 | `5a769debc5140ca5be4ca7afdfa0f66ed66f8b6508fe6fd777a78ca16b2d8612` |
| `server/hotfix.js` | 13,475 | `b83c0a3f1d302ac8172a890ff6dcb5b618eb6b433fef36c91ad873f4115283b1` |
| `server/intent-ledger.js` | 12,403 | `828d1ac1c1515018f396e35a323c2a865df9a48a72ffd8330ebfde47101582eb` |
| `server/limiter.js` | 5,820 | `baeeeae545b3756ea592e43089d30a1d1815b9e5d23ba6f9ff66aa01650597e8` |
| `server/main.js` | 34,447 | `39853db41c5983f01004b4c00f3f2a92d42d05f140067f0aeaef2a0565402002` |
| `server/notify.js` | 2,716 | `c259b045ad4766f4b5ef565d01502a5ac87fa9b55bf1e47f5f7a9e209af32e30` |
| `server/qrcode-encoder.js` | 17,497 | `856d98ecbca4d17836c3b24be01b4357070b8abaaf32d10dc80d5632974df42d` |
| `server/records.js` | 5,086 | `9972b5e5dd1072551c20fc4a8f8bda0161b9dc5d666c8584f499fe0069a4a26a` |
| `server/server.js` | **238,473** | `fbdad3a05a49c6d9f9132c26bbb4e1b667952fb884a03ae98615170f27ee1399` |
| `server/shadow.js` | 24,619 | `d6c8de16518a5e0de1e85a49a747a9030b4b969e402e4be52e10186df83a0c0c` |
| `server/store.js` | 16,829 | `ee1110b7e313db1508e1f34625e11c4ccaef8ec92b289f122c5fd900214d730b` |
| `server/update.js` | 2,946 | `9dd9275482b8e8b54ea88cc50a4b4d08d2313d84a997a521b1c8867b204029c3` |
| `www/index.html` | 200,986 | `47739e4842d3199cc639661717177d79c72e36f19110300b738557b3cb0d3cd9` |
| `www/qrcode.js` | 56,694 | `18ae399f81182bc9de916e9c77b195df20cc58d6f2d55a62b085a299f1bf1780` |
| `www/trimjs-web-app.js` | 37,931 | `681cf705a0c846362adb567ad2ea155d86cb8e9e92c88e465d682f221ab366b7` |

打包物：

| 文件 | 字节 | sha256 |
|---|---:|---|
| `p115assistant-1.6.1-files.tgz` | 211,302 | `f8a7222c01503f5d2ac03247fbadbbcfe5ac1aa6371dbb46d85585dc40d64537` |
| `p115assistant-1.5.0-files-rollback.tgz` | 184,714 | `9698aa3e4399480d0661f77a8e4e66570a64f8928c7f5cb1dfd692fe88f72d0c` |

校验（在 NAS 上，投递后立刻做，全部 `OK` 才算落地）：
```bash
# 本地先生成校验文件（在 hotfix-1.6.1/files 目录里跑）
find . -type f | sed 's|^\./||' | sort | xargs sha256sum > checksums.txt

# NAS 上核对（路径相对安装目录）
cd /vol1/@appcenter/p115assistant && sha256sum -c /path/to/checksums.txt
# 或只核关键 6 个：
sha256sum server/server.js server/main.js server/store.js server/intent-ledger.js server/shadow.js www/index.html
```

### 7.2 投递步骤（手工热更）

1. **落位**：`server/*.js` → `<APP_DIR>/server/`，`www/*` → `<APP_DIR>/www/`；`APP_DIR` 默认 `/vol1/@appcenter/p115assistant`（用 `ls -d /vol1/@appcenter/p115*` 确认）。
2. **权限**：脚本 `chmod 744`（与热更自身一致），静态文件 644 即可。
3. **备份先做**：`install-hotfix.sh` 会先拷到 `<DATA_DIR>/patches/backup/manual-<ts>/`；手工覆盖时自己 `cp -a` 一份到同结构目录。
4. **改 `patches/current.json`**（`<DATA_DIR>/patches/current.json`，`DATA_DIR` 默认 `/vol1/@appdata/p115assistant`）：

| 字段 | 要不要改 | 说明 |
|---|---|---|
| `version` | **要改** | 写 `"1.6.1"`。这是界面功能版本徽标与「是否已是最新」的比较基准；与远端清单一致就不会再提示更新 |
| `applied_at` | 要改 | ISO 时间串即可，纯记录 |
| `files` | 要改 | **本次实际替换的相对路径数组**（注意：热更自身也只写「本次变更项」，不是全量 16 个；手工投递写全 16 个也没问题，只是语义不同） |
| `source` | 可选 | 手工投递可写 `"manual-install"`；热更自身不写这个字段 |
| 校验和 | **没有这个字段** | `current.json` 只存版本与文件列表，不存 sha256；校验和只存在于 `runtime-manifest.json`（远端）与投递脚本的内置断言里 |

5. **会不会触发热更**：**不会**。写 `current.json` 只是记账；热更只由「远端清单存在更高 version + 界面点应用」驱动。
6. **要不要重启**：**必须重启进程**。node 已经把旧模块 load 进内存，覆盖文件不会让 `require` 缓存失效。用 `appcenter-cli stop/start p115assistant`，或应用中心「停止 → 启动」。**不要 `kill -9` 了事**——fnOS 用 cmd/main 方式管进程，杀进程后不会自动拉起（`hotfix.js` 注释里有真机教训）。

### 7.3 `patches/` 目录的角色

```
<DATA_DIR>/patches/
├── current.json                      # 最近一次成功热更：{version, applied_at, files[]}
└── backup/
    ├── 2026-12-02T03-14-22-137Z/     # 热更自动备份：new Date().toISOString().replace(/[:.]/g,"-")
    │   ├── server/server.js
    │   └── www/index.html
    ├── manual-20261202-111500/       # install-hotfix.sh 建的
    └── pre-rollback-20261202-113000/ # rollback-1.5.0.sh 建的
```

- **命名**：三类前缀 —— ISO 时间戳（应用内热更）、`manual-`（手工投递脚本）、`pre-rollback-`（回滚脚本）。NAS 上现存约 68 个，说明热更/手工投递做过很多轮。
- **内部结构**：镜像安装目录的相对路径（`server/`、`www/`），**只放「本次被替换的文件」**，所以每个目录里文件数不等（3 个、5 个、16 个都可能）。
- **是不是天然回滚点**：是，但有三个坑 ——
  1. 只含被替换子集，**不保证凑齐 14 个** 1.5.0 文件；
  2. 1.6.1 阶段的备份里通常**没有** `intent-ledger.js` / `shadow.js`（备份的是「被替换掉的旧文件」，而 1.5.0 没有这两个文件）；
  3. 68 个目录里挑错版本，比不滚还危险。
- **该取哪一份**：
  - 要退到 1.5.0 → 取**最旧**的一份：`ls -1 patches/backup | sort | head -3`，进去核对 `server/server.js` 字节 = **191,555** 才可信；
  - **更稳的做法**：不依赖 `patches/`，直接用 §7.4 的 `hotfix-1.5.0-rollback/files/`（14 个文件，与现网 1.5.0 逐字节一致，已校验）。
- **清理**：`patches/backup` 不会自动删（没有上限），单份约 0.8 MB，几十份也就几十 MB，不急。建议保留**最近 10 份 + 最旧 1 份**，其余 `rm -rf`。

### 7.4 回滚步骤（只走热更通道）

**R1 · 用回滚产物（推荐，2 分钟）**
```bash
sudo sh rollback-1.5.0.sh
# 目录不同时：sudo APP_DIR=/实际/安装目录 DATA_DIR=/实际/数据目录 sh rollback-1.5.0.sh
```
脚本动作：备份当前 1.6.1 文件到 `patches/backup/pre-rollback-<ts>/` → 覆盖 14 个 1.5.0 文件 → 把 `server/intent-ledger.js`、`server/shadow.js` 移到备份的 `extra/` → `current.json` 写 `{"version":"1.5.0",...}` → 重启。

**R2 · 手工回滚（等价，自己负责备份）**
1. 覆盖这 4 个核心文件（其余 10 个与 1.6.1 逐字节相同，可不动）：
   - `<APP_DIR>/server/server.js` → 191,555 B
   - `<APP_DIR>/server/main.js` → 34,013 B
   - `<APP_DIR>/server/store.js` → 15,494 B
   - `<APP_DIR>/www/index.html` → 196,478 B
2. 移走 `<APP_DIR>/server/intent-ledger.js`、`<APP_DIR>/server/shadow.js`（1.5.0 不 `require` 它们，留着无害，但目录不干净；移走更接近原始状态）。
3. `<DATA_DIR>/patches/current.json` 的 `version` 改成 `"1.5.0"`。
4. 重启进程（同 §7.2 第 6 步）。
5. 按下面的指纹表确认。

**回滚后的指纹校验**

| 检查项 | 期望 |
|---|---|
| `wc -c <APP_DIR>/server/server.js` | **191,555** |
| `wc -c <APP_DIR>/server/main.js` | **34,013** |
| `wc -c <APP_DIR>/server/store.js` | **15,494** |
| `wc -c <APP_DIR>/www/index.html` | **196,478** |
| `<APP_DIR>/server/intent-ledger.js` | 不存在（已移走） |
| `patches/current.json` 的 `version` | `1.5.0` |
| 界面徽标 / `strm_delete_status` | `v1.5.0`；响应里**没有** `intents` 字段 |

> 回滚后远端清单仍是 1.6.1：界面点「检查功能更新」会提示可升回 **v1.6.1**，**别点**。要留在 1.5.0 就一路不点。
> 回滚同时意味着放弃持久抑制（`intents`），「删了又回来」的现象会跟着回来——这是预期的，不是回滚失败。

---

## 8. 上线步骤

### 8.0 前置（必做）
```bash
cd ~/WorkSpace/Projects/fnos-apps
git log --oneline -7          # 确认 HEAD = a088059，且 fnos/manifest 无改动
git push origin main
```
push 后验证远端真的生效（**这一步没过就别去点界面**）：
```bash
curl -s "https://raw.githubusercontent.com/LittlePigeno217/fnos-apps/main/apps/p115assistant/runtime-manifest.json?t=$(date +%s)" | head -20
# 期望 version: "1.6.1"，files 里能看到 server/intent-ledger.js、server/shadow.js
```
若 404：确认推送分支名为 `main`；若返回旧内容：CDN 缓存，等 1～2 分钟后重试（清单已带破缓存参数，客户端不受影响）。

### 8.1 方式 A：应用内热更（推荐）
1. 打开 p115assistant 界面，**强制刷新**（Ctrl/Cmd+Shift+R）避免旧前端缓存；
2. 左下角「检查功能更新」→ 文案变为「发现功能更新 v1.6.1（16 个文件）」；
3. 点「应用功能更新」→ 确认弹窗 → 「正在下载并应用，完成后自动重启…」；
4. 成功后提示重启，12 秒自动刷新页面；若提示「自动重启未生效」，去 **应用中心 → p115assistant → 停止 → 启动**；
5. 按 §9 逐项验证。

### 8.2 方式 B：手工投递（NAS 拉不到 raw / 想先内网验证）
上传 `install-hotfix.sh` + `files/`（或 `p115assistant-1.6.1-files.tgz`）到 NAS，然后：
```bash
# 1) 定位安装目录（默认 /vol1/@appcenter/p115assistant）
ls -d /vol1/@appcenter/p115* 2>/dev/null

# 2) 执行（脚本自带：备份 → 覆盖 → 校验 3 个关键文件字节数 → 写 current.json → 重启）
sudo sh install-hotfix.sh
#   目录不同时：sudo APP_DIR=/实际/安装目录 DATA_DIR=/实际/数据目录 sh install-hotfix.sh
#   先不重启：sudo NO_RESTART=1 sh install-hotfix.sh
```
或用 tgz 手动覆盖（等价，自己负责备份）：
```bash
sudo cp -a /vol1/@appcenter/p115assistant/server /tmp/bak-server
sudo tar -C /vol1/@appcenter/p115assistant -xzf p115assistant-1.6.1-files.tgz
# 然后应用中心停止 → 启动
```
> 手工投递不会改远端，远端清单仍是 1.6.1：之后在界面上点「检查功能更新」会显示「已是最新」，属正常。

---

## 9. 部署后验证（七项全过才算成功）

| # | 检查 | 命令 / 位置 | 期望 |
|---|---|---|---|
| 1 | 运行文件是新的 | `wc -c /vol1/@appcenter/p115assistant/server/server.js` | **238473** |
| 2 | 新模块真的落盘 | `ls -l …/server/intent-ledger.js …/server/shadow.js` | 12403 / 24619 |
| 3 | 应用记录 | `cat /vol1/@appdata/p115assistant/patches/current.json` | `"version": "1.6.1"` |
| 4 | 接口有新版字段 | STRM 页或 `strm_delete_status` 响应 | 出现 **`intents.resolve_failures`** 与 `intents.by_state`（1.5.0 无） |
| 5 | 前端徽标 | 界面左下角 / 设置页 | **v1.6.1**；STRM 页有「待确认」区块 |

**只看字节数和字段，别看安装包版本号**——本轮 FPK 仍是 1.0.1，应用中心的版本号不会变，看它会误判成「没升级」。
验收前务必强制刷新（`Ctrl/Cmd+Shift+R`），否则旧缓存会让你看到 1.5.0 的界面。

**第 6 项（本轮重点，硬指标，完整步骤见 §5.6）**：删一个测试 `.strm` → 确认台账里有该路径（`intents.by_state.deleted ≥ 1`）→ 把源文件放回 `link` → 等上传完成 → **断言 `.strm` 没有重建、日志出现「删除意图保护，跳过生成」**。这是唯一能证明修复有效的实验。

**第 7 项（部署后立刻做，配置）**：把 `strm_intent_max_entries` 从 500 调到 **5000**（批量清理场景 8000–10000）。不调的话，意图条目一多就会淘汰最旧的终态记录，被淘汰的 `.strm` 会重新长回来（详见 §5.4）。

---

## 10. 回滚分级（主流程见 §7.4）

**L1 · 回到 1.5.0（推荐）**：`sudo sh rollback-1.5.0.sh`，细节与指纹校验见 §7.4 R1。
回滚期间别在界面点「应用功能更新」，否则又升回 1.6.1。回滚即恢复「无持久抑制」的旧行为，「删了又回来」会跟着回来——这是预期的，不是回滚失败。

**L2 · 只回退某几个文件（定位问题用）**
从 `<DATA_DIR>/patches/backup/<时间戳>/` 里挑文件覆盖回去再重启；备份同时存在 `manual-*`（手工脚本）与 ISO 时间戳（应用内热更）两种前缀。

**L3 · 不要用 FPK 回滚（禁止项，硬约束）**
FPK 版本固定 1.0.1，覆盖安装上去的是同一份旧代码，并不比 `patches/backup` 更「干净」，反而会重置安装目录、可能触发数据迁移，且过程不可控。环境起不来时只做两件事：`ps -ef | grep p115` 确认进程、看 `<DATA_DIR>` 下的错误日志，然后用 §7.4 的热更覆盖把文件恢复到已知良好版本。

**L4 · 数据级重置（一般不要做）**
删 `patches/`、台账、影子账本会重置删除判定基准，等于放弃持久抑制（§5 的闭环会回来），删除前先导出留档。

> 1.6.1 的台账/影子文件是**新增**的，回滚不会自动删；`rollback-1.5.0.sh` 已把它们移入备份目录，手动回退时记得一起处理（1.5.0 不 `require` 它们，留着无害，只是目录不干净）。

---

## 11. 风险与边界

| 风险 | 影响 | 处置 |
|---|---|---|
| 忘记 push | 界面显示「已是最新」，实际没升级 | §8.0 的 curl 验证必做 |
| raw 在国内被墙 / 限流 403 | 检查更新失败（文件有 ghproxy 回退，**清单没有**） | 用 §8.2 手工投递 |
| `main` 分支被改 | 无签名，可下发任意代码（信任根 = GitHub 账号） | 仓库开 2FA，别给协作者直接 push 权限 |
| 版本号未递增 | 判定「无更新」 | 下次改 `runtime-manifest.json` 的 `version` 与 `store.js`/`index.html` 字面量 |
| 无 fnOS 凭据 | 不自动重启，页面仍是旧代码 | 应用中心手动停止 → 启动 |
| 只改一半文件 | 不会发生：sha256 全量校验通过才落盘 | —— |
| 热更改不了依赖/启动脚本 | 需要时只能发 FPK | 记在 CHANGELOG 里 |
| **源文件被回填 `link`（本案根因）** | 回收站删除 + 秒传 → `.strm` 原样重造 | 1.6.1 台账按路径拦截；**前提是路径不变**（本案满足） |
| **意图条目上限溢出** | 默认 500 条，超限淘汰最旧终态 → 被淘汰的 `.strm` 重新长回来 | 部署后立刻调 `strm_intent_max_entries=5000`（§9 第 7 项） |
| 命名漂移（非本案） | 同 base 数量变化导致 `X.mkv.strm` ↔ `X.strm` 改名，台账 key 不匹配 | 本案不涉及；修法待决策（§12.2） |
| 生成/删除并发竞态（概率低） | 删除检测晚于同步/上传生成时，意图被「用户恢复」逻辑撤销 | 调小 `strm_delete_poll_seconds`；彻底修需改生成侧 |

---

## 12. 待确认 / 后续

1. **08:57 那批文件由谁放进 `link`**（唯一未闭合项，最高优先）：`link` 属主 root:root 0705，写入者必须以 root 身份运行；NAS 上**无 auditd / fanotify**，应用日志只记「检测到新增文件」、不记写入方。请先确认是否是你自己（或某个 root 权限的管理界面 / 同步工具）在 08:57 放的；若无法确认，需在 `link` 上挂常驻写入监控（`inotifywait -m -e create,moved_to`，落 uid/pid），属变更操作，需你批准。
2. **命名漂移（非本轮主因）**：`X.mkv.strm` ↔ `X.strm` 的改名重生在机制上存在（`香港探秘地图 S01E10` 就是双段命名的活例），但 Doctor X 单版本不满足前提。若将来库中出现大量同名多扩展，再考虑 N1（同 base 查台账整组跳过）/ N2（目录命名基线持久化）/ N3（全局 `原名.扩展名.strm`，需一次性重命名 3003 个文件）。**现在不要改。**
3. **墓碑被「文件存在」静默清除**：1.6.x 的台账已经兜住，但 `_tick` 步骤 0 仍会清墓碑——是否补一条 `console.warn`（便于复盘）？属可选观测增强。
4. **观察期多长**：影子账本建议至少 7 天，确认「影子判定」与人工预期一致，再考虑接入自动判删。
5. **D13 待确认保留策略**：人工确认还是超时自动放弃？当前只进区块不自动处理，需定阈值。
6. **FPK 是否永远不动**：按当前硬约束，`fnos/manifest` 永久维持 1.0.1，所有功能迭代走热更。只有热更能力边界之外的改动（新增依赖、改启动脚本、改 fpk 元数据）才需要重新决策，且必须由用户明确授权，不在本流程内。

---

## 附：本次涉及的命令速查

```bash
# 本地
cd ~/WorkSpace/Projects/fnos-apps && git push origin main
node --test apps/p115assistant/tests/*.test.js            # 73 pass
python3 scripts/gen_runtime_manifest.py --app p115assistant --check

# NAS
wc -c /vol1/@appcenter/p115assistant/server/server.js      # 238473
cat /vol1/@appdata/p115assistant/patches/current.json
sudo sh install-hotfix.sh                                  # 升级
sudo sh rollback-1.5.0.sh                                  # 回滚

# 诊断（§5）
grep -c '"y":"STRM"' <DATA>/run-log.ndjson
grep -o '删除意图保护\|墓碑保护' <DATA>/run-log.ndjson | sort | uniq -c
```
