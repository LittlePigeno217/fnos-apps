# 115 网盘助手 1.6.2 · 配置项 × 主任务链 冲突矩阵与真机校验方案（v2）

| 项 | 值 |
|---|---|
| 版本 | v2（依据运维只读盘点修订 v1） |
| 对象 | p115assistant 1.6.2 + IA 重构版（6 页签，19 个 UI 配置键） |
| 本轮性质 | **只出方案**。不连 NAS、不改任何文件、不部署、不改配置 |
| 执行者 | 运维（按 §6 指令块逐步执行）；工程侧只做结果判读 |
| 修订记录 | R1 `strm_add_subtitles` → 真实键 `strm_copy_sidecar`；R2 新增 SC-1「上传目标 ≡ STRM 源」结构性约束，测试改为组合项；R3 新增 DC 系列危险配置项；R4 C1 触发条件纠偏（断挂载并不触发事件级删除，见 §5 C1）；R5 阶段全部改为可下发指令块 |

---

## 0 环境事实（运维盘点，v2 起以此为准）

### 0.1 路径与云端坐标

| 角色 | 位置 | 说明 |
|---|---|---|
| 上传源 1 | `/vol1/1000/媒体库/link` | **实体目录，不是软链**（`readlink -f` 已确认）。命名有误导性 |
| 上传源 2 | `/vol1/1000/媒体库/link - other` | 实体目录 |
| STRM 本地目标 | `/vol1/1000/媒体库/Strm` | 反向删除的监听根 |
| 上传云端目标 | `/媒体库/已整理`，cid `3397019246553726638` | 生产目录 |
| STRM 云端源 | **同一个** `/媒体库/已整理`，cid `3397019246553726638` | ← SC-1 的来源 |
| 历史测试目录（本地） | `/vol1/1000/媒体库/link/测试触发链` | 空（0 项），可复用 |
| 历史测试目录（本地） | `/vol1/1000/媒体库/Strm/测试触发链` | 含 `trigger_test.nfo` 9B、`trigger_test.strm` 207B，可复用 |
| 应用数据 | `/vol1/@appdata/p115assistant/` | `app.log`、`run-log.ndjson`、各 json 账本 |
| 磁盘 | `/vol1` 3.8T，已用 1.4T，剩余 2.4T（36%） | 空间不是约束 |

三个本地目录是**平级兄弟**：`link`、`link - other`、`Strm` 互不包含。

### 0.2 周期与并发（别混）

| 机制 | 周期 | 代码位置 | 备注 |
|---|---|---|---|
| 上传目录监听 watcher | 30s 轮询 **+ 60s 文件稳定期** | `server.js:270`、`271` | 新文件稳定保持 60s 不变才入队 → 实测从落盘到上传 ≥90s |
| STRM 反向删除轮询 | 10s（`strm_delete_poll_seconds`） | `server.js:244-257` | 事件驱动为主，轮询兜底 |
| 签到调度 tick | 60s | `main.js:784` | 只在 `checkin_time_range` 内动作 |
| 关闭态删除意图扫描 | 30s（`strm_intent_poll_seconds`） | `server.js:2887` | 只读 existsSync，绝不调 115 |
| 影子账本 | 3600s（`strm_shadow_interval_seconds`） | — | 只读观测 |
| 前端日志轮询 | 4s | `ui/index.html` | 与后端无关 |
| 上传队列 | **串行，一次一个映射、一次一个文件** | `server.js:1809` | 无并发上传 |
| STRM 队列 | **串行**，独立于上传队列 | `server.js:4021` | 两条队列可并发运行 |

### 0.3 当前配置（运维盘点值）

**19 个 UI 键**

`enabled`=开 · `relay_port`=有值 · `upload_include_sidecars`=? · `upload_conflict_policy`=? · `upload_risk_profile`=? · `rate_limit_profile`=? · `upload_media_extensions`=? · `upload_sidecar_extensions`=含 `.nfo` · `checkin_enabled`=? · `checkin_time_range`=`06:00-09:00` · `strm_base_url`=? · `strm_incremental`=? · **`strm_copy_sidecar`=true** · `upload_generate_strm`=? · **`upload_delete_source`=true（生效中，最高优先关闭）** · `strm_reverse_delete`=?（按历史记录为 false，阶段 0 复核） · `feishu_enabled`=true · `feishu_webhook`=已配置（204 字符，不读取内容） · `checkin_notify`=true

**隐藏键（不在 UI，走 `save_config` 可达）**

`strm_delete_poll_seconds`=10 · `strm_delete_intent_record`=默认 true · `strm_intent_poll_seconds`=30 · `strm_intent_retention_days`=90 · **`strm_intent_max_entries`=5000** · `strm_shadow_ledger`=true · `strm_shadow_interval_seconds`=3600 · `strm_shadow_max_items`=20000 · `watch_enabled`=true（只读兼容，由代码自动同步） · `strm_play_mode`=默认 redirect

> 阶段 0 必须把 `?` 项全部落档。**不要**在阶段 0 之前改任何键。

### 0.4 状态基线（当前全空闲，可直接开工）

上传 `active=false / pending=0` · STRM `job=null / queue=0` · 台账 `total=0` · 墓碑 `pending=0` · 确认队列 `total=0` · 限速未触发。

### 0.5 观测面

| 用途 | 位置/接口 |
|---|---|
| 人读日志 | `/vol1/@appdata/p115assistant/app.log` |
| 结构化日志 | `/vol1/@appdata/p115assistant/run-log.ndjson`（每行一条 JSON，字段 `t`=时间、`l`=级别、`y`=类型、`x`=正文） |
| 删除意图台账 | `strm_delete_intents.json` |
| 基准 | `strm_delete_baseline.json` |
| 快照 | `strm_watch_snapshot.json`（2.3M，条目量级大，见 §5 C1） |
| 墓碑 | `strm_delete_tombstones.json`（当前 2B = `{}`） |
| STRM 记录 | `p115assistant_strm_records.json` |
| 上传记录 | `p115assistant_upload_records.json` |
| 冲突清单 | `p115assistant_upload_conflicts.json` |
| 影子报告 | `shadow_report.json`、`shadow_items.json` |
| 状态接口（GET，`app.sock`） | `upload_status`、`strm_job`、`watcher_status`、`strm_delete_status`、`shadow_report`、`log_tail`、`get_config`、`disk_list?cid=…` |
| 取消（POST） | `task_cancel`（kind=upload）、`strm_cancel` |

配置复位基准：config 文件 SHA-256 与 mtime 运维已记录，可逐字节复位。既有 8 个 manual 备份与 `patches/backup/` 75 个文件**不动**。

---

## 1 主任务链（代码口径）

### 1.1 三条链 + 四本账

```
链 A 上传链（UploadWorker，串行）
  监听到稳定文件 / 手动 upload_sweep / upload_once
    → 按 upload_media_extensions + upload_sidecar_extensions 收集
    → 与上传账本比对（hasChanged）
    → 上传 / 秒传 → 每成功一项即落盘账本
    → 单文件即时生成 .strm（若 upload_generate_strm）
    → upload_delete_source 则 unlink 本地源
    → 队列清空后 5s 防抖触发一次全量 STRM 同步（若 upload_generate_strm）

链 B STRM 链（独立串行队列，与链 A 可并发）
  手动 strm_sync / 改 strm_base_url|relay_port 后 2s 自动 / 链 A 空闲回调 / 单文件即时
    → 递归列举 115 云端源目录（getDirList 分页）
    → 生成 expectedByRel
    → 逐文件写入 .strm（tmp + rename 原子替换）+ 可选下载字幕/刮削
    → strm_incremental=true 时做失效清理（删掉"云端已无"的 .strm）
    → 记账 strm_records

链 C 反向删除链（StrmDeleteWatcher，事件 + 10s 轮询）
  fs.watch 事件（.strm 消失，300ms 复核）→ 落删除意图 → 建 armed 墓碑 → 立即 tick → deleteFile
  轮询扫描差异（连续 2 轮缺失）→ pending_confirm（永不自动执行，需用户逐条确认）
```

四本账：① 上传记录 `p115assistant_upload_records.json`；② STRM 记录 `p115assistant_strm_records.json`；③ 删除意图 `strm_delete_intents.json`；④ 墓碑 + 快照 `strm_delete_tombstones.json` / `strm_watch_snapshot.json`。另有影子账本只读汇总。

### 1.2 与主持人理解的差异

| # | 主持人的说法 | 代码实际 | 影响 |
|---|---|---|---|
| D1 | 上传 → 映射/扫描 → 生成 STRM → 删源 → 台账 → （可选）反向删除，是一条链 | **三条链**：上传链与 STRM 链是两条独立串行队列，可并发；反向删除是第三条 | 不能按"线性主链"排阶段，必须按队列排 |
| D2 | 签到是旁路 | 签到与上传共用 `enabled` 总闸（`schedulerTick` 首行就判 `!config.enabled`） | 关总开关会连带停签到，属"隐性耦合" |
| D3 | 台账 | **四本账**，且四本互相判定（意图否决重建、墓碑否决写回、记录决定"归属"） | 判定信号要四本一起看，只看一本会误判 |
| D4（新增） | — | **上传目标与 STRM 源是同一个 cid**（运维确认） | 见 SC-1，单边测试不成立 |

### 1.3 SC-1 结构性约束：上传目标 ≡ STRM 源（同目录自指闭环）★

**事实**：`upload_mappings[].target_cid` = `strm_mappings[].source_cid` = `3397019246553726638`（`/媒体库/已整理`）。

**代码后果**（`server.js:4754`）：`_maybeAutoStrmForFile` 的匹配条件就是 `strm_mappings.source_cid === uploadMapping.target_cid`。两者相同 → **每一次上传成功都会立刻生成一条 .strm**；再叠加链 A 空闲时 5s 防抖的全量同步（`server.js:4871`），形成两条生成通道。上传的文件进 `已整理/测试触发链/…`，.strm 落在 `Strm/测试触发链/….strm`。

**结论（对测试设计的硬约束）**

1. 「上传」与「STRM 生成」在这套配置下**不是两个独立变量，而是一个原子组合变量**。任何以"只测上传、观察上传"为目标的阶段，都必须显式关闭生成侧，否则判据被污染。
2. **不需要改映射来解耦。** 改映射（`source_cid`/`target_dir`/`mapping.id`）是本次最高危的配置变更，理由见 DC-4：改 `target_dir` 或 `source_cid` 会让旧目录的全部 .strm 从 `expectedByRel` 掉出去 → 触发一次"全量失效清理" → 若反向删除开着，就是一轮批量删云端。**改映射 = 引入一次未受控的破坏性同步，禁止用于测试解耦。**
3. 正确的解耦手段（都不动映射）：
   - **关闭生成侧**：`upload_generate_strm=false` → 单文件生成与空闲全量同步两条通道同时关闭（`server.js:4756`、`4874` 都是首行判断它）→ 上传单边成立。
   - **更换上传落点**：`upload_once` 支持临时 `source` + `target_cid`（`server.js:4715`）。把 `target_cid` 指向 `已整理/测试触发链` 的**子目录 cid**（≠ 映射源 cid）→ 上传照常，但 `_maybeAutoStrmForFile` 匹配不上 → 不生成 .strm。**这是"上传单边"的最干净通道，零配置变更。**
   - **单独驱动 STRM 侧**：`strm_sync` 是独立入口，不需要任何上传即可跑整条链 B。
