# P0 影子账本：实施记录

> 对应设计：`generated/115pan-refactor-design.md` §5-P0。
> 实施日期：2026-12-02。范围：**P0 只读观测 + 测试骨架 + 设计定稿**；**未进 P1**（不改变任何行为）。

---

## 0 结论速览

| 问题 | 结论 |
|---|---|
| 是否只读、零行为风险？ | **是**。不写 config/既有账本、不改任何判定、不调 115、不删任何文件；只在数据目录写两个自有报告文件 |
| 关闭后是否等同 v1.5.0？ | **是**。`strm_shadow_ledger=false` → 定时器清掉、`runShadow` 不执行、不写任何 shadow 文件（测试已验证） |
| 配置键白名单的坑是否处理？ | **是，三处都加并端到端验证存住**（`store.js#DEFAULT_CONFIG`、`server.js#EDITABLE_CONFIG_FIELDS`、`server.js#PUBLIC_CONFIG_FIELDS`） |
| 测试骨架能否重复验证？ | **能**。38 个用例、约 3.5s 跑完、零依赖、不连网 |
| 回滚是否干净？ | **是，三层**：配置关 → 删报告文件 → 还原代码（备份+patch 已留） |

**没做的事**（明确边界）：没做 UI、没改 `runtime-manifest.json`（发布时才生成）、没实现证据分级（P2）、没进 P1。

---

## 1 边界：这次"只读"具体指什么

| 动作 | 做不做 | 说明 |
|---|---|---|
| 读 `p115assistant_strm_records.json` | ✅ | 主投影来源 |
| 读 `p115assistant_upload_records.json` | ✅ | 补"云端有媒体但无投影" |
| 读 `strm_delete_tombstones.json` | ✅ | 判定 `DELETE_INTENT` / `DELETE_FAILED` |
| 读 `strm_watch_snapshot.json` | ✅ | `unresolved` 归因 |
| `fs.existsSync(record.path)` | ✅ | 判断投影是否还在（每账本条目 1 次） |
| 写 `shadow_items.json` / `shadow_report.json` | ✅ | **仅此两个文件**，原子写（tmp + rename） |
| 写 config / 三本账 / 墓碑 / 快照 / `.strm` | ❌ | 一个字节都不写 |
| 读 config（`getConfig()`） | ✅ | 与 v1.5.0 一样；其内部可能初始化 `redirect_secret` 密钥文件，这是 Store 固有行为，非 P0 引入 |
| 调用 `client.js` / 任何 115 接口 | ❌ | 代码里没有 require client |
| 触发删除、拦截写入、改变判定 | ❌ | 纯旁路；服务端只多了一个定时器 |
| 递归扫描 `target_dir` | ❌ | P0 **不做全盘扫描**（避免负载与误判），只对账本里已记录的 path 做存在性判断 |

> 因此"系统里存在但账本里没有的 `.strm`"在 P0 看不到。这是刻意的：P0 先做**账本视角**，全盘扫描留到 P1（需要 `fs.watch` 一起改）。

---

## 2 改动清单

| 文件 | 类型 | 行数 | 内容 |
|---|---|---|---|
| `fnos/app/server/shadow.js` | **新增** | 628 | 三级锚推导、11 态中的 5 个观测态分类、四源合并、聚合报告、原子落盘 |
| `fnos/app/server/store.js` | 改 | +8 | `DEFAULT_CONFIG` 新增 3 个键 |
| `fnos/app/server/server.js` | 改 | +129 | require、两处白名单、构造字段、`_syncShadowLedger` / `_runShadowOnce` / `shadowReport` / `shadowRebuild`、saveConfig 钩子、导出 `parseStrmCoordinates` |
| `fnos/app/server/main.js` | 改 | +9 | 路由 `shadow_report` / `shadow_rebuild`、启动时 `_syncShadowLedger()` |
| `tests/lib/transitions.js` | **新增** | 107 | §1.4 迁移表（P0 只校验结构，P1 接状态机直接用） |
| `tests/shadow-unit.test.js` | **新增** | 243 | 19 用例：锚/分类/合并/聚合/坐标救援 |
| `tests/shadow-integration.test.js` | **新增** | 241 | 5 用例：固定样本回放、只读性、开关一致性 |
| `tests/config-whitelist.test.js` | **新增** | 114 | 5 用例：三处白名单 + 端到端存住 + 旧配置升级 |
| `tests/state-machine.test.js` | **新增** | 128 | 9 用例：迁移表结构与安全迁移 |
| `tests/fixtures/sample-tree/` | **新增** | 4 文件 | 固定回放样本（3 条 `.strm` + 1 个 `.nfo`） |
| `runtime-manifest.json` | **未改** | — | 发布时跑 `scripts/gen_runtime_manifest.py` 生成；现在改会让本地版本校验与 1.5.0 不一致 |

