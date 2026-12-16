# p115assistant 交接文档（版本以 `VERSION` 为准）

> 路径约定：源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。
> 本文 `server/…`、`ui/…` 均相对源码根；`www/…` 为部署后路径。
>
> 更新于 2026-12-10，当前功能版本以 `apps/p115assistant/VERSION` 为准。此前版本缺整层任务链，本版重写。
>
> **时效提示**：本文「五证据自动删除」（§ 多处）描述的是 2026-12-14 **之前**的机制；`_autoDeleteVerdict` 已移除，当前删除路径不再经过证据判定（以 [`architecture.md`](architecture.md) §8.6 为准）。「两份待办文档打架」也已并入 `docs/open-items.md`。

---

## 1. 这是什么

fnOS 上的 115 网盘助手，单个 Node 进程、零第三方依赖：

- 上传本地目录到 115（支持秒传、断点续跑、身份冲突处理）
- 从云端目录生成 `.strm` 播放文件（含字幕/刮削侧车）
- 反向删除：本地 `.strm` 被删 → 云端媒体进回收站
- 302 中转播放、每日签到、飞书通知、查重

**部署形态**：纯热更。代码在 `[部署] /vol1/@appcenter/p115assistant/`，数据在 `[数据] /vol1/@appdata/p115assistant/`，进程用 `node main.js --socket … --data … --log …` 启动。

**版本双轨**：功能版本（以 `VERSION` 为准）与安装包版本（恒 1.0.1）。日常只升功能版本。

---

## 2. 五分钟上手

1. 读 `server/main.js`（856 行）——路由表在 60–110 行，所有 HTTP action 一目了然。
2. 读 `server/server.js` 的类结构——单文件 10532 行，按注释分区：配置 → STRM 同步 → 反向删除 → 上传 → 查重 → 签到 → 调度。
3. 跑测试：`node --test tests/*.test.js`（94 个测试文件；通过项数以实际输出为准）。
4. 看线上状态：`GET /api/v1/.../strm_delete_status` 与 `status`，里面有反向删除、事务、待重建、自动删除轮次。

**别做的事**：不要在 `[部署]` 目录直接改代码（热更会覆盖）；不要手工改 `[数据]` 里的 JSON（有原子写与校验）；不要在没有备份的情况下动 `strm_records.json`。

---

## 3. 四条主任务链

### 3.1 上传链

```
FileWatcher（30s 轮询 + 事件）
  → 稳定期判定 → UploadWorker.submit
    → 扫描本地目录（脏集合 + 目录状态决定扫多少）
      → 逐文件 uploadFile（秒传/上传，1 QPS 限流）
        → 成功后写 upload_records + 脏集合移除
          → 生成 .strm（可选）→ 删源（可选）
```

关键点：
- 身份冲突三种策略：`ask` 挂清单、`adopt` 采用远端、`reupload` 删远端重传。
- `reupload` 与反向删除**可以共存**（当前已解除互斥），靠重传事务记录兜底。

### 3.2 STRM 生成链

```
strmSync（手动 / 配置变更 2s / 上传后 5s 防抖）
  → 遍历云端目录树（STRM 目录状态决定是否下钻）
    → 与本地 .strm 比对 → 写/跳过/清理失效
      → 写 strm_records（每条一个身份）
```

关键点：
- `strm_incremental` 控制增量；云端目录 `uet` 未变且未到深扫周期时整支跳过。
- 清理失效项前过三道安全阀（绝对数 10、比例 2%、连续三轮变异系数）。
- 强制清理（`strm_cleanup_force`）跳过安全阀，但**不跳过**删除意图与重建保护。

### 3.3 反向删除链

```
事件（fs.watch，300ms 防抖）/ 轮询（10s）
  → 发现 .strm 消失
    → 判定：自清理豁免？删除意图？重传中？重建保护？身份过期？
      → 写删除意图（先落盘）
        → 五证据校验（全中才自动删）
          → deleteFile → 记结果 → 清记录
```

**五证据**（`server.js` 的 `_autoDeleteVerdict`）：同一映射、同一云目录、目录内同名唯一、大小完全一致、pickcode 未被其它记录占用。

**四种一律不自动删**：`retransfer_busy`（重传中）、`identity_stale`（网盘页手工换过文件）、`once_task`（一次性任务）、`rebuild_guard`（放弃重建后 24h 保护期）。

### 3.4 签到链

`main.js` 每 60s 调 `schedulerTick` → 时间窗判断 → 查签到账本是否今日已签 → 调 115 签到 → 写账本 + 历史 + 通知。

---

## 4. 2.0.x 新增的六个模块（重点）

这六个模块在任何旧文档里都没有记录，接手先看这里。