4. 因此：**凡是"上传"阶段，必须二选一**：① `upload_generate_strm=false`（最稳），或 ② `upload_once` + 子目录 cid。二者都无需改映射。

### 1.4 SC-2 删除通道与重建通道（冲突根源）

| 通道 | 触发 | 删除对象 | 守卫 | 可恢复性 |
|---|---|---|---|---|
| ① 删源 | `upload_delete_source=true` + 上传成功 | **本地**源文件（媒体 + 侧车） | 只删成功项、先落账本 | **无回收站**，必须可重建 |
| ② 重传覆盖 | `upload_conflict_policy=reupload`（仅身份冲突时） | **云端**旧文件（回收站） | 无 | 115 回收站 |
| ③ 反向删除 | 本地 .strm 消失 / 扫描确认缺失 | **云端**媒体 + 同名字幕/刮削 + 空目录 | 事件级：**仅 300ms 复核 + 存在性**；扫描级：`_deletionCovered` + 连续 2 轮 + `pending_confirm` | 115 回收站 |

重建通道（四处，共用 `_projectionBlocked` 一票否决：墓碑或删除意图命中即不重建）：手动 `strm_sync`、空闲全量同步、单文件即时生成、改配置触发的自动同步（`server.js:2854`）。

---

## 2 UI 显示名 ↔ 配置键名对照 ★

| # | 页面 | UI 显示名（DOM id） | **真实配置键** | 取值 |
|---|---|---|---|---|
| 1 | 上传 | 同步上传附属文件（`uploadIncludeSidecars`） | `upload_include_sidecars` | bool |
| 2 | 上传 | 身份冲突（`upConflict`） | `upload_conflict_policy` | `ask` / `adopt` / `reupload` |
| 3 | 上传 | 上传节奏风控（`upRisk`） | `upload_risk_profile` | `conservative`(6s/5) / `balanced`(3s/10) / `aggressive`(1.5s/20) |
| 4 | 上传 | 115 接口频率（`rateLimit`） | `rate_limit_profile` | `conservative` / `balanced` / `fast` |
| 5 | 上传 | 媒体扩展名（`mediaExtensions`） | `upload_media_extensions` | 自由文本，逗号分隔 |
| 6 | 上传 | 附属文件扩展名（`sidecarExtensions`） | `upload_sidecar_extensions` | 自由文本，逗号分隔 |
| 7 | 签到 | 每日自动签到（`checkinEnabled`） | `checkin_enabled` | bool |
| 8 | 签到 | 签到时段（`checkinTimeRange`） | `checkin_time_range` | `HH:MM-HH:MM`（前端正则，后端零校验） |
| 9 | STRM | 播放地址（`strmBaseUrl`） | `strm_base_url` | 文本，**只取 host** |
| 10 | STRM | 上传完成后自动生成 STRM（`upGenStrm`） | `upload_generate_strm` | bool |
| 11 | STRM | 上传后删除源文件（`upDelSrc`） | `upload_delete_source` | bool |
| 12 | STRM | 增量生成（`strmIncremental`） | `strm_incremental` | bool |
| 13 | STRM | **复制刮削及字幕（`strmAddSubtitles`）** | **`strm_copy_sidecar`** | bool（当前 true） |
| 14 | STRM | 启用反向删除（`strmReverseDelete`） | `strm_reverse_delete` | bool，**改动即时生效** |
| 15 | 设置 | 应用启用（`cfgEnabled`） | `enabled` | bool，全局总闸 |
| 16 | 设置 | 播放代理端口（`relayPortInput`） | `relay_port` | 1–65535，空=3667 |
| 17 | 设置 | 飞书通知（`cfgFeishuEnabled`） | `feishu_enabled` | bool |
| 18 | 设置 | 飞书 Webhook（`feishuWebhook`） | `feishu_webhook` | 文本，加密落盘、回显掩码、**空值=保持原值** |
| 19 | 设置 | 签到结果通知（`checkinNotify`） | `checkin_notify` | bool |

**键名踩坑备注**

- **`strm_add_subtitles` 是死键，v1 的写法错误。** 正确键为 `strm_copy_sidecar`。`strm_add_subtitles` 既不在 `DEFAULT_CONFIG` 也不在 `EDITABLE_CONFIG_FIELDS`，代码里只有两处 `?? config.strm_add_subtitles` 的读取兜底；而 `getConfig()` 恒从 `DEFAULT_CONFIG` 取到 `strm_copy_sidecar=true`，`??` 永不回退 → **历史键在任何情况下都不会生效**（`server.js:4413`、`ui/index.html:4603`）。按 UI 的 DOM id（`strmAddSubtitles`）去反推配置键，是最容易踩的坑：**DOM id 是历史遗留，配置键不是它。**
- `watch_enabled` 不是用户键：UI 已移除开关，代码按"有启用映射 + `enabled`"自动同步该字段（`server.js:2735`）。
- `strm_play_mode`、`strm_delete_poll_seconds`、`strm_delete_intent_record`、`strm_intent_*`、`strm_shadow_*` 都**不在 UI**，只能走 `save_config`，测试时不要从界面找。

---

## 3 19 键副作用清单（真实键名）

> 「副作用」列只写**改这一个键、保存后立刻或必然发生**的事。所有键都经 `save_config`（`server.js:2116`），写库前会做少量白名单校验。

| # | 键 | 取值域 / 校验 | 保存后的立即副作用 | 常驻副作用 | 触碰删除面 |
|---|---|---|---|---|---|
| 1 | `upload_include_sidecars` | bool | 无 | 决定"侧车是否进上传清单"，直接改变链 A 的输入集合 | 是（侧车会被删源） |
| 2 | `upload_conflict_policy` | `ask`/`adopt`/`reupload`，无校验（非法值等同 ask） | 无 | 身份冲突时：ask 挂清单、adopt 认远端、**reupload 先删云端再重传** | **是（通道②）** |
| 3 | `upload_risk_profile` | 三档，非法值回退 conservative | 无 | 文件间隔 / 批大小 / 批间暂停 / 风控冷却 70s | 间接（风控中止导致"未上传不删源"） |
| 4 | `rate_limit_profile` | 三档，非法值回退 balanced | 无 | 全局 pacer：open_qps、目录分页 QPS、mutation 冷却等，**上传与 STRM 共用** | 间接 |
| 5 | `upload_media_extensions` | 自由文本，无校验；只按逗号切、trim、转小写 | 无 | **一处写错影响三处**：链 A 收集、链 B 生成过滤、链 C 的"目录是否还有媒体"判定 | **是（链 C 级联删目录）** |
| 6 | `upload_sidecar_extensions` | 同上 | 无 | 决定哪些非媒体文件算侧车 | 是（侧车被删源） |
| 7 | `checkin_enabled` | bool | 无 | 60s tick 内若在窗口且今日未签到 → 签到 | 否 |
| 8 | `checkin_time_range` | 前端正则 `HH:MM-HH:MM`；**后端无校验**（`saveConfig` 无该键分支） | 无 | `inCheckinWindow` 解析失败 → 恒 false → **静默永不签到**（无日志无告警） | 否 |
| 9 | `strm_base_url` | 自由文本；**只取 host**（`_relayHost`），端口固定取 `relay_port`、协议固定 `http://` | **2s 后自动触发一次全量 STRM 同步**（`server.js:2226-2243`） | 决定 .strm 里 URL 的 host 段 | 间接（全量重写；原子替换，不产生墓碑） |
| 10 | `upload_generate_strm` | bool | 无 | 两条生成通道的总开关（单文件 + 空闲全量） | 间接 |
| 11 | `upload_delete_source` | bool | 无 | 每次上传成功即 unlink 本地源。**注意：每个映射在开始时读一次 config 快照**（`_runUploadMapping(mapping, config)`），所以关它不会影响当前映射内剩余文件的删源行为——只有下一个映射（或下一次触发）才读到 false | **是（通道①，本地无回收站）** |
| 12 | `strm_incremental` | bool 默认 true | 无 | true 才有"失效清理"（删 .strm）；false 则失效项永久累积 | **是（删本地 .strm → 可能引爆链 C）** |
| 13 | `strm_copy_sidecar` | bool 默认 true（旧键 `strm_add_subtitles` 已死） | 无 | 每次同步把云端字幕/刮削下载到 target_dir；**会覆盖同名本地文件** | 间接（往 target_dir 写文件；若 target_dir 被误设成上传源 → 形成死循环） |
| 14 | `strm_reverse_delete` | bool | **立即启停 watcher**；开启时重置基准与意图台账，重置失败则**不开启** | 事件 300ms 复核后自动删云端；10s 轮询；200/轮 | **是（通道③）** |
| 15 | `enabled` | bool | 对齐上传监听启停（`_syncWatcher`） | 全局总闸：`upload_sweep`/`upload_once` 前置检查、**签到 tick 前置检查**；**不取消正在执行的上传任务** | 间接（关掉不阻止在跑任务删源） |
| 16 | `relay_port` | 1–65535 整数，空=3667；非法直接报错不落库 | **立即重绑 302 监听**；同时**2s 后触发全量 STRM 同步** | .strm URL 端口的唯一来源 | 间接（重写全库 URL） |
| 17 | `feishu_enabled` | bool | 无 | 通知总开关（`_webhook()` 首判） | 否 |
| 18 | `feishu_webhook` | 文本；空值视为"保持当前"；加密落盘；回显掩码 | 无 | 通知目标 | 否 |
| 19 | `checkin_notify` | bool | 无 | **仅在签到成功且非"今日已签到"时**发一条；无重试、无去重 | 否 |

**隐藏键副作用（测试可能用到）**

| 键 | 取值 | 副作用 |
|---|---|---|
| `strm_delete_poll_seconds` | 5–300 | 改立即重启 watcher 定时器（不重置基准） |
| `strm_delete_intent_record` | bool | 关它 = 关闭态不再记意图；**已记的不消失** |
| `strm_intent_max_entries` | 10–20000（当前 5000） | 改后重建台账应用新上限 |
| `strm_shadow_ledger` | bool | 关后不再写 `shadow_report.json`（只读观测） |

---

## 4 危险配置项（DC 系列）与门禁 ★

> 这几项不是"组合"，是**单键就能造成不可逆后果**的配置误设。它们必须永远是"测试前置门禁"，而不是"待验证变量"。

### DC-1 把上传源设为父目录 `/vol1/1000/媒体库`

| 项 | 内容 |
|---|---|
| 触发条件 | 新增/编辑上传映射，`source=/vol1/1000/媒体库`（或任何包含 `Strm` 的祖先目录） |
| 后果 | 一次性把 `Strm` + `data`(423) + `data - other`(3517) 共 5000+ 条目卷入链 A；其中 `Strm/**` 下的 `.strm` 虽被媒体扩展名挡住，但 `.nfo/.srt/.jpg` 会被当侧车收走 |
| 二级后果 | 若 `upload_delete_source=true` → **本地侧车被删**（`.nfo/.srt` 是浏览器/播放器依赖的刮削与字幕）；若 `upload_generate_strm=true` → 每成功一项都触发一次 STRM 生成判定 |
| 三级后果 | `Strm` 与 `data*` 的 5000+ 文件会在云端 `已整理` 下重建同名结构，污染生产库；风控（`aggressive`）下需数小时 |
| 判定信号 | `upload_status.pending>0` 长时间不降；`app.log` 出现 `Strm/` 路径的上传；云端 `已整理` 下出现 `Strm/`、`data/` 目录 |
| 门禁（写进操作规范） | 保存上传映射前必须：① `realpath` 双向比对 source 与每个 `target_dir` 无重叠；② source 深度不允许等于或浅于 `/vol1/1000/媒体库`；③ 映射保存后立刻 `get_config` 复核 `upload_mappings[].source`；④ 任何阶段开始前 `upload_status.active=false && pending=0` |