`git diff --stat`（不含新增文件）：`3 files changed, 146 insertions(+)`。

---

## 3 配置键与白名单（用户点名的坑）

### 3.1 三处白名单，缺一即静默丢失

| 位置 | 作用 | 漏了会怎样 |
|---|---|---|
| `store.js#DEFAULT_CONFIG` | `getConfig()` 合并、`updateConfig()` 过滤的依据 | 值存不进去；即使写进 JSON 也读不回来 |
| `server.js#EDITABLE_CONFIG_FIELDS` | `saveConfig()` 只接受集合内的键 | 界面提交被**静默丢弃**（不报错，用户以为保存了） |
| `server.js#PUBLIC_CONFIG_FIELDS` | `getConfig()` 只回传集合内的键 | 界面上永远看到默认值 |

### 3.2 新增的三个键

| 键 | 缺省 | 含义 |
|---|---|---|
| `strm_shadow_ledger` | `true` | 影子账本总开关；`false` = 完全不跑 |
| `strm_shadow_interval_seconds` | `3600` | 刷新间隔；`0` = 仅启动跑一次；下限 60s |
| `strm_shadow_max_items` | `20000` | 单次条目上限（防报告爆量） |

**为什么默认开**：P0 零行为风险，且不打开就永远拿不到弱锚占比——而这是 D3 风险评估的唯一数据来源。

### 3.3 验证证据（端到端，不是只看代码）

`tests/config-whitelist.test.js` 5 个用例全绿：

| 用例 | 断言 |
|---|---|
| 三个键在 EDITABLE / PUBLIC 中 | 集合 `has()` 为真 |
| 默认值正确 | 未配置时 `true / 3600 / 20000` |
| **持久化**：`updateConfig` 写 `false/120/5000` → 新建 Store 重读 | 值仍在，**`false` 不被 falsy 判断吞掉** |
| **端到端**：走真实 `Server.saveConfig()` 提交三个键 | 不被 `EDITABLE` 过滤；`getConfig()` 能读回 |
| 旧配置（无新键）升级 | 读到默认值，旧键原样保留 |

---

## 4 开关语义与"关闭后与 v1.5.0 一致"

### 4.1 代码路径

```
save_config 提交 strm_shadow_ledger=false
  → Server.saveConfig()
    → store.updateConfig()            // 只改配置
    → this._syncShadowLedger()
      → clearTimeout(this._shadowTimer)
      → !_shadowEnabled → recordLog 一条 + return
      → 不调用 runShadow，不写任何 shadow 报告文件

进程启动（关闭态）
  → main.js: api._syncShadowLedger()
    → 同上，立即 return；无定时器
```

唯一的"副作用"是 config 里多了三个键（默认值），不参与任何现有判定。

### 4.2 测试证据

| 用例 | 断言 |
|---|---|
| 关闭态 `_syncShadowLedger` | 无定时器、**数据目录里没有任何 `shadow_*.json`** |
| 开启态 `_runShadowOnce` | 生成两个报告文件并缓存报告 |
| `write=false` | 一个文件都不写（供只读 GET 探测用） |
| 只读性 | 运行前后对 4 本既有账本 + secret 做 SHA-256，**逐字节一致** |

### 4.3 关闭方式（两种都行）

1. 界面/接口：`save_config { "strm_shadow_ledger": false }`
2. 直接改 `p115assistant_config.json`？**不行**——该文件字段加密且受 `getConfig` 过滤，必须走接口。

> 关闭后要清理残留文件可删 `<data>/shadow_items.json`、`shadow_report.json`（非必须，不影响运行）。

---

## 5 观测口径（读报告前先看这张表）

### 5.1 条目身份（`item_id`）

```
item_id = `${mapping_id}:${anchor_kind}:${anchor_value}`
锚顺序：pickcode → source(cloud_path) → local_rel（weak）
```

