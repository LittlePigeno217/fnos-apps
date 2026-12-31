# 未完成事项清单（合并版）

> 路径约定：源码根 `apps/p115assistant/fnos/app/`；部署 `/vol1/@appcenter/p115assistant/`；数据 `/vol1/@appdata/p115assistant/`；脚本根 `scripts/`。
> 本文 `server/…`、`ui/…` 均相对源码根；`www/…` 为部署后路径。
>
> **合并来源**：
> - `docs/archive/audit-open-items-20261208.md`（原 `docs/audit-open-items.md`，2026-12-08 复核）
> - 原 `generated/115pan-open-defects.md`（p115assistant 专用，停在 1.6.7；**该文件未随仓库保留，仅作历史出处**）
>
> **复核版本**：以 `apps/<slug>/VERSION` 为准；复核日期 2026-12-10（当时复核基线见 git 历史）。
> **状态口径**：`未修` / `部分修` / `开放`（测了但没结论）/ `已知不修`（设计如此）/ `已修`（标版本）。
> 本文只列**当前仍要处理的**；已修项集中在 §3，只留一句结论与出处。

---

## 1. p115assistant 历史待办清单（状态以 §6 复核为准）

> 下表为 2026-12-08 复核快照；**最新状态一律以文末 §6（2026-12-12 复核）为准**：P115-2 已修，P115-1 仍开放（需受控实验），P115-3 部分修（需单独立项）。故当前实际待处理为 2 项。

> **2026-12-12 实测结论（云端侧已排除）**：测试目录 `_deldelay_1797088109387`（2 个文件，后整目录删除）
> - 单文件删除：目录内 0.78s / 0.45s 可见，父目录 `uet` 立刻从 1797088112 → 1797088509 → 1797088511；
> - 整目录删除：父目录条目 **0.53s** 消失；删除后目录不可再列出（「文件不存在或已删除」）。
> - 结论：**云端可见性 < 1 秒**，早期「约 3 分钟」不可能来自 115 目录接口，只能来自本地链路
>   （browse 缓存 90s TTL、同步/反向删除轮询周期、递归遍历耗时）。
> - 因此**不为云端延迟立项**；若要复现 3 分钟，需在本地同步链路上打点（filesFound 每轮何时变），
>   而不是继续测云端接口。测试目录已清理，无残留。

### 1.1 P115-1 · 目录级删除的同步延迟（§6 状态：**仍开放**，需受控实验；下方为云端侧排除记录）

- **现象**：网页端删**单个文件**，第一次同步即 `removed=1`；删**整个目录**，曾连续两轮 `filesFound` 不变，约 3 分钟后才更新。
- **复核结论（2026-12-12）**：**已定性并关闭**。实测整目录删除后父目录条目 0.53s 消失、单文件 0.45–0.78s 可见，云端可见性 <1 秒；早期「约 3 分钟」来自本地链路（browse 缓存 90s、轮询周期、递归遍历），不是 115 接口。
- **影响**：决定"删整个目录后本地 `.strm` 会不会残留"，也决定对用户的解释口径。
- **后续**：不再为云端延迟立项。若要复现用户感知的 3 分钟，应在本地同步链路打点（每轮 filesFound 变化时间），而不是继续测云端接口。
- **口径**：对外可以说「云端删除 1 秒内可见；本地 STRM 反映时间取决于轮询周期」。

### 1.2 P115-2 · 意图台账 pending 的有界化（§6 状态：**已修**；下方「仍缺」为 12-08 旧述）

- **现状**：1.6.12 已实现"过期 pending 转 `absent`"（`_expirePendingIntents`，条件：从未尝试、未 armed、超保留期、媒体已不在账本）。
- **仍缺**：`_pruneInMemory()` 的淘汰规则仍只挑终态（`deleted/absent/unresolved/failed`）；"试过但失败"的 pending 仍可无界增长，`max_entries` 对它们无效。
- **下一步**：按历史方案（原 `generated/115pan-open-defects.md` §2 #18，历史出处，文件未保留）扩展：给 pending 加软过期；或明确接受现状并写进文档。

### 1.3 P115-3 · 同步/反向删除的同步递归遍历（**部分修**）