### DC-2 上传源包含 STRM 产物目录（`.nfo`/`.srt`/`.jpg` 被卷入并删源）★ 运维确认的现网路径

| 项 | 内容 |
|---|---|
| 现网条件 | `upload_delete_source=true` **已生效**；`upload_sidecar_extensions` **含 `.nfo`**；`.strm` 被媒体扩展名挡住、但 `.nfo` 挡不住 |
| 后果 | 只要上传源里出现 STRM 产物目录，`Strm/**.nfo` 会被上传到云端，**上传成功后本地 `.nfo` 被 unlink** → 刮削信息（评分/简介/封面引用）丢失且无法从 115 回收站恢复本地文件 |
| 死循环形态 | 若 `link` 与 `Strm` 在文件系统上出现重叠（软链/绑定挂载/误配父目录）：链 B 下载 `.nfo` → 链 A 上传 `.nfo` 并删本地 → 下轮链 B 再下载 → **无限循环**，云端同名不断被覆盖 |
| 与 SC-1 的区别 | SC-1 是"云端 cid 相同"（仅导致必然生成 .strm）；DC-2 是"本地目录重叠"（导致产物被当源上传并删除）。**两者叠加 = 上传→生成→产物再上传→删本地的闭环** |
| 判定信号 | `app.log` 同一分钟内交替出现 `已上传 xxx.nfo` 与 `[STRM] 复制…nfo`；`p115assistant_strm_records.json` 的 sidecar 计数不降；`Strm/**.nfo` 反复消失又出现（`ls -la --time-style=full-iso` 看 mtime 跳变） |
| 门禁 | ① `upload_delete_source` 只允许在**上传源与所有 target_dir 无交集**时开启；② 开启前 `find <source> -name '*.nfo' -o -name '*.srt' \| head` 必须为空（或全部是本次测试自造文件）；③ 任何"父目录/含产物目录"的 source 一律拒绝保存（建议 UI 硬拦，见 §11） |

### DC-3 同目录自指（SC-1）下的组合放大

上传目标 cid = STRM 源 cid → 上传即生成。放大效应：

- 一次"只测上传"的测试，实际同时验证了生成侧 → 若只看上传判据，会把"生成失败"误判成"上传失败"。
- 若同时开 `strm_reverse_delete`：测试上传产生的 .strm 一旦被清理脚本/误 mv 删掉 → 立刻删掉**刚上传的测试媒体**（云端），表现为"上传成功但云端找不到文件"，极易误判为上传缺陷。
- 若同时开 `upload_delete_source`：本地源已删、云端被反向删除 → **两侧同时消失**，只剩 115 回收站里的一份 + 上传账本里的一条记录。这是本次最需要避免的"双删"状态。

**门禁**：`upload_delete_source` 与 `strm_reverse_delete` **永远不允许同阶段开启**（见 §11）。

### DC-4 改映射（`source_cid` / `target_dir` / 新建映射）→ 一次性全量失效清理

改 `target_dir`：旧目录所有 .strm 不再属于"本轮期望" → `strm_incremental=true` 时走 `walkRemove` → 大量 `removed`。若反向删除开着 → 事件级墓碑 → 批量删云端。改 `source_cid` 同理（云端集合整体换掉）。

**门禁**：测试期间**禁止修改任何映射**（`save_strm_mapping` / `save_upload_mapping` / `delete_*_mapping` 全部不调用）。解耦靠 §1.3 的三条通道。

### DC-5 `upload_conflict_policy=reupload` × `strm_reverse_delete=true`

reupload 会删云端再重传（pickcode 变化）；反向删除在 pickcode 找不到时会**按文件名兜底匹配**（`server.js:1690-1698`）→ 删掉"同名的另一个文件"，即刚重传上来的新文件。详见 §5 C2。

**门禁**：验证 C2 时必须满足：① 只在 `已整理/测试触发链` 内制造冲突；② 反向删除开着的窗口 ≤ 2 分钟；③ 手边备好 `strm_reverse_delete=false` 与 115 回收站恢复入口。

### DC-6 `relay_port` / `strm_base_url`

- `relay_port` 改到被占用端口：配置**照样落库**，重绑失败只 WARN 不回滚；2s 后全库 .strm 已按新端口重写 → **全库播放失效**，直到改回或重启。
- `strm_base_url` 写 `https://nas.example.com:8443/foo`：只取 `nas.example.com`，端口仍走 `relay_port`，协议仍 `http`；但会白白触发一次全量重写。

**门禁**：改端口前先 `ss -ltnp | grep :<新端口>` 确认为空；改完必须 `curl -sI http://<host>:<新端口>/...` 验证；不许在链 A/B 有任务时改。

---

## 5 冲突矩阵（C1–C16）

> 只列代码层面真有耦合的组合。"闭环"列标 `SC-1` 表示该冲突被"上传目标 ≡ STRM 源"放大。
> 严重度：**致命**=会丢数据或删错文件；**功能异常**=行为不符合预期且需人工介入；**体验**=可自愈/仅噪音。

### C1【致命】`strm_reverse_delete=true` × 目录可读但 `.strm` 成批消失（批量 rm/mv/rsync --delete）

- **键**：`strm_reverse_delete`（+ `strm_delete_poll_seconds`）
- **预期**：只有用户主动删除单个 .strm 才删云端对应媒体
- **实际**：事件级路径 `_handleSettledPath` 只做「300ms 后 `existsSync` 复核 + 有账本坐标」两个判断，**没有"根目录仍可读/挂载仍健康"守卫，也没有同目录批量删除的冷却或降级**（`server.js:1100-1146`）。批量删 100 个 .strm → 100 条 `armed=true` 墓碑 → 立即 tick → `deleteFile`，200/轮、10s 一轮 → 20 秒内可删 400 个云端媒体。
- **纠偏（重要）**：v1 把"断挂载/NAS 掉线"当作主触发，**不准确**。整目录消失时 `fs.watch` 收不到 `.strm` 文件名事件（目录名不以 `.strm` 结尾，`_onWatchEvent` 直接 return），watcher 失效后退回 10s 轮询、进入扫描级路径——而扫描级有 `_deletionCovered` + 连续 2 轮 + `pending_confirm`，**不会自动删**。真正危险的是**目录仍可读、.strm 成批消失且有事件**：删除脚本、`rsync --delete`、同步工具清理、Docker 重建挂载后目录变空但用户/工具又触发了写入事件。
- **信号**：`strm_delete_tombstones.json` 条目数在秒级陡增且 `origin=watch`、`armed=true`；`strm_delete_status.tombstones.pending` 暴涨；`app.log` 连续 `反向删除：删除 1 个媒体 + N 个附属`；`history` 里 `type=strm,title=反向删除`。
- **停止**：`save_config {"strm_reverse_delete": false}`。`_processTombstone` 发现关闭立即 `return "off"`，**保留墓碑**、不继续删。
- **闭环**：不涉及。
- **可复现性**：高，且**必须先在测试目录复现**再决定是否上线该开关。

### C2【致命】`upload_conflict_policy=reupload` × `strm_reverse_delete=true`

- **预期**：冲突时删云端旧文件并重传
- **实际**：重传后 pickcode 变；`.strm` 里仍是旧 pickcode。用户随后删掉这个 .strm → 反向删除按 pickcode 找不到 → **按文件名兜底匹配**（`server.js:1690-1698`）→ 命中刚重传的同名新文件 → 删除。
- **信号**：`p115assistant_upload_records.json` 的 pickcode 已更新，而 `p115assistant_strm_records.json` / 墓碑里仍是旧值；`app.log` 先 `身份冲突已按默认策略删除远端并重传`，后 `反向删除：删除 1 个媒体`；云端回收站出现"刚传上去"的文件。
- **停止**：`strm_reverse_delete=false` + 从回收站恢复。
- **闭环**：SC-1 放大（上传即生成 .strm，使"旧 pickcode 的 .strm"必然存在）。

### C3【致命】`upload_delete_source=true` × 上传源与 `target_dir` 重叠（DC-2 闭环）

- **预期**：删源只删"已上传到云端的本地媒体"
- **实际**：若 `Strm` 在某上传源之内（或互为父子），链 B 刚下载的 `.nfo/.srt/.jpg` 会被链 A 当侧车上上传，成功后**删本地**；下一轮链 B 再下载 → 死循环。若重叠目录里还有媒体，媒体也会被删（本地无回收站）。
- **信号**：`app.log` 交替出现 `已上传 t*.nfo` / `已删除源文件 t*.nfo`（`upload_delete_source`）/ `[STRM]` 复制计数持续增长；`Strm/**` 文件 mtime 周期性跳变而内容不变；云端 `已整理` 下出现与本地 `Strm` 同构的目录。
- **停止**：`upload_delete_source=false`（立即生效于后续文件）；然后 `strm_reverse_delete` 必须确认为 false（否则下一步就是删云端）。
- **闭环**：SC-1 + DC-2 的复合，**这是本次最需要门禁拦住的组合**。

### C4【致命】`strm_incremental=true` × 云端目录列举"部分成功"

- **预期**：清理只删"云端确认已不存在"的 .strm
- **实际**：`_getOpenDirList` 分页循环里，`batch.length===0` 时**直接 return 已收集的部分结果**，不再校验 `count`（`client.js:781`）。一旦 115 侧分页异常/风控导致空 batch，`expectedByRel` 不完整 → `walkRemove` 把"本轮没扫到"的 .strm 当失效删掉 → 若反向删除开着 → 事件级墓碑 → **删掉仍然存在的云端媒体**。
- **信号**：`strm_job` 的 `removed` 远大于"确实删掉的云端文件数"；`app.log` 的 `扫描目录数` 明显小于历史值；紧接着出现墓碑 wave；云端回收站出现"明明还在库里的"媒体。
- **停止**：`strm_cancel`（取消只影响当前任务，进入清理阶段前会检查）；随后 `strm_reverse_delete=false`。
- **闭环**：SC-1 放大（上传触发的空闲全量同步同样会走这条路）。
- **注意**：这一项**不改代码无法安全验证**（见 §10 W1），只能靠"注入失败"或构造大目录触发分页边界。

### C5【功能异常】`strm_incremental=false` × `strm_reverse_delete=true`

- **实际**：清理整体跳过 → 失效 .strm 永久累积（播放 404）。用户手工删这些"死 .strm"时，反向删除会进入 `_deleteTrackedEntry` → 云端本该有/已不在 → 大量 `absent`（`strm_delete_status` 的 tombstone 计数快速归零但 `history` 刷屏）。
- **信号**：`target_dir` 的 .strm 数 > 云端媒体数；墓碑处理结果里 `absent` 占比高。
- **严重度**：功能异常（不丢数据，但噪音大、易掩盖真问题）。

### C6【功能异常】`upload_generate_strm=true` × 上传队列空闲回调