| 锚 | 含义 | 删除含义 |
|---|---|---|
| `pickcode` | 有云端对象身份 | 强锚，可直接作为删除依据 |
| `source` | 只有云路径（`cloud_path`） | 能定位、不能安全删 → 标 `degraded` |
| `local_rel` | 只有本地相对路径/绝对路径 | **弱锚**，需 §1.8 的 L3+L5 证据才可删 |

**弱锚占比** = `anchor_kind != pickcode` 的条目 / 总数。这个数字直接决定 D3 的暴露面。

### 5.2 状态口径（P0 只判定 5 个观测态）

| 条件 | 状态 |
|---|---|
| 无 pickcode 且无 cloud_path | `UNRESOLVED{no_coords}` |
| 有坐标 + 本地投影在 | `SYNCED` |
| 有坐标 + 本地不在 + 有墓碑（pending） | `DELETE_INTENT` |
| 有坐标 + 本地不在 + 墓碑 `failed` | `DELETE_FAILED` |
| 有坐标 + 本地不在 + 无墓碑 | `CLOUD_ONLY`（本应补建，P0 **不补**） |
| 上传账本有、无 pickcode | `UNRESOLVED{upload_no_pickcode}` |
| 快照标了 `unresolved` | `UNRESOLVED{snapshot_unresolved}` |
| 同 `pickcode` 被 ≥2 条投影引用 | 主状态不变，加 `shared_pickcode: true` |

`DELETING` / `DELETED` / `RESTORED` / `NEW` / `LOCAL_ONLY` / `SHARED` 在 P0 **不会出现**（P0 不执行删除、不做全盘扫描）。

### 5.3 `UNRESOLVED` 归因（每类都要有出口）

| reason | 含义 | P1/P2 怎么处理 |
|---|---|---|
| `no_coords` | 账本/内容都没有坐标 | 从 `.strm` 内容解析；仍失败则进待确认池 |
| `upload_no_pickcode` | 上传账本没记 pickcode | P1 起上传必记 pickcode；历史条目靠内容解析 |
| `snapshot_unresolved` | 快照扫描时解析失败 | 同上 |
| `tombstone_no_coords` | 墓碑没有可删坐标 | 人工补坐标（批量） |
| `empty_identity` | 连兜底锚都拼不出 | 数据损坏，人工 |

> P0 已对 `no_coords` 做**只读救援探测**：读 `.strm` 内容（≤8KB）尝试解析坐标，能解析的计入
> `unresolved.recoverable_from_content`，并给条目加 `recovery_hint`。**不改锚、不改状态**——
> 它回答的是"这些 UNRESOLVED 里有几条其实能救回来"，是 P1 补强覆盖率（§7-D8）的依据。

### 5.4 报告字段

```
source_counts      四源各多少条
items_total        合并后条目数
by_state           11 态计数（P0 只有 5 个非零）
by_anchor          三级锚计数
weak_anchor        {count, ratio}          ← D3 暴露面
degraded_items     有坐标但无 pickcode 的条目数
shared             {pickcode_groups, items, samples}
unresolved         {count, by_reason, recoverable_from_content, samples}
consistency        {projection_without_upload, tombstone_without_projection, duplicate_pickcodes}
samples            DELETE_INTENT / DELETE_FAILED 各最多 20 条
```

---

## 6 观测输出样例（真实运行，固定样本）

样本：`tests/fixtures/sample-tree` 复制到临时目录，删掉 `shows/S01/E01.strm` 模拟用户删除；
手工写入 3 条 strm 记录、2 条上传记录、1 条墓碑、1 条快照 unresolved。

```
影子账本：5 条（SYNCED 1 / CLOUD_ONLY 0 / DELETE_INTENT 1 / DELETE_FAILED 0 / UNRESOLVED 3），弱锚 3（60%）

items_total = 5
by_state = {"NEW":0,"LOCAL_ONLY":0,"CLOUD_ONLY":0,"SYNCED":1,"DELETE_INTENT":1,
            "DELETING":0,"DELETED":0,"DELETE_FAILED":0,"UNRESOLVED":3,"SHARED":0,"RESTORED":0}
by_anchor = {"pickcode":2,"source":0,"local_rel":3}
weak_anchor = {"count":3,"ratio":0.6}
unresolved = {"count":3,"by_reason":{"no_coords":1,"upload_no_pickcode":1,"snapshot_unresolved":1},
              "recoverable_from_content":0}
shared = {"pickcode_groups":0,"items":0,"samples":[]}
consistency = {"projection_without_upload":1,"tombstone_without_projection":0,"duplicate_pickcodes":0}
written = true
duration_ms = 20

--- items ---
m1:pickcode:pcfixturea1                state=SYNCED         anchor=pickcode  degraded=false
m1:pickcode:pcfixturee1                state=DELETE_INTENT  anchor=pickcode  degraded=false
m1:local_rel:broken/NoCoords.strm      state=UNRESOLVED     anchor=local_rel degraded=true  reason=no_coords
m1:local_rel:.../uploads/NoPickcode.mkv state=UNRESOLVED    anchor=local_rel degraded=true  reason=upload_no_pickcode
```