| 模块 | 文件 | 作用 | 数据文件 | 关键约束 |
| --- | --- | --- | --- | --- |
| **重传事务** | `server/retransfer-journal.js` | 记录「正在重传」，供重启对账；状态 `begin/deleting/uploading/uploaded/committed/committed_pending/done/failed/aborted` | `retransfer_journal.json` | 只写自有 JSON，不碰台账、不参与删除判定；终态保留 24h；原子写 |
| **上传增量** | `server/upload-incremental.js` | 脏集合（断点续跑）+ 目录状态（未变目录跳过逐文件 stat） | `upload_dirty.json`、`upload_dir_state.json` | 目录 mtime 不变但内容可能变 → 默认 6 小时强制深扫 |
| **待重建标记** | `server/rebuild-pending.js` | 「放弃并重建」后标记该路径，允许重建但禁止自动删 | `strm_rebuild_pending.json` | TTL 24h；重建成功自动清；重传提交后也清 |
| **STRM 目录状态** | `server/strm-dir-state.js` | 云端目录 `uet` + 子项数 + 子项指纹，决定是否下钻 | `strm_dir_state.json` | `uet` 说没变但指纹变了 → 按变了处理（抓改名）；默认 24h 兜底深扫，可配 `strm_deep_scan_minutes` |
| **自动删除记录** | `server/auto-delete-runs.js` | 每轮自动删除的计数与待确认原因，状态接口直接读 | `auto_delete_runs.ndjson` | 只保留最近 500 轮；写盘失败不影响删除主流程 |
| **签到账本** | `server/checkin-ledger.js` | 签到记录独立落盘，替代从 history 反推 | `checkin_ledger.ndjson` | 启动时从旧 records 迁移一次；支持压实与裁剪 |

### 4.1 六个模块怎么串起来

```
上传成功 → 脏集合移除 → 生成 .strm → 写台账
重传开始 → 事务 begin → 删旧云端 → 上传 → 事务 commit → 写台账 → 写 .strm
反向删除 → 查事务（busy 就跳过）→ 查台账身份 → 五证据 → 删
「放弃并重建」→ 写 rebuild_pending → 同步重建 .strm → 清标记
每轮删除 → 写 auto_delete_runs（计数 + 原因）
```

### 4.2 自动删除的总开关

`strm_auto_delete`（界面名「自动删除」）**不是**独立开关，它要求同时满足：

1. `strm_reverse_delete = true`
2. `strm_retransfer_journal = true`（事务记录开启）
3. 至少一个启用的 STRM 配对

任一不满足，按关闭处理，全部转待确认，并记一条 WARN。见 `server.js` 的 `_autoDeleteEffective()`。

**默认值是 `false`**（`server.js` 的 `store.js` 默认配置）。升级后不会自动打开，需要用户在设置里显式开启，并同时打开「反向删除」与「重传记录」。


### 4.7 2.0.4–2.0.7 关键改动（接手必读）

| 主题 | 改了什么 | 代码/数据落点 |
| --- | --- | --- |
| **上传身份写入纠偏** | 只落 17 位 pickcode；24 位十六进制留空，由「同名 + 同大小」从让位判定的目录列表回填 | `_pickcodeForLedger`、`_reconcileRecordIdentity` |
| **全量后强制身份对齐** | 全量生成结束以 `strm_records` 为准回写上传台账，只改 pickcode；虚高条目 6078 → 5974 | `_alignLedgerIdentities` |
| **影子账本口径** | 本地存在性改用 `strm_records` 绝对路径集合判定，不再自行拼路径；「本地缺」129 → 20 → 0 | `shadow.js` 的 `existingStrmBases` |
| **全量阻塞修复** | 签名密钥/secret 缓存、对账改整树 readdir（替代 3067 次 stat）、路径排序改码点、异步分批；单次停顿 109s → <500ms | `store.js` 缓存、`_runStrmMapping` |
| **日志三批改造** | 跳过留痕 + reason_code、探测 catch 转 `probes` 计数；日志页概览/筛选/任务分组/展开详情、「复制原文」、时间标注「服务器时间(+08:00)」+ UTC 对照 | `server.js`、`ui/index.html` |
| **手机端与体验** | 查重按钮分层、STRM 回退降级为文字链、日志概览防误触、术语统一（STRM=播放文件 .strm）、危险弹窗三段式、上传失败徽标、设置组头吸顶/保存吸底、签到行内回执、语义色与单位统一 | `ui/index.html` |
| **数据清理** | 清 297 条 24 位身份、121 条云端已不存在记录、10 条不在映射记录；26 组 47 份无引用副本进回收站；`strm_records` 去重 5969 → 3067（旧 mapping 记录） | 数据文件（已备份，回滚文件在 `manual-backup/`） |
| **主账口径** | `strm_records` 为主账（全部媒体，含云端原有）；上传台账保持「上传历史」语义；统计按唯一云端路径计数 | `shadow_report` |
| **进度口径** | 按钮改「全量生成」；进度只算媒体，显示「目录 D/T · 媒体 N」 | `strm_dirs_total.json`、`renderStrmJob` |
| **日志打包（已移除）** | 曾实现「打包日志下载」，后按要求**彻底删除**（接口/路由/脱敏实现/前端/测试全清）；问题统一走仓库反馈 | — |