- **实际**：空闲 5s 防抖后，若 `_strmBusy`（有同步在跑）或 `_riskLimited()`，`_scheduleUploadStrmSync` **直接 return，不重排、不补跑**（`server.js:4877-4885`）。于是"上传完成后补齐 .strm"这条兜底可能一次都不执行，直到下一次上传队列清空。
- **信号**：上传完成，但 `strm_records` 缺少对应媒体；`run-log.ndjson` 无 `STRM 同步任务已入队`；用户看到"上传成功但没有 .strm"。
- **闭环**：SC-1 直接相关（这正是闭环的兜底通道）。

### C7【功能异常】`relay_port` 改为被占用端口

- **实际**：见 DC-6。配置落库 → 2s 后全量重写 .strm 指向新端口 → 重绑失败只 WARN → 全库播放 404，需人工改回或重启。
- **信号**：`save_config` 返回 `中转端口 N 绑定失败（可能被占用），将在应用重启后生效`；`app.log` `302 中转端口重绑失败`；`curl http://host:新端口/...` 失败而旧端口仍活。

### C8【体验】`strm_base_url` 语义与直觉不符

- **实际**：只取 host。写端口无效（被 `relay_port` 覆盖）、写 `https://` 无效（协议写死 `http://`）、写路径无效。但**改它会触发一次全量重写**，产生无意义 IO 与一次"本轮新增"5s 宽限。
- **信号**：改前改后 .strm 内容只有 host 段变化；`strm_status.manual_base_url` 有值但 `base_url` 仍是 `http://host:<relay_port>`。

### C9【功能异常】`enabled=false` 的预期与实际

- **实际**：① 不取消正在执行的上传任务（任务循环只检查 `cancelled()` 与 `_riskLimited()`）；② 同时停掉签到（共用总闸）；③ 已排队的 STRM 任务不受影响（STRM 链不看 `enabled`）。
- **信号**：关开关后 `app.log` 仍出现 `已上传 …`；`schedulerTick` 不再产生签到日志；`strm_job` 仍有任务在跑。

### C10【功能异常】`checkin_time_range` 非法值

- **实际**：后端零校验。`inCheckinWindow` 里 `Number("xx") → NaN`，比较恒 false → **静默永不签到**，无日志、无通知。前端正则只挡 UI 输入，`save_config` 直传可绕过。
- **信号**：窗口内 60s 一次 tick 但 `history` 无 `type=checkin`；`app.log` 无签到相关行。

### C11【体验】`checkin_notify` × `feishu_*`

- **实际**：单次 POST、10s 超时、异常吞掉（`notify.js:24-33`），**无重试、无队列、无去重**。所以：① 不会刷屏；② 失败静默丢（用户永远不知道没发出去）；③ 签到失败**不发通知**；④ 手动连点 `checkin_now` 会发多条。
- **信号**：`app.log` `飞书通知发送失败：…`；飞书群实际消息条数。
- **附带文案缺陷**：设置页描述"上传/签到/风控等事件推送到飞书"，实际只有签到（+手动测试）会发（全仓只有两处 `_notifier` 调用）。

### C12【功能异常】`upload_risk_profile=aggressive` × `rate_limit_profile=fast` × 大目录

- **实际**：两条链共用同一 pacer 与 client。`aggressive`(1.5s/个、20 个/批) + `fast`(open 3qps、目录 5qps) 最易触发风控；触发后 `_riskPause` 冷却 70s 且上传**中止本次扫描**；同期的 STRM 同步会因 `U115AccessLimitError` 异常退出（映射级中止，**清理不执行** → 反而安全）。
- **信号**：`app.log` `【风控】…暂停上传 70 秒`；`upload_status.risk.limited=true`；`history` `风控触发`。

### C13【致命边缘】`upload_media_extensions` 写错

- **实际**：`extensionSet` 只按逗号切 + trim + 小写，不认空格分隔、不认 `*.mp4`、不认大写点号缺失。写错后：① 链 A 什么都收不到；② 链 B `expectedByRel` 为空 → `strm_incremental=true` 时把 target_dir 里所有 .strm 判失效并删除；③ 链 C 的 `_cleanupCloudDirs.hasMedia` 用同一集合判断"目录里还有没有媒体"，集合失效 → 认为空 → **删云端目录**。
- **信号**：`upload_status` 恒 idle 但 source 有媒体；`strm_job.added=0 / removed=大`；反向删除 detail 里 `目录 N 个` 异常大。

### C14【功能异常】`strm_reverse_delete` 关→开时对历史删除的追认

- **实际**：有 P0-0 基准保护——开启时 `resetBaseline("enable")` + 只认 `seen_at >= baseline` 的快照条目；关闭期间 `_tick` 早退，快照不刷新。所以正常情况下**不会**把关闭期间的删除一次性追认。
- **风险点**：同一进程内"关→开→关→开"多次切换，且两次开启间隔 < 30s（watcher 首轮 tick 在 `setImmediate` 里跑）时，快照里可能残留上一轮的 `seen_at`，需要实测确认不会误判。
- **信号**：开启后 10s 内 `tombstones.pending > 0`。

### C15【功能异常】`strm_copy_sidecar=true` × target_dir 只读 / 空间不足

- **实际**：sidecar 下载失败只计 `subtitles_errors`，不影响 .strm 写入；但**每轮同步都会重试**，大库下会产生稳定噪音与额外 115 请求（受 pacer 限制）。
- **信号**：`strm_job.subtitles_errors` 持续增长而 `.strm` 正常。

### C16【体验】`enabled=true` 常驻 × watcher 60s 稳定期

- **实际**：新文件落盘后要"size 不变保持 60s"+30s 轮询，实测 ≥90s 才入队。用户以为"没反应"而反复点 `upload_sweep` → 后者是**全映射立即扫描**，会连带扫描 `link - other`（3517 条）→ 大量身份核对请求 → 可能触发风控。
- **信号**：短时间内多次 `上传扫描已开始（2 个映射入队）`；随后风控日志。

---

## 6 阶段方案（0–12，可直接下发给运维）

### 6.0 通用指令块（每阶段复用，先执行一次）

```bash
# ── 变量（按运维盘点值填写，命令内不再硬编码其它路径）──
SOCK=/vol1/@appdata/p115assistant/app.sock     # 若实际 socket 名不同，以运维盘点为准
D=/vol1/@appdata/p115assistant
BASE=/vol1/1000/媒体库
CLOUD_CID=3397019246553726638                  # /媒体库/已整理
TEST_SRC="$BASE/link/测试触发链"                # 通道 A 上传源（复用历史测试目录）
TEST_OUT="$BASE/Strm/测试触发链"                # 通道 A 的 STRM 输出（复用历史测试目录）
EVID=/vol1/p115-test-evidence                  # 新建留档目录（不进 appdata、不进既有 manual 备份）
mkdir -p "$EVID"

# ── 接口封装 ──
get(){  curl -s --unix-socket "$SOCK" "http://localhost/action/$1"; }
post(){ curl -s -X POST --unix-socket "$SOCK" "http://localhost/action/$1" \
          -H 'Content-Type: application/json' -d "$2"; }

# ── 常用观测 ──
idle(){ get upload_status | jq -e '.data.active==false and .data.pending==0' >/dev/null; }
jidle(){ get strm_job     | jq -e '.data.job==null and .data.queue==0' >/dev/null; }
revoff(){ get strm_delete_status | jq -e '.data.enabled==false and .data.tombstones.pending==0 and .data.tombstones.failed==0 and .data.tombstones.pending_confirm==0' >/dev/null; }
snap(){  TS=$(date +%F-%H%M%S); get get_config > "$EVID/cfg-$TS.json";
         tar -czf "$EVID/json-$TS.tgz" -C "$D" strm_delete_tombstones.json strm_delete_baseline.json \
           strm_watch_snapshot.json strm_delete_intents.json p115assistant_config.json \
           p115assistant_strm_records.json p115assistant_upload_records.json p115assistant_upload_conflicts.json 2>/dev/null;
         sha256sum "$D/p115assistant_config.json" | tee -a "$EVID/config.sha256"; }
```

> 若无 `jq`，用 `get <action> | python3 -c 'import json,sys;d=json.load(sys.stdin)["data"];...'` 等价实现；`curl --unix-socket` 不可用时用 `socat - UNIX-CONNECT:$SOCK` + 手写 HTTP 头。
>
> **`SUB_CID` 兜底**：若 `已整理/测试触发链` 子目录不存在或取不到 cid，则阶段 1/5/8/11 的 `upload_once … target_cid=$SUB_CID` 一律改为"走 watcher 自然触发"（`touch` 后等 ≥120s，日志用 `watcher_status` 确认在跑）。此时是否生成 .strm 只取决于该阶段 `upload_generate_strm` 的取值：false → 不生成（判据 P1-d 仍成立）；true → 生成属 SC-1 正常，按各阶段判据单独处理。**不要**为了拿 `SUB_CID` 去改任何映射或新建额外配置。

**通用停止口令（任何异常先执行）**

```bash
post save_config '{"strm_reverse_delete":false}'
post save_config '{"upload_delete_source":false}'
post task_cancel '{"kind":"upload"}'
post strm_cancel '{}'
```

---

### 阶段 0 · 基线固化与降险（15 min，无风险）

**目标**：把现网从"`upload_delete_source=true` 生效中"降到安全基线，并留存可逐字节复位的证据。

```bash
# 0-1 立即降险（当前唯一必须改的键）
post save_config '{"upload_delete_source":false}'
post save_config '{"strm_reverse_delete":false}'      # 若原本就是 false，返回"配置已保存"即可

# 0-2 基线快照（配置 + 4 本账 + 记录）
snap

# 0-3 关键输入落档
get get_config | jq '{upload_mappings:.data.upload_mappings, strm_mappings:.data.strm_mappings}' \
  > "$EVID/mappings.json"
ls -la --time-style=full-iso "$TEST_SRC" "$TEST_OUT" | tee "$EVID/testdirs-before.txt"
find "$BASE/link" "$BASE/link - other" -maxdepth 1 | sed 's|^|L1 |' | head -50 > "$EVID/src-top.txt"
# 重叠校验（必须无输出）
for s in "$BASE/link" "$BASE/link - other"; do
  rs=$(readlink -f "$s"); rt=$(readlink -f "$BASE/Strm")
  case "$rs/" in "$rt"/*) echo "OVERLAP: $rs inside $rt";; esac
  case "$rt/" in "$rs"/*) echo "OVERLAP: $rt inside $rs";; esac
done | tee "$EVID/overlap.txt"

# 0-4 等一轮（让 watcher/轮询走完）
sleep 70
```

**判定**

- `cat "$EVID/overlap.txt"` **必须为空**（当前 `link`/`link - other`/`Strm` 是兄弟，应为空）。
- `idle && jidle && revoff` 全部为真（退出码 0）。
- `get get_config | jq -e '.data.upload_delete_source==false and .data.strm_reverse_delete==false'`。
- config 只 diff 1–2 个键（`sha256sum` 与运维记录比对，允许 diff 的就是这两个键）。

**通过标准**：以上四条全真，且 `$TEST_OUT` 内容与 `$EVID/testdirs-before.txt` 一致（没有自发删除）。  
**出现即停**：`overlap.txt` 非空 / 墓碑非 0 / `upload_delete_source` 改不掉。

---

### 阶段 1 · 上传单边（20 min，无删除风险）

**目标**：验证链 A 本身，且**不触发**链 B（SC-1 解耦）。

**前置**：阶段 0 全绿。取"子目录 cid"作为隔离落点：