- **现状**：
  - **STRM 全量同步侧已修（2.0.7）**：302 签名密钥/secret 缓存、同步前对账改整树 readdir 集合（替代 3067 次 stat）、路径排序改码点比较；实测单次事件循环停顿从 **109 秒降到 <500ms**；
  - **剩余未修**：上传源轮询（30s）与反向删除轮询（10s）仍用 `readdirSync` + `statSync` 递归遍历。
- **影响**：剩余部分在网络盘上仍可能造成接口短时超时。
- **下一步**：历史方案见 [`archive/2026-12/listener-redesign.md`](archive/2026-12/listener-redesign.md)（历史出处；调度器 + 分片 + worker 隔离 + 降频）。

---

## 2. checkin 历史待办清单（10 项，2026-12-08 快照；状态以 §6 为准）

> 下表为 2026-12-08 复核时的 10 项；据 §6（2026-12-12 复核），其中 8 项已修、FC-16① 已知不修，实际仅剩 FC-14/16②/FC-5 少数需产品决策。「版本未变、状态沿用」已不成立。

| # | 编号 | 问题 | 位置 | 建议 |
| --- | --- | --- | --- | --- |
| 1 | FC-12 | 站点凭据明文落盘 | `apps/checkin/fnos/app/server/store.js`（`save()`） | 引入字段级加密，保持"留空=保留原值"语义 |
| 2 | FC-11 | 热更后 `process.exit(0)` 自杀兜底 | `apps/checkin/fnos/app/server/main.js`（`setTimeout`） | 删除自杀，改为记录状态 + UI 提示手动重启 |
| 3 | FC-9 | `main.js` 不解析 `--socket/--data/--log` | `apps/checkin/fnos/app/server/main.js` | 手写 argv 解析（可对齐 p115 的 `main.js`） |
| 4 | FC-3 | `retry_count` 设置无效 | `server.js` `runOnce` / `runAccount` | 实现有限重试（限流/认证错误不重试）或移除设置项 |
| 5 | FC-10 | 全量锁把单账号签到也拒掉 | `server.js` `runAccount` | 只让全量持锁，单账号按账号粒度加锁 |
| 6 | FC-15 | 手动单账号签到也发飞书通知 | `server.js` `runAccount` | 明确取舍：静默，或加"手动也通知"开关（默认关） |
| 7 | UI-7 | 弹窗无 Esc、toast 无 `role="alert"`、图标按钮缺 aria-label | `apps/checkin/fnos/app/ui/index.html` | 补 Esc 监听、`role="alert"`、`aria-label` |
| 8 | UI-5 | 窄屏顶栏 chip 可能横向溢出 | `ui/index.html` `.topbar` | 加 `flex-wrap: wrap`，320px 实测 |
| 9 | UI-2 | `--danger` 变量未定义 | `ui/index.html` `.btn-danger` | 统一用 `--err` 或补 `--danger` |
| 10 | FC-14 / FC-16① / FC-16② / FC-5 | 空账号保存无提示 / 纯 Cookie 多账号同名 / `_lastResults` 死成员 / `setVersion()` 冗余 | 见原审计报告 | 需真机复现或产品决策，逐条定去留 |

---

## 3. 已修（只留结论与出处）

| 编号 | 结论 | 版本 | 出处 |
| --- | --- | --- | --- |
| #1–#7、#11、#12、#15 | 验证卡勘误与重写 | 1.6.x | `115pan-validation-steps-8-12.md` 附录 E/F |
| #9 | `_browseCache` 加 90s TTL | 1.6.6 | `tests/p0-cid-cache.test.js` D1–D3 |
| #10 | `diskMkdir` 失败也失效缓存 + 空 cid 拒绝 | 1.6.6 | `tests/p0-cid-cache.test.js` B1–B3 |
| #13 | watcher inode 校验 + 自清理标记可重入 | 1.6.7 | `tests/watcher-inode.test.js` C1–E3 |
| **#16** | **解密失败保留原密文、检测 `gAAAAA` 不再二次加密** | **1.6.11** | `store.js` 注释（1.6.11 #16） |
| **#17** | **映射已删除的孤儿记录不再产生意图、不再当扫描根** | **1.6.11** | `server.js` 注释（1.6.11 #17） |
| **#8** | **`upload_once` 支持 `target_path` 多层目录** | **2.0.x** | `server.js` `uploadOnce` + `normalizeUploadOnceTargetPath` |
| FP-3 | `fnos_login` / `fnos_forget` 无前端 | 2.0.x | 复核时 action 已移除（server 0 命中） |
| FP-6 | `disk_mkdir` / `disk_rename` 无前端 | 2.0.x | 复核时前端已接线（各 2 处引用） |