---

## 5. 配置项速查

| 键 | 界面名 | 作用 |
| --- | --- | --- |
| `strm_reverse_delete` | 反向删除 | 总开关 |
| `strm_delete_poll_seconds` | 反向删除检查间隔 | 默认 10s，范围 5–300 |
| `strm_retransfer_journal` | 重传记录 | 事务记录开关；自动删除的前提 |
| `strm_auto_delete` | 自动删除 | 五证据自动删总开关 |
| `strm_deep_scan_minutes` | （界面暂无中文名） | 深扫兜底周期，默认 1440 分钟 |
| `strm_incremental` | 增量生成 | STRM 增量 |
| `upload_conflict_policy` | 身份冲突处理方式 | ask / adopt / reupload |
| `upload_delete_source` | 上传后删除源文件 | 与输出目录不得重叠 |

---

## 6. 数据文件地图

| 文件 | 内容 | 能不能手工改 |
| --- | --- | --- |
| `p115assistant_strm_records.json` | 每个 `.strm` 的身份台账 | 不建议；改前备份 |
| `strm_delete_intents.json` | 删除意图（状态 `pending/deleted/absent/unresolved/failed`） | 不建议；这是重建一票否决的依据 |
| `strm_delete_tombstones.json` | 墓碑（待执行/失败/待确认） | 不建议 |
| `retransfer_journal.json` | 重传事务 | 不建议；对账靠它 |
| `strm_rebuild_pending.json` | 待重建标记 | 不建议 |
| `upload_dirty.json` / `upload_dir_state.json` | 上传增量状态 | 可删（会触发全量重扫，代价大） |
| `strm_dir_state.json` | 云端目录状态 | 可删（会触发一次深扫） |
| `auto_delete_runs.ndjson` | 自动删除轮次 | 可删（只影响统计） |
| `checkin_ledger.ndjson` | 签到账本 | 不建议；删了会重复签到 |
| `run-log.ndjson` | 运行日志环（2000 条） | 可删 |

---

## 7. 常见故障

| 现象 | 先看什么 | 常见原因 |
| --- | --- | --- |
| 删了 `.strm`，云端没删 | `strm_delete_status` 的 `tombstones.pending_confirm` 与 `reasons` | 五证据不全、重传中、重建保护期、身份过期 |
| 云端删了，`.strm` 又回来 | 删除意图台账里有没有该路径 | 意图丢失或路径不一致（相对/绝对） |
| 上传不触发 | `upload_dirty` 与目录状态 | 目录 mtime 未变且未到深扫周期 |
| STRM 不更新 | `strm_dir_state` 的 `lastFullAt` | 云端 `uet` 未变但内容变了（改名），等深扫或手动全量 |
| 状态接口超时 | 是否正在全量同步/上传/反删轮询 | 全量侧已修（readdir + 缓存）；上传/反删轮询仍是同步递归（见 §8） |
| 签到重复 | `checkin_ledger` 是否含今日记录 | 账本被删或迁移失败 |

---

## 8. 已知债务（按优先级）

1. **目录遍历（部分修）**：全量同步侧已消除（整树 readdir + 密钥缓存 + 异步分批，单次停顿 <500ms）；**剩余**：上传源轮询（30s）与反向删除轮询（10s）仍是同步递归。设计见 `docs/archive/2026-12/listener-redesign.md`（历史出处）。
3. **两份待办文档打架**（`open-defects` 与 `audit-open-items`），合并前以 `audit-open-items.md` 为准。
4. **`docs/archive/2026-12/` 下 55 篇旧文档**（2026-12 从 `generated/` 分批归档，首批 47 篇）大量停留在 1.6.x，查阅时先看本文与 `docs/architecture.md`。

---

## 9. 改动纪律

1. 改代码前备份：`manual-backup/<时间戳>/`（线上已有此惯例）。
2. 改完先跑 `node --test tests/*.test.js`，再跑 `node --check server/server.js`。
3. 前端改完必须单独检查三个 `<script>` 块语法（历史上出过漏括号导致整页脚本不执行）。
4. 热更走 `scripts/gen_runtime_manifest.py --bump` + `scripts/update.sh`，不手工改 `runtime-manifest.json`。
5. 涉及删除逻辑的改动，必须同时给出"不该删的时候一次都没删"的验证用例。