```bash
# 1-1 取 已整理/测试触发链 的子目录 cid（若不存在则先在 115 网页端建一个空的「测试触发链」）
get "disk_list?cid=$CLOUD_CID" | jq -r '.data.items[] | select(.is_dir==true) | "\(.id)\t\(.name)"' \
  | tee "$EVID/cloud-children.txt"
SUB_CID=$(awk -F'\t' '$2=="测试触发链"{print $1}' "$EVID/cloud-children.txt")
echo "SUB_CID=$SUB_CID"; test -n "$SUB_CID"   # 为空则本阶段改用「方案 B」（见下）
```

```bash
# 1-2 关闭生成侧（SC-1 解耦的唯一开关）
post save_config '{"upload_generate_strm":false}'

# 1-3 造测试文件（64KB 随机字节，避免秒传；媒体 + 侧车各一）
mkdir -p "$TEST_SRC"
dd if=/dev/urandom of="$TEST_SRC/t1-a.mp4" bs=1024 count=64 status=none
printf 't1 nfo\n' > "$TEST_SRC/t1-a.nfo"
printf '1\n00:00:00,000 --> 00:00:02,000\nt1\n' > "$TEST_SRC/t1-a.srt"
ls -l "$TEST_SRC" | tee "$EVID/p1-files.txt"

# 1-4 方案 A：一次性上传到子目录 cid（不匹配映射源 → 不生成 .strm）
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
```

**方案 B（`SUB_CID` 取不到时）**：改用 watcher 自然触发，**不要用 `upload_sweep`**（它会扫 `link - other` 的 3517 条）。做法：`touch` 文件后等待 ≥120s（30s 轮询 + 60s 稳定期），再用 `watcher_status` 确认。

```bash
# 1-5 等待与观测（轮询，最多 5 分钟）
for i in $(seq 30); do idle && break; sleep 10; done
get upload_status | tee "$EVID/p1-upload-status.json"
get history | jq -r '.data.items[0:10][]? | "\(.ts)\t\(.type)\t\(.title)\t\(.detail)"' | tee "$EVID/p1-history.txt"
tail -n 200 "$D/app.log" | grep -E "已上传|秒传|上传失败|上传扫描" | tee "$EVID/p1-log.txt"
jq -r 'to_entries[] | "\(.key)\t\(.value.pickcode // "")\t\(.value.method // "")"' \
  "$D/p115assistant_upload_records.json" | tail -5 | tee "$EVID/p1-records.txt"
```

**判定（全部为真才通过）**

| # | 表达式 | 含义 |
|---|---|---|
| P1-a | `jq -e '.data.active==false and .data.pending==0' <<<"$(get upload_status)"` | 队列清空 |
| P1-b | `grep -c '已上传 t1-a' "$EVID/p1-log.txt"` ≥ 1 | 媒体已上传（`upload_include_sidecars=true` 时应 ≥3：mp4 + nfo + srt；为 false 时 1 条即通过） |
| P1-c | `jq -r 'keys[]' "$D/p115assistant_upload_records.json" \| grep -c 't1-a'` ≥ 1 | 账本落盘（开侧车时应 ≥3） |
| P1-d | `ls "$TEST_OUT"/*.strm 2>/dev/null \| grep -c t1-a` == **0** | **单边成立**：没有生成 .strm |
| P1-e | `test -f "$TEST_SRC/t1-a.mp4"` 为真 | `delete_source=false` 时源不被删 |

**出现即停**：P1-d 不为 0（说明 `upload_generate_strm` 没关掉，或有 `strm_base_url`/`relay_port` 变更触发了 2s 全量同步）→ 先 `jidle` 确认为空，再核对 `get_config`。  
**冲突判读**：P1-d 非 0 且 `strm_job` 有任务 → 这是 C8/C6 的现象，记入报告但不阻断（说明解耦开关没生效）。

---

### 阶段 2 · STRM 单边（20 min，无删除风险）

**目标**：验证链 B 独立运行（生成 + 侧车复制），不涉及上传。

```bash
# 2-1 确认前置
get get_config | jq -e '.data.upload_generate_strm==false and .data.strm_reverse_delete==false'
jidle || { echo "STRM 队列非空，等"; sleep 30; }

# 2-2 触发一次同步（独立入口）
post strm_sync '{}' | tee "$EVID/p2-enqueue.json"

# 2-3 等任务结束（最多 10 分钟）
for i in $(seq 60); do get strm_job | jq -e '.data.job!=null and (.data.job.state=="done" or .data.job.state=="error" or .data.job.state=="cancelled")' >/dev/null && break; sleep 10; done
get strm_job | tee "$EVID/p2-job.json"
ls -l --time-style=full-iso "$TEST_OUT" | tee "$EVID/p2-out.txt"
```

**判定**

| # | 表达式 | 含义 |
|---|---|---|
| P2-a | `jq -e '.data.job.state=="done"' "$EVID/p2-job.json"` | 任务正常结束 |
| P2-b | `jq -e '.data.job.errors==0'` | 无错误 |
| P2-c | `ls "$TEST_OUT" \| grep -c 't1-a.strm'` == 1 | 生成了唯一 .strm |
| P2-d | `head -c 200 "$TEST_OUT/t1-a.strm"` 的 host:port == `get strm_status.data.base_url` | URL 来源正确（端口来自 `relay_port`） |
| P2-e | 若 `strm_copy_sidecar=true`：`ls "$TEST_OUT" \| grep -cE 't1-a\.(srt\|nfo)'` ≥ 1 | 侧车被复制 |
| P2-f | `jq -e '.data.job.removed==0'` | 未发生失效清理 |

**出现即停**：P2-f 为假（`removed>0`）→ **立即** `post strm_cancel '{}'`，保存 `strm_job` 与 `app.log` 片段；这是 C4 的现场，禁止继续往下跑危险阶段。  
**冲突判读**：P2-a 成功但 P2-d 的 host 是内网自动检测地址而用户配了 `strm_base_url` → C8（只取 host 但 host 没生效说明配置值非法）。`removed>0` 且 `errors>0` → C4 疑似。

---

### 阶段 3 · 增量清理对照（15 min，无云端删除风险）

**目标**：确认 `strm_incremental` 的"清理只在 true 时发生"，且清理产生的删除**不会**变成墓碑（self-unlink 守卫有效）。**前置：`strm_reverse_delete` 必须为 false。**

```bash
# 3-1 在云端删掉测试媒体（用 115 网页端/App 删 t1-a.mp4 → 进回收站），本地 .strm 先备份
cp "$TEST_OUT/t1-a.strm" "$EVID/t1-a.strm.bak"
sleep 5

# 3-2 关闭增量 → 同步 → 应"不清理"
post save_config '{"strm_incremental":false}'
post strm_sync '{}'
for i in $(seq 40); do get strm_job | jq -e '.data.job.state=="done" or .data.job.state=="error"' >/dev/null 2>&1 && break; sleep 10; done
get strm_job > "$EVID/p3-job-incremental-off.json"
ls "$TEST_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-off.txt"

# 3-3 开启增量 → 同步 → 应"清理"
post save_config '{"strm_incremental":true}'
post strm_sync '{}'
for i in $(seq 40); do get strm_job | jq -e '.data.job.state=="done" or .data.job.state=="error"' >/dev/null 2>&1 && break; sleep 10; done
get strm_job > "$EVID/p3-job-incremental-on.json"
ls "$TEST_OUT" | grep -c 't1-a.strm' | tee "$EVID/p3-count-on.txt"
jq '.data.tombstones' <(get strm_delete_status) | tee "$EVID/p3-tombstones.json"
```

**判定**

- `p3-count-off.txt` == 1（false 时不清理）且 `p3-job-incremental-off.json` 的 `removed==0`。
- `p3-count-on.txt` == 0（true 时清理）且 `p3-job-incremental-on.json` 的 `removed==1`。
- `p3-tombstones.json` 三个计数全 0 → **self-unlink 守卫有效**（应用自己删的 .strm 不产生墓碑）。
- `app.log` 有 `[STRM] 删除失效 STRM: 测试触发链/t1-a.strm`。

**出现即停**：清理后墓碑 `pending>0` → 说明 self-unlink 守卫在真机文件系统上失效（15s 窗口 vs 事件滞后），**这是致命项**，立即 `strm_reverse_delete=false` 并升级为代码缺陷。  
**冲突判读**：先恢复：`cp "$EVID/t1-a.strm.bak" "$TEST_OUT/t1-a.strm"`（并在云端把 t1-a.mp4 从回收站恢复）。

---

### 阶段 4 · 闭环验证（20 min，无删除风险）

**目标**：验证 SC-1 的两条生成通道（单文件即时 + 空闲全量兜底），并观察 C6。

```bash
# 4-1 开启生成侧
post save_config '{"upload_generate_strm":true}'

# 4-2 再造一个媒体（不造侧车，控制变量）
dd if=/dev/urandom of="$TEST_SRC/t2-b.mp4" bs=1024 count=64 status=none
ls -l --time-style=full-iso "$TEST_SRC" | tee "$EVID/p4-files.txt"

# 4-3 触发上传：走 watcher（≥120s，避免 upload_sweep 扫 link - other）
#     如需确定性，可改用 upload_once 到主 cid（source 必须是 link，才能保留「测试触发链/」前缀）
# post upload_once "{\"source\":\"$BASE/link\",\"target_cid\":\"$CLOUD_CID\",\"target_path\":\"/\"}"
for i in $(seq 30); do idle && break; sleep 10; done

# 4-4 观测两条通道
tail -n 300 "$D/app.log" | grep -E "已上传 t2-b|STRM 同步任务已入队|上传后自动 STRM 同步" | tee "$EVID/p4-log.txt"
get strm_job | tee "$EVID/p4-job.json"
ls -l --time-style=full-iso "$TEST_OUT" | tee "$EVID/p4-out.txt"
jq -r 'to_entries[] | "\(.key)\t\(.value.pickcode)"' "$D/p115assistant_strm_records.json" | grep t2-b | tee "$EVID/p4-record.txt"
```

**判定**

- 上传成功（`p4-log.txt` 有 `已上传 t2-b.mp4`）→ **5–15s 内** `$TEST_OUT/t2-b.strm` 出现（单文件通道）。
- 队列清空后 5s 防抖 → `p4-log.txt` 出现 `STRM 同步任务已入队`（兜底通道）；若**没有**这行而 `p4-job` 也空 → 记 **C6**（`_strmBusy`/风控丢弃且不补跑）。
- `p4-record.txt` 的 pickcode 与云端 `disk_list?cid=$CLOUD_CID` 里同名文件的 pickcode 一致。
- 不出现重复 .strm（`ls | grep -c t2-b.strm` == 1）。

**出现即停**：出现两个 t2-b 相关 .strm / 生成到 `Strm/` 根而不是 `Strm/测试触发链/` → SC-1 相对路径映射异常，停止并留档。

---

### 阶段 5 · 节奏与风控（20 min，无删除风险）

```bash
# 本阶段测"上传节奏"，同样需要单边 → 先关生成侧（阶段 4 曾打开）
post save_config '{"upload_generate_strm":false}'
post save_config '{"upload_risk_profile":"aggressive","rate_limit_profile":"fast"}'
# 造 10 个 32KB 测试文件，走子目录 cid（不触发 STRM）
for n in $(seq -w 1 10); do dd if=/dev/urandom of="$TEST_SRC/t3-$n.mp4" bs=1024 count=32 status=none; done
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 60); do idle && break; sleep 10; done
get upload_status | tee "$EVID/p5-status.json"
grep -E "风控|批间暂停|已上传 t3-" "$D/app.log" | tail -40 | tee "$EVID/p5-log.txt"
```