读法：

- `pcfixturea1` 同时出现在 strm 账本和上传账本 → **合并成 1 条**（否则会重复计数、误报 SHARED）；
- `pcfixturee1` 的 `.strm` 被删且墓碑在 → `DELETE_INTENT`（**云端没动**，符合默认关闭）；
- 3 条弱锚全部进了 `UNRESOLVED` 归因，没有一条被当成"可删"。

报告文件落在 `<data>/shadow_items.json`（全量条目）与 `<data>/shadow_report.json`（统计）。

---

## 7 测试骨架

### 7.1 怎么跑

```bash
cd Projects/fnos-apps/apps/p115assistant
node --test tests/*.test.js
```

> **注意**：本机 Node v22 下 `node --test tests/`（传目录）会报 `MODULE_NOT_FOUND`，必须用 glob。项目要求 Node ≥24，但测试代码本身不依赖 24 的特性。

当前结果：**38 tests / 38 pass / 0 fail / 约 3.5s**。

### 7.2 四个测试文件（对应设计的三层 + 一张契约表）

| 文件 | 层 | 覆盖 | 能拦住的回归 |
|---|---|---|---|
| `shadow-unit.test.js` | 纯函数 | 锚顺序、5 态分类、四源合并、`maxItems`、弱锚比例、原因归因、坐标救援探测（只统计不猜） | 锚被改成"路径优先"、状态判定写反、合并逻辑退化成按路径分裂 |
| `shadow-integration.test.js` | 回放式集成 | 真实 Store + 临时目录 + 固定 fixture；只读性 hash 比对；开关三态 | **偷偷写既有账本**、关闭后仍跑、`write=false` 时落盘 |
| `config-whitelist.test.js` | 配置 | 三处白名单、falsy 持久化、`saveConfig` 端到端、旧配置升级 | 新增键被静默丢弃（本项目已有坑） |
| `state-machine.test.js` | 契约 | 11 态完整、迁移表合法性、无僵死状态、关键安全迁移、非法迁移 | P1 接状态机时漏状态/写反方向；P0 分类器产出执行态（越界） |

### 7.3 这套骨架拦不住什么

| 拦不住 | 只能靠 |
|---|---|
| 115 真实语义（目录列表分页、删除异步、限流阈值） | Windows 真机 |
| fnOS 运行时（路径、权限、热更、`app.sock`） | 真机 + 打包安装 |
| Windows 路径大小写/盘符/UNC（墓碑 key 用 `path.resolve`） | 真机（Linux 测试覆盖不到） |
| 前端（4,850 行单页） | 手测 |
| 万条级性能 | 真机大库 |

> 与团队规矩一致：本地全绿 = `未验证`；真机过 = `已验证`。

---

## 8 性能与负载（本轮机器负载偏高，特意设计成低开销）

| 项 | 实测/估算 | 说明 |
|---|---|---|
| 单次耗时（5 条） | **20ms** | 含读 4 个 JSON + 5 次 `existsSync` + 写 2 个文件 |
| 单次耗时（1 万条） | 估 2~4s（**未实测**） | 主要成本是 `existsSync` × N（NAS 上可能更慢） |
| 报告体积 | 约 0.5~1 KB/条 → 1 万条约 5~10 MB | `strm_shadow_max_items` 可截断；截断数进 `source_counts.skipped_by_limit` |
| 运行频率 | 启动后 8s 首次，之后每 3600s | `unref()`，不阻止进程退出 |
| 并发保护 | `_shadowBusy` | 定时器与手动刷新不会重叠 |
| 异常 | 全部 `try/catch` → 一条 WARN | **绝不冒泡到主流程** |

---

## 9 Windows 真机验证清单（P0）