---

## 4. 已知不修（设计如此，不要重复立项）

1. **`_selfCleaned` 上限 2000**：一次同步删超过 2000 个失效 `.strm` 时，最早登记会被淘汰，部分退回 `pending_confirm`——只进人工确认，永不自动删云端。
2. **`walkRemove` 的崩溃窗口**：删完、records 未清时进程被杀，重启后可能补一条 `source=sweep`；窗口极窄、中间无 `await`。
3. **`_browseCache` 的 90s 陈旧窗口**：上传/反向删除后最多 90 秒界面才刷新，是 TTL 的固有代价。

---

## 5. 与旧文档的关系

| 旧文档 | 处理 |
| --- | --- |
| `docs/audit-open-items.md` | 已归档为 `docs/archive/audit-open-items-20261208.md`，只作历史证据 |
| 原 `generated/115pan-open-defects.md` | **历史出处，文件未随仓库保留**；编号 #1–#18 的来源，已合并至本文 |
| [`archive/2026-12/115pan-config-recrypto.md`](archive/2026-12/115pan-config-recrypto.md)、[`archive/2026-12/115pan-orphan-records-defect.md`](archive/2026-12/115pan-orphan-records-defect.md) | 已修项的方案出处（历史出处） |

---

> **2026-12-31 状态注**：本文为 2026-12-12 复核快照，保留作历史证据；当前实际状态以根目录 [`BUGS.md`](../BUGS.md)（74/74 全部关闭）与各 `apps/<slug>/VERSION`（p115assistant 2.1.1 / checkin 2.1.8 / teaching 1.4.5）为准。p115assistant、checkin 均已迁移为 Python+Vue3 运行时；热更清单与吸顶兜底规范见 `AGENTS.md` 与 `docs/README.md`。

## 6. 2026-12-12 复核结果（13 项逐条对照代码）

| 项 | 状态 | 依据 |
| --- | --- | --- |
| P115-1 目录删除同步延迟 | **仍开放** | 需受控实验，未做；不对外承诺「目录级立刻可见」 |
| P115-2 pending 有界化 | **已修（本次）** | `_pruneInMemory` 增加：未 armed、试过、超保留期的 pending 软过期删除；新增测试 |
| P115-3 同步递归遍历 | **部分修** | 上传监听已改异步（1.9.4）；STRM 全量同步仍 `readdirSync/statSync`，需单独立项 |
| FC-12 凭据明文 | 已修 | `storeCrypto.encryptForDisk/decryptInPlace` |
| FC-11 自杀兜底 | 已修 | 注释明确删除无条件 `process.exit(0)`；余下仅信号处理 |
| FC-9 argv | 已修 | `resolvePaths(process.argv,…)` |
| FC-3 retry_count | 已修 | 退避重试，限流/认证类不重试 |
| FC-10 全量锁 | 已修 | `_acquireRunLock` 排队移交，不再直接拒绝单账号 |
| FC-15 手动也通知 | 已修 | `_shouldNotify` 仅 `trigger === "auto"` |
| UI-7 Esc/aria | 已修 | Esc 监听 + `toastBox` 有 `role="status" aria-live="assertive"` + 图标按钮 aria-label |
| UI-5 顶栏溢出 | **已修（本次）** | `.topbar` 增加 `flex-wrap: wrap` |
| UI-2 `--danger` | 已修 | `--danger/--danger-soft` 已定义（亮/暗两套） |
| FC-14/16②/FC-5 | 已修 | 空账号校验在 UI；`_lastResults` 无残留；`setVersion` 已删 |
| FC-16① 纯 Cookie 多账号同名 | **已知不修** | 仅显示歧义，不影响执行；按产品决策保留 |

**结论**：13 项中 10 项已修/不适用，2 项本次修完（P115-2、UI-5），剩 P115-1（需实验）与 P115-3（需立项）。