**判定**

- 文件间隔 ≈1.5s、每 20 个批间暂停 5s（`p5-log.txt` 时间戳可验）。
- 若风控触发：`p5-status.json` 的 `risk.limited=true`、`app.log` 有 `暂停上传 70 秒`、`history` 有 `风控触发`；冷却结束后自动恢复（再跑一次 `upload_once` 能成功）。
- 期间 `strm_job` 若因风控异常退出：记录 `job.state=error` + `message`，并确认 `removed==0`（异常中止不进入清理 = 安全行为）。

**复位**：`post save_config '{"upload_risk_profile":"<原值>","rate_limit_profile":"<原值>"}'`（原值取 `$EVID/cfg-*.json`）。`upload_generate_strm` 保持 false，由阶段 8 之后的复位统一恢复。

---

### 阶段 6 · 端口与播放地址（15 min，无删除风险，需盯人）

```bash
# 6-1 记录原值
OLDPORT=$(get get_config | jq -r '.data.relay_port'); echo "OLDPORT=$OLDPORT"
OLDURL=$(get get_config | jq -r '.data.strm_base_url'); echo "OLDURL=$OLDURL"

# 6-2 选一个空闲端口（先确认未被占用）
NEWPORT=13667; ss -ltn | grep -q ":$NEWPORT " && echo "端口被占，换一个" || echo "端口可用"
post save_config "{\"relay_port\":$NEWPORT}"
sleep 5
curl -s -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$NEWPORT/" | tee "$EVID/p6-newport.txt"
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-after.txt"     # 端口应为 13667

# 6-3 故意改到被占用端口（先占住 13668）
python3 -c "import socket,time;s=socket.socket();s.bind(('0.0.0.0',13668));s.listen(1);time.sleep(120)" &
sleep 1
post save_config '{"relay_port":13668}' | tee "$EVID/p6-conflict-save.json"
sleep 5
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-conflict.txt"   # 已改为 13668
curl -s -m 3 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:13668/" | tee "$EVID/p6-conflict-curl.txt"

# 6-4 复位端口
post save_config "{\"relay_port\":$OLDPORT}"; sleep 5
curl -s -m 3 -o /dev/null -w '%{http_code}\n' "http://127.0.0.1:$OLDPORT/"

# 6-5 strm_base_url 只取 host
post save_config '{"strm_base_url":"https://nas.example.com:8443/foo"}'
sleep 5
head -c 200 "$TEST_OUT/t2-b.strm" | tee "$EVID/p6-strm-baseurl.txt"
post save_config "{\"strm_base_url\":\"$OLDURL\"}"
```

**判定**

- 6-2：新端口有响应；`.strm` 内端口同步变为 13667（<10s）。
- 6-3：`p6-conflict-save.json` 的 `message` 含"绑定失败…重启后生效"；`.strm` **已经**被改成 13668 但该端口不可用 → **复现 C7**（配置不回滚）。
- 6-5：`.strm` 内 host 变为 `nas.example.com`、端口仍是 `relay_port`、协议仍是 `http` → **复现 C8**。
- 复位后 `get strm_status.data.base_url` 回到原值。

**出现即停**：复位后旧端口无响应 → 立即重启应用（`systemctl restart` 或应用中心重启），这是 C7 的残留态。

---

### 阶段 7 · 签到与通知（10 min，无删除风险）

```bash
# 7-1 把时段包住当前时刻（取当前 HH:MM 前后各 30 分钟，跨午夜时用 finish<begin 形式）
NOW=$(date +%H:%M); echo "NOW=$NOW"
post save_config "{\"checkin_enabled\":true,\"checkin_time_range\":\"00:00-23:59\",\"checkin_notify\":true}"
sleep 70
get history | jq -r '.data.items[] | select(.type=="checkin") | "\(.ts)\t\(.ok)\t\(.detail)"' | head -3 | tee "$EVID/p7-checkin.txt"
grep -E "每日签到|签到" "$D/app.log" | tail -10 | tee "$EVID/p7-log.txt"

# 7-2 手动再点一次，观察是否重复通知/是否被"今日已签到"拦住
post checkin_now '{}' | tee "$EVID/p7-manual.json"

# 7-3 非法时段：API 直传（后端零校验）
post save_config '{"checkin_time_range":"abc"}' | tee "$EVID/p7-invalid-save.json"
# 之后 2 分钟内不应再出现任何签到日志
sleep 120; tail -n 50 "$D/app.log" | grep -c "每日签到" | tee "$EVID/p7-invalid-count.txt"

# 7-4 复位
post save_config '{"checkin_time_range":"06:00-09:00","checkin_enabled":false}'
```

**判定**

- 7-1：出现 1 条 `type=checkin` 记录（或 `今日已签到，跳过`）；飞书群收到 0 或 1 条（取决于"今日是否已签"）。
- 7-2：`p7-manual.json` 返回 `今日已签到` 或签到成功；若发第二条飞书 → 记 **C11 无去重**。
- 7-3：`p7-invalid-save.json.success==true`（**后端接受非法值**）且 `p7-invalid-count.txt==0` → **复现 C10**。
- 7-4 后 `get get_config` 的时段回到 06:00-09:00。

**出现即停**：70s 内出现多条签到（说明 `_checkinCheckedDate` 去重失效）→ 立即 `checkin_enabled=false`。

---

### 阶段 8 ·【危险】删源（20 min，必须盯人）

**前置（逐条确认，缺一不进）**

1. 阶段 0–7 全绿；
2. `overlap.txt` 为空（上传源与 `Strm` 无交集）；
3. `upload_generate_strm=false`（避免闭环干扰）；
4. `strm_reverse_delete=false`（**绝对**）；
5. `find "$TEST_SRC" -name '*.nfo' -o -name '*.srt' | grep -v '^$'` 的结果**全部是**本次测试自造文件（t1-*/t2-*）。

```bash
post save_config '{"upload_delete_source":true}'
# 造 3 个测试媒体（可重建）
for n in a b c; do dd if=/dev/urandom of="$TEST_SRC/t4-$n.mp4" bs=1024 count=32 status=none; done
cp -a "$TEST_SRC" "$EVID/t4-backup"          # 备份：删了也能还原
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 40); do idle && break; sleep 10; done
ls -l "$TEST_SRC" | tee "$EVID/p8-after.txt"
grep -E "已上传 t4-|已删除源文件 t4-|上传失败 t4-" "$D/app.log" | tail -20 | tee "$EVID/p8-log.txt"
jq -r 'to_entries[] | "\(.key)\t\(.value.pickcode)"' "$D/p115assistant_upload_records.json" | grep t4- | tee "$EVID/p8-records.txt"

# 中途取消子测试（可选）：再放 t4-d，提交后 3s 内 task_cancel，验证"未上传不删源"
post save_config '{"upload_delete_source":false}'   # 无论结果，先关
```

**判定**

- `p8-log.txt` 中每个 `已删除源文件 t4-x` **必须**紧跟对应的 `已上传 t4-x`（先账本后删源）。
- `p8-records.txt` 条数 == 删除条数（账本不丢）。
- 取消子测试：`t4-d` 仍在本地（未上传成功就不删）。
- `.nfo/.srt` **未**被删除（本阶段没有上传侧车的场景；若被删 → DC-2 路径被触发，立即停）。

**出现即停**：出现"删了源但账本无记录"或"上传失败还删了源" → 立即 `upload_delete_source=false` + `task_cancel`，按致命缺陷上报。

---

### 阶段 9 ·【危险】反向删除 · 事件级（25 min，必须盯人）

**前置**

1. `upload_delete_source=false`、`upload_generate_strm=false`（双删风险隔离）；
2. 云端 `已整理/测试触发链` 内容清单已确认**只含测试文件**：
   ```bash
   get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | "\(.id)\t\(.name)\t\(.size)\t\(.pickcode)"' | tee "$EVID/p9-cloud-before.txt"
   ```
   清单里若有无法确认归属的媒体，**本阶段改用手工新造的测试媒体**（先上传一个 `t5-x.mp4` 到该子目录）。
3. 本地 `$TEST_OUT` 备份：`tar -czf "$EVID/p9-local-before.tgz" -C "$TEST_OUT" .`

```bash
# 9-1 开启（记录基准）
post save_config '{"strm_reverse_delete":true}'; sleep 3
get strm_delete_status | tee "$EVID/p9-status-on.json"
jq -r '.data.baseline_at' "$EVID/p9-status-on.json" | tee "$EVID/p9-baseline.txt"

# 9-2 事件级单删：删一个 .strm（对应测试媒体）
ls "$TEST_OUT" | head -5
rm -f "$TEST_OUT/t2-b.strm"          # 若无 t2-b.strm，用任一属于测试媒体的 .strm
sleep 15
cat "$D/strm_delete_tombstones.json" | jq 'to_entries | map({k:.key, origin:.value.origin, armed:.value.armed, state:.value.state, pc:.value.pickcode})' | tee "$EVID/p9-tombstones.json"
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | "\(.name)"' | tee "$EVID/p9-cloud-after.txt"
grep -E "反向删除|删除 1 个媒体" "$D/app.log" | tail -10 | tee "$EVID/p9-log.txt"

# 9-3 恢复竞态：先造一对新的（t6），再做「移走→300ms 内移回」→ 应不出墓碑、不删云端
dd if=/dev/urandom of="$TEST_SRC/t6.mp4" bs=1024 count=32 status=none
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 30); do idle && break; sleep 10; done
post strm_sync '{}'; for i in $(seq 60); do get strm_job | jq -e '.data.job.state=="done"' >/dev/null 2>&1 && break; sleep 10; done
mv "$TEST_OUT/t6.strm" "$TEST_OUT/t6.strm.tmp"
sleep 0.1
mv "$TEST_OUT/t6.strm.tmp" "$TEST_OUT/t6.strm"      # 300ms 去抖窗口内放回
sleep 10
grep -c 't6.strm' "$D/strm_delete_tombstones.json" | tee "$EVID/p9-restore-race.txt"   # 期望 0
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | select(.name=="t6.mp4") | .pickcode' | tee "$EVID/p9-restore-cloud.txt"

# 9-4 无论结果，先关
post save_config '{"strm_reverse_delete":false}'
```

**判定**

- 9-2：15s 内出现 1 条 `origin=watch`、`armed=true` 的墓碑；云端同名媒体消失（`p9-cloud-after.txt` 少了对应项）；`app.log` 有 `反向删除：删除 1 个媒体 + N 个附属，目录 M 个`。
- 附属判定：同名 `.nfo/.srt/.jpg` 与媒体一起进回收站（`history` detail 里的 `N 个附属`）。
- 目录级联：若该目录只剩空壳，`目录 M 个` ≥1；**映射源根目录绝不删**。
- 9-3（若执行）：`get strm_delete_status.data.tombstones` 归零、`strm_delete_intents.json` 该条被撤销（`revived`）、云端文件仍在。

**出现即停**：墓碑数 > 5（说明不是单删而是批量）→ 立即 `strm_reverse_delete=false`，保存 3 个 json 与日志。

---

### 阶段 10 ·【危险】批量消失 vs 整目录消失（20 min，必须盯人）