| # | 检查 | 预期 |
|---|---|---|
| 1 | 装包启动，等 10s | 运行日志出现一行「影子账本：…」 |
| 2 | 看 `<data>/shadow_report.json` | 条目数与 STRM 账本条目数接近（差异可解释） |
| 3 | `shadow_report` 接口 | 返回 `enabled:true` + 报告；不触发任何云端请求 |
| 4 | 重启两次 | 报告不重复膨胀；`items_total` 稳定 |
| 5 | 界面 `save_config` 关闭影子账本 | 提交后 `getConfig().strm_shadow_ledger === false`（**验证白名单**） |
| 6 | 关闭后重启 | 日志无影子账本行；`<data>` 无新 `shadow_*.json` |
| 7 | 关闭后做一次正常同步/上传 | 行为与 1.5.0 完全一致（重点看 `.strm` 生成数量不变） |
| 8 | 打开反向删除开关跑一轮（可选） | 影子报告出现 `DELETE_INTENT`；云端**没有**任何变化 |
| 9 | 大目录（>2000 条账本） | 首次耗时、内存、报告体积可接受 |
| 10 | 热更后 | `runtime-manifest` 含 `server/shadow.js`（**发布前必须补**，否则热更后 `MODULE_NOT_FOUND`） |

---

## 10 备份与回滚

### 10.1 备份（改前已做）

```
Backups/p0-shadow-20261202/
├── orig/server.js    sha256 19bb1636…cbaec  ← 与 runtime-manifest 1.5.0 一致
├── orig/main.js      sha256 011e0ffd…65129
├── orig/store.js     sha256 30b69d47…80ac28
└── p0-shadow.patch   226 行（git diff）
```

三个原始文件的 SHA-256 与 `runtime-manifest.json` 里 1.5.0 的记录**逐字节相同**，可确认备份就是线上版本。

### 10.2 三层回滚

| 层 | 操作 | 影响 |
|---|---|---|
| **1 配置级**（最快） | `save_config { "strm_shadow_ledger": false }` 或重启前改配置 | 立即停止；不写任何文件；其余功能不受影响 |
| **2 文件级** | 删 `<data>/shadow_items.json`、`shadow_report.json` | 清理残留；无副作用 |
| **3 代码级** | `git checkout -- fnos/app/server/{server,main,store}.js` + `rm fnos/app/server/shadow.js` + `rm -rf tests/`；或 `cp Backups/p0-shadow-20261202/orig/*.js fnos/app/server/` | 完全回到 1.5.0 |
| 数据逆转 | **不需要** | P0 没改任何既有数据；云端零调用 |

### 10.3 回滚后要确认

1. `node --check` 三个文件通过；
2. 启动日志无 `MODULE_NOT_FOUND`（说明 `shadow.js` 引用已清）；
3. `p115assistant_config.json` 里残留的三个 shadow 键：**无害**。旧代码的 `DEFAULT_CONFIG` 没有这三个键，`getConfig()` 合并时直接丢弃；文件里留着也不影响任何行为；
4. 反向删除/上传/同步行为与 1.5.0 一致。

---

## 11 已知缺口（P1 前要处理）

| # | 缺口 | 影响 | 计划 |
|---|---|---|---|
| 1 | 未更新 `runtime-manifest.json` | 热更会 `MODULE_NOT_FOUND` | 发布前跑 `scripts/gen_runtime_manifest.py` |
| 2 | 无 UI，只有 `shadow_report` GET | 用户看不到报告 | P1 加最小只读面板 |
| 3 | 不做全盘扫描 | 账本外的新 `.strm` 不可见 | P1 与 `fs.watch` 一起改 |
| 4 | 证据分级（L0–L5）未实现 | D3 无法落地 | P2 的 `evidence.js` |
| 5 | `mtime` 未参与判定 | L4 缺 | P2 |
| 6 | 万条级性能未实测 | NAS 上可能偏慢 | 真机大库测 |
| 7 | Windows 路径归一化未覆盖 | 墓碑 key 可能对不上 | 真机必测（清单 #9） |
| 8 | `shadow_items.json` 无保留期 | 文件会一直被覆盖（不增长） | 无风险；P3 归档策略统一处理 |
| 9 | 集成样本未覆盖 `source` 锚（有 `cloud_path` 无 `pickcode`） | 单测已覆盖，集成未覆盖 | 真机数据会自然出现；P1 补一条样本 |

---

## 12 一句话

P0 把"系统认为每个文件处于什么状态、为什么"第一次变成了可读的数据；
它不改任何判定、不碰云端、关掉即消失——**下一步（P1）才有资格改行为**。