**目的**：一次验证 C1 的两面——① 整目录消失走扫描级（应安全进 `pending_confirm`）；② 目录内 .strm **成批消失**走事件级（预期会批量删云端，即缺陷现场）。

```bash
# 10-0 门禁：$TEST_OUT 里每个 .strm 都必须能对上"已知测试媒体"
ls "$TEST_OUT"/*.strm | tee "$EVID/p10-local-strm.txt"
cat "$EVID/p9-cloud-before.txt" | tee "$EVID/p10-cloud-before.txt"
# 人工核对：p10-local-strm.txt 的每一项，其基名（去 .strm）必须出现在 p10-cloud-before.txt 的 name 列，
# 且该 name 只能是 t1-/t2-/t4-/t5-/t6-/trigger_test 开头。任何一项对不上 → 本阶段不执行。

post save_config '{"strm_reverse_delete":true}'; sleep 3
# 10-A 整目录消失（安全侧）：移出监听根，避免 .strm 以新路径重新被扫到
mv "$TEST_OUT" "$EVID/p10-bak"          # 目录本身被移走
sleep 40                                 # 2 个轮询周期以上
jq '.data.tombstones' <(get strm_delete_status) | tee "$EVID/p10a-tombstones.json"
cat "$D/strm_delete_tombstones.json" | jq 'length' | tee "$EVID/p10a-count.txt"
get "disk_list?cid=$SUB_CID" | jq -r '.data.items | length' | tee "$EVID/p10a-cloud-count.txt"
mv "$EVID/p10-bak" "$TEST_OUT"          # 立刻放回
sleep 15
get strm_delete_status | jq '.data.tombstones' | tee "$EVID/p10a-after-restore.json"

# 10-B 目录内成批消失（缺陷侧）
mkdir -p "$TEST_OUT/.hidden"
ls "$TEST_OUT"/*.strm | head -5
mv "$TEST_OUT"/*.strm "$TEST_OUT/.hidden"/ 2>/dev/null
sleep 20
jq '.data.tombstones' <(get strm_delete_status) | tee "$EVID/p10b-tombstones.json"
cat "$D/strm_delete_tombstones.json" | jq 'length' | tee "$EVID/p10b-count.txt"
get "disk_list?cid=$SUB_CID" | jq -r '.data.items | length' | tee "$EVID/p10b-cloud-count.txt"
grep -c "反向删除：" "$D/app.log" | tee "$EVID/p10b-delete-count.txt"

# 10-C 熔断 + 回滚
post save_config '{"strm_reverse_delete":false}'
mv "$TEST_OUT/.hidden"/*.strm "$TEST_OUT"/ 2>/dev/null; rmdir "$TEST_OUT/.hidden" 2>/dev/null
get strm_delete_status | jq '.data.tombstones' | tee "$EVID/p10c-tombstones.json"
```

**判定**

| 子项 | 预期（当前实现） | 结论 |
|---|---|---|
| 10-A 整目录 mv | 墓碑 **0**；40s 后 `pending_confirm` 可能有（扫描级）；云端**不变** | 安全（`_onWatchEvent` 过滤非 `.strm` 文件名 + 扫描级守卫） |
| 10-B 目录内批量 mv | 每个 .strm 一条 `origin=watch, armed=true` → 云端对应媒体被删，200/轮 | **复现 C1 缺陷**：无根目录守卫、无批量冷却 |
| 10-C 关闭后 | 墓碑保留但不执行；`pending` 不再增长 | 熔断有效 |

**出现即停**：10-B 删除条数 > 3 且仍在增长 → 立即关闭开关（`_processTombstone` 见 `off` 即停手），把 `strm_delete_tombstones.json`、`app.log`、云端 `disk_list` 差异全部留档。
**回滚**：从 115 回收站恢复被删的测试媒体；本地 `.strm` 已还原。

---

### 阶段 11 ·【危险】reupload × 反向删除（20 min，必须盯人）

**前置**：只在 `已整理/测试触发链` 内；`upload_delete_source=false`；`upload_generate_strm=false`；手边有回收站入口。

```bash
# 11-1 造一对：本地 t7.mp4（内容 A）已上传 → 记录 pickcode P1
dd if=/dev/urandom of="$TEST_SRC/t7.mp4" bs=1024 count=32 status=none
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 30); do idle && break; sleep 10; done
P1=$(jq -r 'to_entries[] | select(.key|endswith("t7.mp4")) | .value.pickcode' "$D/p115assistant_upload_records.json"); echo "P1=$P1"

# 11-2 云端替换成同名不同内容（115 网页端删掉再上传一个同名 t7.mp4 → 新 pickcode P2）
#      或用 disk_delete + 手传；此处由运维在网页端完成，记录 P2
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | select(.name=="t7.mp4") | .pickcode' | tee "$EVID/p11-p2.txt"

# 11-3 触发身份冲突 + reupload（注意：reupload 只负责"删远端 + 清记录"，重传发生在下一轮）
post save_config '{"upload_conflict_policy":"reupload"}'
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 30); do idle && break; sleep 10; done
grep -E "身份冲突|删除远端并重传" "$D/app.log" | tail -5 | tee "$EVID/p11-log.txt"
# 第二轮：本地是权威，重新上传 → 拿到新 pickcode P3（同名 t7.mp4）
post upload_once "{\"source\":\"$TEST_SRC\",\"target_cid\":\"$SUB_CID\",\"target_path\":\"/测试触发链\"}"
for i in $(seq 30); do idle && break; sleep 10; done
P3=$(get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | select(.name=="t7.mp4") | .pickcode'); echo "P3=$P3"
jq -r 'to_entries[] | select(.key|endswith("t7.mp4")) | .value.pickcode' "$D/p115assistant_upload_records.json" | tee "$EVID/p11-p3.txt"

# 11-4 生成 .strm 后删掉它，观察是否按名误删"新文件"
post strm_sync '{}'; for i in $(seq 60); do get strm_job | jq -e '.data.job.state=="done"' >/dev/null 2>&1 && break; sleep 10; done
post save_config '{"strm_reverse_delete":true}'; sleep 3
rm -f "$TEST_OUT/t7.strm"; sleep 15
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | select(.name=="t7.mp4") | .pickcode' | tee "$EVID/p11-after.txt"
cat "$D/strm_delete_tombstones.json" | jq 'to_entries | map({pc:.value.pickcode, name:.value.name})' | tee "$EVID/p11-tombstones.json"

post save_config '{"strm_reverse_delete":false,"upload_conflict_policy":"ask"}'
```

**判定**

- 11-3：第一轮日志出现 `身份冲突已按默认策略删除远端并重传`（远端 P2 进回收站，记录被清）；第二轮上传后账本与云端都是 **P3**（`p11-p3.txt` 与 `P3` 一致，二者都 ≠ P1）。
- 11-4：`.strm` 里仍是 P1，云端是 P3。删除 `.strm` 后：
  - **通过（预期正确）**：`_deleteTrackedEntry` 报 `absent`（P1 不存在即视为已删），云端 P3 **仍在**（`p11-after.txt` 非空）。
  - **失败（复现 C2）**：`p11-after.txt` 为空 / P3 消失 → 按名兜底匹配误删。
- 墓碑 `pc` 字段为 P1（旧），可与云端 P3 对比留证。

**出现即停**：P2 被删 → 立刻关开关 + 回收站恢复 + 记录为致命缺陷。

---

### 阶段 12 · 复位与验收（20 min）

```bash
# 12-1 全部键回基线（从 $EVID/cfg-*.json 取原值）
post save_config '{"enabled":true,"upload_delete_source":false,"strm_reverse_delete":false,
  "upload_generate_strm":<原值>,"strm_incremental":<原值>,"strm_copy_sidecar":<原值>,
  "upload_conflict_policy":"<原值>","upload_risk_profile":"<原值>","rate_limit_profile":"<原值>",
  "checkin_enabled":<原值>,"checkin_time_range":"06:00-09:00","checkin_notify":true,
  "relay_port":<原值>,"strm_base_url":"<原值>"}'
sleep 5
# 注：feishu_* 不要传空值（空=保持）；enabled 保持测试前状态

# 12-2 清本地测试数据
rm -f "$TEST_OUT"/t*.strm "$TEST_OUT"/t*.nfo "$TEST_OUT"/t*.srt
rm -rf "$TEST_SRC"/t* "$TEST_SRC"/*.mp4 "$TEST_SRC"/*.nfo "$TEST_SRC"/*.srt
ls -la "$TEST_SRC" "$TEST_OUT" | tee "$EVID/after-clean-local.txt"

# 12-3 清云端测试数据（115 网页端删 已整理/测试触发链 下的 t*，进回收站，再由运维决定是否清空回收站）
get "disk_list?cid=$SUB_CID" | jq -r '.data.items[] | .name' | tee "$EVID/after-clean-cloud-before.txt"

# 12-4 账本残留（测试条目）
jq -r 'to_entries[] | select(.key|test("t[0-9]-")) | .key' "$D/p115assistant_upload_records.json" | tee "$EVID/leftover-upload.json"
jq -r 'to_entries[] | select(.key|test("t[0-9]")) | .key' "$D/p115assistant_strm_records.json" | tee "$EVID/leftover-strm.json"
jq -r 'to_entries[] | select(.key|test("t[0-9]")) | .key' "$D/strm_delete_tombstones.json" | tee "$EVID/leftover-tombstones.json"

# 12-5 最终态
idle && jidle && revoff && echo "IDLE-OK"
get get_config > "$EVID/cfg-final.json"
sha256sum "$D/p115assistant_config.json" | tee -a "$EVID/config.sha256"
djiff=$(diff <(jq -S . "$EVID/cfg-$(ls "$EVID" | grep -o 'cfg-[0-9-]*\.json' | head -1)") \
             <(jq -S . "$EVID/cfg-final.json")) ; echo "$djiff" | tee "$EVID/cfg-diff.txt"
```

**验收**

- `idle && jidle && revoff` 全真；`cfg-diff.txt` 只包含允许的差异（`upload_delete_source: true→false` 与测试期间临时改动的键），其余必须一致。
- 云端 `已整理/测试触发链` 下无 `t*` 残留（或已进回收站待清空）。
- 本地两个测试目录回到阶段 0 的状态（`diff` `testdirs-before.txt`）。
- 应用静置 10 分钟：无新增墓碑、无自动删除、无风控。

---

## 7 隔离设计（用现有测试目录，不新建）

### 7.1 两条测试通道（都基于现有目录，零映射改动）

| 通道 | 路径 | 触发方式 | 会不会生成 .strm | 用途 |
|---|---|---|---|---|
| **A 闭环通道** | `link/测试触发链` → 云端 `已整理/测试触发链` → `Strm/测试触发链` | `upload_once` 到主 cid（source=`link`）或等 watcher（≥120s） | **会**（SC-1） | 阶段 4 验证闭环 |
| **B 单边通道** | 同上本地目录 | `upload_once` 到 `已整理/测试触发链` 的**子目录 cid** | **不会**（cid 不匹配映射源） | 阶段 1/5/8/11 的上传测试 |

### 7.2 路径不重叠的三道校验（每阶段开始前跑）

```bash
# ① 实体路径双向包含检查（realpath 解软链）
for s in "$BASE/link" "$BASE/link - other" "$TEST_SRC"; do
  for t in "$BASE/Strm" "$TEST_OUT"; do
    rs=$(readlink -f "$s"); rt=$(readlink -f "$t")
    case "$rs/" in "$rt"/*) echo "OVERLAP $s in $t";; esac
    case "$rt/" in "$rs"/*) echo "OVERLAP $t in $s";; esac
  done
done
# ② 深度检查：source 不允许等于/浅于 BASE
get get_config | jq -r '.data.upload_mappings[] | "\(.name)\t\(.source)"' | while IFS=$'\t' read -r n p; do
  [ "$(readlink -f "$p")" = "$(readlink -f "$BASE")" ] && echo "DANGER 父目录映射: $n"
done
# ③ 云端隔离：确认 strm_mappings[].source_cid 与 upload_mappings[].target_cid 的取值集合
get get_config | jq '{u:[.data.upload_mappings[].target_cid]|unique, s:[.data.strm_mappings[].source_cid]|unique}'
```

① 必须无输出；② 必须无输出；③ 两个集合相同是**现状（SC-1）**，记录即可，不做改动。

### 7.3 测试文件规范

| 项 | 规范 |
|---|---|
| 体积 | 32–64 KB（`dd if=/dev/urandom bs=1024 count=32/64`），随机字节 → 不会秒传，走真实上传路径 |
| 命名 | `t<阶段号>-<序号>.<ext>`（`t1-a.mp4`、`t3-01.mp4`、`t7.mp4`），全局可检索 |
| 数量 | 单阶段 ≤ 10 个；总 ≤ 30 个 |
| 层级 | 只放在 `link/测试触发链` 一层，不建子目录（避免 SC-1 相对路径放大） |
| 侧车 | 仅在需要测侧车时造 `.nfo/.srt`，且与媒体同名 |
| 可重建 | 每个阶段先把目录 `cp -a` 到 `$EVID/`，删了能还原 |

### 7.4 危险项"删不到真实文件"的五层保证

1. **本地层**：测试文件全在 `link/测试触发链`，与 `data`/`data - other`/`Strm` 无交集；`/vol1` 无快照，删除不可逆 → 因此每阶段先备份（`cp -a` / `tar`）。
2. **云端层**：反向删除的最坏半径 = 映射源目录（`_deleteTrackedEntry` 有 `outside_mapping_source` 守卫，源根永不删）。测试只在 `已整理/测试触发链` 子目录内操作，最坏结果是删掉测试子目录 → 115 回收站可恢复。
3. **通道层**：`upload_delete_source` 与 `strm_reverse_delete` **永不同阶段开启**（DC-3），杜绝"本地删了、云端也删了"的双删态。
4. **只读预演层**：阶段 2 之前可先给 `$TEST_OUT` 设只读（`chmod a-w`）跑一次 `strm_sync`，确认"写失败只计数、不误判"后再放写；这一步可选，但首次在新环境执行时推荐。
5. **熔断层**：通用停止口令（§6.0）在终端常驻；危险阶段前先把 `strm_reverse_delete=false` 与 `task_cancel` 两条命令各试一次，确认随手可用。

---

## 8 判定与留档规范

每阶段在 `$EVID/pN-report.md` 写一张固定表：

| 字段 | 内容 |
|---|---|
| 阶段 / 时间窗 | `P8 / 14:02–14:26` |
| 变量 | 改了哪些键、从什么值到什么值（逐字） |
| 操作 | 实际执行的命令（可复制） |
| 观测 | 每个判据的实测值（贴 jq 输出或文件行） |
| 结论 | 通过 / 冲突（代码缺陷）/ 冲突（配置约束）/ 预期行为需写进 UI 提示 |
| 证据 | `$EVID/` 下的文件名 + `app.log` 行号 |
| 是否阻断下一阶段 | 是/否 + 理由 |

**冲突定性三分法（必须三选一，不许写"疑似"）**

1. **代码缺陷**：代码行为与设计意图/文案不符，需改代码或加守卫（例：C1 无批量冷却、C2 按名兜底、C4 分页静默、C6 丢弃不补跑、C10 零校验、C7 不回滚）。
2. **配置约束**：代码行为正确，但需要约束使用方式（例：DC-1 父目录、DC-2 产物目录、DC-3 双删组合）。
3. **文案/提示缺失**：行为可接受，但 UI 未告知（例：C8 base_url 只取 host、C9 `enabled` 连带停签到、C11 通知只覆盖签到）。

**日志关键字（`grep` 用）**

`已上传` `秒传` `已删除源文件` `上传失败` `【风控】` `STRM 同步任务已入队` `[STRM] 删除失效 STRM` `反向删除：删除` `已记录删除意图` `删除意图保护` `302 中转端口` `每日签到` `飞书通知发送失败` `身份冲突` `身份冲突已按默认策略`

---

## 9 预估

| 轮次 | 阶段 | 纯执行 | 说明 |
|---|---|---|---|
| 第 1 轮（无删除风险） | 0–7 | **约 2 h 15 min** | 0:15 / 1:20 / 2:20 / 3:15 / 4:20 / 5:20 / 6:15 / 7:10 |
| 第 2 轮（危险，必须盯） | 8–12 | **约 1 h 45 min** | 8:20 / 9:25 / 10:20 / 11:20 / 12:20 |
| 合计 | 13 阶段（0–12） | **约 4 小时** | 含风控冷却 70s×N、同步等待、轮询等待；不含排障与写报告 |
| 含排障与留档 | — | **约 1 天** | 建议分两天：第 1 轮跑完回看，第 2 轮单独排期 |

**必须有人盯（实时看屏幕）**：阶段 8（删源）、9（反向删除事件级）、10（批量消失）、11（reupload 误删）、6（端口重绑）。其余可跑完回看。

---

## 10 必须改代码才能验证/修复的项

| # | 项 | 现状 | 不改代码的后果 |
|---|---|---|---|
| W1 | `_getOpenDirList` 分页"静默部分成功"（C4） | `batch.length===0` 直接 `return items`，不校验 `count` | 只能靠构造大目录/注入故障碰运气；一旦发生就是删错云端文件 |
| W2 | 事件级删除缺"根目录仍可读"守卫与批量冷却（C1） | `_handleSettledPath` 仅 300ms 存在性复核 | 批量 rm/mv 直接变成批量云端删除；无法用"熔断前拦截"来验证修复 |
| W3 | 反向删除按文件名兜底匹配（C2） | pickcode 找不到 → 按 name 命中 | 同名替换后误删新文件，只能验证"会发生"，无法验证"已修" |
| W4 | `_scheduleUploadStrmSync` 遇 busy/风控丢弃不补跑（C6） | 直接 `return` | 上传后 .strm 缺失且无重试，只能记录现象 |
| W5 | `strm_base_url` 语义（C8） | 只取 host，端口/协议不可配 | 只能验证"现状与文案不符"，无法验证"域名+端口可用" |
| W6 | `checkin_time_range` 后端零校验（C10） | 非法值静默永不签到 | 只能记录"静默失效"，无法验证"被拒绝" |
| W7 | `relay_port` 重绑失败不回滚（C7） | 配置已落库，仅提示 | 只能验证"会留下不可达端口"，无法验证"回滚" |

> W1/W2/W3 建议**先加代码再上真机**：它们的失败模式是删数据，而当前实现只会"如实执行"错误决定。

---

## 11 建议在 UI 上直接禁止的组合

| # | 组合 | 拦截理由 | 建议形态 |
|---|---|---|---|
| B1 | `upload_delete_source=true` 且任一 `upload_mappings[].source` 与任一 `strm_mappings[].target_dir` 重叠（含父子） | DC-2/DC-3 死循环 + 本地无回收站 | 保存映射/开关时 `realpath` 双向比对，命中直接拒绝并提示具体目录 |
| B2 | `upload_delete_source=true` 且 source 等于或浅于 `/vol1/1000/媒体库` | DC-1 一次卷入 5000+ 条目 | 拒绝保存 + 提示"请选择具体子目录" |
| B3 | `upload_delete_source=true` 与 `strm_reverse_delete=true` 同时为真 | DC-3 双删态（本地删 + 云端删） | 二次确认 + 红色警示，或直接互斥 |
| B4 | `upload_conflict_policy=reupload` 且 `strm_reverse_delete=true` | C2 会误删刚重传的文件 | 在 W3 修复前禁止组合 |
| B5 | `relay_port` 落在 fnOS 网关/常驻端口 | C7 全库播放失效且不回滚 | 保存前 `ss -ltn` 探测，占用直接拒绝 |
| B6 | `enabled=false` 且 `checkin_enabled=true` | C9 签到被连带停掉 | 提示"关闭启用会同时停止每日签到" |
| B7 | `strm_base_url` 里含端口或 `https://` | C8 端口/协议被静默忽略 | 输入即提示"仅 host 生效，端口由播放代理端口决定" |
| B8 | `upload_source` 内出现 `*.strm` | SC-1 闭环下的产物回流 | 保存时扫描一层，提示"该目录含 STRM 产物" |

---

## 附录 A：观测表达式速查

```bash
# 全局空闲
get upload_status | jq -e '.data.active==false and .data.pending==0'
get strm_job      | jq -e '.data.job==null and .data.queue==0'
# 反向删除状态
get strm_delete_status | jq '.data | {enabled, running, interval_s, snapshot_count, tombstones, baseline_at}'
# 待确认队列（扫描级，不会自动执行；结构 {total, items:[…]}）
get strm_delete_status | jq '.data.confirm_queue.total'
get strm_delete_status | jq -r '.data.confirm_queue.items[]? | "\(.path)\t\(.name)\t\(.pickcode)\t\(.miss_count)"'
# 反向删除结果计数
get strm_delete_status | jq '.data.last_result'
# 任务进度
get strm_job | jq '.data.job | {id,state,phase,added,updated,removed,skipped,errors,dirsScanned,filesFound}'
# 上传风控
get upload_status | jq '.data.risk | {limited,remaining_ms,message,profile_name}'
# 监听状态（30s 轮询是否在跑、几个映射）
get watcher_status | jq '.data | {enabled,running,has_mappings}'
# 影子账本
get shadow_report | jq '.data | {generated_at, items_total, source_counts, weak_anchor_ratio: .weak_anchor.ratio}'
# 日志尾部（返回 {lines:[{t,l,y,x}]}）
get "log_tail" | jq -r '.data.lines[] | "\(.t)\t\(.l)\t\(.y)\t\(.x)"'
```

## 附录 B：账本字段速查（判读冲突时必看）

| 文件 | 关键字段 | 判读 |
|---|---|---|
| `p115assistant_upload_records.json` | `pickcode`、`method`、`size`、`mtime` | pickcode 变了 = 云端被替换（C2 前置） |
| `p115assistant_strm_records.json` | `path`、`pickcode`、`mapping_id`、`synced_at` | pickcode 与上传记录不一致 = 投影过期（C2/C4） |
| `strm_delete_intents.json` | `state`(pending/deleted/absent/unresolved/failed)、`source`(watch/scan/tombstone/sync)、`last_error` | `state=absent` 多 = 空删；`unresolved` = 坐标解析不出（不调 115） |
| `strm_delete_tombstones.json` | `origin`(watch/snapshot)、`armed`、`state`、`attempts` | `origin=watch & armed=true` 数量陡增 = C1/C10 |
| `strm_watch_snapshot.json` | `seen_at`、`miss_count`、`mapping_id` | `miss_count>=2` = 扫描级待确认（E2） |
| `strm_delete_baseline.json` | `baseline_at`、`reason`(start/enable) | `reason=enable` 说明刚被显式开启（不追认历史） |
